"""Explicit localhost-only live HTTPS smoke checks; artifacts stay under .tools."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import time
import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / ".tools/lesson13-smoke"
OUT.mkdir(parents=True, exist_ok=True)
BASE = "https://localhost:8443"
COMPOSE = ["docker", "compose", "--env-file", "smoke/empty.env", "-f", "compose.render-smoke.yaml"]
checks = []


def docker(*args, input=None):
    return subprocess.run(["docker", *args], cwd=ROOT, input=input, capture_output=True,
                          text=True, encoding="utf-8", check=True).stdout


def client():
    return httpx.Client(base_url=BASE, verify=str(ROOT / ".tools/lesson13-caddy-root.crt"),
                        trust_env=False, timeout=25)


def login(http):
    response = http.post("/api/auth/login", headers={"origin": BASE, "x-csrf-token": "login"},
                         json={"username": "smoke-admin", "password": "synthetic-admin-password-only"})
    assert response.status_code == 200, f"login status {response.status_code}"
    return {"origin": BASE, "x-csrf-token": response.json()["csrf"]}


def record(label, condition):
    assert condition, label
    checks.append(label)


def stats():
    return json.loads(docker("stats", "--no-stream", "--format", "{{json .}}", "ai-saas-render-smoke-web-1"))


def main(mode):
    with client() as http:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if http.get("/health").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(.25)
        else:
            raise RuntimeError("Smoke HTTPS readiness deadline")
        if mode == "http":
            for method, path in [("GET", "/api/summary"), ("GET", "/api/transactions"),
                                 ("POST", "/api/transactions"), ("DELETE", "/api/transactions/1"),
                                 ("POST", "/api/ai/chat"), ("POST", "/api/ai/analyze-transactions"),
                                 ("GET", "/api/ai/actions"), ("POST", "/api/ai/actions/123/confirm"),
                                 ("POST", "/api/ai/actions/123/cancel")]:
                r = http.request(method, path, headers={"origin": BASE, "authorization": "Bearer synthetic-admin-password-only"})
                record("private " + method + " " + path, r.status_code == 401)
            for headers in ({"origin": "https://evil.invalid"}, {"origin": "null"},
                            {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"}):
                record("boundary " + str(headers), http.get("/health", headers=headers).status_code == 403)
            record("host boundary", http.get("/health", headers={"host": "evil.invalid", "x-forwarded-host": "localhost:8443"}).status_code in {400,403,421})
            headers = login(http)
            before = http.get('/api/summary').json()
            body = dict(type='expense',amount='1.00',category='Driver HTTPS',description='Synthetic driver HTTPS financial',date='2026-12-06')
            created = http.post('/api/transactions',headers=headers,json=body)
            record('HTTPS financial create',created.status_code==201)
            from decimal import Decimal
            record('HTTPS financial balance',Decimal(http.get('/api/summary').json()['balance'])==Decimal(before['balance'])-1)
            record('HTTPS financial delete',http.delete('/api/transactions/'+created.json()['id'],headers=headers).status_code==204)
            record('HTTPS financial restored',http.get('/api/summary').json()==before)
            seed = json.loads((ROOT / ".tools/lesson13-smoke-seed.json").read_text(encoding="utf-8-sig"))
            record("cannot delete foreign owner transaction", http.delete("/api/transactions/" + seed["foreign_id"], headers=headers).status_code == 404)
            for path in ("/api/transactions", "/api/ai/chat", "/api/ai/actions/123/confirm", "/api/ai/actions/123/cancel", "/api/auth/logout"):
                record("CSRF " + path, http.post(path, headers={"origin": BASE}).status_code == 403)
            record("missing origin", http.post("/api/auth/logout", headers={"x-csrf-token": headers["x-csrf-token"]}).status_code == 403)
            record("forwarded headers cannot alter authenticated owner", http.get("/api/summary", headers={"x-forwarded-for":"127.0.0.1", "x-forwarded-proto":"http", "x-forwarded-host":"evil.invalid"}).status_code == 200)
            record("health", http.get("/health").json() == {"status":"ok"})
            record("SPA deep route", "<html" in http.get("/dashboard/deep").text)
            record("API 404", http.get("/api/missing").status_code == 404)
            record("API 405", http.get("/api/auth/login").status_code == 405)
            for path in ("/assets/missing.js", "/missing.js", "/docs", "/%2e%2e/private"):
                record("no SPA " + path, http.get(path).status_code == 404)
            for path in ("/api/ai/chat", "/api/ai/analyze-transactions"):
                record("AI disabled " + path, http.post(path, headers=headers, json={"message":"synthetic"} if path.endswith("chat") else None).status_code in {422,503})
            token = http.cookies.get("__Host-admin")
            record("logout", http.post("/api/auth/logout", headers=headers).status_code == 200)
            record("replay revoked cookie", http.get("/api/summary", headers={"cookie":"__Host-admin="+token}).status_code == 401)
        elif mode == "expiry":
            login(http)
            token = http.cookies.get("__Host-admin")
            started = time.monotonic()
            while time.monotonic() - started < 62:
                time.sleep(min(20, 62 - (time.monotonic() - started)))
            record("server expiry with explicitly replayed cookie", http.get("/api/summary", headers={"cookie":"__Host-admin="+token}).status_code == 401)
            record("expired session status", http.get("/api/auth/session", headers={"cookie":"__Host-admin="+token}).json()["authenticated"] is False)
        elif mode == "resources":
            login(http)
            token = http.cookies.get("__Host-admin")
            samples = {"idle": stats()}
            samples["sequential_statuses"] = [http.get("/api/summary").status_code for _ in range(20)]
            samples["financial"] = stats()
            def request(index):
                return [http.get("/api/summary" if index % 2 else "/api/transactions", headers={"cookie":"__Host-admin="+token}).status_code for _ in range(30)]
            with ThreadPoolExecutor(max_workers=20) as pool:
                futures = [pool.submit(request, index) for index in range(20)]
                samples["parallel"] = stats()
                probe = "SELECT count(*) FROM pg_stat_activity WHERE datname='render_smoke' AND backend_type='client backend';"
                samples["parallel_database_connections_including_probe"] = int(docker("exec", "ai-saas-render-smoke-db-1", "psql", "-U", "smoke_admin", "-d", "render_smoke", "-Atc", probe).strip())
                samples["parallel_later"] = stats()
                statuses = [status for future in futures for status in future.result()]
            record("600 financial requests with 20 concurrent clients", statuses == [200] * 600)
            samples["process_memory"] = [line for line in docker("exec", "ai-saas-render-smoke-web-1", "cat", "/proc/1/status").splitlines() if line.startswith(("VmRSS:", "VmHWM:"))]
            probe = "SELECT count(*) FROM pg_stat_activity WHERE datname='render_smoke' AND backend_type='client backend';"
            samples["database_connections_including_probe"] = int(docker("exec", "ai-saas-render-smoke-db-1", "psql", "-U", "smoke_admin", "-d", "render_smoke", "-Atc", probe).strip())
            subprocess.run(COMPOSE + ["stop", "db"], cwd=ROOT, check=True, capture_output=True)
            try:
                record("DB outage gives financial 503", http.get("/api/summary").status_code == 503)
                record("health remains liveness during DB outage", http.get("/health").status_code == 200)
            finally:
                subprocess.run(COMPOSE + ["start", "db"], cwd=ROOT, check=True, capture_output=True)
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                if http.get("/api/summary").status_code == 200:
                    break
                time.sleep(.5)
            record("DB reconnect recovery", http.get("/api/summary").status_code == 200)
            samples["recovered"] = stats()
            (OUT / "resource-results.json").write_text(json.dumps(samples, indent=2), encoding="utf-8")
        elif mode == "rate":
            count = 0
            for _ in range(11):
                response = http.post("/api/auth/login", headers={"origin":BASE,"x-csrf-token":"login"}, json={"username":"wrong","password":"wrong"})
                if response.status_code == 429:
                    break
                record("uniform wrong credential response " + str(count), response.status_code == 401 and response.json() == {"detail":"Invalid credentials"})
                count += 1
            record("rate limited within 10 admitted attempts", response.status_code == 429 and count <= 10)
        else:
            raise ValueError("Unknown smoke mode")
        logs = docker("logs", "ai-saas-render-smoke-web-1")
        for forbidden in ("synthetic-admin-password-only", "synthetic-smoke-db-only", "synthetic-smoke-session-secret", "__Host-admin=", "Bearer ", "postgresql://", "Smoke baseline", "Smoke browser transaction"):
            record("logs omit " + forbidden.split(" ")[0], forbidden not in logs)
        (OUT / (mode + "-results.json")).write_text(json.dumps({"passed":len(checks),"checks":checks}, indent=2), encoding="utf-8")
        print("RENDER_SMOKE_OK", mode, len(checks), "checks")


if __name__ == "__main__":
    main(sys.argv[1])
