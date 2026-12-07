"""Single-attempt provisioning; no credential values in results or SQL text."""
import json
import base64
import hashlib
import os
from pathlib import Path
import secrets
import re
import subprocess
from urllib.parse import quote
from uuid import uuid4

from neon_demo_target import HOST
from neon_apply_checks import check_runtime,check_seed,check_stage

ROOT=Path(__file__).resolve().parents[1]

def assert_acl(path,*,directory=False):
    executable=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    command=[str(executable),'-NoProfile','-ExecutionPolicy','Bypass','-File',str(ROOT/'scripts/NeonCredentialAcl.ps1'),'-Path',str(path)]
    if directory: command.append('-Directory')
    result=subprocess.run(command,capture_output=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode!=0: raise RuntimeError('Credential ACL verification failed')

def state_path(destination):
    return destination.with_name('runtime.provision-state.json')

def write_new(path,value):
    # CreateNew plus fsync; every partial/complete file is retained on failure.
    with path.open('x',encoding='ascii') as stream:
        stream.write(value);stream.flush();os.fsync(stream.fileno())

def persist_cipher(destination,encrypted,plain):
    from windows_test_secret import transform
    write_new(destination,encrypted.hex())
    assert_acl(destination)
    saved=bytes.fromhex(destination.read_text(encoding='ascii'))
    if saved!=encrypted or transform(saved,decrypt=True)!=plain:
        raise RuntimeError('Saved DPAPI credential verification failed')

def validate_verifier(verifier):
    match=re.fullmatch(r'SCRAM-SHA-256\$(\d+):([A-Za-z0-9+/]+=*)\$([A-Za-z0-9+/]+=*):([A-Za-z0-9+/]+=*)',verifier)
    try:
        valid=bool(match and int(match[1])>=4096 and len(base64.b64decode(match[2],validate=True))>=16
                   and all(len(base64.b64decode(match[i],validate=True))==32 for i in (3,4)))
    except (ValueError,TypeError): valid=False
    if not valid: raise RuntimeError('Unexpected password verifier format')

def runtime_destination(filename):
    if os.name!='nt' or not filename: raise RuntimeError('Windows encrypted runtime slot required')
    path=Path(filename)
    expected=Path(os.environ['LOCALAPPDATA'])/'ai-saas-course/neon-render-demo/runtime.connection.dpapi'
    if (path.absolute()!=expected.absolute() or path.exists() or path.is_symlink()
            or state_path(path).exists() or state_path(path).is_symlink()
            or not path.parent.is_dir() or path.resolve().is_relative_to(ROOT.resolve())):
        raise RuntimeError('Unexpected or existing runtime slot')
    assert_acl(path.parent,directory=True)
    return path

def schema_ready(args,ca,verify,role):
    from sqlalchemy import create_engine
    from app.schema_readiness import compatible_schema
    engine=create_engine('postgresql+psycopg://',connect_args=args,echo=False,hide_parameters=True)
    try:
        with engine.connect() as c:
            verify(c.connection.driver_connection,ca,role=role)
            c.exec_driver_sql('SET TRANSACTION READ ONLY')
            if not compatible_schema(c): raise RuntimeError('Full schema readiness failed')
    finally: engine.dispose()
    return True

def logging_policy(c):
    # Bound values must not enter statement/duration/audit logs. Error bind
    # values are disabled; the DO handler removes dynamic SQL error context.
    required={'log_statement':'none','log_min_duration_statement':'-1',
        'log_min_duration_sample':'-1','log_transaction_sample_rate':'0','log_duration':'off',
        'log_parameter_max_length_on_error':'0','debug_print_parse':'off',
        'debug_print_rewritten':'off','debug_print_plan':'off','log_parser_stats':'off',
        'log_planner_stats':'off','log_executor_stats':'off','log_statement_stats':'off'}
    names=(*required,'pgaudit.log','auto_explain.log_min_duration')
    with c.transaction():
        c.execute('SET TRANSACTION READ ONLY')
        values={name:c.execute('SELECT current_setting(%s,true)',(name,)).fetchone()[0] for name in names}
    if (any(values[n]!=v for n,v in required.items()) or values['pgaudit.log'] not in (None,'','none')
            or values['auto_explain.log_min_duration'] not in (None,'','-1')):
        raise RuntimeError('Provision logging policy cannot protect credential material')
    return values

ALTER_RUNTIME="""DO $provision$
BEGIN
    EXECUTE pg_catalog.format('ALTER ROLE render_app LOGIN PASSWORD %L',
                   pg_catalog.current_setting('lesson13.runtime_scram'));
EXCEPTION WHEN query_canceled OR assert_failure THEN
    RAISE EXCEPTION 'Runtime authentication update stopped' USING ERRCODE='P0001';
WHEN OTHERS THEN
    RAISE EXCEPTION 'Runtime authentication update stopped' USING ERRCODE='P0001';
END;
$provision$;"""

def apply_authentication(c,verifier):
    with c.transaction():
        c.execute("SELECT pg_catalog.set_config('lesson13.runtime_scram',%s,true)",(verifier,))
        c.execute(ALTER_RUNTIME,prepare=False)

def provision(c,args,ca,filename,identity,verify):
    from psycopg.pq import TransactionStatus
    destination=runtime_destination(filename)
    pre_role=check_runtime(c)
    demo=check_seed(c)
    if demo['api_allowed_user_id']!=1: raise RuntimeError('Expected demo owner id=1')
    check_stage(c,'003')
    ready=schema_ready(args,ca,verify,'neondb_owner')
    logs=logging_policy(c)
    attempt_id=uuid4().hex
    report={'attempt_id':attempt_id,'preflight':{'identity':identity,'runtime':pre_role,'demo':demo,
                        'schema_ready':ready,'logging_policy':logs},'status':'preflight_passed'}
    journal=ROOT/'.tools'/('neon-provision-'+attempt_id+'.json')
    def save(): journal.write_text(json.dumps(report,indent=2),encoding='utf-8')
    save()
    try:
        # Immutable durable intent also blocks a repeat if the cipher later goes
        # missing. Reserving happens before generating any password.
        write_new(state_path(destination),json.dumps({'attempt_id':attempt_id,'state':'attempt_reserved','automatic_retry':False}))
        assert_acl(state_path(destination))
        report['status']='attempt_reserved';save()
        password=secrets.token_urlsafe(48)
        verifier=c.pgconn.encrypt_password(password.encode(),b'render_app',b'scram-sha-256').decode('ascii')
        validate_verifier(verifier)
        from windows_test_secret import transform
        uri=f'postgresql://render_app:{quote(password,safe="")}@{HOST}/neondb?sslmode=verify-full&channel_binding=require'
        plain=uri.encode('utf-16-le')
        encrypted=transform(plain)
        if transform(encrypted,decrypt=True)!=plain: raise RuntimeError('DPAPI roundtrip failed')
        persist_cipher(destination,encrypted,plain)
        report['encrypted_slot_saved']=True
        report['status']='credential_saved_role_update_not_attempted';save()
        report['status']='role_update_attempt_started';save()
        apply_authentication(c,verifier)
        if c.info.transaction_status!=TransactionStatus.IDLE:
            raise RuntimeError('Provision commit outcome unknown; stop without retry')
        report['status']='commit_confirmed_pending_verification';save()
        report['runtime']=check_runtime(c,login=True)
        report['demo']=check_seed(c)
        report['schema_ready']=schema_ready(args,ca,verify,'neondb_owner')
        report['runtime_provisioned']=True
        report['status']='committed_and_verified';save()
        return report
    except Exception:
        report['stopped']=True
        report['failure_code']='PROVISION_STOPPED_NO_RETRY'
        try: save()
        except Exception: pass
        raise RuntimeError('Provision stopped; inspect read-only state; never retry automatically') from None

def runtime_report(c,args,ca,verify):
    verify(c,ca,role='render_app')
    with c.transaction():
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        identity=c.execute("SELECT current_database(),session_user,current_user,current_setting('server_version_num')::int,current_setting('transaction_read_only')").fetchone()
        if identity[:3]!=('neondb','render_app','render_app') or not 170000<=identity[3]<180000 or identity[4]!='on':
            raise RuntimeError('Runtime identity failed')
        if c.execute('SELECT id FROM public.users WHERE id=1').fetchone()!=(1,):
            raise RuntimeError('Demo owner unavailable')
        count,income,expense=c.execute("SELECT count(*),COALESCE(sum(amount) FILTER(WHERE type='income'),0),COALESCE(sum(amount) FILTER(WHERE type='expense'),0) FROM public.transactions WHERE user_id=1").fetchone()
        if (count,str(income),str(expense))!=(3,'1200.00','283.40'):
            raise RuntimeError('Runtime demo totals mismatch')
    ready=schema_ready(args,ca,verify,'render_app')
    privileges=check_runtime(c,login=True)
    return dict(runtime_identity_verified=True,endpoint=c.info.host,database=identity[0],
        session_user=identity[1],current_user=identity[2],postgres_major=identity[3]//10000,
        client_tls_active=bool(c.pgconn.ssl_in_use),sslmode='verify-full',channel_binding='require',
        transaction_read_only=True,writes=False,schema_ready=ready,runtime=privileges,
        api_allowed_user_id=1,transactions=count,income=str(income),expense=str(expense),balance=str(income-expense))


def owner_attempt_path(mode):
    if mode not in ('settemporarypassword','enableruntimelogin'): raise RuntimeError('Unknown owner operation')
    return ROOT/'.tools'/('neon-owner-'+mode+'.json')

def set_temporary_password(c,password):
    # Neon requires plaintext input, not a client-computed SCRAM verifier.
    # This is deliberately temporary and the role remains NOLOGIN until Console
    # Reset. Never print this composed statement or include exception text.
    from psycopg import sql
    c.execute(sql.SQL('ALTER ROLE render_app NOLOGIN PASSWORD {}').format(sql.Literal(password)),prepare=False)

def owner_recovery(c,args,ca,mode,identity,verify):
    from psycopg.pq import TransactionStatus
    journal=owner_attempt_path(mode)
    if journal.exists(): raise RuntimeError('Owner operation already attempted; no retry')
    store=Path(os.environ['LOCALAPPDATA'])/'ai-saas-course/neon-render-demo'
    candidate=store/'runtime.connection.dpapi'
    intent=store/'runtime.provision-state.json'
    assert_acl(store,directory=True)
    for path in (candidate,intent): assert_acl(path)
    fingerprints={path.name:hashlib.sha256(path.read_bytes()).hexdigest() for path in (candidate,intent)}
    before=check_runtime(c)
    demo=check_seed(c)
    if demo['api_allowed_user_id']!=1: raise RuntimeError('Unexpected demo owner')
    check_stage(c,'003')
    schema_ready(args,ca,verify,'neondb_owner')
    logging_policy(c)
    if mode=='enableruntimelogin':
        prior=json.loads(owner_attempt_path('settemporarypassword').read_text())
        if prior.get('status')!='committed_and_verified' or prior['store_fingerprints']['runtime.connection.dpapi']==fingerprints['runtime.connection.dpapi']:
            raise RuntimeError('New Console-reset runtime credential required before LOGIN')
        from windows_test_secret import transform
        from neon_demo_target import validate
        validate(transform(bytes.fromhex(candidate.read_text()),decrypt=True).decode('utf-16-le'),'runtime')
    report={'operation':mode,'status':'preflight_passed','identity':identity,
            'store_fingerprints':fingerprints,'before':before,'demo':demo}
    # Exclusive durable local attempt record; old DPAPI/intent never written.
    write_new(journal,json.dumps(report,indent=2))
    def save(): journal.write_text(json.dumps(report,indent=2),encoding='utf-8')
    try:
        report['status']='role_update_attempt_started';save()
        if mode=='settemporarypassword':
            temporary=secrets.token_urlsafe(48)
            set_temporary_password(c,temporary)
            temporary=None
        else:
            c.execute('ALTER ROLE render_app LOGIN',prepare=False)
        if c.info.transaction_status!=TransactionStatus.IDLE: raise RuntimeError('Commit outcome unknown')
        report['status']='commit_confirmed_pending_verification';save()
        report['runtime']=check_runtime(c,login=mode=='enableruntimelogin')
        report['schema_ready']=schema_ready(args,ca,verify,'neondb_owner')
        report['demo']=check_seed(c)
        if any(hashlib.sha256((store/name).read_bytes()).hexdigest()!=digest for name,digest in fingerprints.items()):
            raise RuntimeError('Credential store changed during owner recovery')
        report['credential_store_unchanged']=True
        report['status']='committed_and_verified';save()
        return report
    except Exception as error:
        report['stopped']=True
        state=getattr(error,'sqlstate',None)
        report['failure_sqlstate']=state if isinstance(state,str) and re.fullmatch('[A-Z0-9]{5}',state) else None
        try: save()
        except Exception: pass
        raise RuntimeError('Owner operation stopped; inspect read-only state; no retry') from None
