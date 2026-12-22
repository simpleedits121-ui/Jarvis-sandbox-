# Codex handoff

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Latest pushed commit: `f0391ef44258065bc4574c43a6fbdf1710b68150`; worker CI passed on parent `04aa6ee` (run `51132690213`).
- Current batch: assembly now requires accepted boundary producer/recipient IDs to match current region owners, preventing stale handoffs from authorizing replacement workers.
- Verification: focused assembly/handoff checks passed (3); full worker suite passed 140 tests; `compileall` and `git diff --check` passed. Latest remote was `f0391ef` before this batch.
- Next: commit and push stale-owner enforcement, check CI, then continue auditing user-facing assembly and recovery integration.
- Runtime reality: GGUF inference was actually verified on Android ARM64 Termux with llama.cpp 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. Runtime and weights are separately installed. Worker routes share a single inference slot; streamed responses and model lifecycle management are not implemented.
- Product limits: assembled GLBs preserve separate region geometry but do not weld meshes. Automatic region subdivision is not wired into scene creation. Specialists are not all independent model-backed tool executors. Image-to-3D reconstruction is unavailable. Android APK builds are verified in GitHub Actions; local Android build tooling is absent.
- Test environment: use `$TMPDIR/jarvis-test-site:worker` on `PYTHONPATH` for the available FastAPI/Starlette overlay because system FastAPI/Starlette and httpx versions are incompatible; installed Pydantic is 1.10.27.
