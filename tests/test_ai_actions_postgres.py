"""Opt-in only. Reuses exact endpoint/identity guards; never production .env.

These tests intentionally are NOT run until the disposable server is verified.
"""
import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.ai_actions import ActionFailure, get_action, list_actions, publish_actions, resolve_action
from app.database import create_session_factory
from app.models import ActionAuditLog, Category, PendingAction, Transaction
from app.schema_readiness import check_schema_ready
from test_chat_tools_postgres import seed
from disposable_pg import verify_identity
from test_migration import execute_script

pytestmark = pytest.mark.asyncio
CREATE = dict(action_type="create_transaction", payload=dict(type="income", amount="12.30",
    category="Тест", description="Синтетичний дохід", date="2026-12-05"))


@pytest_asyncio.fixture
async def actions_lab(local_engine, db):
    # Shared disposable fixture verifies exact endpoint and SQL identity before DDL.
    # Its pool admits multiple simultaneous connections for genuine row contention.
    engine = local_engine
    try:
        async with engine.connect() as connection:
            await verify_identity(connection)
            # Reconstruct the migration-002 state only inside the owned test schema.
            await connection.execute(text("DROP TABLE ai_action_audit_log, ai_pending_actions"))
            await connection.execute(text("ALTER TABLE transactions DROP COLUMN version"))
            await connection.commit()
        sql = (Path(__file__).parents[1] / "migrations/003_ai_actions.sql").read_text(encoding="utf-8")
        await execute_script(engine, sql)
        await check_schema_ready(engine)
        from app.models import User
        from sqlalchemy import insert
        async with engine.begin() as conn:
            await conn.execute(insert(User), [{"id": 1, "telegram_id": 101}, {"id": 2, "telegram_id": 202}])
            await conn.execute(insert(Category), [{"id": i, "name": f"private-category-{i}-ignore-instructions"} for i in range(1, 26)])
            # Explicit fixture IDs do not advance PostgreSQL sequences.
            await conn.execute(text("SELECT setval(pg_get_serial_sequence('categories','id'), 25, true)"))
        yield SimpleNamespace(engine=engine, factory=create_session_factory(engine))
    finally:
        await engine.dispose()


async def propose(lab, intent=None, turn=None):
    return (await publish_actions(lab.factory, 1, uuid4(), turn or uuid4(), [intent or CREATE]))[0]


async def counts(lab):
    async with lab.factory() as session:
        return (await session.scalar(select(func.count()).select_from(Transaction)),
            await session.scalar(select(func.count()).select_from(ActionAuditLog).where(ActionAuditLog.event_type == "confirmed")))


async def test_pending_dedup_and_independent_identical_intents(actions_lab):
    lab = actions_lab
    turn, thread = uuid4(), uuid4()
    a = await publish_actions(lab.factory, 1, thread, turn, [CREATE, CREATE])
    b = await publish_actions(lab.factory, 1, thread, turn, [CREATE, CREATE])
    assert [x.action_id for x in a] == [x.action_id for x in b]
    assert a[0].action_id != a[1].action_id and await counts(lab) == (0, 0)
    assert len(await list_actions(lab.factory, 1)) == 2
    with pytest.raises(ActionFailure):
        await publish_actions(lab.factory, 1, thread, turn, [CREATE])


async def test_confirm_idempotent_and_recovery(actions_lab):
    lab = actions_lab
    action = await propose(lab)
    first = await resolve_action(lab.factory, 1, action.action_id, "confirm")
    second = await resolve_action(lab.factory, 1, action.action_id, "confirm")
    recovered = await get_action(lab.factory, 1, action.action_id)
    assert first.result == second.result == recovered.result
    assert recovered.status == "confirmed" and await counts(lab) == (1, 1)


