#pragma once
// A patch is one byte and a fixed row of streams, each compressed on its own. Values of one kind stand together.
#include "bytes.h"

enum StreamId {
    ST_META,
    ST_TEXT_ADD, ST_TEXT_NEW, ST_TEXT_SEEK,  // copy plans of program code
    ST_TEXT_MISS,                            // which instructions differ from the prediction, already coded
    ST_IMM_BRANCH, ST_IMM_ADRP, ST_IMM_LOW12, ST_IMM_COND,
    ST_TEXT_SWAP, ST_TEXT_XOR_MASK, ST_TEXT_XOR, ST_TEXT_WORD, ST_TEXT_EXTRA,
    ST_DATA_ADD, ST_DATA_NEW, ST_DATA_SEEK, ST_DATA_DIFF, ST_DATA_EXTRA,
    ST_SYM_ADD, ST_SYM_NEW, ST_SYM_SEEK, ST_SYM_DIFF, ST_SYM_EXTRA,
    ST_ZIP, ST_FILES,
    STREAMS
};

enum Method : uint8_t { STORED, LZMA, BROTLI, MIXED };

// The first byte of a patch. No tree starts with it, because a path is never empty: a patch that starts with
// anything else is the new tree itself, which the packer writes when its streams would be longer than that.
constexpr uint8_t PATCH = 0;

inline void write_blob(size_t raw_size, Method method, const Bytes& data, BufW& out) {
    out.uvar(raw_size);
    if (raw_size == 0) return;
    out.u8(method);
    out.uvar(data.size());
    out.bytes(data.data(), data.size());
}

enum FileOp : uint8_t { OP_SAME, OP_NEW, OP_PLAIN, OP_ZIP, OP_ELF };
