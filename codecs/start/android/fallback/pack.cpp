// Dated 01-09 fallback packer for Android: HDiffPatch 5.1.3 + liblzma (XZ Utils 5.8.5) compiled to pure-integer Wasm.
#include "bytes.h"
#include "tree.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <new>
#include <lzma.h>
#include "libHDiffPatch/HDiff/diff.h"

// Prevent HDiffPatch diagnostic print helpers from pulling in wasi-libc stdio (fd_write / fd_close / fd_seek).
extern "C" {
#undef stderr
#undef stdout
FILE* const stderr = nullptr;
FILE* const stdout = nullptr;
int printf(const char*, ...) { return 0; }
int fprintf(FILE*, const char*, ...) { return 0; }
int puts(const char*) { return 0; }
int fputs(const char*, FILE*) { return 0; }
int fputc(int c, FILE*) { return c; }
size_t fwrite(const void*, size_t size, size_t nmemb, FILE*) { return size ? nmemb : 0; }
int fflush(FILE*) { return 0; }
}

const std::nothrow_t std::nothrow{};
void* operator new(size_t n, const std::nothrow_t&) noexcept { return malloc(n); }
void* operator new[](size_t n) {
    void* p = malloc(n);
    if (!p) __builtin_trap();
    return p;
}
void operator delete[](void* p) noexcept { free(p); }
void operator delete[](void* p, size_t) noexcept { free(p); }

int32_t nomon_run() {
    const uint64_t old_len = (uint64_t)nomon_input_len(0), new_len = (uint64_t)nomon_input_len(1);
    if (old_len > (uint64_t)INT32_MAX || new_len > (uint64_t)INT32_MAX) die("input exceeds 32-bit guest range");
    const Bytes old_bytes = load({0, 0, old_len}), new_bytes = load({1, 0, new_len});

    Bytes raw_diff;
    create_diff(new_bytes.data(), new_bytes.data() + new_bytes.size(),
                old_bytes.data(), old_bytes.data() + old_bytes.size(), raw_diff);

    lzma_options_lzma opt;
    if (lzma_lzma_preset(&opt, 9 | LZMA_PRESET_EXTREME)) die("LZMA preset");
    opt.dict_size = (uint32_t)std::clamp<size_t>(raw_diff.size(), 1 << 16, 1 << 26);
    lzma_filter filters[] = {{LZMA_FILTER_LZMA2, &opt}, {LZMA_VLI_UNKNOWN, nullptr}};

    BufW hdr;
    hdr.u8(0);  // PATCH marker (no valid tree starts with 0x00)
    hdr.uvar(new_bytes.size());
    hdr.uvar(raw_diff.size());

    if (hdr.d.size() < new_bytes.size()) {
        Bytes comp(new_bytes.size() - hdr.d.size());
        size_t comp_size = 0;
        if (!raw_diff.empty()) {
            const lzma_ret r = lzma_stream_buffer_encode(filters, LZMA_CHECK_NONE, nullptr, raw_diff.data(),
                                                         raw_diff.size(), comp.data(), &comp_size, comp.size());
            if (r == LZMA_OK) {
                write_out(hdr.d);
                write_out(comp.data(), comp_size);
                return 0;
            }
            if (r != LZMA_BUF_ERROR) die("LZMA encode error");
        } else {
            write_out(hdr.d);
            return 0;
        }
    }
    write_out(new_bytes);
    return 0;
}
