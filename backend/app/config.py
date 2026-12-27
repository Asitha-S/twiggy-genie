from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://twiggy:twiggy@127.0.0.1:5432/twiggy"
    base_url: str = "http://127.0.0.1:8000"  # public address of this server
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

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""

    @property
    def sqlalchemy_url(self) -> str:
        """Hosts give postgres:// or postgresql:// URLs. SQLAlchemy needs the driver name."""
        _, _, rest = self.database_url.partition("://")
        return f"postgresql+psycopg://{rest}"


settings = Settings()
