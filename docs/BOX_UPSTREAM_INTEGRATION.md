# Box upstream source integration

This branch pins the upstream Android project [jegly/Box](https://github.com/jegly/Box)
as a Git submodule at `third_party/Box`.

- Upstream pinned commit: `1760e46e0fca1a021f87fa61cbc3251ead2ab3b7`
- Upstream licence: Apache-2.0 (retain upstream LICENSE, notices and third-party notices).
- Upstream Android project: `third_party/Box/Android/src`
- Upstream app module: `third_party/Box/Android/src/app`

## Important integration boundary

Box is a complete standalone Android application, not a reusable Android library module.
Its current Gradle project declares its own application ID (`com.box.gallery`), launcher
activity, dependency graph, and native subprojects. JARVIS Sandbox currently has a separate
application ID (`com.jarvis.sandbox`) and launcher activity. Blindly including Box's
application module in the JARVIS APK would create an invalid/conflicting app architecture.

This commit vendors the exact upstream source revision without modifying JARVIS's Gradle
configuration, manifest, launcher, or existing features. It is a source-import milestone,
not a claim that Box has already been embedded in the JARVIS APK.

## Checkout

Clone with submodules enabled:

```bash
git clone --recurse-submodules https://github.com/simpleedits121-ui/Jarvis-sandbox-.git
```

For an existing clone:

```bash
git submodule update --init --recursive
```

Box itself declares native upstream submodules for llama.cpp, stable-diffusion.cpp and
whisper.cpp. Those must also be initialized when building the standalone Box project.

## Device compatibility warning

The pinned upstream Gradle configuration currently declares minSdk 35, compileSdk 36,
and targetSdk 37. JARVIS Sandbox currently declares minSdk 26 and compileSdk 36.
Do not change JARVIS's SDK levels globally to accommodate Box. Validate the Box build
independently and assess the host-integration boundary before attempting any app merge.
