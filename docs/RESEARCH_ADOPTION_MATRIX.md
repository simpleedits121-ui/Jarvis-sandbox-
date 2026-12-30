# JARVIS Universal 3D Forge — Research & Adoption Matrix

**Updated:** 2026-12-30  
**Target runtime:** Android + Termux, Python worker, Kotlin/Compose client, local-first GGUF inference.  
**Rule:** extend the existing SpatialEngine, SwarmRuntime, Planner, SkillRegistry and workspace persistence. Do not introduce a second scene database, coordinator or mandatory cloud dependency.

## Research areas

| Area | Project / method | What is useful | Decision for JARVIS | Main constraint |
|---|---|---|---|---|
| Procedural geometry graphs | [TopoTopo](https://github.com/topotopo-dev/topotopo) | Editable JSON node graphs, deterministic graph cooking, content hashes, incremental edits, agent inspection | Adapt graph schema, deterministic ordering and hash concepts in the existing Python Spatial Forge | Full engine is Node.js 22+ and far broader than the current worker; no direct Android/Termux integration assumed |
| Agent-first modeling | [Marmor](https://github.com/AndreaDev3D/Marmor) | Compact agent DSL, strict execution, geometry reports, inspect/lint/render/export workflow | Adapt the narrow tool contract and inspect-before/after loop; do not vendor source | GPL-3.0-or-later; current engine/runtime/platform compatibility must be separately assessed |
| Solid mesh operations | [Manifold](https://github.com/elalish/manifold) | Robust Boolean operations with manifold-solid guarantees and JS/WASM/C++ interfaces | Keep as a later optional kernel behind an adapter; do not make it a prerequisite for primitive blockouts | Input meshes must satisfy its manifold contract; Android native build/package still needs verification |
| Parametric CAD | [build123d](https://github.com/build123d/build123d) | Typed B-rep operations and readable parametric modeling | Use as a reference for operation semantics and dimensions; consider only for desktop/Linux worker | OpenCascade/OCP native dependency is not established for Android Termux |
| Mesh inspection | [Open3D](https://www.open3d.org/docs/latest/tutorial/geometry/mesh.html) | Edge/vertex manifold checks, self-intersection, orientability, watertightness | Port small checks or use in an optional desktop validation adapter; keep validator output evidence-based | Open3D is a large native package and not selected for the Android worker |
| Mesh utilities | [Trimesh](https://trimesh.org/) | Import/export, bounds, mesh metadata, common mesh operations | Evaluate for Python worker only after testing install size and supported Termux wheels | Python package API stability is not guaranteed; pin a tested version if adopted |
| Android rendering | [Google Filament](https://github.com/google/filament) | Mobile PBR rendering, glTF loading, Vulkan/OpenGL backend | Preferred candidate for a future native Android preview adapter; first inspect the existing renderer and AETHER integration | Keep runtime and asset tools on the same release; no version bump without Android build verification |
| Image-to-3D | [TRELLIS.2](https://github.com/microsoft/TRELLIS.2) | High-detail geometry with PBR attributes and arbitrary topology | Optional external/Colab asset-generation provider; convert outputs into editable JARVIS scene assets | Upstream documents Linux and at least 24 GB NVIDIA GPU; not a Moto G96 offline target |
| Image-to-3D alternatives | [Hunyuan3D](https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1), [InstantMesh](https://github.com/TencentARC/InstantMesh) | Candidate shape/texture generation backends | Keep behind a provider interface; benchmark output topology, texture quality, runtime and VRAM before selecting | Hardware, model and dependency requirements vary; do not bundle weights in the Android app |
| Swarm planning | Existing JARVIS Planner + SwarmRuntime | Validated dependency DAG, bounded workers, permissioned skills, checkpoints, recovery and corrective rounds | Preserve and extend; geometry graph execution is now exposed as a permissioned skill | Do not add LangGraph/CrewAI/ROS as a second orchestrator without a demonstrated gap |
| Shared spatial memory | Existing JARVIS scene store + shared memory | Stable object IDs, regions, operation history, checkpoints and task-scoped context | Keep one source of truth; future work should add object-level revisions and spatial queries to this store | Avoid duplicate scene DBs and uncoordinated agent writes |
| Multi-agent workflow runtime | [LangGraph](https://github.com/langchain-ai/langgraph) | Stateful graph execution, durable checkpoints, streaming and human-in-the-loop interrupts | Reuse its design patterns only; JARVIS already has dependency DAGs, checkpoints, retries, recovery and approvals | Adding a second runtime duplicates the existing coordinator and adds dependencies |
| Multi-agent framework (historical) | [Microsoft AutoGen](https://github.com/microsoft/autogen) | Conversable agents and group-chat patterns are useful historical references | Do not adopt; inspect interaction patterns only | Upstream repository is archived and no longer maintained |
| Scene composition | [OpenUSD](https://openusd.org/) | Layer stacks, references, payloads and non-destructive overrides for large collaborative scenes | Consider as an authoring/interchange bridge if multi-tool scene composition becomes a real requirement | Large C++ ecosystem; not a lightweight Android runtime or replacement for the local scene store |
| Runtime asset format | [glTF 2.0 / GLB](https://www.khronos.org/gltf/) | Portable scene hierarchy, meshes, PBR materials, textures, skins and animation | Keep GLB as the delivery/import boundary; retain editable operations in JARVIS graph and scene metadata | glTF is a runtime delivery format, not a complete procedural authoring history |
| Physics and collision | [Rapier3D](https://rapier.rs/) | Cross-platform rigid-body simulation, joints, collision events and scene queries | Evaluate after actual mesh generation for collision-aware placement and physical validation | Rust/native integration and Android arm64 packaging must be benchmarked first |
| Multi-view reconstruction | [VGGT](https://github.com/facebookresearch/vggt) | Estimates camera parameters, point maps, depth maps and 3D tracks from multiple views | Optional GPU vision stage when users provide several images/views | PyTorch model pipeline; not a realistic always-on Moto G96 local model |
| Image segmentation | [SAM 2](https://github.com/facebookresearch/sam2) | Promptable image/video masks and object tracking | Optional vision preprocessor to isolate object parts and reference regions | Model weights and inference requirements make it a separate vision backend, not a core worker dependency |

## License and provenance notes

- TopoTopo states Apache-2.0. Its implementation is not copied into this repository; only general design patterns are adapted.
- Marmor states GPL-3.0-or-later and is itself derived from Forma/Sculta under the same license. No Marmor source is vendored here.
- Manifold states Apache-2.0. No source or binary is vendored here.
- build123d states Apache-2.0. No source is vendored here.
- Open3D states MIT. No source is vendored here.
- Filament is Apache-2.0. No source or binary is vendored here.
- TRELLIS.2 code/model cards state MIT, but its native dependencies and model weights have separate compatibility and packaging requirements. No weights or source are bundled here.

Before copying any third-party implementation, re-check the exact upstream commit, LICENSE, NOTICE, bundled dependency licences, and whether the copied files bring additional obligations. This document is an engineering assessment, not legal advice.

## Adapted into JARVIS in this change

### Geometry operation graph v1

Added `worker/jarvis_worker/spatial/graph.py` and exported its API from `spatial/__init__.py`.

- Graph format is JSON-compatible and versioned (`version: 1`).
- Node IDs are stable, unique identifiers.
- Supported operations: `primitive`, `transform`, `assign_material`, `rename`.
- Edit nodes reference an earlier or later node by ID; the validator derives dependency edges and computes a deterministic topological order.
- Full validation occurs before mutation: supported operation/type, finite numeric values, bounded dimensions, transform shape, material channels, target existence, duplicate IDs and cycles.
- SHA-256 graph fingerprint is independent of input node-list order.
- Execution delegates to the existing `SpatialEngine.operation()` API; it does not create a second scene representation.
- Execution rolls scene objects and construction events back if a later operation fails.
- Exposed as `spatial.execute_graph`, a normal JARVIS permissioned skill requiring `spatial.write` and `spatial_edit` capability.

### Explicitly not implemented yet

- Triangle mesh generation, booleans, SDF/voxel meshing, remeshing, UVs or texture baking.
- A second coordinator, database, render engine or external model service.
- Automatic image understanding or claims of visual validation.
- Direct upstream source vendoring.

## Next engineering gates

1. Verify this branch's worker tests and Android build after syncing it to the device.
2. Add actual mesh output to SpatialEngine before introducing a Boolean kernel.
3. Add mesh validation reports (bounds, finite vertices, degenerate triangles, edge manifoldness, watertightness and self-intersection) with clear `pass/fail/unknown` states.
4. Benchmark a candidate mesh kernel on Android arm64/Termux before adopting it.
5. Connect the graph skill to a model-generated plan and require inspector evidence before a task can be marked visually accepted.
6. Only then add image-to-3D model providers and native Filament preview integration.

## Upstream references

- https://github.com/topotopo-dev/topotopo
- https://github.com/AndreaDev3D/Marmor
- https://github.com/elalish/manifold
- https://github.com/build123d/build123d
- https://www.open3d.org/docs/latest/tutorial/geometry/mesh.html
- https://trimesh.org/
- https://github.com/google/filament
- https://github.com/microsoft/TRELLIS.2
- https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1
- https://github.com/TencentARC/InstantMesh
- https://github.com/langchain-ai/langgraph
- https://github.com/microsoft/autogen
- https://openusd.org/
- https://www.khronos.org/gltf/
- https://rapier.rs/
- https://github.com/facebookresearch/vggt
- https://github.com/facebookresearch/sam2
