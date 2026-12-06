"""Explicit isolated PostgreSQL 17 lab. Never uses DATABASE_URL as a target."""
import asyncio
import os
from pathlib import Path
from uuid import uuid4
import sys
import pytest
import psycopg
from psycopg import sql
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
CA = Path('.tools/neon-lab-root.crt')
PASSWORD = 'synthetic-driver-lab-only'

def connect(**overrides):
    args = dict(host='localhost',hostaddr='127.0.0.1',port=55434,dbname='neondb',user='neondb_owner',password=PASSWORD,
                sslmode='verify-full',sslrootcert=str(CA),channel_binding='require',connect_timeout=5)
    args.update(overrides)
    return psycopg.connect(**args,autocommit=True)

@pytest.fixture(scope='module')
def owner():
    if os.getenv('NEON_DRIVER_LAB') != 'yes': pytest.skip('Explicit new isolated driver lab required')
    c = connect()
    assert c.execute('select current_database(),current_user,inet_server_port(),current_setting(\'server_version_num\')::int').fetchone()[:3] == ('neondb','neondb_owner',5432)
    assert 170000 <= c.info.server_version < 180000 and c.pgconn.ssl_in_use
    yield c
    c.close()

@pytest.mark.parametrize('override',[
    {'sslrootcert':'.tools/lesson13-caddy-root.crt'},
    {'host':'127.0.0.1'}, {'port':55435}, {'user':'no_binding'},
])
def test_tls_rejects_invalid_security(owner,override):
    owner.execute('CREATE ROLE no_binding LOGIN') if not owner.execute("select 1 from pg_roles where rolname='no_binding'").fetchone() else None
    if 'sslrootcert' in override: assert Path(override['sslrootcert']).is_file()
    with pytest.raises(psycopg.OperationalError) as error: connect(**override)
    message=str(error.value).lower()
    if override.get('user')=='no_binding': assert 'channel binding' in message
    elif override.get('port')==55435: assert 'ssl' in message or 'tls' in message
    else: assert 'certificate' in message

def test_verified_tls_binding(owner):
    assert owner.execute('select ssl from pg_stat_ssl where pid=pg_backend_pid()').fetchone() == (True,)
    assert psycopg.pq.version() >= 170000

