// GodOfWar-Bridging-Header.h — the one C entry point the Swift launcher
// calls. The signature is exactly as in
// engine/runtime/PS2Recomp/ps2xRuntime/src/lib/ps2_ios_runtime.cpp
// (patch zzz-401): the boot ELF path inside the Documents disc folder.
// ps2_ios_run does NOT return on a normal run: the game loop ends the
// process with _Exit when the game quits.
#ifndef GOD_OF_WAR_BRIDGING_HEADER_H
#define GOD_OF_WAR_BRIDGING_HEADER_H

int ps2_ios_run(const char *elfPath);

#endif
