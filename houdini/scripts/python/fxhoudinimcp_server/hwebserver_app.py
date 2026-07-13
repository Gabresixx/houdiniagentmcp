"""hwebserver endpoint registration for the FXHoudini-MCP plugin.

Registers API functions on Houdini's built-in HTTP server that the
external MCP server communicates with over HTTP.

Calling convention (JSON-encoded RPC):
    POST /api
    Body: json=["mcp.execute", [], {"command": "...", "params": {...}, "request_id": "..."}]

hwebserver auto-serialises the returned dict/list to JSON.
"""

from __future__ import annotations

# Built-in
import os

# Third-party
import hwebserver

# Internal
from fxhoudinimcp_server import dispatcher, security


def _denied(code: str, message: str) -> dict:
    return {"status": "error", "error": {"code": code, "message": message}}


@hwebserver.apiFunction(namespace="mcp")
def execute(request, command="", params=None, request_id="", auth_token=""):
    """Single entry point for all MCP tool calls.

    Args:
        request: hwebserver.Request (always first arg).
        command: Dotted command name (e.g. "scene.get_scene_info").
        params: Tool-specific parameters dict.
        request_id: Correlation ID echoed back in the response.
    """
    if not security.local_request_allowed(request):
        return _denied("REMOTE_FORBIDDEN", "Remote MCP access is disabled.")
    if not security.authorized(auth_token):
        return _denied("UNAUTHORIZED", "Invalid or missing MCP session token.")
    from fxhoudinimcp_server import startup
    if not startup.is_running():
        return _denied("SERVER_STOPPED", "The Houdini MCP endpoint is stopped.")
    if params is None:
        params = {}

    result = dispatcher.dispatch(command, params)
    result["request_id"] = request_id
    return result


@hwebserver.apiFunction(namespace="mcp")
def health(request, auth_token=""):
    """Health check endpoint. Returns Houdini version and session info."""
    if not security.local_request_allowed(request):
        return _denied("REMOTE_FORBIDDEN", "Remote MCP access is disabled.")
    if not security.authorized(auth_token):
        return _denied("UNAUTHORIZED", "Invalid or missing MCP session token.")
    import hou

    from fxhoudinimcp_server import startup

    return {
        "status": "ok" if startup.is_running() else "stopped",
        "houdini_version": hou.applicationVersionString(),
        "hip_file": hou.hipFile.name(),
        "pid": os.getpid(),
    }


@hwebserver.apiFunction(namespace="mcp")
def list_commands(request, auth_token=""):
    """List all registered command names for introspection."""
    if not security.local_request_allowed(request):
        return _denied("REMOTE_FORBIDDEN", "Remote MCP access is disabled.")
    if not security.authorized(auth_token):
        return _denied("UNAUTHORIZED", "Invalid or missing MCP session token.")
    return {"commands": dispatcher.list_commands()}
