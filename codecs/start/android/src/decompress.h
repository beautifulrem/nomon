#ifndef NOMON_ANDROID_DECOMPRESS_H
#define NOMON_ANDROID_DECOMPRESS_H
// Decodes streams written by src/compress.h (integers only).
#include "mixer.h"
#include "streams.h"

#include <lzma.h>

inline void decode_lzma(const uint8_t* data, size_t size, Bytes& out) {
    uint64_t limit = 1 << 30;
    size_t in = 0, done = 0;
    const lzma_ret r = lzma_stream_buffer_decode(&limit, 0, nullptr, data, &in, size, out.data(), &done, out.size());
    if (r != LZMA_OK || done != out.size()) die("broken LZMA stream");
}

inline void decode_mixed(const uint8_t* data, size_t size, Bytes& out) {
    BitDecoder coder(data, size);
    ByteModel model(out.size());
    for (uint8_t& b : out) b = model.code(coder, 0);
}

inline Bytes read_stream(BufR& in) {
    Bytes out(in.size());
    if (out.empty()) return out;
    const uint8_t method = in.u8();
    const size_t size = in.size();
    const uint8_t* data = in.slice(size);
    switch (method) {
    case STORED:
        if (size != out.size()) die("wrong size of a stored stream");
        memcpy(out.data(), data, size);
        break;
    case LZMA: decode_lzma(data, size, out); break;
    case MIXED: decode_mixed(data, size, out); break;
    default: die("unknown method");
    }
    return out;
}

#endif
