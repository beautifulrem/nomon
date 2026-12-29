#pragma once
// Under -fno-exceptions, redirect HDiffPatch error throws to an immediate deterministic Wasm/native trap.
#include <stdexcept>
#define throw __builtin_trap(), (void)
