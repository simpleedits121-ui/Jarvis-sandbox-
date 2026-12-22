# JARVIS SANDBOX

Independent Android-first workspace for developing the JARVIS ecosystem.

## v0.2 includes
- Kotlin + Jetpack Compose Android app
- App-private file manager and import/export
- Restricted local terminal commands
- AI task queue UI
- 3D Lab: choose a reference image, test the worker, submit an image-to-3D job
- Python FastAPI worker for workspace operations, task queue and 3D provider jobs
- Blender desktop asset import/export helper
- GitHub Actions workflow to build a debug APK on push

## Run on Android
1. Install Python in Termux: `pkg install python`.
2. Copy this repository into Termux home if shared storage permissions cause issues.
3. Run `cd worker && bash run_termux.sh`.
4. Open JARVIS Sandbox → 3D Lab → Test worker.
5. Select a reference image and submit it.

## Build APK
Push to GitHub. The `Android APK` workflow builds the debug APK and uploads it as an Actions artifact. Open the repository's Actions tab, open the latest successful run, and download `jarvis-sandbox-debug-apk`.

## Image-to-3D truth
The app and worker now implement the upload/job pipeline. Actual 3D inference requires a compatible image-to-3D provider configured on the worker using `JARVIS_3D_PROVIDER_URL` (and optionally `JARVIS_3D_PROVIDER_TOKEN`). The worker documents its provider contract in `worker/README.md`. No paid service, API key, or model weights are bundled. A single image cannot reveal unseen geometry; the model estimates it.

## Android / Blender
Android Blender can exchange `.blend`, `.glb`, `.gltf`, `.fbx`, `.obj` and texture files through Android's document picker. The included Blender helper is for desktop Blender when a PC is available; it adds GLB import/export buttons.

## Security
The worker defaults to loopback only. It exposes no arbitrary shell. Remote binding requires a token. Keep it off the public internet.

## Push from Termux
From the extracted project directory run:
```bash
bash push_to_github_termux.sh
```
The script registers the shared-storage path as a safe Git directory, configures the repository remote, asks for commit identity only if missing, and pushes `main`. GitHub may prompt for a Personal Access Token or other configured authentication.


## JARVIS Swarm v0.3 (local-first AI operator)

The Agent tab now connects to the Termux worker API. It supports local-only model routing, a safe tool allow-list, an approval queue for destructive operations, and CPU-first procedural scene workers. See `worker/README.md` for Android setup and model configuration.

Start the worker from Termux with `cd ~/storage/downloads/JarvisSandbox/worker && bash run_termux.sh`. Generated assets are written to `~/storage/downloads/JARVIS_WORKSPACE`. No PC or cloud PC is required for the coordinator and procedural starter workers. A local GGUF inference server is required for general natural-language reasoning; deterministic scene recipes remain available without either model.

## JARVIS Swarm v0.4 status
The Swarm API is available at `/api/v1/swarm/agents` and `/api/v1/swarm/tasks`. It persists task plans, agent reports, messages and bounded per-agent memory under `JARVIS_WORKSPACE/swarm`. A configured local OpenAI-compatible GGUF server can provide chat planning and supervisor review; the registered geometry, appearance and quality workers perform bounded construction or checks against persisted scene evidence. Other specialist roles still use deterministic coordination reports. See the delivery status for verified behavior and limits.

## Local-only privacy mode
Remote LLM fallback and external image-to-3D provider calls are disabled in this build. The local model endpoint defaults to `http://127.0.0.1:8080/v1`. If no local model is running, the worker uses deterministic responses and records that reasoning is unavailable.
## JARVIS Swarm Dashboard (v0.4)

The Android app now includes a **Swarm** tab alongside the existing Agent console. It connects to the local Termux worker endpoints:

- `GET /api/v1/swarm/agents` — list the registered agents
- `GET /api/v1/swarm/tasks` — view the task board
- `POST /api/v1/swarm/tasks` — create a coordinated task
- `POST /api/v1/swarm/tasks/{task_id}/run` — run the bounded coordination graph with optional local-model review

The dashboard shows agent roles, task status and coordinator reports. Local GGUF inference is available when a compatible server and model are configured, and the Agent screen discovers model IDs and available resource metadata. Image understanding, Blender scene telemetry, production mesh/rig generation, and model-backed execution by every specialist remain unavailable. Cloud model fallback is disabled; configure a local OpenAI-compatible GGUF server.

Android app version: **0.4.0** (versionCode 3).

## JARVIS Character Forge v0.1 (offline starter)

The Swarm screen includes **Generate Rem Character**. It calls `POST /api/v1/character/generate` and creates a local GLB plus OBJ/MTL and a report under `JARVIS_WORKSPACE/outputs/`. The GLB is a deterministic, multi-part procedural anime-maid blockout with named mesh parts and palette materials. It does not call a cloud service or require a GGUF model.

This is the first geometry milestone, not a finished cinematic character: it has no UV unwrap, texture maps, production topology, skeleton, skin weights or animation. Those are subsequent Forge milestones. Download the GLB using the link returned by the endpoint or the dashboard's **Open / download GLB** action.


## Character Forge v0.6
- Replaced the flat-shaded low-poly starter generator with smooth indexed geometry and averaged vertex normals.
- Added layered eye geometry, curved tapered hair locks, a layered skirt, garment accents, and more detailed hands/face parts.
- Generates GLB, OBJ, MTL, and a JSON report entirely offline.
- Still a procedural stylized model: no UV texture maps, skeleton/skin weights, or animation yet.


## v0.7 Humanoid Rigging

