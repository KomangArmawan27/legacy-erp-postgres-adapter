import os
import urllib.parse
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


def _resolve_env_file() -> str:
    override = os.environ.get("ENV_FILE")
    if override:
        p = Path(override)
        return str(p if p.is_absolute() else (ROOT_DIR / p))
    return str(ROOT_DIR / ".env")


class Settings(BaseSettings):
    ENV: str = "dev"
    DB_BACKEND: str = "postgres"
    DB_SCHEMA_STYLE: str = "snake"

    DB_HOST: str = ""
    DB_PORT: int = 5432
    DB_NAME: str = ""
    DB_USER: str = ""
    DB_PASSWORD: str = ""
    DB_WRITE_USER: str = ""
    DB_WRITE_PASSWORD: str = ""
    DB_SSLMODE: str = "prefer"

    # SQL Server only (ignored when DB_BACKEND=postgres)
    DB_DRIVER: str = "ODBC Driver 18 for SQL Server"
    DB_ENCRYPT: str = "yes"
    DB_TRUST_SERVER_CERT: str = "yes"

    DB_CONNECT_TIMEOUT_SECONDS: int = 15
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 5
    DB_POOL_RECYCLE_SECONDS: int = 1800

    QUERY_TIMEOUT_SEC: int = 30
    ROW_CAP: int = 1000
    CONFIG_CACHE_TTL_SEC: int = 60
    ENABLE_WRITES: bool = False
    ENABLE_DELETE: bool = False
    ENABLE_FLOW_TRANSITIONS: bool = False
    TRUSTED_PROXY: bool = False
    EDIT_LOCK_FIELD: str = "docflow_seq"
    EDIT_LOCK_VALUE: int = 0

    JWT_PRIVATE_KEY_PATH: str = "./keys/jwt_private.pem"
    JWT_PUBLIC_KEY_PATH: str = "./keys/jwt_public.pem"
    JWT_ACCESS_TTL_MIN: int = 30
    JWT_REFRESH_TTL_DAYS: int = 14
    CORS_ORIGINS: str = ""

    model_config = SettingsConfigDict(
        env_file=_resolve_env_file(),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()


def build_database_url(current_settings: Settings, user: str, password: str) -> URL | str:
    if (current_settings.DB_BACKEND or "postgres").lower() == "postgres":
        query = {"sslmode": current_settings.DB_SSLMODE} if current_settings.DB_SSLMODE else {}
        return URL.create(
            drivername="postgresql+psycopg",
            username=user or None,
            password=password or None,
            host=current_settings.DB_HOST or None,
            port=current_settings.DB_PORT,
            database=current_settings.DB_NAME or None,
            query=query,
        )

    encrypt = "yes" if current_settings.DB_ENCRYPT.lower() in ("yes", "true", "1") else "no"
    trust_cert = (
        "yes" if current_settings.DB_TRUST_SERVER_CERT.lower() in ("yes", "true", "1") else "no"
    )
    odbc_conn_str = (
        f"DRIVER={current_settings.DB_DRIVER};"
        f"SERVER={current_settings.DB_HOST},{current_settings.DB_PORT};"
        f"DATABASE={current_settings.DB_NAME};"
        f"UID={user};PWD={password};"
        f"Encrypt={encrypt};TrustServerCertificate={trust_cert}"
    )
    quoted = urllib.parse.quote_plus(odbc_conn_str)
    return f"mssql+pyodbc:///?odbc_connect={quoted}"


get_sqlalchemy_database_url = build_database_url
