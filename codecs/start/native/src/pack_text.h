#pragma once
// Writes down which instructions of a code section differ from their prediction, and how.
#include "miss_model.h"
#include "sparse.h"

struct TextCoder {
    MissModel model;
    BitEncoder bits;
};

class TextResidual {
    TextCoder& coder;
    BufW* st;
    const uint8_t *guess, *now;  // of the current run
    size_t count;                // its instructions

    // Distance to the nearest predicted instruction that equals `w`, 0 if there is none.
    int nearest(size_t i, uint32_t w) const {
        for (size_t d = 1; d <= 128; ++d) {
            if (i >= d && rd32(guess + (i - d) * 4) == w) return -(int)d;
            if (i + d < count && rd32(guess + (i + d) * 4) == w) return (int)d;
        }
        return 0;
    }

    void write_imm(ImmKind k, uint32_t was, uint32_t is) {
        constexpr StreamId STREAM[IMM_NONE] = {ST_IMM_BRANCH, ST_IMM_ADRP, ST_IMM_LOW12, ST_IMM_COND, ST_IMM_COND, ST_IMM_ADRP};
        st[STREAM[k]].svar(sign_extend(get_imm(is, k) - get_imm(was, k), IMM_FIELDS[k].bits));
    }

    void write_xor(uint32_t x) {
        uint8_t mask = 0;
        for (int i = 0; i < 3; ++i) {
            const uint8_t b = (uint8_t)(x >> (8 * i));
            if (b == 0) continue;
            mask |= (uint8_t)(1 << i);
            st[ST_TEXT_XOR].u8(b);
        }
        st[ST_TEXT_XOR_MASK].u8(mask);
    }

    void write_fix(size_t i, uint32_t was, uint32_t is, uint64_t pc) {
        const ImmKind k = imm_kind(was);
        const bool same_code = k != IMM_NONE && ((was ^ is) & ~IMM_FIELDS[k].mask) == 0;
        const int distance = same_code ? 0 : nearest(i, is);
        const Fix fix = same_code ? FIX_IMM : distance ? FIX_SWAP : (was ^ is) >> 24 == 0 ? FIX_XOR : FIX_WORD;
        coder.model.code_fix(coder.bits, was, fix);
        switch (fix) {
        case FIX_IMM: return write_imm(k, was, is);
        case FIX_SWAP: return st[ST_TEXT_SWAP].u8((uint8_t)(distance < 0 ? -distance - 1 : distance + 127));
        case FIX_XOR: return write_xor(was ^ is);
        case FIX_WORD: return st[ST_TEXT_WORD].u32(to_absolute(is, pc));
        }
    }

    void write_run(uint64_t pc) {
        for (size_t i = 0; i < count; ++i) {
            const uint32_t was = rd32(guess + i * 4), is = rd32(now + i * 4);
            if (coder.model.code_miss(coder.bits, was, i, count, was != is)) write_fix(i, was, is, pc + i * 4);
        }
    }

    void write_new(const uint8_t* d, size_t n, uint64_t pc, bool aligned) {
        BufW& out = st[ST_TEXT_EXTRA];
        if (!aligned || n % 4 != 0) return out.bytes(d, n);
        for (size_t i = 0; i < n; i += 4) out.u32(to_absolute(rd32(d + i), pc + i));
    }

public:
    TextResidual(TextCoder& c, BufW* streams) : coder(c), st(streams) {}

    // Uses up the guess.
    void write(const Plan& plan, const Bytes& real, Bytes& predicted, uint64_t addr) {
        coder.model.start_section();
        for (const Chunk& c : plan) {
            guess = predicted.data() + c.to;
            now = real.data() + c.to;
            count = c.add / 4;
            if (c.to % 4 == 0 && c.add % 4 == 0) {
                write_run(addr + c.to);
            } else {
                subtract(now, predicted.data() + c.to, c.add);
                write_sparse(guess, c.add, st[ST_DATA_DIFF]);
            }
            const size_t to = c.to + c.add;
            write_new(real.data() + to, c.extra, addr + to, to % 4 == 0);
        }
    }
};
