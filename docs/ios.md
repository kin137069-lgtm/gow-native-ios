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
- **Windowing / input / audio:** raylib `PLATFORM=SDL`. raylib 5.5's SDL
  platform is **SDL2, not SDL3** (`find_package(SDL2 REQUIRED)`); SDL2
  `release-2.32.10`, prebuilt by the workflow into a prefix passed with
  `CMAKE_PREFIX_PATH`. SDL2 on iOS gives the window (EAGL) — the same stack
  BlueWake and Luigi's Mansion already run on this phone. Audio stays on
  raylib/miniaudio (iOS backend, AVAudioSession); no `SUPPORT_MODULE_RAUDIO=OFF`
  (that was a Switch-only limitation). miniaudio's iOS backend includes
  `<AVFoundation/AVFoundation.h>`, which is Objective-C only, so on iOS
  raylib's `raudio.c` compiles as Objective-C and `ps2_audio_device.cpp`
  (the only other file including miniaudio.h) as Objective-C++
  (`zzz-408`, `enable_language(OBJC OBJCXX)` in the iOS CMake branch). The
  frameworks (AVFoundation, AudioToolbox, CoreAudio) are already linked by
  the Swift launcher's Xcode project.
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
    The 7 call sites in `gs_hw_backend.cpp` (channel shuffle, the draw batch's
    destination bind, its texture-from-target and reinterpret-source checks,
    and the 3 COLCLAMP=0 wrap-group barriers) go through
    `textureBarrierFallback()`: the real barrier on desktop GL, and on iOS a
    pass-split — unbind + rebind the current FBO (ends ANGLE's Metal render
    encoder) + `glFlush`, when the real barrier pointer is null.
  - **Presentation is RAM readback** (`ReadPixels` → raylib texture), the path
    the code already takes when shared presentation is off. No host-context
    sharing on iOS (`CaptureHostContext` is a no-op); the GS context is a
    standalone ANGLE EGL context (16x16 pbuffer, no window surface — the GS
    renders offscreen into FBOs).
  - **GS shaders are rewritten to GLSL ES 3.00** (`#version 430 core` ->
    `#version 300 es` + highp precision, in `BuildRasterProgram`), and the
    dual-source second output is emulated in-shader: ANGLE/Metal does not
    advertise `GL_EXT_blend_func_extended`, so draws whose blend factor is
    the source alpha (C = As) mix with the destination in the fragment shader
    (`uInShaderBlend`) and the fixed-function blend becomes a replace. The
    soft-blend path was already fully in-shader and is unchanged.
  - Internal scale **1x** for the first build (`PS2X_GS_HW_SCALE=1`).
- **VU1:** AOT native blocks (`vu1n_gen.py`) + interpreter. The x64 JIT patches
  (18/20/27/51) are guarded by `#if defined(__x86_64__) || defined(_M_X64)`
  and inert on ARM64 — no patch-selection change. The background VU1 compiler
  (patch 17, `ps2_vu1_jit.inl`) calls `std::system()`, which the iOS SDK marks
  unavailable; on iOS `runHidden()` returns -1 instead (`zzz-409`) — the JIT
  is opt-in via `GOW_VU1N_JIT`, never set by the iOS launcher, so the path is
  unreachable on-device. No on-device VU1 recording.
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

## Build (CI, `ios.yml`, `tools/pipeline/ios.py`)

Pipeline `tools/pipeline/ios.py` (macOS arm64 only; same output protocol as
`linux.py`). Stages, in order: `tools, fetch, data, angle, sdl2, vu1disc,
configure-host, vu1gen, recomp, sync, configure-ios, build-ios, launcher,
ipa`. A data-free `runtime-check` stage (configure-ios + build `ps2_runtime`,
no disc) runs on every push/PR touching the iOS files; the full build runs
only on manual `workflow_dispatch` (input `full: true`) because it downloads
8.5 GiB and takes hours.

1. **Host** (macOS arm64, native): fetch runtime + apply patches, build the
   VU1 generator (`ps2x_vu1_generator`) and run it + `vu1n_gen.py` to produce
   the pregenerated VU1 C++ (`vu1_generado/programa{0..12}.cpp`,
   `vu1n_generado/vu1n_part{0..5}.cpp` + `vu1n_fast{0..5}.cpp`), build
   `ps2_recomp`, run the recompile step against the prepared disc, sync the
   generated code. The recompiler and the VU1 generator are host tools; they
   never run on the phone. The host build does NOT build the macOS game.
2. **iOS** (`CMAKE_SYSTEM_NAME=iOS`, arm64, Xcode toolchain): build
   `ps2_runtime` + `ps2EntryRunner` (static lib) with raylib/SDL2 + ANGLE,
   debug UI and all logs off, VU1 from the pregenerated dir.
3. `xcodebuild` the Swift launcher app (`ios/Launcher/GodOfWar.xcodeproj`,
   scheme `GodOfWar`, bundle id `io.github.gow-native.ios`), linking the
   static libs via the `GOW_LIB_DIRS` build setting and the ANGLE XCFrameworks
   via `ANGLE_DIR`; package the unsigned IPA; verify (Payload/<app>.app,
   bundle id, unsigned, ANGLE frameworks embedded, no game data in the
   bundle, 0 personal identifiers); deliver privately.

