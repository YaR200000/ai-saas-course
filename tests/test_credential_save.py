"""Real PowerShell/DPAPI with synthetic Read-Host and isolated temporary storage."""
import os
from pathlib import Path
import subprocess
import hashlib
import pytest

pytestmark=pytest.mark.skipif(os.name!='nt',reason='Windows SecureString/DPAPI integration')
ROOT=Path(__file__).resolve().parents[1]
HARNESS=ROOT/'tests/credential_save_harness.ps1'

def run(directory,case='Good',operation='Save'):
    result=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(HARNESS),
        '-TestDirectory',str(directory),'-Case',case,'-Operation',operation],capture_output=True,text=True,timeout=30)
    output=result.stdout+result.stderr
    assert 'synthetic-offline-only' not in output and 'synthetic%40' not in output
    assert 'postgresql://' not in output
    return result,output

@pytest.mark.parametrize('case',['Good','Encoded'])
def test_save_read_and_refuse_overwrite(tmp_path,case):
    directory=tmp_path/'store'
    result,output=run(directory,case)
    assert result.returncode==0,output
    assert 'SYNTHETIC_SAVE_ACL_OK' in output
    file=directory/'owner.connection.dpapi'
    cipher=file.read_bytes()
    assert len(cipher)>100 and b'synthetic' not in cipher and b'postgresql' not in cipher
    result,output=run(directory,case,'ValidateStored')
    assert result.returncode==0,output
    result,output=run(directory,case)
    assert result.returncode==1 and 'NEON_STORE_EXISTS' in output
    assert file.read_bytes()==cipher

@pytest.mark.parametrize('case,code',[
    ('Quoted','NEON_INPUT_QUOTED'),('Snippet','NEON_INPUT_SNIPPET'),
    ('Whitespace','NEON_INPUT_WHITESPACE'),('Host','NEON_URI_HOST'),
    ('Query','NEON_URI_QUERY'),('Tls','NEON_URI_TLS'),
    ('Binding','NEON_URI_CHANNEL_BINDING'),('Encoding','NEON_INPUT_ENCODING'),
    ('AclFailure','NEON_ACL_APPLY_FAILED'),
    ('Empty','NEON_INPUT_EMPTY'),
])
def test_safe_save_error_codes(tmp_path,case,code):
    directory=tmp_path/'store'
    result,output=run(directory,case)
    assert result.returncode==1 and code in output,output
    assert not (directory/'owner.connection.dpapi').exists()
    if case=='AclFailure': assert 'category=permission' in output

def test_existing_slot_refused_before_prompt_or_acl_change(tmp_path):
    directory=tmp_path/'store'
    result,output=run(directory,'Existing')
    assert result.returncode==1 and 'NEON_STORE_EXISTS' in output,output
    assert 'Prompt must not run' not in output
    file=directory/'owner.connection.dpapi'
    digest=hashlib.sha256(file.read_bytes()).hexdigest()
    result,output=run(directory)
    assert 'NEON_STORE_EXISTS' in output
    assert hashlib.sha256(file.read_bytes()).hexdigest()==digest

def test_resume_wrapper_uses_dpapi_stdin_and_distinct_approval_without_network(tmp_path):
    result,output=run(tmp_path/'store',operation='ResumeDryRun')
    assert result.returncode==0,output
    assert '"resume_wrapper_dry_run": true' in output
    assert '"credentials_via_stdin": true' in output
    assert '"network": false' in output
