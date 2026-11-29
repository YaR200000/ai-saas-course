import asyncio
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from app.chat_memory import ChatMemory
from app.tracing_policy import TRACING_SETTINGS, disable_external_tracing
from chat_fakes import FakeExecutor, FakeModel, answer, offline_chat
from chat_network_guard import network_guard


def test_inherited_flags_and_credentials_are_overridden(monkeypatch):
    for name in TRACING_SETTINGS:
        monkeypatch.setenv(name, "true")
    for name in ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "LANGSMITH_ENDPOINT", "LANGCHAIN_HANDLER"):
        monkeypatch.setenv(name, "synthetic-do-not-log")
    disable_external_tracing()
    assert all(os.environ[name] == value for name, value in TRACING_SETTINGS.items())
    assert all(name not in os.environ for name in (
        "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "LANGSMITH_ENDPOINT", "LANGCHAIN_HANDLER"))


@pytest.mark.asyncio
async def test_existing_tracing_context_is_isolated_without_clients(monkeypatch):
    import langsmith
    from langsmith.run_helpers import get_tracing_context, tracing_context
    from langsmith.utils import tracing_is_enabled

    constructions = []

    def forbidden_client(*args, **kwargs):
        constructions.append(True)
        raise AssertionError("No tracing client is permitted")

    monkeypatch.setattr(langsmith, "Client", forbidden_client)
    observed = []

    async def check(messages):
        context = get_tracing_context()
        observed.append(context)
        assert tracing_is_enabled() is False
        assert context["parent"] is None and context["client"] is None
        assert not context["metadata"] and not context["tags"]
        return answer()

    memory = ChatMemory(FakeModel([check]), FakeExecutor())
    with tracing_context(enabled=True, parent=False, client=object(),
                         metadata={"private": "synthetic"}, tags=["inherited"]):
        assert tracing_is_enabled() is True
        await memory.send(1, "question")
        # Caller context is restored, not silently modified.
        assert tracing_is_enabled() is True
    assert observed and not constructions
    await memory.aclose()


@pytest.mark.asyncio
async def test_inherited_langchain_callbacks_do_not_observe_chat():
    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.runnables import RunnableLambda

    names = []

    class Spy(BaseCallbackHandler):
        def on_chain_start(self, serialized, inputs, **kwargs):
            names.append(kwargs.get("name"))

    memory = ChatMemory(FakeModel(), FakeExecutor())

    async def outer(value):
        return await memory.send(1, "private synthetic message")

    await RunnableLambda(outer).ainvoke({}, config={"callbacks": [Spy()], "run_name": "outer_synthetic"})
    assert names == ["outer_synthetic"]
    await memory.aclose()


def test_bootstrap_precedes_ai_import_in_fresh_process():
    code = r'''
import os, sys
sys.path.insert(0, str(__import__('pathlib').Path.cwd() / 'tests'))
from chat_network_guard import network_guard
with network_guard() as guard:
    import app
    assert not any(name.startswith('langgraph') for name in sys.modules)
    assert os.environ['LANGSMITH_TRACING'] == 'false'
    assert os.environ['LANGSMITH_TRACING_V2'] == 'false'
    assert os.environ['OTEL_SDK_DISABLED'] == 'true'
    assert 'LANGSMITH_API_KEY' not in os.environ
    import app.chat_memory
    assert guard.attempts == 0
print('bootstrap order OK; network attempts=0')
'''
    env = os.environ.copy()
    env.update(LANGSMITH_TRACING="true", LANGSMITH_TRACING_V2="true",
               LANGSMITH_API_KEY="synthetic-key", LANGCHAIN_TRACING_V2="true")
    result = subprocess.run([sys.executable, "-B", "-c", code], env=env,
                            cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, "Bootstrap subprocess failed (raw stderr omitted)"
    assert "network attempts=0" in result.stdout


def test_network_guard_self_check():
    with network_guard() as guard:
        with pytest.raises(AssertionError, match="Unexpected networking"):
            socket.create_connection(("192.0.2.1", 443))
        with pytest.raises(AssertionError, match="Unexpected networking"):
            socket.getaddrinfo("synthetic.invalid", 443)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
            with pytest.raises(AssertionError, match="Unexpected networking"):
                connection.sendto(b"synthetic", ("192.0.2.1", 9))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            with pytest.raises(AssertionError, match="Unexpected networking"):
                connection.connect(("127.0.0.1", 9))
        assert guard.attempts == 4