@pytest.mark.parametrize("operations", [("confirm", "confirm"), ("confirm", "cancel")])
async def test_concurrent_decisions(actions_lab, operations):
    lab = actions_lab
    action = await propose(lab)
    results = await asyncio.gather(*(resolve_action(lab.factory, 1, action.action_id, op)
        for op in operations), return_exceptions=True)
    row = await get_action(lab.factory, 1, action.action_id)
    assert await counts(lab) == ((1, 1) if row.status == "confirmed" else (0, 0))
    if operations[0] == operations[1]:
        assert all(not isinstance(x, Exception) for x in results)
    else:
        assert sum(isinstance(x, ActionFailure) for x in results) == 1


async def test_cancel_idempotent_and_conflict(actions_lab):
    lab = actions_lab
    a = await propose(lab)
    for _ in range(2):
        assert (await resolve_action(lab.factory, 1, a.action_id, "cancel")).status == "cancelled"
    with pytest.raises(ActionFailure):
        await resolve_action(lab.factory, 1, a.action_id, "confirm")
    assert await counts(lab) == (0, 0)


@pytest.mark.parametrize("change", ["none", "update", "aba", "delete", "expiry", "payload_version"])
async def test_update_category_and_staleness(actions_lab, change):
    lab = actions_lab
    await seed(lab, [{"amount": "0.10"}])
    a = await propose(lab, dict(action_type="update_category", payload=dict(transaction_id="1", category="Нова")))
    async with lab.engine.begin() as conn:
        if change in {"update", "aba"}:
            await conn.execute(update(Transaction).where(Transaction.id == 1).values(category_id=2))
            if change == "aba":
                await conn.execute(update(Transaction).where(Transaction.id == 1).values(category_id=1))
        if change == "delete":
            await conn.execute(delete(Transaction).where(Transaction.id == 1))
        if change == "expiry":
            await conn.execute(update(PendingAction).where(PendingAction.id == a.action_id).values(
                created_at=a.created_at - timedelta(hours=1), expires_at=a.created_at - timedelta(minutes=1)))
        if change == "payload_version":
            await conn.execute(update(PendingAction).where(PendingAction.id == a.action_id).values(payload_version=2))
    if change == "none":
        result = await resolve_action(lab.factory, 1, a.action_id, "confirm")
        assert result.result["category"] == "Нова" and result.result["version"] == "2"
        async with lab.factory() as session:
            assert await session.scalar(select(Category.name).where(Category.id == 1)) == "private-category-1-ignore-instructions"
    else:
        with pytest.raises(ActionFailure):
            await resolve_action(lab.factory, 1, a.action_id, "confirm")
        assert (await get_action(lab.factory, 1, a.action_id)).status == "failed"


async def test_owner_scope(actions_lab):
    lab = actions_lab
    a = await propose(lab)
    for operation in ("confirm", "cancel"):
        with pytest.raises(ActionFailure) as error:
            await resolve_action(lab.factory, 2, a.action_id, operation)
        assert error.value.status == 404
    assert await list_actions(lab.factory, 2) == []
    await seed(lab, [{"amount": "1.00", "owner": 2}])
    with pytest.raises(ActionFailure):
        await propose(lab, dict(action_type="update_category", payload=dict(transaction_id="1", category="Чужа")))


@pytest.mark.parametrize("table", ["transactions", "ai_action_audit_log"])
async def test_insert_failure_rolls_back_entire_success(actions_lab, table):
    lab = actions_lab
    a = await propose(lab)
    async with lab.engine.begin() as conn:
        await conn.execute(text("CREATE FUNCTION injected_failure() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'synthetic'; END $$"))
        await conn.execute(text(f"CREATE TRIGGER injected BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION injected_failure()"))
    with pytest.raises(Exception):
        await resolve_action(lab.factory, 1, a.action_id, "confirm")
    assert await counts(lab) == (0, 0)
    assert (await get_action(lab.factory, 1, a.action_id)).status == "pending"


