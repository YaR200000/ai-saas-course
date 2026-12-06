import ssl
import os
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker


def get_database_url():
    """Read and adapt the Neon connection URL for asyncpg."""
    raw_url = os.getenv("DATABASE_URL", "").strip()

    if not raw_url:
        raise RuntimeError("DATABASE_URL is missing or empty.")

    url = make_url(raw_url)

    if url.drivername == "postgresql+psycopg":
        query = dict(url.query)
        if (not all((url.host, url.database, url.username, url.password))
                or any(name.startswith("PG") for name in os.environ)
                or set(query) != {"sslmode", "channel_binding"}
                or query["sslmode"] not in {"require", "verify-full"}
                or query["channel_binding"] != "require"):
            raise RuntimeError("psycopg requires verified TLS and required channel binding.")
        return url.set(query={"sslmode": "verify-full", "channel_binding": "require"})
    if url.drivername not in ("postgresql", "postgresql+asyncpg"):
        raise RuntimeError("Unsupported database URL driver.")

    # Neon uses sslmode=require; asyncpg expects ssl=require.
    query = dict(url.query)
    sslmode = query.pop("sslmode", None)
    channel_binding = query.pop("channel_binding", None)
    if channel_binding not in (None, "disable"):
        # asyncpg 0.32 supports SCRAM-SHA-256, not SCRAM-SHA-256-PLUS.
        # Silently dropping 'require' would violate the caller's security policy.
        raise RuntimeError("asyncpg cannot enforce channel binding; an approved libpq driver is required.")

    if sslmode is not None:
        if sslmode != "require":
            raise RuntimeError("Expected sslmode=require.")
        query["ssl"] = "verify-full"

    return url.set(
        drivername="postgresql+asyncpg",
        query=query,
    )



def connection_options(url):
    if url.drivername == "postgresql+psycopg":
        import psycopg
        from pathlib import Path
        if psycopg.pq.version() < 170000:
            raise RuntimeError("libpq 17 or newer required")
        root = os.getenv("DATABASE_SSL_ROOT_CERT", "")
        if not root or not Path(root).is_file():
            raise RuntimeError("Explicit trusted DATABASE_SSL_ROOT_CERT file required")
        if os.name == "nt":
            # libpq's Windows file APIs may not open UTF-8 absolute paths.
            # A relative path preserves the same trusted file under Unicode cwd.
            root = os.path.relpath(root)
        return url, {"sslrootcert": root, "connect_timeout": 10,
                     "options": "-c statement_timeout=15000 -c lock_timeout=5000",
                     "prepare_threshold": None}
    query = dict(url.query)
    query.pop("ssl", None)
    return url.set(query=query), {"ssl": ssl.create_default_context(), "timeout": 10, "command_timeout": 15}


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
        raise RuntimeError("Production requires explicit postgresql+psycopg URL")
    url, arguments = connection_options(url)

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

def create_session_factory(engine):
    """Create a factory for asynchronous database sessions."""
    return async_sessionmaker(
        bind=engine,
        expire_on_commit=False,
        autoflush=False,
    )
