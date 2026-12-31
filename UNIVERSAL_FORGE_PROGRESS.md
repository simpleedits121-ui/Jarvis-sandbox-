# Universal Forge – Second Pass Progress Checkpoint

Repository: `Jarvis-sandbox`
Branch: `feature/anythingllm-mobile-replacement`
Baseline pre-existing user changes preserved: `M app/build.gradle.kts`, `?? .kotlin/`.

## Current Status

Backend construction pipeline, project snapshots, edit sync, swarm validation,
Android client wiring, worker regression tests, and the local Android debug build
are complete and verified.

## Completed Units

- [x] Unit 1: Shared scene-request detection + `house` / `house_two_storey` presets + owned scene snapshot returned by `build_spatial_scene()`
- [x] Unit 2: ProjectCatalog per-project scene snapshot persistence (`save_scene`, `get_scene`, `delete_scene`, strict project ID validation)
- [x] Unit 3: SpatialEngine atomic project scene activation (`activate_project_scene`, validates/clamps snapshot, replaces active scene atomically)
- [x] Unit 4: `/api/v1/spatial/nano-build` routes through shared agent/SWARM/project workflow; project save includes scene snapshot metadata; `/api/v1/projects/{id}/open` + `/scene`; edits sync project snapshot and catalog version/update time; failed builds roll back and are recorded incomplete without touching existing projects
- [x] Unit 5: Android Build button calls `/api/v1/agent/chat`; project open restores editable scene via `/open`, falls back to GLB download for legacy/character projects; edits use shared `/spatial/operations`
- [x] Unit 6: Regression tests (house, two-storey, swarm, persistence, isolation/reopen/edit sync, GLB, rollback, routing, overlapping lease, failed build)
- [x] Unit 7: Worker pytest suite passes
- [x] Unit 8: Android debug build passes (`:app:assembleDebug`)

## Verification Log

- `cd worker && PYTHONPATH="/data/user/0/ai.antigem/files/usr/tmp/jarvis-test-site:." python3 -m pytest -q` -> `170 passed, 187 warnings` (repeated runs: 14.96s, 17.17s)
  - `tests/test_universal_forge.py`: 18 tests
  - `tests/test_spatial.py`: 33 tests
  - `tests/test_worker.py`: 119 tests
- `python -m compileall -q worker/jarvis_worker` -> exit 0
- `git diff --check` -> exit 0
- Android build:
  `ANDROID_HOME=/data/user/0/ai.antigem/files/home/android-sdk /data/user/0/ai.antigem/files/usr/tmp/gradle-8.11.1-dist/gradle-8.11.1/bin/gradle --no-daemon :app:assembleDebug`
  -> `BUILD SUCCESSFUL in 1m 12s`; independently verified up-to-date re-run `BUILD SUCCESSFUL in 35s`
  - APK produced: `app/build/outputs/apk/debug/app-debug.apk` (50,036,993 bytes)
  - Note: SDK emitted a non-fatal warning that Android SDK Platform-Tools was not installed/licensed; compilation, packaging, and APK assembly succeeded.

## Key Implementation Notes

- Build path: Android `SpatialForgeScreen.build()` -> `POST /api/v1/agent/chat` -> `_run_agent_chat_workflow()` -> `SWARM.create_task` -> `handle_chat(... force_scene=True)` -> `create_spatial_scene` skill -> `build_spatial_scene()` (region lease, geometry, export, validation) -> `PROJECTS.save_scene` -> activate project scene -> `SWARM.run_task()` specialist validation -> `PROJECTS.save`.
- `/api/v1/spatial/nano-build` reuses the same workflow with `force_scene=True`.
- Per-project snapshots live at `projects/<project_id>.scene.json`; catalog row carries `has_scene`, `scene` metadata, optional `preset`/`region_id`.
- Reopen restores snapshot into the active engine (`scene_id`/`project_id` = project ID); operations while a project is active persist back to both snapshot and catalog row (version increments, `scene_version`/`updated_at` updated).
- Unrelated active swarm region leases no longer block scene builds: `build_spatial_scene` shifts logical lease bounds to a disjoint window while engine object coordinates stay real.
- Failed construction records an incomplete project with a concrete `validation_error`; skill failures now include exception detail.

## Known Limits

- `build_demo` remains for legacy tests/SpatialEngine API but is no longer called by `/api/v1/spatial/nano-build`.
- Character Forge projects have no editable scene snapshot; reopen falls back to GLB preview (409 from `/open`).
- (Superseded in fourth pass) Project edits now re-export and replace the stored GLB artifact, and `/api/v1/spatial/operations` supports optional `scene_version` / `If-Match` optimistic preconditions. Clients that omit them still use last-write-wins.

