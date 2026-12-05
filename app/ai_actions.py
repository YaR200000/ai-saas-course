"""Persistent proposals. Only explicit HTTP confirmation executes financial writes."""
from datetime import timedelta
import json
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.ai_action_schemas import ActionResponse, action_payload, normalized_payload
from app.models import ActionAuditLog, Category, PendingAction, Transaction, User
from app.transactions import create_transaction_in_session

MAX_PENDING = 20
MAX_BATCH = 3
LIST_LIMIT = 20
LIST_MAX_BYTES = 131072


class ActionFailure(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


def owner(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("Invalid trusted owner")


async def controls(session):
    # This service is PostgreSQL-only; tests of locks must use real PostgreSQL.
    if session.get_bind().dialect.name != "postgresql":
        raise ValueError("Actions require PostgreSQL")
    await session.execute(select(func.set_config("lock_timeout", "5000", True)))
    await session.execute(select(func.set_config("statement_timeout", "10000", True)))


def response(row):
    return ActionResponse(action_id=row.id, action_type=row.action_type, status=row.status,
        payload_version=row.payload_version, payload=row.payload, before=row.before_snapshot,
        result=row.result_snapshot, created_at=row.created_at, expires_at=row.expires_at,
        resolved_at=row.resolved_at, error_code=row.error_code)


async def audit(session, row, event, previous, *, actor="user", code=None):
    session.add(ActionAuditLog(action_id=row.id, owner_id=row.owner_id, event_type=event,
        actor_type=actor, from_status=previous, to_status=row.status, error_code=code,
        before_snapshot=row.before_snapshot, after_snapshot=row.result_snapshot))
    await session.flush()


async def target(session, owner_id, transaction_id):
    row = await session.scalar(select(Transaction).where(Transaction.id == transaction_id,
        Transaction.user_id == owner_id).with_for_update())
    if row is None:
        raise ActionFailure("target_unavailable")
    category = await session.scalar(select(Category.name).where(Category.id == row.category_id))
    snapshot = dict(id=str(row.id), type=row.type, amount=format(row.amount, ".2f"),
        date=row.date.isoformat(), category=category, description=row.description[:2000],
        description_truncated=len(row.description) > 2000,
        currency="UAH", version=str(row.version))
    return row, snapshot


async def expire(session, owner_id, now):
    rows = (await session.scalars(select(PendingAction).where(PendingAction.owner_id == owner_id,
        PendingAction.status == "pending", PendingAction.expires_at <= now)
        .order_by(PendingAction.id).with_for_update())).all()
    for row in rows:
        row.status, row.resolved_at, row.error_code = "failed", now, "expired"
        await audit(session, row, "failed", "pending", actor="system", code="expired")


async def publish_actions(factory, owner_id, thread_id, turn_id, intents):
    owner(owner_id)
    if type(thread_id) is not UUID or type(turn_id) is not UUID or not 1 <= len(intents) <= MAX_BATCH:
        raise ValueError("Invalid server action batch")
    validated = [(item["action_type"], normalized_payload(item["action_type"], item["payload"])) for item in intents]
    async with factory() as session:
        async with session.begin():
            await controls(session)
            # Serialize proposal admission per owner; no count-then-insert race.
            # NO KEY UPDATE serializes admission but remains compatible with the
            # FK KEY SHARE lock taken by a concurrent confirmed transaction INSERT.
            if await session.scalar(select(User.id).where(User.id == owner_id).with_for_update(key_share=True)) is None:
                raise ActionFailure("owner_unavailable", 404)
            existing = (await session.scalars(select(PendingAction).where(
                PendingAction.owner_id == owner_id, PendingAction.turn_id == turn_id)
                .order_by(PendingAction.intent_index))).all()
            if existing:
                if len(existing) != len(validated) or any(r.thread_id != thread_id or
                    r.intent_index != i or (r.action_type, r.payload) != validated[i]
                    for i, r in enumerate(existing)):
                    raise ActionFailure("intent_conflict")
                return [response(r) for r in existing]
            now = await session.scalar(select(func.clock_timestamp()))
            await expire(session, owner_id, now)
            count = await session.scalar(select(func.count()).select_from(PendingAction).where(
                PendingAction.owner_id == owner_id, PendingAction.status == "pending"))
            if count + len(validated) > MAX_PENDING:
                raise ActionFailure("pending_quota", 429)
            rows = []
            for index, (name, payload) in enumerate(validated):
                before = None
                transaction_id = version = None
                if name == "update_category":
                    transaction_id = int(payload["transaction_id"])
                    transaction, before = await target(session, owner_id, transaction_id)
                    version = transaction.version
                row = PendingAction(id=uuid4(), owner_id=owner_id, thread_id=thread_id,
                    turn_id=turn_id, intent_index=index, action_type=name, payload_version=1,
                    payload=payload, status="pending", target_transaction_id=transaction_id,
                    expected_transaction_version=version, before_snapshot=before,
                    created_at=now, expires_at=now + timedelta(minutes=30))
                session.add(row)
                await session.flush()
                await audit(session, row, "created", None, actor="ai")
                rows.append(row)
            result = [response(r) for r in rows]
        return result


async def get_action(factory, owner_id, action_id):
    owner(owner_id)
    async with factory() as session:
        row = await session.scalar(select(PendingAction).where(PendingAction.id == action_id,
            PendingAction.owner_id == owner_id))
        if row is None:
            raise ActionFailure("action_not_found", 404)
        return response(row)


async def list_actions(factory, owner_id):
    owner(owner_id)
    async with factory() as session:
        rows = (await session.scalars(select(PendingAction).where(PendingAction.owner_id == owner_id,
            PendingAction.status == "pending").order_by(PendingAction.created_at, PendingAction.id)
            .limit(LIST_LIMIT))).all()
        result, size = [], 2
        for row in rows:
            item = response(row)
            encoded = json.dumps(item.model_dump(mode="json"), ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8")
            if size + len(encoded) + bool(result) > LIST_MAX_BYTES:
                break
            result.append(item)
            size += len(encoded) + (len(result) > 1)
        return result


async def resolve_action(factory, owner_id, action_id, operation):
    owner(owner_id)
    if operation not in {"confirm", "cancel"}:
        raise ValueError("Invalid operation")
    conflict = None
    async with factory() as session:
        async with session.begin():
            await controls(session)
            row = await session.scalar(select(PendingAction).where(PendingAction.id == action_id,
                PendingAction.owner_id == owner_id).with_for_update())
            if row is None:
                raise ActionFailure("action_not_found", 404)
            desired = "confirmed" if operation == "confirm" else "cancelled"
            if row.status == desired:
                return response(row)
            if row.status != "pending":
                conflict = "action_conflict"
                await audit(session, row, "error", row.status, code=conflict)
            else:
                now = await session.scalar(select(func.clock_timestamp()))
                try:
                    async with session.begin_nested():
                        if now >= row.expires_at:
                            raise ActionFailure("expired")
                        try:
                            data = action_payload(row.action_type, row.payload, row.payload_version)
                        except (ValueError, TypeError):
                            raise ActionFailure("invalid_action_payload") from None
                        result = None
                        if operation == "confirm":
                            if row.action_type == "create_transaction":
                                result = (await create_transaction_in_session(session, owner_id, data)).model_dump(mode="json")
                            else:
                                if int(data.transaction_id) != row.target_transaction_id:
                                    raise ActionFailure("invalid_action_payload")
                                transaction, snapshot = await target(session, owner_id, row.target_transaction_id)
                                if transaction.version != row.expected_transaction_version:
                                    raise ActionFailure("stale_transaction")
                                await session.execute(insert(Category).values(name=data.category)
                                    .on_conflict_do_nothing(index_elements=[Category.name]))
                                category_id = await session.scalar(select(Category.id).where(Category.name == data.category))
                                version = await session.scalar(update(Transaction).where(
                                    Transaction.id == transaction.id, Transaction.user_id == owner_id,
                                    Transaction.version == row.expected_transaction_version)
                                    .values(category_id=category_id).returning(Transaction.version))
                                if version is None:
                                    raise ActionFailure("stale_transaction")
                                result = {**snapshot, "category": data.category, "version": str(version)}
                    row.status, row.resolved_at = desired, now
                    if result is not None:
                        row.result_transaction_id, row.result_snapshot = int(result["id"]), result
                    await audit(session, row, desired, "pending")
                except ActionFailure as error:
                    # SAVEPOINT has rolled financial work back. Audit/storage errors
                    # outside it propagate and roll the entire outer transaction back.
                    row.status, row.resolved_at, row.error_code = "failed", now, error.code
                    await audit(session, row, "failed", "pending", code=error.code)
                    conflict = error.code
            result = response(row)
        # Never classify commit exceptions as failed or retry an uncertain commit.
    if conflict:
        raise ActionFailure(conflict)
    return result
