"""Offline allowlist for the isolated lesson-13 Neon project. No network code."""
from dataclasses import dataclass, field
import json
import re
import sys
from urllib.parse import parse_qsl, unquote, urlsplit

PROJECT_ID = "withered-glade-11873301"
HOST = "ep-frosty-dawn-bgjw627n.c-9.eu-central-1.aws.neon.tech"
DATABASE = "neondb"
ROLES = {"owner": "neondb_owner", "runtime": "render_app"}


class TargetError(ValueError):
    """Messages deliberately contain no input or connection details."""
    def __init__(self, code="NEON_URI_INVALID"):
        self.code = code if code in ERROR_CODES else "NEON_URI_INVALID"
        super().__init__(self.code)


ERROR_CODES = frozenset({"NEON_URI_INVALID", "NEON_INPUT_EMPTY", "NEON_INPUT_TOO_LONG",
    "NEON_INPUT_QUOTED", "NEON_INPUT_SNIPPET", "NEON_INPUT_WHITESPACE", "NEON_INPUT_ENCODING",
    "NEON_URI_SCHEME", "NEON_URI_HOST", "NEON_URI_PORT", "NEON_URI_DATABASE", "NEON_URI_ROLE",
    "NEON_URI_PASSWORD", "NEON_URI_QUERY", "NEON_URI_TLS", "NEON_URI_CHANNEL_BINDING"})


@dataclass(frozen=True, repr=False)
class Target:
    role: str
    password: str = field(repr=False)

    def __repr__(self):
        return "<ValidatedNeonDemoTarget credentials=REDACTED>"

    def libpq_parameters(self, ca_file):
        """For a future approved libpq client; never feed these to asyncpg.

        ca_file must be an explicitly verified public trust bundle. No connection
        is performed here. channel_binding=require must never be discarded.
        """
        if not ca_file:
            raise TargetError("Explicit trusted CA bundle required")
        return dict(host=HOST, port=5432, dbname=DATABASE, user=self.role,
                    password=self.password, sslmode="verify-full",
                    sslrootcert=str(ca_file), channel_binding="require",
                    connect_timeout=10, application_name="lesson13-neon-demo")


def validate(raw, role="owner"):
    try:
        if role not in ROLES or not isinstance(raw, str): raise TargetError()
        if not raw: raise TargetError("NEON_INPUT_EMPTY")
        if len(raw)>16384: raise TargetError("NEON_INPUT_TOO_LONG")
        if raw.lstrip().lower().startswith(("psql", "$", "database_url=", "pgpassword=")):
            raise TargetError("NEON_INPUT_SNIPPET")
        if raw[0] in "\"'" or raw[-1] in "\"'": raise TargetError("NEON_INPUT_QUOTED")
        if any(ord(c)<33 or ord(c)==127 or c.isspace() for c in raw): raise TargetError("NEON_INPUT_WHITESPACE")
        if re.search(r"%(?![0-9a-fA-F]{2})", raw): raise TargetError("NEON_INPUT_ENCODING")
        url = urlsplit(raw)
        if url.scheme not in {"postgresql", "postgres"}: raise TargetError("NEON_URI_SCHEME")
        if url.hostname != HOST: raise TargetError("NEON_URI_HOST")
        try: port=url.port
        except ValueError: raise TargetError("NEON_URI_PORT") from None
        if port not in {None,5432}: raise TargetError("NEON_URI_PORT")
        if url.path != "/"+DATABASE: raise TargetError("NEON_URI_DATABASE")
        if unquote(url.username or "",errors="strict") != ROLES[role]: raise TargetError("NEON_URI_ROLE")
        if url.fragment: raise TargetError("NEON_URI_QUERY")
        password = unquote(url.password or "", errors="strict")
        if not password or any(ord(c) < 32 or ord(c) == 127 for c in password):
            raise TargetError("NEON_URI_PASSWORD")
        try: pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
        except ValueError: raise TargetError("NEON_URI_QUERY") from None
        query = dict(pairs)
        if len(pairs)!=len(query) or set(query)!={"sslmode","channel_binding"}: raise TargetError("NEON_URI_QUERY")
        if query['sslmode'] not in {'require','verify-full'}: raise TargetError("NEON_URI_TLS")
        if query['channel_binding']!='require': raise TargetError("NEON_URI_CHANNEL_BINDING")
        return Target(ROLES[role], password)
    except TargetError:
        raise
    except (ValueError, TypeError, UnicodeError):
        raise TargetError() from None


def main():
    # stdin is intentionally the only credential channel. No env/.env/argv DSN.
    try:
        if sys.argv[1:] not in (["owner"], ["runtime"]):
            raise TargetError("Explicit credential role required")
        raw = sys.stdin.buffer.read(16385).decode("utf-8")
        target = validate(raw, sys.argv[1])
        print(json.dumps({"validated_offline": True, "project_id": PROJECT_ID,
                          "database": DATABASE, "role": target.role,
                          "cloud_connection_attempted": False,
                          "asyncpg_channel_binding_compatible": False}))
        return 0
    except Exception as error:
        code=error.code if isinstance(error,TargetError) else "NEON_URI_INVALID"
        print(json.dumps({"error_code":code}),file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