Character Forge exports a 17-joint humanoid skeleton and per-vertex skin weights in GLB. This milestone improves model usability and deformation support; it does not change the current character appearance or add animation clips yet. See `CHANGELOG_V0.7.md`.


## JARVIS Spatial OS — touch-first spatial desktop prototype

The **Spatial OS** entry opens a separate 2.5D workspace without replacing the existing Spatial Forge. It provides movable floating panels for AI command, project status and a viewport placeholder. Use one-finger drag to move a panel, pinch to scale it, and a two-finger twist to rotate it. Minimized panels can be restored from the bottom dock; new panels can be added and the layout reset.

This milestone is a screen-space spatial UI prototype for a normal Android phone. It is **not** room-anchored AR, a VR headset environment, or camera-based hand tracking. Those require separate AR/hand-tracking integrations and device capability checks. Existing Forge, Swarm, worker and Character Forge modules remain intact.


## Spatial OS progress — parallel work and local app launch

The touch-first desktop supports bounded on-demand application windows. The **Apps** module discovers launchable apps through Android's launcher intent visibility and opens them using Android's normal activity/task system. Third-party app surfaces are not embedded inside JARVIS windows; Android retains ownership of those activities.

## NanoSwarm parallel execution

Independent ready tasks execute concurrently under a shared resource-aware agent budget. The batch endpoint `POST /api/v1/swarm/tasks/run-batch` accepts up to five task IDs and limits active task and agent work to one or two based on available memory, CPU load and thermal telemetry. The supervisor runs after its task's specialists complete and can review their reports with the configured local model. Other non-spatial specialists use deterministic coordination; this does not provide image understanding or autonomous general-purpose mesh generation.

## Spatial Forge GLB export

The Spatial Forge can export its local scene at `GET /api/v1/spatial/export/glb`. The exporter writes a glTF 2.0 binary (GLB) containing the supported primitive meshes, per-object transforms, vertex normals and PBR base-colour/roughness values. Export is local and does not require an image-to-3D provider. Capsule geometry is a lightweight procedural approximation; UV texture maps and advanced sculpted topology remain future work.


## Spatial Forge manual editing

The Forge now includes a local primitive palette for cube, sphere, cylinder, capsule and plane objects. Select a scene component to nudge it along the X/Y/Z axes or delete it. Changes persist through the spatial scene API and can be exported to GLB.


After a GLB export, Spatial Forge can load the saved file into an interactive Filament/SceneView viewport for real 3D inspection. The lightweight Canvas blockout remains the default view and is used while the scene is being edited; the GLB preview is opt-in through export.


## Local GGUF model discovery

The Agent Console can query the configured OpenAI-compatible local inference server's `/models` endpoint, display discovered model IDs and optional resource metadata, and select a default model. Optional chat, scene-planning and swarm-review routes can use different model IDs already served by the same endpoint; all calls share a single inference slot. Discovery has a short timeout and never falls back to a cloud provider; an unavailable server is reported explicitly.

Model traffic is restricted to `localhost`, `127.0.0.1`, or `::1`; redirects are disabled and response size is bounded. The worker implements the OpenAI-compatible chat protocol used by llama.cpp servers, but this repository does not bundle llama.cpp or model weights. Actual GGUF inference depends on installing a compatible local server and a model that fits the device.


## Hybrid local-model NanoSwarm supervisor

When a local GGUF/OpenAI-compatible model is configured, NanoSwarm sends the completed specialist reports to it for a bounded supervisor review. Only one model inference is allowed at a time across the worker; specialist planning remains parallel and deterministic. If the model is not configured or is unreachable, the supervisor falls back to deterministic coordination. A text review does not count as visual verification: Blender/render telemetry is still required for that.


## Room-anchored GLB in Immersive AR

When a Spatial Forge GLB exists in the private workspace, Immersive AR loads it into the first tracked horizontal plane anchor using SceneView/Filament. The model node is editable with touch transforms and supports embedded animation playback. Without an exported GLB, the AR workspace remains available with its room-anchored JARVIS panels and hand-tracking controls.


Immersive AR also has an explicit hand-control mode: pinch movement translates the anchored GLB and two-hand span changes its scale. The toggle keeps the existing hand-selectable JARVIS panels as the default interaction, and SceneView touch gestures remain available for model rotation and editing.


## Natural-language to local Spatial Forge scene

Agent chat scene requests now create both the companion Blender project package and a live editable Spatial Forge scene using offline room/lab/workshop/bedroom primitive templates. The local GLB is written into the private workspace and becomes available to the Filament preview and Immersive AR pipeline. This is deterministic procedural blockout generation, not image-to-3D reconstruction or a photoreal neural generator.


When a local reasoning model is configured, it may provide a bounded custom object layout (up to 32 validated primitive objects with position, size and base colour). The worker validates every value before mutating the scene. If the model is unavailable or omits a layout, the deterministic room/lab/workshop/bedroom preset remains available.

## Current integrated delivery

Agent scene requests create a persistent swarm task, invoke the registered Spatial Forge skill, claim a task-scoped geometry region, build editable primitive geometry, validate and export a GLB, release the region, run the bounded coordination graph, and save a versioned project record with artifact hash and status. The Agent screen displays the project and swarm result. Trusted built-in skills expose input schemas and permission requirements; activation state and bounded audit history persist on the worker.

Use `GET /api/v1/skills`, `PUT /api/v1/skills/{skill_id}/state`, `GET /api/v1/projects`, `GET /api/v1/projects/{project_id}`, and `GET /api/v1/projects/{project_id}/artifact` to inspect that state. The full evidence and limits are in [docs/DELIVERY_STATUS.md](docs/DELIVERY_STATUS.md).
