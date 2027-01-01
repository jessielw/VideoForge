"""Start at: the queue starts itself at a set time; one missed while the app was closed is dropped and reported."""

from __future__ import annotations

from contextlib import contextmanager
import time

from test_server import add, make_client, make_files, wait_for

from videoforge.server import queue as queue_mod
from videoforge.server.store import Store


def state(client) -> dict:
    return client.get("/api/queue").json()


def queued_job(client, tmp_path) -> str:
    make_files(tmp_path)
    (job,) = add(client, tmp_path)
    wait_for(client, job, "ready", "warn")  # inspected in the background: not runnable before
    assert client.post("/api/queue/enqueue", json={"ids": [job]}).json()["enqueued"] == [job]
    return job


def test_the_queue_starts_at_the_scheduled_time(tmp_path):
    with make_client(tmp_path) as client:
        job = queued_job(client, tmp_path)
        client.app.state.queue.schedule_tick = 0.02
        r = client.post("/api/queue/schedule", json={"at": time.time() + 0.3})
        assert r.status_code == 200 and r.json()["scheduled_start"]
        assert wait_for(client, job, "queued")  # not yet
        wait_for(client, job, "done")
        assert state(client)["scheduled_start"] is None


def test_a_schedule_can_be_taken_back(tmp_path):
    with make_client(tmp_path) as client:
        job = queued_job(client, tmp_path)
        client.app.state.queue.schedule_tick = 0.02
        client.post("/api/queue/schedule", json={"at": time.time() + 0.3})
        assert client.post("/api/queue/schedule", json={"at": None}).json()["scheduled_start"] is None
        time.sleep(0.5)
        assert client.get(f"/api/jobs/{job}").json()["status"] == "queued"


def test_starting_by_hand_clears_the_schedule(tmp_path):
    with make_client(tmp_path) as client:
        job = queued_job(client, tmp_path)
        client.post("/api/queue/schedule", json={"at": time.time() + 3600})
        assert client.post("/api/queue/start").json()["scheduled_start"] is None
        wait_for(client, job, "done")


def test_a_time_past_is_refused(tmp_path):
    with make_client(tmp_path) as client:
        assert client.post("/api/queue/schedule", json={"at": time.time() - 5}).status_code == 400
        assert client.post("/api/queue/schedule", json={"at": "soon"}).status_code == 400
        assert state(client)["scheduled_start"] is None


def test_a_schedule_survives_a_restart(tmp_path):
    at = time.time() + 3600
    with make_client(tmp_path) as client:
        client.post("/api/queue/schedule", json={"at": at})
    with make_client(tmp_path) as client:
        assert state(client)["scheduled_start"] == at


def test_a_schedule_missed_while_closed_is_dropped_and_reported(tmp_path):
    with make_client(tmp_path) as client:
        job = queued_job(client, tmp_path)
    store = Store(tmp_path / "data" / "videoforge.db")
    at = time.time() - 60
    store.set_global(queue_mod.SCHEDULE_SETTING, at)
    store.close()
    with make_client(tmp_path) as client:
        s = state(client)
        assert s["scheduled_start"] is None and s["missed_start"] == at and not s["running"]
        assert client.get(f"/api/jobs/{job}").json()["status"] == "queued"
        assert client.post("/api/queue/schedule/dismiss-missed").json()["missed_start"] is None
    with make_client(tmp_path) as client:  # dropped from the store too
        assert state(client)["missed_start"] is None


def test_a_start_found_too_late_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(queue_mod, "SCHEDULE_GRACE", 0.0)
    with make_client(tmp_path) as client:
        job = queued_job(client, tmp_path)
        q = client.app.state.queue
        q.schedule_tick = 0.02
        client.post("/api/queue/schedule", json={"at": time.time() + 0.1})
        time.sleep(0.4)
        s = state(client)
        assert s["scheduled_start"] is None and s["missed_start"] and not s["running"]
        assert client.get(f"/api/jobs/{job}").json()["status"] == "queued"


# --- Start when idle ---------------------------------------------------------------------------------


class Idle:
    """The computer's idle seconds, as the test sets them."""

    def __init__(self, seconds: float = 0.0):
        self.seconds = seconds

    def __call__(self) -> float:
        return self.seconds


@contextmanager
def idle_client(tmp_path, idle: Idle, run=None):
    with make_client(tmp_path, run=run) as client:
        q = client.app.state.queue
        q.services.idle_seconds, q.idle_supported, q.schedule_tick = idle, True, 0.02
        yield client


