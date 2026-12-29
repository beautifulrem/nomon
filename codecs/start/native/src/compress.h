#pragma once
// Compresses each stream with every method that suits it and keeps the smallest result. A long stream gets one
// setting of one method.
#include "mixer.h"
#include "streams.h"

#include <brotli/encode.h>
#include <lzma.h>

class Compressor {
    const Bytes& raw;
    Method method = STORED;
    Bytes best;  // empty while nothing is smaller than the raw bytes

    // A result must be smaller than this to be of use. Coders stop where they would exceed it.
    size_t limit() const { return method == STORED ? raw.size() : best.size(); }

    void keep(Method m, Bytes&& b, size_t size) {
        b.resize(size);
        b.shrink_to_fit();
        best = std::move(b);
        method = m;
    }

    // Settings of LZMA: how many bits of the last byte and of the position choose a context, and the distance of the
    // bytes that are subtracted from each other first, if any.
    struct Setting {
        uint32_t lc, lp, pb, delta;
    };
    static constexpr int SETTINGS = 5;
    static constexpr Setting FOR_BYTES[SETTINGS] = {{0, 0, 0, 0}, {1, 0, 0, 0}, {2, 0, 0, 0}, {3, 0, 0, 0}, {3, 0, 2, 0}};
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

    void brotli() {
        int window = 24;
        while (window > 16 && ((size_t)1 << (window - 1)) > raw.size()) window--;
        Bytes out(limit());
        size_t size = out.size() - 1;
        if (BrotliEncoderCompress(BROTLI_MAX_QUALITY, window, BROTLI_MODE_GENERIC, raw.size(), raw.data(), &size,
                                  out.data()))
            keep(BROTLI, std::move(out), size);
    }

    void mixed() {
        BitEncoder coder;
        ByteModel model(raw.size());
        for (uint8_t b : raw) model.code(coder, b);
        coder.finish();
        if (coder.out.size() < limit()) keep(MIXED, std::move(coder.out), coder.out.size());
    }

    // The setting that does best on pieces from all over a long stream.
    static const Setting& best_setting(const Bytes& stream, const Setting* settings) {
        constexpr size_t PIECES = 16, PIECE = 1 << 16;
        Bytes pieces;
        for (size_t i = 0; i < PIECES; ++i) {
            const uint8_t* at = stream.data() + (stream.size() - PIECE) / (PIECES - 1) * i;
            pieces.insert(pieces.end(), at, at + PIECE);
        }
        Compressor sample(pieces);
        int best = 0;
        for (int i = 0; i < SETTINGS; ++i) {
            const size_t before = sample.limit();
            sample.lzma(settings[i]);
            if (sample.limit() < before) best = i;
        }
        return settings[best];
    }

    explicit Compressor(const Bytes& stream) : raw(stream) {}

public:
    // `words` are streams of whole instructions.
    Compressor(const Bytes& stream, bool words) : raw(stream) {
        // Up to this size every method is tried on the whole stream. Beyond it that costs too much for what it gains.
        // On the study pairs Brotli took as long as eight runs of LZMA and was the best on 3 of the 57 streams above
        // 1 MiB, and the one setting of LZMA that a sample chooses lost 0.03% of all patch bytes
        // (research/wasm-cost/native).
        constexpr size_t LONG = 2 << 20;
        const Setting* settings = words ? FOR_WORDS : FOR_BYTES;
        if (raw.empty()) return;
        if (raw.size() > LONG) {
            lzma(best_setting(raw, settings));
        } else {
            for (int i = 0; i < SETTINGS; ++i) lzma(settings[i]);
            brotli();
            mixed();
        }
    }

    void write(BufW& out) const { write_blob(raw.size(), method, method == STORED ? raw : best, out); }
};
