"""Exact lesson-12 lab identity. No environment loading, networking or fallback."""
from sqlalchemy import text
from sqlalchemy.engine import make_url

ENDPOINT = ("127.0.0.1", 55432, "expense_test", "expense_tester")


def approved_url(raw, disposable):
    if disposable != "yes":
        raise ValueError("Explicit disposable opt-in required")
    try:
        url = make_url(raw)
        valid = (url.drivername == "postgresql+asyncpg" and
                 (url.host, url.port, url.database, url.username) == ENDPOINT and
                 bool(url.password) and not url.query)
    except Exception:
        valid = False
    if not valid:
        raise ValueError("Unapproved disposable PostgreSQL endpoint") from None
    return url


async def verify_identity(connection):
    row = (await connection.execute(text("""
        SELECT current_database() AS database, current_user AS username,
        inet_server_port() AS port, current_setting('server_version_num')::integer AS version
    """))).mappings().one()
    if ((row["database"], row["username"], row["port"]) != (ENDPOINT[2], ENDPOINT[3], 5432)
            or not 170000 <= row["version"] < 180000):
        raise ValueError("Unexpected disposable PostgreSQL identity")
    return dict(row)
