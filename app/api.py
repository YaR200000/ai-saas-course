"""Local single-owner HTTP API. Run separately from the bot."""

from contextlib import asynccontextmanager
import asyncio
from decimal import Decimal, localcontext
from ipaddress import ip_address
import logging
import os
import re
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy import func, select, true

from app.database import create_database_engine, create_session_factory, database_configuration_code
from app.models import Category, Transaction
from app.schemas import AiAnalysisResponse, GeminiAnalysis, SummaryResponse, TransactionCreate, TransactionResponse
from app.schema_readiness import check_schema_ready
from app.security import require_admin
from app.transactions import create_transaction, delete_transaction
from app.ai_analysis import AnalysisLimited, AnalysisLimiter, load_financial_snapshot
from app.gemini_client import GeminiClient, GeminiFailure, GeminiSettings
from app.chat_http import ChatRuntime, ChatResponse, chat_endpoint, failure, track_ai_request
from app.ai_action_http import router as actions_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI):
    startup_logger = logging.getLogger("uvicorn.error")
    startup_logger.info("startup_lifespan_begin")
    # Never load .env on import, start polling, create tables or run migrations.
    if getattr(application.state, "production", False):
        from app.production import Settings, Sessions
        application.state.production_settings = Settings.load()
        application.state.sessions = Sessions(application.state.production_settings)
    elif os.getenv("APP_ENV") == "production":
        raise RuntimeError("Use app.render_app for production")
    raw = os.getenv("API_ALLOWED_USER_ID", "").strip()
    if not raw.isascii() or not raw.isdecimal() or not 0 < int(raw) <= 2**63 - 1:
        raise RuntimeError("API_ALLOWED_USER_ID must be a positive internal users.id.")
    application.state.allowed_user_id = int(raw)
    password = os.getenv("ADMIN_PASSWORD", "")
    application.state.admin_password = password.encode("utf-8") if password.strip() else None
    try:
        startup_logger.info("startup_db_engine_begin")
        engine = create_database_engine()
        startup_logger.info("startup_db_engine_complete")
    except Exception as error:
        code = database_configuration_code(error)
        logger.error("API database configuration is invalid. [%s]", code)
        raise RuntimeError("API database configuration is invalid. [" + code + "]") from None
    application.state.gemini = None
    application.state.chat_runtime = ChatRuntime()
    try:
        startup_logger.info("startup_db_readiness_begin")
        async with asyncio.timeout(30):
            await check_schema_ready(engine)
        startup_logger.info("startup_db_readiness_complete")
        application.state.session_factory = create_session_factory(engine)
        application.state.ai_limiter = AnalysisLimiter(20)
        key = os.getenv("GEMINI_API_KEY", "").strip()
        if key and not getattr(application.state, "production", False):
            try:
                settings = GeminiSettings.from_environment()
                application.state.ai_limiter = AnalysisLimiter(settings.daily_limit)
                application.state.gemini = GeminiClient(key, settings)
            except Exception:
                logger.error("ai_configuration_unavailable")
            try:
                settings = GeminiSettings.from_environment()
                application.state.chat_runtime.configure(key, settings, application.state.session_factory)
            except Exception:
                logger.error("chat_configuration_unavailable")
        startup_logger.info("startup_ready")
        yield
    finally:
        # Shield shutdown itself, not only compute: never dispose the engine
        # while a cancelled HTTP caller's worker is still doing cleanup.
        shutdown = asyncio.create_task(application.state.chat_runtime.aclose())
        cancelled = False
        try:
            while not shutdown.done():
                try:
                    await asyncio.shield(shutdown)
                except asyncio.CancelledError:
                    cancelled = True
                except Exception:
                    break
            if not shutdown.cancelled() and shutdown.exception() is not None:
                logger.error("chat_shutdown_failed")
        finally:
            try:
                gemini = getattr(application.state, "gemini", None)
                if gemini is not None:
                    try:
                        await gemini.aclose()
                    except Exception:
                        logger.error("ai_client_close_failed")
            finally:
                await engine.dispose()
        if cancelled:
            raise asyncio.CancelledError


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/api/auth/session")
async def local_session():
    return {"mode": "local"}

app.include_router(actions_router, dependencies=[Depends(track_ai_request)])