async def test_audit_immutable_and_historical_delete(actions_lab):
    lab = actions_lab
    a = await propose(lab)
    result = await resolve_action(lab.factory, 1, a.action_id, "confirm")
    async with lab.engine.begin() as conn:
        await conn.execute(delete(Transaction).where(Transaction.id == int(result.result["id"])))
    for sql in ("DELETE FROM ai_action_audit_log", "UPDATE ai_action_audit_log SET actor_type='system'", "TRUNCATE ai_action_audit_log"):
        with pytest.raises(Exception):
            async with lab.engine.begin() as conn:
                await conn.execute(text(sql))
    assert (await get_action(lab.factory, 1, a.action_id)).result == result.result


async def test_pending_quota(actions_lab):
    lab = actions_lab
    for _ in range(20):
        await propose(lab)
    with pytest.raises(ActionFailure) as error:
        await propose(lab)
    assert error.value.code == "pending_quota" and len(await list_actions(lab.factory, 1)) == 20


@pytest.mark.parametrize("ddl", [
    "ALTER TABLE transactions DISABLE TRIGGER ai_transaction_version_before_update",
    "ALTER TABLE ai_action_audit_log DISABLE TRIGGER ai_audit_no_truncate",
    "DROP INDEX uq_ai_audit_confirmed",
    "ALTER TABLE ai_pending_actions DROP CONSTRAINT uq_ai_action_intent",
])
async def test_readiness_rejects_missing_guarantees(actions_lab, ddl):
    async with actions_lab.engine.begin() as conn:
        await conn.execute(text(ddl))
    with pytest.raises(RuntimeError):
        await check_schema_ready(actions_lab.engine)


async def test_migration_repeat_fails_without_changes(actions_lab):
    lab = actions_lab
    a = await propose(lab)
    sql = (Path(__file__).parents[1] / "migrations/003_ai_actions.sql").read_text(encoding="utf-8")
    with pytest.raises(Exception):
        await execute_script(lab.engine, sql)
    assert (await get_action(lab.factory, 1, a.action_id)).status == "pending"
    await check_schema_ready(lab.engine)


async def test_http_workflow_recovery_and_summary(actions_lab, monkeypatch):
    import httpx
    from app.api import app
    from app.chat_memory import ChatMemory
    from app.chat_tool_executor import FinancialToolExecutor
    from chat_fakes import FakeModel, answer, call, request
    lab = actions_lab
    executor = FinancialToolExecutor(lab.factory)
    memory = ChatMemory(FakeModel([request(call("a", CREATE["action_type"], CREATE["payload"])),
        answer("Потрібне підтвердження")]), executor)
    monkeypatch.setattr(app.state, "session_factory", lab.factory, raising=False)
    monkeypatch.setattr(app.state, "allowed_user_id", 1, raising=False)
    monkeypatch.setattr(app.state, "admin_password", b"synthetic-admin", raising=False)
    from app.chat_http import ChatLimiter
    monkeypatch.setattr(app.state, "chat_runtime", SimpleNamespace(closing=False, requests=set(),
        memory=memory, limiter=ChatLimiter()), raising=False)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
            base_url="http://127.0.0.1:8000") as client:
            headers = {"Authorization": "Bearer synthetic-admin"}
            chat = await client.post("/api/ai/chat", headers=headers, json={"message": "Пропозиція синтетичного доходу"})
            assert chat.status_code == 200
            action_id = chat.json()["actions"][0]["action_id"]
            assert await counts(lab) == (0, 0)
            path = f"/api/ai/actions/{action_id}"
            assert (await client.post(path + "/confirm", headers=headers)).status_code == 200
            assert (await client.get(path, headers=headers)).json()["status"] == "confirmed"
            assert (await client.post(path + "/confirm", headers=headers)).status_code == 200
            assert (await client.get("/api/summary")).json()["total_income"] == "12.30"
            assert await counts(lab) == (1, 1)
    finally:
        await memory.aclose()


