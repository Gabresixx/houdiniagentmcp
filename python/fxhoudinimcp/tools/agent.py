"""Agent-native tools: awareness, events, memory, transactions, and visual picking."""

from __future__ import annotations

import asyncio
import json
import time

from mcp.server.fastmcp import Context
from mcp.types import ImageContent, TextContent

from fxhoudinimcp.server import _get_bridge, mcp
from fxhoudinimcp.tools import result_with_image


@mcp.tool()
async def observe_houdini(
    ctx: Context,
    since_event_id: int = 0,
    include_screenshot: bool = False,
    screenshot_path: str | None = None,
    pane_name: str | None = None,
    max_events: int = 200,
    max_nodes: int = 5000,
) -> list[TextContent | ImageContent]:
    """Open the agent's eyes with one consolidated Houdini observation.

    Returns session identity, user attention, compact scene state, delta since
    the previous observation, new events, errors, project memory, active
    transactions, viewport metadata, and optionally an inline screenshot.
    Prefer this at the beginning of a Houdini task and after meaningful edits.
    """
    bridge = _get_bridge(ctx)
    params = {
        "since_event_id": since_event_id,
        "include_screenshot": include_screenshot,
        "max_events": max_events,
        "max_nodes": max_nodes,
    }
    if screenshot_path is not None:
        params["screenshot_path"] = screenshot_path
    if pane_name is not None:
        params["pane_name"] = pane_name
    result = await bridge.execute("agent.observe", params, timeout=120.0)
    return result_with_image(result)


@mcp.tool()
async def poll_houdini_events(
    ctx: Context,
    since_event_id: int = 0,
    limit: int = 200,
) -> dict:
    """Read incremental Houdini events without rescanning the whole scene."""
    bridge = _get_bridge(ctx)
    return await bridge.execute(
        "agent.poll_events", {"since_event_id": since_event_id, "limit": limit}
    )


@mcp.tool()
async def wait_for_houdini_event(
    ctx: Context,
    since_event_id: int = 0,
    event_types: list[str] | None = None,
    timeout_seconds: float = 30.0,
    poll_interval: float = 0.5,
) -> dict:
    """Wait outside Houdini's main thread until a relevant live event arrives.

    Use this after starting a non-blocking PDG cook, render, or user-guided
    interaction.  ``event_types`` accepts exact types or prefixes ending in
    ``*``.  The wait never blocks Houdini's UI thread.
    """
    bridge = _get_bridge(ctx)
    deadline = time.monotonic() + max(0.1, min(timeout_seconds, 300.0))
    cursor = since_event_id
    patterns = event_types or []

    def matches(event_type: str) -> bool:
        if not patterns:
            return True
        return any(
            event_type.startswith(pattern[:-1]) if pattern.endswith("*")
            else event_type == pattern
            for pattern in patterns
        )

    while time.monotonic() < deadline:
        result = await bridge.execute(
            "agent.poll_events", {"since_event_id": cursor, "limit": 500}
        )
        events = result.get("events", [])
        if events:
            cursor = result.get("latest_event_id", cursor)
            selected = [event for event in events if matches(event.get("type", ""))]
            if selected:
                return {
                    "matched": True,
                    "events": selected,
                    "latest_event_id": cursor,
                    "waited_seconds": round(
                        max(0.0, timeout_seconds - max(0.0, deadline - time.monotonic())), 3
                    ),
                }
        await asyncio.sleep(max(0.1, min(poll_interval, 5.0)))
    return {
        "matched": False,
        "events": [],
        "latest_event_id": cursor,
        "timeout_seconds": timeout_seconds,
    }


@mcp.tool()
async def remember_project_context(
    ctx: Context,
    key: str,
    value_json: str,
    tags: list[str] | None = None,
) -> dict:
    """Persist structured project memory beside the HIP file.

    Args:
        key: Stable memory key such as ``crs.canonical`` or ``decision.roofs``.
        value_json: Any valid JSON scalar, array, or object.
        tags: Optional searchable tags.
    """
    value = json.loads(value_json)
    bridge = _get_bridge(ctx)
    return await bridge.execute(
        "agent.remember", {"key": key, "value": value, "tags": tags or []}
    )


@mcp.tool()
async def recall_project_context(
    ctx: Context,
    key: str | None = None,
    tag: str | None = None,
) -> dict:
    """Recall persistent memory for the current HIP/project."""
    params: dict[str, str] = {}
    if key is not None:
        params["key"] = key
    if tag is not None:
        params["tag"] = tag
    bridge = _get_bridge(ctx)
    return await bridge.execute("agent.recall", params)


@mcp.tool()
async def forget_project_context(ctx: Context, key: str) -> dict:
    """Remove one persistent project-memory entry."""
    bridge = _get_bridge(ctx)
    return await bridge.execute("agent.forget", {"key": key})


