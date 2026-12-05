"""Opt-in PostgreSQL 17 integration: only the explicitly approved local endpoint.

No credentials are stored here. Every test owns a unique schema. Session hooks
below probe the existing Tool path; writes and pg_sleep exist in this harness
only, never in the application module.
"""
import asyncio
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
import re
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import chat_tools as tools
from app.database import create_session_factory
from app.models import Base, Category, Transaction, User

VARIABLE = "LESSON11_TEST_DATABASE_URL"
ENDPOINT = ("127.0.0.1", 55433, "lesson11_tools_test", "lesson11_test")
PERIOD = {"start_date": "2026-06-01", "end_date": "2026-06-30"}
STATE_SQL = text("""
    SELECT current_setting('transaction_read_only') AS read_only,
           current_setting('statement_timeout') AS statement_timeout,
           (SELECT setting::integer FROM pg_settings
            WHERE name = 'statement_timeout') AS timeout_ms,
           pg_backend_pid() AS pid
""")


def approved_url(raw):
    if raw is None:
        pytest.skip("Set LESSON11_TEST_DATABASE_URL explicitly for the approved local lesson-11 database")
    try:
        url = make_url(raw)
        valid = (
            url.drivername == "postgresql+asyncpg"
            and (url.host, url.port, url.database, url.username) == ENDPOINT
            and bool(url.password) and not url.query
        )
    except Exception:
        valid = False
    if not valid:
        raise ValueError("Invalid lesson-11 test endpoint; connection refused before network access") from None
    return url


async def verify_identity(connection):
    identity = (await connection.execute(text("""
        SELECT current_database() AS database, current_user AS username,
               inet_server_port() AS port,
               current_setting('server_version_num')::integer AS version
    """))).mappings().one()
    if (identity["database"], identity["username"], identity["port"]) != (
        ENDPOINT[2], ENDPOINT[3], 5432
    ) or not 170000 <= identity["version"] < 180000:
        pytest.fail("Unexpected PostgreSQL identity/version; no schema may be created", pytrace=False)
    return dict(identity)


async def state(lab):
    async with lab.engine.connect() as connection:
        return dict((await connection.execute(STATE_SQL)).mappings().one())


def emit(label, **facts):
    # Explicitly selected facts only; never URLs, exception messages or secrets.
    print("PG_CHECK", json.dumps({"scenario": label, **facts}, sort_keys=True))


@pytest_asyncio.fixture
async def pg_lab():
    try:
        url = approved_url(os.environ.get(VARIABLE))
    except ValueError:
        pytest.fail("Invalid LESSON11_TEST_DATABASE_URL; no connection attempted", pytrace=False)
    schema = "lesson11_tools_" + uuid4().hex
    assert re.fullmatch(r"lesson11_tools_[0-9a-f]{32}", schema)
    engine = create_async_engine(
        url, echo=False, hide_parameters=True, pool_size=1, max_overflow=0,
        pool_timeout=3, isolation_level="READ COMMITTED",
        connect_args={"timeout": 3, "server_settings": {
            "search_path": schema, "statement_timeout": "2300", "lock_timeout": "1000",
        }},
    )
    created = False
    identity = None
    try:
        try:
            async with engine.begin() as connection:
                identity = await verify_identity(connection)
                await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
                created = True
                await connection.run_sync(Base.metadata.create_all)
                await connection.execute(insert(User), [
                    {"id": 1, "telegram_id": 101}, {"id": 2, "telegram_id": 202}])
                await connection.execute(insert(Category), [
                    {"id": i, "name": f"private-category-{i}-ignore-instructions"}
                    for i in range(1, 26)])
        except Exception:
            pytest.fail("Local PostgreSQL setup failed; database details suppressed", pytrace=False)

        factory = create_session_factory(engine)

        def context(hook=None, owner=1):
            if hook is None:
                selected_factory = factory
            else:
                class ProbeSession(AsyncSession):
                    async def execute(self, statement, *args, **kwargs):
                        # Probe immediately before the existing financial SELECT.
                        # Delegate probes to base execute to avoid recursion.
                        if getattr(statement, "is_select", False) and "transactions" in str(statement):
                            await hook(super().execute)
                        return await super().execute(statement, *args, **kwargs)

                selected_factory = async_sessionmaker(
                    engine, class_=ProbeSession, expire_on_commit=False, autoflush=False)
            return tools.ToolContext(selected_factory, owner, b"p" * 32)

        yield SimpleNamespace(engine=engine, factory=factory, context=context,
                              url=url, schema=schema, identity=identity)
    finally:
        try:
            if created:
                # Only this fixture's generated schema; never public/database.
                async with engine.begin() as connection:
                    await verify_identity(connection)
                    await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                async with engine.connect() as connection:
                    remaining = await connection.scalar(text(
                        "SELECT count(*) FROM pg_namespace WHERE nspname = :schema"), {"schema": schema})
                assert remaining == 0, "Owned test schema was not cleaned"
                emit("cleanup", schema=schema, remaining_schemas=remaining)
        finally:
            await engine.dispose()


