"""An optional login, kept light: one username and password, a signed session cookie, and (by default) no
login asked of local addresses, the way Sonarr and Radarr do it.

It keeps strangers out of a VideoForge that can be reached from outside the home network; it isn't meant
for the open web (plain HTTP sends the password as it is). The settings live in auth.json in the data
folder, outside the database, so a configuration backup never carries them; deleting that file while
VideoForge is closed turns the login off again.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path
import secrets
import time
from typing import Literal

from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

FILE = "auth.json"
Required = Literal["enabled", "local"]  # "local": no login asked of loopback and private-network addresses
REQUIRED: tuple[Required, ...] = ("enabled", "local")
ITERATIONS = 600_000  # PBKDF2-SHA256, as OWASP suggests
SESSION_DAYS = 30
OPEN_PATHS = frozenset({"/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout"})
# A proxy says who the browser is in one of these. VideoForge has no list of trusted proxies, so a request
# that came through one never counts as local: a proxy on this machine would otherwise let the internet in.
FORWARDED = ("forwarded", "x-forwarded-for", "x-real-ip")
# What counts as local, the arrs' list (Python's is_private also takes in documentation and other ranges)
LOCAL_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "::1/128",
        "fe80::/10",
        "fc00::/7",
    )
)


def hash_password(password: str, *, iterations: int | None = None) -> str:
    iterations = iterations or ITERATIONS
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt, digest = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    except ValueError:
        return False
    return hmac.compare_digest(got.hex(), digest)


def is_local(conn: HTTPConnection) -> bool:
    """Loopback or a private network (192.168.x, 10.x, 172.16-31.x, fd00::/8, link-local), and not via a proxy."""
    if any(name in conn.headers for name in FORWARDED):
        return False
    host = conn.client.host if conn.client else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in network for network in LOCAL_NETWORKS)


@dataclass(slots=True)
class AuthSettings:
    username: str
    password: str  # hash_password's result
    required: Required = "local"
    secret: str = ""  # signs session cookies; a new one logs every browser out

    def __post_init__(self) -> None:
        self.secret = self.secret or secrets.token_hex(32)
        if self.required not in REQUIRED:
            self.required = "enabled"  # a hand-edited value asks for the login rather than skipping it


class Auth:
    """The login's settings (None: no login) and its session cookies."""

    def __init__(self, data_dir: Path, port: int) -> None:
        self.path = data_dir / FILE
        self.cookie = f"videoforge_session_{port}"  # one per port: two VideoForges on one host don't clash
        self.settings = self._load()

    def _load(self) -> AuthSettings | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            settings = AuthSettings(**{k: data[k] for k in ("username", "password", "required", "secret") if k in data})
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as e:
            # Unreadable: refuse every login rather than open the door. Deleting the file turns it off.
            logger.error("Can't read %s (%s); delete it to turn the login off", self.path, e)
            return AuthSettings(username="", password="!", required="enabled")  # noqa: S106 (no hash matches "!")
        if not settings.username or not settings.password:
            return None
        return settings

    def save(self, settings: AuthSettings | None) -> None:
        if settings is None:
            self.path.unlink(missing_ok=True)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
            if os.name != "nt":
                tmp.chmod(0o600)
            tmp.replace(self.path)
        self.settings = settings

    @property
    def enabled(self) -> bool:
        return self.settings is not None

    def needs_login(self, conn: HTTPConnection) -> bool:
        if self.settings is None:
            return False
        return not (self.settings.required == "local" and is_local(conn))

    def authenticated(self, conn: HTTPConnection) -> bool:
        return self.settings is not None and self._valid(conn.cookies.get(self.cookie, ""))

    def allowed(self, conn: HTTPConnection) -> bool:
        return not self.needs_login(conn) or self.authenticated(conn)

    def check(self, username: str, password: str) -> bool:
        s = self.settings
        if s is None:
            return False
        name_ok = hmac.compare_digest(username.casefold().encode(), s.username.casefold().encode())
        return check_password(password, s.password) and name_ok

    def session(self) -> str:
        expires = int(time.time()) + SESSION_DAYS * 86400
        return f"{expires}.{self._sign(expires)}"

    def _sign(self, expires: int) -> str:
        s = self.settings
        if s is None:
            raise ValueError("no login is set")
        # The username and password hash are in it: changing either ends the other sessions.
        message = f"{expires}.{s.username}.{s.password}".encode()
        return hmac.new(bytes.fromhex(s.secret), message, hashlib.sha256).hexdigest()

    def _valid(self, value: str) -> bool:
        expires, _, signature = value.partition(".")
        try:
            when = int(expires)
            expected = self._sign(when)
        except ValueError:
            return False
        return when > time.time() and hmac.compare_digest(signature, expected)


class AuthGate:
    """Every /api route and the events WebSocket need a login when one is set and this browser needs it.
    The page itself (its HTML and assets) loads either way, to show the login form."""

    def __init__(self, app: ASGIApp, *, auth: Auth) -> None:
        self.app = app
        self.auth = auth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] not in {"http", "websocket"}
            or not self.auth.enabled
            or not path.startswith("/api/")
            or path in OPEN_PATHS
            or self.auth.allowed(HTTPConnection(scope))
        ):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": "Login required"})
        else:
            await JSONResponse({"detail": "Login required"}, status_code=401)(scope, receive, send)


def headers_secure(scope: Scope) -> bool:
    """Served over HTTPS (or by a proxy that says it terminated TLS): the cookie can be Secure."""
    if scope.get("scheme") in {"https", "wss"}:
        return True
    return Headers(scope=scope).get("x-forwarded-proto", "").lower() == "https"
