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

- `cd worker && PYTHONPATH="/data/user/0/ai.antigem/files/usr/tmp/jarvis-test-site:." python3 -m pytest -q` -> `161 passed, 181 warnings` (repeated runs: 16.47s, 15.55s)
  - `tests/test_universal_forge.py`: 13 tests
  - `tests/test_spatial.py`: 33 tests
  - `tests/test_worker.py`: 115 tests
- `python -m compileall -q worker/jarvis_worker` -> exit 0
- `git diff --check` -> exit 0
- Android build:
  `ANDROID_HOME=/data/user/0/ai.antigem/files/home/android-sdk /data/user/0/ai.antigem/files/usr/tmp/gradle-8.11.1-dist/gradle-8.11.1/bin/gradle --no-daemon :app:assembleDebug`
  -> `BUILD SUCCESSFUL in 1m 23s`; final up-to-date re-run `BUILD SUCCESSFUL in 29s`
  - APK produced: `app/build/outputs/apk/debug/app-debug.apk` (48 MB)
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
- Project edits persist the editable scene snapshot and catalog metadata but do not automatically re-export/replace the stored GLB artifact; `/api/v1/spatial/export/glb` remains the explicit export path.
- Concurrent clients editing the shared active scene use last-write-wins; there is no per-project optimistic lock yet.

## Third Pass Hardening (Checkpoint)

- Construction interpretation: explicit house footprint (`10x8`, `10 by 8`, meters, 2–20 m bounds), material style keywords (`brick`, `timber`/`wood`, `modern`, `stone`), two-storey variant; unsupported/ambiguous descriptions rejected safely.
- Workflow order hardened: validated project scene is saved and activated before `SWARM.run_task`, closing the window where a concurrent editor could sync another build's objects into the previously active project's snapshot.
- Edit sync rollback: if catalog save fails after snapshot write, the previous snapshot is restored and `SPATIAL.transaction` rolls back the active scene and log.
- `/api/v1/spatial/nano-build` exposes top-level `status`, `project_id`, `task_id`, `has_scene`, `validation_error` alongside the workflow object.
- Added tests: dimensions/materials/unsupported/ambiguous requests; full multi-project lifecycle (build A/B/C, edit, isolation, reopen, sync rollback).
- Latest worker suite: `cd worker && python -m pytest -q` -> `161 passed, 181 warnings` (repeated runs: 16.47s, 15.55s) (verified twice in a row after final edits).
- Made the local-model discovery test self-contained so it no longer depends on config state left by earlier tests.
- Android debug APK build verified with local Gradle 8.11.1: `BUILD SUCCESSFUL in 1m 23s`, `app/build/outputs/apk/debug/app-debug.apk` (~48 MB) generated at 22:55 after the final Kotlin change; backend-only third-pass edits do not affect the APK.