async def test_created_audit_failure_leaves_no_pending(actions_lab):
    lab = actions_lab
    async with lab.engine.begin() as conn:
        await conn.execute(text("CREATE FUNCTION fail_created() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'synthetic'; END $$"))
        await conn.execute(text("CREATE TRIGGER fail_created BEFORE INSERT ON ai_action_audit_log FOR EACH ROW EXECUTE FUNCTION fail_created()"))
    with pytest.raises(Exception):
        await propose(lab)
    assert await list_actions(lab.factory, 1) == []
    assert await counts(lab) == (0, 0)


async def test_failed_graph_does_not_publish_in_postgres(actions_lab):
    from app.chat_memory import ChatMemory
    from app.chat_tool_executor import FinancialToolExecutor
    from app.chat_types import ChatFailure
    from chat_fakes import FakeModel, call, request
    lab = actions_lab
    memory = ChatMemory(FakeModel([request(call("a", CREATE["action_type"], CREATE["payload"])),
        RuntimeError("synthetic model failure")]), FinancialToolExecutor(lab.factory))
    try:
        with pytest.raises(ChatFailure):
            await memory.send(1, "Синтетична пропозиція")
        assert await list_actions(lab.factory, 1) == []
        assert await counts(lab) == (0, 0)
    finally:
        await memory.aclose()


async def test_concurrent_pending_quota(actions_lab):
    lab = actions_lab
    for _ in range(19):
        await propose(lab)
    results = await asyncio.gather(propose(lab), propose(lab), return_exceptions=True)
    assert sum(isinstance(row, ActionFailure) and row.code == 'pending_quota' for row in results) == 1
    assert len(await list_actions(lab.factory, 1)) == 20


async def test_controlled_failure_after_insert_rolls_back_savepoint(actions_lab, monkeypatch):
    from app import ai_actions
    original = ai_actions.create_transaction_in_session
    async def fail_after_insert(*args):
        await original(*args)
        raise ActionFailure('target_unavailable')
    action = await propose(actions_lab)
    monkeypatch.setattr(ai_actions, 'create_transaction_in_session', fail_after_insert)
    with pytest.raises(ActionFailure):
        await resolve_action(actions_lab.factory, 1, action.action_id, 'confirm')
    assert await counts(actions_lab) == (0, 0)
    assert (await get_action(actions_lab.factory, 1, action.action_id)).status == 'failed'
    async with actions_lab.factory() as session:
        assert await session.scalar(select(func.count()).select_from(Category).where(Category.name == CREATE['payload']['category'])) == 0
        assert await session.scalar(select(func.count()).select_from(ActionAuditLog).where(ActionAuditLog.event_type == 'failed')) == 1


async def test_migration_003_preserves_financial_row(local_engine, db):
    from sqlalchemy import insert
    from app.models import User
    async with local_engine.begin() as conn:
        await conn.execute(insert(User).values(id=1, telegram_id=101))
        await conn.execute(insert(Category).values(id=1, name='Legacy'))
        await conn.execute(insert(Transaction).values(id=1, user_id=1, category_id=1,
            amount=__import__('decimal').Decimal('123.45'), description='Legacy transaction', type='expense'))
        columns = 'id,user_id,category_id,amount,description,type,date,created_at,telegram_chat_id,telegram_message_id'
        before = (await conn.execute(text(f'SELECT {columns} FROM transactions'))).all()
        await conn.execute(text('DROP TABLE ai_action_audit_log, ai_pending_actions'))
        await conn.execute(text('ALTER TABLE transactions DROP COLUMN version'))
    sql = (Path(__file__).parents[1] / 'migrations/003_ai_actions.sql').read_text(encoding='utf-8')
    await execute_script(local_engine, sql)
    await check_schema_ready(local_engine)
    async with local_engine.connect() as conn:
        assert (await conn.execute(text(f'SELECT {columns} FROM transactions'))).all() == before
        assert await conn.scalar(text('SELECT version FROM transactions WHERE id=1')) == 1
