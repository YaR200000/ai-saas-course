import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.chat_memory import ChatMemory
from app.chat_types import ChatFailure, ChatLimits, serialized_size
from chat_fakes import FakeExecutor, FakeModel, answer, checkpoint_count, offline_chat, settled, wait_event


@pytest.mark.asyncio
async def test_continuation_isolation_and_stable_external_id():
    model = FakeModel()
    memory = ChatMemory(model, FakeExecutor())
    first = await memory.send(1, "first")
    internal = memory._dialogues[first.thread_id].current
    second = await memory.send(1, "second", thread_id=first.thread_id)
    assert second.thread_id == first.thread_id
    assert memory._dialogues[first.thread_id].current != internal
    assert await memory.checkpointer.aget_tuple({"configurable": {"thread_id": internal}}) is None
    assert [m.parts[0].text for m in model.seen[-1]] == ["first", "synthetic answer", "second"]
    await memory.send(1, "independent")
    assert len(model.seen[-1]) == 1
    await memory.aclose()


@pytest.mark.asyncio
async def test_owner_unknown_expired_checked_before_checkpoint_access(monkeypatch):
    clock = SimpleNamespace(now=0)
    memory = ChatMemory(FakeModel(), FakeExecutor(), clock=lambda: clock.now)
    result = await memory.send(1, "first")
    original = memory.checkpointer.aget_tuple
    spy = AsyncMock(wraps=original)
    monkeypatch.setattr(memory.checkpointer, "aget_tuple", spy)
    for owner, thread in [(2, result.thread_id), (1, uuid4()), (1, "bad")]:
        with pytest.raises(ChatFailure, match="thread_not_found"):
            await memory.send(owner, "question", thread_id=thread)
    clock.now = 1800
    with pytest.raises(ChatFailure, match="thread_not_found"):
        await memory.history(1, result.thread_id)
    spy.assert_not_called()
    await memory.cleanup()
    assert await checkpoint_count(memory) == 0 and not memory._dialogues


@pytest.mark.asyncio
async def test_empty_ttl_quotas_and_restart():
    clock = SimpleNamespace(now=0)
    limits = ChatLimits(owner_threads=1, total_threads=2)
    memory = ChatMemory(FakeModel(), FakeExecutor(), limits=limits, clock=lambda: clock.now)
    empty = await memory.create_thread(1)
    with pytest.raises(ChatFailure, match="thread_quota"):
        await memory.create_thread(1)
    populated = await memory.send(2, "question")
    with pytest.raises(ChatFailure, match="thread_quota"):
        await memory.create_thread(3)
    restarted = ChatMemory(FakeModel(), FakeExecutor())
    with pytest.raises(ChatFailure, match="thread_not_found"):
        await restarted.send(2, "next", thread_id=populated.thread_id)
    clock.now = 1800
    await memory.cleanup()
    assert not memory._dialogues and await checkpoint_count(memory) == 0
    assert isinstance(empty, UUID)


@pytest.mark.asyncio
async def test_default_turn_limit_rotates_checkpoints_and_bounded_registry():
    memory = ChatMemory(FakeModel(), FakeExecutor())
    result = await memory.send(1, "0")
    counts = []
    for number in range(1, 35):
        await memory.send(1, str(number), thread_id=result.thread_id)
        counts.append(await checkpoint_count(memory))
        item = memory._dialogues[result.thread_id]
        assert item.retired is None and not item.active
        assert len(memory._dialogues) == 1
    history = await memory.history(1, result.thread_id)
    assert len(history) == 20 and history[0][0]["parts"][0]["text"] == "15"
    assert len(set(counts)) == 1
    await memory.aclose()
    assert await checkpoint_count(memory) == 0


