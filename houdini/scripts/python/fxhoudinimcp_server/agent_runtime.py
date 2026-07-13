"""Persistent agent awareness for a live Houdini session.

This module is intentionally independent from MCP schemas.  It owns the event
journal, compact scene snapshots, project memory, transaction checkpoints, and
an append-only audit trail used by the higher-level agent tools.
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import hou

_EVENT_LIMIT = 4000
_WATCHER_LIMIT = 10000
_events: collections.deque[dict[str, Any]] = collections.deque(maxlen=_EVENT_LIMIT)
_event_lock = threading.Lock()
_event_sequence = 0
_watched_nodes: dict[str, hou.Node] = {}
_watchers_installed = False
_ui_callback_installed = False
_last_ui_poll = 0.0
_last_ui_state: dict[str, Any] = {}
_last_snapshot: dict[str, Any] | None = None
_transactions: dict[str, dict[str, Any]] = {}
_last_memory_path: Path | None = None


def _json_safe(value: Any, depth: int = 0) -> Any:
    if depth > 5:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item, depth + 1) for item in list(value)[:200]]
    if isinstance(value, dict):
        return {
            str(key): _json_safe(item, depth + 1)
            for key, item in list(value.items())[:200]
        }
    with contextlib.suppress(Exception):
        if hasattr(value, "path"):
            return value.path()
        if hasattr(value, "name"):
            return value.name()
    return str(value)


def record_event(event_type: str, **data: Any) -> dict[str, Any]:
    global _event_sequence
    with _event_lock:
        _event_sequence += 1
        event = {
            "id": _event_sequence,
            "time": time.time(),
            "type": event_type,
            "data": _json_safe(data),
        }
        _events.append(event)
    return event


def events_since(since_id: int = 0, limit: int = 200) -> dict[str, Any]:
    limit = max(1, min(int(limit), 1000))
    with _event_lock:
        matching = [event for event in _events if event["id"] > int(since_id)]
        latest = _event_sequence
        oldest = _events[0]["id"] if _events else latest
    truncated = len(matching) > limit
    if truncated:
        matching = matching[-limit:]
    return {
        "events": matching,
        "latest_event_id": latest,
        "oldest_available_id": oldest,
        "truncated": truncated,
    }


def _node_event(node: hou.Node, event_type: Any, **kwargs: Any) -> None:
    path = "<deleted>"
    with contextlib.suppress(Exception):
        path = node.path()
    payload: dict[str, Any] = {"node_path": path, "event": str(event_type)}
    parm_tuple = kwargs.get("parm_tuple")
    if parm_tuple is not None:
        with contextlib.suppress(Exception):
            payload["parameter"] = parm_tuple.name()
    child = kwargs.get("child_node")
    if child is not None:
        with contextlib.suppress(Exception):
            payload["child_path"] = child.path()
        _watch_node_tree(child)
    if event_type == getattr(hou.nodeEventType, "BeingDeleted", None):
        _watched_nodes.pop(path, None)
    elif event_type == getattr(hou.nodeEventType, "NameChanged", None):
        for watched_path, watched_node in list(_watched_nodes.items()):
            # HOM overloads ``==`` and throws ObjectWasDeleted when another
            # watched wrapper was invalidated by a clear/load. Identity is
            # safe inside the callback and avoids touching dead wrappers.
            if watched_node is node and watched_path != path:
                _watched_nodes.pop(watched_path, None)
                _watched_nodes[path] = node
    record_event("houdini.node_changed", **payload)


def _watch_node_tree(node: hou.Node) -> None:
    if len(_watched_nodes) >= _WATCHER_LIMIT:
        return
    candidates = [node]
    with contextlib.suppress(Exception):
        candidates.extend(node.allSubChildren())
    event_names = (
        "ChildCreated",
        "ChildDeleted",
        "ParmTupleChanged",
        "NameChanged",
        "InputDataChanged",
        "FlagChanged",
        "BeingDeleted",
    )
    event_types = tuple(
        getattr(hou.nodeEventType, name)
        for name in event_names
        if hasattr(hou.nodeEventType, name)
    )
    if not event_types:
        return
    for candidate in candidates:
        if len(_watched_nodes) >= _WATCHER_LIMIT:
            break
        try:
            path = candidate.path()
            if path in _watched_nodes:
                continue
            candidate.addEventCallback(event_types, _node_event)
            _watched_nodes[path] = candidate
        except Exception:
            continue


def _hip_event(event_type: Any) -> None:
    global _last_memory_path
    record_event(
        "houdini.hip_event",
        event=str(event_type),
        hip_file=hou.hipFile.path(),
    )
    reset_events = tuple(
        getattr(hou.hipFileEventType, name)
        for name in ("AfterLoad", "AfterClear")
        if hasattr(hou.hipFileEventType, name)
    )
    if event_type in reset_events:
        # Never carry memory from one loaded project into another. A normal
        # first save does not emit these events, so its session memory remains
        # available for lazy migration to the new HIP sidecar.
        _last_memory_path = None
    root = hou.node("/")
    if root is not None:
        _watch_node_tree(root)


def _current_network() -> str | None:
    if not hou.isUIAvailable():
        return None
    with contextlib.suppress(Exception):
        desktop = hou.ui.curDesktop()
        for pane in desktop.paneTabs():
            if pane.type() == hou.paneTabType.NetworkEditor:
                return pane.pwd().path()
    return None


def _poll_ui_state() -> None:
    global _last_ui_poll, _last_ui_state
    now = time.monotonic()
    if now - _last_ui_poll < 0.4:
        return
    _last_ui_poll = now
    state = {
        "selection": [node.path() for node in hou.selectedNodes()],
        "network": _current_network(),
        "frame": hou.frame(),
    }
    if _last_ui_state:
        for key, value in state.items():
            if value != _last_ui_state.get(key):
                record_event(f"houdini.{key}_changed", value=value)
    _last_ui_state = state


def install_watchers() -> dict[str, Any]:
    global _watchers_installed, _ui_callback_installed
    if not _watchers_installed:
        with contextlib.suppress(Exception):
            hou.hipFile.addEventCallback(_hip_event)
        root = hou.node("/")
        if root is not None:
            _watch_node_tree(root)
        _watchers_installed = True
    if hou.isUIAvailable() and not _ui_callback_installed:
        with contextlib.suppress(Exception):
            hou.ui.addEventLoopCallback(_poll_ui_state)
            _ui_callback_installed = True
    event = record_event(
        "agent.watchers_ready",
        watched_nodes=len(_watched_nodes),
        watcher_limit=_WATCHER_LIMIT,
        ui_callback=_ui_callback_installed,
    )
    return event


def watcher_status() -> dict[str, Any]:
    return {
        "installed": _watchers_installed,
        "ui_callback": _ui_callback_installed,
        "watched_nodes": len(_watched_nodes),
        "watcher_limit": _WATCHER_LIMIT,
        "degraded": len(_watched_nodes) >= _WATCHER_LIMIT,
    }


def _node_digest(node: hou.Node) -> dict[str, Any]:
    result: dict[str, Any] = {
        "path": node.path(),
        "type": node.type().name(),
    }
    with contextlib.suppress(Exception):
        result["inputs"] = [item.path() if item is not None else None for item in node.inputs()]
    with contextlib.suppress(Exception):
        result["errors"] = list(node.errors())
        result["warnings"] = list(node.warnings())
    with contextlib.suppress(Exception):
        result["bypass"] = node.isBypassed()
    with contextlib.suppress(Exception):
        result["display"] = node.isDisplayFlagSet()
    return result


def scene_snapshot(max_nodes: int = 5000) -> dict[str, Any]:
    root = hou.node("/")
    nodes: list[hou.Node] = []
    if root is not None:
        with contextlib.suppress(Exception):
            nodes = list(root.allSubChildren())[: max(1, int(max_nodes))]
    digests = [_node_digest(node) for node in nodes]
    paths = [item["path"] for item in digests]
    errors = [
        {"path": item["path"], "errors": item.get("errors", [])}
        for item in digests
        if item.get("errors")
    ]
    encoded = json.dumps(digests, sort_keys=True, separators=(",", ":"))
    return {
        "time": time.time(),
        "hip_file": hou.hipFile.path(),
        "frame": hou.frame(),
        "selection": [node.path() for node in hou.selectedNodes()],
        "current_network": _current_network(),
        "node_count": len(digests),
        "truncated": root is not None and len(root.allSubChildren()) > len(digests),
        "paths": paths,
        "errors": errors,
        "digest": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
    }


def snapshot_delta(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, Any]:
    if before is None:
        return {"initial": True, "created": after.get("paths", []), "removed": []}
    before_paths = set(before.get("paths", []))
    after_paths = set(after.get("paths", []))
    before_errors = {item["path"]: item.get("errors", []) for item in before.get("errors", [])}
    after_errors = {item["path"]: item.get("errors", []) for item in after.get("errors", [])}
    return {
        "initial": False,
        "created": sorted(after_paths - before_paths),
        "removed": sorted(before_paths - after_paths),
        "new_error_nodes": sorted(
            path for path, value in after_errors.items() if value and value != before_errors.get(path)
        ),
        "resolved_error_nodes": sorted(set(before_errors) - set(after_errors)),
        "digest_changed": before.get("digest") != after.get("digest"),
    }


def observe_delta(max_nodes: int = 5000) -> tuple[dict[str, Any], dict[str, Any]]:
    global _last_snapshot
    current = scene_snapshot(max_nodes=max_nodes)
    delta = snapshot_delta(_last_snapshot, current)
    _last_snapshot = current
    return current, delta


def _project_memory_path() -> Path:
    hip = hou.hipFile.path()
    if hip and not hip.lower().endswith("untitled.hip") and os.path.isabs(hip):
        return Path(hip + ".fxmcp-memory.json")
    base = Path.home() / ".fxhoudinimcp" / "memory"
    return base / f"untitled-{os.getpid()}.json"


def _read_memory(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {"version": 1, "entries": {}}
    if not isinstance(data, dict) or not isinstance(data.get("entries", {}), dict):
        data = {"version": 1, "entries": {}}
    return data


def _write_memory(data: dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temp_name, path)
    finally:
        with contextlib.suppress(OSError):
            os.remove(temp_name)
    return path


def _load_memory() -> dict[str, Any]:
    global _last_memory_path
    path = _project_memory_path()
    if path.exists():
        data = _read_memory(path)
    elif _last_memory_path is not None and _last_memory_path.exists():
        source = _last_memory_path
        data = _read_memory(source)
        _write_memory(data, path)
        record_event(
            "agent.memory_migrated",
            source=str(source),
            destination=str(path),
        )
    else:
        data = {"version": 1, "entries": {}}
    _last_memory_path = path
    return data


def _save_memory(data: dict[str, Any]) -> Path:
    global _last_memory_path
    path = _project_memory_path()
    _write_memory(data, path)
    _last_memory_path = path
    return path


def remember(key: str, value: Any, tags: list[str] | None = None) -> dict[str, Any]:
    if not key.strip():
        raise ValueError("Memory key cannot be empty")
    data = _load_memory()
    entry = {
        "value": _json_safe(value),
        "tags": sorted(set(tags or [])),
        "updated_at": time.time(),
    }
    data.setdefault("entries", {})[key] = entry
    path = _save_memory(data)
    record_event("agent.memory_updated", key=key, tags=entry["tags"])
    return {"key": key, "entry": entry, "memory_file": str(path)}


def recall(key: str | None = None, tag: str | None = None) -> dict[str, Any]:
    data = _load_memory()
    entries = data.get("entries", {})
    if key is not None:
        entries = {key: entries[key]} if key in entries else {}
    if tag is not None:
        entries = {
            name: entry
            for name, entry in entries.items()
            if tag in entry.get("tags", [])
        }
    return {"entries": entries, "count": len(entries), "memory_file": str(_project_memory_path())}


def forget(key: str) -> dict[str, Any]:
    data = _load_memory()
    existed = key in data.get("entries", {})
    data.setdefault("entries", {}).pop(key, None)
    path = _save_memory(data)
    record_event("agent.memory_removed", key=key, existed=existed)
    return {"key": key, "removed": existed, "memory_file": str(path)}


def transaction_checkpoint(label: str) -> dict[str, Any]:
    transaction_id = uuid.uuid4().hex
    folder = Path(tempfile.gettempdir()) / "fxhoudinimcp-transactions" / str(os.getpid())
    folder.mkdir(parents=True, exist_ok=True)
    checkpoint = folder / f"{transaction_id}.hip"
    original_hip = hou.hipFile.path()
    original_unsaved = False
    with contextlib.suppress(Exception):
        original_unsaved = hou.hipFile.hasUnsavedChanges()
    try:
        hou.hipFile.save(file_name=str(checkpoint), save_to_recent_files=False)
    except TypeError:
        hou.hipFile.save(file_name=str(checkpoint))
    # Saving under another name changes $HIP and the current scene name.  A
    # checkpoint must be invisible to the authored scene, so restore the name.
    hou.hipFile.setName(original_hip)
    if original_unsaved:
        root = hou.node("/")
        if root is not None:
            marker = uuid.uuid4().hex
            with contextlib.suppress(Exception):
                root.setUserData("__fxmcp_dirty_marker__", marker)
                root.destroyUserData("__fxmcp_dirty_marker__")
    baseline = scene_snapshot()
    event_cursor = events_since()["latest_event_id"]
    transaction = {
        "id": transaction_id,
        "label": label,
        "checkpoint": str(checkpoint),
        "original_hip": original_hip,
        "original_unsaved": original_unsaved,
        "created_at": time.time(),
        "baseline": baseline,
        "event_cursor": event_cursor,
        "status": "open",
    }
    _transactions[transaction_id] = transaction
    record_event("agent.transaction_started", transaction_id=transaction_id, label=label)
    return transaction


def get_transaction(transaction_id: str) -> dict[str, Any]:
    transaction = _transactions.get(transaction_id)
    if transaction is None:
        raise ValueError(f"Unknown transaction: {transaction_id}")
    return transaction


def update_transaction(transaction_id: str, **changes: Any) -> dict[str, Any]:
    transaction = get_transaction(transaction_id)
    transaction.update(_json_safe(changes))
    return transaction


def rollback_transaction(transaction_id: str) -> dict[str, Any]:
    transaction = get_transaction(transaction_id)
    checkpoint = transaction["checkpoint"]
    if not os.path.isfile(checkpoint):
        raise FileNotFoundError(f"Transaction checkpoint missing: {checkpoint}")
    hou.hipFile.load(checkpoint, suppress_save_prompt=True)
    hou.hipFile.setName(transaction.get("original_hip", hou.hipFile.path()))
    if transaction.get("original_unsaved"):
        root = hou.node("/")
        if root is not None:
            marker = uuid.uuid4().hex
            with contextlib.suppress(Exception):
                root.setUserData("__fxmcp_dirty_marker__", marker)
                root.destroyUserData("__fxmcp_dirty_marker__")
    transaction["status"] = "rolled_back"
    transaction["rolled_back_at"] = time.time()
    record_event("agent.transaction_rolled_back", transaction_id=transaction_id)
    return transaction


def release_transaction(transaction_id: str) -> dict[str, Any]:
    transaction = get_transaction(transaction_id)
    checkpoint = transaction.get("checkpoint")
    if checkpoint:
        with contextlib.suppress(OSError):
            os.remove(checkpoint)
    transaction["status"] = "released"
    transaction["released_at"] = time.time()
    released = dict(transaction)
    _transactions.pop(transaction_id, None)
    return released


def list_transactions() -> list[dict[str, Any]]:
    return [
        {key: value for key, value in transaction.items() if key != "baseline"}
        for transaction in _transactions.values()
    ]


def audit_path() -> Path:
    memory_path = _project_memory_path()
    if memory_path.name.endswith(".fxmcp-memory.json"):
        audit_name = memory_path.name.removesuffix(".fxmcp-memory.json")
        audit_name += ".fxmcp-audit.jsonl"
    else:
        audit_name = f"{memory_path.stem}.audit.jsonl"
    return memory_path.with_name(audit_name)


def append_audit(record: dict[str, Any]) -> str:
    path = audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"time": time.time(), **_json_safe(record)}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    return str(path)
