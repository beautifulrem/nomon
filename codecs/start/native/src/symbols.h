#pragma once
// Residual of a symbol table. Names, values and sizes are corrected as numbers: their differences are small.
#include "sparse.h"

constexpr size_t SYMBOL = 24;  // size of a record: name 4, kind and section 4, value 8, size 8

inline bool whole_symbols(const Chunk& c) { return c.to % SYMBOL == 0 && c.add % SYMBOL == 0; }

// Uses up the guess.
inline void write_symbols(const Plan& plan, const Bytes& now, Bytes& guess, BufW& diff, BufW& extra) {
    for (const Chunk& c : plan) {
        if (whole_symbols(c)) {
            for (size_t i = c.to; i < c.to + c.add; i += SYMBOL) {
                wr32(&guess[i], zigzag32(rd32(&now[i]) - rd32(&guess[i])));
                subtract(&now[i + 4], &guess[i + 4], 4);
                for (size_t k : {i + 8, i + 16}) wr64(&guess[k], zigzag((int64_t)(rd64(&now[k]) - rd64(&guess[k]))));
            }
        } else {
            subtract(&now[c.to], &guess[c.to], c.add);
        }
        write_sparse(guess.data() + c.to, c.add, diff);
        extra.bytes(now.data() + c.to + c.add, c.extra);
    }
}

inline void apply_symbols(const Plan& plan, uint8_t* out, BufR& diff, BufR& extra) {
    Bytes d;
    for (const Chunk& c : plan) {
        if (whole_symbols(c)) {
            d.assign(c.add, 0);
            add_sparse(d.data(), c.add, diff);
            for (size_t i = 0; i < c.add; i += SYMBOL) {
                uint8_t* o = out + c.to + i;
                wr32(o, rd32(o) + unzigzag32(rd32(&d[i])));
                for (size_t k = 4; k < 8; ++k) o[k] = (uint8_t)(o[k] + d[i + k]);
                for (size_t k : {8, 16}) wr64(o + k, rd64(o + k) + (uint64_t)unzigzag(rd64(&d[i + k])));
            }
        } else {
            add_sparse(out + c.to, c.add, diff);
        }
        if (c.extra) memcpy(out + c.to + c.add, extra.slice(c.extra), c.extra);
    }
}
