from functools import lru_cache
from typing import Self

from dotenv import find_dotenv, load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, SecretStr, field_validator, model_validator
from sqlalchemy import URL


def load_environment() -> None:
    env_file = find_dotenv(usecwd=True)
    if env_file:
        load_dotenv(env_file, override=False)


load_environment()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_name: str = "Flipside API"
    api_v1_prefix: str = "/api/v1"
    postgres_host: str = ""
    postgres_port: int = 5432
    postgres_db: str = ""
    postgres_user: str = ""
    postgres_password: SecretStr = SecretStr("")
    redis_url: str = ""
    ai_service_url: str = ""
    ai_service_timeout_seconds: float = Field(default=30.0, gt=0)
    ai_enroll_timeout_seconds: float = Field(default=120.0, gt=0)
    ai_analyze_timeout_seconds: float = Field(default=1800.0, gt=0)
    ai_extract_timeout_seconds: float = Field(default=540.0, gt=0)
    ai_memory_chunks_timeout_seconds: float = Field(default=180.0, gt=0)
    ai_ask_timeout_seconds: float = Field(default=300.0, gt=0)
    s3_endpoint_url: str = ""
    s3_region: str = ""
    s3_bucket: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: SecretStr = SecretStr("")
    voice_recording_max_bytes: int = Field(default=1024 * 1024 * 1024, gt=0)
    voice_enroll_max_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    image_max_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    image_url_expire_seconds: int = Field(default=3600, gt=0)
    voice_analysis_max_attempts: int = Field(default=3, gt=0)
    voice_analysis_retry_base_seconds: float = Field(default=30.0, gt=0)
    voice_analysis_busy_max_wait_seconds: float = Field(default=3600.0, gt=0)
    memory_ingest_max_attempts: int = Field(default=3, gt=0, le=20)
    memory_ingest_retry_base_seconds: float = Field(default=30.0, gt=0)
    jwt_secret_key: SecretStr = SecretStr("")
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=60, gt=0)
    smtp_host: str = ""
    smtp_port: int = Field(default=587, gt=0, le=65535)
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from_email: str = ""
    smtp_from_name: str = "Flipside"
    smtp_timeout_seconds: float = Field(default=10.0, gt=0)
    email_code_expire_seconds: int = Field(default=600, gt=0)
    email_code_resend_cooldown_seconds: int = Field(default=60, gt=0)
    email_code_max_attempts: int = Field(default=5, gt=0)
    email_verified_expire_seconds: int = Field(default=1800, gt=0)
    email_recipient_daily_limit: int = Field(default=10, gt=0)
    email_daily_send_limit: int = Field(default=250, gt=0)
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: SecretStr = SecretStr("")
    livekit_token_expire_seconds: int = Field(default=600, gt=0)
    livekit_invite_expire_seconds: int = Field(default=86400, gt=0)
    find_id_phone_daily_limit: int = Field(default=5, gt=0)
    find_id_ip_hourly_limit: int = Field(default=20, gt=0)

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_secret_key(cls, secret_key: SecretStr) -> SecretStr:
        value = secret_key.get_secret_value()
        if value and len(value.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 bytes")
        return secret_key

    @model_validator(mode="after")
    def validate_postgres_settings(self) -> Self:
        values = {
            "POSTGRES_HOST": self.postgres_host,
            "POSTGRES_DB": self.postgres_db,
            "POSTGRES_USER": self.postgres_user,
            "POSTGRES_PASSWORD": self.postgres_password.get_secret_value(),
        }

        if any(values.values()) and not all(values.values()):
            missing = [name for name, value in values.items() if not value]
            raise ValueError(
                f"Incomplete PostgreSQL configuration: {', '.join(missing)}"
            )
        return self

    @model_validator(mode="after")
    def validate_s3_settings(self) -> Self:
        values = {
            "S3_ENDPOINT_URL": self.s3_endpoint_url,
            "S3_BUCKET": self.s3_bucket,
            "S3_ACCESS_KEY_ID": self.s3_access_key_id,
            "S3_SECRET_ACCESS_KEY": self.s3_secret_access_key.get_secret_value(),
        }

        if any(values.values()) and not all(values.values()):
            missing = [name for name, value in values.items() if not value]
            raise ValueError(
                f"Incomplete object storage configuration: {', '.join(missing)}"
            )
        return self

    @model_validator(mode="after")
    def validate_smtp_settings(self) -> Self:
        values = {
            "SMTP_HOST": self.smtp_host,
            "SMTP_USERNAME": self.smtp_username,
            "SMTP_PASSWORD": self.smtp_password.get_secret_value(),
            "SMTP_FROM_EMAIL": self.smtp_from_email,
        }

        if any(values.values()) and not all(values.values()):
            missing = [name for name, value in values.items() if not value]
            raise ValueError(
                f"Incomplete SMTP configuration: {', '.join(missing)}"
            )
        return self

    @model_validator(mode="after")
    def validate_livekit_settings(self) -> Self:
        secret = self.livekit_api_secret.get_secret_value()
        values = {
            "LIVEKIT_URL": self.livekit_url,
            "LIVEKIT_API_KEY": self.livekit_api_key,
            "LIVEKIT_API_SECRET": secret,
        }

        if any(values.values()) and not all(values.values()):
            missing = [name for name, value in values.items() if not value]
            raise ValueError(
                f"Incomplete LiveKit configuration: {', '.join(missing)}"
            )
        if secret and len(secret.encode("utf-8")) < 32:
            raise ValueError("LIVEKIT_API_SECRET must be at least 32 bytes")
        return self

    @property
    def livekit_configured(self) -> bool:
        return bool(self.livekit_api_key)

    @property
    def s3_configured(self) -> bool:
        return bool(self.s3_bucket)

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host)

    @property
    def database_url(self) -> URL | None:
        password = self.postgres_password.get_secret_value()

        if not any(
            (
                self.postgres_host,
                self.postgres_db,
                self.postgres_user,
                password,
            )
        ):
            return None

        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.postgres_user,
            password=password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

@lru_cache
def get_settings() -> Settings:
    return Settings()
