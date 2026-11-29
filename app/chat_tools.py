"""Owner-scoped financial reads for a future chat; no provider or HTTP access.

Only argument schemas are model-facing. ToolContext is constructed by trusted
server code after authentication, never from model arguments. Keep its random
alias key for one dialogue to preserve category aliases without a growing cache.
"""
import asyncio
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext
import hashlib
import hmac
import logging
import secrets
import time
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import func, select, text, true
from sqlalchemy.exc import DBAPIError

from app.models import Transaction

logger = logging.getLogger(__name__)
READ_TIMEOUT_SECONDS = 10
CATEGORY_LIMIT = 20


class ToolArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True,
                              revalidate_instances="always")


CalendarDate = Annotated[str, Field(min_length=10, max_length=10,
                                   pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]


class Period(ToolArguments):
    """Explicit Kyiv calendar dates, inclusive; no relative-date interpretation."""
    start_date: CalendarDate
    end_date: CalendarDate

    @field_validator("start_date", "end_date")
    @classmethod
    def valid_date(cls, value):
        date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def bounded_period(self):
        days = (self.end - self.start).days + 1
        if not 1 <= days <= 366:
            raise ValueError("Period must contain 1 to 366 calendar days")
        return self

    @property
    def start(self):
        return date.fromisoformat(self.start_date)

    @property
    def end(self):
        return date.fromisoformat(self.end_date)


class PeriodArguments(ToolArguments):
    period: Period


class TopExpensesArguments(PeriodArguments):
    limit: int = Field(ge=1, le=10)


@dataclass(frozen=True)
class ToolContext:
    session_factory: object = field(repr=False)
    owner_id: int = field(repr=False)
    alias_key: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)
    thread_id: UUID | None = None

    def __post_init__(self):
        if type(self.owner_id) is not int or not 1 <= self.owner_id <= 2**63 - 1:
            raise ValueError("Invalid server owner context")
        if not callable(self.session_factory):
            raise ValueError("Invalid server session factory")
        if type(self.alias_key) is not bytes or len(self.alias_key) != 32:
            raise ValueError("Invalid server alias key")
        if self.thread_id is not None and type(self.thread_id) is not UUID:
            raise ValueError("Invalid server thread identifier")

    def category_alias(self, category_id: int) -> str:
        message = f"{self.owner_id}:{category_id}".encode("ascii")
        digest = hmac.new(self.alias_key, message, hashlib.sha256).hexdigest()[:32]
        return f"category_{digest}"


