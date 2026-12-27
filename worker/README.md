# JARVIS Swarm Worker (Android / Termux)

This is the local execution gateway for JARVIS Sandbox. It runs on the same Android phone in Termux; no PC or cloud PC is required for the worker coordinator and procedural scene workers.

## Start on Android

1. In Termux, allow shared storage once:
   ```bash
   termux-setup-storage
   ```
2. Install Python if needed:
   ```bash
   pkg update -y && pkg install python -y
   ```
3. From the extracted repository:
   ```bash
   cd ~/storage/downloads/JarvisSandbox/worker
   bash run_termux.sh
   ```
4. Keep Termux running. In JARVIS Sandbox open **Agent**. The default worker URL is `http://127.0.0.1:8765`.

The Python virtual environment is kept under Termux's private home. Generated projects are stored in `~/storage/downloads/JARVIS_WORKSPACE` so they can be opened by Android apps.

## What is implemented

- Local model router: supports a local OpenAI-compatible model endpoint. Remote model fallback is disabled.
- Local model requests are bounded to 512 output tokens and request a JSON Schema constrained tool-plan response. Only one model request is admitted at a time; concurrent requests fail fast into the deterministic fallback instead of queuing against the single-slot server. The registry still validates every tool name, input schema, skill state and permission before execution.
- Local CPU fallback: a built-in rule-based director can still create a procedural laboratory/room scene when no model endpoint is configured.
- Specialized lightweight workers: geometry, materials, world layout, cinematography/animation plan and quality validation.
- Scene outputs: `scene_preview.obj`, `scene_preview.mtl`, `scene_spec.json`, `scene.py`, and a README.
- Approval queue: deletion, overwriting an existing file and Blender script execution require explicit approval in the Android Agent screen.
- Workspace file uploads stream in 1 MiB chunks, enforce a 100 MiB cap, and replace an existing file atomically only after the full upload passes validation.
- No unrestricted shell tool is exposed to the model.

## Connect a local GGUF model

Run a local inference server on the same phone that exposes an OpenAI-compatible `/v1/chat/completions` endpoint. With a compatible `llama-server` binary installed, launch it through the repository helper:

```bash
pkg update
pkg install openssl llama-cpp curl
mkdir -p "$HOME/models"
curl --fail --location --retry 3 --continue-at - \
  'https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf' \
  -o "$HOME/models/qwen2.5-0.5b-instruct-q4_k_m.gguf"
printf '%s  %s\n' '74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db' \
  "$HOME/models/qwen2.5-0.5b-instruct-q4_k_m.gguf" | sha256sum -c -
cd ~/storage/downloads/JarvisSandbox/worker
JARVIS_GGUF_MODEL="$HOME/models/qwen2.5-0.5b-instruct-q4_k_m.gguf" bash run_local_gguf.sh
```

This uses the Qwen organization’s Qwen2.5 0.5B instruct Q4_K_M GGUF as a small starter model (Apache-2.0). The model download is 491,400,032 bytes and requires an internet connection; its upstream SHA256 is checked before use, and inference after download is local. A 0.5B model can follow simple instructions, but it is not strong enough for reliable complex planning or coding.

The helper checks the model file, llama-server executable, context and thread settings, and available memory before starting the server. It binds only to `127.0.0.1`, uses one inference slot, defaults to a 2048 token context, at most four CPU threads and CPU inference, and disables llama.cpp busy polling to reduce idle CPU use. You can set `JARVIS_LLAMA_CONTEXT` (512–8192), `JARVIS_LLAMA_THREADS` (1–8), `JARVIS_LLAMA_PORT`, and `JARVIS_LLAMA_SERVER_BIN` for a compatible build. It requires available memory of at least 120% of the GGUF file size; this is a conservative preflight estimate, not a guarantee that a model will fit because context/KV cache and runtime overhead vary by architecture.

Keep the server running, then in JARVIS Sandbox → Agent → Model settings set:

- Local URL: `http://127.0.0.1:8080/v1`
- Local model ID: the model ID reported by that server (some servers accept `local-model`)

