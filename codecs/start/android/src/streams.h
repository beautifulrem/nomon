#ifndef NOMON_ANDROID_STREAMS_H
#define NOMON_ANDROID_STREAMS_H
// Streams of an Android start-line patch: base tree/ELF/ZIP streams plus DEX table, bytecode and data streams.
#include "bytes.h"

enum StreamId {
    ST_META,
    ST_TEXT_ADD, ST_TEXT_NEW, ST_TEXT_SEEK,
    ST_TEXT_MISS,
    ST_IMM_BRANCH, ST_IMM_ADRP, ST_IMM_LOW12, ST_IMM_COND,
    ST_TEXT_SWAP, ST_TEXT_XOR_MASK, ST_TEXT_XOR, ST_TEXT_WORD, ST_TEXT_EXTRA,
    ST_DATA_ADD, ST_DATA_NEW, ST_DATA_SEEK, ST_DATA_DIFF, ST_DATA_EXTRA,
    ST_SYM_ADD, ST_SYM_NEW, ST_SYM_SEEK, ST_SYM_DIFF, ST_SYM_EXTRA,
    ST_ZIP, ST_FILES,
    ST_DEX_META,
    ST_DEX_ADD, ST_DEX_NEW, ST_DEX_SEEK,
    ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA,
    ST_DEX_CODE_DIFF, ST_DEX_CODE_EXTRA,
    ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA,
    STREAMS
};

enum Method : uint8_t { STORED = 0, LZMA = 1, MIXED = 2 };

constexpr uint8_t PATCH = 0;

inline void write_blob(size_t raw_size, Method method, const Bytes& data, BufW& out) {
    out.uvar(raw_size);
    if (raw_size == 0) return;
    out.u8(method);
    out.uvar(data.size());
    out.bytes(data.data(), data.size());
}

enum FileOp : uint8_t { OP_SAME = 0, OP_NEW = 1, OP_PLAIN = 2, OP_ZIP = 3, OP_ELF = 4, OP_DEX = 5 };

#endif
