# JARVIS Sandbox delivery status

This document describes the checked-in behavior of the Android app and local Termux worker. It separates verified integration from capabilities that still depend on external runtime files or additional implementation.

## Available workflow

1. In the Android **Agent** screen, set the local OpenAI-compatible endpoint and select an ID from `/models`. Only loopback endpoints are accepted. `llama-server` can expose a GGUF model through this interface, but JARVIS does not bundle that executable or model weights.
2. Send a scene request. The worker sends it to the configured local chat-completions endpoint, with a 512-token output cap and a JSON Schema constrained plan. If no model answers, the supported deterministic room/lab/studio/workshop recipe can still run.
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

The automated end-to-end test drives the FastAPI route with an explicitly mocked OpenAI-compatible test adapter. It verifies skill invocation, task creation, region lease/progress, geometry and GLB export, project persistence, and artifact download. This test proves integration behavior but does not stand in for neural inference.

On 2026-12-22, this Android ARM64 Termux environment also ran a real local inference check using Termux `llama-cpp` 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. `worker/run_local_gguf.sh` loaded the 491,400,032-byte GGUF on `127.0.0.1:8080`; its SHA256 matched the upstream LFS object (`74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db`). `/v1/models` discovered the loaded model and an actual `/v1/chat/completions` request returned HTTP 200. A JSON-schema constrained call through the Python model adapter produced a valid `reply` and `actions` object. The worker was then configured against that endpoint: `/api/v1/agent/chat` returned `provider=local`; a “build a compact workshop scene” request ran through the model adapter, registered skill boundary, Spatial Forge skill and swarm coordinator, persisted a `completed` project, and returned a GLB. The small model proposed one malformed scene action, which failed safely; the task-level spatial recipe then built the workshop blockout. Project detail showed `reasoning_mode=local_model`, `swarm_status=review`, and no validation error. Artifact download returned 69,336 bytes whose SHA256 matched persisted metadata (`5f1edf3211f46e02b5bbcaf060e26d2a5e45a43b3accb8c591d0f1a9fa75cb61`). Generation reached about 18 tokens/second in the server’s timing output at 1024 context. After generation, the llama-server process CPU tick count did not increase during a five-second idle sample with the launcher’s `--poll 0` setting.

The 0.5B model’s text and tool arguments were weak; schema constrained output guarantees shape, not sound planning. The workshop geometry came from the registered deterministic Spatial Forge recipe selected from the request, not from the model designing a reliable object plan. This verifies real model loading and routing plus the integrated construction pipeline; it does not establish high-quality reasoning from this small model. The live check exercised the worker HTTP API; Android UI behavior is separately build-verified, not manually exercised against this server in the UI.

The Python worker suite runs in GitHub Actions with Python 3.12. On commit `072d299`, the worker workflow passed 124 tests ([run 51110142001](https://github.com/simpleedits121-ui/Jarvis-sandbox-/actions/runs/51110142001)); the local Termux/Python 3.14 suite also passed 124 tests with compatibility dependencies. The Android APK workflow passed on the latest app-changing commit `d90d685` ([run 51103128253](https://github.com/simpleedits121-ui/Jarvis-sandbox-/actions/runs/51103128253)). Later commits in this delivery only change worker or documentation files, so the APK workflow did not run again.

## Current limits

- Real GGUF inference was verified in the current Android ARM64 Termux environment with Qwen2.5-0.5B-Instruct Q4_K_M and llama.cpp 1.2.0. Runtime and weights are installed separately and are not bundled in the repository. This small model is weak at general planning, and other target devices/models still need their own performance and memory checks.
- Agent screen model output is collected as a complete response; streamed tokens are not yet surfaced.
- Most swarm specialists produce bounded coordination reports/checklists. Scene construction is performed by the Spatial Forge skill; geometry, appearance, and quality agents verify persisted scene evidence. Vision, research, coding, security, and recovery agents are not independent model-backed tool executors.
- Territory scheduling is exposed through deterministic partitioning and capability/load-aware atomic leases. Scene creation uses one task-scoped region; automatic multi-agent geometry subdivision/assembly and mesh welding are not implemented.
- Project memory and swarm/task state are local JSON records. There is no vector search, account identity system, or multi-user authorization. Rate-limit counters are in-memory and reset on worker restart.
- The generated scenes are editable procedural primitive blockouts. Image-to-3D neural reconstruction, production mesh topology, UV texture generation, and cinematic visual validation remain unavailable.
