"""Start at: the queue starts itself at a set time; one missed while the app was closed is dropped and reported."""

from __future__ import annotations

import time

from test_server import add, make_client, make_files, wait_for

from videoforge.server import queue as queue_mod
from videoforge.server.store import Store


def state(client) -> dict:
    return client.get("/api/queue").json()


def queued_job(client, tmp_path) -> str:
    make_files(tmp_path)
    (job,) = add(client, tmp_path)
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