@pytest.mark.asyncio
async def test_json_byte_limit_prunes_whole_turns_and_rejects_oversize():
    limits = ChatLimits(context_bytes=2048)
    memory = ChatMemory(FakeModel(), FakeExecutor(), limits=limits)
    first = await memory.send(1, "a" * 400)
    for _ in range(4):
        await memory.send(1, "b" * 400, thread_id=first.thread_id)
    history = await memory.history(1, first.thread_id)
    assert 1 <= len(history) < 5
    saved = await memory.checkpointer.aget_tuple({"configurable": {"thread_id": memory._dialogues[first.thread_id].current}})
    state = saved.checkpoint["channel_values"]
    # Check our application fields; LangGraph internal metadata is not this bound.
    assert serialized_size({key: state[key] for key in ("turns", "messages", "model_calls", "tool_calls", "answer", "error")}) <= 2048
    with pytest.raises(ChatFailure, match="context_limit"):
        await memory.send(1, "x" * 4000, thread_id=first.thread_id)
    assert await memory.history(1, first.thread_id) == history
    await memory.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [None, True, "", "   ", "a" * 4001])
async def test_invalid_message_does_not_create_dialogue(message):
    memory = ChatMemory(FakeModel(), FakeExecutor())
    with pytest.raises(ChatFailure, match="invalid_message"):
        await memory.send(1, message)
    assert not memory._dialogues and await checkpoint_count(memory) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["error", "timeout", "cancel"])
async def test_failed_turn_preserves_success_and_cleans_pending_writes(mode):
    entered = asyncio.Event()

    async def wait(messages):
        entered.set()
        await wait_event(asyncio.Event())

    model = FakeModel([answer("previous"), RuntimeError("private-exception") if mode == "error" else wait])
    limits = ChatLimits(deadline_seconds=0.12) if mode == "timeout" else ChatLimits()
    memory = ChatMemory(model, FakeExecutor(), limits=limits)
    first = await memory.send(1, "first")
    history = await memory.history(1, first.thread_id)
    old_count = await checkpoint_count(memory)
    failed_internal = []
    deleted = memory.checkpointer.adelete_thread

    async def observe_delete(internal):
        saved = await memory.checkpointer.aget_tuple({"configurable": {"thread_id": internal}})
        failed_internal.append(saved)
        await deleted(internal)

    memory.checkpointer.adelete_thread = observe_delete
    task = asyncio.create_task(memory.send(1, "failed", thread_id=first.thread_id))
    if mode == "cancel":
        await wait_event(entered)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await settled(memory)
    else:
        with pytest.raises(ChatFailure, match="model_unavailable" if mode == "error" else "timeout"):
            await task
    assert await memory.history(1, first.thread_id) == history
    assert await checkpoint_count(memory) == old_count
    assert failed_internal and failed_internal[0] is not None
    saved = failed_internal[0]
    assert await memory.checkpointer.aget_tuple(saved.config) is None
    # Public recreation probes whether old pending writes reappear.
    await memory.checkpointer.aput(saved.config, saved.checkpoint, saved.metadata, {})
    recreated = await memory.checkpointer.aget_tuple(saved.config)
    assert not recreated.pending_writes
    await deleted(saved.config["configurable"]["thread_id"])
    await memory.aclose()


@pytest.mark.asyncio
async def test_active_thread_and_global_admission_and_ttl():
    entered, release = asyncio.Event(), asyncio.Event()
    clock = SimpleNamespace(now=0)

    async def wait(messages):
        entered.set()
        await wait_event(release)
        return answer()

    memory = ChatMemory(FakeModel([wait]), FakeExecutor(), clock=lambda: clock.now)
    thread = await memory.create_thread(1)
    task = asyncio.create_task(memory.send(1, "active", thread_id=thread))
    await wait_event(entered)
    clock.now = 9999
    with pytest.raises(ChatFailure, match="thread_busy"):
        await memory.send(1, "same", thread_id=thread)
    with pytest.raises(ChatFailure, match="chat_busy"):
        await memory.send(2, "other")
    with pytest.raises(ChatFailure, match="chat_busy"):
        await memory.cleanup()
    assert thread in memory._dialogues
    release.set()
    await task
    assert memory._dialogues[thread].last_seen == clock.now
    await memory.aclose()


