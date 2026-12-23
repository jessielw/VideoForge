"""Nodes: setting them up (the page), and what the nodes themselves use, which takes a node's key and nothing else
(auth.py and boundary.py let these paths through to it): their connection, and the files of their runs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from starlette.requests import HTTPConnection

from videoforge.core.path_map import Access, Unreachable
from videoforge.node.protocol import CHUNK, dumps, loads
from videoforge.server.auth import Auth
from videoforge.server.nodes import Inbox, Link, Node, Nodes
from videoforge.server.remote import Conflict, finish_output, read_input, uploaded_size, write_output

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/nodes")
TRANSFERS = 2  # pieces read or written at once, all nodes together
_transfers = asyncio.Semaphore(TRANSFERS)


def nodes_of(request: HTTPConnection) -> Nodes:
    return request.app.state.nodes


def _known(request: Request, node_id: str) -> Node:
    node = nodes_of(request).find(node_id)
    if node is None:
        raise HTTPException(404, "No such machine")
    return node


# --- the page -----------------------------------------------------------------------------


def _state(request: Request) -> dict[str, Any]:
    return {"nodes": nodes_of(request).view(), "default": request.app.state.queue.default_node}


@router.get("")
def list_nodes(request: Request) -> dict[str, Any]:
    """Every machine in order, this one too (`local`), and where new jobs run (`default`: "" for any)."""
    return _state(request)


@router.get("/usage")
def usage(request: Request) -> dict[str, Any]:
    """How busy each connected machine is (usage.py): id -> its CPU, memory and temperature, None when not told yet."""
    return nodes_of(request).usage()


@router.post("")
def add_node(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{name, access}: a new node. `key` is in this answer only."""
    try:
        node, key = nodes_of(request).add(body.get("name"), Access(body.get("access", Access.SAME)))
    except ValueError as ex:
        raise HTTPException(422, str(ex)) from None
    request.app.state.queue.nodes_changed()
    return _state(request) | {"id": node.id, "key": key}


