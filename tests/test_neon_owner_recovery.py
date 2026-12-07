"""Narrow owner recovery checks; real wrapper on the existing loopback-only lab."""
import json
import hashlib
from unittest.mock import Mock
import pytest
import psycopg
from test_neon_provision_lab import lab,run,slot,intent,login
from neon_resume_lab import connect,parameters
import neon_demo_runner as runner
from windows_test_secret import transform
from neon_demo_target import HOST

@pytest.mark.parametrize('mode',['settemporarypassword','enableruntimelogin'])
def test_owner_actions_require_distinct_approval_before_connection(monkeypatch,mode):
    mocked=Mock();monkeypatch.setattr(psycopg,'connect',mocked)
    with pytest.raises(RuntimeError,match='approval'): runner.run(mode,None,__file__,runner.DDL_APPROVAL)
    mocked.assert_not_called()

def prepare_historical_candidate(lab):
    result,out=run(lab,'before_commit')
    assert result.returncode!=0 and not login()
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (slot(lab),intent(lab))}

def test_temp_password_preserves_nologin_artifacts_and_future_login(lab):
    before=prepare_historical_candidate(lab)
    result,out=run(lab,action='SetTemporaryPassword')
    assert result.returncode==0,out
    report=json.loads(result.stdout)
    assert report['status']=='committed_and_verified' and not report['runtime']['login']
    assert report['runtime']['effective_acl_verified'] and report['credential_store_unchanged']
    assert before=={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (slot(lab),intent(lab))}
    result,out=run(lab,action='SetTemporaryPassword')
    assert result.returncode!=0 and not login()
    # Candidate has not yet been replaced after Console Reset: LOGIN is blocked.
    result,out=run(lab,action='EnableRuntimeLogin')
    assert result.returncode!=0 and not login()
    # LOCAL SYNTHETIC fixture models the later, separately authorized user step.
    slot(lab).rename(slot(lab).with_name('synthetic-history.connection.dpapi'))
    new_password='synthetic-console-reset-only-1234567890'
    with psycopg.connect(**parameters('neondb','lab_admin'),autocommit=True) as c:
        from psycopg import sql
        c.execute(sql.SQL('ALTER ROLE render_app PASSWORD {}').format(sql.Literal(new_password)))
    uri=f'postgresql://render_app:{new_password}@{HOST}/neondb?sslmode=verify-full&channel_binding=require'
    slot(lab).write_text(transform(uri.encode('utf-16-le')).hex(),encoding='ascii')
    result,out=run(lab,action='EnableRuntimeLogin')
    assert result.returncode==0,out
    assert json.loads(result.stdout)['runtime']['login'] and login()
    result,out=run(lab,action='RuntimeIdentity')
    assert result.returncode==0,out
    assert json.loads(result.stdout)['balance']=='916.60'

def test_temp_unknown_commit_retains_artifacts_and_blocks_repeat(lab):
    before=prepare_historical_candidate(lab)
    result,out=run(lab,'temp_unknown_commit',action='SetTemporaryPassword')
    assert result.returncode!=0 and not login()
    journal=json.loads((lab/'owner-settemporarypassword.json').read_text())
    assert journal['status']=='role_update_attempt_started' and journal['stopped']
    result,out=run(lab,action='SetTemporaryPassword')
    assert result.returncode!=0 and not login()
    assert before=={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (slot(lab),intent(lab))}
