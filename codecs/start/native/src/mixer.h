#pragma once
// Adaptive binary coding with mixed predictions, in integers only, so that every processor decides the same.
#include "bytes.h"

#include <algorithm>

// Between a probability of 12 bits and its logit in -2048..2048. Computed when the program starts, because the tables
// would make the unpacker larger.
struct LogitTable {
    int16_t to_logit[4096] = {};
    uint16_t to_prob[4097] = {};
    LogitTable() {
        constexpr int KNOTS[17] = {2048, 2549, 2994, 3349, 3608, 3785, 3902, 3976, 4022,
                                   4051, 4068, 4079, 4086, 4090, 4092, 4094, 4095};
        for (int d = 0; d <= 2048; ++d) {
            int k = d >> 7;
            int v = k >= 16 ? 4095 : KNOTS[k] + ((KNOTS[k + 1] - KNOTS[k]) * (d & 127) + 64) / 128;
            to_prob[2048 + d] = (uint16_t)v;
            to_prob[2048 - d] = (uint16_t)(4096 - v);
        }
        for (int p = 0, d = 0; p < 4096; ++p) {
            while (d < 4096 && to_prob[d] < p) d++;
            to_logit[p] = (int16_t)(d - 2048);
        }
    }
    // Takes a probability of 16 bits, as the model cells hold it.
    int32_t logit(uint16_t cell) const { return to_logit[cell >> 4]; }
    uint32_t prob(int32_t logit) const { return to_prob[2048 + std::clamp(logit, -2048, 2048)]; }
};
inline const LogitTable LOGIT;

// Moves a probability of 16 bits towards the bit that was seen.
inline void learn(uint16_t& cell, int bit, int shift) {
    int32_t v = (int32_t)cell + (((bit ? 65535 : 0) - (int32_t)cell) >> shift);
    cell = (uint16_t)std::clamp(v, 1, 65534);
}

template <int N>
uint32_t mix(const int32_t (&weight)[N], const int32_t (&input)[N]) {
    int64_t sum = 0;
    for (int i = 0; i < N; ++i) sum += (int64_t)weight[i] * input[i];
    return LOGIT.prob((int32_t)(sum >> 10));
}

template <int N>
void learn_weights(int32_t (&weight)[N], const int32_t (&input)[N], int bit, uint32_t prob, int32_t lowest) {
    int32_t miss = (bit ? 4096 : 0) - (int32_t)prob;
    for (int i = 0; i < N; ++i) {
        weight[i] = std::clamp(weight[i] + (int32_t)(((int64_t)miss * input[i]) >> 16), lowest, 16384);
    }
}

// Both coders have the same call, so that a model is written once: the encoder codes the given bit, the decoder
// ignores it and returns the one it read.
class RangeState {
protected:
    uint32_t low = 0, high = 0xFFFFFFFFu;
    uint32_t split(uint32_t prob) const {
        return low + (uint32_t)(((uint64_t)(high - low) * std::clamp(prob, 1u, 4095u)) >> 12);
    }
    void narrow(int bit, uint32_t mid) {
        if (bit) high = mid;
        else low = mid + 1;
    }
    bool settled() const { return ((low ^ high) >> 24) == 0; }
    void shift() {
        low <<= 8;
        high = (high << 8) | 0xFF;
    }
};

class BitEncoder : RangeState {
public:
    Bytes out;
    int code(int bit, uint32_t prob) {
        narrow(bit, split(prob));
        for (; settled(); shift()) out.push_back((uint8_t)(high >> 24));
        return bit;
    }
    void finish() {
        for (int i = 0; i < 4; ++i, low <<= 8) out.push_back((uint8_t)(low >> 24));
    }
};

class BitDecoder : RangeState {
    const uint8_t *p = nullptr, *end = nullptr;
    uint32_t value = 0;
    uint32_t next() { return p < end ? *p++ : 0; }

public:
    BitDecoder(const uint8_t* data, size_t n) : p(data), end(data + n) {
        for (int i = 0; i < 4; ++i) value = (value << 8) | next();
    }
    int code(int, uint32_t prob) {
        uint32_t mid = split(prob);
        int bit = value <= mid;
        for (narrow(bit, mid); settled(); shift()) value = (value << 8) | next();
        return bit;
    }
};

