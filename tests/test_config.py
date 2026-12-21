from app.core.config import Settings, build_database_url, settings


def test_settings_loaded():
    assert settings.DB_BACKEND == "postgres"
    assert settings.DB_SCHEMA_STYLE == "snake"
    assert settings.DB_PORT == 5432
    assert settings.ENABLE_WRITES is False
    assert settings.ENABLE_DELETE is False
    assert settings.ENABLE_FLOW_TRANSITIONS is False


def test_build_database_url_postgres():
    s = Settings(
        DB_BACKEND="postgres",
        DB_HOST="localhost",
        DB_PORT=5432,
        DB_NAME="erp_db",
        DB_SSLMODE="prefer",
    )
    url = build_database_url(s, user="erp_read", password="secret")
    rendered = url.render_as_string(hide_password=False)
    assert rendered.startswith("postgresql+psycopg://erp_read:secret@localhost:5432/erp_db")
    assert "sslmode=prefer" in rendered


def test_build_database_url_mssql():
    s = Settings(
        DB_BACKEND="mssql",
        DB_HOST="sqlhost",
        DB_PORT=1433,
        DB_NAME="legacy_erp",
        DB_ENCRYPT="yes",
        DB_TRUST_SERVER_CERT="yes",
    )
    url = build_database_url(s, user="sa", password="pw")
    assert isinstance(url, str)
    assert url.startswith("mssql+pyodbc:///?odbc_connect=")
    assert "sqlhost%2C1433" in url
