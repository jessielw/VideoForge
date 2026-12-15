import json
from types import SimpleNamespace

from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from videoforge.server import auth as auth_mod
from videoforge.server.auth import Auth, AuthGate, AuthSettings, check_password, hash_password
from videoforge.server.routes import auth as auth_routes

INTERNET = ("203.0.113.7", 50000)
LAN = ("192.168.1.20", 50000)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(auth_mod, "ITERATIONS", 1000)
    monkeypatch.setattr(auth_routes, "FAILED_LOGIN_DELAY", 0)


def make_app(tmp_path, *, loopback=False):
    auth = Auth(tmp_path, 8765)
    app = FastAPI()
    app.add_middleware(AuthGate, auth=auth)
    app.state.auth = auth
    app.state.settings = SimpleNamespace(is_loopback=loopback)
    app.include_router(auth_routes.router)

    @app.get("/api/queue")
    def queue():
        return {"ok": True}

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/page")
    def page():
        return {"page": True}

    @app.websocket("/api/events")
    async def events(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"type": "hello"})

    return app


def client(app, address=INTERNET):
    return TestClient(app, base_url="http://127.0.0.1:8765", client=address)


def enable(app, required="enabled", address=INTERNET):
    with client(app, address) as c:
        r = c.put(
            "/api/auth/settings", json={"enabled": True, "username": "Me", "password": "hunter22", "required": required}
        )
        assert r.status_code == 200, r.text
        assert r.json()["logged_in"] and not r.json()["required"]
        return dict(c.cookies)


def test_password_hash_round_trip():
    stored = hash_password("secret")
    assert check_password("secret", stored)
    assert not check_password("Secret", stored)
    assert not check_password("secret", "garbage")


def test_no_login_set_leaves_everything_open(tmp_path):
    with client(make_app(tmp_path)) as c:
        assert c.get("/api/queue").status_code == 200
        assert c.get("/api/auth/status").json()["enabled"] is False


def test_login_needed_from_outside_then_works(tmp_path):
    app = make_app(tmp_path)
    enable(app)
    with client(app) as c:
        assert c.get("/api/queue").status_code == 401
        assert c.get("/api/health").status_code == 200  # the tray and a second start look for a running one here
        assert c.get("/page").status_code == 200  # the page loads, to show the login form
        status = c.get("/api/auth/status").json()
        assert status["required"] and status["username"] is None
        with pytest.raises(WebSocketDisconnect) as ex, c.websocket_connect("/api/events"):
            pass
        assert ex.value.code == 1008
        assert c.post("/api/auth/login", json={"username": "me", "password": "wrong!!"}).status_code == 401
        assert c.post("/api/auth/login", json={"username": "me", "password": "hunter22"}).status_code == 200
        assert c.get("/api/queue").status_code == 200
        cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items())  # its jar isn't sent to ws:// URLs
        with c.websocket_connect("/api/events", headers={"Cookie": cookie}) as ws:
            assert ws.receive_json()["type"] == "hello"
        assert c.get("/api/auth/status").json()["username"] == "Me"
        c.post("/api/auth/logout")
        assert c.get("/api/queue").status_code == 401


def test_local_addresses_skip_the_login_like_the_arrs(tmp_path):
    app = make_app(tmp_path)
    enable(app, required="local")
    for address in (LAN, ("127.0.0.1", 1), ("::1", 1), ("fd00::5", 1), ("::ffff:10.0.0.4", 1)):
        with client(app, address) as c:
            assert c.get("/api/queue").status_code == 200, address
    with client(app, INTERNET) as c:
        assert c.get("/api/queue").status_code == 401
    # a reverse proxy on this machine: its address is local, the browser behind it may not be
    with client(app, ("127.0.0.1", 1)) as c:
        assert c.get("/api/queue", headers={"X-Forwarded-For": "203.0.113.7"}).status_code == 401


def test_enabled_asks_even_on_the_lan(tmp_path):
    app = make_app(tmp_path)
    enable(app, required="enabled")
    with client(app, LAN) as c:
        assert c.get("/api/queue").status_code == 401


def test_new_password_ends_other_sessions_and_keeps_this_one(tmp_path):
    app = make_app(tmp_path)
    cookies = enable(app)
    with client(app) as other:
        other.cookies.update(cookies)
        assert other.get("/api/queue").status_code == 200
        with client(app) as me:
            me.cookies.update(cookies)
            r = me.put("/api/auth/settings", json={"enabled": True, "username": "Me", "password": "another1"})
            assert r.status_code == 200
            assert me.get("/api/queue").status_code == 200
        assert other.get("/api/queue").status_code == 401


def test_settings_persist_and_turning_off_removes_the_file(tmp_path):
    app = make_app(tmp_path)
    cookies = enable(app)
    assert (tmp_path / "auth.json").is_file()
    assert Auth(tmp_path, 8765).settings.username == "Me"
    with client(app) as c:
        c.cookies.update(cookies)
        # keeping the password: leave it out
        assert c.put("/api/auth/settings", json={"enabled": True, "username": "You"}).status_code == 200
        assert c.put("/api/auth/settings", json={"enabled": False}).json()["enabled"] is False
    assert not (tmp_path / "auth.json").exists()


