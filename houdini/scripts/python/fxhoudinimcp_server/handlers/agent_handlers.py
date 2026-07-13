"""Agent-native perception, memory, events, capability discovery, and safety."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import os
import time
from pathlib import Path
from typing import Any

import hou

from fxhoudinimcp_server import agent_runtime, dispatcher
from fxhoudinimcp_server.dispatcher import register_handler
from fxhoudinimcp_server.handlers import context_handlers, viewport_handlers

_EXTERNAL_SIDE_EFFECT_COMMANDS = {
    "scene.new_scene",
    "scene.load_scene",
    "scene.save_scene",
    "scene.export_file",
    "cache.clear_cache",
    "cache.write_cache",
    "hda.create_hda",
    "hda.update_hda",
    "hda.install_hda",
    "hda.uninstall_hda",
    "hda.reload_hda",
    "hda.set_hda_section_content",
    "rendering.start_render",
}


def _current_network() -> str | None:
    if not hou.isUIAvailable():
        return None
    with contextlib.suppress(Exception):
        for pane in hou.ui.curDesktop().paneTabs():
            if pane.type() == hou.paneTabType.NetworkEditor:
                return pane.pwd().path()
    return None


def _observe(
    since_event_id: int = 0,
    include_screenshot: bool = False,
    screenshot_path: str | None = None,
    pane_name: str | None = None,
    max_events: int = 200,
    max_nodes: int = 5000,
    **_: Any,
) -> dict[str, Any]:
    """Return one compact, multimodal awareness packet for the agent."""
    agent_runtime.install_watchers()
    snapshot, delta = agent_runtime.observe_delta(max_nodes=max_nodes)
    result: dict[str, Any] = {
        "observed_at": time.time(),
        "session": {
            "houdini_version": hou.applicationVersionString(),
            "license_category": str(hou.licenseCategory()),
            "hip_file": hou.hipFile.path(),
            "pid": os.getpid(),
            "frame": hou.frame(),
            "fps": hou.fps(),
            "ui_available": hou.isUIAvailable(),
        },
        "attention": {
            "selection": [node.path() for node in hou.selectedNodes()],
            "current_network": _current_network(),
        },
        "scene": {
            key: value
            for key, value in snapshot.items()
            if key not in {"paths"}
        },
        "delta": delta,
        "events": agent_runtime.events_since(since_event_id, max_events),
        "watchers": agent_runtime.watcher_status(),
        "memory": agent_runtime.recall(),
        "transactions": agent_runtime.list_transactions(),
    }
    with contextlib.suppress(Exception):
        result["summary"] = context_handlers._get_scene_summary()
    with contextlib.suppress(Exception):
        result["errors"] = viewport_handlers.find_error_nodes("/")
    if hou.isUIAvailable():
        with contextlib.suppress(Exception):
            result["viewport"] = viewport_handlers.get_viewport_info(pane_name)
    if include_screenshot:
        if not screenshot_path:
            folder = Path.home() / ".fxhoudinimcp" / "observations"
            folder.mkdir(parents=True, exist_ok=True)
            screenshot_path = str(folder / f"observe-{os.getpid()}-{int(time.time() * 1000)}.jpg")
        result["screenshot"] = viewport_handlers.capture_screenshot(
            screenshot_path, pane_name
        )
        screenshot = result["screenshot"]
        if isinstance(screenshot, dict) and screenshot.get("image_base64"):
            result["image_base64"] = screenshot.pop("image_base64")
            result["mime_type"] = screenshot.pop("mime_type", "image/jpeg")
    return result


def _poll_events(since_event_id: int = 0, limit: int = 200, **_: Any) -> dict[str, Any]:
    return agent_runtime.events_since(since_event_id, limit)


def _remember(key: str, value: Any, tags: list[str] | None = None, **_: Any) -> dict:
    return agent_runtime.remember(key, value, tags)


def _recall(key: str | None = None, tag: str | None = None, **_: Any) -> dict:
    return agent_runtime.recall(key, tag)


def _forget(key: str, **_: Any) -> dict:
    return agent_runtime.forget(key)


def _flatten_templates(entries: Any) -> list[Any]:
    flattened: list[Any] = []
    for entry in entries:
        flattened.append(entry)
        if isinstance(entry, hou.FolderParmTemplate):
            with contextlib.suppress(Exception):
                flattened.extend(_flatten_templates(entry.parmTemplates()))
    return flattened


def _discover_capabilities(
    query: str,
    context: str | None = None,
    limit: int = 30,
    include_parameters: bool = False,
    **_: Any,
) -> dict[str, Any]:
    """Search every installed node type/HDA dynamically, including plugins."""
    needle = query.strip().lower()
    if not needle:
        raise ValueError("query cannot be empty")
    candidates: list[tuple[float, dict[str, Any]]] = []
    for category_name, category in hou.nodeTypeCategories().items():
        if context and context.lower() not in {
            category_name.lower(),
            category.name().lower(),
        }:
            continue
        for type_name, node_type in category.nodeTypes().items():
            description = node_type.description() or ""
            haystack = f"{type_name} {description}".lower()
            score = difflib.SequenceMatcher(None, needle, haystack).ratio()
            if needle in haystack:
                score += 1.0
            if score < 0.18:
                continue
            item: dict[str, Any] = {
                "category": category.name(),
                "type": type_name,
                "description": description,
                "score": round(score, 4),
                "min_inputs": node_type.minNumInputs(),
                "max_inputs": node_type.maxNumInputs(),
            }
            definition = node_type.definition()
            if definition is not None:
                with contextlib.suppress(Exception):
                    item["library"] = definition.libraryFilePath()
            if include_parameters:
                with contextlib.suppress(Exception):
                    templates = _flatten_templates(node_type.parmTemplateGroup().entries())
                    item["parameters"] = [
                        {
                            "name": template.name(),
                            "label": template.label(),
                            "type": type(template).__name__,
                        }
                        for template in templates[:250]
                        if template.name()
                    ]
            candidates.append((score, item))
    candidates.sort(key=lambda pair: (-pair[0], pair[1]["category"], pair[1]["type"]))
    results = [item for _, item in candidates[: max(1, min(int(limit), 100))]]
    return {"query": query, "context": context, "count": len(results), "results": results}


def _error_signature(root_path: str = "/") -> dict[str, tuple[str, ...]]:
    found = viewport_handlers.find_error_nodes(root_path)
    signature: dict[str, tuple[str, ...]] = {}
    for item in found.get("nodes", found.get("error_nodes", [])):
        if isinstance(item, dict):
            path = item.get("path") or item.get("node_path")
            errors = tuple(item.get("errors", []))
            if path and errors:
                signature[str(path)] = errors
    return signature


def _validate_transaction_command(
    command: str,
    params: dict[str, Any],
    allow_external_side_effects: bool,
) -> None:
    if command.startswith("agent.") or command.startswith("code."):
        raise ValueError(f"Command is not allowed inside a transaction: {command}")
    if command in _EXTERNAL_SIDE_EFFECT_COMMANDS and not allow_external_side_effects:
        raise ValueError(
            f"{command} can modify files or replace the scene; set "
            "allow_external_side_effects=true only after explicit approval"
        )
    if (
        command == "tops.dirty_work_items"
        and params.get("remove_outputs")
        and not allow_external_side_effects
    ):
        raise ValueError("Removing PDG outputs requires allow_external_side_effects=true")


def _execute_transaction(
    label: str,
    commands: list[dict[str, Any]],
    mode: str = "preview",
    rollback_on_error: bool = True,
    verify_root: str = "/",
    allow_external_side_effects: bool = False,
    screenshot_path: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Execute a verified command batch with checkpoint and optional rollback."""
    mode = mode.lower().strip()
    if mode not in {"preview", "commit"}:
        raise ValueError("mode must be 'preview' or 'commit'")
    if not commands:
        raise ValueError("commands cannot be empty")
    transaction = agent_runtime.transaction_checkpoint(label)
    transaction_id = transaction["id"]
    before_errors = _error_signature(verify_root)
    visual_evidence: dict[str, Any] | None = None
    before_screenshot_path: str | None = None
    if screenshot_path and hou.isUIAvailable():
        requested = Path(screenshot_path)
        before_screenshot_path = str(
            requested.with_name(f"{requested.stem}-before{requested.suffix}")
        )
        with contextlib.suppress(Exception):
            viewport_handlers.capture_screenshot(before_screenshot_path)
    results: list[dict[str, Any]] = []
    failure: str | None = None
    for index, spec in enumerate(commands):
        command = str(spec.get("command", ""))
        params = spec.get("params") or {}
        try:
            _validate_transaction_command(command, params, allow_external_side_effects)
            value = dispatcher.execute_inline(command, params)
            results.append({"index": index, "command": command, "status": "success", "result": value})
        except Exception as exc:
            failure = f"command {index} ({command}) failed: {exc}"
            results.append({"index": index, "command": command, "status": "error", "error": str(exc)})
            break

    after_snapshot = agent_runtime.scene_snapshot()
    transaction_events = agent_runtime.events_since(
        transaction.get("event_cursor", 0), 1000
    )
    after_errors = _error_signature(verify_root)
    new_errors = {
        path: list(errors)
        for path, errors in after_errors.items()
        if errors != before_errors.get(path)
    }
    delta = agent_runtime.snapshot_delta(transaction["baseline"], after_snapshot)
    changed_nodes: set[str] = set()
    for event in transaction_events["events"]:
        data = event.get("data", {})
        for key in ("node_path", "child_path"):
            path = data.get(key) if isinstance(data, dict) else None
            if path and path != "<deleted>":
                changed_nodes.add(str(path))
    delta["changed"] = sorted(changed_nodes)
    screenshot: dict[str, Any] | None = None
    if screenshot_path and hou.isUIAvailable():
        with contextlib.suppress(Exception):
            screenshot = viewport_handlers.capture_screenshot(screenshot_path)
    if screenshot is not None:
        visual_evidence = {
            "before": before_screenshot_path,
            "after": screenshot_path,
        }
        if before_screenshot_path and os.path.isfile(before_screenshot_path) and os.path.isfile(screenshot_path):
            before_bytes = Path(before_screenshot_path).read_bytes()
            after_bytes = Path(screenshot_path).read_bytes()
            visual_evidence.update(
                {
                    "before_sha256": hashlib.sha256(before_bytes).hexdigest(),
                    "after_sha256": hashlib.sha256(after_bytes).hexdigest(),
                    "changed": before_bytes != after_bytes,
                    "before_bytes": len(before_bytes),
                    "after_bytes": len(after_bytes),
                }
            )

    should_rollback = mode == "preview" or (
        rollback_on_error and (failure is not None or bool(new_errors))
    )
    if should_rollback:
        agent_runtime.rollback_transaction(transaction_id)
        final_status = "preview_rolled_back" if mode == "preview" else "failed_rolled_back"
    else:
        final_status = "committed"
        agent_runtime.update_transaction(
            transaction_id,
            status=final_status,
            committed_at=time.time(),
            delta=delta,
        )
        agent_runtime.record_event(
            "agent.transaction_committed",
            transaction_id=transaction_id,
            label=label,
        )
    receipt: dict[str, Any] = {
        "transaction_id": transaction_id,
        "label": label,
        "mode": mode,
        "status": final_status,
        "healthy": failure is None and not new_errors,
        "failure": failure,
        "new_errors": new_errors,
        "delta": delta,
        "commands": results,
        "events": transaction_events,
        "checkpoint": transaction["checkpoint"] if final_status == "committed" else None,
    }
    if visual_evidence is not None:
        receipt["visual_evidence"] = visual_evidence
    if screenshot is not None:
        receipt["screenshot"] = screenshot
        if screenshot.get("image_base64"):
            receipt["image_base64"] = screenshot.pop("image_base64")
            receipt["mime_type"] = screenshot.pop("mime_type", "image/jpeg")
    receipt["audit_file"] = agent_runtime.append_audit(receipt)
    if final_status != "committed":
        agent_runtime.release_transaction(transaction_id)
    return receipt