@mcp.tool()
async def discover_houdini_capabilities(
    ctx: Context,
    query: str,
    context: str | None = None,
    limit: int = 30,
    include_parameters: bool = False,
) -> dict:
    """Discover matching built-in nodes, plugins, Labs tools, and project HDAs.

    This queries the running Houdini rather than relying on a fixed tool list,
    so newly installed capabilities become immediately discoverable.
    """
    params: dict = {
        "query": query,
        "limit": limit,
        "include_parameters": include_parameters,
    }
    if context is not None:
        params["context"] = context
    bridge = _get_bridge(ctx)
    return await bridge.execute("agent.discover_capabilities", params, timeout=120.0)


@mcp.tool()
async def execute_verified_transaction(
    ctx: Context,
    label: str,
    commands_json: str,
    mode: str = "preview",
    rollback_on_error: bool = True,
    verify_root: str = "/",
    allow_external_side_effects: bool = False,
    screenshot_path: str | None = None,
) -> list[TextContent | ImageContent]:
    """Preview or commit an atomic, verified batch of existing MCP commands.

    ``commands_json`` is a JSON array of objects shaped as
    ``{"command":"nodes.create_node","params":{...}}``.  Preview mode runs
    the real commands, measures the delta, captures optional visual evidence,
    and restores the checkpoint.  Commit mode keeps a rollback checkpoint and
    automatically restores it when a command or new node error fails QA.
    File-writing operations are denied unless explicitly enabled.
    """
    commands = json.loads(commands_json)
    if not isinstance(commands, list):
        raise ValueError("commands_json must decode to a JSON array")
    params = {
        "label": label,
        "commands": commands,
        "mode": mode,
        "rollback_on_error": rollback_on_error,
        "verify_root": verify_root,
        "allow_external_side_effects": allow_external_side_effects,
    }
    if screenshot_path is not None:
        params["screenshot_path"] = screenshot_path
    bridge = _get_bridge(ctx)
    result = await bridge.execute("agent.execute_transaction", params, timeout=180.0)
    return result_with_image(result)


@mcp.tool()
async def rollback_verified_transaction(ctx: Context, transaction_id: str) -> dict:
    """Restore the HIP checkpoint retained by a committed transaction."""
    bridge = _get_bridge(ctx)
    return await bridge.execute(
        "agent.rollback_transaction", {"transaction_id": transaction_id}, timeout=120.0
    )


@mcp.tool()
async def release_verified_transaction(ctx: Context, transaction_id: str) -> dict:
    """Accept a committed transaction and remove its rollback checkpoint."""
    bridge = _get_bridge(ctx)
    return await bridge.execute(
        "agent.release_transaction", {"transaction_id": transaction_id}
    )


@mcp.tool()
async def list_verified_transactions(ctx: Context) -> dict:
    """List preview, committed, rolled-back, and released transactions."""
    bridge = _get_bridge(ctx)
    return await bridge.execute("agent.list_transactions", {})


@mcp.tool()
async def inspect_viewport_pixel(
    ctx: Context,
    x: int,
    y: int,
    pane_name: str | None = None,
    y_from_top: bool = True,
    attribute_limit: int = 40,
) -> dict:
    """Identify the displayed geometry under a viewport pixel.

    Returns the SOP/object path, primitive and nearest point, world position,
    normal, UVW, and semantic point/primitive attributes.  Coordinates normally
    use image convention (origin at top-left).
    """
    params = {
        "x": x,
        "y": y,
        "y_from_top": y_from_top,
        "attribute_limit": attribute_limit,
    }
    if pane_name is not None:
        params["pane_name"] = pane_name
    bridge = _get_bridge(ctx)
    return await bridge.execute("agent.inspect_viewport_pixel", params)


@mcp.tool()
async def capture_houdini_diagnostics(
    ctx: Context,
    output_directory: str,
    basename: str = "houdini-diagnostic",
    modes: list[str] | None = None,
    pane_name: str | None = None,
    include_network: bool = True,
    network_path: str | None = None,
) -> list[TextContent | ImageContent]:
    """Capture shaded, wire, hidden-line, matcap, and network evidence.

    The user's original display mode is restored even if a capture fails. The
    most informative pass is returned inline; all pass paths remain available
    for later comparison and audit.
    """
    params = {
        "output_directory": output_directory,
        "basename": basename,
        "modes": modes,
        "include_network": include_network,
    }
    if pane_name is not None:
        params["pane_name"] = pane_name
    if network_path is not None:
        params["network_path"] = network_path
    bridge = _get_bridge(ctx)
    result = await bridge.execute("agent.capture_diagnostic_views", params, timeout=180.0)
    return result_with_image(result)
