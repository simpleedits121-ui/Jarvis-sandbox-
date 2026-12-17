# JARVIS — Project Vision & Engineering Brief for Gemini

## 1. Mission

JARVIS is a personal, local-first AI-powered creative operating environment for Android. It is **not another chatbot**, a thin wrapper around a cloud model, or a dashboard full of fake buttons.

The goal is to give one person a coherent environment in which they can think, plan, create, build, inspect, automate, and coordinate complex projects. It should feel like a premium operating environment: the clarity and restraint of Apple's best interfaces, the cinematic presentation of a premium streaming app, and the depth of a professional creative workstation — while remaining distinctly JARVIS.

The user wants a polished, delightful product, not a beginner-looking prototype. Take initiative on design and engineering decisions, but preserve working features, user data, and project history.

## 2. Product principles

1. **Local-first and privacy-aware.** Prefer on-device inference, local files, and local processing. Network access is optional and explicit. Never imply a cloud service is local.
2. **One coherent environment.** Chat, agents, swarm orchestration, files, terminal, spatial workspace, 3D creation, and device bridge should feel like parts of one product, not unrelated demo screens.
3. **Truthful capability.** No fake status, pretend integrations, dead controls, fabricated progress, or claims that a model/agent completed work when it did not.
4. **Progressive complexity.** Normal mode is calm and approachable. Studio/spatial modes expose advanced tools when needed.
5. **Premium craft.** Strong hierarchy, generous spacing, purposeful motion, consistent surfaces, careful typography, restrained color, and polished empty/loading/error states.
6. **Performance is a feature.** Target the actual Android device, avoid needless GPU effects, keep animations smooth, and adapt rendering under thermal or memory pressure.
7. **Preserve first.** Do not delete, replace, or casually refactor existing capabilities, project data, worker contracts, or architecture. Make small reviewable commits and document migrations.

## 3. Target device and constraints

Primary device: Motorola Moto G96 5G.
- Android 16, arm64
- Snapdragon 7s Gen 2 (SM7435)
- Adreno 710 GPU
- 120 Hz display
- 8-core CPU (4x Cortex-A78 + 4x Cortex-A55)

Primary development constraints:
- Android-first; avoid requiring a desktop PC or paid cloud compute.
- Kotlin + Jetpack Compose native app.
- Local-first architecture; optional online providers may support heavy tasks.
- Optimize for stable, cool operation. 60 FPS is a goal where practical, not a reason to overheat or drain battery.
- TouchSpatial must work without camera permission. Camera access is only for an explicitly selected immersive AR mode.

## 4. Current repository / working branch

Repository: https://github.com/simpleedits121-ui/Jarvis-sandbox-
Active feature branch: feature/spatial-os-shell

Use the branch above for this work. Do not push redesign work to main or overwrite the user's separate JARVIS app.

Current app uses:
- Kotlin and Jetpack Compose / Material 3
- SceneView ARSceneView 4.18.0
- MediaPipe Tasks Vision 0.10.21
- ARCore for immersive AR
- Local Python FastAPI worker, default URL http://127.0.0.1:8765
- Existing modules include Home, Files, File detail, Terminal, Agent, Swarm, Spatial Forge, Spatial OS, Bridge, and 3D Lab.
- Debug applicationIdSuffix is ".spatial" so debug builds can install beside the user's existing app.

Before changing anything, inspect the latest branch head and relevant files. Do not assume this brief reflects every recent code change.

## 5. Product architecture / experiences

### A. Everyday Home
A beautiful, calm landing space for the user's projects and tools. It should feel editorial and cinematic rather than like a generic admin dashboard. Feature cards should open real modules. The home screen should make the next useful action obvious.

### B. AI workspace
A unified workspace for direct conversation and AI assistance. The architecture should support multiple providers (for example, ChatGPT, Gemini, Claude, and local GGUF models) behind a provider abstraction. Provider names may appear as available options only when actually configured. Shared task context, provenance, and explicit handoffs matter more than simply showing several model logos.

### C. Agent and Swarm
Agent = a focused operator for a task.
Swarm = orchestration of specialist workers with explicit task ownership, dependencies, shared state, progress evidence, retries, and review. Preserve the existing JARVIS Swarm v0.4 foundation. Do not misrepresent coordination scaffolding as autonomous intelligence.

### D. Files and project library
A private workspace with safe import/export, clear file provenance, previews where possible, and no accidental destructive actions. Preserve app-private storage semantics.

### E. Terminal and Bridge
Safe workspace-scoped operations. Do not expose arbitrary shell execution without explicit design and security review. Bridge should clearly communicate what is transferred and where.

