"""One-process dialogue ownership and bounded, published-checkpoint rotation."""
from app.tracing_policy import disable_external_tracing, untraced

disable_external_tracing()

import asyncio
from contextvars import Context
from dataclasses import dataclass, field
import logging
import secrets
import time
from uuid import UUID, uuid4

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from app.chat_graph import build_chat_graph, initial_state
from app.chat_types import ChatFailure, ChatLimits, ChatResult, ExecutionContext, Message

logger = logging.getLogger(__name__)


class ChatCheckpointer(InMemorySaver):
    """Public extension hook: never persist raw runner cancellation exceptions."""
    def __init__(self):
        super().__init__(serde=JsonPlusSerializer(pickle_fallback=False, allowed_msgpack_modules=()))

    def put_writes(self, config, writes, task_id, task_path=""):
        safe = [(channel, {"failure": "cancelled" if isinstance(value, asyncio.CancelledError)
                           else "workflow_failed"} if isinstance(value, BaseException) else value)
                for channel, value in writes]
        return super().put_writes(config, safe, task_id, task_path)


@dataclass
class _Dialogue:
    owner: int
    last_seen: float
    alias_key: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)
    current: str | None = None
    retired: str | None = None
    active: bool = False


class ChatMemory:
    """All access belongs to one event loop. No authorization is inferred here.

    Caller cancellation cancels compute once, but never the cleanup phase.
    A strong reference to a single worker holds global admission until cleanup
    finishes. Failed deletion retains at most one retired ID per dialogue.
    """
    def __init__(self, model, executor, *, limits=None, clock=time.monotonic, saver=None):
        self.executor = executor
        self.limits = limits or ChatLimits()
        self.clock = clock
        self.checkpointer = saver if saver is not None else ChatCheckpointer()
        self.graph = build_chat_graph(model, executor, self.checkpointer, self.limits)
        self._dialogues: dict[UUID, _Dialogue] = {}
        self._worker: asyncio.Task | None = None
        self._phase = "idle"
        self._closed = False

    @staticmethod
    def _owner(owner):
        if type(owner) is not int or not 1 <= owner <= 2**63 - 1:
            raise ChatFailure("invalid_owner")

    def _lookup(self, owner, thread_id):
        self._owner(owner)
        if type(thread_id) is not UUID:
            raise ChatFailure("thread_not_found")
        item = self._dialogues.get(thread_id)
        if item is None or item.owner != owner or (
            not item.active and self.clock() - item.last_seen >= self.limits.ttl_seconds
        ):
            raise ChatFailure("thread_not_found")
        return item

    def _new(self, owner):
        if len(self._dialogues) >= self.limits.total_threads or sum(
            item.owner == owner for item in self._dialogues.values()
        ) >= self.limits.owner_threads:
            raise ChatFailure("thread_quota")
        thread = uuid4()
        self._dialogues[thread] = _Dialogue(owner, self.clock())
        return thread, self._dialogues[thread]

    async def _delete(self, internal):
        try:
            await asyncio.wait_for(self.checkpointer.adelete_thread(internal), self.limits.cleanup_seconds)
        except asyncio.CancelledError:
            raise
        except Exception:
            raise ChatFailure("cleanup_failed") from None

    async def _retire(self, item):
        if item.retired is not None:
            await self._delete(item.retired)
            item.retired = None

    async def _recover_and_expire(self):
        # Stop on first cleanup failure. No new checkpoint thread is admitted.
        for thread, item in list(self._dialogues.items()):
            if item.active:
                continue
            await self._retire(item)
            if self.clock() - item.last_seen >= self.limits.ttl_seconds:
                if item.current is not None:
                    await self._delete(item.current)
                del self._dialogues[thread]

    async def _history(self, item):
        if item.current is None:
            return []
        saved = await self.checkpointer.aget_tuple({"configurable": {"thread_id": item.current}})
        if saved is None:
            raise ChatFailure("memory_unavailable")
        # Public checkpoint structure; no use of saver storage/writes/blobs.
        turns = saved.checkpoint["channel_values"]["turns"]
        return [[Message.model_validate(message).model_dump(mode="json") for message in turn] for turn in turns]

    def _finished(self, worker):
        if self._worker is not worker:
            if not worker.cancelled():
                worker.exception()
            return
        # Observe abandoned failures without logging exception text or content.
        if not worker.cancelled():
            error = worker.exception()
            if error is not None:
                logger.warning("chat_operation_failed", extra={
                    "chat_status": error.code if isinstance(error, ChatFailure) else "unavailable",
                    "committed": getattr(error, "committed", False),
                })
        if self._worker is worker:
            # Also handle cancellation before the worker coroutine first runs.
            for item in self._dialogues.values():
                item.active = False
            self._worker = None
            self._phase = "idle"

    async def _launch(self, operation, owner=None, thread_id=None, message=None):
        # Ownership validation precedes admission and any checkpointer access.
        if operation != "cleanup":
            self._owner(owner)
        if operation == "history" and type(thread_id) is not UUID:
            raise ChatFailure("thread_not_found")
        if self._worker is not None and self._worker.done():
            self._finished(self._worker)
        item = None
        if thread_id is not None:
            item = self._lookup(owner, thread_id)
            if item.active:
                raise ChatFailure("thread_busy")
        if self._closed:
            raise ChatFailure("closed")
        if self._worker is not None and not self._worker.done():
            raise ChatFailure("chat_busy")
        if item is not None:
            item.active = True
        self._phase = "compute"

        async def isolated():
            try:
                with untraced():
                    return await self._operate(operation, owner, thread_id, item, message)
            except (ChatFailure, asyncio.CancelledError):
                raise
            except Exception:
                raise ChatFailure("workflow_unavailable") from None

        worker = asyncio.create_task(isolated(), context=Context())
        self._worker = worker
        worker.add_done_callback(self._finished, context=Context())
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            if self._phase == "compute" and not worker.done():
                worker.cancel()
            raise

    async def _operate(self, operation, owner, thread, item, message):
        committed = False
        failure = None
        result = None
        # Reserve a small part of the total 90 s for cooperative cleanup.
        reserve = min(self.limits.cleanup_seconds, self.limits.deadline_seconds / 10)
        deadline = asyncio.get_running_loop().time() + self.limits.deadline_seconds
        try:
            async with asyncio.timeout_at(deadline - reserve):
                await self._recover_and_expire()
                if operation == "cleanup":
                    return None
                if item is not None:
                    # Existing item was skipped by global recovery while active.
                    await self._retire(item)
                elif operation in ("send", "create"):
                    thread, item = self._new(owner)
                    item.active = True
                else:
                    raise ChatFailure("thread_not_found")
                if operation == "create":
                    return thread
                turns = await self._history(item)
                if operation == "history":
                    return turns
                internal = str(uuid4())
                turn_id = uuid4()  # Server identity, stable for this workflow publication.
                item.retired = internal  # Keep a cleanup reference before first write.
                state = initial_state(turns, message, self.limits)
                context = ExecutionContext(owner, thread, item.alias_key)
                output = await self.graph.ainvoke(
                    state, {"configurable": {"thread_id": internal}, "recursion_limit": 16,
                            "callbacks": []}, context=context)
                if output["error"]:
                    raise ChatFailure(output["error"])
                if not output["answer"]:
                    raise ChatFailure("incomplete_workflow")
                actions = ()
                if output["intents"]:
                    # DB proposals commit before volatile publication. If cancellation
                    # or cleanup loses the response, authenticated GET recovers them.
                    actions = tuple(await self.executor.publish(owner, thread, turn_id, output["intents"]))
                # COMMIT: no await. Caller cancellation after this cannot undo it.
                previous = item.current
                item.current, item.retired = internal, previous
                item.last_seen = self.clock()
                committed = True
                result = ChatResult(output["answer"], thread, actions)
        except asyncio.CancelledError:
            failure = asyncio.CancelledError()
        except TimeoutError:
            failure = ChatFailure("timeout", committed=committed)
        except ChatFailure as error:
            failure = ChatFailure(error.code, committed=committed)
        except Exception:
            failure = ChatFailure("workflow_unavailable", committed=committed)
        finally:
            # Caller cancellation never cancels this worker during maintenance.
            self._phase = "cleanup"
            try:
                if item is not None and item.retired is not None:
                    remaining = max(0.001, deadline - asyncio.get_running_loop().time())
                    async with asyncio.timeout(min(reserve, remaining)):
                        await self._retire(item)
            except (Exception, asyncio.CancelledError):
                failure = ChatFailure("cleanup_failed", committed=committed,
                                      cause_code=getattr(failure, "code", "cancelled" if failure else None))
            finally:
                if item is not None:
                    item.active = False
                    if operation == "send" and item.current is None and item.retired is None:
                        self._dialogues.pop(thread, None)
        if failure is not None:
            raise failure from None
        return result

    async def create_thread(self, owner_id):
        return await self._launch("create", owner_id)

    async def send(self, owner_id, message, *, thread_id=None):
        if type(message) is not str or not message.strip() or len(message) > 4000:
            raise ChatFailure("invalid_message")
        return await self._launch("send", owner_id, thread_id, message)

    async def history(self, owner_id, thread_id):
        return await self._launch("history", owner_id, thread_id)

    async def cleanup(self):
        await self._launch("cleanup")

    async def aclose(self):
        self._closed = True
        if self._worker is not None:
            worker = self._worker
            if self._phase == "compute":
                worker.cancel()
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                # Shield also raises when the closing caller is cancelled.
                # Never erase references while the worker can still write.
                if not worker.done() or asyncio.current_task().cancelling():
                    raise
            except ChatFailure:
                pass
        for thread, item in list(self._dialogues.items()):
            await self._retire(item)
            if item.current is not None:
                await self._delete(item.current)
            del self._dialogues[thread]
