# JARVIS current state

Last updated: 2026-12-27

## Checkout and preservation

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Current base at start of this work: `cc5831fd5ffc5e886a5aae07a36fb5ad5ba0ee70` (ahead of origin by the two BOT coordinator commits).
- Existing ModelForge work remains in the worktree and is not part of the JARVIS commit: its import hunk in `worker/jarvis_worker/main.py`, `worker/jarvis_worker/modelforge/`, and ModelForge tests/helpers under `worker/tests/`.
- Android build verification is unavailable here: no Gradle wrapper or system Gradle executable is present. No device test was run.

## Swarm implementation and boundaries

The Python FastAPI worker imports and persists OBJ/JSON mesh geometry, exposes inspection/export, and supports bounded stable-face splitting plus bounded vertex translation/rotation. Geometry operations validate the full mesh, enforce expected revisions and work bounds, and persist operation-specific inverse patches. Rollback checks the affected face/vertex values before applying the inverse, so a later edit to another region remains intact and a conflicting inverse fails safely.

The coordinator persists bot/task/run state, stable face IDs, revisioned commits, task dependencies, failure records and retries. It accepts up to 100 logical bot identities, schedules at most four active worker threads, and caps queued work at 500. Dependency waves wait for prerequisites and block dependents on failure. Restart recovery requeues interrupted work for explicit reassignment. Face-level ownership prevents duplicate active assignments; mesh commits are serialized and use stable-ID compare-and-swap.

This is a single-worker local coordinator, not distributed execution. The planner accepts explicit face assignments and dependency maps; it does not infer arbitrary construction plans from natural-language objectives. The Android screen supports OBJ import, current split operation, rollback and ten-bot construction/status. The new transform endpoint is available in the worker but is not exposed in the Android UI.

## Relevant worker routes

- `POST /api/v1/spatial/meshes/obj`, `POST /api/v1/spatial/meshes`
- `GET /api/v1/spatial/meshes/{mesh_id}`, `GET /api/v1/spatial/meshes/{mesh_id}/inspect`
- `POST /api/v1/spatial/meshes/{mesh_id}/bot-001/split-face`
- `POST /api/v1/spatial/meshes/{mesh_id}/bot-001/transform`
- `POST /api/v1/spatial/meshes/{mesh_id}/bot-001/rollback`
- `GET /api/v1/spatial/meshes/{mesh_id}/export.obj`
- `GET /api/v1/spatial/swarm`
- `POST /api/v1/spatial/meshes/{mesh_id}/swarm/construction`
- `POST /api/v1/spatial/swarm/runs/{run_id}/recover`

## Verification

- Full worker regression suite: `PYTHONPATH="$TMPDIR/jarvis-test-site:worker" pytest -q worker/tests` — 200 passed, 600 deprecation warnings in 46.27 seconds. It includes API, geometry, transaction rollback, concurrent disjoint-face preparation, overlap rejection, dependency failure/recovery, interrupted-run recovery, and scale stress tests.
- `python -m compileall -q worker/jarvis_worker worker/tests/test_nanobot.py` — passed.
- `git diff --check` — passed before this final state brief edit; rerun before commit.
- BOT-004 failure/recovery stress test: `PYTHONPATH="$TMPDIR/jarvis-test-site:worker" pytest -q -s worker/tests/test_nanobot.py -k scaled_swarm_recovers` — 4 passed. Logical bots / active cap / elapsed: 10 / 4 / 0.127 s; 25 / 4 / 0.365 s; 50 / 4 / 1.107 s; 100 / 4 / 4.397 s. Each case forced one failure on a restricted bounds lease, retained successful commits, recovered the failed task with corrected bounds, and verified persisted geometry.

## Known limitations

- Geometry construction operations currently cover stable-face splitting and rigid vertex transforms; broader modeling operations are outside this scope.
- Cross-process writer locking is not implemented; the runtime lock and revision checks protect the single-worker process.
- Android build and device integration remain unverified because this environment lacks Android build tooling.
- The ModelForge work listed above is preserved and must remain outside the JARVIS commit.
