# JARVIS Swarm Architecture (v0.4)

## Execution topology

- Android app: UI, worker connection, model settings, chat, approvals and file exchange.
- Termux worker: local FastAPI gateway bound to loopback; owns the workspace and executes allow-listed tools.
- Brain routing: optional local OpenAI-compatible GGUF endpoint; deterministic local worker recipe when no local model is configured or the endpoint fails. Remote inference is disabled in this distribution. `worker/run_local_gguf.sh` launches an installed llama.cpp compatible server with a loopback bind and conservative memory/context/thread checks.
- Local model selection: one default model ID with optional `chat`, `scene`, and `review` route overrides. The IDs must already be served by the configured endpoint; all routes share one inference slot and do not trigger additional model loads.
- CPU worker team: geometry, materials, world layout, cinematography/animation planning and quality validation. These are lightweight deterministic modules, not multiple large neural networks.
- Blender adapter: creates a safe Blender Python scene script and OBJ/MTL preview. It can run a Blender CLI only if one is actually installed in Termux; Android Blender's app sandbox is not silently controlled.

## Request lifecycle

1. User sends an instruction from Agent screen.
2. Android sends the message and recent conversation history to `/api/v1/agent/chat`.
3. Worker tries the configured local model endpoint; on failure it records the error and uses the deterministic local worker path.
4. Model returns a JSON plan using the fixed tool allow-list.
5. Worker validates arguments and invokes local tools.
6. Destructive operations create approval records; the app displays Approve / Reject controls.
7. Scene requests create a persisted swarm task before planning. The Spatial Forge skill claims a task-scoped region, constructs bounded primitives, validates and exports a GLB, then records region completion and releases the lease.
8. The worker runs the dependency-ordered swarm coordination pass, records a project version with artifact provenance, and returns the project/task IDs to the Android Agent screen.

## Safety boundaries

- No arbitrary shell execution is exposed to the model.
- Workspace paths are canonicalized and traversal is rejected.
- Existing-file overwrites, deletion and Blender script execution require approval.
- Worker binds to localhost by default. LAN binding requires an access token.
- Configured bearer tokens are compared with a constant-time primitive; a non-loopback bind without a token is rejected.
- Local model URLs are restricted to localhost/loopback, redirects are disabled, and inference responses are capped at 1 MiB before parsing.
- Model settings are stored under Termux private home (`~/.config/jarvis-sandbox/agent-settings.json`) with owner-only permissions; remote credentials are not used or returned by this local-only distribution.
- Model route names are limited to the three supported task types and validated before persistence; model IDs are treated as untrusted input and passed only as JSON data to the loopback endpoint.
- Workspace uploads are copied in bounded chunks to a temporary file and atomically replace the destination only after the configured byte limit is satisfied.
- Agent task and 3D job records use atomic same-directory replacement. Agent task creation is rate-limited and capped at 1,000 persisted records; interrupted task status is recovered as blocked.
- Worker restart recovery pages across the full 1,000-record swarm task cap. Agent execution-slot waits have a 60-second deadline and return timed-out work to the existing blocked-task recovery path.
- Every blocked-task resume consumes the same persisted three-attempt budget, including calls through the ordinary run endpoint; exhausted direct runs return HTTP 409.
- Region builds validate the full rotated primitive bounds and terrain footprint/height envelope against the caller's live lease before committing the geometry batch.
- Completed region records retain their leased bounds. The assembly endpoint verifies region ownership, completion, geometry bounds, and accepted shared-face handoffs whose producer/recipient still match the region owners, then atomically exports one editable GLB with region provenance.
- Spatial objects retain stable IDs, owning worker, revision number and update provenance; scene revisions persist across restart and are embedded in GLB extras with the object metadata.
- Model actions execute only through registered, schema-checked skills with permission grants. Skill activation is persisted; destructive tools can only create approval requests.
- Skill handler results are checked against each registered output schema before they are returned; invalid outputs are redacted to a generic failure and recorded in the audit ledger.

## Current limits

- No GGUF weights or inference binary are bundled. A llama.cpp compatible server and model must be installed separately; the Termux launcher starts that server and checks local resource preconditions before JARVIS connects.
- Remote inference is disabled in this distribution. A local OpenAI-compatible GGUF server is optional and is not bundled.
- The automated end-to-end test uses a clearly identified mocked OpenAI-compatible test adapter. Separately, this Android ARM64 Termux environment ran llama.cpp 1.2.0 with Qwen2.5-0.5B-Instruct Q4_K_M and exercised real inference through the worker API; the small model produced weak/repetitive planning text. The runtime and weights remain external to the repository.
- Most swarm specialists remain deterministic coordination/checklist workers. The Spatial Forge skill performs scene construction under a region lease; geometry, appearance, and quality workers verify persisted scene evidence. Planner, vision, research, security, and recovery roles do not yet run independent model-backed tool loops.
- Model response streaming to the Android UI, background workflow jobs, and authenticated user identities beyond the optional shared worker token are not implemented. The worker applies in-memory per-client sliding-window limits to agent chat, task creation, 3D-job, and character-generation routes; counters reset on restart.
- Procedural scene workers currently create a starter room/lab and mannequin placeholder. They do not reconstruct a real person from a selfie, produce a professional humanoid rig or guarantee cinematic-quality rendering.
- Android Blender may not expose its embedded Python to Termux. If no Blender CLI is available, the worker exports an OBJ preview and a Blender Python script for an app that supports importing/running them.

## Existing JARVIS / AETHER preservation

This release changes only the separate `Jarvis-sandbox-` repository. It does not modify, replace or delete the existing `Jarvis` Android application, AETHER renderer, character assets, CharacterEngine, CharacterController or DesktopMateService. Outputs can be exported from `JARVIS_WORKSPACE` and imported into the existing JARVIS project through its existing asset workflow. A future authenticated project-sync adapter can connect the two repositories without merging their build systems.