Pinned dependencies (verified 2026-12-02):
- ANGLE `angle-5b05c5b` (jeremyfa/build-angle): `angle-ios-universal.zip`,
  5,233,863 B, SHA-256
  `a37573e5b86111e6f9e1affdc47ed756130239457aef83c9607158dc69a07ef1`,
  commit `5b05c5b672b7ef704b7fd0495ff4d16c2e99815c`.
- SDL2 `release-2.32.10`: `SDL2-2.32.10.tar.gz`, 7,630,262 B, SHA-256
  `5f5993c530f084535c65a6879e9b26ad441169b3e25d789d83287040a9ca5165`.
- `GAME_DATA_TOKEN`: fine-grained PAT, read on
  `kin137069-lgtm/gow-native-ios-data`, repository secret on the fork.
  The user creates it himself (same pattern as Luigi/Minish Cap).

## Patches (zzz-40x, in order)

- `zzz-400-ios-cmake.patch` — iOS branches in both CMakeLists (runtime-only
  build, raylib PLATFORM=SDL + SDL2 prefix + ANGLE dir, debug UI off,
  `ps2EntryRunner` as a static lib). The SDL2 prefix is also appended to
  `CMAKE_FIND_ROOT_PATH`: iOS cross-compiles with
  `CMAKE_FIND_ROOT_PATH_MODE_PACKAGE=ONLY`, so a prefix outside the SDK
  sysroot is invisible to `find_package` even on `CMAKE_PREFIX_PATH`.
- `zzz-401-ios-runtime-entry.patch` — `ps2_ios_runtime.cpp` (new) +
  `main.cpp`: boot body as `ps2_run_boot()`, `main()` guarded off on iOS.
- `zzz-402-ios-gs-angle.patch` — `gs_gl.cpp`: ANGLE EGL context (16x16 pbuffer,
  ES 3.0), ES 3.0 loader (3.1-only functions optional), no host capture.
  `EGL_DEFAULT_DISPLAY` is passed as `reinterpret_cast<void *>`:
  on ANGLE/iOS `EGLNativeDisplayType` is `int`, which C++ will not convert
  to the `void *` parameter of `eglGetPlatformDisplay`.
- `zzz-403-ios-texture-barrier.patch` — `gs_hw_backend.cpp`: pass-split
  fallback (`textureBarrierFallback`) at all 7 `TextureBarrier` sites.
- `zzz-404-ios-touch-pad.patch` — `ps2_pad.cpp`: touch injection API.
- `zzz-405-ios-shader-es.patch` — `gs_shader_program.h` + `gs_hw_backend.cpp`:
  GS shaders on ES 3.00 (`#version 430 core` -> `#version 300 es`, dual-source
  blending emulated in-shader: ANGLE/Metal does not advertise
  `GL_EXT_blend_func_extended`).
- `zzz-406-ios-touch-overlay.patch` — `gs_host_present.cpp`: raylib touch
  controls overlay (buttons + stick) feeding the injection API.
- `zzz-407-ios-arm64-intrinsics.patch` — ARM64 build fixes: x86 intrinsic
  headers → sse2neon under `USE_SSE2NEON` in `gs_frontend.cpp`,
  `gs_threaded_backend.cpp`, `gs_sw_backend.cpp`, `ps2_runtime.cpp`,
  `ps2_vu1_native.h` (same pattern as `ps2_memory.h`); direct `__rdtsc()`
  calls in the two GS files → `gsdiag::cycles()` (0 on ARM); iOS ARM
  detection forced on — `CMAKE_SYSTEM_PROCESSOR` is not arm64 for an
  iOS/Ninja configure, so without the override sse2neon is never fetched
  and `USE_SSE2NEON` is never defined for the device build.
- `zzz-409-ios-vu1-jit-system.patch` — `ps2_vu1_jit.inl`: the background VU1
  compiler's `runHidden()` calls `std::system()`, unavailable on iOS; on iOS
  it returns -1 instead. The JIT is opt-in via `GOW_VU1N_JIT` and never set
  by the iOS launcher, so the path is unreachable on-device.

## Open risks (in order)

1. Memory — no gameplay RSS exists; 2.5 GB cap is tighter than the Switch
   ~3 GB bound. Only an on-device test settles it.
2. raylib/SDL2 on iOS inside a Swift app (SDL window creation from UIKit,
   main-thread rules) — same shape as BlueWake/LM, but unverified for this
   runtime until the first CI build + device test.
3. ANGLE ES 3.0 retarget — the loader and shader changes are done (patches
   402/403/405), but only a device run proves the ES 3.00 shaders compile on
   ANGLE/Metal and the in-shader blend matches the dual-source result.
4. Performance on A13 — desktop 60 fps does not transfer; start at 1x and
   measure.
5. `GAME_DATA_TOKEN` is not set yet — the user must create it before the
   first full CI run (the data-free runtime check does not need it).
