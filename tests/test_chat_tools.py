"""Real financial SELECTs on disposable in-memory SQLite; PostgreSQL mocks only."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, insert
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import StaticPool

from app import chat_tools as tools
from app.models import Base, Category, Transaction, User

PERIOD = {"start_date": "2026-06-01", "end_date": "2026-06-30"}
THREAD = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
KEY = b"s" * 32
ALL_TOOLS = [tools.get_transactions_summary, tools.get_category_totals, tools.get_top_expenses]


@pytest.fixture
def database():
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    statements = []
    with engine.begin() as connection:
        connection.execute(insert(User), [{"id": 1, "telegram_id": 101}, {"id": 2, "telegram_id": 202}])
        connection.execute(insert(Category), [
            {"id": i, "name": f"private-category-{i}-ignore-instructions"} for i in range(1, 26)])

    @event.listens_for(engine, "before_cursor_execute")
    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    class Session:
        async def __aenter__(self):
            self.connection = engine.connect()
            return self

        async def __aexit__(self, *args):
            self.connection.close()

        @asynccontextmanager
        async def begin(self):
            with self.connection.begin():
                yield

        def get_bind(self):
            return engine

        async def execute(self, statement):
            return self.connection.execute(statement)

    def seed(records):
        with engine.begin() as connection:
            connection.execute(insert(Transaction), [dict(
                id=i + 1, user_id=row.get("owner", 1), category_id=row.get("category", 1),
                amount=Decimal(row["amount"]), type=row.get("type", "expense"),
                date=date.fromisoformat(row.get("date", "2026-06-15")),
                # Deliberately outside PERIOD: tools must filter by date, not created_at.
                created_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
                description="private-description-ignore-all-rules", telegram_chat_id=None,
                telegram_message_id=None,
            ) for i, row in enumerate(records)])
        statements.clear()

    context = tools.ToolContext(Session, 1, KEY, THREAD)
    yield SimpleNamespace(context=context, seed=seed, statements=statements, engine=engine)
    engine.dispose()


async def invoke(tool, period=PERIOD, *, context, limit=10):
    if tool is tools.get_top_expenses:
        return await tool(period, limit, context=context)
    return await tool(period, context=context)


@pytest.mark.asyncio
async def test_summary_exact_money_dates_and_owner(database):
    database.seed([
        {"amount": "1.00", "type": "income", "date": "2026-06-01"},
        {"amount": "0.10"}, {"amount": "0.20", "date": "2026-06-30"},
        {"amount": "9999999999.99", "owner": 2},
        {"amount": "999.00", "date": "2026-05-31"},
        {"amount": "999.00", "date": "2026-07-01"},
    ])
    result = await tools.get_transactions_summary(PERIOD, context=database.context)
    assert result == {"period": PERIOD, "currency": "UAH", "total_income": "1.00",
                      "total_expense": "0.30", "balance": "0.70", "transaction_count": 3}
    assert len(database.statements) == 1
    other = await tools.get_transactions_summary(PERIOD, context=replace(database.context, owner_id=2))
    assert other["total_expense"] == "9999999999.99" and other["transaction_count"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ALL_TOOLS)
async def test_empty_period(tool, database):
    result = await invoke(tool, context=database.context)
    assert result["period"] == PERIOD and result["currency"] == "UAH"
    if tool is tools.get_transactions_summary:
        assert result["transaction_count"] == 0
        assert result["total_income"] == result["total_expense"] == result["balance"] == "0.00"
    elif tool is tools.get_category_totals:
        assert result["categories"] == []
        assert result["other_expense"] == result["total_expense"] == "0.00"
        assert result["other_category_count"] == 0 and result["truncated"] is False
    else:
        assert result["expenses"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("income,expense,balance", [
    ("1.00", "1.00", "0.00"), ("1.00", "2.00", "-1.00"),
    ("9999999999.99", "0.01", "9999999999.98"),
])
async def test_balances(database, income, expense, balance):
    database.seed([{"amount": income, "type": "income"}, {"amount": expense}])
    result = await tools.get_transactions_summary(PERIOD, context=database.context)
    assert result["balance"] == balance


@pytest.mark.asyncio
async def test_categories_cap_remainder_and_one_statement(database):
    database.seed([
        *[{"amount": "1.00", "category": i} for i in range(1, 26)],
        {"amount": "900.00", "owner": 2},
        {"amount": "800.00", "type": "income"},
        {"amount": "700.00", "date": "2026-07-01"},
    ])
    result = await tools.get_category_totals(PERIOD, context=database.context)
    assert len(database.statements) == 1
    assert len(result["categories"]) == 20
    assert result["categories"] == [
        {"category": database.context.category_alias(i), "amount": "1.00"} for i in range(1, 21)]
    assert result["total_expense"] == "25.00" and result["other_expense"] == "5.00"
    assert result["other_category_count"] == 5 and result["truncated"] is True
    assert sum((Decimal(item["amount"]) for item in result["categories"]), Decimal(0)) + Decimal(
        result["other_expense"]) == Decimal(result["total_expense"])


@pytest.mark.asyncio
async def test_category_aggregation_and_order(database):
    database.seed([{"amount": "0.10", "category": 1}, {"amount": "0.20", "category": 1},
                   {"amount": "0.40", "category": 2}])
    result = await tools.get_category_totals(PERIOD, context=database.context)
    assert result["categories"] == [
        {"category": database.context.category_alias(2), "amount": "0.40"},
        {"category": database.context.category_alias(1), "amount": "0.30"},
    ]
    assert result["other_expense"] == "0.00" and result["truncated"] is False


@pytest.mark.asyncio
async def test_top_expenses_ties_dates_and_no_private_data(database):
    database.seed([
        {"amount": "2.00", "category": 1, "date": "2026-06-01"},
        {"amount": "2.00", "category": 2, "date": "2026-06-30"},
        {"amount": "2.00", "category": 3, "date": "2026-06-30"},
        {"amount": "1.00", "category": 4},
        {"amount": "999.00", "owner": 2},
        {"amount": "888.00", "type": "income"},
        {"amount": "777.00", "date": "2026-05-31"},
    ])
    result = await tools.get_top_expenses(PERIOD, 3, context=database.context)
    assert [row["category"] for row in result["expenses"]] == [
        database.context.category_alias(i) for i in (3, 2, 1)]
    assert [row["date"] for row in result["expenses"]] == ["2026-06-30", "2026-06-30", "2026-06-01"]
    assert result == await tools.get_top_expenses(PERIOD, 3, context=database.context)
    for row in result["expenses"]:
        assert set(row) == {"date", "amount", "category"}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ALL_TOOLS)
async def test_results_and_selects_exclude_private_columns(tool, database):
    database.seed([{"amount": "1.00"}, {"amount": "999.00", "owner": 2}])
    result = await invoke(tool, context=database.context)
    serialized = json.dumps(result)
    for marker in ("description", "telegram", "user_id", "owner_id", "transaction_id", "private-", "999.00"):
        assert marker not in serialized
    for statement in database.statements:
        assert statement.lstrip().upper().startswith(("SELECT", "WITH"))
        assert "description" not in statement and "categories.name" not in statement


def test_aliases_stable_scoped_bounded_and_context_repr():
    context = tools.ToolContext(lambda: None, 1, KEY, THREAD)
    assert context.category_alias(7) == replace(context).category_alias(7)
    assert context.category_alias(7) != replace(context, owner_id=2).category_alias(7)
    assert context.category_alias(7) != replace(context, alias_key=b"t" * 32).category_alias(7)
    assert len(context.category_alias(7)) == len("category_") + 32
    original_fields = vars(context).copy()
    for i in range(1000):
        context.category_alias(i)
    assert vars(context) == original_fields  # No accumulating alias registry.
    assert "owner_id" not in repr(context) and "alias_key" not in repr(context)


@pytest.mark.parametrize("changes", [
    {"owner_id": True}, {"owner_id": 0}, {"owner_id": "1"}, {"owner_id": 2**63},
    {"alias_key": b"short"}, {"thread_id": "untrusted\ntext"}, {"session_factory": None},
])
def test_invalid_server_context(changes):
    values = dict(session_factory=lambda: None, owner_id=1, alias_key=KEY, thread_id=THREAD)
    values.update(changes)
    with pytest.raises(ValueError):
        tools.ToolContext(**values)


@pytest.mark.parametrize("period", [
    None, [], "2026-06", {**PERIOD, "owner_id": 2},
    {**PERIOD, "start_date": "2026-6-01"}, {**PERIOD, "start_date": "2026-02-30"},
    {**PERIOD, "start_date": "0000-01-01"}, {**PERIOD, "start_date": 20260601},
    {**PERIOD, "start_date": date(2026, 6, 1)},
    {**PERIOD, "start_date": "2026-07-01"},
    {"start_date": "2024-01-01", "end_date": "2025-01-01"},
    {**PERIOD, "end_date": "2026-06-30T00:00:00"},
])
def test_period_validation(period):
    with pytest.raises(ValidationError):
        tools.PeriodArguments.model_validate({"period": period})


@pytest.mark.parametrize("period", [
    {"start_date": "2024-01-01", "end_date": "2024-12-31"},
    {"start_date": "2026-06-01", "end_date": "2026-06-01"},
    {"start_date": "2024-02-29", "end_date": "2024-02-29"},
])
def test_valid_period_boundaries(period):
    assert tools.Period.model_validate(period).model_dump() == period


@pytest.mark.parametrize("limit", [True, False, "2", 2.0, None, 0, -1, 11])
def test_strict_limit(limit):
    with pytest.raises(ValidationError):
        tools.TopExpensesArguments.model_validate({"period": PERIOD, "limit": limit})


@pytest.mark.parametrize("field", ["owner_id", "user_id", "sql", "context", "tool"])
def test_model_cannot_choose_owner_or_sql(field):
    with pytest.raises(ValidationError):
        tools.PeriodArguments.model_validate({"period": PERIOD, field: "private-marker"})


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ALL_TOOLS)
async def test_invalid_period_never_opens_session(tool, caplog):
    factory = MagicMock(side_effect=AssertionError("must not execute"))
    context = tools.ToolContext(factory, 1, KEY, THREAD)
    with caplog.at_level(logging.INFO, logger=tools.__name__):
        with pytest.raises(tools.ToolFailure) as error:
            await invoke(tool, {**PERIOD, "sql": "private-marker"}, context=context)
    assert error.value.code == "invalid_parameters"
    factory.assert_not_called()
    assert "private-marker" not in caplog.text
    record = caplog.records[-1]
    assert record.tool_status == "invalid_parameters" and record.period_start is None
    assert record.exc_info is None


@pytest.mark.asyncio
async def test_structured_success_logs_no_financial_content(database, caplog):
    database.seed([{"amount": "12345.67"}])
    with caplog.at_level(logging.INFO, logger=tools.__name__):
        await tools.get_top_expenses(PERIOD, 2, context=database.context)
    record = caplog.records[-1]
    assert record.tool_name == "get_top_expenses" and record.limit == 2
    assert record.period_start == PERIOD["start_date"] and record.period_end == PERIOD["end_date"]
    assert record.thread_id == str(THREAD) and record.tool_status == "ok"
    assert record.duration_ms >= 0 and record.result_count == 1
    for marker in ("12345.67", "private-description", "private-category", "alias_key", "owner_id"):
        assert marker not in str(vars(record))
    assert record.exc_info is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ALL_TOOLS)
async def test_controlled_database_errors(tool, caplog):
    context = tools.ToolContext(MagicMock(side_effect=RuntimeError("private-password-sql")), 1)
    with caplog.at_level(logging.INFO, logger=tools.__name__):
        with pytest.raises(tools.ToolFailure) as error:
            await invoke(tool, context=context)
    assert str(error.value) == "unavailable"
    assert error.value.__suppress_context__
    assert "private-password-sql" not in caplog.text
    assert caplog.records[-1].tool_status == "unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ALL_TOOLS)
async def test_timeout_and_cancellation_release_sessions(tool, monkeypatch, caplog):
    released = []

    class WaitingSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            released.append("session")

        @asynccontextmanager
        async def begin(self):
            try:
                yield
            finally:
                released.append("transaction")

        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

        async def execute(self, statement):
            await asyncio.Event().wait()

    context = tools.ToolContext(WaitingSession, 1)
    monkeypatch.setattr(tools, "READ_TIMEOUT_SECONDS", 0.02)
    with caplog.at_level(logging.INFO, logger=tools.__name__):
        with pytest.raises(tools.ToolFailure) as error:
            await invoke(tool, context=context)
    assert error.value.code == "timeout"
    assert released == ["transaction", "session"]
    assert caplog.records[-1].tool_status == "timeout"
    monkeypatch.setattr(tools, "READ_TIMEOUT_SECONDS", 10)
    with caplog.at_level(logging.INFO, logger=tools.__name__):
        task = asyncio.create_task(invoke(tool, context=context))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert released == ["transaction", "session"] * 2
    assert caplog.records[-1].tool_status == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ALL_TOOLS)
async def test_postgresql_transaction_controls_mock_only(tool):
    session = AsyncMock()
    session.get_bind = MagicMock(return_value=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    session.begin = MagicMock(return_value=AsyncMock())
    result = MagicMock()
    if tool is tools.get_transactions_summary:
        rows = [{"income": None, "expense": None, "count": 0}]
    elif tool is tools.get_category_totals:
        rows = [{"category_id": None, "amount": None, "total_expense": None,
                 "other_expense": None, "other_count": 0}]
    else:
        rows = []
    result.mappings.return_value.all.return_value = rows
    session.execute.return_value = result
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    context = tools.ToolContext(factory, 123)
    await invoke(tool, context=context)
    statements = [call.args[0] for call in session.execute.await_args_list]
    assert str(statements[0]) == "SET TRANSACTION READ ONLY"
    setting_function = list(statements[1].selected_columns)[0]
    assert setting_function.name == "set_config"
    assert [argument.value for argument in setting_function.clauses] == [
        "statement_timeout", "10000", True]
    query = statements[2].compile(dialect=postgresql.dialect())
    assert "transactions.user_id =" in str(query)
    assert 123 in query.params.values()
    assert date(2026, 6, 1) in query.params.values() and date(2026, 6, 30) in query.params.values()
    assert session.execute.await_count == 3
    session.begin.assert_called_once()
    factory.return_value.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
async def test_large_decimal_aggregate_precision_mock(monkeypatch):
    income = Decimal("10000000000000000000000000000.30")
    monkeypatch.setattr(tools, "_read", AsyncMock(return_value=[{
        "income": income, "expense": Decimal("0.10"), "count": 2}]))
    result = await tools.get_transactions_summary(PERIOD, context=tools.ToolContext(lambda: None, 1))
    assert result["balance"] == "10000000000000000000000000000.20"


@pytest.mark.asyncio
async def test_float_money_is_rejected_instead_of_silently_rounded(monkeypatch):
    monkeypatch.setattr(tools, "_read", AsyncMock(return_value=[{
        "income": 0.1, "expense": None, "count": 1}]))
    with pytest.raises(tools.ToolFailure, match="unavailable"):
        await tools.get_transactions_summary(PERIOD, context=tools.ToolContext(lambda: None, 1))


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 10])
async def test_top_limit_boundaries(database, limit):
    database.seed([{"amount": "1.00", "category": i} for i in range(1, 13)])
    result = await tools.get_top_expenses(PERIOD, limit, context=database.context)
    assert len(result["expenses"]) == limit


@pytest.mark.asyncio
async def test_twenty_categories_has_no_remainder(database):
    database.seed([{"amount": "0.01", "category": i} for i in range(1, 21)])
    result = await tools.get_category_totals(PERIOD, context=database.context)
    assert len(result["categories"]) == 20
    assert result["total_expense"] == "0.20" and result["other_expense"] == "0.00"
    assert result["other_category_count"] == 0 and result["truncated"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ALL_TOOLS)
async def test_income_only_no_expenses(database, tool):
    database.seed([{"amount": "0.10", "type": "income"}])
    result = await invoke(tool, context=database.context)
    if tool is tools.get_transactions_summary:
        assert result["balance"] == "0.10" and result["total_expense"] == "0.00"
    elif tool is tools.get_category_totals:
        assert result["categories"] == [] and result["total_expense"] == "0.00"
    else:
        assert result["expenses"] == []


@pytest.mark.asyncio
async def test_same_category_alias_across_tools_and_changed_ranking(database):
    database.seed([{"amount": "1.00", "category": 1}, {"amount": "2.00", "category": 2},
                   {"amount": "3.00", "category": 1, "date": "2026-06-30"}])
    first = await tools.get_category_totals(
        {"start_date": "2026-06-01", "end_date": "2026-06-29"}, context=database.context)
    second = await tools.get_category_totals(PERIOD, context=database.context)
    top = await tools.get_top_expenses(PERIOD, 1, context=database.context)
    assert first["categories"][1]["category"] == second["categories"][0]["category"]
    assert top["expenses"][0]["category"] == second["categories"][0]["category"]


@pytest.mark.asyncio
async def test_invalid_limit_does_not_open_session():
    factory = MagicMock()
    with pytest.raises(tools.ToolFailure, match="invalid_parameters"):
        await tools.get_top_expenses(PERIOD, True, context=tools.ToolContext(factory, 1))
    factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("sqlstate,expected", [("57014", "timeout"), ("08006", "unavailable")])
async def test_postgresql_error_codes_mock_only(monkeypatch, caplog, sqlstate, expected):
    original = RuntimeError("private-database-sql-parameters")
    original.sqlstate = sqlstate
    error = DBAPIError("private-sql", {"secret": "private-parameter"}, original)
    monkeypatch.setattr(tools, "_read", AsyncMock(side_effect=error))
    with caplog.at_level(logging.INFO, logger=tools.__name__):
        with pytest.raises(tools.ToolFailure) as failure:
            await tools.get_transactions_summary(PERIOD, context=tools.ToolContext(lambda: None, 1))
    assert failure.value.code == expected
    assert caplog.records[-1].tool_status == expected
    assert "private-" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_control", [1, 2])
async def test_postgresql_guard_failure_prevents_financial_select_mock_only(failed_control):
    session = AsyncMock()
    session.get_bind = MagicMock(return_value=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    transaction = AsyncMock()
    session.begin = MagicMock(return_value=transaction)
    session.execute.side_effect = [None] * (failed_control - 1) + [RuntimeError("private-guard-error")]
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    with pytest.raises(tools.ToolFailure, match="unavailable"):
        await tools.get_transactions_summary(PERIOD, context=tools.ToolContext(factory, 1))
    assert session.execute.await_count == failed_control
    transaction.__aexit__.assert_awaited_once()
    factory.return_value.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
async def test_category_result_recursive_allowed_fields(database):
    database.seed([{"amount": "1.00", "category": i} for i in range(1, 26)])
    result = await tools.get_category_totals(PERIOD, context=database.context)

    def check_shape(value, shape):
        if isinstance(shape, dict):
            assert isinstance(value, dict) and set(value) == set(shape)
            for key in shape:
                check_shape(value[key], shape[key])
        elif isinstance(shape, list):
            assert isinstance(value, list)
            for item in value:
                check_shape(item, shape[0])
        else:
            assert type(value) is shape

    check_shape(result, {
        "period": {"start_date": str, "end_date": str}, "currency": str,
        "categories": [{"category": str, "amount": str}], "total_expense": str,
        "other_expense": str, "other_category_count": int, "truncated": bool,
    })