@router.put("/order")
def order_nodes(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{ids}: which machine takes a job first when several are free."""
    nodes_of(request).reorder([str(i) for i in body.get("ids") or []])
    return _state(request)


@router.put("/default")
def default_node(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{node}: where new jobs run, "" for any machine."""
    try:
        request.app.state.queue.set_default_node(str(body.get("node") or ""))
    except KeyError:
        raise HTTPException(404, "No such machine") from None
    return _state(request)


@router.patch("/{node_id}")
def update_node(request: Request, node_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    _known(request, node_id)
    try:
        nodes_of(request).update(node_id, body)
    except (ValueError, TypeError) as ex:
        raise HTTPException(422, str(ex)) from None
    request.app.state.queue.nodes_changed()
    return _state(request)


@router.delete("/{node_id}")
def remove_node(request: Request, node_id: str) -> dict[str, Any]:
    _known(request, node_id)
    try:
        nodes_of(request).remove(node_id)
    except ValueError as ex:
        raise HTTPException(409, str(ex)) from None
    request.app.state.queue.node_removed(node_id)
    return _state(request)


@router.post("/{node_id}/key")
def new_key(request: Request, node_id: str) -> dict[str, Any]:
    """Another key, in this answer only; the old one stops working."""
    _known(request, node_id)
    try:
        key = nodes_of(request).new_key(node_id)
    except ValueError as ex:
        raise HTTPException(422, str(ex)) from None
    return _state(request) | {"id": node_id, "key": key}


@router.post("/{node_id}/test")
def test_path(request: Request, node_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{path}: a folder here, looked at from the node. `node_path`, and `ok` when it's the same folder there and the
    node can write in it; else `error`."""
    node, nodes = _known(request, node_id), nodes_of(request)
    path = Path(str(body.get("path") or "").strip())
    if node.local or node.access is Access.TRANSFER:
        raise HTTPException(422, f"{node.name} doesn't use paths of this machine")
    if not path.is_absolute() or not path.is_dir():
        raise HTTPException(422, f"{path} isn't a folder on this machine")
    there = None
    try:
        there = nodes.path_map(node).to_node(path)
        seen = nodes.request(node_id, "look", path=there)
        ours = {p.name for _, p in zip(range(200), path.iterdir(), strict=False)}
    except (Unreachable, OSError) as ex:
        return {"ok": False, "node_path": there, "error": str(ex)}
    error = ""
    if not seen.get("folder"):
        error = "The node doesn't have this folder"
    elif ours and not ours & set(seen.get("names") or []):
        error = "The node has a folder there, but with other files in it"
    elif not seen.get("writable"):
        error = "The node can read this folder, but not write in it"
    return {"ok": not error, "node_path": there, "error": error}


# --- the nodes ------------------------------------------------------------------------------


def _bearer(conn: HTTPConnection) -> str:
    scheme, _, key = conn.headers.get("authorization", "").partition(" ")
    return key.strip() if scheme.lower() == "bearer" else ""


def _node(conn: HTTPConnection) -> Node | None:
    """The node calling, by its key. Wrong keys count like wrong passwords (auth.py); a right one works from an
    address that's locked out, since nobody guesses 256 random bits, and its jobs shouldn't fail for it."""
    auth: Auth = conn.app.state.auth
    node = nodes_of(conn).by_key(_bearer(conn))
    if node is None:
        auth.failed(conn)
        logger.warning("A node with a wrong key was refused (%s)", conn.client.host if conn.client else "?")
    return node


@router.websocket("/connect")
async def connect(ws: WebSocket) -> None:
    node = _node(ws)
    if node is None:
        await ws.close(1008, "Wrong key")  # before accept: the node gets HTTP 403
        return
    nodes = nodes_of(ws)
    await ws.accept()
    loop = asyncio.get_running_loop()
    out: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def put(message: dict[str, Any] | None) -> None:
        with contextlib.suppress(RuntimeError):  # the loop is closing
            loop.call_soon_threadsafe(out.put_nowait, message)

    async def send() -> None:
        while (message := await out.get()) is not None:
            await ws.send_text(dumps(message))
        await ws.close()

    link: Link | None = None
    sender = None
    try:
        hello = loads(await asyncio.wait_for(ws.receive_text(), 30))
        if hello["type"] != "hello":
            await ws.close(1002)
            return
        link = Link(put, lambda _reason: put(None), hello)
        if reason := await asyncio.to_thread(nodes.connect, node.id, link):
            logger.warning("Node %s was refused: %s", node.name, reason)
            await ws.send_text(dumps({"type": "refused", "reason": reason}))
            await ws.close()
            return
        sender = asyncio.create_task(send())
        while True:
            nodes.received(node.id, link, loads(await ws.receive_text()))
    except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError, TimeoutError):
        pass
    except (ValueError, KeyError, TypeError) as ex:
        logger.warning("Node %s sent something unexpected (%s): disconnected", node.name, ex)
        with contextlib.suppress(RuntimeError):
            await ws.close(1002)
    finally:
        if sender is not None:
            sender.cancel()
        if link is not None:
            # not awaited in a cancelled task: the shutdown waits for this handler
            await asyncio.shield(asyncio.to_thread(nodes.disconnected, node.id, link))


def _run(request: Request, run_id: str) -> Inbox:
    node = _node(request)
    if node is None:
        raise HTTPException(401, "Wrong key")
    box = nodes_of(request).inbox(run_id, node.id)
    if box is None:
        raise HTTPException(410, "The hub no longer has this run")
    if box.save is None:  # after a restart, until its job has been read again
        raise HTTPException(503, "The hub isn't ready for this run yet")
    return box


@router.get("/runs/{run_id}/inputs/{n}")
async def run_input(request: Request, run_id: str, n: int, offset: int = 0, length: int = CHUNK) -> Response:
    box = _run(request, run_id)
    if not 0 <= n < len(box.ref.inputs):
        raise HTTPException(404, "The run has no such input")
    if offset < 0 or not 1 <= length <= CHUNK:
        raise HTTPException(422, "Not a piece of a file")
    async with _transfers:
        try:
            data = await asyncio.to_thread(read_input, box.ref, n, offset, length)
        except Conflict as ex:
            raise HTTPException(409, str(ex)) from None
    return Response(data, media_type="application/octet-stream")


@router.get("/runs/{run_id}/output")
async def output_size(request: Request, run_id: str) -> dict[str, int]:
    """How much of the output is here already."""
    box = _run(request, run_id)
    return {"size": await asyncio.to_thread(uploaded_size, box)}


@router.put("/runs/{run_id}/output")
async def output_piece(request: Request, run_id: str, offset: int) -> dict[str, int]:
    box = _run(request, run_id)
    data = bytearray()
    async for piece in request.stream():
        data += piece
        if len(data) > CHUNK:
            raise HTTPException(413, "The piece is too large")
    if offset < 0 or not data:
        raise HTTPException(422, "Not a piece of a file")
    async with _transfers:
        try:
            return {"size": await asyncio.to_thread(write_output, box, offset, bytes(data))}
        except (Conflict, OSError) as ex:
            raise HTTPException(409, str(ex)) from None


@router.post("/runs/{run_id}/output/finish")
async def output_finish(request: Request, run_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    box = _run(request, run_id)
    rejected = body.get("rejected")
    try:
        return await asyncio.to_thread(
            finish_output, box, int(body["size"]), str(body["sha256"]), None if rejected is None else str(rejected)
        )
    except (Conflict, OSError) as ex:
        raise HTTPException(409, str(ex)) from None
    except (KeyError, ValueError, TypeError):
        raise HTTPException(422, "size and sha256 are needed") from None
