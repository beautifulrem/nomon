#ifndef NOMON_ANDROID_COMPRESS_H
#define NOMON_ANDROID_COMPRESS_H
// Pure-integer stream compression: LZMA2 (with byte, 16-bit halfword, or 32-bit word alignment) and our range mixer.
#include "mixer.h"
#include "streams.h"

#include <algorithm>
#include <lzma.h>

enum StreamAlign : uint8_t { ALIGN_BYTE = 0, ALIGN_HALF = 1, ALIGN_WORD = 2 };

inline StreamAlign stream_align(int id) {
    if (id == ST_TEXT_WORD || id == ST_TEXT_EXTRA || id == ST_DEX_ID_DIFF || id == ST_DEX_ID_EXTRA) return ALIGN_WORD;
    if (id == ST_DEX_CODE_DIFF || id == ST_DEX_CODE_EXTRA) return ALIGN_HALF;
    return ALIGN_BYTE;
}

class Compressor {
    const Bytes& raw;
    Method method = STORED;
    Bytes best;

    size_t limit() const { return method == STORED ? raw.size() : best.size(); }

    void keep(Method m, Bytes&& b, size_t size) {
        b.resize(size);
        b.shrink_to_fit();
        best = std::move(b);
        method = m;
    }

    struct Setting {
        uint32_t lc, lp, pb, delta;
    };
    static constexpr int SETTINGS = 5;
    static constexpr Setting FOR_BYTES[SETTINGS] = {{0, 0, 0, 0}, {1, 0, 0, 0}, {2, 0, 0, 0}, {3, 0, 0, 0}, {3, 0, 2, 0}};
    static constexpr Setting FOR_HALFS[SETTINGS] = {{0, 1, 1, 0}, {1, 1, 1, 0}, {2, 1, 1, 0}, {3, 0, 1, 0}, {0, 1, 1, 2}};
    static constexpr Setting FOR_WORDS[SETTINGS] = {{0, 2, 2, 0}, {1, 2, 2, 0}, {2, 2, 2, 0}, {3, 0, 2, 0}, {0, 2, 2, 4}};

    void lzma(const Setting& s) {
        lzma_options_lzma options;
        if (lzma_lzma_preset(&options, 9 | LZMA_PRESET_EXTREME)) die("LZMA preset");
        options.lc = s.lc;
        options.lp = s.lp;
        options.pb = s.pb;
        options.dict_size = (uint32_t)std::clamp<size_t>(raw.size(), 1 << 16, 1 << 26);
        lzma_options_delta distance = {};
        distance.type = LZMA_DELTA_TYPE_BYTE;
        distance.dist = s.delta;
        lzma_filter filters[] = {
            {LZMA_FILTER_DELTA, &distance}, {LZMA_FILTER_LZMA2, &options}, {LZMA_VLI_UNKNOWN, nullptr}};
        Bytes out(limit());
        size_t size = 0;
        const lzma_ret r = lzma_stream_buffer_encode(filters + (s.delta ? 0 : 1), LZMA_CHECK_NONE, nullptr, raw.data(),
                                                     raw.size(), out.data(), &size, out.size() - 1);
        if (r == LZMA_OK) keep(LZMA, std::move(out), size);
        else if (r != LZMA_BUF_ERROR) die("LZMA encoder");
    }

    void mixed() {
        BitEncoder coder;
        ByteModel model(raw.size());
        for (uint8_t b : raw) model.code(coder, b);
        coder.finish();
        if (coder.out.size() < limit()) keep(MIXED, std::move(coder.out), coder.out.size());
    }

    static const Setting& best_setting(const Bytes& stream, const Setting* settings) {
        constexpr size_t PIECES = 16, PIECE = 1 << 16;
        Bytes pieces;
        pieces.reserve(PIECES * PIECE);
        for (size_t i = 0; i < PIECES; ++i) {
            const uint8_t* at = stream.data() + (stream.size() - PIECE) / (PIECES - 1) * i;
            pieces.insert(pieces.end(), at, at + PIECE);
        }
        Compressor sample(pieces);
        int best_idx = 0;
        for (int i = 0; i < SETTINGS; ++i) {
            const size_t before = sample.limit();
            sample.lzma(settings[i]);
            if (sample.limit() < before) best_idx = i;
        }
        return settings[best_idx];
    }

    explicit Compressor(const Bytes& stream) : raw(stream) {}

public:
    Compressor(const Bytes& stream, StreamAlign align) : raw(stream) {
        constexpr size_t LONG = 2 << 20;
        const Setting* settings = align == ALIGN_WORD ? FOR_WORDS : align == ALIGN_HALF ? FOR_HALFS : FOR_BYTES;
        if (raw.empty()) return;
        if (raw.size() > LONG) {
            lzma(best_setting(raw, settings));
        } else {
            for (int i = 0; i < SETTINGS; ++i) lzma(settings[i]);
            mixed();
        }
    }

    void write(BufW& out) const { write_blob(raw.size(), method, method == STORED ? raw : best, out); }
};

#endif
