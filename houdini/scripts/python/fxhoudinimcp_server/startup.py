"""Server startup and lifecycle management.

Handles starting/stopping the hwebserver and loading handler modules.
"""

from __future__ import annotations

# Built-in
import json
import os
import time
import urllib.parse
import urllib.request

from fxhoudinimcp_server import security

_server_started = False
_port = 8100
_recovery_callback_installed = False
_recovery_deadline = 0.0
_recovery_last_poll = 0.0


def _health_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/api"


def _health_body() -> bytes:
    return urllib.parse.urlencode(
        {
            "json": json.dumps(
                ["mcp.health", [], {"auth_token": security.load_or_create_token()}]
            )
        }
    ).encode("utf-8")


def _query_health(port: int, timeout: float = 0.5) -> dict | None:
    request = urllib.request.Request(
        _health_url(port),
        data=_health_body(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except Exception:
        return None

    try:
        data = json.loads(payload)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _wait_for_current_process_health(
    port: int,
    timeout_seconds: float = 3.0,
) -> dict | None:
    deadline = time.time() + max(0.0, timeout_seconds)
    current_pid = os.getpid()
    last_health = None
    while time.time() < deadline:
        health = _query_health(port)
        if health is not None:
            last_health = health
            if health.get("pid") == current_pid:
                return health
        time.sleep(0.1)
    return last_health


def _remove_recovery_callback() -> None:
    global _recovery_callback_installed
    if not _recovery_callback_installed:
        return
    try:
        import hou

        hou.ui.removeEventLoopCallback(_recover_when_server_ready)
    except Exception:
        pass
    _recovery_callback_installed = False


def _recover_when_server_ready() -> None:
    """Finish a GUI start delayed by a firewall or first-run modal."""
    global _server_started, _recovery_last_poll
    now = time.monotonic()
    if now - _recovery_last_poll < 0.5:
        return
    _recovery_last_poll = now
    health = _query_health(_port, timeout=0.2)
    if health is not None and health.get("pid") == os.getpid():
        _server_started = True
        _remove_recovery_callback()
        from fxhoudinimcp_server import agent_runtime

        agent_runtime.install_watchers()
        agent_runtime.record_event("agent.server_recovered", port=_port)
        print(f"[fxhoudinimcp] Server recovered and ready on port {_port}")
    elif now >= _recovery_deadline:
        _remove_recovery_callback()
        print(
            "[fxhoudinimcp] Server recovery timed out; use the MCP Server "
            "shelf button after resolving any blocking dialog"
        )


def _schedule_recovery(timeout_seconds: float = 120.0) -> bool:
    global _recovery_callback_installed, _recovery_deadline, _recovery_last_poll
    try:
        import hou

        if not hou.isUIAvailable():
            return False
        _recovery_deadline = time.monotonic() + timeout_seconds
        _recovery_last_poll = 0.0
        if not _recovery_callback_installed:
            hou.ui.addEventLoopCallback(_recover_when_server_ready)
            _recovery_callback_installed = True
        return True
    except Exception:
        return False


def start(port: int | None = None) -> None:
    """Start the FXHoudini-MCP server.

    Registers all command handlers and ensures hwebserver is running.

    Args:
        port: Port for hwebserver. Defaults to FXHOUDINIMCP_PORT env var or 8100.
    """
    global _server_started, _port

    if _server_started:
        print("[fxhoudinimcp] Server already running")
        return

    _port = port or int(os.environ.get("FXHOUDINIMCP_PORT", "8100"))
    security.load_or_create_token()

    # Import handlers to trigger registration via register_handler() calls
    # Start hwebserver if not already running. In Houdini 20.5+ it may already
    # be running for built-in features; in that case registering the functions
    # above is enough. Either way, prove the HTTP endpoint is reachable before
    # advertising readiness.
    import hwebserver

    # Import hwebserver_app to register the API functions
    from fxhoudinimcp_server import (
        handlers,  # noqa: F401
        hwebserver_app,  # noqa: F401
    )

    run_error = None
    try:
        hwebserver.run(_port, debug=False)
    except Exception as exc:
        run_error = exc

    health = _wait_for_current_process_health(_port)
    if health is None:
        _server_started = False
        if _schedule_recovery():
            print(
                "[fxhoudinimcp] hwebserver is starting; waiting for a blocking "
                "firewall or first-run dialog to be resolved"
            )
            return
        detail = f": {run_error}" if run_error is not None else ""
        raise RuntimeError(
            f"hwebserver did not answer mcp.health on port {_port}{detail}"
        )

    health_pid = health.get("pid")
    if health_pid != os.getpid():
        _server_started = False
        raise RuntimeError(
            f"hwebserver port {_port} is owned by another Houdini process "
            f"(pid {health_pid}), current pid {os.getpid()}"
        )

    _server_started = True
    _remove_recovery_callback()
    try:
        from fxhoudinimcp_server import agent_runtime

        agent_runtime.install_watchers()
    except Exception as exc:
        print(f"[fxhoudinimcp] Agent watchers could not start: {exc}")
    print(
        "[fxhoudinimcp] Server ready on port {} "
        "(Houdini {}, pid {})".format(
            _port,
            health.get("houdini_version", "unknown"),
            health.get("pid", "unknown"),
        )
    )


def stop() -> None:
    """Stop the FXHoudini-MCP server."""
    global _server_started
    if not _server_started:
        return

    # We cannot stop Houdini's shared hwebserver without breaking built-in
    # features.  hwebserver_app checks this state and rejects every MCP command,
    # making "stop" an effective authorization boundary.
    _server_started = False
    try:
        from fxhoudinimcp_server import agent_runtime

        agent_runtime.record_event("agent.server_stopped")
    except Exception:
        pass
    print("[fxhoudinimcp] Server stopped")


def is_running() -> bool:
    """Check if the server is currently running."""
    return _server_started


def get_port() -> int:
    """Get the port the server is running on."""
    return _port


def ensure_running() -> None:
    """Start the server if it's not already running."""
    global _server_started
    if _server_started:
        health = _wait_for_current_process_health(_port, timeout_seconds=0.5)
        if health is not None and health.get("pid") == os.getpid():
            return
        _server_started = False
    start()


def adopt_running_hwebserver(port: int | None = None) -> None:
    """Adopt Houdini's already-running web server after a development reload.

    Houdini's hwebserver is shared process infrastructure and cannot be safely
    restarted just to reload this plugin.  This path re-registers the current
    API functions, proves that the endpoint belongs to this Houdini process,
    and then enables command execution.  It is intentionally not an MCP tool;
    it only exists for local package upgrades and developer hot reloads.
    """
    global _server_started, _port

    _port = port or int(os.environ.get("FXHOUDINIMCP_PORT", "8100"))
    security.load_or_create_token()
    from fxhoudinimcp_server import (  # noqa: F401
        handlers,
        hwebserver_app,
    )

    health = _wait_for_current_process_health(_port)
    if health is None or health.get("pid") != os.getpid():
        _server_started = False
        raise RuntimeError(
            f"Cannot adopt hwebserver on port {_port}: endpoint is unavailable "
            "or belongs to another Houdini process"
        )
    _server_started = True
    from fxhoudinimcp_server import agent_runtime

    agent_runtime.install_watchers()
    agent_runtime.record_event("agent.server_hot_reloaded", port=_port)