def until(check, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def test_idle_rule_is_checked(tmp_path):
    with make_client(tmp_path) as client:
        bad = [{"minutes": 0}, {"start_from": "01:00"}, {"start_from": "25:00", "until": "06:00"}, {"nope": 1}]
        for body in bad:
            assert client.post("/api/queue/idle-start", json=body).status_code == 400, body
        client.app.state.queue.idle_supported = False
        r = client.post("/api/queue/idle-start", json={"enabled": True})
        assert r.status_code == 400 and "can't be read" in r.json()["detail"]


def test_the_window_wraps_past_midnight():
    from datetime import time as t

    from videoforge.core.idle import IdleStart

    night = IdleStart(start_from="22:00", until="06:00")
    assert night.in_window(t(23, 0)) and night.in_window(t(5, 59)) and not night.in_window(t(6, 0))
    day = IdleStart(start_from="09:00", until="17:00")
    assert day.in_window(t(9, 0)) and not day.in_window(t(17, 0)) and not day.in_window(t(8, 59))
    assert IdleStart().in_window(t(12, 0))


def test_the_queue_starts_once_idle_long_enough(tmp_path):
    idle = Idle(30)
    with idle_client(tmp_path, idle) as client:
        job = queued_job(client, tmp_path)
        assert client.post("/api/queue/idle-start", json={"enabled": True, "minutes": 1}).status_code == 200
        time.sleep(0.2)
        assert client.get(f"/api/jobs/{job}").json()["status"] == "queued"  # 30 s isn't a minute
        idle.seconds = 61
        wait_for(client, job, "done")
        assert state(client)["idle_start"]["enabled"]  # a standing rule


def test_outside_the_window_nothing_starts(tmp_path, monkeypatch):
    from datetime import datetime

    now = datetime.now()
    later = f"{(now.hour + 2) % 24:02d}:00"
    idle = Idle(10_000)
    with idle_client(tmp_path, idle) as client:
        job = queued_job(client, tmp_path)
        rule = {"enabled": True, "minutes": 1, "start_from": later, "until": f"{(now.hour + 3) % 24:02d}:00"}
        assert client.post("/api/queue/idle-start", json=rule).status_code == 200
        time.sleep(0.3)
        assert client.get(f"/api/jobs/{job}").json()["status"] == "queued"


def test_an_idle_run_pauses_while_in_use_and_resumes_when_idle(tmp_path, monkeypatch):
    from test_server import FakeRun

    from videoforge.server import queue as qm

    monkeypatch.setattr(qm, "RESUME_IDLE", 120.0)
    idle = Idle(10_000)
    with idle_client(tmp_path, idle, run=FakeRun(block=True)) as client:
        queued_job(client, tmp_path)
        client.post("/api/queue/idle-start", json={"enabled": True, "minutes": 1})
        until(lambda: state(client)["running"])
        idle.seconds = 5  # someone's back
        until(lambda: state(client)["paused"] and state(client)["idle_paused"])
        idle.seconds = 200
        until(lambda: not state(client)["paused"])
        client.post("/api/queue/cancel")


def test_a_pause_by_hand_is_left_alone(tmp_path, monkeypatch):
    from test_server import FakeRun

    from videoforge.server import queue as qm

    monkeypatch.setattr(qm, "RESUME_IDLE", 120.0)
    idle = Idle(10_000)
    with idle_client(tmp_path, idle, run=FakeRun(block=True)) as client:
        queued_job(client, tmp_path)
        client.post("/api/queue/idle-start", json={"enabled": True, "minutes": 1})
        until(lambda: state(client)["running"])
        client.post("/api/queue/pause")
        time.sleep(0.2)
        assert state(client)["paused"] and not state(client)["idle_paused"]
        client.post("/api/queue/resume")
        idle.seconds = 5  # the user took the run over: no auto pause
        time.sleep(0.2)
        assert not state(client)["paused"]
        client.post("/api/queue/cancel")


def test_a_manual_start_is_not_paused_for_use(tmp_path):
    from test_server import FakeRun

    idle = Idle(5)
    with idle_client(tmp_path, idle, run=FakeRun(block=True)) as client:
        queued_job(client, tmp_path)
        client.post("/api/queue/idle-start", json={"enabled": True, "minutes": 1})
        client.post("/api/queue/start")
        time.sleep(0.2)
        assert state(client)["running"] and not state(client)["paused"]
        client.post("/api/queue/cancel")


def test_turning_pause_in_use_off_resumes(tmp_path):
    from test_server import FakeRun

    idle = Idle(10_000)
    with idle_client(tmp_path, idle, run=FakeRun(block=True)) as client:
        queued_job(client, tmp_path)
        client.post("/api/queue/idle-start", json={"enabled": True, "minutes": 1})
        until(lambda: state(client)["running"])
        idle.seconds = 5
        until(lambda: state(client)["idle_paused"])
        client.post("/api/queue/idle-start", json={"enabled": True, "minutes": 1, "pause_in_use": False})
        assert not state(client)["paused"]
        client.post("/api/queue/cancel")


def test_the_rule_survives_a_restart(tmp_path):
    with make_client(tmp_path) as client:
        client.app.state.queue.idle_supported = True
        rule = {"enabled": True, "minutes": 45, "start_from": "01:00", "until": "06:00", "pause_in_use": False}
        assert client.post("/api/queue/idle-start", json=rule).status_code == 200
    with make_client(tmp_path) as client:
        assert state(client)["idle_start"] == rule
