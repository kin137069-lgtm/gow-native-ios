# iOS port (iPhone, A13, 4 GB RAM, 2.5 GB cap)

Native iOS app: Swift launcher + the C++ runtime as a static library, built on a
GitHub Actions macOS (arm64) runner, delivered as a private unsigned IPA.
The iOS changes live as `engine/patches/zzz-40x-*.patch` (applied last, after the
desktop chain). Nothing here touches the desktop build.

## Shape

- **Entry:** the Swift launcher (`ios/Launcher`) is the app. It calls
  `ps2_ios_run(bootElfPath)` (C, in `ps2_ios_runtime.cpp`); the runner's boot
  body is shared with desktop `main()` via `ps2_run_boot()`. On iOS
  `ps2EntryRunner` builds as a static library, not an executable.
- **Windowing / input / audio:** raylib `PLATFORM=Desktop_SDL`. raylib 5.5's SDL
  platform is **SDL2, not SDL3** (`find_package(SDL2 REQUIRED)`); SDL2
  `release-2.32.10`, prebuilt by the workflow into a prefix passed with
  `CMAKE_PREFIX_PATH`. SDL2 on iOS gives the window (EAGL) — the same stack
  BlueWake and Luigi's Mansion already run on this phone. Audio stays on
  raylib/miniaudio (CoreAudio backend); no `SUPPORT_MODULE_RAUDIO=OFF`
  (that was a Switch-only limitation).
- **GS renderer:** ANGLE, Metal backend, from jeremyfa/build-angle (pinned
  release `angle-5b05c5b`: `libEGL.xcframework` + `libGLESv2.xcframework`,
  `ios_deployment_target 16.0`). The workflow downloads it and passes
  `-DPS2X_ANGLE_DIR=<unzipped dir>`.
  - **ANGLE/Metal exposes ES 3.0 maximum** (hard cap in upstream
    `mtl_common.h`: `kMaxSupportedGLVersion = (3, 0)`; no ES 3.1/3.2 on Metal).
    So the GS loader is retargeted to ES 3.0: the ES 3.1-only functions
    (`glDispatchCompute`, `glMemoryBarrier`, `glClearBufferData`,
    `glGetBufferSubData`, `glFramebufferParameteri`) are loaded as optional —
    they are only used by the frame-hash path (`PublishShared`, which has no
    callers) or not at all. The vertex-ring attrib functions were already
    optional. `glBufferStorage` was already optional (patch 47).
  - **`glTextureBarrier` does not exist on ANGLE/Metal at any version**
    (desktop GL 4.5 / `GL_ARB_texture_barrier`; in ES only the `NV` extension).
    The 5 call sites in `gs_hw_backend.cpp` use a pass-split fallback instead:
    unbind + rebind the current FBO (ends ANGLE's Metal render encoder) +
    `glFlush`, when the real barrier pointer is null.
  - **Presentation is RAM readback** (`ReadPixels` → raylib texture), the path
    the code already takes when shared presentation is off. No host-context
    sharing on iOS (`CaptureHostContext` is a no-op); the GS context is a
    standalone ANGLE EGL context (surfaceless, no window surface — the GS
    renders offscreen into FBOs).
  - Internal scale **1x** for the first build (`PS2X_GS_HW_SCALE=1`).
- **VU1:** AOT native blocks (`vu1n_gen.py`) + interpreter. The x64 JIT patches
  (18/20/27/51) are guarded by `#if defined(__x86_64__) || defined(_M_X64)`
  and inert on ARM64 — no patch-selection change. No on-device VU1 recording.
- **Touch controls:** pad injection API in `ps2_pad.cpp`
  (`ps2SetTouchPadState`, buttons + 4 stick axes, OR'd into the polled pad
  packet); the overlay is drawn with raylib in the present step
  (`gs_host_present.cpp`) and reads raylib touch input. QTE chord-holding
  comes from patches 53/58, so the overlay must deliver held-button chords.
- **Memory (2.5 GB cap):** scale 1x, the existing GS texture budget
  (patch zzz-004), Increased Memory Limit entitlement. No gameplay RSS exists
  anywhere — only an on-device test settles it.
- **Game data:** private repo `kin137069-lgtm/gow-native-ios-data`, release
  `game-data`, 17 x 500 MB parts (`disc-usa.tar.500m-00..16`), all SHA-256
  verified. The workflow downloads them with the `GAME_DATA_TOKEN` secret
  (fine-grained PAT, read on the data repo, set as a repository secret on the
  fork) and reassembles the prepared disc folder. The ISO itself is never in
  the app; the runner boots the extracted folder (`DiscSource::openExtracted`).

## Build (CI, `ios.yml`)

Two configures, like the Linux pipeline but split by toolchain:

1. **Host** (macOS arm64, native): fetch runtime + apply patches, build
   `ps2xRecomp`, run the recompile step against the prepared disc, sync the
   generated code. The recompiler is a host tool; it never runs on the phone.
2. **iOS** (`CMAKE_SYSTEM_NAME=iOS`, arm64, Xcode toolchain): build
   `ps2_runtime` + `ps2EntryRunner` (static lib) with raylib/SDL2 + ANGLE.
3. `xcodebuild` the Swift launcher app, linking the static lib + ANGLE
   XCFrameworks; package the unsigned IPA; verify (Payload/<app>.app,
   bundle id, unsigned, 0 personal identifiers); deliver privately.

## Patches (zzz-40x, in order)

- `zzz-400-ios-cmake.patch` — iOS branches in both CMakeLists (runtime-only
  build, raylib Desktop_SDL + SDL2 prefix + ANGLE dir, debug UI off,
  `ps2EntryRunner` as a static lib).
- `zzz-401-ios-runtime-entry.patch` — `ps2_ios_runtime.cpp` (new) +
  `main.cpp`: boot body as `ps2_run_boot()`, `main()` guarded off on iOS.
- `zzz-402-ios-gs-angle.patch` — `gs_gl.cpp`: ANGLE EGL context (16x16 pbuffer,
  ES 3.0), ES 3.0 loader (3.1-only functions optional), no host capture.
- `zzz-403-ios-texture-barrier.patch` — `gs_hw_backend.cpp`: pass-split
  fallback at the 5 `TextureBarrier` sites.
- `zzz-404-ios-touch-pad.patch` — `ps2_pad.cpp`: touch injection API.
- `zzz-405-ios-shader-es.patch` — `gs_shader_program.h` + `gs_hw_backend.cpp`:
  GS shaders on ES 3.00 (`#version 430 core` -> `#version 300 es`, dual-source
  blending emulated in-shader: ANGLE/Metal does not advertise
  `GL_EXT_blend_func_extended`).
- `zzz-406-ios-touch-overlay.patch` — `gs_host_present.cpp`: raylib touch
  controls overlay (buttons + stick) feeding the injection API.

## Open risks (in order)

1. Memory — no gameplay RSS exists; 2.5 GB cap is tighter than the Switch
   ~3 GB bound. Only an on-device test settles it.
2. raylib/SDL2 on iOS inside a Swift app (SDL window creation from UIKit,
   main-thread rules) — same shape as BlueWake/LM, but unverified for this
   runtime until the first CI build + device test.
3. ANGLE ES 3.0 retarget — the loader changes are audited (see above), but
   the GS backend's shader code is GLSL 430 on desktop; what GLSL version
   the GS shaders need on ES 3.0 (GLSL ES 3.00) is the next thing to check
   if the first render is black.
4. Performance on A13 — desktop 60 fps does not transfer; start at 1x and
   measure.
