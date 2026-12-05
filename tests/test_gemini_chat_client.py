"""Real pinned SDK over MockTransport; no real API calls."""
import asyncio
import base64
from datetime import datetime
import json

from google import genai
from google.genai import types
import httpx
import pytest
import pytest_asyncio

from app.ai_analysis import KYIV
from app.chat_memory import ChatMemory
from app.chat_types import ChatFailure, EncodedBytes, Message, Part, ToolResult
from app.gemini_chat_client import GeminiChatClient, from_response, to_contents
from app.gemini_client import GeminiSettings
from chat_fakes import FakeExecutor, PERIOD, offline_chat


def response(parts=None, finish="STOP", **extra):
    return {"candidates": [{"finishReason": finish, "content": {
        "role": "model", "parts": parts if parts is not None else [{"text": "Відповідь"}]}}], **extra}


@pytest_asyncio.fixture
async def transport_factory():
    clients = []
    assertion_failures = []

    def create(handler, timeout=1):
        def checked(request):
            try:
                return handler(request)
            except (AssertionError, KeyError) as error:
                assertion_failures.append(error)
                raise
        transport_client = httpx.AsyncClient(transport=httpx.MockTransport(checked))

        def factory(**kwargs):
            options = kwargs["http_options"]
            assert kwargs["vertexai"] is False and kwargs["api_key"] == "synthetic-key"
            assert options.retry_options.attempts == 1
            assert options.timeout == timeout * 1000
            assert options.base_url == "https://generativelanguage.googleapis.com"
            options.httpx_async_client = transport_client
            return genai.Client(**kwargs)

        client = GeminiChatClient("synthetic-key", GeminiSettings("gemini-3.8-flash", timeout, 20),
                                  sdk_factory=factory,
                                  now=lambda: datetime(2026, 11, 29, 12, tzinfo=KYIV))
        clients.append((client, transport_client))
        return client

    yield create
    for client, transport_client in clients:
        await client.aclose()
        await transport_client.aclose()
    assert not assertion_failures, assertion_failures


@pytest.mark.asyncio
async def test_plain_response_and_actual_sdk_configuration(transport_factory):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["contents"] == [{"role": "user", "parts": [{"text": "Привіт"}]}]
        assert "2026-11-29" in body["systemInstruction"]["parts"][0]["text"]
        assert "Europe/Kyiv" in body["systemInstruction"]["parts"][0]["text"]
        declarations = body["tools"][0]["functionDeclarations"]
        assert {item["name"] for item in declarations} == {
            "get_transactions_summary", "get_category_totals", "get_top_expenses",
            "create_transaction", "update_category"}
        for item in declarations:
            # This pinned SDK emits proto field names inside declarations.
            schema = item["parameters_json_schema"]
            assert schema["additionalProperties"] is False
            if "period" in schema["properties"]:
                assert schema["properties"]["period"]["additionalProperties"] is False
            assert "$ref" not in json.dumps(schema)
            assert not {"owner_id", "user_id", "context", "session_factory", "thread_id"}.intersection(schema["properties"])
        assert body["generationConfig"]["candidateCount"] == 1
        assert body["generationConfig"]["maxOutputTokens"] == 4096
        assert "responseMimeType" not in body["generationConfig"]
        return httpx.Response(200, json=response())

    client = transport_factory(handler)
    # SDK-only AFC disable does not appear in the wire generationConfig.
    original = client.async_client.models.generate_content

    async def inspect(**kwargs):
        assert kwargs["config"].automatic_function_calling.disable is True
        return await original(**kwargs)

    client.async_client.models.generate_content = inspect
    result = await client.generate((Message(role="user", parts=[Part(text="Привіт")]),))
    assert result.parts[0].text == "Відповідь" and len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_id", [None, "provider:id.1"])
async def test_calls_results_signatures_and_real_memory_roundtrip(transport_factory, provider_id):
    bodies = []
    signature = b"\x00synthetic-signature\xff"
    encoded = base64.b64encode(signature).decode("ascii")

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if len(bodies) == 1:
            function = {"name": "get_transactions_summary", "args": {"period": PERIOD}}
            if provider_id is not None:
                function["id"] = provider_id
            return httpx.Response(200, json=response([
                {"text": "thinking", "thought": True, "thoughtSignature": encoded},
                {"functionCall": function, "thoughtSignature": encoded},
                {"thoughtSignature": encoded},
            ]))
        if len(bodies) == 2:
            contents = body["contents"]
            assert [item["role"] for item in contents] == ["user", "model", "user"]
            call = contents[1]["parts"][1]["functionCall"]
            result = contents[2]["parts"][0]["functionResponse"]
            assert call.get("id") == result.get("id") == provider_id
            assert call["args"] == {"period": PERIOD}
            assert result["response"] == {"total": "12.30"}
            assert base64.urlsafe_b64decode(contents[1]["parts"][2]["thoughtSignature"]) == signature
            return httpx.Response(200, json=response([{"text": "Готово"}]))
        assert body["contents"][1] == bodies[1]["contents"][1]
        assert body["contents"][-1]["parts"][0]["text"] == "Продовжуй"
        return httpx.Response(200, json=response([{"text": "Пам'ятаю контекст"}]))

    client = transport_factory(handler)
    executor = FakeExecutor()
    memory = ChatMemory(client, executor)
    first = await memory.send(1, "Підсумок")
    assert first.answer == "Готово"
    second = await memory.send(1, "Продовжуй", thread_id=first.thread_id)
    assert second.thread_id == first.thread_id and len(bodies) == 3
    history = await memory.history(1, first.thread_id)
    assert history[0][1]["parts"][1]["thought_signature"]["data"] == encoded
    assert history[0][1]["parts"][1]["call"]["provider_id"] == provider_id
    for saved in [item async for item in memory.checkpointer.alist(None)]:
        serialized = json.dumps(saved.checkpoint, default=lambda value: (_ for _ in ()).throw(AssertionError("runtime object")))
        assert "synthetic-key" not in serialized and "Authorization" not in serialized
    assert len(executor.calls) == 1
    await memory.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(429, "provider_limited"), (503, "model_unavailable"), (504, "timeout")])
