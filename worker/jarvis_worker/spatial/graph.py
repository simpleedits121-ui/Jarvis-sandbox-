"""Deterministic, bounded geometry-operation graphs for the JARVIS Spatial Forge.

This is a small JARVIS-native adapter inspired by editable node-graph workflows. It does
not vendor or import another project's engine. Graphs are validated in full before any
scene mutation and execute through the existing SpatialEngine operation contract.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from contextlib import nullcontext
from typing import Any

from .engine import ALLOWED, SpatialEngine

_NODE_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_ALLOWED_OPS = {"primitive", "transform", "assign_material", "rename"}
_MAX_NODES = 256


class GeometryGraphError(ValueError):
    """Raised when a geometry graph is malformed or cannot be executed safely."""


def _number3(value: Any, label: str, *, minimum: float | None = None,
             maximum: float | None = None) -> list[float]:
    if not isinstance(value, list) or len(value) != 3:
        raise GeometryGraphError(f"{label} must be an array of exactly 3 numbers")
    result: list[float] = []
    for index, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)):
            raise GeometryGraphError(f"{label}[{index}] must be a finite number")
        number = float(item)
        if minimum is not None and number < minimum:
            raise GeometryGraphError(f"{label}[{index}] must be >= {minimum}")
        if maximum is not None and number > maximum:
            raise GeometryGraphError(f"{label}[{index}] must be <= {maximum}")
        result.append(number)
    return result


def _validate_transform(value: Any, label: str) -> dict[str, list[float]]:
    if not isinstance(value, dict) or not value:
        raise GeometryGraphError(f"{label} must be a non-empty object")
    unknown = set(value) - {"position", "rotation"}
    if unknown:
        raise GeometryGraphError(f"{label} has unsupported field(s): {', '.join(sorted(unknown))}")
    return {key: _number3(value[key], f"{label}.{key}", minimum=-100000.0, maximum=100000.0)
            for key in ("position", "rotation") if key in value}


def validate_geometry_graph(graph: Any) -> list[dict[str, Any]]:
    """Validate and return a deterministic topological ordering of graph nodes."""
    if not isinstance(graph, dict) or isinstance(graph.get("version"), bool) or graph.get("version") != 1:
        raise GeometryGraphError("graph must be an object with version=1")
    unknown_graph_fields = set(graph) - {"version", "nodes"}
    if unknown_graph_fields:
        raise GeometryGraphError("graph has unsupported field(s): " + ", ".join(sorted(unknown_graph_fields)))
    nodes = graph.get("nodes")
    if not isinstance(nodes, list) or not nodes or len(nodes) > _MAX_NODES:
        raise GeometryGraphError(f"nodes must contain 1 to {_MAX_NODES} entries")

    by_id: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(nodes):
        if not isinstance(raw, dict):
            raise GeometryGraphError(f"nodes[{index}] must be an object")
        node_id = raw.get("id")
        if not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id):
            raise GeometryGraphError(f"nodes[{index}].id is invalid")
        if node_id in by_id:
            raise GeometryGraphError(f"duplicate node id: {node_id}")
        op = raw.get("op")
        if not isinstance(op, str) or op not in _ALLOWED_OPS:
            raise GeometryGraphError(f"nodes[{index}].op is unsupported")
        node = copy.deepcopy(raw)
        allowed_fields = {
            "primitive": {"id", "op", "type", "name", "parameters", "transform", "region"},
            "transform": {"id", "op", "target", "transform"},
            "assign_material": {"id", "op", "target", "material"},
            "rename": {"id", "op", "target", "name"},
        }[op]
        unknown_fields = set(node) - allowed_fields
        if unknown_fields:
            raise GeometryGraphError(f"{node_id} has unsupported field(s): " + ", ".join(sorted(unknown_fields)))
        if op == "primitive":
            primitive_type = node.get("type")
            if not isinstance(primitive_type, str) or primitive_type not in ALLOWED:
                raise GeometryGraphError(f"{node_id}: unsupported primitive type")
            name = node.get("name", "Object")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
                raise GeometryGraphError(f"{node_id}.name must contain 1 to 64 characters")
            node["name"] = name.strip()
            params = node.get("parameters", {})
            if not isinstance(params, dict):
                raise GeometryGraphError(f"{node_id}.parameters must be an object")
            dim_key = "radius" if primitive_type == "sphere" else "size"
            if set(params) - {dim_key}:
                raise GeometryGraphError(f"{node_id}.parameters only supports '{dim_key}' for {primitive_type}")
            dims = params.get(dim_key, [1, 1, 1])
            node["parameters"] = {dim_key: _number3(dims, f"{node_id}.parameters.{dim_key}",
                                                        minimum=0.001, maximum=100.0)}
            transform = node.get("transform", {"position": [0, 0, 0], "rotation": [0, 0, 0]})
            node["transform"] = _validate_transform(transform, f"{node_id}.transform")
            if set(node["transform"]) != {"position", "rotation"}:
                node["transform"].setdefault("position", [0.0, 0.0, 0.0])
                node["transform"].setdefault("rotation", [0.0, 0.0, 0.0])
            region = node.get("region", "general")
            if not isinstance(region, str) or len(region) > 40:
                raise GeometryGraphError(f"{node_id}.region must be a string of at most 40 characters")
            node["region"] = region.strip() or "general"
        else:
            target = node.get("target")
            if not isinstance(target, str) or not _NODE_ID.fullmatch(target):
                raise GeometryGraphError(f"{node_id}.target is invalid")
            if op == "transform":
                node["transform"] = _validate_transform(node.get("transform"), f"{node_id}.transform")
            elif op == "assign_material":
                material = node.get("material")
                if not isinstance(material, dict):
                    raise GeometryGraphError(f"{node_id}.material must be an object")
                if set(material) - {"base_color", "roughness"}:
                    raise GeometryGraphError(f"{node_id}.material contains unsupported fields")
                color = material.get("base_color", [0.7, 0.7, 0.7, 1.0])
                if not isinstance(color, list) or len(color) not in (3, 4):
                    raise GeometryGraphError(f"{node_id}.material.base_color must have 3 or 4 channels")
                checked_color = []
                for channel, item in enumerate(color):
                    if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)) or not 0 <= float(item) <= 1:
                        raise GeometryGraphError(f"{node_id}.material.base_color[{channel}] must be between 0 and 1")
                    checked_color.append(float(item))
                roughness = material.get("roughness", 0.7)
                if isinstance(roughness, bool) or not isinstance(roughness, (int, float)) or not math.isfinite(float(roughness)) or not 0 <= float(roughness) <= 1:
                    raise GeometryGraphError(f"{node_id}.material.roughness must be between 0 and 1")
                node["material"] = {"base_color": checked_color, "roughness": float(roughness)}
            else:
                name = node.get("name")
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
                    raise GeometryGraphError(f"{node_id}.name must contain 1 to 64 characters")
                node["name"] = name.strip()
        by_id[node_id] = node

    # Each edit node depends on the node whose object it edits.
    indegree = {node_id: 0 for node_id in by_id}
    children: dict[str, list[str]] = {node_id: [] for node_id in by_id}
    for node_id, node in by_id.items():
        if node["op"] == "primitive":
            continue
        target = node["target"]
        if target not in by_id:
            raise GeometryGraphError(f"{node_id}: target '{target}' does not exist")
        indegree[node_id] += 1
        children[target].append(node_id)

    ready = sorted(node_id for node_id, degree in indegree.items() if degree == 0)
    ordered: list[dict[str, Any]] = []
    while ready:
        current = ready.pop(0)
        ordered.append(by_id[current])
        for child in sorted(children[current]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
        ready.sort()
    if len(ordered) != len(by_id):
        raise GeometryGraphError("geometry graph contains a dependency cycle")
    return ordered


def geometry_graph_hash(graph: Any) -> str:
    """Return a stable SHA-256 for a validated graph, independent of node-list order."""
    ordered = validate_geometry_graph(graph)
    canonical = {"version": 1, "nodes": sorted(ordered, key=lambda node: node["id"])}
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def execute_geometry_graph(engine: SpatialEngine, graph: Any, *, worker: str = "geometry_graph") -> dict[str, Any]:
    """Execute a validated graph via SpatialEngine, rolling back the scene on failure."""
    ordered = validate_geometry_graph(graph)
    lock = getattr(engine, "_lock", None)
    guard = lock if lock is not None else nullcontext()
    with guard:
        before_scene = copy.deepcopy(engine.scene)
        before_log = copy.deepcopy(engine.log)
        object_ids: dict[str, str] = {}
        try:
            for node in ordered:
                op = node["op"]
                if op == "primitive":
                    obj = engine.operation({
                        "operation": "create_primitive", "type": node["type"], "name": node.get("name", "Object"),
                        "parameters": node["parameters"], "transform": node["transform"],
                        "region": node.get("region", "general"), "worker": worker,
                    })
                else:
                    object_id = object_ids[node["target"]]
                    if op == "transform":
                        payload = {"operation": "transform", "object_id": object_id,
                                   "transform": node["transform"], "worker": worker}
                    elif op == "assign_material":
                        payload = {"operation": "assign_material", "object_id": object_id,
                                   "material": node["material"], "worker": worker}
                    else:
                        payload = {"operation": "rename", "object_id": object_id,
                                   "name": node["name"], "worker": worker}
                    obj = engine.operation(payload)
                object_ids[node["id"]] = obj["id"]
        except Exception:
            engine.scene = before_scene
            engine.log = before_log
            engine._save()
            raise
        return {
            "graph_hash": geometry_graph_hash(graph),
            "executed_nodes": len(ordered),
            "object_count": len(set(object_ids.values())),
            "node_outputs": {node_id: {"object_id": object_id} for node_id, object_id in object_ids.items()},
        }
