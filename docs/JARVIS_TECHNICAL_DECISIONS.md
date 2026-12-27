# JARVIS technical decisions

## 2026-12-27 — BOT-001 stores indexed triangle meshes as JSON

- Decision: use a bounded `{vertices, faces}` JSON contract and Python standard-library geometry checks for BOT-001's first edit path.
- Reason: existing Spatial Forge stores primitive descriptors and does not provide actual editable mesh arrays. The small contract makes real geometry changes, validation and persisted before/after evidence testable without adding a mobile-heavy dependency.
- Consequence: API clients can import actual indexed mesh data now, but OBJ/GLB decoding and direct Android file import remain follow-up work. JSON is the internal first-pass mesh contract, not the final user-facing asset format.
- Edit semantics: split one selected triangle into three by adding a centroid, within explicit world-space bot bounds and an expected revision. Stage the complete candidate, validate it, then atomically replace one persisted mesh record. Rejecting an operation leaves the old record intact.
- Scale limits: 20,000 vertices and 40,000 faces per mesh; at most 128 persisted meshes.