def test_settings_need_a_login_and_a_password(tmp_path):
    app = make_app(tmp_path)
    with client(app) as c:
        r = c.put("/api/auth/settings", json={"enabled": True, "username": "Me"})
        assert r.status_code == 422
        r = c.put("/api/auth/settings", json={"enabled": True, "username": "Me", "password": "short"})
        assert r.status_code == 422
    enable(app)
    with client(app) as c:
        assert c.put("/api/auth/settings", json={"enabled": False}).status_code == 401


def test_unreadable_file_refuses_logins(tmp_path):
    (tmp_path / "auth.json").write_text("{not json", encoding="utf-8")
    app = make_app(tmp_path)
    with client(app, LAN) as c:
        assert c.get("/api/queue").status_code == 401
        assert c.post("/api/auth/login", json={"username": "", "password": ""}).status_code == 401


def test_hand_edited_mode_falls_back_to_enabled():
    assert AuthSettings("a", "b", required="nonsense").required == "enabled"  # type: ignore[arg-type]


def key_app(tmp_path):
    app = make_app(tmp_path)

    @app.post("/api/queue/start")
    def start():
        return {"started": True}

    @app.post("/api/queue/enqueue")
    def enqueue():
        return {"ok": True}

    @app.get("/api/jobs")
    def jobs():
        return []

    return app


def test_api_key_reaches_only_the_queue_controls(tmp_path):
    app = key_app(tmp_path)
    cookies = enable(app)
    with client(app) as c:
        c.cookies.update(cookies)
        key = c.get("/api/auth/status").json()["api_key"]
    assert key
    with client(app) as remote:  # a Stream Deck, Home Assistant: no cookie
        assert remote.post("/api/queue/start", headers={"X-Api-Key": key}).status_code == 200
        assert remote.post(f"/api/queue/start?apikey={key}").status_code == 200  # a webhook URL
        assert remote.get("/api/queue", headers={"X-Api-Key": key}).status_code == 200
        assert remote.post("/api/queue/start", headers={"X-Api-Key": "wrong"}).status_code == 401
        assert remote.post("/api/queue/start").status_code == 401
        # anything else stays behind the login
        assert remote.post("/api/queue/enqueue", headers={"X-Api-Key": key}).status_code == 401
        assert remote.get("/api/jobs", headers={"X-Api-Key": key}).status_code == 401
        assert remote.get("/api/queue/start", headers={"X-Api-Key": key}).status_code in {401, 405}
        assert remote.get("/api/auth/status", headers={"X-Api-Key": key}).json()["api_key"] is None


def test_new_api_key_replaces_the_old_and_survives_a_password_change(tmp_path):
    app = key_app(tmp_path)
    cookies = enable(app)
    with client(app) as c:
        c.cookies.update(cookies)
        old = c.get("/api/auth/status").json()["api_key"]
        c.put("/api/auth/settings", json={"enabled": True, "username": "Me", "password": "another1"})
        assert c.get("/api/auth/status").json()["api_key"] == old
        new = c.post("/api/auth/api-key").json()["api_key"]
    assert new and new != old
    with client(app) as remote:
        assert remote.post("/api/queue/start", headers={"X-Api-Key": old}).status_code == 401
        assert remote.post("/api/queue/start", headers={"X-Api-Key": new}).status_code == 200


def test_tailscale_addresses_count_as_local_only_when_trusted(tmp_path):
    app = make_app(tmp_path)
    cookies = enable(app, required="local")
    tailscale = ("100.101.102.103", 1)
    with client(app, tailscale) as c:
        assert c.get("/api/queue").status_code == 401
    with client(app) as c:
        c.cookies.update(cookies)
        assert c.put("/api/auth/settings", json={"enabled": True, "username": "Me", "trust_cgnat": True}).json()[
            "trust_cgnat"
        ]
    with client(app, tailscale) as c:
        assert c.get("/api/queue").status_code == 200
    assert Auth(tmp_path, 8765).settings.trust_cgnat is True


def test_wrong_passwords_lock_the_address_out_for_a_while(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    enable(app)
    now = [1000.0]
    monkeypatch.setattr(auth_mod.time, "monotonic", lambda: now[0])
    wrong = {"username": "me", "password": "nope-nope"}
    right = {"username": "me", "password": "hunter22"}
    with client(app) as c:
        for _ in range(auth_mod.MAX_FAILURES):
            assert c.post("/api/auth/login", json=wrong).status_code == 401
        r = c.post("/api/auth/login", json=right)
        assert r.status_code == 429 and "15 minutes" in r.json()["detail"]
    with client(app, LAN) as other:  # another address isn't held up
        assert other.post("/api/auth/login", json=right).status_code == 200
    now[0] += auth_mod.FAILURE_WINDOW + 1
    with client(app) as c:
        assert c.post("/api/auth/login", json=right).status_code == 200


def test_a_file_without_an_api_key_gets_one_that_lasts(tmp_path):
    old = {"username": "Me", "password": hash_password("hunter22"), "required": "local"}
    (tmp_path / "auth.json").write_text(json.dumps(old), encoding="utf-8")
    key = Auth(tmp_path, 8765).settings.api_key
    assert key and Auth(tmp_path, 8765).settings.api_key == key
