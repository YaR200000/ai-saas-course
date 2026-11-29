import asyncio
import json
from types import SimpleNamespace

import pytest

from app.chat_memory import ChatMemory
from app.chat_types import ChatFailure, ChatLimits, EncodedBytes, Message, Part, ToolResult, serialized_size
from chat_fakes import (FakeExecutor, FakeModel, PERIOD, answer, call, checkpoint_count,
                        offline_chat, request, settled)


@pytest.mark.asyncio
async def test_model_tool_model_finish_with_runtime_context_only():
    model = FakeModel([request(call()), answer("done")])
    executor = FakeExecutor()
    memory = ChatMemory(model, executor)
    result = await memory.send(7, "question")
    assert result.answer == "done" and len(model.seen) == 2
    assert len(executor.calls) == 1 and executor.calls[0][1].owner_id == 7
    assert executor.calls[0][1].thread_id == result.thread_id
    history = await memory.history(7, result.thread_id)
    assert [message["role"] for message in history[0]] == ["user", "model", "tool", "model"]
    assert "alias_key" not in json.dumps(history) and "owner_id" not in json.dumps(history)
    saved = await memory.checkpointer.aget_tuple({"configurable": {"thread_id": memory._dialogues[result.thread_id].current}})
    assert saved.checkpoint["channel_values"]["model_calls"] == 2
    assert saved.checkpoint["channel_values"]["tool_calls"] == 1
    await memory.aclose()
    assert await checkpoint_count(memory) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("replies,code,model_count,tool_count", [
    ([request(call("a")), request(call("b")), request(call("c"))], "model_budget", 3, 3),
    ([request(call("a"), call("b"), call("c")), request(call("d"))], "tool_budget", 2, 3),
    ([request(call("a"), call("b"), call("c"), call("d"))], "tool_budget", 1, 0),
    ([request(call("a"), call("a"))], "invalid_model", 1, 0),
    ([request(call(arguments={"period": PERIOD, "owner_id": 2}))], "invalid_model", 1, 0),
    ([{"role": "model", "parts": [], "private": "secret"}], "invalid_model", 1, 0),
    ([{"role": "model", "parts": [{"call": {"id": "x", "name": "delete_transaction", "arguments": {}}}]}],
     "invalid_model", 1, 0),
    ([answer(" ")], "invalid_model", 1, 0),
    ([Message(role="model", parts=[Part(text="a" * 5000), Part(text="b" * 5000)])], "answer_limit", 1, 0),
    ([RuntimeError("private-provider-key")], "model_unavailable", 1, 0),
])
async def test_budgets_invalid_responses_and_no_retry(replies, code, model_count, tool_count, caplog):
    model, executor = FakeModel(replies), FakeExecutor()
    memory = ChatMemory(model, executor)
    with pytest.raises(ChatFailure) as failure:
        await memory.send(1, "question")
    assert failure.value.code == code and not failure.value.committed
    assert len(model.seen) == model_count and len(executor.calls) == tool_count
    assert await checkpoint_count(memory) == 0
    assert "private-provider-key" not in caplog.text
    assert not memory._dialogues


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,code", [("exception", "tool_unavailable"), ("mismatch", "invalid_tool_result"),
                                       ("secret", "invalid_tool_data"), ("oversize", "tool_result_limit")])
async def test_executor_failures(kind, code):
    async def execute(call, context):
        if kind == "exception":
            raise RuntimeError("private-db-string")
        if kind == "secret":
            return {"call_id": call.id, "name": call.name, "data": {"password": "secret"}}
        return ToolResult(call_id="wrong" if kind == "mismatch" else call.id,
                          name=call.name, data={"text": "x" * 17000} if kind == "oversize" else {})
    memory = ChatMemory(FakeModel([request(call())]), FakeExecutor(execute))
    with pytest.raises(ChatFailure, match=code):
        await memory.send(1, "question")
    assert await checkpoint_count(memory) == 0


@pytest.mark.asyncio
async def test_signature_and_full_tool_sequence_survive_real_checkpoint():
    signature = EncodedBytes.encode(b"\x00synthetic-signature\xff")
    first = request(call())
    first = Message(role="model", parts=[Part(call=first.parts[0].call, thought_signature=signature)])
    model = FakeModel([first, answer("done"), answer("next")])
    memory = ChatMemory(model, FakeExecutor())
    result = await memory.send(1, "question")
    await memory.send(1, "continue", thread_id=result.thread_id)
    restored = model.seen[-1]
    assert restored[1].parts[0].thought_signature.decode() == b"\x00synthetic-signature\xff"
    assert restored[1].parts[0].call.id == restored[2].parts[0].result.call_id
    assert [message.role for message in restored] == ["user", "model", "tool", "model", "user"]
    assert memory.checkpointer.serde.pickle_fallback is False
    await memory.aclose()


