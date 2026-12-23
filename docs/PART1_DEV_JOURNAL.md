# Part 1 Development Journal — Intelligence Foundation

Keep this file short and current. Update it at every verified milestone.

## Branch / repos
- Primary: `Jarvis-sandbox` — branch `part1-intelligence-foundation` (from `main` @ `824f94a`).
- Secondary: `Jarvis` — branch `part1-intelligence-foundation` created from `main` @ `1c5b49e`; intentionally untouched (its 2D companion app has no swarm/worker/native code and Part 1 is delivered in `Jarvis-sandbox`).
- Never work on `main`; never force-push. Part 2/3 not started.

## Environment facts
- Android 15 / Termux aarch64, 7 cores, ~7.4 GB RAM, ~3.2 GB free disk on /data (tight — no large artifacts).
- Real test model (never committed, not in APK): `~/models/qwen2.5-0.5b-instruct-q4_k_m.gguf` (491 MB, Q4_K_M, ctx train 32768, 24 layers, embd 896, 14/2 heads, vocab 151936).
- llama.cpp shallow clone: `/data/user/0/ai.antigem/files/usr/tmp/llama.cpp` (`962e7fd`).
- llama.cpp builds (outside repo): shared `/data/user/0/ai.antigem/files/usr/tmp/build-llama/bin/`; static `/data/user/0/ai.antigem/files/usr/tmp/build-llama-static/` (rebuilt with `-DCMAKE_POSITION_INDEPENDENT_CODE=ON` after initial non-PIC link failure).
- Gradle 8.9: `/data/data/ai.antigem/files/usr/tmp/gradle-dl/gradle-8.9/bin/gradle`; `ANDROID_HOME=~/android-sdk` (platform android-35, build-tools 34.0.0); JDK 17. `~/.gradle/gradle.properties` sets `android.aapt2FromMavenOverride=/data/user/0/ai.antigem/files/usr/bin/aapt2` because the cached SDK aapt2 is x86-64.
- No adb / emulator: Android device-side runtime inference cannot be device-verified here.

## State — DONE & verified
- Worker inference stack: `inference/{gguf,native,backend,resources,manager}.py` — GGUF scan/import/validate, memory fit, load/switch/unload, generation, streaming, cancellation, persisted model registry. Does not bundle weights.
- Native: `worker/native/src/jarvis_llama.c` (flat C shim over llama.cpp), `worker/native/src/jarvis_jni.c` (JNI bridge for `com.jarvis.sandbox.LlamaBridge`), `worker/native/build_native.sh`. Shared libs staged in `worker/native/llama/`; JNI `libjarvis_jni.so` (7.8 MB, statically links llama.cpp/ggml, depends on `libc++_shared.so`) + `libc++_shared.so` staged in `app/src/main/jniLibs/arm64-v8a/`.
- Security: `security.py` (permissions, path-contained workspace guard, JSONL audit, sensitive permissions blocked from self-grant); `skills/{schema,registry,builtins}.py` (11 built-in skills, dependency-free JSON-schema subset validator, approval queue for sensitive skills, history; input failures recorded as failed history).
- Shared memory: `memory.py` (SQLite, scopes global/agent/task, FTS/LIKE search, context budget, stats, per-agent sync).
- Intelligence: `intelligence/planner.py` — model plan prompt, tolerant JSON extraction, strict validation (known agents/skills, args, DAG acyclic, ≤12 subtasks, ≤3 skills each), one repair retry, bounded (1) corrective round with evaluator. Offline mode remains explicitly `offline_coordination` / `reasoning_available=false` / review `needs_local_model_review`.
- Swarm: `swarm/{registry,runtime,store}.py` — dynamic agents persisted; model-directed and labelled offline modes; DAG parallel execution with bounded workers and per-task locks; model-backed subtask work; retries (max 3, retryable only, attempts_log); unique checkpoints + checkpoint list/get; interrupted-task recovery (`recovery_count`, no duplicate completed work); idempotent rerun; evaluation + corrective round; memory sync.
- FastAPI (`main.py`): inference endpoints (status/models/scan/import/validate/memory/load/switch/unload/delete/cancel/generate/stream), skills endpoints, memory CRUD/search/context/stats, dynamic agent create/delete, swarm checkpoints, integrated skill approvals and local GGUF agent chat (`agent.py`, `provider=local_gguf`).
- Android: `LlamaBridge.kt` (JNI wrapper), `LocalCore.kt` (GGUF validator, memory estimator/fit, model manager, resource monitor, prompt helpers), `LocalInferenceEngine.kt` (StateFlow streaming/cancel/load/unload), `ModelImporter.kt` (SAF import), `LocalAiScreen.kt` + `MainActivity.kt` "Local AI" nav screen. No weights bundled.
- Docs: `docs/PART1_INTELLIGENCE_FOUNDATION.md`, `docs/PART1_THIRD_PARTY.md`, README Part 1 section.

