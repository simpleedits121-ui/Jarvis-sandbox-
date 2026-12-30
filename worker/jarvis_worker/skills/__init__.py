"""Permissioned skill registry and built-in skills."""
from typing import Any

from ..spatial.graph import execute_geometry_graph
from .builtins import register_builtin_skills as _register_builtin_skills
from .registry import (
    SkillContext, SkillError, SkillExecutionError, SkillInputError, SkillNotFoundError,
    SkillOutputError, SkillRegistry, SkillSpec,
)


def register_builtin_skills(registry: SkillRegistry, *, spatial: Any, memory: Any) -> None:
    """Register core skills plus the native geometry-graph execution skill."""
    _register_builtin_skills(registry, spatial=spatial, memory=memory)

    def execute_geometry(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
        result = execute_geometry_graph(spatial, args["graph"], worker=f"skill:{ctx.actor}")
        return {
            "output": result,
            "summary": f"Executed geometry graph ({result['executed_nodes']} nodes, {result['object_count']} objects)",
            "artifacts": [{"kind": "geometry_graph", "graph_hash": result["graph_hash"]}],
        }

    registry.register(SkillSpec(
        "spatial.execute_graph", "Execute Geometry Graph",
        "Validate and execute a bounded editable geometry-operation graph in the Spatial Forge.",
        "1.0.0", ("spatial_edit",), ("spatial.write",),
        {"type": "object", "properties": {"graph": {"type": "object"}},
         "required": ["graph"], "additionalProperties": False},
        {"type": "object", "properties": {
            "graph_hash": {"type": "string", "minLength": 64, "maxLength": 64},
            "executed_nodes": {"type": "integer", "minimum": 1},
            "object_count": {"type": "integer", "minimum": 1},
            "node_outputs": {"type": "object"}},
         "required": ["graph_hash", "executed_nodes", "object_count", "node_outputs"],
         "additionalProperties": False},
        execute_geometry,
    ))


__all__ = [
    "SkillContext", "SkillError", "SkillExecutionError", "SkillInputError", "SkillNotFoundError",
    "SkillOutputError", "SkillRegistry", "SkillSpec", "register_builtin_skills",
]