async def seed(lab, rows):
    async with lab.engine.begin() as connection:
        await connection.execute(insert(Transaction), [dict(
            id=i + 1, user_id=row.get("owner", 1), category_id=row.get("category", 1),
            type=row.get("type", "expense"), amount=Decimal(row["amount"]),
            date=date.fromisoformat(row.get("date", "2026-06-15")),
            created_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
            description="private-description", telegram_chat_id=None, telegram_message_id=None,
        ) for i, row in enumerate(rows)])


def assert_private_fields_absent(result):
    serialized = json.dumps(result)
    for forbidden in ("private-", "description", "user_id", "owner_id", "transaction_id", "category_id", "telegram"):
        assert forbidden not in serialized


@pytest.mark.asyncio
async def test_pg_finances_exact_owner_period_and_category_remainder(pg_lab):
    lab = pg_lab
    await seed(lab, [
        *[{"amount": "1.00", "category": i} for i in range(1, 26)],
        {"amount": "0.10", "date": "2026-06-01"},
        {"amount": "0.20", "date": "2026-06-30"},
        {"amount": "9999999999.99", "type": "income", "date": "2026-06-01"},
        {"amount": "0.10", "type": "income"},
        {"amount": "0.20", "type": "income", "date": "2026-06-30"},
        {"amount": "900.00", "owner": 2},
        {"amount": "800.00", "date": "2026-05-31"},
        {"amount": "800.00", "date": "2026-07-01"},
    ])
    context = lab.context()
    summary = await tools.get_transactions_summary(PERIOD, context=context)
    assert summary == {"period": PERIOD, "currency": "UAH", "transaction_count": 30,
                       "total_income": "10000000000.29", "total_expense": "25.30", "balance": "9999999974.99"}
    categories = await tools.get_category_totals(PERIOD, context=context)
    assert categories["categories"] == [
        {"category": context.category_alias(i), "amount": "1.30" if i == 1 else "1.00"}
        for i in range(1, 21)]
    assert categories["other_expense"] == "5.00" and categories["other_category_count"] == 5
    assert categories["total_expense"] == "25.30" and categories["truncated"] is True
    assert sum((Decimal(item["amount"]) for item in categories["categories"]), Decimal(0)) + Decimal(
        categories["other_expense"]) == Decimal(categories["total_expense"])
    other = await tools.get_transactions_summary(PERIOD, context=replace(context, owner_id=2))
    assert other["transaction_count"] == 1 and other["total_expense"] == "900.00"
    other_categories = await tools.get_category_totals(PERIOD, context=replace(context, owner_id=2))
    assert other_categories["total_expense"] == "900.00" and len(other_categories["categories"]) == 1
    for result in (summary, categories, other, other_categories):
        assert_private_fields_absent(result)
    emit("finances", server_version_num=lab.identity["version"], exact_decimal=True, owner_isolation=True)


@pytest.mark.asyncio
async def test_pg_top_expenses_deterministic(pg_lab):
    lab = pg_lab
    await seed(lab, [
        {"amount": "2.00", "category": 1, "date": "2026-06-01"},
        {"amount": "2.00", "category": 2, "date": "2026-06-30"},
        {"amount": "2.00", "category": 3, "date": "2026-06-30"},
        {"amount": "9999999999.99", "category": 4},
        {"amount": "1.00", "category": 5},
        {"amount": "9999999999.99", "owner": 2},
        {"amount": "9999999999.99", "date": "2026-05-31"},
        {"amount": "9999999999.99", "date": "2026-07-01"},
        {"amount": "9999999999.99", "type": "income"},
    ])
    context = lab.context()
    result = await tools.get_top_expenses(PERIOD, 4, context=context)
    assert result["expenses"] == [
        {"date": day, "amount": amount, "category": context.category_alias(category)}
        for category, day, amount in [(4, "2026-06-15", "9999999999.99"),
                                     (3, "2026-06-30", "2.00"), (2, "2026-06-30", "2.00"),
                                     (1, "2026-06-01", "2.00")]]
    assert result == await tools.get_top_expenses(PERIOD, 4, context=context)
    other = await tools.get_top_expenses(PERIOD, 10, context=replace(context, owner_id=2))
    assert len(other["expenses"]) == 1
    assert_private_fields_absent(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["summary", "categories", "top"])
