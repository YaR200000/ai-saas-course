"""Authenticated recovery and explicit decisions; no client financial payload."""
import asyncio
import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.ai_action_schemas import ActionResponse
from app.ai_actions import ActionFailure, get_action, list_actions, resolve_action
from app.security import require_admin

router = APIRouter(prefix="/api/ai/actions")
logger = logging.getLogger(__name__)


async def boundary(request, operation=None):
    await require_admin(request)
    try:
        action_id = UUID(request.path_params["action_id"]) if "action_id" in request.path_params else None
    except (ValueError, TypeError):
        raise HTTPException(422, {"code": "invalid_action_id"}) from None
    if request.query_params and (action_id is not None or list(request.query_params.multi_items()) != [("status", "pending")]):
        raise HTTPException(422, {"code": "invalid_query"})
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if chunk:
                    raise HTTPException(422, {"code": "body_not_allowed"})
    except TimeoutError:
        raise HTTPException(408, {"code": "request_timeout"}) from None
    factory, owner_id = request.app.state.session_factory, request.app.state.allowed_user_id
    try:
        async with asyncio.timeout(15):
            if operation:
                return await resolve_action(factory, owner_id, action_id, operation)
            if action_id:
                return await get_action(factory, owner_id, action_id)
            return await list_actions(factory, owner_id)
    except ActionFailure as error:
        raise HTTPException(error.status, {"code": error.code}) from None
    except Exception:
        logger.error("ai_action_request_unavailable")
        # In particular, commit may have succeeded. Recover via GET before deciding.
        return JSONResponse({"detail": {"code": "action_unavailable", "outcome_unknown": bool(operation)}}, status_code=503)


@router.get("", response_model=list[ActionResponse])
async def pending(request: Request):
    return await boundary(request)


@router.get("/{action_id}", response_model=ActionResponse)
async def detail(request: Request):
    return await boundary(request)


@router.post("/{action_id}/confirm", response_model=ActionResponse)
async def confirm(request: Request):
    return await boundary(request, "confirm")


@router.post("/{action_id}/cancel", response_model=ActionResponse)
async def cancel(request: Request):
    return await boundary(request, "cancel")
