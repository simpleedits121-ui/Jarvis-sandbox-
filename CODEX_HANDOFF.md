# Codex handoff

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Latest pushed commit: `224da21803ff93f11c8675415e8ec06a93e0b950`; retry-budget worker CI passed (run `51134268511`). APK workflow for `089da06` is in progress (run `51133763430`).
- Current batch: Android blocked-task cards show recovery attempts and disable resume at the persisted three-attempt cap.
- Verification: worker suite for server retry changes passed 141 tests; Android build unavailable locally (no Gradle/SDK); `git diff --check` passed.
- Next: push UI retry indicator, inspect Android and worker CI; keep integrating remaining truthful product gaps.
- Runtime reality: GGUF inference was actually verified on Android ARM64 Termux with llama.cpp 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. Runtime and weights are separately installed. Worker routes share a single inference slot; streamed responses and model lifecycle management are not implemented.
- Product limits: assembled GLBs preserve separate region geometry but do not weld meshes. Automatic region subdivision is not wired into scene creation. Specialists are not all independent model-backed tool executors. Image-to-3D reconstruction is unavailable. Android APK builds are verified in GitHub Actions; local Android build tooling is absent.
- Test environment: use `$TMPDIR/jarvis-test-site:worker` on `PYTHONPATH` for the available FastAPI/Starlette overlay because system FastAPI/Starlette and httpx versions are incompatible; installed Pydantic is 1.10.27.
