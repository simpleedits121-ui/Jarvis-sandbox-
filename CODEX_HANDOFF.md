# Codex handoff

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Latest pushed base: `fa9c5ad29a951f1935876077b3c4b15cbadf12d9`
- Current uncommitted batch: explicit multi-region assembly. It persists leased bounds and boundary recipient region IDs; enforces completed task ownership, non-overlapping regions, valid object bounds and accepted cross-owner shared-face handoffs; exports GLB atomically; validates output; persists project provenance; limits assembly requests.
- Verification: full worker suite passed 137 tests after atomic export and route limiting changes; `compileall` and `git diff --check` passed. Remote branch was fetched and matched local HEAD at the start of this batch.
- Next: commit and push this batch, inspect GitHub worker CI, then continue the next highest-impact integration.
- Runtime reality: GGUF inference was actually verified on Android ARM64 Termux with llama.cpp 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. Runtime and weights are separately installed. Worker routes share a single inference slot; streamed responses and model lifecycle management are not implemented.
- Product limits: assembled GLBs preserve separate region geometry but do not weld meshes. Automatic region subdivision is not wired into scene creation. Specialists are not all independent model-backed tool executors. Image-to-3D reconstruction is unavailable. Android APK builds are verified in GitHub Actions; local Android build tooling is absent.
- Test environment: use `$TMPDIR/jarvis-test-site:worker` on `PYTHONPATH` for the available FastAPI/Starlette overlay because system FastAPI/Starlette and httpx versions are incompatible; installed Pydantic is 1.10.27.
