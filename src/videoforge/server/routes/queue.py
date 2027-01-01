"""Queue control: queue jobs, start the worker, stop after the current job, cancel it, pause and resume it,
change its tools' priority; the index lane, and a job's test encode in it."""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import ValidationError

from videoforge.core.execute.control import Priority
from videoforge.core.idle import IdleStart
from videoforge.core.pipeline import crfsearch, optimize
from videoforge.core.pipeline.sample import DEFAULT_PERCENT, MAX_BLOCKS, MIN_BLOCKS, QUICK, QUICK_BLOCKS
from videoforge.server.queue import JobQueue

router = APIRouter(prefix="/api/queue")


def queue_of(request: Request) -> JobQueue:
    return request.app.state.queue


@router.get("")
def state(request: Request) -> dict[str, Any]:
    return queue_of(request).queue_state()


@router.post("/reuse")
def reuse(request: Request, body: dict[str, Any] | None = Body(None)) -> dict[str, Any]:  # noqa: B008
    """What a start of the given jobs (as /start picks them) could reuse: the jobs with finished files, each
    with its offers (`id` "video" / "audio.N", label, file, size, seconds, finished, current, origin: the other
    job's folder a run links it from, or ""). A job whose question was answered when it was queued is left out."""
    q = queue_of(request)
    jobs = []
    for e in q.start_targets((body or {}).get("ids")):
        if q.reuse_answered(e):
            continue
        if offers := q.reuse_offers(e):
            jobs.append(
                {
                    "id": e.id,
                    "name": e.spec.name,
                    "label": e.spec.label,
                    "offers": [
                        {
                            "id": o.id,
                            "label": o.label,
                            "file": str(o.file),
                            "size": o.size,
                            "seconds": o.seconds,
                            "finished": o.finished,
                            "current": o.current,
                            "origin": o.origin,
                        }
                        for o in offers
                    ],
                }
            )
    return {"jobs": jobs}


@router.post("/start")
def start(request: Request, body: dict[str, Any] | None = Body(None)) -> dict[str, Any]:  # noqa: B008
    """Queue the given jobs (none given: run the queued ones) and start the worker. `reuse`
    ({job id: [offer ids]}, the answer to /reuse) says which finished files each job keeps; the others
    it was offered are made again. A job left out of it reuses what matches its settings, as always."""
    q = queue_of(request)
    if reuse := (body or {}).get("reuse"):
        q.choose_reuse(reuse)
    if (ids := (body or {}).get("ids")) is not None:
        q.enqueue(ids)
    q.start()
    return q.queue_state()


