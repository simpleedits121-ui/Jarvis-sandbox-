# Codex handoff

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Latest pushed commit: `64e69a17641d357e828d6c7b2ade76714832dde3`; task-bound handoff worker CI passed (run `51131824761`).
- Current uncommitted batch: restart recovery now pages through the 1,000-record task store rather than scanning only the newest 100. Agent-slot wait is bounded to 60 seconds. Added restart and timeout regression tests.
- Verification: focused recovery/timeout tests passed (3); full worker suite passed 140 tests; `compileall` and `git diff --check` passed. Latest remote was verified at `64e69a1` before this batch.
- Next: commit and push recovery paging, inspect CI, then continue unresolved integration work.
- Runtime reality: GGUF inference was actually verified on Android ARM64 Termux with llama.cpp 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. Runtime and weights are separately installed. Worker routes share a single inference slot; streamed responses and model lifecycle management are not implemented.
- Product limits: assembled GLBs preserve separate region geometry but do not weld meshes. Automatic region subdivision is not wired into scene creation. Specialists are not all independent model-backed tool executors. Image-to-3D reconstruction is unavailable. Android APK builds are verified in GitHub Actions; local Android build tooling is absent.
- Test environment: use `$TMPDIR/jarvis-test-site:worker` on `PYTHONPATH` for the available FastAPI/Starlette overlay because system FastAPI/Starlette and httpx versions are incompatible; installed Pydantic is 1.10.27.
