# Part 1 — JARVIS Universal AI Forge: Intelligence Foundation

Branch: `part1-intelligence-foundation` (primary repo `Jarvis-sandbox`). Part 2/3 are not started.
This milestone turns the earlier offline coordination prototype into a real local-intelligence
foundation while keeping every offline fallback honestly labelled.

## What is real (verified)

| Capability | Where | Verification |
|---|---|---|
| Real local GGUF inference | `worker/jarvis_worker/inference/`, `worker/native/` | llama.cpp `1.2.0-dev` on Termux aarch64 CPU; Qwen2.5-0.5B Q4_K_M generated text, streamed, cancelled and unloaded |
| Model manager | `inference/gguf.py`, `inference/manager.py`, `inference/resources.py` | GGUF header/metadata validation, scan/import/duplicate-safe storage, memory estimate/fit, load/switch/unload, persisted registry; models never committed or bundled |
| Model-backed planning & delegation | `intelligence/planner.py`, `swarm/runtime.py` | Real 0.5B model produces validated DAG plans; one repair retry; hard validator rejects unknown agents/skills, bad args, empty deps, cycles and size overflow |
| Dynamic agents | `swarm/registry.py`, `swarm/runtime.py`, API | Create/delete agents at runtime, persisted to workspace; safe permissions only by default; sensitive permissions cannot be self-granted |
| Permissioned skill registry | `security.py`, `skills/` | 11 built-in skills, capability checks, JSON-schema subset validation, approval queue for sensitive skills, audit log and execution history |
| Shared persistent memory | `memory.py` | SQLite with scopes `global`/`agent`/`task`, search, context budget, stats, memory writes from skills and swarm results |
| Checkpoint / recovery | `swarm/store.py`, `swarm/runtime.py` | Unique append-only checkpoints, bounded retries (max 3, retryable only), interrupted-task recovery without duplicating completed work, idempotent rerun |
| Evaluation & corrective round | `intelligence/planner.py`, `swarm/runtime.py` | Model evaluator returns pass/corrective; at most one bounded corrective round; unresolved work ends in `review`, never loops |
| Resource management | `inference/resources.py`, Android `ResourceMonitor` | `/proc/meminfo`, `/proc/loadavg`, thermal zones, CPU count, memory-aware context reduction |
| Security | `security.py`, worker API | Loopback-first, workspace path containment, no arbitrary shell tool for AI, no remote fallback, bounded payloads, model-management and sensitive permissions gated |
| Android local inference | `app/src/main/java/com/jarvis/sandbox/` | Compose "Local AI" tab, SAF GGUF import to app-private storage, GGUF validation, memory fit, native load/unload, streaming chat, cancel; APK built without weights |
| Android resource UI | `LocalAiScreen.kt`, `LocalCore.kt` | Device memory/CPU/thermal display, per-model metadata, load/unload/delete controls |

## Honest classification / limits

- **Real inference verified:** Python worker and Android JNI library on Termux aarch64 against a real
  Qwen2.5-0.5B-Instruct Q4_K_M GGUF. CPU-only llama.cpp build (no GPU offload compiled in).
- **Compiled and host-tested, not device-run:** the Android APK and JNI bridge. JNI was loaded on the
  same aarch64/bionic host JVM with a real GGUF, and 6 JVM unit tests pass, but there is no
  adb/emulator here. APK installation, Android app process loading, SAF import UI and on-device
  UI/tok-s remain unverified on a device.
- **Android intelligence scope:** the Local AI tab is on-device single-model chat. Planning, dynamic
  agents, skills, shared memory, checkpoints and recovery live in the Termux Python worker API and
  Android connects through the existing Agent/Swarm screens. There is no duplicate Android swarm engine.
- **Offline fallback:** when no model or a valid plan is available, the swarm runs
  `execution_mode="offline_coordination"`, `reasoning_available=false`, status `review` and
  `review.status="needs_local_model_review"` (or `needs_corrective_review` after a failed corrective
  round). No fabricated AI output is produced.
- **GGUF validation depth:** checks magic, version, tensor count, metadata types/arrays/string limits,
  architecture, quantization type and dimensions. It does not checksum tensor data; llama.cpp load is
  the final authority.
- **Tiny model behavior:** a 0.5B model can still produce unusable plans after the single repair
  retry; it then falls back to the labelled offline template. Larger GGUF models are expected to plan
  more reliably but were not tested here.
