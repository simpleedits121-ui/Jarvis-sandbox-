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
The Swarm API is available at `/api/v1/swarm/agents` and `/api/v1/swarm/tasks`. It persists task plans, agent reports, messages and bounded per-agent memory under `JARVIS_WORKSPACE/swarm`. This release is an offline coordination foundation: it does not yet provide neural agent reasoning, image understanding, autonomous mesh generation, or live control of the Android Blender app. A local model runtime and a supported Blender bridge are later milestones.

## Local-only privacy mode
Remote LLM fallback and external image-to-3D provider calls are disabled in this build. The local model endpoint defaults to `http://127.0.0.1:8080/v1`. If no local model is running, the worker uses deterministic responses and records that reasoning is unavailable.
\nThe v0.4 Swarm endpoints are backend-ready but are not yet exposed as a dedicated Android screen. The existing AgentConsole remains the v0.3 chat/approval interface; the next Android milestone is a Swarm dashboard for agents, tasks, messages and memory.\n
## JARVIS Swarm Dashboard (v0.4)

The Android app now includes a **Swarm** tab alongside the existing Agent console. It connects to the local Termux worker endpoints:

- `GET /api/v1/swarm/agents` — list the registered agents
- `GET /api/v1/swarm/tasks` — view the task board
- `POST /api/v1/swarm/tasks` — create a coordinated task
- `POST /api/v1/swarm/tasks/{task_id}/run` — run the offline coordination pass

The dashboard shows each agent's role, task status and the coordinator's report. This is an offline task-coordination prototype, not autonomous neural reasoning: local GGUF inference, image understanding, Blender scene telemetry and actual mesh/rig generation remain future integrations. Cloud model fallback controls have been removed from the Android Agent screen; configure only a local OpenAI-compatible GGUF server.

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

## Part 1 — Intelligence Foundation (branch `part1-intelligence-foundation`)

Part 1 connects real local GGUF reasoning to the JARVIS worker and adds an on-device **Local AI** tab to the Android app. Details, API reference, verification results and honest limitations are in [`docs/PART1_INTELLIGENCE_FOUNDATION.md`](docs/PART1_INTELLIGENCE_FOUNDATION.md); the dev state log is [`docs/PART1_DEV_JOURNAL.md`](docs/PART1_DEV_JOURNAL.md) and the dependency/asset register is [`docs/PART1_THIRD_PARTY.md`](docs/PART1_THIRD_PARTY.md).

- **Real local inference:** llama.cpp is built natively for Android/Termux. The Python worker loads a GGUF you provide and exposes generation/streaming/cancellation plus model scan, import, validation, memory-fit and load/switch/unload endpoints.
- **Swarm intelligence:** the existing swarm now accepts model-generated plans (validated against the agent/skill registry and a dependency DAG), delegates subtasks to dynamic agents, executes permissioned skills, persists shared SQLite memory, checkpoints progress, retries safely, recovers interrupted tasks, runs one bounded corrective round, and evaluates results. When no model is available it stays in clearly labelled `offline_coordination` mode and ends in `review`.
- **Android Local AI tab:** import a `.gguf` from device storage into app-private storage, inspect metadata/resources, load it with memory-aware context sizing, chat with streaming token output and cancel. No model weights ship in the APK or repository.
- **Verified here:** worker pytest `58 passed, 2 skipped`; gated real Qwen2.5-0.5B test `2 passed`; Android `testDebugUnitTest assembleDebug` succeeds with `6/6` JVM tests; the JNI bridge was exercised on the Termux aarch64 JVM with a real GGUF including streaming and cancellation. **Not verified on an Android device:** no adb/emulator was available, so APK installation, SAF import UI and in-app native loading remain device-verification steps.
- **Security:** AI agents cannot run arbitrary shell commands. Sensitive permissions (`workspace.delete`, `blender.execute`, `shell.execute`, `model.manage`, `network.external`) cannot be self-granted and go through approval where applicable. Default worker bind remains loopback.