def is_local_request(request: Request) -> bool:
    try:
        if request.client is None or not ip_address(request.client.host).is_loopback:
            return False
    except ValueError:
        return False
    # Host validation prevents DNS rebinding. Do not trust forwarded headers.
    host = request.headers.get("host", "").lower()
    hostname, separator, port = host.partition(":")
    if hostname not in {"localhost", "127.0.0.1"}:
        return False
    if separator and (not port.isdecimal() or not 0 < int(port) <= 65535):
        return False
    # Reject foreign browser origins, including sandboxed/null origins.
    origin = request.headers.get("origin")
    if origin is not None and origin != f"http://{host}":
        return False
    return request.headers.get("sec-fetch-site") not in {"cross-site", "same-site"}


@app.middleware("http")
async def local_access(request: Request, call_next):
    if getattr(request.app.state, "production", False):
        from app.render_app import production_access
        return await production_access(request, call_next)
    if not is_local_request(request):
        response = failure("forbidden", 403) if request.url.path == "/api/ai/chat" else JSONResponse({"detail": "Local access only."}, status_code=403)
    else:
        try:
            response = await call_next(request)
        except Exception:
            logger.error("transactions_api_failed")
            response = failure("chat_unavailable", 503) if request.url.path == "/api/ai/chat" else JSONResponse({"detail": "Service unavailable."}, status_code=503)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request, error):
    return JSONResponse({"detail": "Invalid request."}, status_code=422)


app.add_api_route("/api/ai/chat", chat_endpoint, methods=["POST"], response_model=ChatResponse,
                  dependencies=[Depends(track_ai_request)])


@app.post("/api/ai/analyze-transactions", response_model=AiAnalysisResponse,
          dependencies=[Depends(track_ai_request)])
async def analyze_transactions(request: Request, admin=Depends(require_admin)):
    # Authentication precedes even body inspection and all financial reads.
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, "This endpoint does not accept a request body.")
    gemini = request.app.state.gemini
    if gemini is None:
        raise HTTPException(503, "AI analysis is unavailable.")
    try:
        with request.app.state.ai_limiter.reserve():
            try:
                async with asyncio.timeout(10):
                    snapshot = await load_financial_snapshot(
                        request.app.state.session_factory, request.app.state.allowed_user_id)
            except Exception:
                logger.error("ai_snapshot_failed")
                raise HTTPException(503, "AI financial data is unavailable.") from None
            if snapshot.facts["transaction_count"] == 0:
                return snapshot.response(GeminiAnalysis(
                    summary="За вказаний період фінансових операцій не записано.",
                    risks=[], advice=[],
                ))
            try:
                prose = await gemini.analyze(snapshot.gemini_payload())
                return snapshot.response(prose)
            except GeminiFailure as error:
                messages = {429: "AI request limit reached.", 502: "AI returned an unusable response.",
                            503: "AI analysis is unavailable.", 504: "AI analysis timed out."}
                logger.warning("ai_provider_failed_%s", error.status)
                raise HTTPException(error.status, messages[error.status],
                                    headers={"Retry-After": "60"} if error.status == 429 else None) from None
            except Exception:
                logger.error("ai_analysis_failed")
                raise HTTPException(503, "AI analysis is unavailable.") from None
    except AnalysisLimited as error:
        raise HTTPException(429, "AI request limit reached.",
                            headers={"Retry-After": str(error.retry_after)}) from None


async def transaction_payload(request: Request, admin=Depends(require_admin)):
    # Parse only AFTER authentication, including malformed JSON requests.
    try:
        payload = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Invalid JSON request.") from None
    try:
        return TransactionCreate.model_validate(payload)
    except ValidationError as error:
        fields = {"type", "amount", "category", "description", "date"}
        details = [{"field": str(e["loc"][0]) if e["loc"] and e["loc"][0] in fields else "request",
                    "message": "Invalid or missing value."} for e in error.errors()]
        raise HTTPException(422, details) from None


@app.post("/api/transactions", response_model=TransactionResponse, status_code=201)
async def post_transaction(request: Request, data: TransactionCreate = Depends(transaction_payload)):
    try:
        return await create_transaction(request.app.state.session_factory,
                                        request.app.state.allowed_user_id, data)
    except Exception:
        logger.error("transaction_create_failed")
        return JSONResponse({"detail": "Creation could not be confirmed; refresh before retrying."}, status_code=503)


