#pragma once
// Residuals: what a prediction left to correct. Most of it is zero, so runs of zeros are only counted.
#include "plan.h"

inline void write_sparse(const uint8_t* d, size_t n, BufW& out) {
    for (size_t pos = 0; pos < n;) {
        const size_t start = pos;
        while (pos < n && d[pos] == 0) pos++;
        out.uvar(pos - start);
        if (pos == n) return;
        // Fewer than four zeros do not end a run of literal bytes.
        size_t end = pos;
        for (size_t i = pos; i < n && i - end < 4; ++i)
            if (d[i] != 0) end = i + 1;
        out.uvar(end - pos);
        out.bytes(d + pos, end - pos);
        pos = end;
    }
}

inline void add_sparse(uint8_t* out, size_t n, BufR& in) {
    for (size_t pos = 0; pos < n;) {
        const size_t zeros = in.size();
        if (zeros > n - pos) die("residual too long");
        pos += zeros;
        if (pos == n) return;
        const size_t len = in.size();
        if (len > n - pos) die("residual too long");
        const uint8_t* d = in.slice(len);
        for (size_t i = 0; i < len; ++i) out[pos + i] = (uint8_t)(out[pos + i] + d[i]);
        pos += len;
    }
}

// Turns a guess into the difference to the real bytes.
inline void subtract(const uint8_t* now, uint8_t* guess, size_t n) {
    for (size_t i = 0; i < n; ++i) guess[i] = (uint8_t)(now[i] - guess[i]);
}

// Uses up the guess.
inline void write_residual(const Plan& plan, const Bytes& now, Bytes& guess, BufW& diff, BufW& extra) {
    for (const Chunk& c : plan) {
        subtract(now.data() + c.to, guess.data() + c.to, c.add);
        write_sparse(guess.data() + c.to, c.add, diff);
        extra.bytes(now.data() + c.to + c.add, c.extra);
    }
}

inline void apply_residual(const Plan& plan, uint8_t* out, BufR& diff, BufR& extra) {
    for (const Chunk& c : plan) {
        add_sparse(out + c.to, c.add, diff);
        if (c.extra) memcpy(out + c.to + c.add, extra.slice(c.extra), c.extra);
    }
}