def test_bootstrap_runtime_and_denials(owner,monkeypatch):
    def execute_file(path):
        owner.execute((ROOT/path).read_text(encoding='utf-8'),prepare=False)
    execute_file('deployment/neon-demo/identity.sql')
    if not owner.execute("select to_regclass('public.users')").fetchone()[0]:
        execute_file('deployment/neon-demo/000_baseline.sql')
        for filename in ('001_expense_messages.sql','002_transaction_type_date.sql','003_ai_actions.sql'):
            execute_file('migrations/'+filename)
    with pytest.raises(psycopg.Error): execute_file('deployment/neon-demo/000_baseline.sql')
    owner.execute('ROLLBACK')
    owner.execute('CREATE TABLE public.unknown_bootstrap_state(id int)')
    with pytest.raises(psycopg.Error): execute_file('deployment/neon-demo/000_baseline.sql')
    owner.execute('ROLLBACK')
    owner.execute('DROP TABLE public.unknown_bootstrap_state')
    execute_file('deployment/neon-demo/demo-seed.sql')
    execute_file('deployment/neon-demo/demo-seed.sql')
    uid = owner.execute('select id from users where telegram_id=-130000000013').fetchone()[0]
    balance = owner.execute("select sum(case when type='income' then amount else -amount end) from transactions where user_id=%s and description like 'Lesson 13 demo %%'",(uid,)).fetchone()[0]
    assert str(balance)=='916.60'
    if not owner.execute("select 1 from pg_roles where rolname='render_app'").fetchone(): execute_file('deployment/neon-demo/runtime-role.sql')
    verifier=owner.pgconn.encrypt_password(PASSWORD.encode(),b'render_app',b'scram-sha-256').decode()
    owner.execute(sql.SQL('ALTER ROLE render_app LOGIN PASSWORD {}').format(sql.Literal(verifier)))
    monkeypatch.setenv('DATABASE_URL',f'postgresql+psycopg://render_app:{PASSWORD}@localhost:55434/neondb?sslmode=verify-full&channel_binding=require')
    monkeypatch.setenv('DATABASE_SSL_ROOT_CERT',str(CA))
    async def operations():
        from app.database import create_database_engine,create_session_factory
        from app.schema_readiness import check_schema_ready
        from app.transactions import create_transaction,delete_transaction
        from app.schemas import TransactionCreate
        from app.ai_actions import publish_actions,resolve_action,ActionFailure
        engine=create_database_engine(); factory=create_session_factory(engine)
        try:
            await check_schema_ready(engine)
            async with engine.connect() as connection:
                assert (await connection.execute(text('show statement_timeout'))).scalar_one()=='15s'
                assert (await connection.execute(text('show lock_timeout'))).scalar_one()=='5s'
            from sqlalchemy.exc import DBAPIError
            with pytest.raises(DBAPIError):
                async with factory() as session,session.begin():
                    await session.execute(text("SET LOCAL statement_timeout='30ms'"))
                    await session.execute(text('select pg_sleep(0.1)'))
            data=dict(type='income',amount='12.30',category='Driver lab',description='Synthetic psycopg '+str(uuid4()),date='2026-12-06')
            row=await create_transaction(factory,uid,TransactionCreate.model_validate(data))
            rows=await publish_actions(factory,uid,uuid4(),uuid4(),[dict(action_type='update_category',payload=dict(transaction_id=row.id,category='Driver updated'))])
            confirmed=await resolve_action(factory,uid,rows[0].action_id,'confirm')
            assert confirmed.result['version']=='2'
            assert (await resolve_action(factory,uid,rows[0].action_id,'confirm')).result==confirmed.result
            proposals=await publish_actions(factory,uid,uuid4(),uuid4(),[dict(action_type='create_transaction',payload=data)])
            assert (await resolve_action(factory,uid,proposals[0].action_id,'cancel')).status=='cancelled'
            stale=await publish_actions(factory,uid,uuid4(),uuid4(),[dict(action_type='update_category',payload=dict(transaction_id=row.id,category='Never'))])
            async with factory() as session,session.begin():
                await session.execute(text('update transactions set category_id=category_id where id=:id'),{'id':int(row.id)})
            with pytest.raises(ActionFailure,match='stale_transaction'): await resolve_action(factory,uid,stale[0].action_id,'confirm')
            assert await delete_transaction(factory,uid,int(row.id))
        finally: await engine.dispose()
    if sys.platform=='win32':
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner: runner.run(operations())
    else: asyncio.run(operations())
    from fastapi.testclient import TestClient
    from app.render_app import app
    for name,value in {'APP_ENV':'production','API_ALLOWED_USER_ID':str(uid),'ADMIN_USERNAME':'lab-admin',
        'ADMIN_PASSWORD':'synthetic-driver-http-only','ADMIN_SESSION_SECRET':'synthetic-lab-session-secret-000000000000000000000000000000',
        'APP_PUBLIC_ORIGIN':'https://lab.example','APP_ALLOWED_HOSTS':'lab.example','PORT':'10000','AI_ENABLED':'false'}.items():
        monkeypatch.setenv(name,value)
    options={'loop_factory':asyncio.SelectorEventLoop} if sys.platform=='win32' else {}
    with TestClient(app,base_url='https://lab.example',backend_options=options) as http:
        assert http.get('/api/summary').status_code==401
        login=http.post('/api/auth/login',headers={'origin':'https://lab.example','x-csrf-token':'login'},json={'username':'lab-admin','password':'synthetic-driver-http-only'})
        assert login.status_code==200
        headers={'origin':'https://lab.example','x-csrf-token':login.json()['csrf']}
        assert http.get('/api/summary').json()['balance']=='916.60'
        assert http.get('/api/transactions').status_code==200
        body=dict(type='expense',amount='5.00',category='Runtime HTTP',description='Synthetic HTTP runtime',date='2026-12-06')
        response=http.post('/api/transactions',headers=headers,json=body)
        assert response.status_code==201
        assert http.delete('/api/transactions/'+response.json()['id'],headers=headers).status_code==204
    with connect(user='render_app') as runtime:
        assert runtime.execute("select rolcreatedb,rolcreaterole,rolsuper,rolbypassrls from pg_roles where rolname=current_user").fetchone()==(False,False,False,False)
        assert runtime.execute('select count(*) from pg_auth_members where member=(select oid from pg_roles where rolname=current_user)').fetchone()==(0,)
        for statement in ('CREATE TABLE public.forbidden(id int)','ALTER TABLE users ADD COLUMN forbidden int',
                          'DROP TABLE categories','TRUNCATE transactions','UPDATE ai_action_audit_log SET event_type=event_type',
                          'DELETE FROM ai_action_audit_log','TRUNCATE ai_action_audit_log','CREATE ROLE forbidden_role','ALTER TABLE users OWNER TO render_app',
                          "SELECT setval('transactions_id_seq',1)","SELECT pg_read_file('/etc/passwd')"):
            with pytest.raises(psycopg.Error): runtime.execute(statement)
        assert runtime.execute("select has_schema_privilege(current_user,'public','CREATE'),has_database_privilege(current_user,'neondb','TEMP')").fetchone()==(False,False)
