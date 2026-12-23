"""Token budgets, cache settings and the semantic cache."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    # server_default fills in the teams that already exist.
    op.add_column(
        "teams", sa.Column("budget_tokens", sa.BigInteger, nullable=False, server_default="5000000")
    )
    op.add_column("teams", sa.Column("cache_enabled", sa.Boolean, nullable=False, server_default="true"))
    op.add_column("teams", sa.Column("cache_threshold", sa.Float, nullable=False, server_default="0.95"))
    op.add_column("teams", sa.Column("cache_ttl_seconds", sa.Integer, nullable=False, server_default="3600"))
    op.add_column("teams", sa.Column("cache_max_temperature", sa.Float, nullable=False, server_default="0"))
    op.create_table(
        "cache_entries",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("scope_hash", sa.Text, nullable=False),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("meaningful_words", sa.Text, nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        sa.Column("answer", sa.Text, nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_cache_entries_team_scope", "cache_entries", ["team_id", "scope_hash"])


def downgrade() -> None:
    op.drop_table("cache_entries")
    for column in ("cache_max_temperature", "cache_ttl_seconds", "cache_threshold", "cache_enabled"):
        op.drop_column("teams", column)
    op.drop_column("teams", "budget_tokens")