This project does not bundle model weights or the llama.cpp executable. The helper launches a user-installed llama.cpp compatible server; it does not install a runtime or download model weights. CPU inference quality and speed depend on model size, quantization and available RAM. Qwen2.5-0.5B-Instruct Q4_K_M was loaded and exercised through the worker API on the current Android ARM64 Termux device; see `docs/DELIVERY_STATUS.md` for measured results and limitations. Other devices and model files need their own resource checks.

## Local-only model routing

Remote model fallback is disabled in this distribution. The worker calls only the configured local OpenAI-compatible endpoint. One default model ID can be overridden for chat, scene planning or swarm review; all routes share one inference slot. If a route is unavailable, deterministic local workers remain available for the built-in scene recipe. The settings API ignores remote endpoint and key fields and does not persist or return remote credentials.

Scene requests through Agent create a persistent swarm task. The registered Spatial Forge skill claims a task-scoped geometry region, builds the scene, exports and structurally validates a GLB, records region progress, and releases the lease. The worker stores a versioned project record with artifact hash. The automated end-to-end test uses a mocked OpenAI-compatible adapter; real local Qwen inference was verified separately on the current Android device, but its weak tool planning fell back to the deterministic workshop recipe.

Skill endpoints: `GET /api/v1/skills` lists the built-in trusted handlers and schemas; `PUT /api/v1/skills/{skill_id}/state` persists enable/disable state. Project endpoints: `GET /api/v1/projects`, `GET /api/v1/projects/{project_id}`, and `GET /api/v1/projects/{project_id}/artifact`.

## Blender / Android limitation

The local workers generate a real OBJ geometry preview and a deterministic Blender Python script. If a `blender` command-line executable is installed in Termux, the worker can run the script after explicit approval. The Android Blender app is a separate Android application sandbox: Termux cannot silently access its embedded Python or control its UI unless that specific Blender build exposes an automation interface. On Android builds without that interface, import `scene_preview.obj` in Blender and use `scene.py` only if the app supports its Scripting workspace. A `.blend` file is created only when Blender actually executes the script.

The OBJ preview is a lightweight blockout mesh; the Blender Python script uses the intended primitive shapes and materials. The first procedural character output is a mannequin placeholder, not a photoreal reconstruction, production facial rig or animation-ready human. Photo-to-identity 3D reconstruction remains a separate model integration milestone.

## Security

- Worker binds to `127.0.0.1` by default.
- Do not bind to `0.0.0.0` or expose the API to the internet.
- If you deliberately enable LAN access, set a long `JARVIS_ACCESS_TOKEN` and keep it private.
- AI tools cannot run arbitrary shell commands.
- Destructive operations and Blender script execution require approval.

## API

With the worker running, open `http://127.0.0.1:8765/docs` in a browser on the phone.

\n## Local-only mode (v0.4)\nRemote model fallback and external image-to-3D provider calls are disabled. Configure only a local OpenAI-compatible GGUF server. With no local model configured, deterministic workers and the Swarm coordination API remain available; they do not provide neural reasoning or actual Blender UI control.\n\n## Swarm API\n- `GET /api/v1/swarm/agents`\n- `POST /api/v1/swarm/tasks` with `{"goal":"..."}`\n- `GET /api/v1/swarm/tasks`\n- `GET /api/v1/swarm/tasks/{task_id}`\n- `POST /api/v1/swarm/tasks/{task_id}/run`
- `POST /api/v1/swarm/tasks/recover` with `task_ids` (1–5) retries selected blocked tasks in a resource-bounded batch. Successful agent checkpoints are preserved; missing, non-blocked, and retry-exhausted tasks are reported individually.\n- `GET /api/v1/swarm/tasks/{task_id}/messages`\n- `GET /api/v1/swarm/agents/{agent_id}/memory`\n

## Character Forge v0.6
The offline generator creates a smoother, more detailed stylized blue-haired maid character with indexed meshes, averaged vertex normals, layered eye geometry, curved tapered hair locks, a flared layered skirt, and separate garment/accessory parts. Outputs include GLB, OBJ, MTL, and a JSON report. This is still procedural stylized geometry: UV texture maps, production rigging, skin weights, animation, and cinematic reconstruction are not implemented.


## NanoSwarm entity leases (conflict prevention)

