"""Shared authentication helpers for the Houdini HTTP bridge.

The bridge is intentionally local-only, but localhost is not an authentication
boundary.  A per-user token prevents unrelated local processes (and accidental
LAN exposure) from invoking arbitrary ``hou``/Python operations.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

_FALSY = {"0", "false", "off", "no"}


def auth_enabled() -> bool:
    """Return whether bridge authentication is enabled (secure by default)."""
    return os.getenv("FXHOUDINIMCP_AUTH", "1").strip().lower() not in _FALSY


def token_path() -> Path:
    """Return the shared token file path used by Houdini and MCP processes."""
    configured = os.getenv("FXHOUDINIMCP_TOKEN_FILE")
    if configured:
        return Path(os.path.expandvars(os.path.expanduser(configured)))
    return Path.home() / ".fxhoudinimcp" / "auth.token"


def load_or_create_token() -> str:
    """Load the configured token, creating a strong per-user token if needed."""
    if not auth_enabled():
        return ""
    explicit = os.getenv("FXHOUDINIMCP_TOKEN")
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
