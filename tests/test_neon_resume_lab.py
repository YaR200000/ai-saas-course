"""Actual runner regression against the dedicated non-superuser PostgreSQL 17 lab."""
import importlib.util
import json
from pathlib import Path
from decimal import Decimal
from uuid import uuid4
import pytest
import psycopg
from neon_resume_lab import CA,LocalTarget,admin_connect,reset,connect,adapt,old_failure,prefix

spec=importlib.util.spec_from_file_location('resume_test_runner',Path(__file__).resolve().parents[1]/'scripts/neon_demo_runner.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)

@pytest.fixture
def lab(monkeypatch):
    with admin_connect() as admin:
        reset(admin)
    adapt(monkeypatch,runner)
    runner.APPLY_PROGRESS=[]
    return LocalTarget()

def resume(lab):
    return runner.run('resumeafter002',lab,str(CA),runner.RESUME_APPROVAL)

def assert_final(report):
    assert report['preflight']['endpoint']=='localhost'
    assert report['schema_ready'] and report['schema_ready_before_seed']
    assert report['demo']['balance']=='916.60'
    assert report['runtime']['effective_acl_verified'] and report['runtime_login'] is False
    assert report['final_schema']['counts']==dict(tables=5,constraints=28,indexes=12,triggers=3)

def test_exact_old_failure_rollback_and_real_resume(lab,monkeypatch):
    old_failure(monkeypatch,runner)
    from neon_after002 import check_after002
    with connect() as c:
        assert not c.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]
        assert not c.execute("SELECT has_schema_privilege(current_user,'pg_catalog','CREATE')").fetchone()[0]
        assert check_after002(c)['exact_structure']
    report=resume(lab)
    assert_final(report)
    assert [s['file'] for s in report['stages']]==['migrations/003_ai_actions.sql','deployment/neon-demo/demo-seed.sql','deployment/neon-demo/runtime-role.sql']
    assert report['preflight']['resume_after002_preflight_ready']
    (runner.ROOT/'.tools/neon-resume-lab-success.json').write_text(json.dumps(report,indent=2),encoding='utf-8')