### F. Spatial OS
A touch-first 2.5D spatial desktop with movable, scalable, rotatable panels, focus, minimize/restore, and future persistence. It should feel like a premium desktop environment adapted for a phone, not a pile of floating debug cards.
- TouchSpatial is camera-free.
- Immersive AR is opt-in and uses ARCore + hand tracking.
- Clearly distinguish actual AR from screen-space simulation.
- Gesture interactions need smoothing, confidence handling, coordinate calibration, safe bounds, and accessible touch alternatives.

### G. 3D Lab / Character Forge / Spatial Forge
A future-ready creative environment for reference-image-to-3D workflows, scene editing, and character creation. Keep provider/model requirements explicit. Do not claim image-to-3D generation works unless a configured worker/provider actually supports it.
Preserve existing Character Forge versions, Spatial Forge, AETHER, and related project work.

### H. Character / companion
The broader JARVIS vision includes an original anime-scientist-inspired companion character (not a copy of an existing copyrighted character), with optional floating desktop-mate behavior, voice, expressions, and animations. Keep this modular and thermally aware.

## 6. Visual direction

Use a premium cinematic design language:
- Deep graphite / ink / midnight surfaces, not pure black everywhere.
- Restrained icy-blue / silver / muted-violet accents; use bright color sparingly.
- Layered translucent surfaces only where legibility remains excellent.
- Large editorial headings, compact uppercase metadata, clear body typography.
- Generous whitespace, consistent corner radii, subtle borders, and soft elevation.
- Strong visual storytelling in hero cards; avoid generic gradient blobs as a substitute for design.
- Horizontal shelves for related tools/content where appropriate.
- A small number of primary navigation destinations; secondary tools remain discoverable from a studio/library.
- Thoughtful transitions and microinteractions, but reduced-motion and low-power alternatives.
- Maintain accessibility: readable contrast, clear labels, adequate touch targets, screen-reader descriptions.

Do not copy Apple TV or any other app pixel-for-pixel. Use them as quality references only. JARVIS needs its own identity.

## 7. Existing engineering status / caution

The current Spatial OS is a prototype and needs deeper engineering:
- Floating panel state is currently in-memory and basic; persist layouts safely.
- Add true focus/z-order and reliable bounds handling.
- Minimized windows have a restore dock.
- The AI panel in SpatialOS currently communicates that provider connections are not configured; retain truthful wording until connected.
- Immersive AR has ARCore + MediaPipe integration, but gesture calibration, smoothing, lifecycle, orientation, thermal behavior, and device validation remain important.
- Do not label a screen-space effect as room-anchored AR.
- Do not add unverified package APIs or assume CI passing means runtime/device behavior is validated.

## 8. Working agreement for Gemini

Act as a senior product designer and Android systems engineer working alongside the existing project owner.

For every task:
1. Inspect the latest branch, architecture, and exact files first.
2. State the intended scope and risks briefly.
3. Make a coherent implementation, not just a mockup or advice, when repository access permits.
4. Preserve existing behavior and data. Avoid unrelated rewrites.
5. Make controls functional; remove or label unavailable features rather than faking them.
6. Add/update tests or static checks where possible.
7. Run the repository's Android CI/build workflow and inspect failures.
8. Report exact changed files, commit SHA, build/test evidence, and remaining limitations.
9. Never claim the user has tested the app; device testing is intentionally deferred until a complete release candidate.
10. Never expose secrets, tokens, private files, or user data in logs or commits.

Do not create a parallel replacement app. Continue the existing native Kotlin project.

## 9. Immediate design/engineering direction

Continue the premium redesign across the entire app:
- Bring all screens into one consistent design system.
- Make navigation calm and intentional rather than overcrowded.
- Improve screen-specific layouts, empty states, dialogs, sheets, and loading/error states.
- Keep Home cinematic, with a featured Spatial OS experience and a horizontal studio shelf.
- Improve Spatial OS panel focus, z-order, layout persistence, dock, and responsive bounds.
- Ensure every navigation destination remains reachable.
- Then harden lifecycle, accessibility, performance, privacy, and release verification.

## 10. Definition of done

A task is not done because a screen looks attractive. It is done when:
- The implementation is in the existing app and branch.
- Existing capabilities/data remain intact.
- Every visible control has a real behavior or a clear unavailable state.
- The design is coherent across relevant screens.
- The code compiles and automated checks pass for the exact commit.
- Runtime/device limitations are honestly documented.
- The project owner receives a concise, evidence-based change report.

**North star:** JARVIS should feel like a personal creative universe — calm when you enter, powerful when you need it, private by default, and genuinely useful for turning ideas into finished work.
