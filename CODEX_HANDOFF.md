# Codex handoff

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Latest pushed assembly batch: `ef86a9ebb39dc04084224acba9eb3e4f265ba4fc`; its GitHub worker CI passed (run `51131463628`).
- Current uncommitted batch: boundary store requires producer and recipient live leases to belong to the supplied task ID, preventing cross-task handoffs. Added regression coverage.
- Verification: focused boundary tests passed (3); full worker suite passed 138 tests after the task-binding change; `compileall` and `git diff --check` passed.
- Next: commit and push task-bound handoffs, then continue with stronger recovery/concurrency integration. Latest remote was verified at `ef86a9e` before this batch.
- Runtime reality: GGUF inference was actually verified on Android ARM64 Termux with llama.cpp 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. Runtime and weights are separately installed. Worker routes share a single inference slot; streamed responses and model lifecycle management are not implemented.
- Product limits: assembled GLBs preserve separate region geometry but do not weld meshes. Automatic region subdivision is not wired into scene creation. Specialists are not all independent model-backed tool executors. Image-to-3D reconstruction is unavailable. Android APK builds are verified in GitHub Actions; local Android build tooling is absent.
- Test environment: use `$TMPDIR/jarvis-test-site:worker` on `PYTHONPATH` for the available FastAPI/Starlette overlay because system FastAPI/Starlette and httpx versions are incompatible; installed Pydantic is 1.10.27.
