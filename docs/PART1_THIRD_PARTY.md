# Part 1 Third-Party Components & Asset Register

No model weights, proprietary code, API keys or secrets are bundled in the repository or APK.
License texts are not vendored here; consult each upstream project for the binding license.

| Component | Version / commit | Use | License (upstream) |
|---|---|---|---|
| llama.cpp | shallow clone commit `962e7fd`, backend reports `1.2.0-dev` | Native GGUF CPU inference | MIT |
| ggml (within llama.cpp) | same commit | CPU tensor backend | MIT |
| `libc++_shared.so` | Termux LLVM/NDK runtime package (`/data/data/com.termux/files/usr/lib`) | C++ runtime packaged in APK for JNI library | Apache-2.0 with LLVM exception |
| FastAPI | 0.115.6 | Worker HTTP API | MIT |
| Uvicorn | 0.34.0 | ASGI server | BSD-3-Clause |
| python-multipart | 0.20.20 | Upload form parsing | Apache-2.0 |
| httpx | 0.28.1 | Test/HTTP client | BSD-3-Clause |
| Pydantic | transitive (FastAPI 0.115.6 range) | Request/response models | MIT |
| Starlette | transitive | ASGI toolkit | BSD-3-Clause |
| Kotlin / Android Gradle Plugin / Jetpack Compose / AndroidX | Versions in `build.gradle.kts` / `app/build.gradle.kts` | Android app | Apache-2.0 (Kotlin: Apache-2.0) |
| JUnit | 4.13.2 | Android JVM unit tests only | EPL-1.0 |

Build-only tools not shipped: CMake, Ninja, Clang/LLD (LLVM Apache-2.0 with LLVM exception),
Gradle 8.9 (Apache-2.0), JDK 17 (GPLv2 with Classpath Exception), Android SDK.

Test model used during verification (not committed, not in APK):
`Qwen2.5-0.5B-Instruct` GGUF Q4_K_M (`qwen2.5-0.5b-instruct-q4_k_m.gguf`) — see the model card
for the applicable model license; users are responsible for the license of any model they import
into the app or worker.

Dev/verification tools: pytest (MIT), free of binary redistribution.