@pytest.mark.asyncio
async def test_cleanup_failure_retains_one_reference_blocks_model_and_recovers(monkeypatch):
    model = FakeModel()
    memory = ChatMemory(model, FakeExecutor())
    first = await memory.send(1, "first")
    old = memory._dialogues[first.thread_id].current
    original = memory.checkpointer.adelete_thread
    monkeypatch.setattr(memory.checkpointer, "adelete_thread", AsyncMock(side_effect=RuntimeError("private-cleanup")))
    with pytest.raises(ChatFailure) as failed:
        await memory.send(1, "committed", thread_id=first.thread_id)
    assert failed.value.code == "cleanup_failed" and failed.value.committed
    assert memory._dialogues[first.thread_id].retired == old
    assert len(model.seen) == 2
    for _ in range(3):
        with pytest.raises(ChatFailure, match="cleanup_failed"):
            await memory.send(1, "blocked", thread_id=first.thread_id)
    assert len(model.seen) == 2 and len(memory._dialogues) == 1
    monkeypatch.setattr(memory.checkpointer, "adelete_thread", original)
    await memory.send(1, "recovered", thread_id=first.thread_id)
    assert memory._dialogues[first.thread_id].retired is None
    await memory.aclose()


@pytest.mark.asyncio
async def test_repeated_caller_cancellation_during_post_commit_cleanup_does_not_cancel_cleanup():
    memory = ChatMemory(FakeModel(), FakeExecutor(), limits=ChatLimits(cleanup_seconds=1.0))
    first = await memory.send(1, "first")
    entered, release = asyncio.Event(), asyncio.Event()
    original = memory.checkpointer.adelete_thread

    async def delayed(internal):
        entered.set()
        await wait_event(release)
        await original(internal)

    memory.checkpointer.adelete_thread = delayed
    task = asyncio.create_task(memory.send(1, "second", thread_id=first.thread_id))
    await wait_event(entered)
    task.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ChatFailure, match="thread_busy"):
        await memory.send(1, "blocked", thread_id=first.thread_id)
    release.set()
    await settled(memory)
    history = await memory.history(1, first.thread_id)
    assert len(history) == 2 and history[-1][0]["parts"][0]["text"] == "second"
    assert memory._dialogues[first.thread_id].retired is None
    await memory.aclose()


@pytest.mark.asyncio
async def test_cleanup_timeout_is_visible_and_retry_is_bounded(monkeypatch):
    memory = ChatMemory(FakeModel(), FakeExecutor(), limits=ChatLimits(cleanup_seconds=0.02))
    first = await memory.send(1, "first")
    original = memory.checkpointer.adelete_thread

    async def stuck(internal):
        await wait_event(asyncio.Event())

    monkeypatch.setattr(memory.checkpointer, "adelete_thread", stuck)
    with pytest.raises(ChatFailure, match="cleanup_failed"):
        await memory.send(1, "second", thread_id=first.thread_id)
    assert memory._dialogues[first.thread_id].retired is not None
    monkeypatch.setattr(memory.checkpointer, "adelete_thread", original)
    await memory.cleanup()
    assert memory._dialogues[first.thread_id].retired is None
    await memory.aclose()


@pytest.mark.asyncio
async def test_cancellation_before_commit_repeated_while_cleanup_is_pending():
    model_entered, cleanup_entered, release_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def wait(messages):
        model_entered.set()
        await wait_event(asyncio.Event())

    memory = ChatMemory(FakeModel([answer(), wait]), FakeExecutor(), limits=ChatLimits(cleanup_seconds=1.0))
    first = await memory.send(1, "first")
    original = memory.checkpointer.adelete_thread

    async def delayed(internal):
        cleanup_entered.set()
        await wait_event(release_cleanup)
        await original(internal)

    memory.checkpointer.adelete_thread = delayed

    async def caller():
        try:
            await memory.send(1, "cancelled", thread_id=first.thread_id)
        finally:
            await wait_event(cleanup_entered)
            await wait_event(asyncio.Event())

    task = asyncio.create_task(caller())
    await wait_event(model_entered)
    task.cancel()
    await wait_event(cleanup_entered)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert memory._worker is not None and not memory._worker.done()
    release_cleanup.set()
    await settled(memory)
    assert len(await memory.history(1, first.thread_id)) == 1
    await memory.aclose()


