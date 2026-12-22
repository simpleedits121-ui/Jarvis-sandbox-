# Codex handoff

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Latest pushed commit: `04aa6eefa64e229d7d3a84128fac715c5ca9c6bf`; recovery/timeout worker CI passed (run `51132690213`).
- Completed in recent batches: explicit validated multi-region GLB assembly, task-bound cross-agent handoffs, full-capacity restart recovery paging, and 60-second agent-slot acquisition timeout.
- Verification: targeted recovery/timeout tests passed (3); full worker suite passed 140 tests; `compileall` and `git diff --check` passed. Remote is clean and synchronized.
- Next: continue auditing user-facing assembly and recovery integration; preserve factual limits around mesh welding, automatic subdivision, and specialist model execution.
- Runtime reality: GGUF inference was actually verified on Android ARM64 Termux with llama.cpp 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. Runtime and weights are separately installed. Worker routes share a single inference slot; streamed responses and model lifecycle management are not implemented.
- Product limits: assembled GLBs preserve separate region geometry but do not weld meshes. Automatic region subdivision is not wired into scene creation. Specialists are not all independent model-backed tool executors. Image-to-3D reconstruction is unavailable. Android APK builds are verified in GitHub Actions; local Android build tooling is absent.
- Test environment: use `$TMPDIR/jarvis-test-site:worker` on `PYTHONPATH` for the available FastAPI/Starlette overlay because system FastAPI/Starlette and httpx versions are incompatible; installed Pydantic is 1.10.27.
