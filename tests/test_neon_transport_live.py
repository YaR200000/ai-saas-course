"""Read-only transport regression; reuses existing isolated lab, never DDL/DML."""
import os
from pathlib import Path
import importlib.util
import pytest
import psycopg
from test_psycopg_lab import owner,connect,CA

spec=importlib.util.spec_from_file_location('transport_runner',Path(__file__).resolve().parents[1]/'scripts/neon_demo_runner.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)

def test_actual_libpq_transport(owner):
    assert runner.verify_client_tls(owner,CA)
    assert owner.info.get_parameters()['sslmode']=='verify-full'
    assert owner.info.get_parameters()['channel_binding']=='require'
    with pytest.raises(RuntimeError,match='allowlist'):
        runner.verify_client_transport(owner,CA)  # Local lab is never a permitted Neon endpoint.

@pytest.mark.parametrize('override,reason',[
    ({'sslrootcert':'.tools/lesson13-caddy-root.crt'},'certificate'),
    ({'host':'127.0.0.1'},'certificate'),
    ({'port':55435},'ssl'),
    ({'user':'no_binding'},'channel binding'),
])
def test_real_tls_failures_before_preflight(owner,override,reason):
    if 'sslrootcert' in override: assert Path(override['sslrootcert']).is_file()
    if override.get('user')=='no_binding':
        assert owner.execute("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='no_binding')").fetchone()[0]
    with pytest.raises(psycopg.OperationalError) as error:
        connect(**override)
    assert reason in str(error.value).lower()
