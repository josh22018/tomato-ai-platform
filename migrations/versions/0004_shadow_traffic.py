"""Shadow traffic."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.add_column("routes", sa.Column("shadow_model", sa.Text))
    op.add_column("routes", sa.Column("shadow_percent", sa.Integer, nullable=False, server_default="0"))
    op.create_table(
        "shadow_results",
        sa.Column("request_id", sa.Text, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("route", sa.Text, nullable=False),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("live_model", sa.Text, nullable=False),
        sa.Column("live_answer", sa.Text, nullable=False),
        sa.Column("live_latency_ms", sa.Float, nullable=False),
        sa.Column("live_cost_inr", sa.Numeric(14, 6), nullable=False),
        sa.Column("shadow_model", sa.Text, nullable=False),
        sa.Column("shadow_answer", sa.Text, nullable=False),
        sa.Column("shadow_latency_ms", sa.Float, nullable=False),
        sa.Column("shadow_cost_inr", sa.Numeric(14, 6), nullable=False),
        sa.Column("shadow_error", sa.Text, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("shadow_results")
    op.drop_column("routes", "shadow_percent")
    op.drop_column("routes", "shadow_model")
