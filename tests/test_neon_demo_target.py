"""All tests are offline. No environment loading, socket or database use."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("neon_demo_target", ROOT / "scripts/neon_demo_target.py")
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
URI = f"postgresql://neondb_owner:synthetic-secret@{module.HOST}/neondb?sslmode=require&channel_binding=require"


def test_exact_target_and_no_credential_repr():
    target = module.validate(URI)
    assert target.role == "neondb_owner" and "synthetic-secret" not in repr(target)
    parameters = target.libpq_parameters("trusted-public-ca.pem")
    assert parameters["sslmode"] == "verify-full" and parameters["channel_binding"] == "require"
    assert parameters["host"] == module.HOST and parameters["port"] == 5432


@pytest.mark.parametrize("old,new", [
    (module.HOST,module.HOST.replace(".c-9", "-pooler.c-9")),
    (module.HOST,"localhost"), (module.HOST,module.HOST+".evil.invalid"),
    ("/neondb?","/other?"), ("neondb_owner:","other:"),
    ("sslmode=require","sslmode=disable"), ("channel_binding=require","channel_binding=prefer"),
    ("&channel_binding=require",""), (":synthetic-secret@",":@"),
    (module.HOST,module.HOST+":5433"),
])
def test_reject_other_target_or_weakened_tls(old,new):
    with pytest.raises(module.TargetError) as error:
        module.validate(URI.replace(old,new))
    assert "synthetic-secret" not in str(error.value)


@pytest.mark.parametrize("extra", ["&host=localhost","&options=-csearch_path=evil","&sslmode=require",
    "&sslrootcert=untrusted.pem","#fragment","\n", "&channel_binding=disable"])
def test_reject_hidden_overrides(extra):
    with pytest.raises(module.TargetError): module.validate(URI+extra)


def test_role_is_explicit():
    runtime = URI.replace("neondb_owner:","render_app:")
    with pytest.raises(module.TargetError): module.validate(runtime)
    assert module.validate(runtime,"runtime").role == "render_app"


def test_encoded_password_and_bad_encoding():
    assert module.validate(URI.replace("synthetic-secret","synthetic%40%3A%26")).password == "synthetic@:&"
    with pytest.raises(module.TargetError): module.validate(URI.replace("synthetic-secret","bad%XX"))
    with pytest.raises(module.TargetError): module.validate(URI.replace("synthetic-secret","bad%00"))


def test_child_never_falls_back_to_environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL",URI)
    result = subprocess.run([sys.executable,"-I",str(ROOT/"scripts/neon_demo_target.py"),"owner"],
                            input="",capture_output=True,text=True)
    assert result.returncode == 1 and "synthetic-secret" not in result.stdout+result.stderr


def test_child_stdin_output_is_redacted():
    result = subprocess.run([sys.executable,"-I",str(ROOT/"scripts/neon_demo_target.py"),"owner"],
                            input=URI,capture_output=True,text=True)
    assert result.returncode == 0 and "synthetic-secret" not in result.stdout+result.stderr
    assert '"cloud_connection_attempted": false' in result.stdout


def test_asyncpg_refuses_channel_binding_before_engine_creation(monkeypatch):
    from app import database
    from unittest.mock import Mock
    factory = Mock()
    monkeypatch.setenv("DATABASE_URL",URI)
    monkeypatch.setattr(database,"create_async_engine",factory)
    with pytest.raises(RuntimeError,match="cannot enforce channel binding"):
        database.create_database_engine()
    factory.assert_not_called()


def test_existing_asyncpg_tls_without_binding_is_preserved(monkeypatch):
    import ssl
    from app import database
    from unittest.mock import Mock
    factory = Mock()
    monkeypatch.setenv("DATABASE_URL",URI.replace("&channel_binding=require",""))
    monkeypatch.setattr(database,"create_async_engine",factory)
    database.create_database_engine()
    context = factory.call_args.kwargs["connect_args"]["ssl"]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