Agents can claim a shared world entity before editing it. Leases are persisted in the swarm workspace, expire automatically, and prevent another agent/task from claiming the same entity while the claim is active. The same agent and task can renew their lease. Only the matching agent and lease ID can release it.

- `POST /api/v1/swarm/leases` with `agent_id`, `entity_id`, optional `task_id`, and `ttl_seconds` (5–300).
- `GET /api/v1/swarm/leases` lists active claims.
- `POST /api/v1/swarm/leases/release` with `agent_id`, `entity_id`, and `lease_id`.

This is a coordination primitive, not a physics or geometry engine. A game/scene adapter must acquire a lease before applying an entity-changing operation and release it when the operation completes. Expiration provides recovery if a worker exits unexpectedly.


## NanoSwarm spatial territory reservations

Agents can reserve axis-aligned 3D world regions before construction work. Reservations use half-open bounds, so regions that share a face/edge can be worked on in parallel, while any positive-volume overlap is rejected. Claims persist in the worker workspace, expire automatically, can be renewed by the same agent/task, and can only be released by the matching owner and lease ID.

- `POST /api/v1/swarm/regions` with `agent_id`, `region_id`, `bounds` (`min` and `max`, each a three-number `[x, y, z]` vector), optional `task_id`, and `ttl_seconds` (5–300).
- `GET /api/v1/swarm/regions` lists active region claims.
- `POST /api/v1/swarm/regions/release` with `agent_id`, `region_id`, and `lease_id`.

Example bounds: `{"min":[0,0,0],"max":[16,32,16]}`. This is a coordination API; scene adapters still need to acquire a region reservation before applying geometry edits. It does not itself generate or modify geometry.


### Deterministic territory partitioning and boundary handoffs

- `POST /api/v1/swarm/regions/partition` accepts a root `region_id`, 3D `bounds`, and `[x, y, z]` divisions. It returns stable cell IDs such as `terrain/0/1/2` and non-overlapping half-open bounds. Each axis supports 1–16 divisions and a request is capped at 512 cells.
- `POST /api/v1/swarm/boundaries` publishes a boundary artifact from an agent that currently owns the referenced region lease. Include `recipient_agent_id`, `boundary_id`, `axis`, `side`, `coordinate`, two-dimensional `span`, and a small JSON `data` object.
- `GET /api/v1/swarm/boundaries?agent_id=...&status=pending` lists handoffs involving an agent; omit filters to list all.
- `POST /api/v1/swarm/boundaries/{boundary_id}/acknowledge` accepts `agent_id`, `decision` (`accepted` or `rejected`), and optional `note`. Only the designated recipient can decide, and a decision is immutable.

Boundary publication is tied to a live producer region lease, preventing an agent from publishing a handoff after losing ownership. This records and validates handoff metadata; it does not yet weld meshes or modify geometry automatically.


- `POST /api/v1/swarm/regions/batch` atomically acquires 1–64 region claims. Each claim includes `agent_id`, `region_id`, `bounds`, optional `task_id`, and optional `ttl_seconds`. The operation either grants every claim or grants none; overlapping cells or an existing reservation reject the whole batch. Repeating an identical owner/task/region/bounds claim renews its lease.
- `POST /api/v1/swarm/regions/schedule` partitions a world AABB and atomically leases cells to available agents that declare `region_construction`. It uses deterministic least-load assignment and caps each batch at 64 cells.

Boundary handoffs are geometrically checked: the producer boundary must lie exactly on the producer region face, the recipient must hold a live reservation for a face-adjacent region, and the declared two-dimensional span must fit inside the shared face. Merely naming another agent is not sufficient.


### Region execution progress

- `POST /api/v1/swarm/regions/work` records owner-reported progress for an active region lease. Supported states are `claimed`, `building`, `blocked`, `ready`, and `complete`; `ready` and `complete` require 100% progress. State transitions are checked and each region keeps a bounded history.
- `GET /api/v1/swarm/regions/work?agent_id=...&status=...` filters the persisted work ledger. A new lease on a reclaimed region starts a fresh progress record rather than inheriting the previous owner's checkpoint.
- `POST /api/v1/swarm/regions/assemble` accepts a swarm `task_id` and 1–64 `region_ids`. Every region must have completed task-owned work, persisted geometry owned by that worker, and objects within the recorded region bounds. Adjacent regions with different owners require an accepted boundary handoff. The endpoint exports and validates a provenance-bearing GLB; it does not weld meshes.