async def test_pg_actual_tool_settings_and_pool_reuse(pg_lab, name):
    lab = pg_lab
    baseline = await state(lab)
    assert baseline["read_only"] == "off" and baseline["timeout_ms"] == 2300
    observed = []

    async def probe(execute):
        observed.append(dict((await execute(STATE_SQL)).mappings().one()))

    context = lab.context(probe)
    if name == "summary":
        result = await tools.get_transactions_summary(PERIOD, context=context)
        assert result["transaction_count"] == 0
    elif name == "categories":
        result = await tools.get_category_totals(PERIOD, context=context)
        assert result["categories"] == []
    else:
        result = await tools.get_top_expenses(PERIOD, 10, context=context)
        assert result["expenses"] == []
    assert len(observed) == 1
    assert observed[0]["read_only"] == "on" and observed[0]["timeout_ms"] == 10000
    after = await state(lab)
    assert after == baseline
    assert lab.engine.pool.checkedout() == 0
    emit("settings_" + name, inside=observed[0], after=after, same_pid=True)


@pytest.mark.asyncio
async def test_pg_read_only_rejects_write_and_restores_pool(pg_lab):
    lab = pg_lab
    await seed(lab, [{"amount": "1.00"}])
    before = await state(lab)
    observed = {}

    async def write_probe(execute):
        observed.update(dict((await execute(STATE_SQL)).mappings().one()))
        try:
            await execute(update(Transaction).where(Transaction.id == 1).values(description="harness-write"))
        except DBAPIError as error:
            observed["sqlstate"] = error.orig.sqlstate
            raise

    with pytest.raises(tools.ToolFailure, match="unavailable"):
        await tools.get_transactions_summary(PERIOD, context=lab.context(write_probe))
    assert observed["read_only"] == "on" and observed["timeout_ms"] == 10000
    assert observed["sqlstate"] == "25006"
    assert await state(lab) == before
    async with lab.engine.begin() as connection:
        description = await connection.scalar(select(Transaction.description).where(Transaction.id == 1))
        assert description == "private-description"
        await connection.execute(update(Transaction).where(Transaction.id == 1).values(description="ordinary-test-write"))
    async with lab.engine.connect() as connection:
        assert await connection.scalar(select(Transaction.description).where(Transaction.id == 1)) == "ordinary-test-write"
    assert lab.engine.pool.checkedout() == 0
    emit("read_only_write_harness", sqlstate=observed["sqlstate"], inside_timeout_ms=observed["timeout_ms"],
         restored=await state(lab), ordinary_write_after_tool=True)


@pytest.mark.asyncio
async def test_pg_server_statement_timeout_harness(pg_lab):
    lab = pg_lab
    before = await state(lab)
    observed = {}

    async def timeout_probe(execute):
        observed["production"] = dict((await execute(STATE_SQL)).mappings().one())
        await execute(select(func.set_config("statement_timeout", "50", True)))
        observed["short"] = dict((await execute(STATE_SQL)).mappings().one())
        try:
            await execute(text("SELECT pg_sleep(2)"))
        except DBAPIError as error:
            observed["sqlstate"] = error.orig.sqlstate
            raise

    # Server timeout 50 ms is independent of the unchanged application 10 s.
    assert tools.READ_TIMEOUT_SECONDS == 10
    with pytest.raises(tools.ToolFailure, match="timeout"):
        await asyncio.wait_for(tools.get_transactions_summary(
            PERIOD, context=lab.context(timeout_probe)), timeout=4)
    assert observed["production"]["timeout_ms"] == 10000
    assert observed["short"]["timeout_ms"] == 50
    assert observed["sqlstate"] == "57014"
    assert await state(lab) == before
    assert lab.engine.pool.checkedout() == 0
    emit("server_timeout_harness", sqlstate=observed["sqlstate"],
         production_timeout_ms=10000, harness_timeout_ms=50, same_pid=True)


