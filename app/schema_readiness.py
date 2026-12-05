"""Read-only PostgreSQL catalog inspection; never creates or migrates tables."""
import re

from sqlalchemy import BigInteger, Date, DateTime, Numeric, String, inspect, text


def normalized(expression):
    # PostgreSQL deparses varchar checks with casts and extra parentheses.
    expression = re.sub(r"::(?:character varying|text|numeric)(?:\[\])?", "", expression.lower())
    return re.sub(r"[\s()]", "", expression)


def compatible_schema(connection):
    inspector = inspect(connection)
    if not compatible_actions(connection, inspector):
        return False
    columns = {c["name"]: c for c in inspector.get_columns("transactions")}
    required = {"id", "user_id", "category_id", "amount", "description", "created_at",
                "telegram_chat_id", "telegram_message_id", "type", "date"}
    if not required <= columns.keys():
        return False
    kind, day, amount = (columns[n] for n in ("type", "date", "amount"))
    if any(columns[n]["nullable"] for n in required - {"telegram_chat_id", "telegram_message_id"}):
        return False
    if not (isinstance(kind["type"], String) and kind["type"].length == 7
            and isinstance(day["type"], Date) and not isinstance(day["type"], DateTime)
            and isinstance(amount["type"], Numeric)
            and (amount["type"].precision, amount["type"].scale) == (12, 2)):
        return False
    if normalized(kind.get("default") or "") != "'expense'":
        return False
    if normalized(day.get("default") or "") not in {
        "datetimezone'europe/kyiv',current_timestamp",
        "timezone'europe/kyiv',current_timestamp::date",
    }:
        return False
    checks = {c["name"]: c["sqltext"] for c in inspector.get_check_constraints("transactions")}
    unvalidated = connection.execute(text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = to_regclass('transactions') AND NOT convalidated
        )
    """)).scalar_one()
    if unvalidated:
        return False
    type_check = checks.get("ck_transactions_type", "")
    if normalized(type_check) not in {
        "typein'income','expense'", "type=anyarray['income','expense']",
        "typein'expense','income'", "type=anyarray['expense','income']",
    }:
        return False
    if normalized(checks.get("ck_transactions_amount_positive", "")) != "amount>0":
        return False
    if normalized(checks.get("ck_transactions_message_pair", "")) != "telegram_chat_idisnull=telegram_message_idisnull":
        return False
    uniques = {tuple(c["column_names"]) for c in inspector.get_unique_constraints("categories")}
    message_uniques = {tuple(c["column_names"]) for c in inspector.get_unique_constraints("transactions")}
    foreign_keys = {tuple(c["constrained_columns"]): (c["referred_table"], tuple(c["referred_columns"]))
                    for c in inspector.get_foreign_keys("transactions")}
    return (("name",) in uniques and ("telegram_chat_id", "telegram_message_id") in message_uniques
            and foreign_keys.get(("user_id",)) == ("users", ("id",))
            and foreign_keys.get(("category_id",)) == ("categories", ("id",)))


async def check_schema_ready(engine):
    try:
        async with engine.connect() as connection:
            if not await connection.run_sync(compatible_schema):
                raise ValueError("Incompatible schema")
    except Exception:
        raise RuntimeError("API schema is unavailable or incompatible; migrations 002 and 003 are required.") from None


def compatible_actions(connection, inspector):
    from app.models import PendingAction, ActionAuditLog
    columns = {c["name"]: c for c in inspector.get_columns("transactions")}
    version = columns.get("version")
    if not version or version["nullable"] or not isinstance(version["type"], BigInteger):
        return False
    if normalized(version.get("default") or "") not in {"1", "'1'::bigint"}:
        return False
    transaction_checks = {c["name"]: c["sqltext"] for c in inspector.get_check_constraints("transactions")}
    if normalized(transaction_checks.get("ck_transactions_version", "")) != "version>0":
        return False
    for table in (PendingAction.__table__, ActionAuditLog.__table__):
        if not inspector.has_table(table.name):
            return False
        found = {c["name"]: c for c in inspector.get_columns(table.name)}
        for expected in table.columns:
            actual = found.get(expected.name)
            if actual is None or actual["nullable"] != expected.nullable:
                return False
            if actual["type"]._type_affinity is not expected.type._type_affinity:
                return False
            if getattr(expected.type, "length", None) != getattr(actual["type"], "length", None):
                return False
            if isinstance(expected.type, DateTime) and actual["type"].timezone != expected.type.timezone:
                return False
        if inspector.get_pk_constraint(table.name)["constrained_columns"] != ["id"]:
            return False
        checks = {c["name"] for c in inspector.get_check_constraints(table.name)}
        required = {c.name for c in table.constraints if c.__class__.__name__ == "CheckConstraint"}
        if not required <= checks:
            return False
        fks = {tuple(c["constrained_columns"]): (c["referred_table"], tuple(c["referred_columns"]))
               for c in inspector.get_foreign_keys(table.name)}
        if fks.get(("owner_id",)) != ("users", ("id",)):
            return False
        if table.name == "ai_action_audit_log" and fks.get(("action_id",)) != ("ai_pending_actions", ("id",)):
            return False
    audit_indexes = {i["name"]: i for i in inspector.get_indexes("ai_action_audit_log")}
    confirmed = audit_indexes.get("uq_ai_audit_confirmed", {})
    if not confirmed.get("unique") or confirmed.get("column_names") != ["action_id"]:
        return False
    if normalized(str(confirmed.get("dialect_options", {}).get("postgresql_where", ""))) != "event_type='confirmed'":
        return False
    if connection.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM pg_constraint
          WHERE conrelid IN (to_regclass('ai_pending_actions'), to_regclass('ai_action_audit_log'))
          AND NOT convalidated)
    """)):
        return False
    uniques = {tuple(c["column_names"]) for c in inspector.get_unique_constraints("ai_pending_actions")}
    if ("owner_id", "turn_id", "intent_index") not in uniques:
        return False
    triggers = {r[0]: r[1:] for r in connection.execute(text("""
        SELECT t.tgname, t.tgenabled::text, pg_get_triggerdef(t.oid), p.prosrc
        FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
        WHERE t.tgrelid IN (to_regclass('transactions'), to_regclass('ai_action_audit_log'))
        AND NOT t.tgisinternal
    """)).all()}
    for name, event, body in (
        ("ai_transaction_version_before_update", "beforeupdate", "beginnew.version:=old.version+1;returnnew;end;"),
        ("ai_audit_no_update_delete", "beforedeleteorupdate", "beginraiseexception'aiactionauditisappend-only'usingerrcode='55000';end;"),
        ("ai_audit_no_truncate", "beforetruncate", "beginraiseexception'aiactionauditisappend-only'usingerrcode='55000';end;"),
    ):
        found = triggers.get(name)
        if not found or found[0] != "O" or event not in normalized(found[1]) or normalized(found[2]) != body:
            return False
    return True
