"""Real Windows wrapper -> DPAPI -> runner -> disposable PG17, never cloud."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest
import psycopg

from neon_resume_lab import admin_connect,reset,connect,prefix,ROOT
sys.path.insert(0,str(ROOT/'scripts'))
import neon_demo_runner as runner
from neon_apply_checks import check_runtime,check_seed

pytestmark=pytest.mark.skipif(os.name!='nt',reason='Real Windows DPAPI wrapper required')

@pytest.fixture
def lab(tmp_path):
    with admin_connect() as admin: reset(admin)
    prefix(runner,'003')
    with connect() as c:
        runner.execute_checked_stage(c,'deployment/neon-demo/demo-seed.sql',check_seed,[],lambda:None)
        runner.execute_checked_stage(c,'deployment/neon-demo/runtime-role.sql',check_runtime,[],lambda:None)
    return tmp_path

def run(lab,case='good',action='Provision'):
    result=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(ROOT/'tests/neon_provision_wrapper_harness.ps1'),
        '-TestDirectory',str(lab),'-Case',case,'-Action',action],capture_output=True,text=True,timeout=100)
    out=result.stdout+result.stderr
    if any(value in out for value in ('synthetic-resume-owner-only','postgresql://','SCRAM-SHA-256$')):
        pytest.fail('Credential material in wrapper output',pytrace=False)
    return result,out

def slot(lab): return lab/'ai-saas-course/neon-render-demo/runtime.connection.dpapi'
def intent(lab): return slot(lab).with_name('runtime.provision-state.json')
def login():
    with connect() as c: return c.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='render_app'").fetchone()[0]

def test_real_wrapper_provision_runtime_tls_and_no_replay(lab):
    result,out=run(lab)
    assert result.returncode==0,out
    report=json.loads(result.stdout)
    assert report['runtime_provisioned'] and report['status']=='committed_and_verified'
    assert report['runtime']['effective_acl_verified'] and report['runtime']['login']
    assert slot(lab).is_file() and intent(lab).is_file() and login()
    # Real PowerShell ConvertTo-SecureString reads the Python-generated DPAPI.
    result,out=run(lab,action='RuntimeIdentity')
    assert result.returncode==0,out
    runtime=json.loads(result.stdout)
    assert runtime['session_user']==runtime['current_user']=='render_app'
    assert runtime['endpoint']=='localhost' and runtime['database']=='neondb'
    assert runtime['client_tls_active'] and runtime['sslmode']=='verify-full' and runtime['channel_binding']=='require'
    assert runtime['schema_ready'] and runtime['transaction_read_only'] and not runtime['writes']
    assert runtime['balance']=='916.60' and runtime['api_allowed_user_id']==1
    digest=hashlib.sha256(slot(lab).read_bytes()).hexdigest()
    result,out=run(lab)
    assert result.returncode!=0 and 'NEON_STORE_EXISTS' in out
    assert hashlib.sha256(slot(lab).read_bytes()).hexdigest()==digest
    (ROOT/'.tools/neon-provision-lab-success.json').write_text(json.dumps({'provision':report,'runtime_readonly':runtime},indent=2),encoding='utf-8')

@pytest.mark.parametrize('case', ['save_error','saved_acl_error','before_commit','unknown_commit','after_commit','journal_after_commit','query_canceled'])
def test_faults_retain_cipher_and_block_repeat(lab,case):
    result,out=run(lab,case)
    assert result.returncode!=0 and 'NEON_RUNNER_LOCAL_FAILED' in out
    assert intent(lab).is_file() and slot(lab).is_file()
    committed=case in ('unknown_commit','after_commit','journal_after_commit')
    assert login()==committed
    digest=hashlib.sha256(slot(lab).read_bytes()).hexdigest()
    result,out=run(lab)
    assert result.returncode!=0 and 'NEON_STORE_EXISTS' in out
    assert hashlib.sha256(slot(lab).read_bytes()).hexdigest()==digest
    if committed:
        result,out=run(lab,action='RuntimeIdentity')
        assert result.returncode==0,out
        assert json.loads(result.stdout)['runtime_identity_verified']

def test_durable_intent_blocks_even_if_synthetic_cipher_lost_after_commit(lab):
    result,out=run(lab,'unknown_commit')
    assert result.returncode!=0 and login() and intent(lab).exists()
    # Test fixture models external storage loss, never production cleanup logic.
    slot(lab).unlink()
    result,out=run(lab)
    assert result.returncode!=0 and 'NEON_STORE_EXISTS' in out
    assert not slot(lab).exists() and login()

@pytest.mark.parametrize('mutation',[
    'ALTER ROLE render_app LOGIN',
    'ALTER ROLE render_app CREATEROLE',
    'ALTER ROLE render_app INHERIT',
    'GRANT UPDATE ON public.ai_action_audit_log TO render_app',
    'GRANT pg_read_all_data TO render_app',
    'ALTER TABLE public.transactions OWNER TO render_app',
    'ALTER TABLE public.transactions DISABLE TRIGGER ai_transaction_version_before_update',
    'UPDATE public.transactions SET amount=amount+1',
    'INSERT INTO public.users(id,telegram_id) VALUES(2,-2); UPDATE public.transactions SET user_id=2; DELETE FROM public.users WHERE id=1',
])
def test_wrong_state_blocks_before_credentials(lab,mutation):
    from neon_resume_lab import parameters
    with psycopg.connect(**parameters('neondb','lab_admin'),autocommit=True) as c: c.execute(mutation,prepare=False)
    result,out=run(lab)
    assert result.returncode!=0
    assert not slot(lab).exists() and not intent(lab).exists()

@pytest.mark.parametrize('case',['wrong_ca','wrong_hostname','no_tls','weak_binding','bad_directory_acl','no_binding'])
def test_security_failures_never_provision(lab,case):
    if case=='no_binding':
        from neon_resume_lab import parameters
        with psycopg.connect(**parameters('neondb','lab_admin'),autocommit=True) as c:
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname='no_binding'").fetchone(): c.execute('CREATE ROLE no_binding LOGIN')
            c.execute('GRANT CONNECT ON DATABASE neondb TO no_binding')
    result,out=run(lab,case)
    assert result.returncode!=0 and not login()
    assert not slot(lab).exists() and not intent(lab).exists()

def test_scram_storage_and_no_secret_in_stdout_logs_reports_or_temp_files(lab):
    result,out=run(lab)
    assert result.returncode==0,out
    report=json.loads(result.stdout)
    from windows_test_secret import transform
    from neon_demo_target import validate
    uri=transform(bytes.fromhex(slot(lab).read_text()),decrypt=True).decode('utf-16-le')
    password=validate(uri,'runtime').password
    if len(password)!=64: pytest.fail('Unexpected generated secret length',pytrace=False)
    from neon_resume_lab import parameters
    with psycopg.connect(**parameters('neondb','lab_admin'),autocommit=True) as c:
        assert c.execute("SELECT left(rolpassword,14)='SCRAM-SHA-256$' FROM pg_authid WHERE rolname='render_app'").fetchone()[0]
    logs=subprocess.run(['docker','compose','-f',str(ROOT/'compose.neon-resume-lab.yaml'),'logs','--no-color','db'],capture_output=True,timeout=30)
    assert logs.returncode==0
    journal=ROOT/'.tools'/('neon-provision-'+report['attempt_id']+'.json')
    outputs=[out.encode(),logs.stdout,logs.stderr,journal.read_bytes(),*(p.read_bytes() for p in lab.rglob('*') if p.is_file())]
    for data in outputs:
        if password.encode() in data or uri.encode() in data or b'SCRAM-SHA-256$' in data:
            pytest.fail('Secret material detected in output/log/report/temp file',pytrace=False)