async def deletion_target(request: Request, admin=Depends(require_admin)):
    # Authenticate before validating the path; never accept owner information.
    raw = request.path_params["id"]
    if not re.fullmatch(r"[0-9]{1,19}", raw):
        raise HTTPException(422, "Invalid transaction ID.")
    value = int(raw)
    if not 1 <= value <= 2**63 - 1:
        raise HTTPException(422, "Invalid transaction ID.")
    return value


@app.delete("/api/transactions/{id}", status_code=204, response_class=Response)
async def remove_transaction(request: Request, transaction_id: int = Depends(deletion_target)):
    try:
        deleted = await delete_transaction(request.app.state.session_factory,
                                           request.app.state.allowed_user_id, transaction_id)
    except Exception:
        logger.error("transaction_delete_failed")
        return JSONResponse({"detail": "Deletion could not be confirmed; refresh before retrying."}, status_code=503)
    if not deleted:
        raise HTTPException(404, "Transaction not found.")
    return Response(status_code=204)


@app.get("/api/transactions", response_model=list[TransactionResponse])
async def transactions(
    request: Request,
    response: Response,
    type: Literal["all", "income", "expense"] = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
):
    # Identity comes exclusively from server configuration, never query parameters.
    statement = (
        select(Transaction.id, Transaction.created_at, Transaction.type, Transaction.date, Transaction.amount,
               Category.name.label("category"), Transaction.description)
        .join(Category, Transaction.category_id == Category.id)
        .where(Transaction.user_id == request.app.state.allowed_user_id)
    )
    if type != "all":
        statement = statement.where(Transaction.type == type)
    filtered = statement.cte("filtered_transactions")
    page = (select(filtered).order_by(filtered.c.created_at.desc(), filtered.c.id.desc())
            .limit(limit).offset(offset).cte("transaction_page"))
    count = select(func.count().label("total")).select_from(filtered).cte("transaction_count")
    # LEFT JOIN preserves the count even for empty/out-of-range pages.
    # Both count and page use the same database statement snapshot.
    statement = (select(page, count.c.total).select_from(count.outerjoin(page, true()))
                 .order_by(page.c.created_at.desc(), page.c.id.desc()))
    try:
        async with request.app.state.session_factory() as session:
            rows = (await session.execute(statement)).mappings().all()
        response.headers["X-Total-Count"] = str(rows[0]["total"])
        return [TransactionResponse(
            id=str(row["id"]), created_at=row["created_at"],
            type=row["type"], date=row["date"],
            amount=format(row["amount"], ".2f"), category=row["category"],
            description=row["description"],
        ) for row in rows if row["id"] is not None]
    except Exception:
        logger.error("transactions_read_failed")
        return JSONResponse({"detail": "Service unavailable."}, status_code=503)


@app.get("/api/summary", response_model=SummaryResponse)
async def summary(request: Request):
    # One snapshot, exact NUMERIC aggregates, independent of pagination.
    statement = select(
        func.sum(Transaction.amount).filter(Transaction.type == "income"),
        func.sum(Transaction.amount).filter(Transaction.type == "expense"),
    ).where(
        Transaction.user_id == request.app.state.allowed_user_id
    )
    try:
        async with request.app.state.session_factory() as session:
            income, expense = (await session.execute(statement)).one()
        total_expense = expense if expense is not None else Decimal("0.00")
        total_income = income if income is not None else Decimal("0.00")
        # SUM(NUMERIC) can outgrow a single row's precision and Decimal's default
        # context; keep subtraction exact even for very large aggregate totals.
        with localcontext() as context:
            context.prec = max(len(format(total_income, "f")), len(format(total_expense, "f")), 28) + 2
            balance = total_income - total_expense
        return SummaryResponse(
            total_income=format(total_income, ".2f"),
            total_expense=format(total_expense, ".2f"),
            balance=format(balance, ".2f"),
        )
    except Exception:
        logger.error("summary_read_failed")
        return JSONResponse({"detail": "Service unavailable."}, status_code=503)