- **Secondary repo:** `Jarvis` (`com.example.jarvis`, 2D companion) has a branch created but no code
  changes; Part 1 belongs to the sandbox repo that owns the swarm, worker, spatial engine and app.

## Worker API (new/extended)

All endpoints are under `/api/v1`; default bind `127.0.0.1:8765`.

- Inference: `GET /inference/status`, `GET /inference/models`,
  `POST /inference/scan`, `POST /inference/models/import`,
  `GET /inference/models/{id}`, `POST /inference/models/{id}/validate`,
  `GET /inference/models/{id}/memory`, `POST /inference/load`,
  `POST /inference/switch`, `POST /inference/unload`,
  `DELETE /inference/models/{id}`, `POST /inference/cancel`,
  `POST /inference/generate`, `POST /inference/generate/stream` (SSE).
- Skills: `GET /skills`, `GET /skills/{id}`, `GET /skills/history`,
  `POST /skills/{id}/execute` (returns approval requirement when needed).
- Memory: `GET /memory`, `POST /memory`, `DELETE /memory/{id}`,
  `GET /memory/search`, `POST /memory/context`, `GET /memory/stats`.
- Agents/swarm: `GET|POST /swarm/agents`, `DELETE /swarm/agents/{id}`,
  `GET|POST /swarm/tasks`, `GET /swarm/tasks/{id}`,
  `POST /swarm/tasks/{id}/run`, `GET /swarm/tasks/{id}/messages`,
  `GET /swarm/agents/{id}/memory`,
  `GET /swarm/tasks/{id}/checkpoints`, `GET /swarm/checkpoints/{task_id}`.
- Approvals: existing `POST /agent/approvals/{id}` completes pending sensitive skill calls.

## Security model

- Safe self-grantable permissions: `memory.read`, `memory.write`, `workspace.read`,
  `workspace.write`, `spatial.write`.
- Sensitive (never self-granted, always approval-gated where applicable): `workspace.delete`,
  `blender.execute`, `shell.execute`, `model.manage`, `network.external`.
- AI skills cannot invoke arbitrary shell; existing restricted terminal remains a separate,
  explicit user action.
- Workspace file operations stay inside the workspace root; model files stay in the model
  directory; imports never overwrite on collision and failed validation removes temporary files.
- No remote model or cloud 3D fallback is implemented in this branch.

## Building

### Worker
```bash
cd worker
pip install -r requirements.txt
python3 -m pytest -q
# real model (optional, gated):
JARVIS_TEST_GGUF=$HOME/models/qwen2.5-0.5b-instruct-q4_k_m.gguf \
JARVIS_MODEL_DIRS=$HOME/models python3 -m pytest -q tests/test_part1_real_model.py
```

### Native (optional rebuild)
Requires a llama.cpp checkout and CMake builds:
- shared build with `-DBUILD_SHARED_LIBS=ON -DLLAMA_CURL=OFF -DGGML_OPENMP=OFF`
- static build with `-DBUILD_SHARED_LIBS=OFF -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DLLAMA_CURL=OFF -DGGML_OPENMP=OFF`
Then from `worker/` with `LLAMA_SRC`, `LLAMA_BUILD`, `LLAMA_STATIC_BUILD`, `PREFIX`, `JAVA_HOME`:
```bash
bash native/build_native.sh
```
Outputs `worker/native/llama/*` and `app/src/main/jniLibs/arm64-v8a/libjarvis_jni.so` +
`libc++_shared.so`. Prebuilt arm64 libs are committed so the APK workflow builds without NDK/CMake.

### Android
```bash
ANDROID_HOME=$HOME/android-sdk gradle --no-daemon testDebugUnitTest assembleDebug
```
Install `app/build/outputs/apk/debug/app-debug.apk` on an arm64 device, open **Local AI**, import a
`.gguf` file from device storage, then Load. Models are copied into app-private `files/models` and are
not included in the APK or git.

## Environment variables
- `JARVIS_WORKSPACE` — workspace root (default under storage/JARVIS_WORKSPACE).
- `JARVIS_MODEL_DIRS` — colon-separated extra directories scanned for `.gguf`.
- `JARVIS_LLAMA_VERBOSE=1` — re-enable llama.cpp native logging (silenced by default).
- Access token / loopback settings remain as in the existing worker.
