"""Production boundary tests: fake DB readiness, no network or .env."""
from unittest.mock import AsyncMock
import pytest
from fastapi.testclient import TestClient
from app.production import Settings, Sessions, COOKIE
from app.render_app import app

ENV = {
    "APP_ENV": "production", "DATABASE_URL": "postgresql://synthetic:synthetic@invalid/db",
    "API_ALLOWED_USER_ID": "1", "ADMIN_USERNAME": "test-admin",
    "ADMIN_PASSWORD": "synthetic-password-only", "ADMIN_SESSION_SECRET": "s" * 64,
    "APP_PUBLIC_ORIGIN": "https://course.example", "APP_ALLOWED_HOSTS": "course.example",
    "PORT": "10000", "AI_ENABLED": "false",
}

@pytest.fixture
def settings(monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    return Settings.load()

@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.setattr("app.api.create_database_engine", lambda: AsyncMock())
    monkeypatch.setattr("app.api.check_schema_ready", AsyncMock())
    monkeypatch.setattr("app.api.create_session_factory", lambda _: None)
    with TestClient(app, base_url=ENV["APP_PUBLIC_ORIGIN"]) as client:
        yield client

def login(client):
    return client.post("/api/auth/login", headers={"origin": ENV["APP_PUBLIC_ORIGIN"], "x-csrf-token": "login"},
                       json={"username": ENV["ADMIN_USERNAME"], "password": ENV["ADMIN_PASSWORD"]})

@pytest.mark.parametrize("name", list(ENV))
def test_required_configuration(settings, monkeypatch, name):
    if name == "AI_ENABLED":
        monkeypatch.setenv(name, "true")
    else:
        monkeypatch.delenv(name)
    with pytest.raises((RuntimeError, ValueError)):
        Settings.load()

@pytest.mark.parametrize("name,value", [("APP_ENV", "local"), ("PORT", "65536"),
    ("API_ALLOWED_USER_ID", "0"), ("ADMIN_PASSWORD", "short"), ("ADMIN_SESSION_SECRET", "short"),
    ("APP_PUBLIC_ORIGIN", "http://course.example"), ("APP_ALLOWED_HOSTS", "*")])
def test_invalid_configuration(settings, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises((RuntimeError, ValueError)):
        Settings.load()

@pytest.mark.parametrize("method,path", [("GET", "/api/summary"), ("GET", "/api/transactions"),
    ("POST", "/api/transactions"), ("DELETE", "/api/transactions/1"),
    ("POST", "/api/ai/chat"), ("POST", "/api/ai/analyze-transactions"),
    ("GET", "/api/ai/actions"), ("GET", "/api/ai/actions/123"),
    ("POST", "/api/ai/actions/123/confirm"), ("POST", "/api/ai/actions/123/cancel")])
def test_private_and_no_bearer(client, method, path):
    response = client.request(method, path, headers={"origin": ENV["APP_PUBLIC_ORIGIN"],
                              "authorization": "Bearer " + ENV["ADMIN_PASSWORD"]})
    assert response.status_code == 401

def test_cookie_logout_and_revocation(client):
    response = login(client)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert all(value in cookie for value in ("Secure", "HttpOnly", "SameSite=strict", "Path=/", "Max-Age=3600"))
    token = client.cookies.get(COOKIE)
    csrf = response.json()["csrf"]
    assert client.get("/api/auth/session").json()["authenticated"]
    assert client.post("/api/auth/logout", headers={"origin": ENV["APP_PUBLIC_ORIGIN"]}).status_code == 403
    assert client.post("/api/auth/logout", headers={"origin": ENV["APP_PUBLIC_ORIGIN"], "x-csrf-token": csrf}).status_code == 200
    client.cookies.set(COOKIE, token)
    assert client.get("/api/summary").status_code == 401


@pytest.mark.parametrize("path", ["/api/transactions", "/api/ai/chat", "/api/ai/analyze-transactions",
    "/api/ai/actions/123/confirm", "/api/ai/actions/123/cancel"])
def test_authenticated_mutations_require_csrf(client, path):
    assert login(client).status_code == 200
    assert client.post(path, headers={"origin": ENV["APP_PUBLIC_ORIGIN"]}).status_code == 403


def test_expired_session_http(client, monkeypatch):
    assert login(client).status_code == 200
    now = app.state.sessions.clock()
    monkeypatch.setattr(app.state.sessions, "clock", lambda: now + 3601)
    assert client.get("/api/auth/session").json()["authenticated"] is False
    assert client.get("/api/summary").status_code == 401


def test_forwarded_headers_are_ignored(client):
    assert client.get("/health", headers={"x-forwarded-for": "127.0.0.1", "x-forwarded-proto": "http",
                                         "x-forwarded-host": "evil.example"}).status_code == 200
    assert client.get("/api/summary", headers={"x-forwarded-for": "127.0.0.1"}).status_code == 401

def test_expiration_tamper_restart(settings):
    tick = [0]
    sessions = Sessions(settings, clock=lambda: tick[0])
    token, _ = sessions.create()
    assert sessions.lookup(token)
    assert sessions.lookup(token + "x") is None
    assert Sessions(settings).lookup(token) is None
    tick[0] = 3601
    assert sessions.lookup(token) is None


def test_sessions_bounded_and_expired_records_pruned(settings):
    tick = [0]
    sessions = Sessions(settings, clock=lambda: tick[0])
    tokens = [sessions.create()[0] for _ in range(64)]
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        sessions.create()
    assert error.value.status_code == 429 and len(sessions.entries) == 64
    sessions.revoke(tokens[0])
    sessions.create()
    assert len(sessions.entries) == 64
    tick[0] = 3601
    assert sessions.lookup(tokens[1]) is None and not sessions.entries
    sessions.create()
    assert len(sessions.entries) == 1


@pytest.mark.parametrize("value", ["0", "59", "86401", "bad"])
def test_session_ttl_validated(settings, monkeypatch, value):
    monkeypatch.setenv("ADMIN_SESSION_TTL_SECONDS", value)
    with pytest.raises(RuntimeError):
        Settings.load()

@pytest.mark.parametrize("headers", [{"host": "evil.example"}, {"origin": "null"},
    {"origin": "https://evil.example"}, {"sec-fetch-site": "cross-site"},
    {"sec-fetch-site": "same-site"}, {"host": "evil.example", "x-forwarded-host": "course.example"}])
def test_boundary(client, headers):
    assert client.get("/health", headers=headers).status_code == 403

def test_login_csrf_rate_and_uniform_error(client):
    assert client.post("/api/auth/login").status_code == 403
    assert client.post("/api/auth/login", headers={"origin": ENV["APP_PUBLIC_ORIGIN"]}).status_code == 403
    for index in range(10):
        response = client.post("/api/auth/login", headers={"origin": ENV["APP_PUBLIC_ORIGIN"], "x-csrf-token": "login"},
                               json={"username": "wrong" if index % 2 else ENV["ADMIN_USERNAME"], "password": "wrong"})
        assert response.status_code == 401 and response.json() == {"detail": "Invalid credentials"}
    assert login(client).status_code == 429

def test_health_static_spa_and_ai_off(client, monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("<html>synthetic</html>")
    monkeypatch.setattr("app.render_app.DIST", tmp_path)
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "test.js").write_text("/* synthetic */")
    from starlette.staticfiles import StaticFiles
    mount = next(route for route in app.routes if getattr(route, "path", None) == "/assets")
    monkeypatch.setattr(mount, "app", StaticFiles(directory=tmp_path / "assets"))
    assert client.get("/assets/test.js").text == "/* synthetic */"
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/dashboard/deep").text == "<html>synthetic</html>"
    for path in ("/assets/missing.js", "/missing.js", "/docs", "/health/extra", "/%2e%2e/private"):
        assert client.get(path).status_code == 404
    response = login(client)
    headers = {"origin": ENV["APP_PUBLIC_ORIGIN"], "x-csrf-token": response.json()["csrf"]}
    assert client.get("/api/missing").status_code == 404
    assert client.get("/api/auth/login").status_code == 405
    assert client.post("/api/ai/analyze-transactions", headers=headers).status_code == 503
    assert app.state.gemini is None and app.state.chat_runtime.memory is None


def test_schema_failure_prevents_serving(settings, monkeypatch):
    engine = AsyncMock()
    monkeypatch.setattr("app.api.create_database_engine", lambda: engine)
    monkeypatch.setattr("app.api.check_schema_ready", AsyncMock(side_effect=RuntimeError("Schema unavailable")))
    with pytest.raises(RuntimeError, match="Schema unavailable"):
        with TestClient(app):
            pass
    engine.dispose.assert_awaited_once()


def test_credentials_not_logged(client, caplog):
    response = login(client)
    token = client.cookies.get(COOKIE)
    assert response.status_code == 200
    assert ENV["ADMIN_PASSWORD"] not in caplog.text
    assert token not in caplog.text
    assert ENV["DATABASE_URL"] not in caplog.text

def test_startup_checks_security_before_db(settings, monkeypatch):
    monkeypatch.delenv("ADMIN_SESSION_SECRET")
    engine = AsyncMock()
    monkeypatch.setattr("app.api.create_database_engine", engine)
    with pytest.raises(RuntimeError):
        with TestClient(app):
            pass
    engine.assert_not_called()
