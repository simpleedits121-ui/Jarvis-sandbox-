# JARVIS Spatial OS — Execution Plan

Status: execution baseline  
Target device: Motorola moto g96 5G, Android 16, Snapdragon 7s Gen 2 / Adreno 710  
Primary stack: Kotlin, Jetpack Compose, SceneView/ARCore, MediaPipe  
Working branch: `feature/spatial-os-shell`

## Product definition

JARVIS Spatial OS is an Android-first spatial workspace with three connected experiences:

1. **Spatial Desktop** — camera-free, touch-first, multi-window workspace.
2. **Immersive AR** — optional camera passthrough, room-aware anchors and hand interaction.
3. **Holographic Lab** — 3D creation and manipulation environment.

It is not a replacement Android OS and cannot bypass Android's application sandbox. It must use supported Android APIs and clearly distinguish native external apps, virtual/in-app windows, and system-level capabilities that require special privileges or compatible device support.

## Non-negotiable engineering rules

- Preserve the existing JARVIS Sandbox, Swarm, Character Forge, Spatial Forge, worker and AETHER work.
- Do not merge experimental work into `main` until release acceptance.
- Do not uninstall or overwrite the user's existing JARVIS installation during development.
- Debug builds use a distinct application ID suffix; release identity/signing is managed separately.
- Camera is never activated in Spatial Desktop or Battery Saver mode.
- Keep processing local by default. No hidden cloud fallback.
- No feature is described as complete unless its implementation exists and its acceptance criteria are met.
- Reuse libraries selectively; do not import whole unrelated applications.
- Record third-party license and dependency obligations before copying code or assets.
- Design for portrait-first phone use, then landscape/tablet layouts.
- Target 60 FPS where feasible, but use measured adaptive quality and thermal limits rather than promising fixed frame rates.

## Reference projects and permitted use

| Reference | Intended use | License / constraint |
|---|---|---|
| Bluebird | Study Compose shell, window state, taskbar, launcher and adaptive desktop patterns | Apache-2.0; verify individual assets/dependencies |
| Dextop | Study Android virtual display, workspace and input routing capabilities | GPL-3.0; do not copy code into this app without an explicit licensing decision |
| SceneView | Existing Android 3D/AR rendering foundation | Apache-2.0; pin version compatible with current toolchain |
| Android XR Samples | Study spatial panels, orbiters and environment patterns | Apache-2.0; XR APIs may not apply to ordinary phones |
| MediaPipe Samples | Hand landmark pipeline, GPU delegate, confidence and latency controls | Verify model and sample licenses separately |
| GestureControl | Study calibrated cursor, pinch, scroll and navigation behavior | Review repository license before code reuse |
| Portal-ble | Research natural hand-to-object interaction in phone AR | Review license and Unity implementation constraints |
| Three-Live | Evaluate future AI-generated 3D scene sandbox/export pipeline | Apache-2.0; assess native runtime and phone cost before adoption |
| Oxygen | Study spatial AI brainstorming UX only | MIT; SwiftUI/RealityKit implementation is not Android-portable |

## Phase 0 — Repository baseline and risk removal

Deliverables:
- Inventory existing modules, routes, services, dependencies and assets.
- Map current screen flows and identify duplicate or dead code.
- Document package IDs, signing model, versioning and data migration behavior.
- Audit Android permissions, camera lifecycle, foreground services and local network boundaries.
- Record dependency versions and native ABI/page-size constraints.
- Create a capability matrix separating implemented, partial, planned and hardware-limited features.

Acceptance:
- Existing app data is protected.
- Debug APK installs alongside the existing JARVIS app.
- No existing project feature is removed without a documented replacement.
- Every external integration has a stated permission, data flow and failure mode.

## Phase 1 — Premium design system and spatial shell

Deliverables:
- A coherent JARVIS design language: typography, spacing, color tokens, material, elevation, blur, borders, motion and icon rules.
- Responsive portrait-first desktop canvas and landscape workspace.
- System status/quick controls, app library, dock, contextual controls and workspace switcher.
- Reusable window component with focus, z-order, drag, resize, snap, minimize, restore and close.
- Shared motion specification for launch, close, focus, mode transition and workspace transition.
- Reduced-motion and high-contrast behavior.

Acceptance:
- All shell screens use the same design tokens and component system.
- No decorative-only controls: each visible control has a real action or is clearly disabled.
- Touch targets and text remain usable on the Moto G96 screen.
- Windows remain within safe bounds and preserve state across app restarts.
- TouchSpatial remains camera-free.

## Phase 2 — Android application integration and lifecycle

Deliverables:
- Installed-app discovery through PackageManager with Android package visibility rules.
- App library, search, favorites, recent apps and launch intents.
- Distinguish native external app launch from in-app JARVIS windows.
- In-app app surfaces for JARVIS tools (Agent, Swarm, Forge, Files, Settings, Media and supported web content).
- Lifecycle-aware window restoration and crash recovery.
- Supported multi-window/virtual-display integration only where Android and device privileges allow it.

Acceptance:
- Every listed app action either launches the real Android app or opens a real in-app module.
- No fake embedded Android app windows.
- Unsupported external windowing behavior is explained in UI rather than simulated.
- App state restoration does not relaunch unsafe actions.

