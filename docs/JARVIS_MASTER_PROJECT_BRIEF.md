# JARVIS Universal AI 3D Forge — master brief

## Objective

Build an Android-first, local-first 3D construction system that changes real, editable geometry and preserves evidence of each validated edit. Keep the existing Android app, worker, Swarm, Character Forge, Spatial Forge, AETHER and local-model work. Treat internal geometry workers and Android AccessibilityService workers as separate systems.

## Delivery order

1. Complete and integrate one real geometry worker, BOT-001.
2. Expand to cooperative mesh workers only after BOT-001's bounded edits, validation, persistence and recovery are established.
3. Continue broader 3D Forge, Character Forge and spatial environment work from existing modules.

The full product principles and phase acceptance criteria are in [the project handoff](../CODEX_HANDOFF.md) and [Spatial OS execution plan](SPATIAL_OS_EXECUTION_PLAN.md). Do not describe a plan, dashboard or coordination record as a geometry edit. Check [current state](JARVIS_CURRENT_STATE.md) and Git status before continuing.

## Current milestone

BOT-001 imports indexed triangle-mesh JSON, inspects topology and world bounds, and atomically splits one in-bounds face. The worker API persists revisions and before/after hashes. Spatial Forge displays mesh and operation summaries. OBJ/GLB mesh import and direct Android mesh-file editing are still open. See [current state](JARVIS_CURRENT_STATE.md) for the exact branch, test result and next action.
