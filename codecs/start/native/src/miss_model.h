#pragma once
// Tells instruction by instruction how likely the prediction is wrong, from what the instruction is, where it stands
// in its run and how the last ones went.
#include "arm64.h"
#include "mixer.h"

// How a wrongly predicted instruction is corrected.
enum Fix : uint8_t {
    FIX_IMM,   // another number in the same instruction
    FIX_SWAP,  // equals the prediction for a neighbour
    FIX_XOR,   // same highest byte
    FIX_WORD   // stored whole
};

template <int N>
uint32_t steps_reached(uint32_t v, const uint32_t (&steps)[N]) {
    uint32_t n = 0;
    for (uint32_t s : steps) n += v >= s;
    return n;
}

class MissModel {
    static constexpr int INPUTS = 6;
    uint16_t cells[INPUTS][1024];
    int32_t weights[64][INPUTS];
    uint16_t fix_cells[3][512];
    uint32_t recent;        // the last misses, newest lowest
    uint32_t since;         // instructions since the last miss
    uint32_t since_before;  // the same as seen by the instruction that is being coded
    uint32_t density;       // moving average of misses
    uint32_t last_fix;

    // The stack and frame registers address other things than the rest.
    static uint32_t kind_of(uint32_t w) {
        const ImmKind k = imm_kind(w);
        return k == IMM_LOW12 && base_register(w) >= 29 ? 7 : k;
    }

public:
    MissModel() {
        for (auto& row : cells) std::fill(std::begin(row), std::end(row), 1024);
        for (auto& row : weights) std::fill(std::begin(row), std::end(row), 220);
        for (auto& row : fix_cells) std::fill(std::begin(row), std::end(row), 32768);
        std::fill(std::begin(fix_cells[0]), std::end(fix_cells[0]), 16384);
        start_section();
    }

    void start_section() {
        recent = density = last_fix = 0;
        since = since_before = 256;
    }

    // Codes whether instruction `i` of a run of `n` differs from the predicted `w`.
    template <class Coder>
    int code_miss(Coder& coder, uint32_t w, size_t i, size_t n, int miss) {
        const uint32_t kind = kind_of(w);
        const uint32_t gap = steps_reached(since, {1, 2, 3, 4, 8, 16, 64, 256});
        const uint32_t dense = steps_reached(density, {1, 64, 160, 320, 640, 1280, 2048});
        const uint32_t length = steps_reached((uint32_t)n, {9, 33, 129, 513, 2049, 8193, 32769});
        const uint32_t edge = steps_reached((uint32_t)std::min(i, n - 1 - i), {2, 8, 32});
        const uint32_t calm = gap == 0 ? 0 : gap <= 3 ? 1 : dense > 0 ? 2 : 3;
        uint16_t* cell[INPUTS] = {
            &cells[0][kind << 4 | gap],
            &cells[1][dense << 5 | edge << 3 | kind],
            &cells[2][(recent & 63) << 3 | kind],
            &cells[3][(w >> 24) << 2 | calm],
            &cells[4][kind << 6 | dense << 3 | (recent & 7)],
            &cells[5][length << 5 | edge << 3 | kind],
        };
        int32_t input[INPUTS];
        for (int k = 0; k < INPUTS; ++k) input[k] = LOGIT.logit(*cell[k]);
        auto& weight = weights[kind << 3 | (length <= 2) << 2 | (gap <= 3) << 1 | (dense > 0)];
        const uint32_t prob = mix(weight, input);
        const int bit = coder.code(miss, prob);
        learn_weights(weight, input, bit, prob, -2048);
        for (uint16_t* c : cell) learn(*c, bit, 6);

        recent = recent << 1 | (uint32_t)bit;
        density += (bit ? 64 : 0) - (density >> 6);
        since_before = since;
        since = bit ? 0 : std::min(since + 1, 512u);
        return bit;
    }

    template <class Coder>
    Fix code_fix(Coder& coder, uint32_t w, Fix fix) {
        const uint32_t kind = kind_of(w);
        const bool has_imm = kind != IMM_NONE;
        const uint32_t calm = since_before == 0 ? 0 : since_before <= 3 ? 1 : density >= 256 ? 2 : 3;
        const uint32_t ctx = kind << 4 | last_fix << 2 | calm;
        auto code = [&](int step, bool bit) {
            uint16_t& c = fix_cells[step][ctx];
            const int seen = coder.code(bit, (uint32_t)c >> 4);
            learn(c, seen, 4);
            return seen != 0;
        };
        // The first question is for the most frequent answer: a new number, or a small change if there is no number.
        const Fix first = has_imm ? FIX_IMM : FIX_XOR;
        if (!code(0, fix != first)) fix = first;
        else if (code(1, fix == FIX_SWAP)) fix = FIX_SWAP;
        else if (!has_imm) fix = FIX_WORD;
        else fix = code(2, fix == FIX_XOR) ? FIX_XOR : FIX_WORD;
        last_fix = has_imm ? fix : fix == FIX_XOR ? 0 : fix == FIX_SWAP ? 1 : 2;
        return fix;
    }
};
