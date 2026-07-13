"""Authentication and locality checks for the in-Houdini HTTP endpoint."""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
from pathlib import Path
from typing import Any

_FALSY = {"0", "false", "off", "no"}


def auth_enabled() -> bool:
    return os.environ.get("FXHOUDINIMCP_AUTH", "1").strip().lower() not in _FALSY


def remote_enabled() -> bool:
    return os.environ.get("FXHOUDINIMCP_ALLOW_REMOTE", "0").strip().lower() not in _FALSY


def token_path() -> Path:
    configured = os.environ.get("FXHOUDINIMCP_TOKEN_FILE")
    if configured:
        return Path(os.path.expandvars(os.path.expanduser(configured)))
    return Path.home() / ".fxhoudinimcp" / "auth.token"


def load_or_create_token() -> str:
    if not auth_enabled():
        return ""
    explicit = os.environ.get("FXHOUDINIMCP_TOKEN")
    if explicit:
        return explicit.strip()
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        current = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        current = ""
    if current:
        return current
    token = secrets.token_urlsafe(48)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_text(encoding="utf-8").strip()
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    return token


def authorized(presented: str | None) -> bool:
    if not auth_enabled():
        return True
    expected = load_or_create_token()
    return bool(presented) and hmac.compare_digest(expected, str(presented))


def _remote_address(request: Any) -> str | None:
    """Best-effort extraction across Houdini hwebserver versions."""
    for name in ("remote_addr", "remoteAddress", "clientAddress", "client_address"):
        value = getattr(request, name, None)
        if callable(value):
            try:
                value = value()
            except Exception:
                value = None
        if isinstance(value, (tuple, list)) and value:
            value = value[0]
        if value:
            return str(value).split("%", 1)[0]
    environ = getattr(request, "environ", None)
    if isinstance(environ, dict) and environ.get("REMOTE_ADDR"):
        return str(environ["REMOTE_ADDR"])
    return None


def local_request_allowed(request: Any) -> bool:
    if remote_enabled():
        return True
    address = _remote_address(request)
    if address is None:
        # Some hwebserver releases expose no peer metadata. Authentication
        # remains mandatory, so compatibility is safer than rejecting all calls.
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return address.lower() == "localhost"
