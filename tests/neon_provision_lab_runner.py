"""Test-only adapter: real runner/DPAPI/SQL, strictly localhost:55436 network.

Never installed as the production CLI. Wrapper redirects only its script binding
in memory and LOCALAPPDATA to an OS temporary directory holding synthetic slots.
"""
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT)]
config_index=sys.argv.index('--lab-config')
config=json.loads(Path(sys.argv[config_index+1]).read_text())
del sys.argv[config_index:config_index+2]
case=config['case']
import psycopg
import neon_demo_runner as runner
import neon_demo_target as target
import neon_provision as provision
# State is isolated with the synthetic credential store, never real .tools guards.
import os
provision.owner_attempt_path=lambda mode: Path(os.environ['LOCALAPPDATA'])/('owner-'+mode+'.json')

real_connect=psycopg.connect
def guarded_connect(*args,**kwargs):
    if args not in ((),('',)) or (kwargs.get('host'),kwargs.get('hostaddr'),kwargs.get('port'),kwargs.get('dbname'))!=('localhost','127.0.0.1',55436,'neondb'):
        raise RuntimeError('Local lab network guard')
    return real_connect(**kwargs)
psycopg.connect=guarded_connect

def parameters(self,ca):
    result=dict(host='localhost',hostaddr='127.0.0.1',port=55436,dbname='neondb',user=self.role,password=self.password,
                sslmode='verify-full',sslrootcert=str(ca),channel_binding='require',connect_timeout=5)
    if case=='wrong_hostname': result['host']='127.0.0.1'
    if case=='no_tls': result['sslmode']='disable'
    if case=='weak_binding': result['channel_binding']='prefer'
    if case=='no_binding': result['user']='no_binding'
    return result
target.Target.libpq_parameters=parameters
# TLS-negative hostname still goes only to loopback; reject every external host.
if case=='wrong_hostname':
    def guarded_wrong_host(*args,**kwargs):
        if args not in ((),('',)) or kwargs.get('host')!='127.0.0.1' or kwargs.get('port')!=55436 or kwargs.get('hostaddr')!='127.0.0.1':
            raise RuntimeError('Local lab network guard')
        return real_connect(**kwargs)
    psycopg.connect=guarded_wrong_host

def verify(c,ca,role='neondb_owner'):
    runner.verify_client_tls(c,ca)
    if (c.info.host,c.info.port,c.info.dbname,c.info.user)!=('localhost',55436,'neondb',role):
        raise RuntimeError('Local lab identity guard')
    return True
runner.verify_client_transport=verify

# Only synthetic test runs record exception type/stack locations, never messages,
# query arguments, values or local variables.
original_diagnostic=runner.diagnostic_code
def diagnostic(error,phase):
    import traceback
    frames=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(error.__traceback__)]
    (ROOT/'.tools/neon-provision-lab-error.json').write_text(json.dumps({'type':type(error).__name__,'phase':phase,'frames':frames},indent=2))
    return original_diagnostic(error,phase)
runner.diagnostic_code=diagnostic

if case=='save_error':
    def fail_save(destination,encrypted,plain):
        provision.write_new(destination,encrypted.hex()[:24])
        raise OSError('Synthetic storage interruption')
    provision.persist_cipher=fail_save
elif case=='saved_acl_error':
    real_acl=provision.assert_acl
    def fail_saved_acl(path,**kwargs):
        if path.name=='runtime.connection.dpapi': raise RuntimeError('Synthetic ACL failure')
        return real_acl(path,**kwargs)
    provision.assert_acl=fail_saved_acl
elif case=='before_commit':
    def rollback(c,verifier):
        with c.transaction():
            c.execute("SELECT set_config('lesson13.runtime_scram',%s,true)",(verifier,))
            c.execute(provision.ALTER_RUNTIME,prepare=False)
            raise psycopg.OperationalError('Synthetic interruption before commit')
    provision.apply_authentication=rollback
elif case=='unknown_commit':
    real_apply=provision.apply_authentication
    def lost_ack(c,verifier):
        real_apply(c,verifier)
        raise psycopg.OperationalError('Synthetic lost COMMIT acknowledgement')
    provision.apply_authentication=lost_ack
elif case=='temp_unknown_commit':
    original_temp=provision.set_temporary_password
    def temp_lost_ack(c,password):
        original_temp(c,password)
        raise psycopg.OperationalError('Synthetic lost temporary password acknowledgement')
    provision.set_temporary_password=temp_lost_ack
elif case=='query_canceled':
    def canceled(c,verifier):
        sql=provision.ALTER_RUNTIME.replace("current_setting('lesson13.runtime_scram'));", "current_setting('lesson13.runtime_scram'));\n    PERFORM pg_sleep(0.2);")
        with c.transaction():
            c.execute("SET LOCAL statement_timeout='50ms'")
            c.execute("SELECT set_config('lesson13.runtime_scram',%s,true)",(verifier,))
            c.execute(sql,prepare=False)
    provision.apply_authentication=canceled
elif case=='after_commit':
    real_check=provision.check_runtime
    def failed_check(c,*,login=False):
        if login: raise RuntimeError('Synthetic post-commit verification failure')
        return real_check(c,login=login)
    provision.check_runtime=failed_check
elif case=='journal_after_commit':
    real_write=Path.write_text
    def failed_journal(path,value,*args,**kwargs):
        if path.name.startswith('neon-provision-') and 'commit_confirmed_pending_verification' in value:
            raise OSError('Synthetic journal failure after commit')
        return real_write(path,value,*args,**kwargs)
    Path.write_text=failed_journal

if __name__=='__main__': raise SystemExit(runner.main())
