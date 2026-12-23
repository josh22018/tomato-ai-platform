"""Database tables. Migrations in migrations/versions must match these."""

from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, Numeric, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    rpm_limit: Mapped[int]
    budget_inr: Mapped[Decimal] = mapped_column(Numeric(12, 4))  # per month
    budget_tokens: Mapped[int] = mapped_column(BigInteger, default=5_000_000)  # per month
    blocked_topics: Mapped[list[str]] = mapped_column(ARRAY(Text))
    cache_enabled: Mapped[bool] = mapped_column(default=True)
    cache_threshold: Mapped[float] = mapped_column(default=0.95)
    cache_ttl_seconds: Mapped[int] = mapped_column(default=3600)
    cache_max_temperature: Mapped[float] = mapped_column(default=0.0)
    is_eval: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    routes: Mapped[list["Route"]] = relationship()


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    key_hash: Mapped[str] = mapped_column(Text, unique=True)
    key_prefix: Mapped[str] = mapped_column(Text)  # shown in the admin UI to tell keys apart
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Route(Base):
    __tablename__ = "routes"
    __table_args__ = (UniqueConstraint("team_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    name: Mapped[str] = mapped_column(Text)
    strategy: Mapped[str] = mapped_column(Text)  # cheapest, fastest or best_quality
    models: Mapped[list[str]] = mapped_column(ARRAY(Text))
    shadow_model: Mapped[str | None] = mapped_column(Text)  # a candidate that gets copies of some requests
    shadow_percent: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CacheEntry(Base):
    __tablename__ = "cache_entries"
    __table_args__ = (Index("ix_cache_entries_team_scope", "team_id", "scope_hash"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    scope_hash: Mapped[str] = mapped_column(Text)
    question: Mapped[str] = mapped_column(Text)  # already redacted
    meaningful_words: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(384))
    answer: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Trace(Base):
    """One request to the gateway. Written by the worker."""

    __tablename__ = "traces"
    __table_args__ = (
        Index("ix_traces_created_at", "created_at"),
        Index("ix_traces_team_created_at", "team_id", "created_at"),
    )

    request_id: Mapped[str] = mapped_column(Text, primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    route: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    prompt: Mapped[str] = mapped_column(Text)  # "name v2", or empty
    status_code: Mapped[int]
    status: Mapped[str] = mapped_column(Text)  # "ok" or an error code
    cache_status: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    usage_estimated: Mapped[bool]
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    latency_ms: Mapped[float]
    first_token_ms: Mapped[float | None]
    overhead_ms: Mapped[float]
    attempts: Mapped[list[dict]] = mapped_column(JSONB)  # the fallback chain
    preview: Mapped[str] = mapped_column(Text)  # start of the question, redacted


class Prompt(Base):
    __tablename__ = "prompts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    active_version: Mapped[int]  # promoting a version changes only this number
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PromptVersion(Base):
    """Never edited after it is created, so an old trace or eval still shows what was really used."""

    __tablename__ = "prompt_versions"
    __table_args__ = (UniqueConstraint("prompt_id", "version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    prompt_id: Mapped[int] = mapped_column(ForeignKey("prompts.id"))
    version: Mapped[int]
    template: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalDataset(Base):
    __tablename__ = "eval_datasets"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalCase(Base):
    __tablename__ = "eval_cases"

    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("eval_datasets.id"))
    variables: Mapped[dict] = mapped_column(JSONB)  # fills the prompt's {{placeholders}}
    user_message: Mapped[str] = mapped_column(Text)
    expected: Mapped[str] = mapped_column(Text)
    check_type: Mapped[str] = mapped_column(Text)  # exact or contains


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("eval_datasets.id"))
    prompt_id: Mapped[int] = mapped_column(ForeignKey("prompts.id"))
    versions: Mapped[list[int]] = mapped_column(ARRAY(Integer))
    models: Mapped[list[str]] = mapped_column(ARRAY(Text))
    status: Mapped[str] = mapped_column(Text)  # queued, running, done or failed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalResult(Base):
    __tablename__ = "eval_results"
    # The unique constraint lets a restarted worker continue a run without repeating finished calls.
    __table_args__ = (UniqueConstraint("run_id", "case_id", "version", "model"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("eval_runs.id"))
    case_id: Mapped[int] = mapped_column(ForeignKey("eval_cases.id"))
    version: Mapped[int]
    model: Mapped[str] = mapped_column(Text)
    passed: Mapped[bool]
    output: Mapped[str] = mapped_column(Text)
    error: Mapped[str] = mapped_column(Text)  # empty if the call worked
    latency_ms: Mapped[float]
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(14, 6))


class AgentOrder(Base):
    """Mock orders for the refund agent."""

    __tablename__ = "agent_orders"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    customer_name: Mapped[str] = mapped_column(Text)
    item: Mapped[str] = mapped_column(Text)
    amount_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(Text)  # delivered or on_the_way
    delivered_days_ago: Mapped[int | None]  # a fixed number, so that the demo data never expires


class AgentRefund(Base):
    __tablename__ = "agent_refunds"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("agent_orders.id"), unique=True)  # one refund per order
    amount_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShadowResult(Base):
    """The same request answered by the live model and by a candidate."""

    __tablename__ = "shadow_results"

    request_id: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    route: Mapped[str] = mapped_column(Text)
    question: Mapped[str] = mapped_column(Text)
    live_model: Mapped[str] = mapped_column(Text)
    live_answer: Mapped[str] = mapped_column(Text)
    live_latency_ms: Mapped[float]
    live_cost_inr: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    shadow_model: Mapped[str] = mapped_column(Text)
    shadow_answer: Mapped[str] = mapped_column(Text)
    shadow_latency_ms: Mapped[float]
    shadow_cost_inr: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    shadow_error: Mapped[str] = mapped_column(Text)  # empty if the call worked
