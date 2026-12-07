"""Explicit future cloud runner. Credentials only on stdin; never auto-retries."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import sys
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(Path(__file__).resolve().parent))
from neon_demo_target import validate,HOST

PHASE='local'
APPLY_PROGRESS=[]
DDL_APPROVAL='APPROVE-ISOLATED-NEON-DDL'
RESUME_APPROVAL='APPROVE-ISOLATED-NEON-RESUME-AFTER-002'
TEMP_APPROVAL='APPROVE-ISOLATED-NEON-TEMP-PASSWORD'
LOGIN_APPROVAL='APPROVE-ISOLATED-NEON-LOGIN'

def connection_options():
    # Omitted pg_catalog is implicitly searched first; public is the CREATE target.
    # Explicit pg_temp last prevents its otherwise implicit relation/type priority.
    return '-c statement_timeout=30000 -c lock_timeout=5000 -c search_path=public,pg_temp'

def transaction_sql(name):
    source=(ROOT/name).read_text(encoding='utf-8')
    if name=='migrations/003_ai_actions.sql':
        source,count=re.subn(r'(?m)^BEGIN;',
            'BEGIN;\nSET LOCAL search_path = public, pg_temp;',source,count=1)
        if count!=1: raise RuntimeError('Expected migration transaction boundary')
    return source

def execute_checked_stage(connection,name,verifier,progress,save):
    from psycopg.pq import TransactionStatus
    if connection.info.transaction_status!=TransactionStatus.IDLE:
        raise RuntimeError('Stage must start outside a transaction')
    entry={'file':name,'status':'attempt_started'}
    progress.append(entry);save()
    cursor=connection.execute(transaction_sql(name),prepare=False)
    while cursor.nextset(): pass
    if connection.info.transaction_status!=TransactionStatus.IDLE:
        raise RuntimeError('Commit outcome not confirmed; stop without retry')
    entry['status']='commit_confirmed_pending_verification';save()
    entry['verification']=verifier(connection)
    if connection.info.transaction_status!=TransactionStatus.IDLE:
        raise RuntimeError('Verification did not finish its read-only transaction')
    entry['status']='committed_and_verified';save()

def diagnostic_code(error,phase):
    state=getattr(error,'sqlstate',None)
    if state=='28P01': return 'NEON_AUTH_FAILED'
    if state=='28000': return 'NEON_AUTHORIZATION_FAILED'
    if state=='42501': return 'NEON_PRIVILEGE_DENIED'
    if state=='3D000': return 'NEON_DATABASE_MISSING'
    if state=='P0001' and phase=='identity_sql': return 'NEON_IDENTITY_POLICY_FAILED'
    # Inspect only for categorization. Never return the original exception text.
    message=str(error).lower()
    if 'channel binding' in message: return 'NEON_CHANNEL_BINDING_FAILED'
    if 'certificate' in message or 'sslrootcert' in message: return 'NEON_TLS_TRUST_FAILED'
    if 'timeout' in message or 'timed out' in message: return 'NEON_CONNECT_TIMEOUT'
    if phase=='connect': return 'NEON_CONNECTION_FAILED'
    if phase=='identity_sql' or phase=='identity_report': return 'NEON_IDENTITY_CHECK_FAILED'
    return 'NEON_RUNNER_LOCAL_FAILED'

def verified_files():
    manifest=json.loads((ROOT/'deployment/neon-demo/sql-hashes.json').read_text())
    expected={'deployment/neon-demo/'+f for f in ('identity.sql','000_baseline.sql','demo-seed.sql','runtime-role.sql')} | {'migrations/'+f for f in ('001_expense_messages.sql','002_transaction_type_date.sql','003_ai_actions.sql')}
    if set(manifest)!=expected: raise RuntimeError('Unexpected SQL manifest')
    for name,digest in manifest.items():
        if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=digest: raise RuntimeError('SQL hash mismatch')
    return manifest

def verify_client_tls(connection,ca):
    """Inspect established libpq state, not a URI or backend pg_stat_ssl."""
    # ConnectionInfo.get_parameters() consults Path.home() for default passfile
    # filtering. The DPAPI child intentionally has no HOME/USERPROFILE.
    # Read only transport options directly from actual PQconninfo; never password.
    allowed={b'sslmode',b'channel_binding',b'sslrootcert'}
    parameters={option.keyword.decode('ascii'):option.val.decode('utf-8')
                for option in connection.pgconn.info
                if option.keyword in allowed and option.val is not None}
    if connection.pgconn.ssl_in_use is not True:
        raise RuntimeError('Client TLS is not active')
    if parameters.get('sslmode')!='verify-full' or parameters.get('channel_binding')!='require':
        raise RuntimeError('Required libpq transport settings are not active')
    root=parameters.get('sslrootcert')
    if not root or not os.path.samefile(root,ca):
        raise RuntimeError('Established connection uses an unexpected CA bundle')
    return True

def verify_client_transport(connection,ca,role='neondb_owner'):
    verify_client_tls(connection,ca)
    if (connection.info.host!=HOST or str(connection.info.port)!='5432'
            or connection.info.dbname!='neondb' or connection.info.user!=role):
        raise RuntimeError('Established connection does not match the isolated allowlist')
    return True

def identity_report(connection,ca):
    """Catalog-only snapshot; no application rows, secrets or role passwords."""
    transport_verified=verify_client_transport(connection,ca)
    with connection.transaction():
        connection.execute('SET TRANSACTION READ ONLY')
        identity=connection.execute("SELECT current_database(), session_user, current_user, current_setting('server_version_num')::int, current_setting('server_version'), current_setting('transaction_read_only')").fetchone()
        tls=connection.execute('SELECT ssl, version, cipher, bits FROM pg_stat_ssl WHERE pid=pg_backend_pid()').fetchone()
        flags=connection.execute('SELECT rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user').fetchone()
        privileges=connection.execute("SELECT has_database_privilege(current_user,current_database(),'CONNECT'),has_database_privilege(current_user,current_database(),'CREATE'),has_database_privilege(current_user,current_database(),'TEMPORARY'),has_schema_privilege(current_user,'public','USAGE'),has_schema_privilege(current_user,'public','CREATE')").fetchone()
        memberships=connection.execute('SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid JOIN pg_roles member ON member.oid=m.member WHERE member.rolname=current_user ORDER BY r.rolname').fetchall()
        relations=connection.execute("SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner),EXISTS(SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND d.objid=c.oid AND d.deptype='e') FROM pg_class c WHERE c.relnamespace='public'::regnamespace ORDER BY c.relname").fetchall()
        routines=connection.execute("SELECT p.proname FROM pg_proc p WHERE p.pronamespace='public'::regnamespace AND NOT EXISTS(SELECT 1 FROM pg_depend d WHERE d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e') ORDER BY p.proname").fetchall()
        types=connection.execute("SELECT t.typname FROM pg_type t WHERE t.typnamespace='public'::regnamespace AND t.typtype IN ('d','e') AND NOT EXISTS(SELECT 1 FROM pg_depend d WHERE d.classid='pg_type'::regclass AND d.objid=t.oid AND d.deptype='e') ORDER BY t.typname").fetchall()
        runtime_exists=connection.execute("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='render_app')").fetchone()[0]
        ownership=connection.execute("SELECT pg_get_userbyid(d.datdba),pg_get_userbyid(n.nspowner) FROM pg_database d CROSS JOIN pg_namespace n WHERE d.datname=current_database() AND n.nspname='public'").fetchone()
        environment=connection.execute("SELECT current_schema(),current_setting('search_path'),has_schema_privilege(current_user,'pg_catalog','CREATE'),has_language_privilege(current_user,'plpgsql','USAGE')").fetchone()
        identity_matches=bool(identity[:3]==('neondb','neondb_owner','neondb_owner') and 170000<=identity[3]<180000)
        matches=bool(identity_matches and identity[5]=='on' and transport_verified)
        client_active=bool(connection.pgconn.ssl_in_use)
        def attribute(name):
            if not hasattr(connection.pgconn,'ssl_attribute'): return None
            value=connection.pgconn.ssl_attribute(name)
            return value.decode('ascii') if isinstance(value,bytes) else None
        client_protocol=attribute(b'protocol')
        client_cipher=attribute(b'cipher')
        application_relations=[row[0] for row in relations if not row[3] and row[1] in ('r','p','v','m','S','f')]
        empty=not application_relations and not routines and not types
        row_counts={}
        for table in ('users','categories','transactions','ai_pending_actions','ai_action_audit_log'):
            if table in application_relations:
                row_counts[table]=connection.execute('SELECT count(*) FROM public.'+table).fetchone()[0]
        return dict(identity_verified=matches,identity_matches_expected=identity_matches,
            client_transport_verified=transport_verified,backend_tls_is_diagnostic=True,
            writes=False,transaction_read_only=identity[5]=='on',endpoint=connection.info.host,
            database=identity[0],session_user=identity[1],current_user=identity[2],postgres_version=identity[4],
            postgres_major=identity[3]//10000,expected_postgres_major=17,
            tls=dict(client_active=client_active,client_protocol=client_protocol,client_cipher=client_cipher,
                     backend_active=tls[0] if tls else None,backend_version=tls[1] if tls else None,
                     backend_cipher=tls[2] if tls else None,sslmode='verify-full',channel_binding='require'),
            owner_flags=dict(zip(('superuser','inherit','create_role','create_db','login','replication','bypass_rls'),flags)),
            effective_privileges=dict(zip(('database_connect','database_create','database_temp','schema_usage','schema_create'),privileges)),
            direct_memberships=[r[0] for r in memberships],database_owner=ownership[0],public_schema_owner=ownership[1],
            public_relations=[dict(name=r[0],kind=r[1],owner=r[2],extension_owned=r[3]) for r in relations],
            application_relations=application_relations,nonextension_routines=[r[0] for r in routines],
            nonextension_types=[r[0] for r in types],render_app_exists=runtime_exists,
            application_schema_empty=empty,bootstrap_conflicts=not empty or runtime_exists,
            connection_environment=dict(current_schema=environment[0],search_path=environment[1],can_create_in_pg_catalog=environment[2],plpgsql_usage=environment[3]),
            application_row_counts=row_counts,
            apply_preflight_ready=bool(matches and client_active and empty and not runtime_exists and all(privileges[i] for i in (0,1,3,4)) and flags[2]))

def run(mode,target,ca,approval=None,runtime_file=None):
    global PHASE,APPLY_PROGRESS
    PHASE='local'
    APPLY_PROGRESS=[]
    import psycopg
    if psycopg.pq.version()<170000: raise RuntimeError('libpq 17 required')
    verified_files()
    if mode not in ('identity','runtimeidentity','apply','resumeafter002','provision','settemporarypassword','enableruntimelogin'): raise RuntimeError('Unknown mode')
    expected_approval={'resumeafter002':RESUME_APPROVAL,'settemporarypassword':TEMP_APPROVAL,'enableruntimelogin':LOGIN_APPROVAL}.get(mode,DDL_APPROVAL)
    if mode not in ('identity','runtimeidentity') and approval!=expected_approval: raise RuntimeError('Explicit DDL approval required')
    if mode=='resumeafter002':
        from neon_after002 import verified_reference
        verified_reference()
    if mode in ('settemporarypassword','enableruntimelogin'):
        from neon_provision import owner_attempt_path
        if owner_attempt_path(mode).exists(): raise RuntimeError('Owner recovery already attempted; inspect without retry')
    for name in list(os.environ):
        if name.startswith('PG'): os.environ.pop(name)
    args=target.libpq_parameters(ca)
    if os.name=='nt': args['sslrootcert']=os.path.relpath(args['sslrootcert'])
    args['options']=connection_options()
    if mode in ('identity','runtimeidentity'):
        args['options']+=' -c default_transaction_read_only=on'
    if mode=='provision':
        from neon_provision import runtime_destination
        runtime_destination(runtime_file)
    PHASE='connect'
    with psycopg.connect(**args,autocommit=True) as c:
        if mode=='runtimeidentity':
            PHASE='runtime_readonly'
            from neon_provision import runtime_report
            return runtime_report(c,args,ca,verify_client_transport)
        verify_client_transport(c,ca)
        if mode=='identity':
            PHASE='identity_report'
            report=identity_report(c,ca)
            from neon_apply_checks import snapshot
            report['schema_snapshot']=snapshot(c)
            return report
        PHASE='identity_sql'
        c.execute((ROOT/'deployment/neon-demo/identity.sql').read_text(),prepare=False)
        PHASE='write_mode'
        if mode in ('apply','resumeafter002'):
            preflight=identity_report(c,ca)
            from neon_after002 import check_search_security,check_after002
            if mode=='apply':
                if not preflight['apply_preflight_ready']:
                    raise RuntimeError('Apply blocked by independent read-only preflight')
            else:
                if not (preflight['identity_verified'] and preflight['owner_flags']['create_role']
                        and all(preflight['effective_privileges'][p] for p in
                            ('database_connect','database_create','schema_usage','schema_create'))):
                    raise RuntimeError('Resume identity/privileges preflight failed')
                preflight['after002']=check_after002(c)
                preflight['resume_after002_preflight_ready']=True
            preflight['search_security']=check_search_security(c)
            from neon_apply_checks import check_stage,check_seed,check_runtime
            journal=ROOT/'.tools'/('neon-apply-'+uuid4().hex+'.json')
            report={'mode':mode,'preflight':preflight,'stages':APPLY_PROGRESS,'sql_sha256':verified_files()}
            def save(): journal.write_text(json.dumps(report,indent=2),encoding='utf-8')
            save()
            stages=[('deployment/neon-demo/000_baseline.sql','baseline'),
                ('migrations/001_expense_messages.sql','001'),('migrations/002_transaction_type_date.sql','002'),
                ('migrations/003_ai_actions.sql','003')]
            if mode=='resumeafter002': stages=stages[3:]
            for name,stage in stages:
                PHASE='apply_'+stage
                execute_checked_stage(c,name,lambda connection,s=stage:check_stage(connection,s),APPLY_PROGRESS,save)
            from sqlalchemy import create_engine
            from app.schema_readiness import compatible_schema
            engine=create_engine('postgresql+psycopg://',connect_args=args,echo=False,hide_parameters=True)
            def readiness():
                with engine.connect() as connection:
                    verify_client_transport(connection.connection.driver_connection,ca)
                    connection.exec_driver_sql('SET TRANSACTION READ ONLY')
                    if not compatible_schema(connection): raise RuntimeError('Schema readiness failed')
            try:
                PHASE='full_readiness'
                readiness();report['schema_ready_before_seed']=True;save()
                PHASE='apply_seed'
                execute_checked_stage(c,'deployment/neon-demo/demo-seed.sql',check_seed,APPLY_PROGRESS,save)
                PHASE='apply_runtime_role'
                execute_checked_stage(c,'deployment/neon-demo/runtime-role.sql',check_runtime,APPLY_PROGRESS,save)
                PHASE='final_readonly_verification'
                readiness()
                report['final_schema']=check_stage(c,'003')
                report['demo']=check_seed(c)
                report['runtime']=check_runtime(c)
                report['schema_ready']=True
                report['api_allowed_user_id']=report['demo']['api_allowed_user_id']
                report['runtime_login']=False
                save()
            finally: engine.dispose()
            return report
        if mode=='provision':
            from neon_provision import provision
            PHASE='provision'
            preflight=identity_report(c,ca)
            if not preflight['identity_verified']: raise RuntimeError('Provision identity failed')
            return provision(c,args,ca,runtime_file,preflight,verify_client_transport)
        if mode in ('settemporarypassword','enableruntimelogin'):
            from neon_provision import owner_recovery
            PHASE=mode
            identity=identity_report(c,ca)
            if not identity['identity_verified']: raise RuntimeError('Owner recovery identity failed')
            return owner_recovery(c,args,ca,mode,identity,verify_client_transport)
        raise RuntimeError('Unknown mode')

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--mode',choices=('identity','runtimeidentity','apply','resumeafter002','provision','settemporarypassword','enableruntimelogin'),required=True)
    parser.add_argument('--ca-file',required=True)
    parser.add_argument('--approval')
    parser.add_argument('--runtime-file')
    args=parser.parse_args()
    try:
        target=validate(sys.stdin.buffer.read(16385).decode('utf-8'),'runtime' if args.mode=='runtimeidentity' else 'owner')
        print(json.dumps(run(args.mode,target,args.ca_file,args.approval,args.runtime_file)))
        return 0
    except Exception as error:
        print(json.dumps({'error_code':diagnostic_code(error,PHASE),'phase':PHASE,
            'stages':[{'file':s['file'],'status':s['status']} for s in APPLY_PROGRESS]}),file=sys.stderr)
        return 1
if __name__=='__main__': raise SystemExit(main())
