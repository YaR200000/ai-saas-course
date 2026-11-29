import asyncio

import pytest

from app.chat_memory import ChatMemory
from app.chat_types import Message, Part, ToolCall, ToolResult
from chat_network_guard import network_guard

PERIOD = {"start_date": "2026-06-01", "end_date": "2026-06-30"}


@pytest.fixture(autouse=True)
def offline_chat():
    with network_guard() as guard:
        yield guard
    assert guard.attempts == 0, "A chat test attempted unexpected networking"


def answer(text="synthetic answer", **kwargs):
    return Message(role="model", parts=[Part(text=text, **kwargs)])


def call(identifier="call1", name="get_transactions_summary", arguments=None):
    return ToolCall(id=identifier, name=name, arguments={"period": PERIOD} if arguments is None else arguments)


def request(*calls):
    return Message(role="model", parts=[Part(call=item) for item in calls])


class FakeModel:
    def __init__(self, replies=None):
        self.replies = list(replies or [])
        self.seen = []

    async def generate(self, messages):
        self.seen.append(messages)
        reply = self.replies.pop(0) if self.replies else answer()
        if isinstance(reply, BaseException):
            raise reply
        if callable(reply):
            return await reply(messages)
        return reply


class FakeExecutor:
    def __init__(self, callback=None):
        self.calls = []
        self.callback = callback

    async def execute(self, tool_call, context):
        self.calls.append((tool_call, context))
        if self.callback:
            return await self.callback(tool_call, context)
        return ToolResult(call_id=tool_call.id, name=tool_call.name, data={"total": "12.30"})


async def settled(memory):
    # The app's private worker is inspected only by tests, never saver internals.
    worker = memory._worker
    if worker is not None:
        await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), timeout=3)
    await asyncio.sleep(0)


async def wait_event(event, timeout=3):
    """Bound deterministic synchronization, including intentional blocked fakes."""
    await asyncio.wait_for(event.wait(), timeout)


async def checkpoint_count(memory):
    return len([item async for item in memory.checkpointer.alist(None)])
