# God of War — iOS launcher

Minimal Swift (UIKit) launcher for the native God of War 1 (PS2) iOS port.
One menu screen: title, disc status, two settings, Play. The launcher does
not draw the game or its touch controls — those come from the C++ runtime
(patch `zzz-406`); Play just calls `ps2_ios_run(elfPath)` and the runtime
takes over the screen. Quitting the game ends the process, so there is no
return to this menu.

- Bundle ID: `io.github.gow-native.ios` (no personal identifiers anywhere)
- Display name: `God of War`
- Deployment target: iOS 16.0, iPhone only, landscape only, full screen
- Project: `GodOfWar.xcodeproj`, single scheme `GodOfWar`

## What the launcher does

- Looks for the disc at `Documents/disc-usa/SCUS_973.99` (the prepared disc
  folder, same layout as the pipeline produces: the folder is the CD root and
  keeps the original ELF name). If present it shows "Disc ready" and enables
  Play; if missing it shows "Copy the disc-usa folder into this app's
  Documents using the Files app" and keeps Play disabled. The check runs
  again every time the menu appears, so a folder copied in while the app is
  in the background is picked up.
- Settings (persisted in UserDefaults, applied with `setenv` before launch):
  - Internal scale, 1x / 2x, default 1x → `PS2X_GS_HW_SCALE` (`"1"`/`"2"`).
    The runtime only sets this variable when it is not already set, so the
    launcher's value wins. 1x is the default to stay inside the 2.5 GB
    memory cap on a 4 GB phone.
  - DMC-style controls, default on → `TOBIICHI_DMC5_CONTROLS` (`"1"`/`"0"`).
- Play calls `ps2_ios_run(elfPath)` on the main thread (declared in
  `GodOfWar/GodOfWar-Bridging-Header.h`; the signature matches
  `engine/runtime/PS2Recomp/ps2xRuntime/src/lib/ps2_ios_runtime.cpp`,
  patch `zzz-401`). It blocks; if it ever returns, the boot failed and the
  menu shows the error and re-enables Play.

File sharing is on (`UIFileSharingEnabled` + `LSSupportsOpeningDocumentsInPlace`)
so the disc folder is copied in with the Files app. No camera, microphone,
location, photo, network or background-mode usage.

## Build contract (CI pipeline)

### 1. Build the CMake iOS static libraries first

The iOS CMake configure (see `docs/ios.md`) builds, for `iphoneos` arm64:

- `libps2EntryRunner.a` (the `ps2EntryRunner` static-library target, patch
  `zzz-400`; it contains `ps2_ios_run`)
- `libps2_runtime.a`, `libps2_iop.a`, `libmpeg2.a`
- `libraylib.a` (raylib `PLATFORM=Desktop_SDL`, SDL2)
- `libSDL2.a` (prebuilt SDL2 prefix, release-2.32.10)

and the ANGLE XCFrameworks (`libEGL.xcframework` +
`libGLESv2.xcframework`, jeremyfa/build-angle release `angle-5b05c5b`,
`ios_deployment_target 16.0`).

### 2. Run xcodebuild

```sh
xcodebuild -project ios/Launcher/GodOfWar.xcodeproj \
  -scheme GodOfWar -configuration Release -sdk iphoneos \
  CODE_SIGNING_ALLOWED=NO \
  GOW_LIB_DIRS="<dir holding the .a files>" \
  ANGLE_DIR="<dir holding the .xcframeworks>"
```

`GOW_LIB_DIRS` is a space-separated list of directories and may hold more
than one (e.g. one dir per CMake output location). Example:

```sh
GOW_LIB_DIRS="/Users/runner/work/build-ios/ps2xRuntime /Users/runner/work/build-ios/_deps/raylib-build /Users/runner/work/sdl2-ios/lib"
ANGLE_DIR="/Users/runner/work/angle-ios"
```

### 3. The two settings the pipeline passes

| Setting | What it is | Default in the project |
|---|---|---|
| `GOW_LIB_DIRS` | Space-separated directories holding `libps2EntryRunner.a`, `libps2_runtime.a`, `libps2_iop.a`, `libmpeg2.a`, `libraylib.a`, `libSDL2.a` | `$(SRCROOT)/ThirdParty/libs` |
| `ANGLE_DIR` | Directory holding `libEGL.xcframework` + `libGLESv2.xcframework` | `$(SRCROOT)/ThirdParty/angle` |

