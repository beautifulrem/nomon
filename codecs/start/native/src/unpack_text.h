#pragma once
// Corrects a predicted code section with what pack_text.h wrote.
#include "miss_model.h"
#include "sparse.h"

struct TextDecoder {
    MissModel model;
    BitDecoder bits;
};

class TextRestorer {
    TextDecoder& coder;
    BufR* st;

    uint32_t read_imm(ImmKind k) {
        switch (k) {
        case IMM_BRANCH: return (uint32_t)st[ST_IMM_BRANCH].svar();
        case IMM_ADRP: case IMM_ADR: return (uint32_t)st[ST_IMM_ADRP].svar();
        case IMM_LOW12: return (uint32_t)st[ST_IMM_LOW12].svar();
        default: return (uint32_t)st[ST_IMM_COND].svar();
        }
    }

    uint32_t read_xor() {
        const uint8_t mask = st[ST_TEXT_XOR_MASK].u8();
        uint32_t x = 0;
        for (int i = 0; i < 3; ++i)
            if ((mask >> i) & 1) x |= (uint32_t)st[ST_TEXT_XOR].u8() << (8 * i);
        return x;
    }

    void restore_run(uint8_t* out, size_t n, uint64_t pc) {
        uint32_t predicted[128];  // the last ones, which are already corrected in `out`
        auto neighbour = [&](size_t i) {
            const size_t code = st[ST_TEXT_SWAP].u8(), distance = code < 128 ? code + 1 : code - 127;
            if (code < 128 ? distance > i : distance >= n - i) die("neighbour outside the run");
            return code < 128 ? predicted[(i - distance) % 128] : rd32(out + (i + distance) * 4);
        };
        for (size_t i = 0; i < n; ++i) {
            const uint32_t was = rd32(out + i * 4);
            uint32_t is = was;
            if (coder.model.code_miss(coder.bits, was, i, n, 0)) {
                const ImmKind k = imm_kind(was);
                switch (coder.model.code_fix(coder.bits, was, FIX_IMM)) {
                case FIX_IMM: is = set_imm(was, k, get_imm(was, k) + read_imm(k)); break;
                case FIX_SWAP: is = neighbour(i); break;
                case FIX_XOR: is = was ^ read_xor(); break;
                case FIX_WORD: is = from_absolute(st[ST_TEXT_WORD].u32(), pc + i * 4); break;
                }
            }
            predicted[i % 128] = was;
            wr32(out + i * 4, is);
        }
    }

    void restore_new(uint8_t* out, size_t n, uint64_t pc, bool aligned) {
        if (n == 0) return;
        memcpy(out, st[ST_TEXT_EXTRA].slice(n), n);
        if (!aligned || n % 4 != 0) return;
        for (size_t i = 0; i < n; i += 4) wr32(out + i, from_absolute(rd32(out + i), pc + i));
    }

public:
    TextRestorer(TextDecoder& c, BufR* streams) : coder(c), st(streams) {}

    void restore(const Plan& plan, uint8_t* out, uint64_t addr) {
        coder.model.start_section();
        for (const Chunk& c : plan) {
            if (c.to % 4 == 0 && c.add % 4 == 0) restore_run(out + c.to, c.add / 4, addr + c.to);
            else add_sparse(out + c.to, c.add, st[ST_DATA_DIFF]);
            const size_t to = c.to + c.add;
            restore_new(out + to, c.extra, addr + to, to % 4 == 0);
        }
    }
};
