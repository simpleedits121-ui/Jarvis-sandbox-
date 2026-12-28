# Phase 4 — Universal Geometry Construction Contract

Status: implementation contract; not a completion claim.

## Goal

Extend the existing JARVIS Nanobot Mesh, SpatialWorldStore and GeometryNanobot architecture with deterministic, editable mesh construction. Do not create a second scene database or a second swarm coordinator.

Phase 4 MVP accepts a validated construction specification, creates actual indexed mesh geometry, validates it, persists it as a nanobot scene, and returns an operation report plus OBJ export path.

## Existing authoritative types

Use the Phase 1–2 package types:

- jarvis_worker.nanobot.mesh.Mesh: vertices (list[Vec3]), polygon faces (list[tuple[int, ...]]), optional normals, name.
- jarvis_worker.nanobot.models.Vec3 and WorkBounds.
- jarvis_worker.nanobot.validation.validate_mesh and compare_meshes.
- jarvis_worker.nanobot.store.SpatialWorldStore as authoritative SQLite WAL persistence and revision store.
- GeometryNanobot.execute_operation for swarm-owned, bounded, transactional edits after initial construction.
- CooperativeSwarmCoordinator for multi-bot execution. Phase 4 must not implement a parallel coordinator.

## Proposed module boundary

Add worker/jarvis_worker/nanobot/construction.py.

The module owns pure geometry generation and composition only. It must not open SQLite, write scene files, call FastAPI, invoke an LLM, or create threads.

Proposed public API:

- make_box(size: Vec3, center: Vec3 = Vec3(0,0,0), name: str = "Box") -> Mesh
- make_cylinder(radius: float, height: float, segments: int = 16, center: Vec3 = ..., name: str = "Cylinder") -> Mesh
- make_uv_sphere(radius: float, rings: int = 8, segments: int = 16, center: Vec3 = ..., name: str = "Sphere") -> Mesh
- extrude_face(mesh: Mesh, face_index: int, distance: float) -> Mesh (returns a clone; never mutates caller input)
- combine_meshes(meshes: Sequence[Mesh], name: str = "Construction") -> Mesh (offset indices; preserve disconnected components)
- build_from_spec(spec: dict[str, Any]) -> Mesh (bounded declarative composition; no eval/code execution)

The final signatures must be reconciled with the Phase 1–2 branch before code is merged. Prefer positional-compatible defaults and the existing Vec3 model.

## Construction specification v1

Example:

    {
      "name": "tower",
      "parts": [
        {"id": "base", "primitive": "box", "size": [4, 1, 4], "position": [0, 0.5, 0]},
        {"id": "shaft", "primitive": "box", "size": [2, 5, 2], "position": [0, 3.5, 0]},
        {"id": "roof", "primitive": "cylinder", "radius": 1.6, "height": 1.5, "segments": 8, "position": [0, 6.75, 0]}
      ]
    }

MVP primitive allow-list: box, cylinder, uv_sphere. All dimensions must be finite, positive and bounded; segment/ring counts must be bounded. Reject unknown keys that could be interpreted as code. No Python eval, dynamic imports, shell, or remote provider.

## Persistence and execution boundary

1. Parse and validate the spec.
2. Generate a candidate Mesh in memory.
3. Run validate_mesh; reject invalid indices, non-finite coordinates, degenerate faces and non-manifold edges.
4. Persist using SpatialWorldStore.create_scene(scene_id, mesh, name=...) (or a new explicit atomic scene-creation method if the current implementation requires it).
5. For subsequent swarm edits, use GeometryNanobot.execute_operation so revision checks, region ownership, rollback and operation history remain authoritative.
6. Export using SpatialWorldStore.export_scene_obj.
7. Return counts, bounds, validation report, scene revision and OBJ path. Never report a successful build if persistence failed.

## Phase 4 MVP acceptance tests

- Box, cylinder and UV sphere have valid indices, finite coordinates, non-degenerate faces and closed manifold topology.
- Extrusion increases vertex/face counts and creates a closed result for a valid closed source face.
- Mesh composition offsets face indices correctly and preserves all source components.
- Invalid dimensions, non-finite values, excessive tessellation, invalid face indices and malformed specs are rejected.
- Build spec creates actual mesh geometry, persists through SpatialWorldStore, survives store restart, and exports an OBJ that reloads with matching vertex/face counts.
- Failure before persistence leaves no partially committed scene.
- Existing Phase 1–2 tests remain unchanged and pass.

## Explicit non-goals for this MVP

- Boolean union/difference/intersection (requires robust solid-kernel strategy; do not fake with overlapping meshes).
- Sculpting, remeshing, UV unwrapping, materials/textures, rigging, image-to-3D.
- Neural planning or swarm scheduling (Phase 3).
- Android UI changes.

## Integration rule

The Phase 3 planner should output a typed construction spec and/or typed geometry tasks that call this module. It must not invent Python snippets. Phase 3 owns what to build and task ordering; Phase 4 owns deterministic mesh generation and composition; Phase 1–2 own bounded mesh mutation, persistence, validation and swarm commits.
