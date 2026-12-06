"""Offline startup diagnostics: static codes only, no database connection."""
import builtins
import logging
import traceback
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
from fastapi import FastAPI

from app import database
from app.api import lifespan

SECRET = "synthetic-sensitive-marker-not-for-logs"
URL = f"postgresql+psycopg://synthetic:{SECRET}@localhost/db?sslmode=verify-full&channel_binding=require"


@pytest.fixture(autouse=True)
def offline_configuration(monkeypatch):
    import socket
    def no_network(*args, **kwargs):
        pytest.fail("Network access forbidden in configuration tests")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(psycopg, "connect", no_network)
    for name in list(database.os.environ):
        if name.startswith("PG"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("API_ALLOWED_USER_ID", "1")
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("DATABASE_SSL_ROOT_CERT", str(Path(__file__)))
    # Only parameter preparation is under test; no connection or CA handshake.
    monkeypatch.setattr(database, "create_async_engine", Mock())


def assert_safe_failure(code):
    with pytest.raises(database.DatabaseConfigurationError) as caught:
        database.create_database_engine()
    error = caught.value
    assert database.database_configuration_code(error) == code
    rendered = "".join(traceback.format_exception(error))
    assert SECRET not in rendered and URL not in rendered
    assert error.__suppress_context__


@pytest.mark.parametrize("uri,code", [
    ("", "DB_URL_MISSING"),
    (SECRET, "DB_URL_INVALID"),
    (URL.replace("localhost", "localhost:not-a-port"), "DB_URL_INVALID"),
    (URL.replace(f"synthetic:{SECRET}", "synthetic:"), "DB_URL_COMPONENTS"),
    (URL + "&options=" + SECRET, "DB_QUERY_KEYS"),
    (URL + "&sslmode=verify-full", "DB_QUERY_REPEATED"),
    (URL.replace("verify-full", SECRET), "DB_SSLMODE"),
    (URL.replace("channel_binding=require", "channel_binding=" + SECRET), "DB_CHANNEL_BINDING"),
    (URL.replace("+psycopg", "+unknown"), "DB_DRIVER_UNSUPPORTED"),
    ("postgresql://synthetic:synthetic@localhost/db", "DB_PRODUCTION_DRIVER"),
    (URL.replace("+psycopg", ""), "DB_ASYNCPG_BINDING"),
    ("postgresql://synthetic:synthetic@localhost/db?sslmode=verify-full", "DB_ASYNCPG_SSLMODE"),
])
def test_url_failure_codes(monkeypatch, uri, code):
    monkeypatch.setenv("DATABASE_URL", uri)
    assert_safe_failure(code)


@pytest.mark.parametrize("value,code", [("", "DB_CA_MISSING"), (SECRET, "DB_CA_NOT_FILE")])
def test_ca_codes(monkeypatch, value, code):
    monkeypatch.setenv("DATABASE_SSL_ROOT_CERT", value)
    assert_safe_failure(code)


def test_pg_override_code(monkeypatch):
    monkeypatch.setenv("PGHOST", SECRET)
    assert_safe_failure("DB_PG_OVERRIDE")


@pytest.mark.parametrize("stage,code", [
    ("import", "DB_PSYCOPG_IMPORT"),
    ("version_read", "DB_LIBPQ_CHECK"),
    ("version_old", "DB_LIBPQ_VERSION"),
    ("ca_check", "DB_CA_CHECK"),
    ("engine_import", "DB_ENGINE_IMPORT"),
    ("engine_init", "DB_ENGINE_INIT"),
    ("tls_context", "DB_TLS_CONTEXT"),
])
def test_dependency_failures_are_sanitized(monkeypatch, stage, code):
    failure = Mock(side_effect=RuntimeError(SECRET))
    if stage == "import":
        original = builtins.__import__
        def broken_import(name, *args, **kwargs):
            if name == "psycopg":
                raise RuntimeError(SECRET)
            return original(name, *args, **kwargs)
        monkeypatch.setattr(builtins, "__import__", broken_import)
    elif stage == "version_read":
        monkeypatch.setattr(psycopg.pq, "version", failure)
    elif stage == "version_old":
        monkeypatch.setattr(psycopg.pq, "version", lambda: 160000)
    elif stage == "ca_check":
        monkeypatch.setattr(Path, "is_file", failure)
    elif stage == "engine_import":
        monkeypatch.setattr(database, "create_async_engine", Mock(side_effect=ImportError(SECRET)))
    elif stage == "engine_init":
        monkeypatch.setattr(database, "create_async_engine", failure)
    else:
        monkeypatch.setenv("APP_ENV", "local")
        monkeypatch.setenv("DATABASE_URL", "postgresql://synthetic:synthetic@localhost/db")
        monkeypatch.setattr(database.ssl, "create_default_context", failure)
    assert_safe_failure(code)


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [True, False])
async def test_startup_log_and_exception_hide_secrets(monkeypatch, caplog, capsys, known):
    error = database.DatabaseConfigurationError("DB_ENGINE_INIT") if known else ValueError(URL)
    # Foreign errors can carry arbitrary code attributes; they must not be logged.
    if not known:
        error.code = SECRET
    monkeypatch.setattr("app.api.create_database_engine", Mock(side_effect=error))
    monkeypatch.setenv("ADMIN_USERNAME", "synthetic-admin")
    monkeypatch.setenv("ADMIN_PASSWORD", SECRET)
    monkeypatch.setenv("ADMIN_SESSION_SECRET", SECRET * 2)
    monkeypatch.setenv("APP_PUBLIC_ORIGIN", "https://synthetic.example")
    monkeypatch.setenv("APP_ALLOWED_HOSTS", "synthetic.example")
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.setenv("AI_ENABLED", "false")
    application = FastAPI()
    application.state.production = True
    caplog.set_level(logging.ERROR, logger="app.api")
    expected = "DB_ENGINE_INIT" if known else "DB_CONFIG_UNEXPECTED"
    with pytest.raises(RuntimeError) as caught:
        async with lifespan(application):
            pytest.fail("Startup must fail closed")
    output = capsys.readouterr()
    rendered = caplog.text + output.out + output.err + "".join(traceback.format_exception(caught.value))
    assert expected in caplog.text and expected in str(caught.value)
    assert SECRET not in rendered and URL not in rendered
    assert all(record.exc_info is None for record in caplog.records)


def test_success_retains_tls_pool_and_privacy_options():
    database.create_database_engine()
    args, kwargs = database.create_async_engine.call_args
    assert dict(args[0].query) == {"sslmode": "verify-full", "channel_binding": "require"}
    assert kwargs["hide_parameters"] and not kwargs["echo"]
    assert kwargs["pool_size"] == 2 and kwargs["max_overflow"] == 1
    assert kwargs["connect_args"]["connect_timeout"] == 10


@pytest.mark.skipif(database.os.name != "nt", reason="Windows CA path adaptation only")
def test_windows_ca_adaptation_error_is_static(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(database.os.path, "relpath", Mock(side_effect=ValueError(SECRET)))
        with pytest.raises(database.DatabaseConfigurationError) as caught:
            database.create_database_engine()
    assert caught.value.code == "DB_CA_PATH"
    assert SECRET not in "".join(traceback.format_exception(caught.value))


def test_only_allowlisted_codes_can_be_logged():
    error = database.DatabaseConfigurationError(SECRET)
    assert str(error).startswith("DB_CONFIG_UNEXPECTED:")
    error.code = SECRET
    assert database.database_configuration_code(error) == "DB_CONFIG_UNEXPECTED"