class ToolFailure(Exception):
    """Safe machine-readable failure; never include database exception text."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _scope(context, period):
    return (
        Transaction.user_id == context.owner_id,
        Transaction.date >= period.start,
        Transaction.date <= period.end,
    )


def _decimal(value):
    # SQLAlchemy NUMERIC must return Decimal; never reconstruct money from float.
    if value is None:
        return Decimal("0.00")
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("Invalid database money")
    return value


def _money(value):
    return format(_decimal(value), ".2f")


async def _read(context, statement):
    async with context.session_factory() as session:
        async with session.begin():
            dialect = session.get_bind().dialect.name
            if dialect == "postgresql":
                # Trusted, constant transaction-control command, not model SQL.
                # This must precede the first financial SELECT.
                await session.execute(text("SET TRANSACTION READ ONLY"))
                # true makes the setting transaction-local, including on errors.
                await session.execute(select(func.set_config(
                    "statement_timeout", "10000", True)))
            elif dialect != "sqlite":
                raise ValueError("Unsupported tool database")
            return (await session.execute(statement)).mappings().all()


async def _run(name, raw, schema, context, operation):
    started = time.monotonic()
    args = None
    status, count = "unavailable", 0
    try:
        try:
            args = schema.model_validate(raw)
        except ValidationError:
            status = "invalid_parameters"
            raise ToolFailure(status) from None
        try:
            async with asyncio.timeout(READ_TIMEOUT_SECONDS):
                result, count = await operation(context, args)
            status = "ok"
            return result
        except TimeoutError:
            status = "timeout"
            raise ToolFailure(status) from None
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except DBAPIError as error:
            # PostgreSQL query_canceled includes server-side statement timeout.
            # Inspect only the stable code, never the exception's SQL/message.
            if getattr(error.orig, "sqlstate", None) == "57014":
                status = "timeout"
                raise ToolFailure(status) from None
            raise ToolFailure("unavailable") from None
        except Exception:
            # No SQL, parameters, traceback or original exception reaches logs.
            raise ToolFailure("unavailable") from None
    finally:
        logger.info("chat_tool_completed", extra={
            "tool_name": name,
            "period_start": args.period.start_date if args is not None else None,
            "period_end": args.period.end_date if args is not None else None,
            "limit": getattr(args, "limit", None),
            "thread_id": str(context.thread_id) if context.thread_id is not None else None,
            "tool_status": status,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "result_count": count,
        })


def _envelope(period):
    return {"period": period.model_dump(), "currency": "UAH"}


async def _summary(context, args):
    statement = select(
        func.sum(Transaction.amount).filter(Transaction.type == "income").label("income"),
        func.sum(Transaction.amount).filter(Transaction.type == "expense").label("expense"),
        func.count().label("count"),
    ).where(*_scope(context, args.period))
    row = (await _read(context, statement))[0]
    income, expense = _decimal(row["income"]), _decimal(row["expense"])
    # As in ai_analysis: SUM(NUMERIC) may outgrow Decimal's default precision.
    with localcontext() as decimal_context:
        decimal_context.prec = max(len(format(income, "f")), len(format(expense, "f")), 28) + 2
        balance = income - expense
    return {
        **_envelope(args.period),
        "total_income": _money(income), "total_expense": _money(expense),
        "balance": _money(balance), "transaction_count": int(row["count"]),
    }, 1


async def _categories(context, args):
    # Never select Category.name, descriptions, or user/transaction identifiers.
    grouped = (select(Transaction.category_id.label("category_id"),
                      func.sum(Transaction.amount).label("amount"))
               .where(*_scope(context, args.period), Transaction.type == "expense")
               .group_by(Transaction.category_id).cte("tool_categories"))
    ranked = select(
        grouped,
        func.row_number().over(order_by=(grouped.c.amount.desc(), grouped.c.category_id.asc()))
        .label("position"),
    ).cte("tool_ranked")
    totals = select(
        func.sum(ranked.c.amount).label("total_expense"),
        func.sum(ranked.c.amount).filter(ranked.c.position > CATEGORY_LIMIT).label("other_expense"),
        func.count().filter(ranked.c.position > CATEGORY_LIMIT).label("other_count"),
    ).cte("tool_totals")
    top = select(ranked).where(ranked.c.position <= CATEGORY_LIMIT).cte("tool_top")
    # A single statement gives totals and top categories the same DB snapshot.
    statement = (select(top.c.category_id, top.c.amount, totals)
                 .select_from(totals.outerjoin(top, true()))
                 .order_by(top.c.position.asc()))
    rows = await _read(context, statement)
    categories = [{"category": context.category_alias(row["category_id"]),
                   "amount": _money(row["amount"])}
                  for row in rows if row["category_id"] is not None]
    return {
        **_envelope(args.period), "categories": categories,
        "total_expense": _money(rows[0]["total_expense"]),
        "other_expense": _money(rows[0]["other_expense"]),
        "other_category_count": int(rows[0]["other_count"]),
        "truncated": bool(rows[0]["other_count"]),
    }, len(categories)


async def _top(context, args):
    statement = (select(Transaction.date, Transaction.amount, Transaction.category_id)
                 .where(*_scope(context, args.period), Transaction.type == "expense")
                 .order_by(Transaction.amount.desc(), Transaction.date.desc(), Transaction.id.desc())
                 .limit(args.limit))
    rows = await _read(context, statement)
    expenses = [{"date": row["date"].isoformat(), "amount": _money(row["amount"]),
                 "category": context.category_alias(row["category_id"])} for row in rows]
    return {**_envelope(args.period), "expenses": expenses}, len(expenses)


async def get_transactions_summary(period, *, context: ToolContext):
    return await _run("get_transactions_summary", {"period": period},
                      PeriodArguments, context, _summary)


async def get_category_totals(period, *, context: ToolContext):
    return await _run("get_category_totals", {"period": period},
                      PeriodArguments, context, _categories)


async def get_top_expenses(period, limit, *, context: ToolContext):
    return await _run("get_top_expenses", {"period": period, "limit": limit},
                      TopExpensesArguments, context, _top)