@pytest.mark.parametrize("data", ["!", "YQ", "YQ===", "YQ==\n"])
def test_binary_envelope_is_canonical(data):
    with pytest.raises(ValueError):
        EncodedBytes(data=data)


@pytest.mark.asyncio
async def test_thought_text_is_not_final_answer_and_adapter_cannot_mutate_saved_history():
    async def mutate(messages):
        messages[0].parts.append(Part(text="mutated"))
        return Message(role="model", parts=[Part(text="internal", thought=True), Part(text="visible")])
    memory = ChatMemory(FakeModel([answer(), mutate]), FakeExecutor())
    first = await memory.send(1, "question")
    result = await memory.send(1, "next", thread_id=first.thread_id)
    assert result.answer == "visible"
    history = await memory.history(1, first.thread_id)
    assert len(history[0][0]["parts"]) == 1
    await memory.aclose()


@pytest.mark.asyncio
async def test_maximum_input_and_answer_characters_with_unicode():
    memory = ChatMemory(FakeModel([answer("\U0001f600" * 8000)]), FakeExecutor())
    result = await memory.send(1, "\U0001f600" * 4000)
    assert len(result.answer) == 8000
    history = await memory.history(1, result.thread_id)
    assert len(history[0][0]["parts"][0]["text"]) == 4000
    assert serialized_size(history) > 4000 + 8000
    await memory.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_cleanup", [False, True])
async def test_review_oversize_model_never_enters_intermediate_checkpoint(fail_cleanup):
    large = Message(role="model", parts=[Part(text="\U0001f600" * 8000) for _ in range(8)])
    memory = ChatMemory(FakeModel([answer("previous"), large]), FakeExecutor())
    first = await memory.send(1, "first")
    history = await memory.history(1, first.thread_id)
    inspected = []
    original_delete = memory.checkpointer.adelete_thread
    keys = ("turns", "messages", "model_calls", "tool_calls", "answer", "error")

    async def inspect_before_delete(internal):
        snapshots = [saved async for saved in memory.checkpointer.alist({"configurable": {"thread_id": internal}})]
        inspected.extend(snapshots)
        if fail_cleanup:
            raise RuntimeError("synthetic deletion failure")
        await original_delete(internal)

    memory.checkpointer.adelete_thread = inspect_before_delete
    try:
        with pytest.raises(ChatFailure) as failure:
            await memory.send(1, "oversize", thread_id=first.thread_id)
        assert failure.value.code == ("cleanup_failed" if fail_cleanup else "context_limit")
        assert not failure.value.committed
        if fail_cleanup:
            assert failure.value.cause_code == "context_limit"
            internal = memory._dialogues[first.thread_id].retired
            assert internal is not None
            assert await memory.checkpointer.aget_tuple({"configurable": {"thread_id": internal}}) is not None
        assert inspected
        for saved in inspected:
            values = saved.checkpoint["channel_values"]
            app_values = {key: values[key] for key in keys if key in values}
            assert serialized_size(app_values) <= memory.limits.context_bytes
            # Inspect pending application writes before deleting the thread too.
            for _, channel, value in saved.pending_writes:
                if channel in keys:
                    assert serialized_size(value) <= memory.limits.context_bytes
    finally:
        memory.checkpointer.adelete_thread = original_delete
        await memory.cleanup()
    assert await memory.history(1, first.thread_id) == history
    await memory.aclose()


def test_review_error_state_includes_code_bytes_and_has_controlled_minimum():
    from app.chat_graph import error_state, initial_state
    limits = ChatLimits(context_bytes=1024)
    state = initial_state([], "x", limits)
    base = serialized_size(state)
    # Fill the current message to the exact approved limit with ASCII text.
    state["messages"][0]["parts"][0]["text"] += "x" * (limits.context_bytes - base)
    assert serialized_size(state) == limits.context_bytes
    for code in ("model_budget", "tool_budget", "invalid_model", "invalid_tool_data", "answer_limit", "context_limit"):
        result = error_state(state, code, limits, model_calls=3, tool_calls=3)
        assert serialized_size(result) <= limits.context_bytes
        assert result["error"] == code and result["model_calls"] == result["tool_calls"] == 3
    # Artificial future limit below the minimal envelope: no oversized return.
    with pytest.raises(ChatFailure, match="context_limit"):
        error_state(state, "context_limit", SimpleNamespace(context_bytes=1, completed_turns=20))
