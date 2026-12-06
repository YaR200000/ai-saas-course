import ssl
import os
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker


DB_CONFIGURATION_ERRORS = {
    "DB_URL_MISSING": "DATABASE_URL is missing or empty.",
    "DB_URL_INVALID": "Database URL cannot be parsed.",
    "DB_URL_COMPONENTS": "Required database URL components are missing.",
    "DB_PG_OVERRIDE": "PostgreSQL environment overrides are forbidden.",
    "DB_QUERY_KEYS": "Unexpected database URL parameters.",
    "DB_QUERY_REPEATED": "Repeated database URL parameters.",
    "DB_SSLMODE": "Verified TLS is required.",
    "DB_CHANNEL_BINDING": "Required channel binding must be enforced.",
    "DB_DRIVER_UNSUPPORTED": "Unsupported database URL driver.",
    "DB_PRODUCTION_DRIVER": "Production requires explicit postgresql+psycopg URL.",
    "DB_ASYNCPG_BINDING": "asyncpg cannot enforce required channel binding.",
    "DB_ASYNCPG_SSLMODE": "Expected sslmode=require.",
    "DB_PSYCOPG_IMPORT": "PostgreSQL driver cannot be imported.",
    "DB_LIBPQ_CHECK": "libpq version cannot be determined.",
    "DB_LIBPQ_VERSION": "libpq 17 or newer required.",
    "DB_CA_MISSING": "Explicit trusted DATABASE_SSL_ROOT_CERT file required.",
    "DB_CA_NOT_FILE": "Explicit trusted DATABASE_SSL_ROOT_CERT file required.",
    "DB_CA_CHECK": "Trusted CA path cannot be checked.",
    "DB_CA_PATH": "Trusted CA path cannot be adapted.",
    "DB_TLS_CONTEXT": "TLS context cannot be initialized.",
    "DB_ENGINE_IMPORT": "Database engine driver cannot be loaded.",
    "DB_ENGINE_INIT": "Database engine cannot be initialized.",
    "DB_CONFIG_UNEXPECTED": "Unexpected database configuration failure.",
}


class DatabaseConfigurationError(RuntimeError):
    """Only fixed, allowlisted text may cross the startup logging boundary."""
    def __init__(self, code):
        self.code = code if code in DB_CONFIGURATION_ERRORS else "DB_CONFIG_UNEXPECTED"
        super().__init__(self.code + ": " + DB_CONFIGURATION_ERRORS[self.code])


def database_configuration_code(error):
    # Do not log exception text, repr, type names, attributes of foreign errors,
    # or traceback/context: any of those can contain the connection URI.
    if type(error) is DatabaseConfigurationError and type(error.code) is str:
        if error.code in DB_CONFIGURATION_ERRORS:
            return error.code
    return "DB_CONFIG_UNEXPECTED"


