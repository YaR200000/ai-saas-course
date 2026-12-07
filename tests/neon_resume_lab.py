"""Separate localhost:55436 lab adapter; never accepts an external URL or .env.

Only test code substitutes the production transport allowlist. Actual libpq TLS,
identity SQL, migration executor, checkpoints, readiness, seed and ACL checks run
unchanged. No local-target override is exposed by the production CLI.
"""
import os
from pathlib import Path
import psycopg
from psycopg import sql
import pytest

ROOT=Path(__file__).resolve().parents[1]
CA=Path('.tools/neon-resume-lab-root.crt')

def parameters(database='neondb',user='neondb_owner'):
    assert database in ('postgres','neondb') and user in ('lab_admin','neondb_owner')
    return dict(host='localhost',hostaddr='127.0.0.1',port=55436,dbname=database,user=user,
                password='synthetic-resume-admin-only' if user=='lab_admin' else 'synthetic-resume-owner-only',
                sslmode='verify-full',channel_binding='require',sslrootcert=str(CA),connect_timeout=5)

def admin_connect():
    if os.getenv('NEON_RESUME_LAB')!='yes': pytest.skip('Explicit separate resume lab required')
    c=psycopg.connect(**parameters('postgres','lab_admin'),autocommit=True)
    assert c.info.host=='localhost' and c.info.port==55436 and c.pgconn.ssl_in_use
    assert 170000<=c.info.server_version<180000
    assert c.execute('SELECT current_user,current_database()').fetchone()==('lab_admin','postgres')
    return c

def reset(admin):
    # Destructive only inside this newly created disposable lab; no Docker deletion.
    assert admin.info.host=='localhost' and admin.info.port==55436 and admin.info.dbname=='postgres'
    admin.execute('DROP DATABASE IF EXISTS neondb WITH (FORCE)')
    admin.execute('DROP ROLE IF EXISTS render_app')
    if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname='neondb_owner'").fetchone():
        admin.execute("CREATE ROLE neondb_owner LOGIN CREATEROLE CREATEDB NOSUPERUSER NOREPLICATION NOBYPASSRLS PASSWORD 'synthetic-resume-owner-only'")
    admin.execute('CREATE DATABASE neondb OWNER neondb_owner')

def connect():
    return psycopg.connect(**parameters(),autocommit=True)

class LocalTarget:
    def libpq_parameters(self,ca):
        assert Path(ca).resolve()==CA.resolve()
        return parameters()

def adapt(monkeypatch,runner):
    def local_transport(c,ca):
        runner.verify_client_tls(c,ca)
        assert (c.info.host,c.info.port,c.info.dbname,c.info.user)==('localhost',55436,'neondb','neondb_owner')
        return True
    monkeypatch.setattr(runner,'verify_client_transport',local_transport)

def old_failure(monkeypatch,runner):
    import neon_after002
    with monkeypatch.context() as old:
        old.setattr(runner,'connection_options',lambda:'-c statement_timeout=30000 -c lock_timeout=5000 -c search_path=pg_catalog,public')
        old.setattr(runner,'transaction_sql',lambda name:(ROOT/name).read_text(encoding='utf-8'))
        # This guard did not exist in the old runner. Keep every actual stage and
        # the original connection options/SQL bytes, not a separate SQL executor.
        old.setattr(neon_after002,'check_search_security',lambda c:{'legacy_configuration':True})
        with pytest.raises(psycopg.errors.InsufficientPrivilege) as error:
            runner.run('apply',LocalTarget(),str(CA),runner.DDL_APPROVAL)
        assert error.value.sqlstate=='42501' and 'pg_catalog' in str(error.value)
    assert [s['status'] for s in runner.APPLY_PROGRESS]==['committed_and_verified']*3+['attempt_started']

def prefix(runner,stage):
    """Prepare rejected fixtures with the same stage executor and connection options."""
    from neon_apply_checks import check_stage
    paths=[('deployment/neon-demo/000_baseline.sql','baseline'),('migrations/001_expense_messages.sql','001'),('migrations/002_transaction_type_date.sql','002'),('migrations/003_ai_actions.sql','003')]
    with psycopg.connect(**parameters(),options=runner.connection_options(),autocommit=True) as c:
        for path,name in paths:
            runner.execute_checked_stage(c,path,lambda connection,s=name:check_stage(connection,s),[],lambda:None)
            if name==stage: return