@pytest.mark.asyncio
async def test_cancel_during_tool_node_cleans_and_preserves_previous():
    from chat_fakes import request, call
    entered = asyncio.Event()

    async def wait(call, context):
        entered.set()
        await wait_event(asyncio.Event())

    memory = ChatMemory(FakeModel([answer(), request(call())]), FakeExecutor(wait))
    first = await memory.send(1, "first")
    original_history = await memory.history(1, first.thread_id)
    original_count = await checkpoint_count(memory)
    task = asyncio.create_task(memory.send(1, "cancel tool", thread_id=first.thread_id))
    await wait_event(entered)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await settled(memory)
    assert await memory.history(1, first.thread_id) == original_history
    assert await checkpoint_count(memory) == original_count
    await memory.aclose()


@pytest.mark.asyncio
async def test_pending_exception_write_is_sanitized_through_public_api():
    memory = ChatMemory(FakeModel(), FakeExecutor())
    first = await memory.send(1, "first")
    internal = memory._dialogues[first.thread_id].current
    saved = await memory.checkpointer.aget_tuple({"configurable": {"thread_id": internal}})
    await memory.checkpointer.aput_writes(saved.config, [("__error__", RuntimeError("private-credential"))], "synthetic")
    restored = await memory.checkpointer.aget_tuple(saved.config)
    assert restored.pending_writes
    assert not any(isinstance(value, BaseException) for _, _, value in restored.pending_writes)
    assert "private-credential" not in str(restored.pending_writes)
    await memory.aclose()


@pytest.mark.asyncio
async def test_closed_service_and_pre_worker_failure_release_admission(monkeypatch):
    from contextlib import contextmanager
    from app import chat_memory

    memory = ChatMemory(FakeModel(), FakeExecutor())
    thread = await memory.create_thread(1)
    original = chat_memory.untraced

    @contextmanager
    def broken():
        raise RuntimeError("private-bootstrap-error")
        yield

    monkeypatch.setattr(chat_memory, "untraced", broken)
    with pytest.raises(ChatFailure, match="workflow_unavailable"):
        await memory.send(1, "first", thread_id=thread)
    monkeypatch.setattr(chat_memory, "untraced", original)
    assert not memory._dialogues[thread].active
    await memory.send(1, "recovered", thread_id=thread)
    await memory.aclose()
    with pytest.raises(ChatFailure, match="closed"):
        await memory.send(1, "closed")


def test_failure_codes_cannot_carry_private_exception_text():
    failure = ChatFailure("private-api-key", cause_code="private-db-string")
    assert str(failure) == "workflow_unavailable" and failure.cause_code is None


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [None, True, False, "1", 0, -1, 2**63, 1.0, [], {}])
@pytest.mark.parametrize("operation", ["send", "create", "history"])
async def test_review_invalid_owner_rejected_before_any_memory_access(owner, operation):
    model, executor = FakeModel(), FakeExecutor()
    memory = ChatMemory(model, executor)
    thread = await memory.create_thread(1)
    before = dict(memory._dialogues)
    read = AsyncMock(side_effect=AssertionError("must not read checkpoints"))
    listing = AsyncMock(side_effect=AssertionError("must not list checkpoints"))
    deletion = AsyncMock(side_effect=AssertionError("must not delete checkpoints"))
    memory.checkpointer.aget_tuple = read
    memory.checkpointer.alist = listing
    memory.checkpointer.adelete_thread = deletion
    with pytest.raises(ChatFailure, match="invalid_owner"):
        if operation == "send":
            await memory.send(owner, "synthetic")
        elif operation == "create":
            await memory.create_thread(owner)
        else:
            await memory.history(owner, thread)
    assert memory._dialogues == before and not model.seen and not executor.calls
    read.assert_not_called()
    listing.assert_not_called()
    deletion.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("thread_id", [None, "", "bad", str(uuid4()), 0, False, [], {}, uuid4()])
async def test_review_history_requires_existing_uuid_without_allocating(thread_id):
    model = FakeModel()
    memory = ChatMemory(model, FakeExecutor(), limits=ChatLimits(owner_threads=1))
    before = dict(memory._dialogues)
    read = AsyncMock(side_effect=AssertionError("must not read checkpoints"))
    memory.checkpointer.aget_tuple = read
    for _ in range(2):
        with pytest.raises(ChatFailure, match="thread_not_found"):
            await memory.history(1, thread_id)
    assert memory._dialogues == before and not model.seen
    read.assert_not_called()
    # No hidden dialogue consumed the only owner slot.
    created = await memory.create_thread(1)
    assert isinstance(created, UUID) and len(memory._dialogues) == 1
    await memory.aclose()