def get_database_url():
    """Read and adapt the Neon connection URL for asyncpg."""
    raw_url = os.getenv("DATABASE_URL", "").strip()

    if not raw_url:
        raise DatabaseConfigurationError("DB_URL_MISSING") from None

    try:
        url = make_url(raw_url)
    except Exception:
        raise DatabaseConfigurationError("DB_URL_INVALID") from None

    if url.drivername == "postgresql+psycopg":
        query = dict(url.query)
        if not all((url.host, url.database, url.username, url.password)):
            raise DatabaseConfigurationError("DB_URL_COMPONENTS") from None
        if any(name.startswith("PG") for name in os.environ):
            raise DatabaseConfigurationError("DB_PG_OVERRIDE") from None
        if set(query) != {"sslmode", "channel_binding"}:
            raise DatabaseConfigurationError("DB_QUERY_KEYS") from None
        if any(isinstance(value, tuple) for value in query.values()):
            raise DatabaseConfigurationError("DB_QUERY_REPEATED") from None
        if query["sslmode"] not in {"require", "verify-full"}:
            raise DatabaseConfigurationError("DB_SSLMODE") from None
        if query["channel_binding"] != "require":
            raise DatabaseConfigurationError("DB_CHANNEL_BINDING") from None
        return url.set(query={"sslmode": "verify-full", "channel_binding": "require"})
    if url.drivername not in ("postgresql", "postgresql+asyncpg"):
        raise DatabaseConfigurationError("DB_DRIVER_UNSUPPORTED") from None

    # Neon uses sslmode=require; asyncpg expects ssl=require.
    query = dict(url.query)
    sslmode = query.pop("sslmode", None)
    channel_binding = query.pop("channel_binding", None)
    if channel_binding not in (None, "disable"):
        # asyncpg 0.32 supports SCRAM-SHA-256, not SCRAM-SHA-256-PLUS.
        # Silently dropping 'require' would violate the caller's security policy.
        raise DatabaseConfigurationError("DB_ASYNCPG_BINDING") from None

    if sslmode is not None:
        if sslmode != "require":
            raise DatabaseConfigurationError("DB_ASYNCPG_SSLMODE") from None
        query["ssl"] = "verify-full"

    return url.set(
        drivername="postgresql+asyncpg",
        query=query,
    )



def connection_options(url):
    if url.drivername == "postgresql+psycopg":
        try:
            import psycopg
        except Exception:
            raise DatabaseConfigurationError("DB_PSYCOPG_IMPORT") from None
        from pathlib import Path
        try:
            compatible = psycopg.pq.version() >= 170000
        except Exception:
            raise DatabaseConfigurationError("DB_LIBPQ_CHECK") from None
        if not compatible:
            raise DatabaseConfigurationError("DB_LIBPQ_VERSION") from None
        root = os.getenv("DATABASE_SSL_ROOT_CERT", "")
        if not root:
            raise DatabaseConfigurationError("DB_CA_MISSING") from None
        try:
            is_file = Path(root).is_file()
        except Exception:
            raise DatabaseConfigurationError("DB_CA_CHECK") from None
        if not is_file:
            raise DatabaseConfigurationError("DB_CA_NOT_FILE") from None
        if os.name == "nt":
            # libpq's Windows file APIs may not open UTF-8 absolute paths.
            # A relative path preserves the same trusted file under Unicode cwd.
            try:
                root = os.path.relpath(root)
            except Exception:
                raise DatabaseConfigurationError("DB_CA_PATH") from None
        return url, {"sslrootcert": root, "connect_timeout": 10,
                     "options": "-c statement_timeout=15000 -c lock_timeout=5000",
                     "prepare_threshold": None}
    query = dict(url.query)
    query.pop("ssl", None)
    try:
        context = ssl.create_default_context()
    except Exception:
        raise DatabaseConfigurationError("DB_TLS_CONTEXT") from None
    return url.set(query=query), {"ssl": context, "timeout": 10, "command_timeout": 15}


async def check_database_connection():
    """Verify the database connection with TLS certificate validation."""
    engine = create_database_engine()
    try:
        async with engine.connect() as connection:
            return (await connection.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await engine.dispose()


def create_database_engine():
    """Create an async SQLAlchemy engine with verified TLS."""
    url = get_database_url()
    if os.getenv("APP_ENV") == "production" and url.drivername != "postgresql+psycopg":
        raise DatabaseConfigurationError("DB_PRODUCTION_DRIVER") from None
    url, arguments = connection_options(url)

    try:
        return create_async_engine(
            url,
            echo=False,
            hide_parameters=True,
            isolation_level="READ COMMITTED",
            connect_args=arguments,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=1,
            pool_timeout=5,
        )
    except ImportError:
        raise DatabaseConfigurationError("DB_ENGINE_IMPORT") from None
    except Exception:
        raise DatabaseConfigurationError("DB_ENGINE_INIT") from None

def create_session_factory(engine):
    """Create a factory for asynchronous database sessions."""
    return async_sessionmaker(
        bind=engine,
        expire_on_commit=False,
        autoflush=False,
    )
