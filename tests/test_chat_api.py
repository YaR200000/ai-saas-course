"""HTTP + lifespan + real graph/executor/SQLite; SDK MockTransport, no services."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from starlette.requests import Request

from app.api import app, lifespan
from app.chat_http import ChatLimiter, ChatLimited, ChatRuntime, chat_endpoint
from app.chat_memory import ChatMemory
from app.chat_types import ChatFailure, ChatLimits
from chat_fakes import FakeExecutor, FakeModel, PERIOD, answer, offline_chat, settled
from test_chat_tools import database
from test_gemini_chat_client import transport_factory, response

URL = "/api/ai/chat"
AUTH = {"Authorization": "Bearer synthetic-admin"}


@pytest_asyncio.fixture
async def api(monkeypatch, database, transport_factory):
    database.seed([{"amount": "0.10"}, {"amount": "0.20"}, {"amount": "999.00", "owner": 2}])
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        last = body["contents"][-1]["parts"]
        if "functionResponse" in last[0]:
            total = last[0]["functionResponse"]["response"]["total_expense"]
            return httpx.Response(200, json=response(parts=[{"text": "Витрати " + total}]))
        return httpx.Response(200, json=response(parts=[{"functionCall": {
            "name": "get_transactions_summary", "args": {"period": PERIOD}}}]))

    adapter = transport_factory(handler)
    engine = AsyncMock()
    monkeypatch.setenv("API_ALLOWED_USER_ID", "1")
    monkeypatch.setenv("ADMIN_PASSWORD", "synthetic-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-key")
    monkeypatch.setattr("app.api.create_database_engine", lambda: engine)
    monkeypatch.setattr("app.api.check_schema_ready", AsyncMock())
    monkeypatch.setattr("app.api.create_session_factory", lambda _: database.context.session_factory)
    monkeypatch.setattr("app.api.GeminiClient", lambda *args: SimpleNamespace(aclose=AsyncMock()))
    monkeypatch.setattr("app.gemini_chat_client.GeminiChatClient", lambda *args: adapter)
    async with lifespan(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 40000)),
                                     base_url="http://127.0.0.1:8000", headers=AUTH) as client:
            yield client, bodies
    engine.dispose.assert_awaited_once()
    assert app.state.chat_runtime.memory._closed
    assert app.state.chat_runtime.cleanup_task.done()


@pytest.mark.asyncio
async def test_http_real_cycle_continuation_isolation(api):
    client, bodies = api
    first = await client.post(URL, json={"message": "Підсумок за червень 2026"})
    assert first.status_code == 200 and first.json()["answer"] == "Витрати 0.30"
    thread = first.json()["thread_id"]
    second = await client.post(URL, json={"message": "А витрати?", "thread_id": thread})
    assert second.status_code == 200 and second.json()["thread_id"] == thread
    assert len(bodies[2]["contents"]) == 5
    third = await client.post(URL, json={"message": "Новий"})
    assert third.status_code == 200 and third.json()["thread_id"] != thread
    assert len(bodies[4]["contents"]) == 1
    assert first.headers["cache-control"] == "no-store"
    assert "999.00" not in json.dumps(bodies)
    assert (await client.get("/api/summary")).status_code == 200
    assert (await client.get("/api/transactions")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{}, {"message": ""}, {"message": "  "}, {"message": 1},
    {"message": "x" * 4001}, {"message": "x", "owner_id": 2},
    {"message": "x", "system_prompt": "bypass"}, {"message": "x", "thread_id": "wrong"},
    {"message": "x", "model": "other"}, {"message": "x", "tools": []}])
async def test_strict_http_contract(api, payload):
    client, bodies = api
    result = await client.post(URL, json=payload)
    assert result.status_code == 422 and result.json()["detail"]["code"] == "invalid_request"
    assert result.headers["cache-control"] == "no-store" and not bodies


@pytest.mark.asyncio
async def test_auth_before_body_consumption():
    async def forbidden_receive():
        raise AssertionError("unauthorized body must not be consumed")
    application = SimpleNamespace(state=SimpleNamespace(admin_password=b"synthetic-admin"))
    request = Request({"type": "http", "app": application, "headers": []}, forbidden_receive)
    result = await chat_endpoint(request)
    assert result.status_code == 401
    assert result.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
async def test_auth_local_body_and_missing_configuration(api):
    client, bodies = api
    assert (await client.post(URL, content="{", headers={"Authorization": "Bearer wrong"})).status_code == 401
    forbidden = await client.post(URL, json={"message": "x"}, headers={"Origin": "http://foreign.invalid"})
    assert forbidden.status_code == 403 and forbidden.json()["detail"]["code"] == "forbidden"
    async def chunks():
        for _ in range(34):
            yield b"x" * 1024
    large = await client.post(URL, content=chunks(), headers={"Content-Type": "application/json", "Content-Length": "1"})
    assert large.status_code == 413 and large.json()["detail"]["code"] == "request_too_large"
    assert (await client.post(URL, content="{", headers={"Content-Type": "application/json"})).status_code == 422
    memory = app.state.chat_runtime.memory
    app.state.chat_runtime.memory = None
    try:
        unavailable = await client.post(URL, json={"message": "x"})
        assert unavailable.status_code == 503 and unavailable.json()["detail"]["code"] == "chat_unavailable"
    finally:
        app.state.chat_runtime.memory = memory
    assert not bodies


@pytest.mark.asyncio
async def test_unknown_foreign_expired_same_response(api):
    client, _ = api
    memory = app.state.chat_runtime.memory
    foreign = await memory.create_thread(2)
    expired = await memory.create_thread(1)
    memory._dialogues[expired].last_seen -= 1801
    responses = [await client.post(URL, json={"message": "x", "thread_id": str(thread)})
                 for thread in (uuid4(), foreign, expired)]
    assert all(r.status_code == 404 for r in responses)
    assert all(r.json() == {"detail": {"code": "thread_not_found", "committed": False}} for r in responses)


@pytest.mark.asyncio
@pytest.mark.parametrize("code,status", [("provider_limited", 429), ("model_unavailable", 503),
    ("timeout", 504), ("invalid_model", 502), ("context_limit", 413), ("cleanup_failed", 503),
    ("model_budget", 502), ("tool_budget", 502)])
async def test_safe_error_mapping(api, code, status):
    client, _ = api
    original = app.state.chat_runtime.memory
    app.state.chat_runtime.memory = SimpleNamespace(send=AsyncMock(side_effect=ChatFailure(code, committed=code == "cleanup_failed")))
    try:
        result = await client.post(URL, json={"message": "private-message"})
        assert result.status_code == status
        assert result.json() == {"detail": {"code": code, "committed": code == "cleanup_failed"}}
        assert "private-message" not in result.text and result.headers["cache-control"] == "no-store"
        if code == "provider_limited":
            assert "retry-after" not in result.headers  # Unknown upstream reset time.
    finally:
        app.state.chat_runtime.memory = original


@pytest.mark.asyncio
async def test_concurrent_requests_and_shutdown(api):
    client, _ = api
    runtime = app.state.chat_runtime
    entered = asyncio.Event()
    async def blocked(messages):
        entered.set()
        await asyncio.Event().wait()
    # Use the existing memory/checkpointer together, with only the model replaced.
    from app.chat_graph import build_chat_graph
    runtime.memory.graph = build_chat_graph(FakeModel([blocked]), FakeExecutor(), runtime.memory.checkpointer, runtime.memory.limits)
    active = asyncio.create_task(client.post(URL, json={"message": "x"}))
    await asyncio.wait_for(entered.wait(), 2)
    busy = await client.post(URL, json={"message": "y"})
    assert busy.status_code == 409 and busy.json()["detail"]["code"] == "chat_busy"
    await asyncio.wait_for(runtime.aclose(), 3)
    await asyncio.gather(active, return_exceptions=True)
    assert runtime.memory._closed and runtime.memory._worker is None
    result = await client.post(URL, json={"message": "z"})
    assert result.status_code == 503 and result.json()["detail"]["code"] == "service_closing"


@pytest.mark.asyncio
async def test_actual_provider_attempt_limit(api):
    client, bodies = api
    for _ in range(3):
        assert (await client.post(URL, json={"message": "x"})).status_code == 200
    result = await client.post(URL, json={"message": "x"})
    assert result.status_code == 429 and result.json()["detail"]["code"] == "provider_limited"
    assert 1 <= int(result.headers["retry-after"]) <= 60
    assert len(bodies) == app.state.chat_runtime.limiter.count == 6


def test_turn_window_and_provider_day_limits():
    tick = [0.0]
    limiter = ChatLimiter(clock=lambda: tick[0])
    for _ in range(10):
        limiter.turn()
    with pytest.raises(ChatLimited) as error:
        limiter.turn()
    assert error.value.retry_after == 60
    tick[0] = 60
    limiter.turn()
    assert len(limiter.turns) == 1
    limiter.provider()
    limiter.count = 60
    with pytest.raises(ChatFailure, match="provider_limited"):
        limiter.provider()
    assert limiter.provider_retry_after() > 0


@pytest.mark.asyncio
async def test_periodic_ttl_cleanup():
    runtime = ChatRuntime(cleanup_interval=0.01)
    runtime.memory = ChatMemory(FakeModel(), FakeExecutor(), limits=ChatLimits(ttl_seconds=0.02))
    await runtime.memory.send(1, "x")
    await settled(runtime.memory)
    await runtime.memory.create_thread(1)
    runtime.cleanup_task = asyncio.create_task(runtime._maintenance())
    await asyncio.sleep(0.08)
    assert not runtime.memory._dialogues
    assert not [c async for c in runtime.memory.checkpointer.alist(None)]
    await runtime.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_status,http_status,code", [(429, 429, "provider_limited"),
    (503, 503, "model_unavailable"), (504, 504, "timeout"), (0, 504, "timeout"), (200, 502, "invalid_model")])
async def test_http_actual_sdk_errors(api, transport_factory, provider_status, http_status, code):
    client, _ = api
    requests = []
    def handler(request):
        requests.append(request)
        if provider_status == 0:
            raise httpx.ReadTimeout("private-provider-payload")
        return httpx.Response(provider_status, json={} if provider_status == 200 else {
            "error": {"code": provider_status, "message": "private-provider-payload", "status": "UNAVAILABLE"}})
    adapter = transport_factory(handler)
    memory = app.state.chat_runtime.memory
    from app.chat_graph import build_chat_graph
    memory.graph = build_chat_graph(adapter, FakeExecutor(), memory.checkpointer, memory.limits)
    result = await client.post(URL, json={"message": "x"})
    assert result.status_code == http_status and result.json()["detail"]["code"] == code
    assert "private-provider-payload" not in result.text and len(requests) == 1
    assert not [c async for c in memory.checkpointer.alist(None)]


@pytest.mark.asyncio
async def test_shutdown_drains_requests_before_closing_sdk():
    runtime = ChatRuntime()
    events = []
    entered, release = asyncio.Event(), asyncio.Event()
    async def worker():
        entered.set()
        await release.wait()
        events.append("request_released")
    async def close_memory():
        events.append("memory_closed")
    async def close_sdk():
        events.append("sdk_closed")
    runtime.memory = SimpleNamespace(aclose=close_memory)
    runtime.adapter = SimpleNamespace(aclose=close_sdk)
    task = asyncio.create_task(worker())
    runtime.requests.add(task)
    await entered.wait()
    close = asyncio.create_task(runtime.aclose())
    await asyncio.sleep(0)
    assert runtime.closing and not close.done() and "sdk_closed" not in events
    release.set()
    await asyncio.wait_for(close, 2)
    assert events == ["memory_closed", "request_released", "sdk_closed"]


@pytest.mark.asyncio
async def test_http_turn_rate_limit(api):
    client, bodies = api
    limiter = app.state.chat_runtime.limiter
    for _ in range(10):
        limiter.turn()
    result = await client.post(URL, json={"message": "x"})
    assert result.status_code == 429 and result.json()["detail"]["code"] == "rate_limited"
    assert 1 <= int(result.headers["retry-after"]) <= 60 and not bodies


@pytest.mark.asyncio
async def test_lifespan_repeated_cancellation_does_not_dispose_active_resources(monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    async def close():
        entered.set()
        await release.wait()
    engine = AsyncMock()
    monkeypatch.setenv("API_ALLOWED_USER_ID", "1")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("app.api.create_database_engine", lambda: engine)
    monkeypatch.setattr("app.api.check_schema_ready", AsyncMock())
    monkeypatch.setattr("app.api.create_session_factory", lambda _: None)
    monkeypatch.setattr("app.api.ChatRuntime", lambda: SimpleNamespace(aclose=close))
    context = lifespan(app)
    await context.__aenter__()
    closing = asyncio.create_task(context.__aexit__(None, None, None))
    await asyncio.wait_for(entered.wait(), 2)
    closing.cancel()
    await asyncio.sleep(0)
    closing.cancel()
    await asyncio.sleep(0)
    engine.dispose.assert_not_awaited()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(closing, 2)
    engine.dispose.assert_awaited_once()
