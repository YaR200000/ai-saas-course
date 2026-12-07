"""Fresh-process production startup: no SDK, graph, network or real credentials."""
import os
from pathlib import Path
import subprocess
import sys


def test_production_startup_without_ai_imports():
    code = r'''
import importlib.abc
import io
import logging
import socket
import sys
from unittest.mock import AsyncMock

blocked = ("google.genai", "langgraph", "langchain_core", "langsmith",
           "app.chat_memory", "app.chat_graph", "app.chat_tool_executor",
           "app.gemini_chat_client")
class NoHeavyAI(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == n or fullname.startswith(n + ".") for n in blocked):
            raise AssertionError("Heavy AI import during production startup: " + fullname)
sys.meta_path.insert(0, NoHeavyAI())
def no_network(*args, **kwargs):
    raise AssertionError("Network forbidden")
# Keep Windows' internal event-loop socketpair available.
socket.create_connection = no_network
socket.getaddrinfo = no_network
stream = io.StringIO()
handler = logging.StreamHandler(stream)
logger = logging.getLogger("uvicorn.error")
logger.setLevel(logging.INFO)
logger.addHandler(handler)

from fastapi.testclient import TestClient
import app.api as api
from app.render_app import app
engine = AsyncMock()
api.create_database_engine = lambda: engine
api.check_schema_ready = AsyncMock()
api.create_session_factory = lambda _: None
with TestClient(app, base_url="http://course.example") as client:
    assert client.get("/health").status_code == 200
    assert client.get("/api/summary").status_code == 401
    assert app.state.gemini is None
    assert app.state.chat_runtime.memory is None
    assert app.state.chat_runtime.adapter is None
assert not any(n == p or n.startswith(p + ".") for n in sys.modules for p in blocked)
engine.dispose.assert_awaited_once()
messages = stream.getvalue().splitlines()
assert messages == ["startup_lifespan_begin", "startup_db_engine_begin",
                    "startup_db_engine_complete", "startup_db_readiness_begin",
                    "startup_db_readiness_complete", "startup_ready"], messages
print("production startup and fixed logs verified")
'''
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP"}}
    env.update({
        "APP_ENV": "production", "AI_ENABLED": "false",
        "DATABASE_URL": "postgresql+psycopg://synthetic:secret-db@invalid/db",
        "API_ALLOWED_USER_ID": "1", "ADMIN_USERNAME": "synthetic-admin",
        "ADMIN_PASSWORD": "synthetic-password-never-log",
        "ADMIN_SESSION_SECRET": "synthetic-session-secret-never-log-" * 2,
        "GEMINI_API_KEY": "synthetic-key-never-log",
        "APP_PUBLIC_ORIGIN": "https://course.example",
        "APP_ALLOWED_HOSTS": "course.example", "PORT": "10000",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    result = subprocess.run([sys.executable, "-c", code], env=env,
                            cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    for secret in (env["DATABASE_URL"], env["ADMIN_PASSWORD"],
                   env["ADMIN_SESSION_SECRET"], env["GEMINI_API_KEY"]):
        assert secret not in result.stdout + result.stderr