def _rollback_transaction(transaction_id: str, **_: Any) -> dict[str, Any]:
    result = agent_runtime.rollback_transaction(transaction_id)
    result["audit_file"] = agent_runtime.append_audit(
        {"action": "rollback", "transaction_id": transaction_id}
    )
    return result


def _release_transaction(transaction_id: str, **_: Any) -> dict[str, Any]:
    return agent_runtime.release_transaction(transaction_id)


def _list_transactions(**_: Any) -> dict[str, Any]:
    transactions = agent_runtime.list_transactions()
    return {"count": len(transactions), "transactions": transactions}


def _inspect_viewport_pixel(
    x: int,
    y: int,
    pane_name: str | None = None,
    y_from_top: bool = True,
    attribute_limit: int = 40,
    **_: Any,
) -> dict[str, Any]:
    """Ray-pick displayed SOP geometry and return semantically useful attributes."""
    if not hou.isUIAvailable():
        raise RuntimeError("Viewport picking requires a graphical Houdini session")
    viewer = viewport_handlers._find_scene_viewer(pane_name)
    if viewer is None:
        raise RuntimeError("No Scene Viewer pane is available")
    viewport = viewer.curViewport()
    resolution = viewport.resolutionInPixels()
    width, height = int(resolution[0]), int(resolution[1])
    px = max(0, min(int(x), width - 1))
    py = max(0, min(int(y), height - 1))
    if y_from_top:
        py = height - 1 - py
    origin, direction = viewport.mapToWorld(px, py)

    hits: list[dict[str, Any]] = []
    obj_root = hou.node("/obj")
    candidates = obj_root.allSubChildren() if obj_root is not None else ()
    for sop in candidates:
        try:
            if sop.type().category().name() != "Sop" or not sop.isDisplayFlagSet():
                continue
            geometry = sop.geometry()
            if geometry is None or geometry.intrinsicValue("primitivecount") == 0:
                continue
            obj = sop.parent()
            while obj is not None and obj.type().category().name() != "Object":
                obj = obj.parent()
            transform = obj.worldTransform() if obj is not None else hou.Matrix4(1)
            inverse = transform.inverted()
            local_origin = origin * inverse
            local_end = (origin + direction) * inverse
            local_direction = (local_end - local_origin).normalized()
            position = hou.Vector3()
            normal = hou.Vector3()
            uvw = hou.Vector3()
            primitive_number = geometry.intersect(
                local_origin, local_direction, position, normal, uvw
            )
            if primitive_number < 0:
                continue
            world_position = position * transform
            distance = (world_position - origin).length()
            primitive = geometry.prim(primitive_number)
            attributes: dict[str, Any] = {}
            for attribute in geometry.primAttribs()[: max(1, min(attribute_limit, 100))]:
                with contextlib.suppress(Exception):
                    value = primitive.attribValue(attribute)
                    attributes[attribute.name()] = agent_runtime._json_safe(value)
            nearest = geometry.nearestPoint(position)
            point_attributes: dict[str, Any] = {}
            if nearest is not None:
                for attribute in geometry.pointAttribs()[: max(1, min(attribute_limit, 100))]:
                    with contextlib.suppress(Exception):
                        point_attributes[attribute.name()] = agent_runtime._json_safe(
                            nearest.attribValue(attribute)
                        )
            hits.append(
                {
                    "node_path": sop.path(),
                    "object_path": obj.path() if obj is not None else None,
                    "primitive": primitive_number,
                    "nearest_point": nearest.number() if nearest is not None else None,
                    "world_position": list(world_position),
                    "normal_local": list(normal),
                    "uvw": list(uvw),
                    "distance": distance,
                    "primitive_attributes": attributes,
                    "point_attributes": point_attributes,
                }
            )
        except Exception:
            continue
    hits.sort(key=lambda item: item["distance"])
    return {
        "pixel": [x, y],
        "viewport_resolution": [width, height],
        "ray_origin": list(origin),
        "ray_direction": list(direction),
        "hit": hits[0] if hits else None,
        "hit_count": len(hits),
        "occluded_hits": hits[1:10],
    }


