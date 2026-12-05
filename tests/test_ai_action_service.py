"""Offline service boundary probes; NOT a substitute for PostgreSQL lock tests."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app import ai_actions as service
from app.ai_action_schemas import normalized_payload
from chat_fakes import offline_chat


def setup_service(monkeypatch, status="pending", kind="create_transaction"):
    now = datetime.now(timezone.utc)
    data = dict(type="expense", amount="1.00", category="Тест", description="Тест", date="2026-12-05")
    if kind == "update_category":
        data = dict(transaction_id="7", category="Тест")
    row = SimpleNamespace(id=uuid4(), owner_id=1, thread_id=uuid4(), turn_id=uuid4(),
        intent_index=0, action_type=kind, payload_version=1, payload=normalized_payload(kind, data),
        status=status, before_snapshot=None, result_snapshot=None, result_transaction_id=None,
        target_transaction_id=7 if kind == "update_category" else None,
        expected_transaction_version=1, created_at=now, expires_at=now+timedelta(minutes=30),
        resolved_at=None if status == "pending" else now, error_code=None)
    session = AsyncMock()
    transaction, savepoint = AsyncMock(), AsyncMock()
    session.begin = MagicMock(return_value=transaction)
    session.begin_nested = MagicMock(return_value=savepoint)
    session.scalar.side_effect = [row, now]
    context = AsyncMock()
    context.__aenter__.return_value = session
    factory = MagicMock(return_value=context)
    monkeypatch.setattr(service, "controls", AsyncMock())
    monkeypatch.setattr(service, "audit", AsyncMock())
    result = MagicMock()
    result.model_dump.return_value = dict(id="9", **data)
    helper = AsyncMock(return_value=result)
    monkeypatch.setattr(service, "create_transaction_in_session", helper)
    return row, session, factory, transaction, savepoint, helper


@pytest.mark.asyncio
async def test_confirm_uses_same_session_and_owner_lock(monkeypatch):
    row, session, factory, transaction, savepoint, helper = setup_service(monkeypatch)
    result = await service.resolve_action(factory, 1, row.id, "confirm")
    helper.assert_awaited_once()
    assert helper.await_args.args[:2] == (session, 1)
    sql = str(session.scalar.await_args_list[0].args[0].compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql and "owner_id" in sql
    assert result.status == "confirmed" and result.result["id"] == "9"
    transaction.__aexit__.assert_awaited_once()
    service.audit.assert_awaited_once_with(session, row, "confirmed", "pending")


@pytest.mark.asyncio
@pytest.mark.parametrize("status,op", [("confirmed", "confirm"), ("cancelled", "cancel")])
async def test_terminal_replay_has_no_financial_call_or_duplicate_audit(monkeypatch, status, op):
    row, session, factory, _, _, helper = setup_service(monkeypatch, status)
    assert (await service.resolve_action(factory, 1, row.id, op)).status == status
    helper.assert_not_called()
    service.audit.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["expired", "invalid_payload", "unsupported_version", "stale", "deleted"])
async def test_controlled_failure_exits_savepoint_before_failed_audit(monkeypatch, mode):
    row, session, factory, _, savepoint, helper = setup_service(monkeypatch,
        kind="update_category" if mode in {"stale", "deleted"} else "create_transaction")
    if mode == "expired":
        row.expires_at = row.created_at - timedelta(seconds=1)
    if mode == "invalid_payload":
        row.payload = {"owner_id": 2}
    if mode == "unsupported_version":
        row.payload_version = 2
    if mode == "stale":
        monkeypatch.setattr(service, "target", AsyncMock(return_value=(SimpleNamespace(version=3), {})))
    if mode == "deleted":
        monkeypatch.setattr(service, "target", AsyncMock(side_effect=service.ActionFailure("target_unavailable")))
    async def observe(*args, **kwargs):
        savepoint.__aexit__.assert_awaited_once()
        assert row.status == "failed"
    service.audit.side_effect = observe
    with pytest.raises(service.ActionFailure):
        await service.resolve_action(factory, 1, row.id, "confirm")
    helper.assert_not_called()
    assert row.status == "failed"


@pytest.mark.asyncio
async def test_unknown_commit_is_propagated_without_failed_reclassification(monkeypatch):
    row, session, factory, transaction, _, helper = setup_service(monkeypatch)
    transaction.__aexit__.side_effect = RuntimeError("commit uncertain")
    with pytest.raises(RuntimeError, match="commit uncertain"):
        await service.resolve_action(factory, 1, row.id, "confirm")
    assert row.status == "confirmed"  # In-memory only; service MUST NOT invent failed.
    assert service.audit.await_count == 1
    helper.assert_awaited_once()


@pytest.mark.asyncio
async def test_audit_failure_reaches_outer_rollback(monkeypatch):
    row, session, factory, transaction, _, helper = setup_service(monkeypatch)
    service.audit.side_effect = RuntimeError("audit unavailable")
    with pytest.raises(RuntimeError):
        await service.resolve_action(factory, 1, row.id, "confirm")
    assert transaction.__aexit__.await_args.args[0] is RuntimeError
    assert service.audit.await_count == 1


@pytest.mark.asyncio
async def test_owner_not_found_does_not_run_financial_helper(monkeypatch):
    row, session, factory, _, _, helper = setup_service(monkeypatch)
    session.scalar.side_effect = [None]
    with pytest.raises(service.ActionFailure) as error:
        await service.resolve_action(factory, 2, row.id, "confirm")
    assert error.value.status == 404
    helper.assert_not_called()


@pytest.mark.asyncio
async def test_publish_replays_same_turn_without_inserts(monkeypatch):
    row, session, factory, _, _, _ = setup_service(monkeypatch)
    session.scalar.side_effect = [1]
    found = MagicMock()
    found.all.return_value = [row]
    session.scalars.return_value = found
    result = await service.publish_actions(factory, 1, row.thread_id, row.turn_id,
        [dict(action_type=row.action_type, payload=row.payload)])
    assert result[0].action_id == row.id
    session.add.assert_not_called()
    service.audit.assert_not_called()
    sql = str(session.scalar.await_args.args[0].compile(dialect=postgresql.dialect()))
    assert "FOR NO KEY UPDATE" in sql


@pytest.mark.asyncio
async def test_publish_quota_is_checked_inside_owner_lock(monkeypatch):
    row, session, factory, _, _, _ = setup_service(monkeypatch)
    session.scalar.side_effect = [1, row.created_at, 20]
    found = MagicMock()
    found.all.return_value = []
    session.scalars.return_value = found
    with pytest.raises(service.ActionFailure) as error:
        await service.publish_actions(factory, 1, row.thread_id, row.turn_id,
            [dict(action_type=row.action_type, payload=row.payload)])
    assert error.value.code == "pending_quota"
    session.add.assert_not_called()


@pytest.mark.asyncio
async def test_list_response_obeys_byte_limit(monkeypatch):
    import json
    row, session, factory, _, _, _ = setup_service(monkeypatch)
    row.payload["description"] = "Ж" * 2000
    found = MagicMock()
    found.all.return_value = [row] * 20
    session.scalars.return_value = found
    monkeypatch.setattr(service, "LIST_MAX_BYTES", 10000)
    result = await service.list_actions(factory, 1)
    size = len(json.dumps([r.model_dump(mode="json") for r in result],
        ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert 0 < len(result) < 20 and size <= 10000


@pytest.mark.asyncio
async def test_successful_cancel_never_calls_financial_helper(monkeypatch):
    row, session, factory, _, _, helper = setup_service(monkeypatch)
    assert (await service.resolve_action(factory, 1, row.id, "cancel")).status == "cancelled"
    helper.assert_not_called()
    service.audit.assert_awaited_once_with(session, row, "cancelled", "pending")
