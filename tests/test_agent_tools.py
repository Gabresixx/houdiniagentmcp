"""Tests for agent-native MCP wrappers."""

from __future__ import annotations

import json

import pytest

from fxhoudinimcp.tools.agent import (
    discover_houdini_capabilities,
    execute_verified_transaction,
    poll_houdini_events,
    remember_project_context,
)


@pytest.mark.asyncio
async def test_remember_parses_json(mock_ctx, mock_bridge):
    await remember_project_context(
        mock_ctx,
        key="crs.canonical",
        value_json='{"epsg": 3949, "axis": "XZY"}',
        tags=["geospatial"],
    )
    mock_bridge.execute.assert_awaited_once_with(
        "agent.remember",
        {
            "key": "crs.canonical",
            "value": {"epsg": 3949, "axis": "XZY"},
            "tags": ["geospatial"],
        },
    )


@pytest.mark.asyncio
async def test_transaction_parses_command_batch(mock_ctx, mock_bridge):
    commands = [
        {
            "command": "nodes.create_node",
            "params": {"parent_path": "/obj", "node_type": "geo", "name": "pilot"},
        }
    ]
    await execute_verified_transaction(
        mock_ctx,
        label="pilot preview",
        commands_json=json.dumps(commands),
    )
    mock_bridge.execute.assert_awaited_once()
    command, params = mock_bridge.execute.await_args.args[:2]
    assert command == "agent.execute_transaction"
    assert params["commands"] == commands
    assert params["mode"] == "preview"


@pytest.mark.asyncio
async def test_poll_events_delegates(mock_ctx, mock_bridge):
    await poll_houdini_events(mock_ctx, since_event_id=41, limit=12)
    mock_bridge.execute.assert_awaited_once_with(
        "agent.poll_events", {"since_event_id": 41, "limit": 12}
    )


@pytest.mark.asyncio
async def test_capability_discovery_delegates(mock_ctx, mock_bridge):
    await discover_houdini_capabilities(
        mock_ctx, query="lidar", context="Sop", include_parameters=True
    )
    mock_bridge.execute.assert_awaited_once_with(
        "agent.discover_capabilities",
        {
            "query": "lidar",
            "limit": 30,
            "include_parameters": True,
            "context": "Sop",
        },
        timeout=120.0,
    )
