import logging

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.core.config import build_database_url, settings

logger = logging.getLogger("erp-api")


def _make_engine(user: str, password: str):
    is_postgres = (settings.DB_BACKEND or "postgres").lower() == "postgres"
    db_url = build_database_url(settings, user=user, password=password)

    engine_kwargs: dict = {
        "pool_size": settings.DB_POOL_SIZE,
        "max_overflow": settings.DB_MAX_OVERFLOW,
        "pool_pre_ping": True,
        "pool_recycle": settings.DB_POOL_RECYCLE_SECONDS,
    }
    if is_postgres:
        engine_kwargs["connect_args"] = {"connect_timeout": settings.DB_CONNECT_TIMEOUT_SECONDS}
    else:
        engine_kwargs["connect_args"] = {"timeout": settings.DB_CONNECT_TIMEOUT_SECONDS}
        engine_kwargs["execution_options"] = {"fast_executemany": True}

    eng = create_engine(db_url, **engine_kwargs)

    @event.listens_for(eng, "connect")
    def _set_timeouts(dbapi_connection, _connection_record):
        timeout_ms = settings.QUERY_TIMEOUT_SEC * 1000
        cursor = dbapi_connection.cursor()
        try:
            if (settings.DB_BACKEND or "postgres").lower() == "postgres":
                cursor.execute(f"SET lock_timeout = '{timeout_ms}ms'")
                cursor.execute(f"SET statement_timeout = '{timeout_ms}ms'")
            else:
                cursor.execute(f"SET LOCK_TIMEOUT {timeout_ms}")
            if not getattr(dbapi_connection, "autocommit", False):
                dbapi_connection.commit()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"Could not set timeouts on connect: {exc}")
        finally:
            cursor.close()

    return eng


engine = _make_engine(settings.DB_USER, settings.DB_PASSWORD)
engine_write = _make_engine(
    settings.DB_WRITE_USER or settings.DB_USER,
    settings.DB_WRITE_PASSWORD or settings.DB_PASSWORD,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
SessionWrite = sessionmaker(bind=engine_write, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_db_write():
    if not settings.ENABLE_WRITES:
        from app.core.errors import AppError

        raise AppError(
            status_code=403,
            code="forbidden",
            message="Writes are disabled",
            details=[{"code": "writes_disabled"}],
        )
    db = SessionWrite()
    try:
        yield db
    finally:
        db.close()
