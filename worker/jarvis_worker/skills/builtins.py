"""Built-in permissioned skills wrapping the spatial engine, shared memory and a small notes area.

Skills never execute shell commands, arbitrary Python, network calls or unbounded file operations.
All writes are confined to the workspace via WorkspaceGuard.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..security import WorkspaceGuard
from .registry import SkillContext, SkillRegistry, SkillSpec

_NUM3 = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}


def register_builtin_skills(registry: SkillRegistry, *, spatial: Any, memory: Any) -> None:
    notes = WorkspaceGuard(registry.workspace)

    # ---------------------------------------------------------------- spatial
    def inspect_scene(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        snap = spatial.snapshot()
        counts: dict[str, int] = {}
        for obj in snap["scene"]["objects"]:
            counts[obj["type"]] = counts.get(obj["type"], 0) + 1
        return {
            "output": {
                "object_count": len(snap["scene"]["objects"]),
                "types": counts,
                "engine": snap["engine"],
                "recent_event_count": len(snap["recent_events"]),
            },
            "summary": f"Inspected spatial scene ({len(snap['scene']['objects'])} objects)",
        }

    def create_primitive(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if "size" in args:
            params["size"] = args["size"]
        if "radius" in args:
            params["radius"] = args["radius"]
        transform = {"position": args.get("position", [0, 0, 0]),
                     "rotation": args.get("rotation", [0, 0, 0])}
        obj = spatial.operation({
            "operation": "create_primitive", "type": args["type"], "name": args["name"],
            "parameters": params, "transform": transform, "region": args.get("region", "general"),
            "worker": f"skill:{ctx.actor}",
        })
        return {
            "output": {"object_id": obj["id"], "name": obj["name"], "type": obj["type"],
                       "scale": obj["scale"], "position": obj["transform"]["position"]},
            "summary": f"Created {obj['type']} '{obj['name']}'",
            "artifacts": [{"kind": "spatial_object", "object_id": obj["id"]}],
        }

    def transform_object(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        tr = {}
        if "position" in args:
            tr["position"] = args["position"]
        if "rotation" in args:
            tr["rotation"] = args["rotation"]
        if not tr:
            raise ValueError("Provide position and/or rotation")
        obj = spatial.operation({"operation": "transform", "object_id": args["object_id"],
                                             "transform": tr, "worker": f"skill:{ctx.actor}"})
        return {"output": {"object_id": obj["id"], "transform": obj["transform"]},
                "summary": f"Transformed {obj['name']}"}

    def assign_material(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        mat = {"base_color": args["base_color"]}
        if "roughness" in args:
            mat["roughness"] = args["roughness"]
        obj = spatial.operation({"operation": "assign_material", "object_id": args["object_id"],
                                             "material": mat, "worker": f"skill:{ctx.actor}"})
        return {"output": {"object_id": obj["id"], "material": obj["material"]},
                "summary": f"Assigned material to {obj['name']}"}

    def build_blockout(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        result = spatial.build_demo(args["goal"])
        return {"output": {"created": result["created"], "note": result["note"]},
                "summary": f"Blockout complete: {result['created']} objects",
                "artifacts": [{"kind": "spatial_blockout", "created": result["created"]}]}

    def export_obj(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        text = spatial.export_obj_text()
        name = args.get("name", "jarvis_spatial_blockout.obj")
        target = notes.resolve(f"outputs/{name}", must_exist=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        rel = str(target.relative_to(registry.workspace))
        return {"output": {"path": rel, "bytes": len(text.encode("utf-8"))},
                "summary": f"Exported scene to {rel}", "artifacts": [{"kind": "obj", "path": rel}]}

    # ---------------------------------------------------------------- memory
    def remember(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        entry = memory.remember(
            args["scope"], args["scope_id"], args["content"], kind=args.get("kind", "note"),
            tags=args.get("tags", []), importance=float(args.get("importance", 0.5)),
            source_task_id=ctx.task_id, metadata={"agent_id": ctx.actor, "subtask_id": ctx.subtask_id},
        )
        return {"output": {"id": entry["id"], "scope": entry["scope"], "scope_id": entry["scope_id"]},
                "summary": f"Stored memory {entry['id']} in {entry['scope']}"}

    def search_memory(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        rows = memory.search(args["query"], scopes=[args["scope"]] if args.get("scope") else None,
                                         scope_id=args.get("scope_id"), limit=int(args.get("limit", 5)))
        items = [{"id": r["id"], "scope": r["scope"], "content": r["content"][:400], "kind": r["kind"]} for r in rows]
        return {"output": {"count": len(items), "items": items},
                "summary": f"Found {len(items)} memory item(s)"}

    # ---------------------------------------------------------------- workspace notes (bounded)
    def write_note(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        target = notes.resolve(f"notes/{args['name']}")
        target.parent.mkdir(parents=True, exist_ok=True)
        data = args["content"]
        target.write_text(data, encoding="utf-8")
        rel = str(target.relative_to(registry.workspace))
        return {"output": {"path": rel, "bytes": len(data.encode("utf-8"))},
                "summary": f"Wrote note {rel}", "artifacts": [{"kind": "note", "path": rel}]}

    def read_note(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        target = notes.resolve(f"notes/{args['name']}", must_exist=True, must_be_file=True)
        text = target.read_text(encoding="utf-8", errors="replace")[:8000]
        return {"output": {"path": f"notes/{args['name']}", "content": text},
                "summary": f"Read note {args['name']}"}

    # ---------------------------------------------------------------- sensitive (approval required)
    def delete_note(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        target = notes.resolve(f"notes/{args['name']}", must_exist=True, must_be_file=True)
        target.unlink()
        return {"output": {"deleted": f"notes/{args['name']}"},
                "summary": f"Deleted sandbox note {args['name']}"}

    specs = [
        SkillSpec("spatial.inspect_scene", "Inspect Scene", "Summarise the current editable spatial scene.",
                  "1.0.0", ("scene_inspect",), ("workspace.read",),
                  {"type": "object", "properties": {}, "additionalProperties": False},
                  {"type": "object", "properties": {"object_count": {"type": "integer", "minimum": 0},
                                                    "types": {"type": "object"}, "engine": {"type": "string"},
                                                    "recent_event_count": {"type": "integer", "minimum": 0}},
                   "required": ["object_count", "types", "engine"], "additionalProperties": False},
                  inspect_scene),
        SkillSpec("spatial.create_primitive", "Create Primitive", "Add an editable primitive to the spatial scene.",
                  "1.0.0", ("spatial_edit",), ("spatial.write",),
                  {"type": "object", "properties": {
                      "type": {"type": "string", "enum": ["cube", "sphere", "cylinder", "capsule", "plane"]},
                      "name": {"type": "string", "minLength": 1, "maxLength": 48},
                      "size": _NUM3, "radius": _NUM3, "position": _NUM3, "rotation": _NUM3,
                      "region": {"type": "string", "maxLength": 40}},
                   "required": ["type", "name"], "additionalProperties": False},
                  {"type": "object", "properties": {"object_id": {"type": "string"}, "name": {"type": "string"},
                                                    "type": {"type": "string"}, "scale": {"type": "array"},
                                                    "position": {"type": "array"}},
                   "required": ["object_id", "name", "type"], "additionalProperties": False},
                  create_primitive),
        SkillSpec("spatial.transform", "Transform Object", "Move or rotate an existing scene object.",
                  "1.0.0", ("spatial_edit",), ("spatial.write",),
                  {"type": "object", "properties": {"object_id": {"type": "string", "minLength": 1},
                                                    "position": _NUM3, "rotation": _NUM3},
                   "required": ["object_id"], "additionalProperties": False},
                  {"type": "object", "properties": {"object_id": {"type": "string"}, "transform": {"type": "object"}},
                   "required": ["object_id", "transform"], "additionalProperties": False},
                  transform_object),
        SkillSpec("spatial.assign_material", "Assign Material", "Assign a simple base-colour material to an object.",
                  "1.0.0", ("material_edit",), ("spatial.write",),
                  {"type": "object", "properties": {"object_id": {"type": "string", "minLength": 1},
                                                    "base_color": {"type": "array", "items": {"type": "number",
                                                                                               "minimum": 0, "maximum": 1},
                                                                   "minItems": 3, "maxItems": 4},
                                                    "roughness": {"type": "number", "minimum": 0, "maximum": 1}},
                   "required": ["object_id", "base_color"], "additionalProperties": False},
                  {"type": "object", "properties": {"object_id": {"type": "string"}, "material": {"type": "object"}},
                   "required": ["object_id", "material"], "additionalProperties": False},
                  assign_material),
        SkillSpec("spatial.build_blockout", "Build Blockout", "Build the deterministic editable character blockout.",
                  "1.0.0", ("spatial_edit",), ("spatial.write",),
                  {"type": "object", "properties": {"goal": {"type": "string", "minLength": 3, "maxLength": 500}},
                   "required": ["goal"], "additionalProperties": False},
                  {"type": "object", "properties": {"created": {"type": "integer", "minimum": 1},
                                                    "note": {"type": "string"}},
                   "required": ["created", "note"], "additionalProperties": False},
                  build_blockout),
        SkillSpec("spatial.export_obj", "Export OBJ", "Export the spatial scene as a Wavefront OBJ file in the workspace.",
                  "1.0.0", ("scene_export",), ("workspace.write", "spatial.write"),
                  {"type": "object", "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 64,
                                                              "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]*\\.obj$"}},
                   "additionalProperties": False},
                  {"type": "object", "properties": {"path": {"type": "string"}, "bytes": {"type": "integer", "minimum": 1}},
                   "required": ["path", "bytes"], "additionalProperties": False},
                  export_obj),
        SkillSpec("memory.remember", "Remember", "Store a durable note in shared JARVIS memory.",
                  "1.0.0", ("memory_write",), ("memory.write",),
                  {"type": "object", "properties": {
                      "scope": {"type": "string", "enum": ["project", "task", "agent", "conversation", "knowledge"]},
                      "scope_id": {"type": "string", "minLength": 1, "maxLength": 120},
                      "content": {"type": "string", "minLength": 1, "maxLength": 4000},
                      "kind": {"type": "string", "maxLength": 40},
                      "tags": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 20},
                      "importance": {"type": "number", "minimum": 0, "maximum": 1}},
                   "required": ["scope", "scope_id", "content"], "additionalProperties": False},
                  {"type": "object", "properties": {"id": {"type": "string"}, "scope": {"type": "string"},
                                                    "scope_id": {"type": "string"}},
                   "required": ["id", "scope", "scope_id"], "additionalProperties": False},
                  remember),
        SkillSpec("memory.search", "Search Memory", "Retrieve relevant notes from shared JARVIS memory.",
                  "1.0.0", ("memory_read",), ("memory.read",),
                  {"type": "object", "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 500},
                                                    "scope": {"type": "string", "enum": ["project", "task", "agent",
                                                                                         "conversation", "knowledge"]},
                                                    "scope_id": {"type": "string", "maxLength": 120},
                                                    "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
                   "required": ["query"], "additionalProperties": False},
                  {"type": "object", "properties": {"count": {"type": "integer", "minimum": 0},
                                                    "items": {"type": "array"}},
                   "required": ["count", "items"], "additionalProperties": False},
                  search_memory),
        SkillSpec("workspace.write_note", "Write Note", "Write a bounded UTF-8 note inside workspace/notes.",
                  "1.0.0", ("workspace_write",), ("workspace.write",),
                  {"type": "object", "properties": {"name": {"type": "string", "minLength": 3, "maxLength": 80,
                                                              "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]*\\.(txt|md|json)$"},
                                                    "content": {"type": "string", "minLength": 1, "maxLength": 8000}},
                   "required": ["name", "content"], "additionalProperties": False},
                  {"type": "object", "properties": {"path": {"type": "string"}, "bytes": {"type": "integer", "minimum": 1}},
                   "required": ["path", "bytes"], "additionalProperties": False},
                  write_note),
        SkillSpec("workspace.read_note", "Read Note", "Read a bounded UTF-8 note from workspace/notes.",
                  "1.0.0", ("workspace_read",), ("workspace.read",),
                  {"type": "object", "properties": {"name": {"type": "string", "minLength": 3, "maxLength": 80,
                                                              "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]*\\.(txt|md|json)$"}},
                   "required": ["name"], "additionalProperties": False},
                  {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                   "required": ["path", "content"], "additionalProperties": False},
                  read_note),
        SkillSpec("workspace.delete_note", "Delete Note", "Delete a sandbox note (sensitive: needs user approval).",
                  "1.0.0", ("workspace_delete",), ("workspace.delete",),
                  {"type": "object", "properties": {"name": {"type": "string", "minLength": 3, "maxLength": 80,
                                                              "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]*\\.(txt|md|json)$"}},
                   "required": ["name"], "additionalProperties": False},
                  {"type": "object", "properties": {"deleted": {"type": "string"}},
                   "required": ["deleted"], "additionalProperties": False},
                  delete_note),
    ]
    for spec in specs:
        registry.register(spec)
