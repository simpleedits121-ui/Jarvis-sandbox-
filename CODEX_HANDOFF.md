# Codex handoff

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Latest pushed commit: `089da06511ea8958119ff054396d137e7319bce4`; APK CI is in progress (run `51133763430`).
- Current batch: every blocked-task resume, including ordinary run API calls, consumes the persisted three-attempt budget. Exhaustion returns HTTP 409.
- Verification: focused retry tests passed (4); full worker suite passed 141 tests; `git diff --check` passed. Android build is unavailable locally (no Gradle/SDK).
- Next: push and inspect retry worker CI; inspect APK CI on `089da06`; keep integrating remaining truthful product gaps.
- Runtime reality: GGUF inference was actually verified on Android ARM64 Termux with llama.cpp 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. Runtime and weights are separately installed. Worker routes share a single inference slot; streamed responses and model lifecycle management are not implemented.
- Product limits: assembled GLBs preserve separate region geometry but do not weld meshes. Automatic region subdivision is not wired into scene creation. Specialists are not all independent model-backed tool executors. Image-to-3D reconstruction is unavailable. Android APK builds are verified in GitHub Actions; local Android build tooling is absent.
- Test environment: use `$TMPDIR/jarvis-test-site:worker` on `PYTHONPATH` for the available FastAPI/Starlette overlay because system FastAPI/Starlette and httpx versions are incompatible; installed Pydantic is 1.10.27.
