// What the libraries need from their surroundings when they run out of memory or meet a mistake. Their own versions
// print a message first and would import the output functions of WASI for that.
#include <cstdlib>
#include <string>

void std::__libcpp_verbose_abort(const char*, ...) noexcept { __builtin_trap(); }

extern "C" {
void exit(int) { __builtin_trap(); }  // for Brotli
void __wasm_call_dtors() {}           // the linker calls it after nomon_run; the one of the C library closes files
}

void* operator new(size_t n) {
    void* p = malloc(n);
    if (!p) __builtin_trap();
    return p;
}
void operator delete(void* p) noexcept { free(p); }
void operator delete(void* p, size_t) noexcept { free(p); }
