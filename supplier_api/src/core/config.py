from __future__ import annotations

from pydantic import computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    # Containers get these from Docker Compose; local runs read the repo's own .env.
    model_config = SettingsConfigDict(env_file="../.env", extra="ignore")

    supplier_db_host: str = "localhost"
    supplier_db_port: int = 5474
    supplier_db_name: str = "supplier"
    supplier_db_user: str = "supplier"
    supplier_db_password: str

    supplier_api_key: str
    supplier_admin_key: str
    supplier_webhook_secret: str
    supplier_webhook_url: str = ""

    confirm_after_seconds: int = 5
    ship_after_seconds: int = 30

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_url(self) -> str:
        return URL.create(
            "postgresql+asyncpg",
            username=self.supplier_db_user,
            password=self.supplier_db_password,
            host=self.supplier_db_host,
            port=self.supplier_db_port,
            database=self.supplier_db_name,
        ).render_as_string(hide_password=False)


settings = Settings()  # pyright: ignore[reportCallIssue]
