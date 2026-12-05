"""Actual headless React/HTTP/PostgreSQL stack; synthetic model, no live Gemini."""
import asyncio
from pathlib import Path
import socket
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
import uvicorn

from app.api import app
from app.chat_http import ChatLimiter
from app.chat_memory import ChatMemory
from app.chat_tool_executor import FinancialToolExecutor
from app.models import ActionAuditLog, PendingAction, Transaction
from chat_fakes import FakeModel, answer, call, request
from test_ai_actions_postgres import actions_lab, CREATE


@pytest.mark.asyncio
async def test_react_actions_postgres(actions_lab, monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    node = root / '.tools/node-v24.11.1-win-x64/node.exe'
    edge = Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')
    if not node.exists() or not edge.exists():
        pytest.skip('Installed Node and Edge required for actual browser integration')
    replies = []
    for index in range(5):
        name, payload = ('update_category', dict(transaction_id='1', category='Нова категорія')) if index == 1 else (CREATE['action_type'], CREATE['payload'])
        replies.extend([request(call(f'a{index}', name, payload)), answer('Лише пропозиція, потрібне підтвердження.')])
    memory = ChatMemory(FakeModel(replies), FinancialToolExecutor(actions_lab.factory))
    monkeypatch.setattr(app.state, 'session_factory', actions_lab.factory, raising=False)
    monkeypatch.setattr(app.state, 'allowed_user_id', 1, raising=False)
    monkeypatch.setattr(app.state, 'admin_password', b'synthetic-admin', raising=False)
    monkeypatch.setattr(app.state, 'chat_runtime', SimpleNamespace(closing=False, requests=set(), memory=memory, limiter=ChatLimiter()), raising=False)
    listener = socket.socket(); listener.bind(('127.0.0.1', 0)); listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, lifespan='off', log_level='error', access_log=False, proxy_headers=False))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        for _ in range(100):
            if server.started: break
            await asyncio.sleep(.05)
        assert server.started
        process = await asyncio.create_subprocess_exec(str(node), 'tests/actions-browser-integration.mjs',
            f'http://127.0.0.1:{port}', str(tmp_path / 'edge-profile'), str(edge), cwd=root / 'frontend',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), 150)
        except BaseException:
            if process.returncode is None: process.kill()
            await process.wait()
            raise
        assert process.returncode == 0, (stdout + stderr).decode('utf-8', errors='replace')
        assert b'ACTIONS_BROWSER_OK' in stdout
        print(stdout.decode('utf-8', errors='replace'))
        async with actions_lab.factory() as session:
            assert await session.scalar(select(func.count()).select_from(Transaction)) == 2
            assert await session.scalar(select(func.sum(Transaction.amount))) == __import__('decimal').Decimal('24.60')
            assert await session.scalar(select(func.count()).select_from(ActionAuditLog).where(ActionAuditLog.event_type == 'confirmed')) == 3
            assert await session.scalar(select(func.count()).select_from(PendingAction).where(PendingAction.status == 'pending')) == 0
    finally:
        server.should_exit = True
        await task
        listener.close()
        await memory.aclose()