## Third Pass Hardening (Checkpoint)

- Construction interpretation: explicit house footprint (`10x8`, `10 by 8`, meters, 2–20 m bounds), material style keywords (`brick`, `timber`/`wood`, `modern`, `stone`), two-storey variant; unsupported/ambiguous descriptions rejected safely.
- Workflow order hardened: validated project scene is saved and activated before `SWARM.run_task`, closing the window where a concurrent editor could sync another build's objects into the previously active project's snapshot.
- Edit sync rollback: if catalog save fails after snapshot write, the previous snapshot is restored and `SPATIAL.transaction` rolls back the active scene and log.
- `/api/v1/spatial/nano-build` exposes top-level `status`, `project_id`, `task_id`, `has_scene`, `validation_error` alongside the workflow object.
- Added tests: dimensions/materials/unsupported/ambiguous requests; full multi-project lifecycle (build A/B/C, edit, isolation, reopen, sync rollback).
- Latest worker suite: `cd worker && python -m pytest -q` -> `161 passed, 181 warnings` (repeated runs: 16.47s, 15.55s) (verified twice in a row after final edits).
- Made the local-model discovery test self-contained so it no longer depends on config state left by earlier tests.
- Android debug APK build verified with local Gradle 8.11.1: `BUILD SUCCESSFUL in 1m 12s` (fourth pass), independently re-checked `BUILD SUCCESSFUL in 35s`; APK at `app/build/outputs/apk/debug/app-debug.apk` (50,036,993 bytes), built after the final Kotlin change.

## Fourth Pass Closure (Checkpoint)

### Completed

- **Deterministic planner (`agent.py` `plan_spatial_scene`)**:
  - Shared by direct builds and the language step of the swarm workflow (`defer_scene=True`).
  - Houses: 1–6 floors (`house`, `house_two_storey`, `house_N_storey`), 1–8 rooms with interior `RoomPartitionNBack/Front` doorway partitions per floor; house requests take precedence over incidental room/furniture words (`"Build a house with a garage and 3 bedrooms"` -> `house`, 27 specs, 1 floor, 3 rooms; `"Build a 3-storey house with 4 bedrooms"` -> `house_3_storey`).
  - Natural-language custom arrangements (`arrange/place/layout/create N cubes|boxes|spheres|cylinders`, row/grid/stack) with bounded 1–32 primitives.
  - Custom objects validate/apply `rotation`, `roughness` (0..1), and `parent`; parent normalization orders parents before children and rejects missing/ambiguous/self/multiple references and cycles.
- **Scene engine (`spatial/engine.py`)**:
  - `set_parent` operation with missing/self/cycle validation; deleting a parent clears children references.
  - `activate_project_scene` validates project snapshot parent references (missing/self/cycles) in addition to object/transform/material bounds.
  - `checkpoint()` / `restore_checkpoint()` and deferred-save `transaction` / `operation_batch` for atomic rollback.
- **GLB export & strict validation (`spatial/export.py`)**:
  - Exports real node hierarchy (`children` only for root nodes in `scenes[0]`, parents linked from children) with world-to-parent-local translation/rotation/scale conversion; `id`/`parent`/`region`/`owner`/`revision`/`updated_by` in node extras; every primitive emits `TEXCOORD_0`.
  - `validate_glb(path, expected_objects)` validates header/chunks/JSON, single buffer/BIN bounds, bufferView/accessor alignment and bounds, UV VEC2 type/count, PBR baseColor/roughness/metallic bounds, mesh attributes/indices/material refs, node mesh/transform/positive scale/children, hierarchy cycles/multiple parents/orphans, and exact node count.
  - `export_scene` rejects invalid parent references/cycles before writing.
- **Swarm construction workflow (`main.py`)**:
  - Language step only plans; Geometry Agent claims disjoint region leases (shifting logical lease bounds around unrelated active leases), progresses `claimed -> building -> ready -> complete`, constructs primitives in per-region transactions, and attaches parent links with `set_parent`.
  - Appearance Agent assigns PBR color/roughness atomically; Quality Agent validates geometry, exports staging GLB, validates GLB, atomically replaces the output, and removes exported GLB if its result cannot be persisted.
  - Workflow checkpoints/restores the live scene on any failure; `validation_error` is always concrete (plan failure, blocked agent detail, missing/invalid scene result, geometry/GLB/snapshot/activation failures); failed builds leave no registered artifact and no scene snapshot; existing projects remain untouched.
  - `build_spatial_scene` direct path also propagates parent IDs, validates geometry/GLB, and rolls back on failure.