async def test_provider_errors_sanitized_no_retries(transport_factory, status, code, caplog):
    requests = []

    def handler(request):
        requests.append(1)
        return httpx.Response(status, json={"error": {"code": status, "message": "private-provider-secret"}})

    client = transport_factory(handler)
    with pytest.raises(ChatFailure) as failure:
        await client.generate((Message(role="user", parts=[Part(text="private-question")]),))
    assert failure.value.code == code and len(requests) == 1
    assert "private-provider-secret" not in caplog.text
    assert "private-question" not in caplog.text


@pytest.mark.asyncio
async def test_timeout_and_cancellation_no_retries(transport_factory):
    entered = asyncio.Event()
    attempts = []

    async def handler(request):
        attempts.append(1)
        entered.set()
        await asyncio.wait_for(asyncio.Event().wait(), 3)

    client = transport_factory(handler)
    # Transport timeout classification without waiting for SDK's full deadline.
    async def fail_timeout(request):
        attempts.append(1)
        raise httpx.ReadTimeout("private-timeout", request=request)

    timed = transport_factory(fail_timeout)
    with pytest.raises(ChatFailure, match="timeout"):
        await timed.generate((Message(role="user", parts=[Part(text="question")]),))
    task = asyncio.create_task(client.generate((Message(role="user", parts=[Part(text="question")]),)))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(attempts) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"candidates": []}, {"promptFeedback": {"blockReason": "SAFETY"}},
    response(finish="MAX_TOKENS"), response(finish="SAFETY"), response(parts=[]),
    response(parts=[{"text": ""}]), response(parts=[{"text": "hidden", "thought": True}]),
    response(parts=[{"inlineData": {"mimeType": "text/plain", "data": "YQ=="}}]),
    response(parts=[{"functionCall": {"name": "delete_transaction", "args": {}}}]),
    {"candidates": response()["candidates"] * 2},
])
async def test_invalid_responses_fail_closed(transport_factory, body):
    client = transport_factory(lambda request: httpx.Response(200, json=body))
    with pytest.raises(ChatFailure, match="invalid_model"):
        await client.generate((Message(role="user", parts=[Part(text="question")]),))


def test_function_response_mismatch_rejected_before_sdk():
    user = Message(role="user", parts=[Part(text="question")])
    result = Message(role="tool", parts=[Part(result=ToolResult(
        call_id="unknown", name="get_transactions_summary", data={}))])
    with pytest.raises(ChatFailure, match="invalid_tool_data"):
        to_contents((user, result))


def test_duplicate_provider_ids_and_partial_calls_rejected():
    call = {"functionCall": {"id": "same", "name": "get_transactions_summary", "args": {"period": PERIOD}}}
    for body in (response(parts=[call, call]), response(parts=[{
        "functionCall": {"name": "get_transactions_summary", "args": {"period": PERIOD}, "willContinue": True}}])):
        with pytest.raises(ChatFailure, match="invalid_model"):
            from_response(types.GenerateContentResponse.model_validate(body))


@pytest.mark.asyncio
async def test_sdk_application_deadline_cancels_stalled_transport(transport_factory):
    attempts = []

    async def stalled(request):
        attempts.append(1)
        await asyncio.wait_for(asyncio.Event().wait(), 3)

    client = transport_factory(stalled, timeout=1)
    with pytest.raises(ChatFailure, match="timeout"):
        await asyncio.wait_for(client.generate((Message(role="user", parts=[Part(text="question")]),)), 2)
    assert len(attempts) == 1


def test_response_order_and_missing_results_rejected():
    from chat_fakes import call, request
    user = Message(role="user", parts=[Part(text="question")])
    pending = request(call("a"), call("b"))
    with pytest.raises(ChatFailure, match="invalid_tool_data"):
        to_contents((user, pending))
    reversed_results = Message(role="tool", parts=[Part(result=ToolResult(
        call_id=identifier, name="get_transactions_summary", data={})) for identifier in ("b", "a")])
    with pytest.raises(ChatFailure, match="invalid_tool_data"):
        to_contents((user, pending, reversed_results))


def test_chat_prompt_is_separate_and_contains_safety_rules():
    from app.chat_prompt import SYSTEM_INSTRUCTION
    from app.ai_prompt import SYSTEM_INSTRUCTION as ANALYSIS
    assert SYSTEM_INSTRUCTION != ANALYSIS
    for requirement in ("українською", "уточни рік", "Europe/Kyiv", "відмовся", "SQL", "системні"):
        assert requirement in SYSTEM_INSTRUCTION
    # This is an instruction-contract check, not proof of live model obedience.