@pytest.mark.asyncio
async def test_review_cancelled_close_preserves_active_worker_refs_and_retry_cleans_writes():
    entered, cancel_seen, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def delayed_cancellation(messages):
        entered.set()
        try:
            await wait_event(release)
        except asyncio.CancelledError:
            cancel_seen.set()
            await wait_event(release)
        return answer("synthetic late answer")

    memory = ChatMemory(FakeModel([answer(), delayed_cancellation]), FakeExecutor())
    first = await memory.send(1, "first")
    sender = asyncio.create_task(memory.send(1, "second", thread_id=first.thread_id))
    await wait_event(entered)
    item = memory._dialogues[first.thread_id]
    original_current, temporary = item.current, item.retired
    snapshots = [saved async for saved in memory.checkpointer.alist(None)]
    worker = memory._worker
    closer = asyncio.create_task(memory.aclose())
    try:
        await wait_event(cancel_seen)
        closer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(closer, 3)
        assert not worker.done()
        assert memory._dialogues[first.thread_id] is item
        assert (item.current, item.retired) == (original_current, temporary)
        assert await memory.checkpointer.aget_tuple({"configurable": {"thread_id": temporary}}) is not None
        with pytest.raises(ChatFailure, match="closed"):
            await memory.send(1, "no new admission")
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(sender, return_exceptions=True), 3)
        await settled(memory)
    await memory.aclose()
    await memory.aclose()  # Completed close is repeatable as well.
    assert not memory._dialogues and await checkpoint_count(memory) == 0
    # Recreate every known checkpoint ID to detect orphaned pending writes.
    for saved in snapshots:
        assert await memory.checkpointer.aget_tuple(saved.config) is None
        await memory.checkpointer.aput(saved.config, saved.checkpoint, saved.metadata, {})
        restored = await memory.checkpointer.aget_tuple(saved.config)
        assert not restored.pending_writes
        await memory.checkpointer.adelete_thread(saved.config["configurable"]["thread_id"])
    assert await checkpoint_count(memory) == 0


@pytest.mark.asyncio
async def test_review_close_handles_workers_own_cancellation_without_cancelling_caller():
    entered = asyncio.Event()

    async def wait(messages):
        entered.set()
        await wait_event(asyncio.Event())

    memory = ChatMemory(FakeModel([answer(), wait]), FakeExecutor())
    first = await memory.send(1, "first")
    sender = asyncio.create_task(memory.send(1, "second", thread_id=first.thread_id))
    await wait_event(entered)
    await asyncio.wait_for(memory.aclose(), 3)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(sender, 3)
    assert not memory._dialogues and await checkpoint_count(memory) == 0
    await memory.aclose()


@pytest.mark.asyncio
async def test_review_cancelled_close_after_commit_keeps_published_state_until_retry():
    memory = ChatMemory(FakeModel(), FakeExecutor(), limits=ChatLimits(cleanup_seconds=1.0))
    first = await memory.send(1, "first")
    entered, release = asyncio.Event(), asyncio.Event()
    original_delete = memory.checkpointer.adelete_thread

    async def delayed(internal):
        entered.set()
        await wait_event(release)
        await original_delete(internal)

    memory.checkpointer.adelete_thread = delayed
    sender = asyncio.create_task(memory.send(1, "committed", thread_id=first.thread_id))
    await wait_event(entered)
    item = memory._dialogues[first.thread_id]
    current, retired = item.current, item.retired
    closer = asyncio.create_task(memory.aclose())
    asyncio.get_running_loop().call_soon(closer.cancel)
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(closer, 3)
        assert memory._dialogues[first.thread_id] is item
        assert (item.current, item.retired) == (current, retired)
        assert item.active
    finally:
        release.set()
        await asyncio.wait_for(sender, 3)
        await settled(memory)
    saved = await memory.checkpointer.aget_tuple({"configurable": {"thread_id": current}})
    assert saved.checkpoint["channel_values"]["turns"][-1][0]["parts"][0]["text"] == "committed"
    await memory.aclose()
    assert not memory._dialogues and await checkpoint_count(memory) == 0
