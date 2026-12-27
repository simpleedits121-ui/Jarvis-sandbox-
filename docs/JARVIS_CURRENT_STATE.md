# JARVIS current state

Last updated: 2026-12-27

## Checkout

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- HEAD: `2cce716` (`Harden saved spatial anchors and reset window layout`)
- Remote branch was aligned with HEAD when inspected.
- Working tree is not clean. Model Forge files in `worker/jarvis_worker/modelforge/`, its worker import in `worker/jarvis_worker/main.py`, and its tests were already uncommitted when this BOT-001 work began. They were preserved and not redesigned. BOT-001 also adds code to `main.py`.
- No Android Gradle wrapper or system Gradle executable is available in this environment; the Android changes have not been build-verified here.

## Phase and implementation

BOT-001 and a first bounded BOT-002/BOT-003 coordinator slice are implemented. OBJ/JSON meshes receive stable per-face IDs. Face-split operations persist inverse patches, allowing a bot transaction to roll back without restoring an obsolete whole-mesh snapshot. A local coordinator registers 1–100 logical bots, assigns distinct face IDs, persists task records, schedules at most four worker threads, applies actual split operations to one shared mesh, detects duplicate active face ownership, records failures, and can reassign failed tasks with corrected bounds. Bots prepare disjoint edits concurrently; stable-ID compare-and-swap commits are serialized and revisioned.

Worker routes:

- `POST /api/v1/spatial/meshes`
- `POST /api/v1/spatial/meshes/obj`
- `GET /api/v1/spatial/bot-001`
- `GET /api/v1/spatial/meshes/{mesh_id}`
- `GET /api/v1/spatial/meshes/{mesh_id}/inspect`
- `POST /api/v1/spatial/meshes/{mesh_id}/bot-001/split-face`
- `GET /api/v1/spatial/meshes/{mesh_id}/export.obj`
- `POST /api/v1/spatial/meshes/{mesh_id}/bot-001/rollback`
- `GET /api/v1/spatial/swarm`
- `POST /api/v1/spatial/meshes/{mesh_id}/swarm/construction`
- `POST /api/v1/spatial/swarm/runs/{run_id}/recover`

The worker accepts OBJ and JSON meshes. The Android screen provides OBJ file selection, a first-face edit, rollback, ten-bot construction and swarm counter visibility. GLB decoding and arbitrary face selection remain unimplemented.

## Files changed for BOT-001

- `worker/jarvis_worker/spatial/nanobot.py` — geometry inspection, BOT-001 work bounds, revision checks, staged edit validation and atomic persistence.
- `worker/jarvis_worker/main.py` — authenticated import, inspect, read, state and split-face routes. This file also contains pre-existing Model Forge edits.
- `worker/tests/test_nanobot.py` — real geometry delta, persistence, rollback-on-failure, stale revision, world bounds and API coverage.
- `app/src/main/java/com/jarvis/sandbox/SpatialForge.kt` — BOT-001 status and mesh operation summaries.
- `worker/README.md` — API contract and limits.

## Verification checkpoint

- `PYTHONPATH="$TMPDIR/jarvis-test-site:worker" pytest -q worker/tests/test_nanobot.py` — 19 passed.
- `PYTHONPATH="$TMPDIR/jarvis-test-site:worker" pytest -q worker/tests` — 191 passed; deprecation warnings from the supplied FastAPI/Starlette overlay.
- `python -m compileall -q worker/jarvis_worker/spatial/nanobot.py worker/jarvis_worker/main.py worker/tests/test_nanobot.py` — passed after the snapshot/API additions.
- `git diff --check` — passed after the implementation and documentation changes.
- No Android build or device verification was performed.

## Host swarm workload measurements

Run against 100 independent triangle targets per generated mesh in this container. Each selected face was actually split and persisted. The coordinator recorded a four-worker peak and cap in every run; these are host results, not Moto G96 measurements.

| Logical bots | Completed tasks | Peak workers | Elapsed seconds | Tasks/second | Process CPU seconds | Peak RSS KiB |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 10 | 4 | 0.671 | 14.90 | 0.894 | 27164 |
| 25 | 25 | 4 | 1.944 | 12.86 | 2.837 | 28428 |
| 50 | 50 | 4 | 5.416 | 9.23 | 8.177 | 29120 |
| 100 | 100 | 4 | 15.040 | 6.65 | 22.991 | 30888 |

## Next exact action

Remaining milestone work: robust worker interruption recovery, dependency-aware planner tasks, and target-device 25/50/100-bot benchmarks. Build and exercise the Android debug app in CI/device. Host workloads are Python worker measurements; commit serialization remains a throughput limit.

## Risks and open work

- Only triangle-split is implemented; repair and arbitrary vertex/face edits are not.
- OBJ import/export is implemented; GLB decoding is not.
- Rollback applies an operation-specific inverse patch and supports latest BOT-001 rollback.
- Coordinator retry reassigns failed tasks into a new run; full interrupted-run recovery and task dependency planning remain open.
- Cross-process concurrent writer locking is not implemented; revision checks and a per-process lock protect the normal single-worker runtime.
- Android source changes need CI/Gradle build verification in an environment with Android build tooling.
- Existing Model Forge work remains uncommitted and must not be overwritten by follow-up edits.
