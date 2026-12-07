"""Production adapter: shared routes/lifespan, authenticated API and SPA."""
if __name__ == "__main__":
    # Fixed text only; visible before third-party imports and logging setup.
    print("startup_imports_begin", flush=True)

import asyncio
import hmac
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from app.api import app as local_app, lifespan, local_access, safe_validation_error
from fastapi.exceptions import RequestValidationError
from app.production import COOKIE, Settings, require_session

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.router.routes.extend(route for route in local_app.router.routes if getattr(route, "path", None) != "/api/auth/session")
app.middleware("http")(local_access)
app.add_exception_handler(RequestValidationError, safe_validation_error)
app.state.production = True
DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


async def production_access(request, call_next):
    settings = request.app.state.production_settings
    try:
        hosts = request.headers.getlist("host")
        origins = request.headers.getlist("origin")
        if (len(hosts) != 1 or hosts[0] not in settings.hosts
                or (origins and origins != [settings.origin])
                or request.headers.get("sec-fetch-site") not in (None, "none", "same-origin")
                or (request.method not in {"GET", "HEAD", "OPTIONS"} and origins != [settings.origin])):
            raise HTTPException(403, "Invalid request")
        if request.url.path == "/api" or request.url.path.startswith("/api/"):
            if request.url.path not in {"/api/auth/session", "/api/auth/login"}:
                await require_session(request)
        response = await call_next(request)
    except HTTPException as error:
        response = JSONResponse({"detail": error.detail}, error.status_code, headers=error.headers)
    except Exception:
        logging.getLogger(__name__).error("production_request_failed")
        response = JSONResponse({"detail": "Service unavailable"}, 503)
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY"})
    return response


@app.get("/health")
async def health():
    # Lifespan schema readiness must complete before HTTP serving begins.
    return {"status": "ok"}


@app.get("/api/auth/session")
async def session(request: Request):
    entry = request.app.state.sessions.lookup(request.cookies.get(COOKIE))
    return {"mode": "production", "authenticated": entry is not None,
            "csrf": entry[1] if entry else None}


@app.post("/api/auth/login")
async def login(request: Request):
    # Exact Origin plus custom header protects login CSRF; no CORS is enabled.
    if request.headers.get("x-csrf-token") != "login":
        raise HTTPException(403, "Invalid request")
    sessions = request.app.state.sessions
    sessions.admission()
    body = bytearray()
    async with asyncio.timeout(5):
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 8192:
                raise HTTPException(413, "Request too large")
    import json
    try:
        data = json.loads(body)
        username, password = data["username"], data["password"]
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise HTTPException(401, "Invalid credentials") from None
    settings = request.app.state.production_settings
    valid_user = hmac.compare_digest(username.encode(), settings.username.encode())
    valid_password = hmac.compare_digest(password.encode(), settings.password.encode())
    if not (valid_user and valid_password):
        raise HTTPException(401, "Invalid credentials")
    sessions.revoke(request.cookies.get(COOKIE))
    token, csrf = sessions.create()
    response = JSONResponse({"authenticated": True, "csrf": csrf})
    response.set_cookie(COOKIE, token, max_age=settings.session_ttl, secure=True, httponly=True,
                        samesite="strict", path="/")
    return response


@app.post("/api/auth/logout")
async def logout(request: Request):
    await require_session(request)
    request.app.state.sessions.revoke(request.cookies.get(COOKIE))
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


app.mount("/assets", StaticFiles(directory=DIST / "assets", check_dir=False), name="assets")


@app.api_route("/{path:path}", methods=["GET", "HEAD"])
async def spa(path: str, request: Request):
    from starlette.routing import Match
    for route in app.routes:
        if route is not request.scope.get("route") and route.matches(request.scope)[0] == Match.PARTIAL:
            raise HTTPException(405, "Method not allowed", headers={"Allow": ", ".join(sorted(route.methods))})
    # Reserve service namespaces and all file-like URLs. Missing files stay 404.
    if (path.split("/")[0] in {"api", "health", "assets", "docs", "redoc", "openapi.json"}
            or any(part in {".", ".."} or "." in part for part in path.split("/"))
            or "\\" in path or not (DIST / "index.html").is_file()):
        raise HTTPException(404, "Not found")
    return FileResponse(DIST / "index.html")


@app.exception_handler(StarletteHTTPException)
async def http_error(request, error):
    # A catch-all GET route must never turn API method errors into HTML.
    return JSONResponse({"detail": error.detail}, error.status_code, headers=error.headers)


if __name__ == "__main__":
    print("startup_imports_complete", flush=True)
    import uvicorn
    import sys
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    print("startup_settings_begin", flush=True)
    settings = Settings.load()
    print("startup_settings_complete", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=settings.port, workers=1,
                proxy_headers=False, access_log=False)