// Predicts a byte stream from its last 0 to 3 bytes and from the last place where the same 3 or 4 bytes stood.
class ByteModel {
    static constexpr uint32_t BITS2 = 18, BITS3 = 19, BITS_MATCH = 18;
    std::vector<uint16_t> order0, order1, order2, order3;
    std::vector<int32_t> last_seen;
    Bytes history;
    int32_t weight[256][5];
    uint32_t last4 = 0;  // newest byte lowest
    int32_t match_pos = -1, match_len = 0;

    static uint32_t hash(uint32_t x) {
        x ^= x >> 16; x *= 0x7feb352du;
        x ^= x >> 15; x *= 0x846ca68bu;
        return x ^ (x >> 16);
    }
    uint32_t match_slot() const { return hash(last4) & ((1u << BITS_MATCH) - 1); }

    int32_t match_logit(uint32_t node, int k) const {
        if (match_pos < 0) return 0;
        uint32_t expected = history[(size_t)match_pos] | 0x100u;
        if (expected >> (k + 1) != node) return 0;
        int32_t trust = std::min(match_len * 220, 1400);
        return (expected >> k) & 1 ? trust : -trust;
    }

    void append(uint8_t b) {
        if (match_pos >= 0 && history[(size_t)match_pos] == b) {
            match_pos++;
            match_len = std::min(match_len + 1, 32);
        } else {
            match_pos = -1;
            match_len = 0;
        }
        uint32_t slot = match_slot();
        int32_t here = (int32_t)history.size();
        history.push_back(b);
        last4 = (last4 << 8) | b;
        if (match_len == 0) find_match();
        last_seen[slot] = here;
    }

    void find_match() {
        int32_t at = last_seen[match_slot()];
        if (at < 4) return;
        const uint8_t* h = history.data() + at;
        if (h[-1] != (last4 & 0xFF) || h[-2] != ((last4 >> 8) & 0xFF) || h[-3] != ((last4 >> 16) & 0xFF)) return;
        match_pos = at;
        match_len = h[-4] == last4 >> 24 ? 4 : 3;
    }

public:
    explicit ByteModel(size_t expected_size)
        : order0(256, 32768), order1(65536, 32768), order2(1u << BITS2, 32768), order3(1u << BITS3, 32768),
          last_seen(1u << BITS_MATCH, -1) {
        history.reserve(expected_size);
        for (auto& w : weight) w[0] = 64, w[1] = 256, w[2] = 320, w[3] = 256, w[4] = 320;
    }

    template <class Coder>
    uint8_t code(Coder& coder, uint8_t b) {
        const uint32_t b1 = last4 & 0xFF, b2 = (last4 >> 8) & 0xFF, b3 = (last4 >> 16) & 0xFF;
        uint32_t node = 1;
        for (int k = 7; k >= 0; --k) {
            const uint32_t ctx1 = (b1 << 8) | node;
            uint16_t& c0 = order0[node];
            uint16_t& c1 = order1[ctx1];
            uint16_t& c2 = order2[hash((b2 << 16) | ctx1) & ((1u << BITS2) - 1)];
            uint16_t& c3 = order3[hash((b3 << 24) ^ (b2 << 16) ^ ctx1) & ((1u << BITS3) - 1)];
            const int32_t input[5] = {LOGIT.logit(c0), LOGIT.logit(c1), LOGIT.logit(c2), LOGIT.logit(c3),
                                      match_logit(node, k)};
            uint32_t prob = mix(weight[node], input);
            int bit = coder.code((b >> k) & 1, prob);
            learn_weights(weight[node], input, bit, prob, -4096);
            learn(c0, bit, 5);
            learn(c1, bit, 4);
            learn(c2, bit, 4);
            learn(c3, bit, 3);
            node = (node << 1) | (uint32_t)bit;
        }
        append((uint8_t)node);
        return (uint8_t)node;
    }
};
