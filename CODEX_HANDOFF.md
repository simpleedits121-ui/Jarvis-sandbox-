# Codex handoff

- Repository: `simpleedits121-ui/Jarvis-sandbox-`
- Branch: `feature/spatial-os-product`
- Latest pushed commit: `a4147ed3f4d1535198ee385f1333b7e0e47759f0`; Android APK workflow passed (run `51134482204`).
- Completed: Android task cards show retry usage and disable blocked-task resumes after the three-attempt cap; assembly actions surface validation and the GLB download.
- Verification: worker CI passed on parent `224da21` (run `51134268511`); complete local worker suite passed 141 tests. Android APK build, package/signature verification, and upload passed. Branch was clean after push.
- Remaining limits: no streamed model output, dynamic skill installation, independent model execution for every specialist, automatic region subdivision, mesh welding, image-to-3D reconstruction, distributed remote worker transport, or cancellation of already-running tool code.
- Next: continue implementation while preserving these security and truthfulness boundaries; do not treat the product as vision-complete.
- Runtime reality: GGUF inference was actually verified on Android ARM64 Termux with llama.cpp 1.2.0 and Qwen2.5-0.5B-Instruct Q4_K_M. Runtime and weights are separately installed. Worker routes share a single inference slot; streamed responses and model lifecycle management are not implemented.
- Product limits: assembled GLBs preserve separate region geometry but do not weld meshes. Automatic region subdivision is not wired into scene creation. Specialists are not all independent model-backed tool executors. Image-to-3D reconstruction is unavailable. Android APK builds are verified in GitHub Actions; local Android build tooling is absent.
- Test environment: use `$TMPDIR/jarvis-test-site:worker` on `PYTHONPATH` for the available FastAPI/Starlette overlay because system FastAPI/Starlette and httpx versions are incompatible; installed Pydantic is 1.10.27.
