"""The optional login: its state, logging in and out, and its settings."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from videoforge.server.auth import REQUIRED, SESSION_DAYS, Auth, AuthSettings, hash_password, headers_secure, is_local

router = APIRouter(prefix="/api/auth")

FAILED_LOGIN_DELAY = 1.0  # seconds a wrong password waits, so guessing is slow


def _auth(request: Request) -> Auth:
    return request.app.state.auth


def _set_session(request: Request, response: Response, auth: Auth) -> None:
    response.set_cookie(
        auth.cookie,
        auth.session(),
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=headers_secure(request.scope),
        path="/",
    )


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    """`required`: this browser must log in before it can use VideoForge."""
    return _status(request)


def _status(request: Request, *, just_logged_in: bool = False) -> dict[str, Any]:
    auth = _auth(request)
    logged_in = just_logged_in or auth.authenticated(request)
    allowed = logged_in or auth.allowed(request)
    s = auth.settings
    return {
        "enabled": auth.enabled,
        "required": not allowed,
        "logged_in": logged_in,
        "local": is_local(request),
        # what the Settings page shows; only to a browser that may use VideoForge
        "mode": s.required if s and allowed else None,
        "username": s.username if s and allowed else None,
        "listening_locally": request.app.state.settings.is_loopback,
    }


@router.post("/login")
async def login(request: Request, response: Response, body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
    auth = _auth(request)
    username, password = body.get("username"), body.get("password")
    if not auth.enabled:
        raise HTTPException(409, "No login is set")
    if not isinstance(username, str) or not isinstance(password, str):
        raise HTTPException(422, "username and password: expected text")
    if not await asyncio.to_thread(auth.check, username, password):
        await asyncio.sleep(FAILED_LOGIN_DELAY)
        raise HTTPException(401, "Wrong username or password")
    _set_session(request, response, auth)
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, Any]:
    response.delete_cookie(_auth(request).cookie, path="/")
    return {"ok": True}


@router.put("/settings")
async def save_settings(request: Request, response: Response, body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
    """`enabled` false removes the login. Otherwise `username`, `required` and (when first set, or to change it)
    `password`. This browser stays logged in."""
    auth = _auth(request)
    if not body.get("enabled"):
        auth.save(None)
        response.delete_cookie(auth.cookie, path="/")
        return _status(request)
    old = auth.settings
    username, password = body.get("username"), body.get("password")
    required = body.get("required", old.required if old else "local")
    if not isinstance(username, str) or not username.strip():
        raise HTTPException(422, "username: required")
    if required not in REQUIRED:
        raise HTTPException(422, f"required: one of {', '.join(REQUIRED)}")
    if password is not None and not isinstance(password, str):
        raise HTTPException(422, "password: expected text")
    if not password and auth.settings is None:
        raise HTTPException(422, "password: required")
    if password and len(password) < 6:
        raise HTTPException(422, "password: at least 6 characters")
    hashed = await asyncio.to_thread(hash_password, password) if password else old.password  # type: ignore[union-attr]
    auth.save(AuthSettings(username.strip(), hashed, required, old.secret if old else ""))
    _set_session(request, response, auth)
    return _status(request, just_logged_in=True)
