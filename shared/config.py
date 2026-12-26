"""All settings come from environment variables. See .env.example."""

from pydantic_settings import BaseSettings, SettingsConfigDict

# Redis streams: gateway -> worker
TRACE_STREAM = "traces"
SHADOW_STREAM = "shadow_jobs"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato"
    redis_url: str = "redis://localhost:6379/0"
    usd_to_inr: float = 90.0

    enabled_providers: str = "groq,gemini"
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"

    # Used by the control plane.
    admin_password: str = ""
    session_secret: str = ""
    site_address: str = ":80"

    # Used by the worker and the agent, which call the gateway like any other team.
    gateway_url: str = "http://localhost/v1"
    eval_runner_api_key: str = ""
    agent_api_key: str = ""

    # Used by the MCP server.
    mcp_api_key: str = ""

    mock_provider_enabled: bool = False
    eval_hooks_enabled: bool = False
    # Anyone can create eval teams, each with its own budget. This is the limit for all of them together.
    eval_teams_budget_inr: float = 2000.0

    def uses_https(self) -> bool:
        """Caddy serves HTTPS when SITE_ADDRESS is a domain, and plain HTTP when it is ":80"."""
        return not self.site_address.startswith((":", "http://"))

    def provider_names(self) -> list[str]:
        """The real providers. The mock is deliberately never listed."""
        return [name.strip() for name in self.enabled_providers.split(",") if name.strip()]


settings = Settings()