The pipeline passes **only these two** — it does NOT pass
`LIBRARY_SEARCH_PATHS` or `FRAMEWORK_SEARCH_PATHS` directly. The project
derives them so the pipeline's values are honoured without clobbering the
project's own paths:

- `LIBRARY_SEARCH_PATHS = $(inherited) $(GOW_LIB_DIRS)`
- `FRAMEWORK_SEARCH_PATHS = $(inherited) $(ANGLE_DIR)`

Alternatively, populate `ThirdParty/libs/` and `ThirdParty/angle/` in this
folder before building and the defaults apply with no extra settings.

### 4. How the project links (all set in the project, nothing else to pass)

- Static libraries by name in `OTHER_LDFLAGS`, resolved through
  `LIBRARY_SEARCH_PATHS`: `-lps2EntryRunner -lps2_runtime -lps2_iop
  -lmpeg2 -lraylib -lSDL2 -lc++` (link order matters: the runner first,
  then its dependencies). `CLANG_CXX_LIBRARY = libc++` is also set.
- ANGLE XCFrameworks are referenced as `$(ANGLE_DIR)/libEGL.xcframework`
  and `$(ANGLE_DIR)/libGLESv2.xcframework`: linked in the Frameworks phase
  AND embedded in the Embed Frameworks phase (`@executable_path/Frameworks`
  is in `LD_RUNPATH_SEARCH_PATHS`).
- System frameworks linked: Metal, QuartzCore, UIKit, Foundation, CoreAudio,
  AudioToolbox, AVFoundation, CoreGraphics, CoreMotion, GameController.
- Entitlements: `GodOfWar/GodOfWar.entitlements`
  (`com.apple.developer.kernel.increased-memory-limit` and
  `com.apple.developer.kernel.extended-virtual-addressing`, both true).
  Free Apple IDs drop them on install; the game still runs.
- Bridging header: `SWIFT_OBJC_BRIDGING_HEADER =
  $(SRCROOT)/GodOfWar/GodOfWar-Bridging-Header.h`.

### 5. What is NOT in the IPA

The 8 GB game data. It is never in the app bundle. After installing the IPA
the user copies the `disc-usa` folder into the app's Documents (Files app /
Finder file sharing) and the launcher finds `SCUS_973.99` there.

## Notes / known risks (first real compile is the macOS CI run)

This project was written on a Linux VM with no Xcode or iOS SDK, so it has
not been compiled. The first `xcodebuild` run is the real check. Things to
watch there:

- `libmpeg2.a` is in `OTHER_LDFLAGS` although the brief listed five static
  libraries: `ps2_runtime` links it `PUBLIC`
  (`engine/runtime/PS2Recomp/ps2xRuntime/CMakeLists.txt:638`), while the
  `ffmpeg` target is an empty `INTERFACE` library when
  `PS2X_ENABLE_FFMPEG` is off (the default), so no FFmpeg archives are
  needed. If the iOS CMake build does not emit a separate `libmpeg2.a`,
  drop `-lmpeg2` from `OTHER_LDFLAGS`.
- If the link reports undefined symbols from a vendored archive the
  pipeline did not copy (e.g. a lib the CMake build folds in elsewhere),
  add that archive to the `GOW_LIB_DIRS` folder rather than editing this
  project — the `-l` names are the only link inputs.
- SDL2 on iOS inside a UIKit app (SDL window creation from UIKit,
  main-thread rules) is unverified for this runtime until the first device
  test — see "Open risks" in `docs/ios.md`. The launcher itself creates
  its `UIWindow` in the normal UIKit way and calls the runtime on the
  main thread; anything SDL needs beyond that belongs to the runtime.
- If objects are dropped from a static archive at link time (e.g. runtime
  registration that nothing references directly), the fallback is
  `-Wl,-force_load,$(GOW_LIB_DIRS)/libps2EntryRunner.a` in `OTHER_LDFLAGS`;
  it is deliberately not the default, because the desktop build links the
  same archives the plain way.
