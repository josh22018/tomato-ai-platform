"""Traces, prompt registry, evals and the refund agent's mock data."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "0003"
down_revision = "0002"


def text(name: str, **options) -> sa.Column:
    return sa.Column(name, sa.Text, nullable=False, **options)


def integer(name: str, **options) -> sa.Column:
    return sa.Column(name, sa.Integer, nullable=False, **options)


def reference(name: str, target: str, **options) -> sa.Column:
    return sa.Column(name, sa.Integer, sa.ForeignKey(target), nullable=False, **options)


def primary_key() -> sa.Column:
    return sa.Column("id", sa.Integer, primary_key=True)


def created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "traces",
        sa.Column("request_id", sa.Text, primary_key=True),
        reference("team_id", "teams.id"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        text("route"),
        text("provider"),
        text("model"),
        text("prompt"),
        integer("status_code"),
        text("status"),
        text("cache_status"),
        integer("input_tokens"),
        integer("output_tokens"),
        sa.Column("usage_estimated", sa.Boolean, nullable=False),
        sa.Column("cost_inr", sa.Numeric(14, 6), nullable=False),
        sa.Column("latency_ms", sa.Float, nullable=False),
        sa.Column("first_token_ms", sa.Float),
        sa.Column("overhead_ms", sa.Float, nullable=False),
        sa.Column("attempts", JSONB, nullable=False),
        text("preview"),
    )
    op.create_index("ix_traces_created_at", "traces", ["created_at"])
    op.create_index("ix_traces_team_created_at", "traces", ["team_id", "created_at"])

    op.create_table(
        "prompts", primary_key(), text("name", unique=True), integer("active_version"), created_at()
    )
    op.create_table(
        "prompt_versions",
        primary_key(),
        reference("prompt_id", "prompts.id"),
        integer("version"),
        text("template"),
        created_at(),
        sa.UniqueConstraint("prompt_id", "version"),
    )

    op.create_table("eval_datasets", primary_key(), text("name", unique=True), created_at())
    op.create_table(
        "eval_cases",
        primary_key(),
        reference("dataset_id", "eval_datasets.id"),
        sa.Column("variables", JSONB, nullable=False),
        text("user_message"),
        text("expected"),
        text("check_type"),
    )
    op.create_table(
        "eval_runs",
        primary_key(),
        reference("dataset_id", "eval_datasets.id"),
        reference("prompt_id", "prompts.id"),
        sa.Column("versions", ARRAY(sa.Integer), nullable=False),
        sa.Column("models", ARRAY(sa.Text), nullable=False),
        text("status"),
        created_at(),
    )
    op.create_table(
        "eval_results",
        primary_key(),
        reference("run_id", "eval_runs.id"),
        reference("case_id", "eval_cases.id"),
        integer("version"),
        text("model"),
        sa.Column("passed", sa.Boolean, nullable=False),
        text("output"),
        text("error"),
        sa.Column("latency_ms", sa.Float, nullable=False),
        sa.Column("cost_inr", sa.Numeric(14, 6), nullable=False),
        sa.UniqueConstraint("run_id", "case_id", "version", "model"),
    )

    op.create_table(
        "agent_orders",
        sa.Column("id", sa.Text, primary_key=True),
        text("customer_name"),
        text("item"),
        sa.Column("amount_inr", sa.Numeric(12, 2), nullable=False),
        text("status"),
        sa.Column("delivered_days_ago", sa.Integer),
    )
    op.create_table(
        "agent_refunds",
        primary_key(),
        sa.Column("order_id", sa.Text, sa.ForeignKey("agent_orders.id"), nullable=False, unique=True),
        sa.Column("amount_inr", sa.Numeric(12, 2), nullable=False),
        text("reason"),
        created_at(),
    )


def downgrade() -> None:
    for table in (
        *("agent_refunds", "agent_orders", "eval_results", "eval_runs", "eval_cases", "eval_datasets"),
        *("prompt_versions", "prompts", "traces"),
    ):
        op.drop_table(table)
