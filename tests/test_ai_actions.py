"""Offline action contracts, HTTP boundary and real graph admission; no DB/network."""
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.ai_action_schemas import action_payload, normalized_payload
from app.chat_memory import ChatMemory
from app.chat_tool_executor import FinancialToolExecutor
from app.chat_types import ChatFailure, ExecutionContext, ToolCall
from chat_fakes import FakeModel, answer, call, offline_chat, request
from test_transactions_api import client

CREATE = dict(type="expense", amount="0.10", category=" Кава ", description="Ранкова кава", date="2026-12-05")
UPDATE = dict(transaction_id="9007199254740993", category="Продукти")


@pytest.mark.parametrize("name,data", [("create_transaction", CREATE), ("update_category", UPDATE)])
def test_valid_normalized_contract(name, data):
    assert normalized_payload(name, data)["category"] == data["category"].strip()


@pytest.mark.parametrize("patch", [dict(amount=0.1), dict(amount=True), dict(amount="0"),
    dict(amount="NaN"), dict(amount="1.001"), dict(amount="10000000000.00"),
    dict(type="transfer"), dict(category=" "), dict(description="\x00"),
    dict(date="2026-02-30"), dict(owner_id=2), dict(sql="DELETE FROM transactions")])
def test_create_rejects_invalid(patch):
    with pytest.raises((ValidationError, ValueError)):
        action_payload("create_transaction", {**CREATE, **patch})


@pytest.mark.parametrize("value", [1, True, "0", "-1", "01", "9223372036854775808", "1;DELETE"])
def test_update_id_strict(value):
    with pytest.raises(ValidationError):
        action_payload("update_category", {**UPDATE, "transaction_id": value})


@pytest.mark.parametrize("version", [0, 2, "1", True])
def test_unknown_contract_version(version):
    with pytest.raises(ValueError):
        action_payload("create_transaction", CREATE, version)


@pytest.mark.asyncio
@pytest.mark.parametrize("name,data", [("create_transaction", CREATE), ("update_category", UPDATE)])
async def test_action_tool_has_no_database_access(name, data):
    factory = AsyncMock(side_effect=AssertionError("No database access allowed"))
    executor = FinancialToolExecutor(factory)
    result = await executor.execute(ToolCall(id="a", name=name, arguments=data),
        ExecutionContext(1, uuid4(), b"x" * 32))
    assert result.data == {"proposal_only": True, "requires_user_confirmation": True}
    factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_only_successful_workflow_publishes_intents(failure):
    executor = FinancialToolExecutor(AsyncMock(side_effect=AssertionError("no financial DB")))
    executor.publish = AsyncMock(return_value=[])
    model = FakeModel([request(call("a", "create_transaction", CREATE),
                               call("b", "update_category", UPDATE)),
                       RuntimeError("synthetic failure") if failure else answer("Потрібне підтвердження")])
    memory = ChatMemory(model, executor)
    try:
        if failure:
            with pytest.raises(ChatFailure):
                await memory.send(1, "Створити пропозиції")
            executor.publish.assert_not_awaited()
        else:
            result = await memory.send(1, "Створити пропозиції")
            args = executor.publish.await_args.args
            assert args[0] == 1 and args[1] == result.thread_id
            assert len(args[3]) == 2 and args[3][0]["payload"]["amount"] == "0.10"
    finally:
        await memory.aclose()


@pytest.mark.asyncio
async def test_chat_confirmation_text_cannot_execute():
    executor = FinancialToolExecutor(AsyncMock(side_effect=AssertionError("no database")))
    executor.publish = AsyncMock()
    memory = ChatMemory(FakeModel([answer("Підтвердіть окремою кнопкою")]), executor)
    await memory.send(1, "підтверджую")
    executor.publish.assert_not_called()
    await memory.aclose()


@pytest.mark.parametrize("method,suffix", [("get", ""), ("get", "/not-a-uuid"),
    ("post", "/not-a-uuid/confirm"), ("post", "/not-a-uuid/cancel")])
def test_action_auth_precedes_validation(client, method, suffix):
    from app.api import app
    app.state.admin_password = b"synthetic-admin"
    assert getattr(client, method)("/api/ai/actions" + suffix).status_code == 401


@pytest.mark.parametrize("operation", ["confirm", "cancel"])
def test_action_rejects_any_body_and_owner_query(client, monkeypatch, operation):
    from app.api import app
    app.state.admin_password = b"synthetic-admin"
    resolve = AsyncMock()
    monkeypatch.setattr("app.ai_action_http.resolve_action", resolve)
    path = f"/api/ai/actions/{uuid4()}/{operation}"
    headers = {"Authorization": "Bearer synthetic-admin"}
    assert client.post(path, json={}, headers=headers).status_code == 422
    assert client.post(path + "?owner_id=2", headers=headers).status_code == 422
    resolve.assert_not_awaited()


def test_missing_foreign_and_uncertain_commit_http(client, monkeypatch):
    from app.api import app
    from app.ai_actions import ActionFailure
    app.state.admin_password = b"synthetic-admin"
    headers = {"Authorization": "Bearer synthetic-admin"}
    path = f"/api/ai/actions/{uuid4()}"
    monkeypatch.setattr("app.ai_action_http.get_action", AsyncMock(side_effect=ActionFailure("action_not_found", 404)))
    res = client.get(path, headers=headers)
    assert res.status_code == 404 and res.headers["cache-control"] == "no-store"
    monkeypatch.setattr("app.ai_action_http.resolve_action", AsyncMock(side_effect=RuntimeError("private SQL")))
    res = client.post(path + "/confirm", headers=headers)
    assert res.status_code == 503 and res.json()["detail"]["outcome_unknown"] is True
    assert "private" not in res.text


def test_http_recovery_returns_server_contract_and_scope(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.api import app
    from app.ai_action_schemas import ActionResponse
    app.state.admin_password = b"synthetic-admin"
    headers = {"Authorization": "Bearer synthetic-admin"}
    now = datetime.now(timezone.utc)
    row = ActionResponse(action_id=uuid4(), action_type="create_transaction", status="confirmed",
        payload_version=1, payload=normalized_payload("create_transaction", CREATE), before=None,
        result={"id": "9007199254740993"}, created_at=now, expires_at=now+timedelta(minutes=30),
        resolved_at=now, error_code=None)
    getter = AsyncMock(return_value=row)
    monkeypatch.setattr("app.ai_action_http.get_action", getter)
    res = client.get(f"/api/ai/actions/{row.action_id}", headers=headers)
    assert res.status_code == 200 and res.json()["status"] == "confirmed"
    assert res.json()["result"]["id"] == "9007199254740993"
    assert getter.await_args.args[1] == 1
    assert res.headers["cache-control"] == "no-store"
    assert client.get(f"/api/ai/actions/{row.action_id}",
        headers={**headers, "Origin": "https://foreign.example"}).status_code == 403


def test_action_prompt_requires_explicit_external_confirmation():
    from app.chat_prompt import SYSTEM_INSTRUCTION
    from app.gemini_chat_client import tool_declarations
    assert "явний transaction_id" in SYSTEM_INSTRUCTION
    assert "не є підтвердженням" in SYSTEM_INSTRUCTION
    assert all(item.name not in {"confirm", "cancel", "delete_transaction"} for item in tool_declarations())
