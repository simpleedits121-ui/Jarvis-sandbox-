# JARVIS Sandbox delivery status

This document describes the checked-in behavior of the Android app and local Termux worker. It separates verified integration from capabilities that still depend on external runtime files or additional implementation.

## Available workflow

1. In the Android **Agent** screen, set the local OpenAI-compatible endpoint and select an ID from `/models`. Only loopback endpoints are accepted. `llama-server` can expose a GGUF model through this interface, but JARVIS does not bundle that executable or model weights.
2. Send a scene request. The worker sends it to the configured local chat-completions endpoint. If no model answers, the supported deterministic room/lab/studio/workshop recipe can still run.
3. Tool actions go through the persistent trusted skill registry. Skills validate argument types, lengths, required fields, enabled state, and permission grants. The Agent screen lists the built-ins and can enable or disable them. File deletion, overwrite, and Blender execution only enqueue user approvals.
4. Scene construction creates a durable swarm task. The registered Spatial Forge skill claims a task-scoped geometry region, creates editable primitives/materials, exports a GLB, checks its GLB 2 header/version/declared length, marks the region complete, and releases the lease.
5. The coordinator runs its bounded dependency graph. Geometry checks persisted region objects, appearance checks constructed PBR materials, and quality checks the exported GLB structure. Project metadata records the goal, task, reasoning mode, swarm status, artifact size/hash, validation result, and version. The Android Agent screen displays project and swarm status. Project list, detail, and artifact download endpoints are available.

## Useful endpoints

- `GET /health`
- `GET|POST /api/v1/agent/config`
- `GET /api/v1/agent/local-models`
- `POST /api/v1/agent/chat`
- `GET /api/v1/skills`
- `PUT /api/v1/skills/{skill_id}/state`
- `GET /api/v1/projects?limit=50`
- `GET /api/v1/projects/{project_id}`
- `GET /api/v1/projects/{project_id}/artifact`
- `POST /api/v1/swarm/regions/schedule` partitions a bounded world region and atomically leases cells to available agents that declare region-construction capability.
- `GET /api/v1/swarm/tasks`, `GET /api/v1/swarm/regions/work`, and the existing lease, partition, build, boundary, recovery, and world-state APIs.

All worker APIs except `/health` require the configured bearer token when one is set. Non-loopback worker binding is refused without `JARVIS_ACCESS_TOKEN`. Expensive chat, 3D-job, and character-generation POST routes have per-client in-memory sliding-window limits (10, 6, and 3 requests per minute respectively); these limits reset on worker restart and are not a substitute for per-user quotas.

## Verification

The end-to-end test drives the authenticated FastAPI route with an explicitly mocked OpenAI-compatible test adapter. It verifies skill invocation, task creation, region lease/progress, geometry and GLB export, project persistence, and artifact download. This proves the integration boundary and workflow behavior; it does not prove neural inference because the test adapter returns a controlled response.

The Python worker suite runs in GitHub Actions with Python 3.12. The Android APK workflow builds the Compose client separately. Consult the workflow run attached to the exact branch commit for current results.

## Current limits

- Actual GGUF inference requires a separately installed local OpenAI-compatible runtime and model. This repository has not verified a specific Qwen or other GGUF model on a target Android device.
- Agent screen model output is collected as a complete response; streamed tokens are not yet surfaced.
- Most swarm specialists produce bounded coordination reports/checklists. Scene construction is performed by the Spatial Forge skill; geometry, appearance, and quality agents verify persisted scene evidence. Vision, research, coding, security, and recovery agents are not independent model-backed tool executors.
- Territory scheduling is exposed through deterministic partitioning and capability/load-aware atomic leases. Scene creation uses one task-scoped region; automatic multi-agent geometry subdivision/assembly and mesh welding are not implemented.
- Project memory and swarm/task state are local JSON records. There is no vector search, account identity system, or multi-user authorization. Rate-limit counters are in-memory and reset on worker restart.
- The generated scenes are editable procedural primitive blockouts. Image-to-3D neural reconstruction, production mesh topology, UV texture generation, and cinematic visual validation remain unavailable.
