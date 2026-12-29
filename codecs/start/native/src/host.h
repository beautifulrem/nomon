#pragma once
// The two inputs and the output of a codec, as docs/engine.md, section 2, defines them.
// A Wasm host answers these calls; in the native program src/native.cpp does.
#include <cstdint>

#ifdef __wasm__
#define NOMON_IMPORT(name) __attribute__((import_module("nomon"), import_name(name)))
#define NOMON_EXPORT(name) __attribute__((export_name(name)))
#else
#define NOMON_IMPORT(name)
#define NOMON_EXPORT(name)
#endif

extern "C" {
NOMON_IMPORT("input_len") int64_t nomon_input_len(int32_t input);
NOMON_IMPORT("read") int32_t nomon_read(int32_t input, int64_t offset, void* to, int32_t len);
NOMON_IMPORT("write") void nomon_write(const void* from, int32_t len);
NOMON_EXPORT("nomon_run") int32_t nomon_run();
}
