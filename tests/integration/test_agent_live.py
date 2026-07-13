"""Live tests for the agent-native Houdini control layer."""

from __future__ import annotations

import hou
import pytest

pytestmark = pytest.mark.integration


class TestAgentAwareness:
    def test_observe_reports_scene_delta_and_runtime(self, call):
        first = call("agent.observe", include_screenshot=False)
        assert first["session"]["houdini_version"] == hou.applicationVersionString()
        assert first["watchers"]["installed"] is True

        call(
            "nodes.create_node",
            parent_path="/obj",
            node_type="geo",
            name="jarvis_observed",
        )
        second = call(
            "agent.observe",
            since_event_id=first["events"]["latest_event_id"],
            include_screenshot=False,
        )
        assert "/obj/jarvis_observed" in second["delta"]["created"]
        assert second["scene"]["node_count"] >= 1
        assert any(
            event["type"] == "houdini.node_changed"
            for event in second["events"]["events"]
        )

    def test_event_poll_tracks_node_changes(self, call):
        cursor = call("agent.poll_events")["latest_event_id"]
        call(
            "nodes.create_node",
            parent_path="/obj",
            node_type="geo",
            name="jarvis_event",
        )
        events = call("agent.poll_events", since_event_id=cursor)
        assert events["latest_event_id"] > cursor
        assert events["events"]

    def test_memory_roundtrip_and_first_save_migration(self, call, tmp_path):
        call(
            "agent.remember",
            key="live_test_crs",
            value={"epsg": 2154, "units": "metres"},
            tags=["test", "geospatial"],
        )
        recalled = call("agent.recall", key="live_test_crs")
        assert recalled["entries"]["live_test_crs"]["value"]["epsg"] == 2154
        source_memory = recalled["memory_file"]

        saved_hip = tmp_path / "memory-migration.hip"
        hou.hipFile.save(file_name=str(saved_hip))
        migrated = call("agent.recall", key="live_test_crs")
        assert migrated["entries"]["live_test_crs"]["value"]["epsg"] == 2154
        assert migrated["memory_file"] != source_memory
        assert migrated["memory_file"] == f"{saved_hip}.fxmcp-memory.json"
        tagged = call("agent.recall", tag="geospatial")
        assert "live_test_crs" in tagged["entries"]
        forgotten = call("agent.forget", key="live_test_crs")
        assert forgotten["removed"] is True

    def test_discovers_installed_box_operator(self, call):
        data = call(
            "agent.discover_capabilities",
            query="box",
            context="Sop",
            include_parameters=True,
        )
        assert data["results"]
        assert any("box" in item["type"].lower() for item in data["results"])
        assert any(item.get("parameters") for item in data["results"])


class TestAgentTransactions:
    def test_preview_is_always_rolled_back_and_released(self, call):
        receipt = call(
            "agent.execute_transaction",
            label="preview node creation",
            mode="preview",
            commands=[
                {
                    "command": "nodes.create_node",
                    "params": {
                        "parent_path": "/obj",
                        "node_type": "geo",
                        "name": "jarvis_preview",
                    },
                }
            ],
        )
        assert receipt["status"] == "preview_rolled_back"
        assert receipt["healthy"] is True
        assert "/obj/jarvis_preview" in receipt["delta"]["created"]
        assert "/obj/jarvis_preview" in receipt["delta"]["changed"]
        assert hou.node("/obj/jarvis_preview") is None
        assert call("agent.list_transactions")["count"] == 0

    def test_commit_can_be_explicitly_rolled_back(self, call):
        receipt = call(
            "agent.execute_transaction",
            label="committed node creation",
            mode="commit",
            commands=[
                {
                    "command": "nodes.create_node",
                    "params": {
                        "parent_path": "/obj",
                        "node_type": "geo",
                        "name": "jarvis_commit",
                    },
                }
            ],
        )
        transaction_id = receipt["transaction_id"]
        assert receipt["status"] == "committed"
        assert hou.node("/obj/jarvis_commit") is not None
        assert call("agent.list_transactions")["count"] == 1

        rolled_back = call(
            "agent.rollback_transaction", transaction_id=transaction_id
        )
        assert rolled_back["status"] == "rolled_back"
        assert hou.node("/obj/jarvis_commit") is None
        released = call(
            "agent.release_transaction", transaction_id=transaction_id
        )
        assert released["status"] == "released"
        assert call("agent.list_transactions")["count"] == 0

    def test_failing_commit_rolls_back_automatically(self, call):
        receipt = call(
            "agent.execute_transaction",
            label="automatic failure rollback",
            mode="commit",
            commands=[
                {
                    "command": "nodes.create_node",
                    "params": {
                        "parent_path": "/obj",
                        "node_type": "definitely_not_a_real_operator",
                        "name": "jarvis_invalid",
                    },
                }
            ],
        )
        assert receipt["status"] == "failed_rolled_back"
        assert receipt["healthy"] is False
        assert receipt["failure"]
        assert hou.node("/obj/jarvis_invalid") is None

    def test_parameter_only_change_has_event_evidence(self, call):
        geo = hou.node("/obj").createNode("geo", "jarvis_parameter")
        box = geo.createNode("box", "box1")
        original = box.parmTuple("size").eval()
        receipt = call(
            "agent.execute_transaction",
            label="parameter-only edit evidence",
            mode="commit",
            commands=[
                {
                    "command": "parameters.set_parameter",
                    "params": {
                        "node_path": box.path(),
                        "parm_name": "size",
                        "value": [7.0, 8.0, 9.0],
                    },
                }
            ],
        )
        transaction_id = receipt["transaction_id"]
        assert receipt["delta"]["created"] == []
        assert box.path() in receipt["delta"]["changed"]
        assert box.parmTuple("size").eval() == (7.0, 8.0, 9.0)

        call("agent.rollback_transaction", transaction_id=transaction_id)
        restored = hou.node("/obj/jarvis_parameter/box1")
        assert restored.parmTuple("size").eval() == original
        call("agent.release_transaction", transaction_id=transaction_id)
