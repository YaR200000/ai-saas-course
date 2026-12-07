"""Feed to python stdin in the isolated smoke web container; never an HTTP route."""
import asyncio
import json
import os
import sys
from uuid import uuid4
from sqlalchemy import select, text, update
from app.database import create_database_engine, create_session_factory
from app.models import User, Transaction
from app.schemas import TransactionCreate
from app.transactions import create_transaction
from app.ai_actions import publish_actions


async def main():
    if os.getenv("APP_PUBLIC_ORIGIN") != "https://localhost:8443":
        raise RuntimeError("Smoke origin required")
    engine = create_database_engine()
    factory = create_session_factory(engine)
    try:
        async with engine.connect() as connection:
            identity = (await connection.execute(text("SELECT current_database(),current_user,inet_server_port()"))).one()
            if tuple(identity) != ("render_smoke", "smoke_admin", 5432):
                raise RuntimeError("Smoke database identity mismatch")
            tls = await connection.scalar(text("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()"))
            assert tls is True
        if sys.argv[-1] == "seed":
            async with factory() as session, session.begin():
                assert await session.scalar(select(User.id).where(User.id == 2)) is None, "Already seeded"
                session.add(User(id=2, telegram_id=100002))
            def payload(description, amount="12.30", kind="income"):
                return dict(type=kind, amount=amount, category="Synthetic smoke", description=description, date="2026-12-06")
            income = await create_transaction(factory, 1, TransactionCreate.model_validate(payload("Smoke baseline income", "1000.00")))
            expense = await create_transaction(factory, 1, TransactionCreate.model_validate(payload("Smoke baseline expense", "100.00", "expense")))
            foreign = await create_transaction(factory, 2, TransactionCreate.model_validate(payload("FOREIGN_OWNER_PRIVATE", "900.00")))
            result = {"income_id": income.id, "expense_id": expense.id, "foreign_id": foreign.id, "actions": {}}
            for label in ("confirm", "cancel", "recovery", "restart"):
                rows = await publish_actions(factory, 1, uuid4(), uuid4(), [dict(action_type="create_transaction", payload=payload("Smoke action " + label))])
                result["actions"][label] = str(rows[0].action_id)
            for label, transaction_id in (("stale", expense.id), ("category", income.id)):
                rows = await publish_actions(factory, 1, uuid4(), uuid4(), [dict(action_type="update_category", payload=dict(transaction_id=transaction_id, category="Smoke updated category"))])
                result["actions"][label] = str(rows[0].action_id)
            async with factory() as session, session.begin():
                await session.execute(update(Transaction).where(Transaction.id == int(expense.id)).values(description="Smoke baseline expense modified"))
            rows = await publish_actions(factory, 2, uuid4(), uuid4(), [dict(action_type="create_transaction", payload=payload("FOREIGN_ACTION_PRIVATE"))])
            result["foreign_action"] = str(rows[0].action_id)
            print(json.dumps(result))
        else:
            async with engine.connect() as connection:
                data = {}
                for name, sql in {
                    "transactions": "SELECT id,user_id,type,amount::text,description,version FROM transactions ORDER BY id",
                    "actions": "SELECT id::text,owner_id,status,error_code FROM ai_pending_actions ORDER BY created_at",
                    "audit": "SELECT action_id::text,event_type,count(*) FROM ai_action_audit_log GROUP BY action_id,event_type ORDER BY action_id,event_type",
                    "connections": "SELECT state,count(*) FROM pg_stat_activity WHERE datname='render_smoke' GROUP BY state",
                }.items():
                    data[name] = [list(row) for row in (await connection.execute(text(sql))).all()]
                data["tls"] = tls
                print(json.dumps(data))
    finally:
        await engine.dispose()


asyncio.run(main())
