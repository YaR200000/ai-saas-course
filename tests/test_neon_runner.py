import importlib.util
from pathlib import Path
from unittest.mock import Mock
import pytest
import psycopg

spec=importlib.util.spec_from_file_location('neon_demo_runner',Path(__file__).resolve().parents[1]/'scripts/neon_demo_runner.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)

def set_parameters(connection,parameters):
    from types import SimpleNamespace
    connection.pgconn.info=[SimpleNamespace(keyword=k.encode(),val=v.encode() if v is not None else None) for k,v in parameters.items()]

def test_reviewed_sql_hashes():
    assert len(runner.verified_files())==7

def test_apply_requires_approval_before_connection(monkeypatch):
    connect=Mock();monkeypatch.setattr(psycopg,'connect',connect)
    with pytest.raises(RuntimeError,match='approval'):
        runner.run('apply',None,'public-ca.pem')
    connect.assert_not_called()

def test_bad_hashes_stop_before_connection(monkeypatch):
    connect=Mock();monkeypatch.setattr(psycopg,'connect',connect)
    def fail(): raise RuntimeError('SQL hash mismatch')
    monkeypatch.setattr(runner,'verified_files',fail)
    with pytest.raises(RuntimeError,match='hash mismatch'):
        runner.run('identity',None,'public-ca.pem')
    connect.assert_not_called()

def test_migration_bytes_unchanged_and_transaction_path_is_local():
    source=(runner.ROOT/'migrations/003_ai_actions.sql').read_text(encoding='utf-8')
    executed=runner.transaction_sql('migrations/003_ai_actions.sql')
    setting='\nSET LOCAL search_path = public, pg_temp;'
    assert executed.replace(setting,'',1)==source
    assert executed.count(setting)==1
    assert runner.transaction_sql('migrations/002_transaction_type_date.sql')==(runner.ROOT/'migrations/002_transaction_type_date.sql').read_text(encoding='utf-8')
    assert 'search_path=public,pg_temp' in runner.connection_options()

def test_resume_changed_sql_hash_blocks_before_connect(monkeypatch,tmp_path):
    import json
    manifest=runner.verified_files()
    for name in [*manifest,'deployment/neon-demo/sql-hashes.json']:
        destination=tmp_path/name
        destination.parent.mkdir(parents=True,exist_ok=True)
        destination.write_bytes((runner.ROOT/name).read_bytes())
    with (tmp_path/'migrations/003_ai_actions.sql').open('ab') as stream: stream.write(b'\n-- tampered synthetic copy')
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    connect=Mock();monkeypatch.setattr(psycopg,'connect',connect)
    with pytest.raises(RuntimeError,match='SQL hash mismatch'):
        runner.run('resumeafter002',None,__file__,runner.RESUME_APPROVAL)
    connect.assert_not_called()

def test_resume_changed_reference_blocks_before_connect(monkeypatch,tmp_path):
    import neon_after002
    bad=tmp_path/'reference.json'
    bad.write_bytes(neon_after002.REFERENCE.read_bytes()+b' ')
    monkeypatch.setattr(neon_after002,'REFERENCE',bad)
    connect=Mock();monkeypatch.setattr(psycopg,'connect',connect)
    with pytest.raises(RuntimeError,match='reference hash mismatch'):
        runner.run('resumeafter002',None,__file__,runner.RESUME_APPROVAL)
    connect.assert_not_called()

@pytest.mark.parametrize('approval',[None,runner.DDL_APPROVAL,'unexpected'])
def test_resume_approval_is_separate_and_checked_before_connect(monkeypatch,approval):
    connect=Mock();monkeypatch.setattr(psycopg,'connect',connect)
    with pytest.raises(RuntimeError,match='approval'):
        runner.run('resumeafter002',None,__file__,approval)
    connect.assert_not_called()

def test_identity_snapshot_is_readonly_and_catalog_only():
    from contextlib import nullcontext
    from unittest.mock import MagicMock
    connection=MagicMock()
    connection.pgconn.ssl_in_use=True
    connection.info.host=runner.HOST
    connection.info.port=5432
    connection.info.dbname='neondb'
    connection.info.user='neondb_owner'
    set_parameters(connection,{'sslmode':'verify-full','channel_binding':'require','sslrootcert':__file__})
    connection.info.get_parameters.side_effect=RuntimeError('Could not determine home directory')
    connection.transaction.return_value=nullcontext()
    def execute(statement):
        result=Mock()
        if 'server_version_num' in statement: result.fetchone.return_value=('neondb','neondb_owner','neondb_owner',170012,'17.12','on')
        elif 'pg_stat_ssl' in statement: result.fetchone.return_value=(True,'TLSv1.3','synthetic-cipher',256)
        elif 'rolsuper' in statement: result.fetchone.return_value=(False,True,True,True,True,False,False)
        elif 'has_database_privilege' in statement: result.fetchone.return_value=(True,True,True,True,True)
        elif 'SELECT EXISTS' in statement: result.fetchone.return_value=(False,)
        elif 'pg_database d' in statement: result.fetchone.return_value=('neondb_owner','pg_database_owner')
        elif 'current_schema()' in statement: result.fetchone.return_value=('pg_catalog','pg_catalog,public',False,True)
        else: result.fetchall.return_value=[]
        return result
    connection.execute.side_effect=execute
    result=runner.identity_report(connection,__file__)
    assert result['application_schema_empty'] and result['apply_preflight_ready']
    statements=[call.args[0] for call in connection.execute.call_args_list]
    assert statements[0]=='SET TRANSACTION READ ONLY'
    assert all(s.startswith('SELECT ') for s in statements[1:])
    assert all('rolpassword' not in s for s in statements)
    def proxy_execute(statement):
        result=execute(statement)
        if 'pg_stat_ssl' in statement: result.fetchone.return_value=(False,None,None,None)
        return result
    connection.execute.side_effect=proxy_execute
    proxy_result=runner.identity_report(connection,__file__)
    assert proxy_result['identity_matches_expected']
    assert proxy_result['client_transport_verified']
    assert proxy_result['backend_tls_is_diagnostic']
    assert proxy_result['apply_preflight_ready']
    connection.pgconn.ssl_in_use=False
    with pytest.raises(RuntimeError,match='TLS'):
        runner.identity_report(connection,__file__)

@pytest.mark.parametrize('field,value', [('sslmode','require'),('sslmode','disable'),('channel_binding','prefer'),('channel_binding',None),('sslrootcert',None)])
def test_established_transport_cannot_weaken_policy(field,value):
    connection=Mock()
    connection.pgconn.ssl_in_use=True
    parameters={'sslmode':'verify-full','channel_binding':'require','sslrootcert':__file__}
    parameters[field]=value
    set_parameters(connection,parameters)
    with pytest.raises(RuntimeError): runner.verify_client_transport(connection,__file__)

@pytest.mark.parametrize('field,value',[('host','other.invalid'),('host',runner.HOST.replace('.c-9','-pooler.c-9')),('port',5433),('dbname','other'),('user','other')])
def test_established_connection_allowlist(field,value):
    connection=Mock()
    connection.pgconn.ssl_in_use=True
    set_parameters(connection,{'sslmode':'verify-full','channel_binding':'require','sslrootcert':__file__})
    for name,expected in dict(host=runner.HOST,port=5432,dbname='neondb',user='neondb_owner').items(): setattr(connection.info,name,expected)
    setattr(connection.info,field,value)
    with pytest.raises(RuntimeError,match='allowlist'): runner.verify_client_transport(connection,__file__)

def test_apply_checks_actual_transport_before_any_sql(monkeypatch):
    from unittest.mock import MagicMock
    target=Mock()
    target.libpq_parameters.return_value={'host':runner.HOST,'sslmode':'verify-full','channel_binding':'require','sslrootcert':__file__}
    connection=MagicMock()
    connection.__enter__.return_value=connection
    connection.pgconn.ssl_in_use=True
    # Requested policy is strong; the simulated established connection isn't.
    set_parameters(connection,{'sslmode':'prefer','channel_binding':'require','sslrootcert':__file__})
    monkeypatch.setattr(psycopg,'connect',Mock(return_value=connection))
    with pytest.raises(RuntimeError,match='transport settings'):
        runner.run('apply',target,__file__,'APPROVE-ISOLATED-NEON-DDL')
    connection.execute.assert_not_called()

def test_stage_confirms_commit_before_verification():
    from unittest.mock import MagicMock
    from psycopg.pq import TransactionStatus
    c=MagicMock(); c.info.transaction_status=TransactionStatus.IDLE
    c.execute.return_value.nextset.return_value=None
    verify=Mock(return_value={'verified':True}); save=Mock(); progress=[]
    runner.execute_checked_stage(c,'deployment/neon-demo/000_baseline.sql',verify,progress,save)
    assert c.execute.call_count==1 and verify.call_count==1
    assert progress[0]['status']=='committed_and_verified'

def test_stage_unknown_commit_stops_without_retry():
    from unittest.mock import MagicMock,PropertyMock
    from psycopg.pq import TransactionStatus
    c=MagicMock(); c.execute.return_value.nextset.return_value=None
    type(c.info).transaction_status=PropertyMock(side_effect=[TransactionStatus.IDLE,TransactionStatus.UNKNOWN])
    verify=Mock();progress=[]
    with pytest.raises(RuntimeError,match='Commit outcome'):
        runner.execute_checked_stage(c,'deployment/neon-demo/000_baseline.sql',verify,progress,Mock())
    assert c.execute.call_count==1
    verify.assert_not_called()
    assert progress[0]['status']=='attempt_started'