## Verification (latest actual results)
- Worker: `cd worker && python3 -m pytest -q` → **58 passed, 2 skipped, 157 warnings in 5.26s** (2026-12-23; skips are gated real-model/optional tests).
- Real model worker: `JARVIS_TEST_GGUF=~/models/qwen2.5-0.5b-instruct-q4_k_m.gguf JARVIS_MODEL_DIRS=~/models python3 -m pytest -q tests/test_part1_real_model.py` → **2 passed in 90.13s** (2026-12-23). Planner uses Qwen2.5-0.5B CPU-only at n_ctx 1536, 6 threads (~2.7–3 tok/s; ~16–25 s per plan).
- Python real-inference smoke: llama.cpp `1.2.0-dev`, Qwen2.5-0.5B Q4_K_M; load 0.62 s; generation 11 tokens @ 8.1 tok/s; cancellation verified; streaming verified.
- JNI host harness (Termux JDK 17 aarch64, loading built `libjarvis_jni.so`): version `1.2.0-dev`, GPU offload false (CPU build), model load/info OK, ChatML template applied (121 chars), generation `"Red, blue, yellow."` (6 tokens @ 4.4 tok/s), streaming callback reconstructed exactly, cancellation after 2 tokens (`cancelled=true`, `finish_reason=cancelled`), callback-less generation OK, free OK.
- Android build/test: `gradle --no-daemon testDebugUnitTest assembleDebug` → **BUILD SUCCESSFUL**; `LocalCoreTest` **6/6 passed**; debug APK **20 MB**, contains `lib/arm64-v8a/{libjarvis_jni.so,libc++_shared.so,libandroidx.graphics.path.so}`, **no `.gguf` files** (2026-12-23).
- Failed tests fixed along the way: GGUF invalid-import expected exception updated; `copy` Pydantic field alias fixed; Kotlin memory-fit test expectation adjusted (500 MB weights + 750 MB available fits at 4096 ctx; now tests 700 MB available → 1024 ctx), sanitization/dedupe expectations corrected; static llama.cpp libs rebuilt with PIC after linker R_AARCH64 relocation errors.

## Not done / honest gaps
- No device/emulator run: APK install, SAF picker, native loading inside Android app process, UI rendering and on-device tok/s remain **device-unverified** (compiled + JVM-unit-tested + host JNI-verified only).
- Android has no on-device planner/swarm/skill/memory engine; those run in the Termux Python worker. The Android Local AI tab is chat-only single-model inference.
- GGUF validation verifies header/metadata, not tensor checksums; `llama.cpp` load is the final arbiter.
- small 0.5B planner can still emit invalid plans after one repair → falls back to labelled offline coordination (tested).
- `Jarvis` repo has no Part 1 code changes.
- Third-party license texts not vendored; register lists upstream projects/versions only.

## Next action
Commit verified checkpoints on `part1-intelligence-foundation`, push branch to origin; Part 2 not started unless requested.