## Phase 3 — Spatial runtime and interaction engine

Deliverables:
- Central window registry and deterministic state reducer.
- Input routing for touch, stylus, mouse/keyboard and optional hand tracking.
- Gesture state machine with calibration, smoothing, hysteresis, confidence thresholds, debouncing and lost-tracking recovery.
- Pinch select, hold/drag, two-hand resize, rotate, flick, scroll and contextual tap.
- Manual 360-degree world rotation independent of physical device rotation.
- User-configurable sensitivity and gesture disable switch.

Acceptance:
- Gesture actions are mutually exclusive and do not cause accidental resize/move.
- Two-hand resize requires two detected hands and two valid pinch states.
- Touch interaction remains fully usable when camera/hand tracking is unavailable.
- Camera frames and landmark processing remain local and are released on mode exit.

## Phase 4 — Immersive AR and environment system

Deliverables:
- Explicit permission and AR availability flow.
- ARCore session lifecycle and camera resource ownership.
- Plane/depth/anchor capability detection and graceful fallback.
- Stable room anchors for supported sessions; persistence only where ARCore/device support permits.
- Environment presets and transitions.
- Spatial panels with depth, readable scale, safe placement and occlusion policy.
- Battery Saver mode that never starts camera tracking.

Acceptance:
- Entering AR never happens implicitly.
- Leaving AR releases camera and tracking resources.
- Tracking loss, permission denial and unsupported ARCore devices have usable fallback states.
- No unsupported promise of persistent room mapping on devices that do not provide it.

## Phase 5 — Holographic Lab and 3D content

Deliverables:
- GLB/glTF import, preview, transform, duplicate, delete and export.
- Scene hierarchy and object selection.
- Gizmo-based translate/rotate/scale with touch and gesture input.
- Asset library and material/environment presets.
- Integration with existing Spatial Forge and Character Forge.
- Optional Three-Live evaluation behind an isolated adapter, not a mandatory dependency.

Acceptance:
- Imported assets retain correct transforms and materials where supported.
- Editing actions are undoable or have a safe reset path.
- Large scenes use adaptive quality and memory budgets.
- Existing Forge outputs remain compatible.

## Phase 6 — JARVIS AI and swarm integration

Deliverables:
- Unified command surface for local GGUF and deterministic local tools.
- Agent directory, task board, task status, messages and bounded memory.
- Permissioned tool registry with explicit approval for destructive actions.
- Project-aware context linking Spatial Forge, Character Forge, files and workspace state.
- Non-blocking progress reporting and recoverable task execution.
- Offline state and model-unavailable state that are honest and useful.

Acceptance:
- No task is reported complete without a result artifact or verifiable action result.
- Agents cannot bypass tool permissions or approval gates.
- Local-only mode makes no remote requests.
- Failed tasks preserve diagnostic reports and do not corrupt project files.

## Phase 7 — Performance, accessibility, privacy and hardening

Deliverables:
- Frame-time, memory, thermal and battery telemetry.
- Adaptive render scale, frame pacing and quality profiles.
- Lifecycle/resource leak review for camera, GL, coroutines and services.
- Accessibility labels, screen reader order, contrast, reduced motion and large text.
- Local data inventory, export/backup and deletion controls.
- Release signing and safe update strategy.

Acceptance:
- Performance claims are based on measured device runs, not theoretical specs.
- No camera usage in camera-free modes.
- No credentials or private tokens in source, logs or exported reports.
- App survives rotation, background/foreground, process recreation and permission changes.

## Phase 8 — Final release verification

No user device testing is requested during feature implementation. However, engineering checks (compile, static analysis, unit tests and CI builds) remain required at each integration boundary to prevent broken changes from accumulating.

Final user acceptance is deferred until all phases are implemented. The final test pack must include:
- Install beside existing JARVIS and update the debug build safely.
- First launch, permission denial and recovery.
- Portrait and landscape.
- Spatial Desktop with camera permission denied.
- App launch, window focus, drag, resize, snap and restoration.
- AR entry/exit, tracking loss and camera release.
- Hand gestures in suitable lighting and fallback touch control.
- 3D import/edit/export.
- Swarm task success, failure, cancellation and approval.
- Battery Saver, backgrounding and thermal adaptation.
- Data preservation and release signing.

## Delivery protocol

Each implementation loop:
1. Read the current branch and relevant files.
2. Choose one bounded milestone.
3. Implement the smallest coherent set of changes.
4. Review the diff for architecture, security, accessibility and licensing.
5. Run compile/static/CI checks where available.
6. Record exact commit, changed files, known limitations and next milestone.
7. Never claim runtime/device acceptance without actual device evidence.

## Current baseline

- Branch: `feature/spatial-os-shell`
- Baseline commit at plan creation: `bb0b11539b1d48de126647cb86655a600811d840`
- Existing app: Kotlin + Jetpack Compose, SceneView ARCore and MediaPipe hand landmarks.
- Existing shell/AR implementation is a prototype, not a complete spatial OS.
- Debug build uses `applicationIdSuffix = ".spatial"` to avoid colliding with the user's existing package.
- The latest two-hand pinch correction is committed, but its newest CI run must be checked before claiming it builds.