- **Project edit sync & optimistic concurrency**:
  - `/api/v1/spatial/operations` accepts optional `scene_version` body field or `If-Match` header (numeric, quoted, weak `W/`, optional `v` prefix); malformed/conflicting -> 400, stale version -> 409 inside the serialized transaction; response includes `scene_version`.
  - Active project edits re-export via staging, validate GLB/object count, back up and replace artifact, update catalog `sha256`/`size`/`objects`/`object_count`/`scene_version`; on failure snapshot, catalog, live scene, and prior artifact are restored and staging/backup files removed.
  - Artifact payloads include both `objects` and `object_count`.
- **Android (`SpatialForge.kt`)**:
  - `parseForgeProject` reads artifact `objects` with `object_count` fallback.
  - Scene operations send optimistic `scene_version` (on a copy; undo/redo history payloads remain reusable), update local version from the response, and show a reload/retry message on HTTP 409; subsequent scene refresh converges state.
  - Build request uses a 160 s read timeout for the synchronous workflow call.
- **Tests added**:
  - `tests/test_universal_forge.py` (+5): planner house precedence/multi-storey/partitions, NL arrangements, custom rotation/roughness/parent hierarchy + GLB local transforms + rejection matrix, engine parent operations + snapshot validation, GLB corruption matrix (magic/truncation/UV/alignment/material/roughness/buffer/mesh/children/cycle/multiple parents/orphan/scale).
  - `tests/test_worker.py` (+4): local-model workflow with parented custom objects -> hierarchy GLB + project scene, injected failures at region geometry / appearance / lease acquisition / quality result persistence with rollback and concrete `validation_error`, `scene_version`/`If-Match` 400/409 behavior, edit re-export artifact consistency and rollback on export failure.

### Verification (Final)

- `cd worker && python -m pytest -q` -> `170 passed, 187 warnings` (independently re-run: 14.96s, 17.17s; teammate run: 19.97s)
  - `tests/test_universal_forge.py`: 18 tests
  - `tests/test_spatial.py`: 33 tests
  - `tests/test_worker.py`: 119 tests
- `cd worker && python -m compileall -q jarvis_worker` -> exit 0
- `git diff --check` -> exit 0
- Android build:
  `cd Jarvis-sandbox && ANDROID_HOME=/data/user/0/ai.antigem/files/home/android-sdk /data/user/0/ai.antigem/files/usr/tmp/gradle-8.11.1-dist/gradle-8.11.1/bin/gradle --no-daemon :app:assembleDebug`
  -> `BUILD SUCCESSFUL in 1m 12s` (`:app:compileDebugKotlin`, `:app:mergeProjectDexDebug`, `:app:packageDebug`, `:app:assembleDebug`)
  - APK: `app/build/outputs/apk/debug/app-debug.apk` (50,036,993 bytes, built 23:24 after the final Kotlin change; later backend-only edits do not affect the APK).

### Remaining Limits / Blockers

- Android Build remains a single synchronous `POST /api/v1/agent/chat` with status text only; there is no progress polling, cancel, or retry control, and no backend construction progress/cancel endpoint. The 160 s read timeout bounds long requests.
- Optimistic locking is opt-in: clients not sending `scene_version`/`If-Match` still use last-write-wins on the shared active scene.
- GLB validation is structural only; visual appearance/rendering is not verified in tests (no renderer telemetry).
- Character Forge projects still have no editable scene snapshot; reopen falls back to GLB preview.
- No known technical blockers. Pre-existing user changes (`app/build.gradle.kts`, untracked `.kotlin/`) preserved.

## Fifth Pass Hardening (Checkpoint)

### Fixed Defects