def test_full_fixed_apply_and_protections(lab):
    report=runner.run('apply',lab,str(CA),runner.DDL_APPROVAL)
    assert_final(report)
    assert len(report['stages'])==6
    (runner.ROOT/'.tools/neon-full-apply-lab-success.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    with connect() as c:
        assert c.execute("SELECT DISTINCT n.nspname,p.prosecdef FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE p.proname IN ('ai_transaction_version','ai_audit_immutable')").fetchall()==[('public',False)]
        with c.transaction():
            row=c.execute('SELECT id,version FROM public.transactions ORDER BY id LIMIT 1').fetchone()
            updated=c.execute('UPDATE public.transactions SET description=description WHERE id=%s RETURNING version',(row[0],)).fetchone()[0]
            assert updated==row[1]+1
            action,turn,thread=uuid4(),uuid4(),uuid4()
            uid=report['api_allowed_user_id']
            c.execute("INSERT INTO public.ai_pending_actions(id,owner_id,thread_id,turn_id,intent_index,action_type,payload_version,payload,status,created_at,expires_at) VALUES (%s,%s,%s,%s,0,'create_transaction',1,'{}','pending',now(),now()+interval '1 hour')",(action,uid,thread,turn))
            c.execute("INSERT INTO public.ai_action_audit_log(id,action_id,owner_id,event_type,actor_type,request_id,to_status) VALUES (%s,%s,%s,'confirmed','user',%s,'confirmed')",(uuid4(),action,uid,uuid4()))
            for statement in ('UPDATE public.ai_action_audit_log SET event_type=event_type','DELETE FROM public.ai_action_audit_log','TRUNCATE public.ai_action_audit_log'):
                with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
                    with c.transaction(): c.execute(statement)
            with pytest.raises(psycopg.errors.UniqueViolation):
                with c.transaction():
                    c.execute("INSERT INTO public.ai_action_audit_log(id,action_id,owner_id,event_type,actor_type,request_id,to_status) VALUES (%s,%s,%s,'confirmed','user',%s,'confirmed')",(uuid4(),action,uid,uuid4()))
            # All behavioral probes are local and rolled back together.
            raise psycopg.Rollback()
        assert sum((r[0] if r[1]=='income' else -r[0]) for r in c.execute('SELECT amount,type FROM public.transactions'))==Decimal('916.60')
    # NOLOGIN does not prevent a trusted local lab administrator using SET ROLE.
    from neon_resume_lab import parameters
    with psycopg.connect(**parameters('neondb','lab_admin'),autocommit=True) as c:
        with c.transaction():
            c.execute('SET LOCAL ROLE render_app')
            assert c.execute('SELECT id FROM public.users FOR UPDATE').fetchone()
            assert c.execute('SELECT id FROM public.transactions FOR UPDATE').fetchone()
            for statement in ('CREATE TABLE public.forbidden(id int)','DROP TABLE public.users','ALTER TABLE public.transactions ADD COLUMN forbidden int',
                              'DELETE FROM public.ai_action_audit_log','UPDATE public.ai_action_audit_log SET event_type=event_type','TRUNCATE public.ai_action_audit_log',
                              'CREATE ROLE forbidden_role',"SELECT setval('public.transactions_id_seq',1)"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with c.transaction(): c.execute(statement)

@pytest.mark.parametrize('stage',[None,'001','003'])
def test_resume_rejects_wrong_stage_before_migration(lab,stage):
    if stage: prefix(runner,stage)
    with pytest.raises(RuntimeError,match='structural mismatch'):
        resume(lab)
    assert runner.APPLY_PROGRESS==[]

@pytest.mark.parametrize('mutation',[
    'ALTER TABLE public.transactions ADD COLUMN version bigint DEFAULT 1 NOT NULL',
    'CREATE FUNCTION public.ai_audit_immutable() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NEW;END$$',
    'CREATE TABLE public.ai_pending_actions(id uuid)',
    "CREATE FUNCTION public.extra_trigger() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NEW;END$$; CREATE TRIGGER extra BEFORE UPDATE ON public.transactions FOR EACH ROW EXECUTE FUNCTION public.extra_trigger()",
    'ALTER TABLE public.transactions ALTER COLUMN type SET DEFAULT \'income\'',
    'ALTER TABLE public.transactions ALTER COLUMN amount TYPE numeric(13,2)',
    'ALTER TABLE public.transactions DROP CONSTRAINT ck_transactions_type',
    'ALTER INDEX public.transactions_pkey SET (fillfactor=70)',
    'ALTER SEQUENCE public.transactions_id_seq INCREMENT BY 2',
    'ALTER SEQUENCE public.transactions_id_seq OWNED BY public.categories.id',
    "SELECT nextval('public.users_id_seq')",
    'INSERT INTO public.users(telegram_id) VALUES (-999)',
    'CREATE ROLE render_app NOLOGIN',
    'GRANT CREATE ON SCHEMA public TO PUBLIC',
    "CREATE SCHEMA residual; CREATE FUNCTION residual.ai_transaction_version() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NEW;END$$",
])
def test_resume_rejects_drift_without_executing_migrations(lab,mutation):
    prefix(runner,'002')
    with connect() as c: c.execute(mutation,prepare=False)
    with pytest.raises(RuntimeError): resume(lab)
    assert runner.APPLY_PROGRESS==[]
    with connect() as c:
        # A rejected resume neither adds migration 003 nor seeds rows.
        assert not c.execute("SELECT EXISTS(SELECT 1 FROM pg_class WHERE relname='ai_action_audit_log')").fetchone()[0]

def test_normal_apply_still_rejects_after002(lab):
    prefix(runner,'002')
    with pytest.raises(RuntimeError,match='preflight'):
        runner.run('apply',lab,str(CA),runner.DDL_APPROVAL)
    assert runner.APPLY_PROGRESS==[]

def test_resume_requires_distinct_approval(lab):
    with pytest.raises(RuntimeError,match='approval'):
        runner.run('resumeafter002',lab,str(CA),runner.DDL_APPROVAL)

def test_temp_relation_never_shadows_public_and_guard_rejects_it(lab):
    from neon_after002 import check_search_security
    from neon_resume_lab import parameters
    prefix(runner,'002')
    with psycopg.connect(**parameters(),options=runner.connection_options(),autocommit=True) as c:
        c.execute('CREATE TEMP TABLE users(secret int)')
        assert c.execute("SELECT to_regclass('users')='public.users'::regclass").fetchone()[0]
        assert c.execute('SELECT current_schemas(true)::text[]').fetchone()[0][:2]==['pg_catalog','public']
        with pytest.raises(RuntimeError,match='Temporary objects'): check_search_security(c)

def test_disabled_internal_fk_trigger_is_not_an_exact_after002(lab):
    from neon_resume_lab import parameters
    prefix(runner,'002')
    with psycopg.connect(**parameters('neondb','lab_admin'),autocommit=True) as c:
        c.execute('ALTER TABLE public.transactions DISABLE TRIGGER ALL')
    with pytest.raises(RuntimeError,match='internal_triggers'): resume(lab)
    assert runner.APPLY_PROGRESS==[]
