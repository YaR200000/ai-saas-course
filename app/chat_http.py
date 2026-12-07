"""Local chat HTTP boundary and one-event-loop lifecycle; no environment loading."""
import asyncio
from collections import deque
from contextlib import suppress
import logging
import math
import time
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError, field_validator

from app.ai_analysis import KYIV, kyiv_now
from app.ai_action_schemas import ActionResponse
from app.chat_types import ChatFailure, Contract
from app.security import require_admin

logger = logging.getLogger(__name__)
MAX_BODY_BYTES = 32768


class ChatRequest(Contract):
    message: str = Field(min_length=1, max_length=4000)
    thread_id: UUID | None = None

    @field_validator("message")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Blank message")
        return value


class ChatResponse(Contract):
    actions: list[ActionResponse] = Field(default_factory=list, max_length=3)
    answer: str = Field(min_length=1, max_length=8000)
    thread_id: UUID


def failure(code, status, *, retry_after=None, committed=False):
    headers = {"Retry-After": str(max(1, math.ceil(retry_after)))} if retry_after is not None else None
    return JSONResponse({"detail": {"code": code, "committed": committed}}, status_code=status, headers=headers)


class ChatLimited(Exception):
    def __init__(self, retry_after):
        self.retry_after = retry_after


class ChatLimiter:
    """Bounded rolling minute windows; provider attempts also have a Kyiv day cap."""
    def __init__(self, *, clock=time.monotonic, now=kyiv_now):
        self.clock, self.now = clock, now
        self.turns, self.attempts = deque(), deque()
        self.day, self.count = None, 0

    def _window(self, values):
        tick = self.clock()
        while values and tick - values[0] >= 60:
            values.popleft()
        return tick

    def turn(self):
        tick = self._window(self.turns)
        if len(self.turns) >= 10:
            raise ChatLimited(60 - (tick - self.turns[0]))
        self.turns.append(tick)

    def provider_retry_after(self):
        from datetime import datetime, timedelta
        now = self.now().astimezone(KYIV)
        if self.day != now.date():
            self.day, self.count = now.date(), 0
        tick = self._window(self.attempts)
        if self.count >= 60:
            midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), KYIV)
            return midnight.timestamp() - now.timestamp()
        if len(self.attempts) >= 6:
            return 60 - (tick - self.attempts[0])
        return None

    def provider(self):
        if self.provider_retry_after() is not None:
            raise ChatFailure("provider_limited")
        self.attempts.append(self.clock())
        self.count += 1


class _MeteredModel:
    def __init__(self, adapter, limiter):
        self.adapter, self.limiter = adapter, limiter

    async def generate(self, messages):
        # Each graph model invocation is one SDK attempt (SDK retries disabled).
        self.limiter.provider()
        return await self.adapter.generate(messages)


class ChatRuntime:
    def __init__(self, *, cleanup_interval=60):
        self.memory = self.adapter = self.cleanup_task = None
        self.limiter = ChatLimiter()
        self.cleanup_interval = cleanup_interval
        self.closing = False
        self.requests = set()

    def configure(self, key, settings, session_factory):
        startup_logger = logging.getLogger("uvicorn.error")
        startup_logger.info("startup_chat_import_begin")
        from app.chat_memory import ChatMemory
        from app.chat_tool_executor import FinancialToolExecutor
        from app.gemini_chat_client import GeminiChatClient
        startup_logger.info("startup_chat_import_complete")
        self.adapter = GeminiChatClient(key, settings)
        self.memory = ChatMemory(_MeteredModel(self.adapter, self.limiter), FinancialToolExecutor(session_factory))
        self.cleanup_task = asyncio.create_task(self._maintenance())

    async def _maintenance(self):
        while True:
            await asyncio.sleep(self.cleanup_interval)
            try:
                await self.memory.cleanup()
            except ChatFailure as error:
                if error.code not in {"chat_busy", "thread_busy", "closed"}:
                    logger.warning("chat_maintenance_failed")

    async def aclose(self):
        self.closing = True
        if self.cleanup_task is not None:
            self.cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.cleanup_task
        try:
            if self.memory is not None:
                await self.memory.aclose()  # Cancels compute; drains shielded cleanup.
        finally:
            # Analysis and chat request tasks must release resources before SDK/DB.
            if self.requests:
                await asyncio.gather(*tuple(self.requests), return_exceptions=True)
            if self.adapter is not None:
                await self.adapter.aclose()


async def track_ai_request(request: Request):
    runtime = getattr(request.app.state, "chat_runtime", None)
    if runtime is not None and runtime.closing:
        raise HTTPException(503, {"code": "service_closing", "committed": False})
    task = asyncio.current_task()
    if runtime is not None:
        runtime.requests.add(task)
    try:
        yield
    finally:
        if runtime is not None:
            runtime.requests.discard(task)


ERROR_STATUS = {
    "pending_quota": 429, "actions_unavailable": 503, "thread_not_found": 404, "thread_busy": 409, "chat_busy": 409,
    "thread_quota": 429, "context_limit": 413, "answer_limit": 502,
    "timeout": 504, "provider_limited": 429, "model_unavailable": 503,
    "invalid_model": 502, "model_budget": 502, "tool_budget": 502,
    "cleanup_failed": 503, "closed": 503, "invalid_message": 422,
}


async def chat_endpoint(request: Request):
    # Manual parsing deliberately avoids FastAPI's pre-dependency body parsing.
    try:
        await require_admin(request)
    except HTTPException as error:
        response = failure("unauthorized" if error.status_code == 401 else "authorization_unavailable", error.status_code)
        if error.headers:
            response.headers.update(error.headers)
        return response
    runtime = request.app.state.chat_runtime
    if runtime.closing:
        return failure("service_closing", 503)
    body = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY_BYTES:
                    return failure("request_too_large", 413)
                body.extend(chunk)
    except TimeoutError:
        return failure("request_timeout", 408)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        return failure("invalid_request", 422)
    try:
        data = ChatRequest.model_validate_json(bytes(body))
    except (ValidationError, ValueError):
        return failure("invalid_request", 422)
    if runtime.memory is None:
        return failure("chat_unavailable", 503)
    try:
        runtime.limiter.turn()
        result = await runtime.memory.send(request.app.state.allowed_user_id, data.message, thread_id=data.thread_id)
        return ChatResponse(answer=result.answer, thread_id=result.thread_id, actions=list(result.actions))
    except ChatLimited as error:
        return failure("rate_limited", 429, retry_after=error.retry_after)
    except ChatFailure as error:
        retry = runtime.limiter.provider_retry_after() if error.code == "provider_limited" else None
        return failure(error.code, ERROR_STATUS.get(error.code, 503), retry_after=retry, committed=error.committed)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.error("chat_request_failed")
        return failure("chat_unavailable", 503)
