"""Offline Provision invariants; no credentials or external connections."""
import base64
import os
from pathlib import Path
import sys
from unittest.mock import Mock
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import neon_provision as provision
import neon_demo_runner as runner

def verifier(iterations=4096,salt=b's'*16,stored=b'k'*32,server=b'r'*32):
    enc=lambda b:base64.b64encode(b).decode('ascii')
    return f'SCRAM-SHA-256${iterations}:{enc(salt)}${enc(stored)}:{enc(server)}'

def test_valid_libpq_scram_contract():
    provision.validate_verifier(verifier())

@pytest.mark.parametrize('value',[ 'md5synthetic', 'SCRAM-SHA-256$bad',verifier(iterations=1),verifier(salt=b'x'),verifier(stored=b'x'),verifier(server=b'x')])
def test_scram_contract_rejects_weak_or_invalid(value):
    with pytest.raises(RuntimeError): provision.validate_verifier(value)

def test_authentication_sql_contains_only_reference_not_secret():
    assert 'lesson13.runtime_scram' in provision.ALTER_RUNTIME
    assert 'ALTER ROLE render_app LOGIN PASSWORD' in provision.ALTER_RUNTIME
    assert 'WHEN OTHERS' in provision.ALTER_RUNTIME
    assert 'query_canceled OR assert_failure' in provision.ALTER_RUNTIME
    assert 'SCRAM-SHA-256$' not in provision.ALTER_RUNTIME

@pytest.mark.skipif(os.name!='nt',reason='Windows slot guard')
@pytest.mark.parametrize('existing',['runtime.connection.dpapi','runtime.provision-state.json'])
def test_existing_slot_or_intent_blocks_before_any_connection_or_password(tmp_path,monkeypatch,existing):
    directory=tmp_path/'ai-saas-course/neon-render-demo'
    directory.mkdir(parents=True)
    (directory/existing).write_text('synthetic-existing-data')
    monkeypatch.setenv('LOCALAPPDATA',str(tmp_path))
    monkeypatch.setattr(provision,'assert_acl',Mock())
    import psycopg
    connect=Mock();generate=Mock()
    monkeypatch.setattr(psycopg,'connect',connect)
    monkeypatch.setattr(provision.secrets,'token_urlsafe',generate)
    target=Mock()
    target.libpq_parameters.return_value={'sslrootcert':__file__}
    with pytest.raises(RuntimeError):
        runner.run('provision',target,__file__,runner.DDL_APPROVAL,str(directory/'runtime.connection.dpapi'))
    connect.assert_not_called();generate.assert_not_called()

@pytest.mark.parametrize('setting,value',[
    ('log_statement','all'),('log_min_duration_statement','0'),('log_min_duration_sample','0'),
    ('log_transaction_sample_rate','1'),('log_duration','on'),('log_parameter_max_length_on_error','-1'),
    ('debug_print_parse','on'),('debug_print_rewritten','on'),('debug_print_plan','on'),
    ('log_parser_stats','on'),('log_planner_stats','on'),('log_executor_stats','on'),
    ('log_statement_stats','on'),('pgaudit.log','all'),('auto_explain.log_min_duration','0'),
    (None,None),
])
def test_secret_logging_guard(setting,value):
    from contextlib import nullcontext
    safe={'log_statement':'none','log_min_duration_statement':'-1','log_min_duration_sample':'-1',
          'log_transaction_sample_rate':'0','log_duration':'off','log_parameter_max_length_on_error':'0'}
    c=Mock();c.transaction.return_value=nullcontext()
    def execute(statement,args=None):
        result=Mock()
        if args:
            name=args[0]
            result.fetchone.return_value=(value if name==setting else safe.get(name,None if name in ('pgaudit.log','auto_explain.log_min_duration') else 'off'),)
        return result
    c.execute.side_effect=execute
    if setting:
        with pytest.raises(RuntimeError,match='logging policy'): provision.logging_policy(c)
    else: assert provision.logging_policy(c)['log_statement']=='none'