- **Planner regression test repaired**: the new room-phrase/many-objects test had accidentally inherited multi-storey assertions referencing out-of-scope `result`/`tmp_path`; those assertions are back inside `test_planner_house_precedence_and_multi_storey_partitions()`.
- **Region assembly serialized and transactional**: `POST /api/v1/swarm/regions/assemble` now acquires `_SCENE_OPERATION_LOCK` for the full validate/read/export/catalog-save sequence, exports to a unique staging file, runs `validate_glb`, replaces the destination with a backup, and restores/removes the artifact if export, validation, or catalog save fails.
- **Scene mutation locking**: agent-chat/build workflows, scene reads, project open, direct edits, GLB/OBJ exports, and region builds share `_SCENE_OPERATION_LOCK`; async workflows also use an event-loop-local `asyncio.Lock` before acquiring the cross-thread semaphore.
- **Region build rollback**: `swarm_build_region` runs `operation_batch` + progress transition inside one `SPATIAL.transaction`; a rejected progress update (for example, region already `complete`) returns HTTP 409 and commits no geometry.
- **Strict engine/export validation**: explicit `null` position/rotation/scale vectors are rejected, duplicate rejects malformed transforms, blank/control-character names are rejected, `rename`/`set_parent` require explicit fields, material colors normalize to RGBA, and `export_scene` rejects malformed objects/transforms/materials instead of dropping or defaulting them.
- **Project catalog integrity**: strict project-ID regex rejects control characters, embedded NUL, separators, leading punctuation, and >128-character IDs; scene/catalog temp files use UUID names; trimming past 100 projects removes dropped projects' scene snapshot files.
- **API field propagation**: `/api/v1/spatial/operations` preserves explicit `null` values for `name`, `type`, `object_id`, `parent`, and `scale` so validation rejects them rather than silently dropping fields; `parent` and top-level `scale` now propagate to the engine.
- **Construction region containment**: multi-region Swarm builds compute region groups only across true gaps in rotated world AABBs, acquire one batch of leases shifted away from unrelated origin leases, and translate created object coordinates by the same offset so every object stays inside its leased region.
- **Android editor guards**: scene operations, undo/redo, delete, build, and project open are mutually guarded by `busy`/`openingProjectId`; GLB fallback on project open now occurs only for HTTP 409 (missing editable scene), while other reopen failures surface directly.
- **Artifact integrity**: project artifact download verifies both size and SHA-256; edits/assembly use staging files so failures do not leave partial artifacts.

### Regression Coverage Added / Updated

- `tests/test_universal_forge.py`: repaired planner test placement; added small/large house sizing, plural/multiple room phrases, 48-object `many_objects` preset, and unsupported irregular-building/lab-customization rejections (19 tests).
- `tests/test_spatial.py`: explicit null vectors, malformed duplicate transforms, explicit/omitted object names, blank/control names, material RGBA normalization, explicit `set_parent` field, malformed export matrix, and transaction rollback when final disk save fails (43 tests).
- `tests/test_worker.py`: unsafe project IDs + catalog trim cleanup, API `parent`/`scale` propagation and explicit-null rejection, concurrent GLB export + malformed GLB/OBJ route rejection, snapshot-save failure rollback, multi-region lease offset containment, and serialized region assembly with artifact cleanup/restore on catalog failure (125 tests).

### Verification (Final)

- `cd worker && PYTHONPATH="/data/user/0/ai.antigem/files/usr/tmp/jarvis-test-site:." python3 -m pytest -q` -> `187 passed, 204 warnings` (two full runs: 16.85s, 20.24s)
  - `tests/test_universal_forge.py`: 19 tests
  - `tests/test_spatial.py`: 43 tests
  - `tests/test_worker.py`: 125 tests
- `cd worker && python3 -m compileall -q jarvis_worker` -> exit 0
- `git diff --check` -> exit 0
- Android debug build:
  `ANDROID_HOME=/data/user/0/ai.antigem/files/home/android-sdk /data/user/0/ai.antigem/files/usr/tmp/gradle-8.11.1-dist/gradle-8.11.1/bin/gradle --no-daemon :app:assembleDebug`
  -> `BUILD SUCCESSFUL in 1m 20s` (4 executed, 31 up-to-date)
  - APK: `app/build/outputs/apk/debug/app-debug.apk` (50,037,483 bytes, built 00:07 after the 23:58 Kotlin edit).

### Remaining Limits

- Android build remains a single synchronous request with status text only; no progress polling, cancel, or retry endpoint/control.
- Optimistic locking is opt-in (`scene_version`/`If-Match`); clients omitting them still use last-write-wins on the shared active scene.
- GLB validation is structural only; textures/metallic materials and an external GLB/glTF mesh import pipeline are not implemented.
- Character Forge projects still use GLB preview fallback instead of editable scene snapshots.
- Full Android UI flow was compiled and packaged, not manually exercised on a device/emulator.
- No known technical blockers. Pre-existing user changes (`app/build.gradle.kts`, untracked `.kotlin/`) preserved.