This ledger tracks coordination and reported progress; it does not independently verify generated geometry or claim that a physical construction step occurred.


### First procedural terrain construction worker

NanoSwarm region builds now accept create_terrain_chunk alongside primitive placement. A terrain chunk stores editable width, depth, amplitude, grid resolution, and deterministic seed parameters. The local GLB exporter converts it into a triangulated heightfield mesh with generated normals. Height samples are evaluated in world coordinates from the chunk transform, so adjacent chunks with matching seed, grid spacing and amplitude share exact edge heights and central-difference normals. Resolution is bounded to 2–64 cells per axis (maximum 4,225 vertices per chunk). This is procedural heightfield terrain, not voxel/SDF underground geometry or a full erosion simulation.


### BOT-001 real triangle-mesh worker

BOT-001 is a separate geometry path from the primitive scene blockout. It accepts OBJ or indexed triangle-mesh JSON, inspects vertex/face counts, local bounds, boundary edges, non-manifold edges and degenerate faces, and can split one in-bounds triangle by adding its centroid and replacing the face with three triangles. The operation checks the expected mesh revision, validates the staged result, and atomically persists the new geometry with a before/after SHA-256 report. A rollback restores the previous geometry as a new revision. Failed bounds, validation or revision checks leave the stored mesh unchanged. The worker uses standard-library Python and caps each mesh at 20,000 vertices / 40,000 faces, OBJ uploads at 8 MiB, and the store at 128 meshes.

- `POST /api/v1/spatial/meshes` accepts `{"name":"Triangle","vertices":[[0,0,0],[1,0,0],[0,1,0]],"faces":[[0,1,2]]}`.
- `POST /api/v1/spatial/meshes/obj` accepts `{"name":"Triangle","obj":"v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n"}`. Polygon faces are fan-triangulated; positive and negative vertex indices are supported.
- `GET /api/v1/spatial/bot-001` returns BOT-001 state and compact summaries of its persisted meshes.
- `GET /api/v1/spatial/meshes/{mesh_id}/inspect` returns topology and revision evidence.
- `GET /api/v1/spatial/meshes/{mesh_id}` returns the persisted indexed geometry and operation history.
- `POST /api/v1/spatial/meshes/{mesh_id}/bot-001/split-face` accepts `face_index`, `expected_revision`, a bot `position` / `rotation`, and world-space `bounds` with `min` / `max` vectors.
- `POST /api/v1/spatial/meshes/{mesh_id}/bot-001/transform` applies bounded rigid rotation/translation to selected vertex indices (or all vertices if omitted), validates the full mesh and records an inverse vertex patch.
- `GET /api/v1/spatial/meshes/{mesh_id}/export.obj` exports the actual current mesh with its revision and SHA-256 in response headers.
- `POST /api/v1/spatial/meshes/{mesh_id}/bot-001/rollback` accepts the current `expected_revision` and restores the prior mesh once.

The Android Spatial Forge screen can import an OBJ through the system document picker, split its first face, save the current mesh as OBJ, and roll back the latest split. GLB decoding is not implemented. This is one bounded geometry worker, not yet a cooperative multi-bot swarm.

### Bounded shared-mesh bot coordinator

`GET /api/v1/spatial/swarm` reports persisted bot/task counters and resource metrics. `POST /api/v1/spatial/meshes/{mesh_id}/swarm/construction` accepts distinct stable `face_ids`, `bot_count` (1–100), a world-space `bounds` box and optional face-ID dependency map. Dependency waves are ordered and failed prerequisites block dependent work. Each logical bot receives real face-split work against the same persistent mesh. At most four worker threads are scheduled; disjoint face preparations may run concurrently and commits use stable-ID compare-and-swap under the geometry lock. Each commit advances the mesh revision, and inverse patches are scoped to their originating operation. Duplicate face assignments and active face-region leases are rejected. Failed or interrupted tasks can be resubmitted through `POST /api/v1/spatial/swarm/runs/{run_id}/recover` with corrected bounds. Task queues cap at 500.