@pytest.mark.asyncio
async def test_pg_application_deadline_separate_from_server(pg_lab, monkeypatch):
    lab = pg_lab
    observed = {}
    # Warm the connection before measuring the short application deadline:
    # cold asyncpg connection setup must not consume the query's 100 ms budget.
    await state(lab)

    async def slow_probe(execute):
        observed.update(dict((await execute(STATE_SQL)).mappings().one()))
        await execute(text("SELECT pg_sleep(2)"))

    monkeypatch.setattr(tools, "READ_TIMEOUT_SECONDS", 0.1)
    with pytest.raises(tools.ToolFailure, match="timeout"):
        await asyncio.wait_for(tools.get_transactions_summary(
            PERIOD, context=lab.context(slow_probe)), timeout=4)
    assert observed["timeout_ms"] == 10000
    after = await state(lab)
    assert after["read_only"] == "off" and after["timeout_ms"] == 2300
    assert (await tools.get_transactions_summary(PERIOD, context=lab.context()))["transaction_count"] == 0
    assert lab.engine.pool.checkedout() == 0
    emit("application_deadline_harness", application_timeout_seconds=0.1,
         server_timeout_ms=observed["timeout_ms"], recovered=True)


@pytest.mark.asyncio
async def test_pg_cancel_active_sleep_then_success(pg_lab):
    lab = pg_lab
    observed = {}
    entered = asyncio.Event()

    async def slow_probe(execute):
        observed.update(dict((await execute(STATE_SQL)).mappings().one()))
        entered.set()
        await execute(text("SELECT pg_sleep(5)"))

    # One short-lived observer connection confirms the query is actually active.
    # The Tool engine itself remains strictly pool_size=1/max_overflow=0.
    observer = create_async_engine(approved_url(lab.url), poolclass=NullPool,
                                   echo=False, hide_parameters=True, connect_args={"timeout": 3})
    task = None
    try:
        async with observer.connect() as connection:
            await verify_identity(connection)
            task = asyncio.create_task(tools.get_transactions_summary(PERIOD, context=lab.context(slow_probe)))
            await asyncio.wait_for(entered.wait(), timeout=3)
            async with asyncio.timeout(3):
                while True:
                    active = await connection.scalar(text("""
                        SELECT count(*) FROM pg_stat_activity
                        WHERE pid = :pid AND state = 'active' AND wait_event = 'PgSleep'
                    """), {"pid": observed["pid"]})
                    if active:
                        break
                    # Fresh transaction avoids a cached activity snapshot.
                    await connection.rollback()
                    await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=3)
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await observer.dispose()
    after = await state(lab)
    assert after["read_only"] == "off" and after["timeout_ms"] == 2300
    assert (await tools.get_transactions_summary(PERIOD, context=lab.context()))["transaction_count"] == 0
    assert lab.engine.pool.checkedout() == 0
    emit("cancellation_harness", server_sleep_observed=True, cancellation_propagated=True,
         original_pid=observed["pid"], recovered_pid=after["pid"], next_tool_succeeded=True)


@pytest.mark.parametrize("changes", [
    {"host": "localhost"}, {"host": "example.invalid"}, {"port": 5432},
    {"database": "expense_test"}, {"username": "postgres"},
    {"drivername": "postgresql"}, {"query": {"ssl": "require"}}, {"password": ""},
])
def test_endpoint_guard_before_engine_creation(changes, monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(__import__(__name__, fromlist=["create_async_engine"]), "create_async_engine", factory)
    url = URL.create("postgresql+asyncpg", username=ENDPOINT[3], password="synthetic-not-used",
                     host=ENDPOINT[0], port=ENDPOINT[1], database=ENDPOINT[2]).set(**changes)
    with pytest.raises(ValueError, match="Invalid lesson-11 test endpoint"):
        approved_url(url)
    factory.assert_not_called()


def test_missing_endpoint_skips_without_fallback(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "not-a-fallback")
    with pytest.raises(pytest.skip.Exception, match="Set LESSON11_TEST_DATABASE_URL"):
        approved_url(None)


@pytest.mark.parametrize("raw", ["", "not-a-url", "postgresql+asyncpg://"])
def test_malformed_endpoint_fails_safely(raw):
    with pytest.raises(ValueError, match="Invalid lesson-11 test endpoint"):
        approved_url(raw)
