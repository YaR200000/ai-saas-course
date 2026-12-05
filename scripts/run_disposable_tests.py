"""Verify the approved container/SQL identity; inject lab credentials only in child memory.

Usage: project-python scripts/run_disposable_tests.py [pytest arguments...]
Never reads .env, prints Docker env, starts containers or touches production DB.
"""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import secrets
import asyncpg
from windows_test_secret import PATH as SECRET_PATH, load as load_secret, save as save_secret

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from disposable_pg import approved_url, verify_identity
from sqlalchemy.engine import URL
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


async def preflight(url, announce=True):
    engine = create_async_engine(url, echo=False, hide_parameters=True)
    try:
        async with engine.connect() as connection:
            identity = await verify_identity(connection)
            if announce:
                print("SQL identity verified:", json.dumps(identity), flush=True)
            public = await connection.scalar(text("""SELECT md5(COALESCE(string_agg(
                table_name || ':' || column_name || ':' || data_type, ',' ORDER BY table_name, ordinal_position), ''))
                FROM information_schema.columns WHERE table_schema='public'"""))
            schemas = tuple((await connection.execute(text("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'expense_test_%' ORDER BY nspname"))).scalars())
            return public, schemas
    finally:
        await engine.dispose()


async def direct_probe(password):
    try:
        connection = await asyncpg.connect(host="127.0.0.1", port=55432,
            database="expense_test", user="expense_tester", password=password, timeout=5)
        try:
            row = await connection.fetchrow("SELECT current_database(), current_user, inet_server_port(), current_setting('server_version_num')::int")
            if tuple(row[:3]) != ("expense_test", "expense_tester", 5432) or not 170000 <= row[3] < 180000:
                raise ValueError("Unexpected SQL identity")
        finally:
            await connection.close()
        return True
    except asyncpg.InvalidPasswordError:
        return False


def repair_password(configured_password):
    # Reconfirm SQL identity using the existing LOCAL trust rule; do not change HBA.
    check = subprocess.run(["docker", "exec", "ai-saas-postgres-test", "psql", "-X", "-w",
        "-U", "expense_tester", "-d", "expense_test", "-Atc",
        "SELECT current_database(),current_user,current_setting('server_version_num')"],
        capture_output=True, text=True, check=True)
    database, role, version = check.stdout.strip().split("|")
    if (database, role) != ("expense_test", "expense_tester") or not 170000 <= int(version) < 180000:
        raise ValueError("Unexpected SQL identity")
    encoded = URL.create("postgresql+asyncpg", host="127.0.0.1", port=55432,
        database=database, username=role, password=configured_password).render_as_string(hide_password=False)
    if approved_url(encoded, "yes").password != configured_password:
        raise ValueError("Password URL roundtrip failed")
    direct_ok = asyncio.run(direct_probe(configured_password))
    print("URL password roundtrip verified; direct-parameter authentication:", direct_ok, flush=True)
    if direct_ok:
        save_secret(configured_password)
        return configured_password
    password = secrets.token_urlsafe(48)
    # psql encrypts the password client-side. No password in argv or SQL text.
    subprocess.run(["docker", "exec", "-i", "ai-saas-postgres-test", "psql", "-X", "-w",
        "-U", role, "-d", database, "-c", "\\password expense_tester"],
        input=password + "\n" + password + "\n", capture_output=True, text=True, check=True)
    save_secret(password)
    if not asyncio.run(direct_probe(password)):
        raise ValueError("New test credential rejected")
    print("Test role password restored via stdin; host authentication verified; DPAPI storage outside repository.", flush=True)
    return password


def main():
    phase = "container_inspection"
    try:
        inspection = subprocess.run(["docker", "inspect", "ai-saas-postgres-test"],
            capture_output=True, check=True, text=True)
        info, = json.loads(inspection.stdout)
        bindings = info["NetworkSettings"]["Ports"]
        if (info["Config"]["Image"] != "postgres:17" or not info["State"]["Running"] or
                bindings != {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "55432"}]}):
            raise ValueError("Unapproved container")
        settings = dict(item.split("=", 1) for item in info["Config"]["Env"] if "=" in item)
        if settings.get("POSTGRES_USER") != "expense_tester" or settings.get("POSTGRES_DB") != "expense_test":
            raise ValueError("Unexpected container database identity")
        secret = settings["POSTGRES_PASSWORD"]
        if "--repair-password" in sys.argv:
            sys.argv.remove("--repair-password")
            phase = "authorized_password_repair"
            secret = repair_password(secret)
        elif SECRET_PATH.exists():
            secret = load_secret()
        elif "EXPENSE_TEST_DATABASE_URL" not in os.environ:
            raise ValueError("Explicit test credentials or protected credential required; Docker Env may be stale")
        phase = "endpoint_validation"
        raw = URL.create("postgresql+asyncpg", host="127.0.0.1", port=55432,
            database="expense_test", username="expense_tester", password=secret).render_as_string(hide_password=False)
        if "EXPENSE_TEST_DATABASE_URL" in os.environ:
            # A persisted volume may have credentials different from Docker Env.
            # Accept only an explicit URL passing the SAME exact endpoint guard.
            raw = os.environ["EXPENSE_TEST_DATABASE_URL"]
            url = approved_url(raw, os.environ.get("EXPENSE_TEST_DB_DISPOSABLE"))
        else:
            url = approved_url(raw, "yes")
        phase = "sql_identity"
        baseline = asyncio.run(preflight(url))
    except Exception as error:
        original = getattr(error, "orig", None)
        code = getattr(original, "sqlstate", None)
        print(f"Disposable preflight failed ({phase}, {type(error).__name__}, sqlstate={code}); details suppressed. No tests started.", flush=True)
        return 1
    env = {key: value for key, value in os.environ.items() if not (
        key in {"DATABASE_URL", "EXPENSE_TEST_DATABASE_URL", "EXPENSE_TEST_DB_DISPOSABLE", "LESSON11_TEST_DATABASE_URL", "BOT_TOKEN"}
        or key.startswith("GEMINI_"))}
    env.update(EXPENSE_TEST_DATABASE_URL=raw, EXPENSE_TEST_DB_DISPOSABLE="yes", PYTHONIOENCODING="utf-8")
    result = subprocess.run([sys.executable, "-m", "pytest", *sys.argv[1:]], cwd=ROOT,
        env=env, capture_output=True, encoding="utf-8", errors="replace")
    for output in (result.stdout, result.stderr):
        print(output.replace(raw, "[REDACTED_URL]").replace(url.password, "[REDACTED]").replace(secret, "[REDACTED]"), end="", flush=True)
    try:
        if asyncio.run(preflight(url, announce=False)) != baseline:
            print("Disposable cleanup/public-schema verification failed; inspect test artifacts.", flush=True)
            return 1
        print("Owned test schemas cleaned; public column metadata unchanged.", flush=True)
    except Exception:
        print("Post-test verification unavailable; details suppressed.", flush=True)
        return 1
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