def _capture_diagnostic_views(
    output_directory: str,
    basename: str = "houdini-diagnostic",
    modes: list[str] | None = None,
    pane_name: str | None = None,
    include_network: bool = True,
    network_path: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Capture complementary visual passes while restoring the user's view."""
    if not hou.isUIAvailable():
        raise RuntimeError("Diagnostic captures require a graphical Houdini session")
    output = Path(output_directory)
    output.mkdir(parents=True, exist_ok=True)
    requested_modes = modes or ["smooth", "smooth_wire", "wireframe", "hidden_line", "matcap"]
    viewer = viewport_handlers._find_scene_viewer(pane_name)
    viewport = viewer.curViewport()
    display_set = viewport.settings().displaySet(hou.displaySetType.SceneObject)
    original_mode = display_set.shadedMode()
    captures: list[dict[str, Any]] = []
    inline: dict[str, Any] | None = None
    try:
        for mode in requested_modes[:10]:
            try:
                viewport_handlers.set_viewport_display(mode, pane_name)
                path = str(output / f"{basename}-{mode}.jpg")
                capture = viewport_handlers.capture_screenshot(path, pane_name)
                if inline is None or mode in {"smooth_wire", "matcap"}:
                    inline = capture.copy()
                captures.append(
                    {
                        "mode": mode,
                        "path": capture.get("output_path", path),
                        "file_exists": capture.get("file_exists", False),
                    }
                )
            except Exception as exc:
                captures.append({"mode": mode, "error": str(exc)})
    finally:
        with contextlib.suppress(Exception):
            display_set.setShadedMode(original_mode)

    network_capture = None
    if include_network:
        with contextlib.suppress(Exception):
            network_capture = viewport_handlers.capture_network_editor(
                str(output / f"{basename}-network.jpg"), network_path
            )
            network_capture.pop("image_base64", None)
    result: dict[str, Any] = {
        "output_directory": str(output),
        "captures": captures,
        "network_capture": network_capture,
        "restored_display_mode": str(original_mode),
    }
    if inline and inline.get("image_base64"):
        result["image_base64"] = inline["image_base64"]
        result["mime_type"] = inline.get("mime_type", "image/jpeg")
    return result


register_handler("agent.observe", _observe)
register_handler("agent.poll_events", _poll_events)
register_handler("agent.remember", _remember)
register_handler("agent.recall", _recall)
register_handler("agent.forget", _forget)
register_handler("agent.discover_capabilities", _discover_capabilities)
register_handler("agent.execute_transaction", _execute_transaction)
register_handler("agent.rollback_transaction", _rollback_transaction)
register_handler("agent.release_transaction", _release_transaction)
register_handler("agent.list_transactions", _list_transactions)
register_handler("agent.inspect_viewport_pixel", _inspect_viewport_pixel)
register_handler("agent.capture_diagnostic_views", _capture_diagnostic_views)
