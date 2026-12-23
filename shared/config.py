"""All settings come from environment variables. See .env.example."""

from pydantic_settings import BaseSettings, SettingsConfigDict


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

    mock_provider_enabled: bool = False
    eval_hooks_enabled: bool = False

    def provider_names(self) -> list[str]:
        """The real providers. The mock is deliberately never listed."""
        return [name.strip() for name in self.enabled_providers.split(",") if name.strip()]


settings = Settings()
