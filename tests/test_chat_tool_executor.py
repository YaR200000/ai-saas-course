"""Real executor + real SQL SELECTs on disposable SQLite, mocked GenAI transport."""
import json
from uuid import uuid4

import httpx
import pytest

from app.chat_memory import ChatMemory
from app.chat_tool_executor import FinancialToolExecutor
from app.chat_types import ChatFailure, ExecutionContext, ToolCall
from chat_fakes import PERIOD, offline_chat
from test_chat_tools import database
from test_gemini_chat_client import transport_factory, response


@pytest.mark.asyncio
async def test_full_real_graph_memory_sdk_executor_sqlite_cycle(database, transport_factory):
    database.seed([{"amount": "1.00", "type": "income"}, {"amount": "0.10"},
                   {"amount": "0.20"}, {"amount": "999.00", "owner": 2}])
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if len(bodies) == 1:
            return httpx.Response(200, json=response(parts=[
                {"functionCall": {"name": name, "args": {"period": PERIOD, **extra}}}
                for name, extra in [("get_transactions_summary", {}), ("get_category_totals", {}),
                                    ("get_top_expenses", {"limit": 2})]]))
        if len(bodies) == 2:
            results = body["contents"][-1]["parts"]
            assert len(results) == 3
            assert results[0]["functionResponse"]["response"]["balance"] == "0.70"
            assert results[1]["functionResponse"]["response"]["total_expense"] == "0.30"
            assert [item["amount"] for item in results[2]["functionResponse"]["response"]["expenses"]] == ["0.20", "0.10"]
            serialized = json.dumps(results)
            for marker in ("private-", "description", "owner_id", "user_id", "category_id", "999.00"):
                assert marker not in serialized
            return httpx.Response(200, json=response(parts=[{"text": "За записами витрати становлять 0.30 UAH."}]))
        # A second dialogue must contain no financial response/history from first.
        assert len(body["contents"]) == 1
        return httpx.Response(200, json=response(parts=[{"text": "Новий діалог"}]))

    adapter = transport_factory(handler)
    memory = ChatMemory(adapter, FinancialToolExecutor(database.context.session_factory))
    first = await memory.send(1, "Підсумок за червень 2026")
    assert "0.30" in first.answer
    second = await memory.send(2, "Привіт")
    assert first.thread_id != second.thread_id and len(bodies) == 3
    await memory.aclose()


@pytest.mark.asyncio
async def test_executor_alias_stability_and_dialogue_owner_isolation(database):
    database.seed([{"amount": "0.10"}, {"amount": "0.20"}, {"amount": "99.00", "owner": 2}])
    executor = FinancialToolExecutor(database.context.session_factory)
    context = ExecutionContext(1, uuid4(), b"a" * 32)
    category = await executor.execute(ToolCall(id="a", name="get_category_totals", arguments={"period": PERIOD}), context)
    top = await executor.execute(ToolCall(id="b", name="get_top_expenses", arguments={"period": PERIOD, "limit": 1}), context)
    assert category.data["categories"][0]["category"] == top.data["expenses"][0]["category"]
    other = await executor.execute(ToolCall(id="c", name="get_category_totals", arguments={"period": PERIOD}),
                                   ExecutionContext(1, uuid4(), b"b" * 32))
    assert other.data["categories"][0]["category"] != category.data["categories"][0]["category"]
    owner2 = await executor.execute(ToolCall(id="d", name="get_transactions_summary", arguments={"period": PERIOD}),
                                    ExecutionContext(2, uuid4(), b"c" * 32))
    assert owner2.data["total_expense"] == "99.00"


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"id": "x", "name": "delete_transaction", "arguments": {}},
    {"id": "x", "name": "get_transactions_summary", "arguments": {"period": PERIOD, "owner_id": 2}},
    {"id": "x", "name": "get_top_expenses", "arguments": {"period": PERIOD, "limit": True}},
    {"id": "x", "name": "get_transactions_summary", "arguments": {"period": {**PERIOD, "sql": "DELETE"}}},
])
async def test_executor_revalidates_untrusted_calls_before_db(payload, database):
    factory = database.context.session_factory
    calls = []
    def guarded_factory():
        calls.append(1)
        return factory()
    executor = FinancialToolExecutor(guarded_factory)
    with pytest.raises(ChatFailure, match="invalid_tool_data"):
        await executor.execute(payload, ExecutionContext(1, uuid4(), b"a" * 32))
    assert not calls


@pytest.mark.asyncio
async def test_real_sdk_graph_budget_stops_fourth_tool(database, transport_factory):
    requests = []
    def handler(request):
        requests.append(1)
        count = 3 if len(requests) == 1 else 1
        return httpx.Response(200, json=response(parts=[{
            "functionCall": {"name": "get_transactions_summary", "args": {"period": PERIOD}}} for _ in range(count)]))
    client = transport_factory(handler)
    memory = ChatMemory(client, FinancialToolExecutor(database.context.session_factory))
    with pytest.raises(ChatFailure, match="tool_budget"):
        await memory.send(1, "question")
    assert len(requests) == 2 and len(database.statements) == 3
    assert not [saved async for saved in memory.checkpointer.alist(None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,expected", [("timeout", "timeout"), ("unavailable", "tool_unavailable"),
                                            ("invalid_parameters", "invalid_tool_data")])
async def test_executor_translates_controlled_tool_failures(database, monkeypatch, failure, expected):
    from types import MappingProxyType
    from app import chat_tool_executor, chat_tools

    async def failed(*args, **kwargs):
        raise chat_tools.ToolFailure(failure)

    monkeypatch.setattr(chat_tool_executor, "ALLOWLIST", MappingProxyType({
        "get_transactions_summary": (chat_tools.PeriodArguments, failed)}))
    executor = FinancialToolExecutor(database.context.session_factory)
    with pytest.raises(ChatFailure, match=expected):
        await executor.execute(ToolCall(id="x", name="get_transactions_summary", arguments={"period": PERIOD}),
                               ExecutionContext(1, uuid4(), b"a" * 32))
