from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://twiggy:twiggy@127.0.0.1:5432/twiggy"
    # Public address of this server. Render sets RENDER_EXTERNAL_URL by itself.
    base_url: str = Field(
        "http://127.0.0.1:8000",
        validation_alias=AliasChoices("BASE_URL", "RENDER_EXTERNAL_URL"),
    )
    port: int = 8000

    delivery_fee_paise: int = 2000  # flat. Dish prices include tax.
    high_value_paise: int = 200_000  # totals above this need HIGH_VALUE
    confirmation_minutes: int = 5

    # Travel assumptions: straight line x 1.3, at 20 km/h.
    road_factor: float = 1.3
    speed_kmh: float = 20
    sim_speed: float = 4  # order status runs this many times faster than real time

    login_limit_per_minute: int = 20
    eval_token_limit_per_minute: int = 300

    # Any OpenAI-compatible API. Only the key is secret.
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    llm_api_key: str = ""
    llm_model: str = "gemini-3.5-flash-lite"
    llm_backup_model: str = "gemini-3.1-flash-lite"  # used when the first is out of quota

    # Genie turns that call the model, per day (IST). These never apply to /mcp.
    genie_turns_per_user: int = 60
    genie_turns_total: int = 1000

    @field_validator(
        "database_url", "base_url", "llm_base_url", "llm_api_key", "llm_model", "llm_backup_model"
    )
    @classmethod
    def clean(cls, value: str) -> str:
        """Pasted values often bring a line break, a space or quotes with them."""
        return value.strip().strip("\"'").strip()

    @property
    def sqlalchemy_url(self) -> str:
        """Hosts give postgres:// or postgresql:// URLs. SQLAlchemy needs the driver name."""
        _, _, rest = self.database_url.partition("://")
        return f"postgresql+psycopg://{rest}"


settings = Settings()
