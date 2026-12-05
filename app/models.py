from decimal import Decimal
from datetime import date as calendar_date, datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint, func, JSON, Uuid, Integer, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from uuid import UUID, uuid4
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Base class for all database models."""
    pass


class User(Base):
    """Telegram user stored in PostgreSQL."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )

    telegram_id: Mapped[int] = mapped_column(
        BigInteger,
        unique=True,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

class Category(Base):
    """Expense category stored in PostgreSQL."""

    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("name", name="uq_categories_name"),)

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )

    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

class Transaction(Base):
    """Financial transaction stored in PostgreSQL."""

    __tablename__ = "transactions"

    version: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="1")

    __table_args__ = (
        CheckConstraint("version > 0", name="ck_transactions_version"),
        CheckConstraint("amount > 0", name="ck_transactions_amount_positive"),
        CheckConstraint("type IN ('income', 'expense')", name="ck_transactions_type"),
        UniqueConstraint("telegram_chat_id", "telegram_message_id", name="uq_transactions_telegram_message"),
        CheckConstraint(
            "(telegram_chat_id IS NULL) = (telegram_message_id IS NULL)",
            name="ck_transactions_message_pair",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id"),
        nullable=False,
    )

    category_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("categories.id"),
        nullable=False,
    )

    amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
    )

    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    type: Mapped[str] = mapped_column(
        String(7), nullable=False, server_default="expense",
    )

    date: Mapped[calendar_date] = mapped_column(
        Date, nullable=False,
        server_default=func.date(func.timezone("Europe/Kyiv", func.current_timestamp())),
    )

    # NULL for legacy expenses and operations created outside Telegram.
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


action_json = JSON().with_variant(JSONB(), "postgresql")


class PendingAction(Base):
    __tablename__ = "ai_pending_actions"
    __table_args__ = (
        UniqueConstraint("owner_id", "turn_id", "intent_index", name="uq_ai_action_intent"),
        CheckConstraint("action_type IN ('create_transaction', 'update_category')", name="ck_ai_action_type"),
        CheckConstraint("status IN ('pending', 'confirmed', 'cancelled', 'failed')", name="ck_ai_action_status"),
        CheckConstraint("payload_version > 0 AND intent_index BETWEEN 0 AND 2", name="ck_ai_action_contract"),
        CheckConstraint("expires_at > created_at", name="ck_ai_action_expiry"),
        CheckConstraint("(status = 'pending') = (resolved_at IS NULL)", name="ck_ai_action_resolution"),
        CheckConstraint("(action_type = 'create_transaction' AND target_transaction_id IS NULL AND expected_transaction_version IS NULL) OR (action_type = 'update_category' AND target_transaction_id IS NOT NULL AND expected_transaction_version IS NOT NULL AND target_transaction_id > 0 AND expected_transaction_version > 0)", name="ck_ai_action_target"),
        CheckConstraint("status != 'confirmed' OR (result_transaction_id IS NOT NULL AND result_snapshot IS NOT NULL)", name="ck_ai_action_result"),
        Index("ix_ai_actions_owner_status_created", "owner_id", "status", "created_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    thread_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    turn_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    intent_index: Mapped[int] = mapped_column(Integer, nullable=False)
    action_type: Mapped[str] = mapped_column(String(24), nullable=False)
    payload_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    payload: Mapped[dict] = mapped_column(action_json, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="pending")
    # Historical IDs intentionally have no FK: ordinary financial DELETE remains valid.
    target_transaction_id: Mapped[int | None] = mapped_column(BigInteger)
    expected_transaction_version: Mapped[int | None] = mapped_column(BigInteger)
    before_snapshot: Mapped[dict | None] = mapped_column(action_json)
    result_transaction_id: Mapped[int | None] = mapped_column(BigInteger)
    result_snapshot: Mapped[dict | None] = mapped_column(action_json)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(40))


class ActionAuditLog(Base):
    __tablename__ = "ai_action_audit_log"
    __table_args__ = (
        CheckConstraint("event_type IN ('created', 'confirmed', 'cancelled', 'failed', 'error')", name="ck_ai_audit_event"),
        CheckConstraint("actor_type IN ('ai', 'user', 'system')", name="ck_ai_audit_actor"),
        CheckConstraint("to_status IN ('pending', 'confirmed', 'cancelled', 'failed') AND (from_status IS NULL OR from_status IN ('pending', 'confirmed', 'cancelled', 'failed'))", name="ck_ai_audit_status"),
        Index("ix_ai_audit_action_time", "action_id", "occurred_at"),
        Index("uq_ai_audit_confirmed", "action_id", unique=True,
              postgresql_where=text("event_type = 'confirmed'"),
              sqlite_where=text("event_type = 'confirmed'")),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    action_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("ai_pending_actions.id"), nullable=False)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    event_type: Mapped[str] = mapped_column(String(12), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(8), nullable=False)
    request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False, default=uuid4)
    from_status: Mapped[str | None] = mapped_column(String(10))
    to_status: Mapped[str] = mapped_column(String(10), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(40))
    before_snapshot: Mapped[dict | None] = mapped_column(action_json)
    after_snapshot: Mapped[dict | None] = mapped_column(action_json)