@router.post("/schedule")
def schedule(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Start the queue at `at` (epoch seconds) with whatever is queued then; `at` null takes it back.
    400 for a time already past, or with the queue running."""
    q = queue_of(request)
    at = body.get("at")
    if at is not None and (isinstance(at, bool) or not isinstance(at, int | float)):
        raise HTTPException(400, "at: epoch seconds, or null")
    try:
        q.schedule_start(None if at is None else float(at))
    except ValueError as ex:
        raise HTTPException(400, str(ex)) from ex
    return q.queue_state()


@router.post("/idle-start")
def idle_start(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """The Start when idle rule (core/idle.py IdleStart): 400 for a bad one, or turned on where this system's
    idle time can't be read (queue state's idle_supported)."""
    q = queue_of(request)
    try:
        q.set_idle_start(IdleStart.model_validate(body))
    except ValidationError as ex:
        raise HTTPException(400, "; ".join(e["msg"] for e in ex.errors())) from ex
    except ValueError as ex:
        raise HTTPException(400, str(ex)) from ex
    return q.queue_state()


@router.post("/schedule/dismiss-missed")
def dismiss_missed(request: Request) -> dict[str, Any]:
    """The user saw that a scheduled start was dropped (queue state's missed_start)."""
    q = queue_of(request)
    q.dismiss_missed_start()
    return q.queue_state()


@router.post("/enqueue")
def enqueue(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Queue the given jobs: the queue's state, plus the ids it queued (`enqueued`; `queued` is the count).
    `reuse` is the answer to /reuse, as for /start: a running queue can take the job as soon as it's queued."""
    q = queue_of(request)
    if reuse := body.get("reuse"):
        q.choose_reuse(reuse)
    enqueued = q.enqueue(body.get("ids"))
    return {**q.queue_state(), "enqueued": enqueued}


@router.post("/dequeue")
def dequeue(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    q = queue_of(request)
    q.dequeue(body.get("ids") or [])
    return q.queue_state()


@router.post("/stop")
def stop(request: Request) -> dict[str, Any]:
    q = queue_of(request)
    q.stop_after_current()
    return q.queue_state()


@router.post("/cancel")
def cancel(request: Request) -> dict[str, Any]:
    q = queue_of(request)
    q.stop_after_current(cancel=True)
    return q.queue_state()


@router.post("/cancel/{job_id}")
def cancel_job(request: Request, job_id: str) -> dict[str, Any]:
    q = queue_of(request)
    q.cancel_current(job_id)
    return q.queue_state()


@router.post("/take-back/{job_id}")
def take_back(request: Request, job_id: str) -> dict[str, Any]:
    """Take a running job back from its node: it's queued again, and another machine can run it. The node stops it at
    once, or when it's back. 409 when the job isn't running on a node."""
    q = queue_of(request)
    if not q.take_back(job_id):
        raise HTTPException(409, "The job isn't running on another machine")
    return q.queue_state()


@router.post("/pause")
def pause(request: Request) -> dict[str, Any]:
    """Suspend the running job's tools and the index lane's."""
    q = queue_of(request)
    q.pause()
    return q.queue_state()


@router.post("/resume")
def resume(request: Request) -> dict[str, Any]:
    q = queue_of(request)
    q.resume()
    return q.queue_state()


@router.post("/pause-after-pass1")
def pause_after_pass1(request: Request, body: dict[str, Any] | None = Body(None)) -> dict[str, Any]:  # noqa: B008
    """Stop the given jobs (default: the running one) once their video's pass 1 is done, or (`on` false) take
    that back. The job ends `paused`: close the app, and Run it later to go on with pass 2. Jobs that don't
    encode in 2 passes are left out; the ids set are `set`."""
    q = queue_of(request)
    body = body or {}
    done = q.pause_after_pass1(body.get("ids"), bool(body.get("on", True)))
    return {**q.queue_state(), "set": done}


@router.post("/priority")
def priority(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """`priority` (a Priority, or null for the Settings') for the running job's and the index lane's tools, for
    the rest of their run."""
    value = body.get("priority")
    if value is not None and value not in tuple(Priority):
        raise HTTPException(422, f"priority: one of {', '.join(Priority)}, or null")
    q = queue_of(request)
    q.set_priority(None if value is None else Priority(value))
    return q.queue_state()


@router.post("/index")
def index(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Index the given jobs one at a time (work folder, script, source index; nothing else): the queue's
    state, plus the ids taken (`taken`; jobs that are queued, running or reuse an encode are left out).
    `first`: ahead of the jobs waiting (the job open in the editor)."""
    q = queue_of(request)
    taken = q.index(body.get("ids") or [], first=bool(body.get("first")))
    return {**q.queue_state(), "taken": taken}


@router.post("/index/stop")
def stop_index(request: Request, body: dict[str, Any] | None = Body(None)) -> dict[str, Any]:  # noqa: B008
    """Take the given jobs (default: all) out of the index lane, cancelling the one being indexed."""
    q = queue_of(request)
    q.stop_indexing((body or {}).get("ids"))
    return q.queue_state()


@router.post("/sample")
def sample(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """A test encode of job `id`: `percent` (1, 2, 5 or 10) of its video, first in the index lane (Index stop
    cancels it). The queue's state, plus `taken` (false: the job reuses an encode, isn't probed yet, or is queued,
    running or being indexed)."""
    q = queue_of(request)
    try:
        taken = q.sample(str(body.get("id")), int(body.get("percent", DEFAULT_PERCENT)))
    except KeyError:
        raise HTTPException(404, f"No job {body.get('id')}") from None
    except (TypeError, ValueError) as ex:
        raise HTTPException(422, str(ex)) from None
    return {**q.queue_state(), "taken": taken}


def _goal(body: dict[str, Any]) -> crfsearch.Target:
    """`metric`, `target`, `also`, `scenes` and `verify` as a search's target; ValueError or TypeError when they can't be read."""
    metric, also = crfsearch.Metric(str(body.get("metric"))), body.get("also") or {}
    if not isinstance(also, dict):
        raise TypeError("also: minimums by metric")
    minimums = tuple((crfsearch.Metric(str(m)), float(v)) for m, v in also.items())
    scenes = int(body.get("scenes", QUICK_BLOCKS))
    if not MIN_BLOCKS <= scenes <= MAX_BLOCKS:
        raise ValueError(f"scenes: {MIN_BLOCKS} to {MAX_BLOCKS}")
    goal = crfsearch.Target(
        metric,
        float(body.get("target", "")),
        tuple(m for m in minimums if m[0] is not metric),
        blocks=scenes,
        verify=bool(body.get("verify", True)),
    )
    if not all(math.isfinite(value) for _, value in goal.minimums):
        raise ValueError("A target has to be a number")
    return goal


@router.post("/search")
def search(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """A CRF search of job `id` (core/pipeline/crfsearch.py): its test encode at `percent` (1, 2, 5 or 10; 0:
    Quick, a few scenes whatever the length) at several CRFs, for the highest whose `metric` (ssimulacra2,
    ssimulacra2_p5, xpsnr, cvvdp or cvvdp_worst) reaches `target`, and the metrics in `also` ({metric: minimum}) theirs, first in the index lane (Index stop cancels it). `scenes`: how many Quick takes (18); `verify`: check
    the CRF found on scenes the tries didn't see (true). The queue's state, plus `taken` as for /sample; 422 for a job
    that doesn't encode at a CRF, or a CVVDP one without a GPU for it."""
    q = queue_of(request)
    try:
        goal: crfsearch.Target | optimize.Goal = _goal(body)
        taken = q.sample(str(body.get("id")), int(body.get("percent", DEFAULT_PERCENT)), goal)
    except KeyError:
        raise HTTPException(404, f"No job {body.get('id')}") from None
    except (TypeError, ValueError) as ex:
        raise HTTPException(422, str(ex)) from None
    return {**q.queue_state(), "taken": taken}


@router.post("/optimize")
def optimize_settings(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """The settings optimizer of job `id` (core/pipeline/optimize.py): /search's body but for
    `percent`, 0 by default; then the encodes it may take (`budget`, 24), the percent a change has to save to be kept
    (`min_saving`, 1), how sure in percent the result has to be to save anything (`sure`, 0: don't ask), the tries at
    settings that nearly saved enough, together or again (`combos`, 0), the percent of the grain that may be lost (`grain`, 0: don't look), and the `settings` to try (names, as
    optimize.names; by default all but the psy ones and deblock).
    The queue's state, plus `taken` as for /sample; 422 as for /search, and for an encoder other than x264 and x265."""
    q = queue_of(request)
    try:
        names = body.get("settings")
        if names is not None and not isinstance(names, list):
            raise TypeError("settings: a list of names")
        goal = optimize.Goal(
            _goal(body),
            int(body.get("budget", optimize.BUDGET)),
            float(body.get("min_saving", 100 * optimize.MIN_GAIN)) / 100,
            None if names is None else tuple(map(str, names)),
            sure=float(body.get("sure", 0)) / 100,
            combos=int(body.get("combos", 0)),
            grain=float(body.get("grain", 0)) / 100,
        )
        taken = q.sample(str(body.get("id")), int(body.get("percent", QUICK)), goal)
    except KeyError:
        raise HTTPException(404, f"No job {body.get('id')}") from None
    except (TypeError, ValueError) as ex:
        raise HTTPException(422, str(ex)) from None
    return {**q.queue_state(), "taken": taken}
