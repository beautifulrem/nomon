#pragma once
// Finds the old bytes that new bytes came from. The walk over the new bytes, with its extension of matches in both
// directions as long as more than half of the bytes agree, is that of bsdiff (Colin Percival, BSD-2-Clause); instead
// of a suffix array it asks an index of hashed keys.
#include "plan.h"

#include <algorithm>
#include <cstdlib>

inline uint64_t hash64(uint64_t x) {
    x ^= x >> 33; x *= 0xff51afd7ed558ccd;
    x ^= x >> 33; x *= 0xc4ceb9fe1a85ec53;
    return x ^ (x >> 33);
}

inline size_t common_prefix(const uint8_t* a, const uint8_t* b, size_t n) {
    size_t i = 0;
    while (i + 8 <= n && rd64(a + i) == rd64(b + i)) i += 8;
    while (i < n && a[i] == b[i]) i++;
    return i;
}

struct Match {
    size_t len = 0, pos = 0;
};

// Where the equal bytes end for old places that were compared with the new bytes before. One step further the search
// meets the same old places again, one byte later, and their ends are still the same. So a long comparison is made
// once: without this, an old file that holds a block twice costs the square of its length.
class Reaches {
    static constexpr size_t KEPT = 128;  // the longest chain of a large file, for each of the 4 steps between its keys
    int64_t diagonals[KEPT] = {};
    size_t ends[KEPT] = {};
    size_t found = 0, newest = 0;

public:
    static constexpr size_t LONG = 64;  // shorter comparisons cost less than looking them up

    // The end, in the new bytes, for an old place that is `diagonal` bytes ahead of the new one. An end that is
    // not behind the new place is out of date, and the caller sets it.
    size_t& end(int64_t diagonal) {
        // The search asks for the same places in the same order as one step before: the next one is behind the last.
        for (size_t i = 1; i <= KEPT; ++i) {
            const size_t at = (found + i) % KEPT;
            if (diagonals[at] == diagonal) return ends[found = at];
        }
        found = newest = (newest + 1) % KEPT;
        diagonals[found] = diagonal;
        return ends[found] = 0;
    }
};

// Places of all keys in the old bytes. Matches start and end at multiples of `unit`.
class Index {
    static constexpr size_t LARGE = 16 << 20;
    static constexpr uint32_t MIN_BITS = 10, MAX_BITS = 24;
    size_t step = 1;
    int longest_chain = 0;
    uint32_t mask = 0;
    std::vector<int32_t> head, next;

    uint32_t slot(const uint8_t* p) const {
        uint64_t h = 0;
        if (key == 24) h = hash64(rd64(p + 16));
        if (key >= 16) h = hash64(rd64(p + 8) ^ h);
        if (key == 12) h = hash64(rd32(p + 8));
        return (uint32_t)hash64(rd64(p) ^ h) & mask;
    }

public:
    const uint8_t* old;
    size_t size, unit, key;

    // `key` is 8, 12, 16 or 24 bytes long. Chains of 0 leave their length to the size.
    Index(const uint8_t* data, size_t n, size_t unit_size, size_t key_size, int chain = 0)
        : old(data), size(n), unit(unit_size), key(key_size) {
        if (n < key) return;
        step = unit == 1 && n > LARGE ? 4 : unit;
        longest_chain = chain ? chain : n > LARGE ? 32 : 64;
        const size_t places = (n - key) / step + 1;
        uint32_t bits = MIN_BITS;
        while (((size_t)1 << bits) < places && bits < MAX_BITS) bits++;
        mask = (1u << bits) - 1;
        head.assign((size_t)1 << bits, -1);
        next.resize(places);
        for (size_t i = 0; i < places; ++i) {
            int32_t& first = head[slot(old + i * step)];
            next[i] = first;
            first = (int32_t)i;
        }
    }

    bool empty() const { return head.empty(); }

    // The longest match for the bytes at `at`; a place near `expected` counts as a little longer. `reaches` belongs
    // to one walk over `now`, in which `at` never goes back.
    Match find(const uint8_t* now, size_t n, size_t at, int64_t expected, Reaches& reaches) const {
        Match best;
        if (at + key > n) return best;
        const uint8_t* want = now + at;
        int64_t best_score = INT64_MIN, best_distance = INT64_MAX;
        int left = longest_chain;
        for (int32_t i = head[slot(want)]; i >= 0 && left > 0; i = next[(size_t)i], --left) {
            const size_t pos = (size_t)i * step;
            if (rd64(old + pos) != rd64(want)) continue;
            const size_t most = std::min(size - pos, n - at);
            size_t len = common_prefix(old + pos, want, std::min(most, Reaches::LONG));
            if (len == Reaches::LONG) {
                size_t& end = reaches.end((int64_t)pos - (int64_t)at);
                if (end <= at) end = at + len + common_prefix(old + pos + len, want + len, most - len);
                len = end - at;
            }
            if (len < key) continue;
            len -= len % unit;
            const int64_t distance = std::abs((int64_t)pos - expected);
            const int64_t score = (int64_t)len + (distance <= 256 ? 16 : distance <= 4096 ? 8 : 0);
            if (score < best_score || (score == best_score && distance >= best_distance)) continue;
            best = {len, pos};
            best_score = score;
            best_distance = distance;
            if (len >= std::max<size_t>(64, key * 4) && distance <= 4096) break;
        }
        return best;
    }
};

class Matcher {
    const Index& index;
    const uint8_t* now;
    const size_t unit, usable;
    int64_t shift;             // old position minus new one, as the current chunk has it
    size_t done = 0, from = 0;  // start of the current chunk in the new and in the old bytes
    Plan plan;
    Reaches reaches;

    bool same(size_t old_at, size_t now_at) const {
        const uint8_t *a = index.old + old_at, *b = now + now_at;
        return unit == 1 ? *a == *b : unit == 4 ? rd32(a) == rd32(b) : memcmp(a, b, unit) == 0;
    }
    bool same_shifted(size_t at) const {
        const int64_t old_at = (int64_t)at + shift;
        return old_at >= 0 && (uint64_t)old_at + unit <= index.size && same((size_t)old_at, at);
    }

    // Longest stretch of at most `limit` bytes that has the greatest surplus of equal units.
    template <class Same>
    size_t stretch(size_t limit, Same same_at) const {
        int64_t surplus = 0, best = 0;
        size_t len = 0;
        for (size_t i = unit; i <= limit; i += unit) {
            surplus += same_at(i) ? (int64_t)unit : -(int64_t)unit;
            if (surplus > best) best = surplus, len = i;
        }
        return len;
    }

    // Both chunks claim `overlap` bytes that end at `now_end` for the first one. Returns how many it should keep.
    size_t split(size_t overlap, size_t first_old, size_t second_old, size_t start) const {
        int64_t lead = 0, best = 0;
        size_t keep = 0;
        for (size_t i = 0; i < overlap; i += unit) {
            lead += (same(first_old + i, start + i) ? (int64_t)unit : 0) - (same(second_old + i, start + i) ? (int64_t)unit : 0);
            if (lead > best) best = lead, keep = i + unit;
        }
        return keep;
    }

    // Ends the current chunk before `scan`, where the match leads to other old bytes.
    void close(size_t scan, const Match& match) {
        size_t forward = stretch(std::min(scan - done, index.size - from),
                                 [&](size_t i) { return same(from + i - unit, done + i - unit); });
        size_t back = scan == usable ? 0 : stretch(std::min(scan - done, match.pos),
                                                   [&](size_t i) { return same(match.pos - i, scan - i); });
        if (done + forward > scan - back) {
            const size_t overlap = done + forward - (scan - back), start = scan - back;
            const size_t keep = split(overlap, from + forward - overlap, match.pos - back, start);
            forward -= overlap - keep;
            back -= keep;
        }
        plan.push_back({done, from, forward, scan - back - (done + forward)});
        done = scan - back;
        from = match.pos - back;
        shift = (int64_t)match.pos - (int64_t)scan;
    }

public:
    Matcher(const Index& i, const uint8_t* data, size_t n, int64_t first_shift)
        : index(i), now(data), unit(i.unit), usable(n / i.unit * i.unit), shift(first_shift) {}

    // A new chunk starts where a match is `margin` bytes better than going on with the current one.
    Plan run(size_t n, size_t margin) {
        if (index.empty() || usable < index.key) return {{0, 0, 0, n}};
        Match match;
        for (size_t scan = 0; scan < usable;) {
            // Bytes that the current chunk gets right. It drops below zero at times; the comparisons below then
            // rely on unsigned numbers that wrap around, which works alike with 32 and with 64 bits.
            size_t right = 0;
            for (size_t seen = scan += match.len; scan < usable; scan += unit) {
                match = index.find(now, usable, scan, (int64_t)scan + shift, reaches);
                for (; seen < scan + match.len; seen += unit)
                    if (same_shifted(seen)) right += unit;
                if ((match.len == right && match.len != 0) || match.len > right + margin) break;
                if (same_shifted(scan)) right -= unit;
            }
            if (match.len != right || scan == usable) close(scan, match);
        }
        plan.back().extra += n - usable;
        return std::move(plan);
    }
};

inline Plan match(const Index& index, const uint8_t* now, size_t n, int64_t shift = 0, size_t margin = 0) {
    if (n == 0) return {};
    return Matcher(index, now, n, shift).run(n, margin ? margin : std::max<size_t>(8, 2 * index.unit));
}

// Joins chunks that continue each other. Up to `bridge` new bytes between two of them are copied and corrected
// instead, because one long chunk costs less than two.
inline Plan join(const Plan& plan, size_t bridge = 0) {
    Plan out;
    for (const Chunk& c : plan) {
        if (c.add == 0 && c.extra == 0) continue;
        Chunk* last = out.empty() ? nullptr : &out.back();
        if (last && c.add == 0) {
            last->extra += c.extra;
        } else if (last && last->add > 0 && last->extra <= bridge && last->from + last->add + last->extra == c.from) {
            last->add += last->extra + c.add;
            last->extra = c.extra;
        } else {
            out.push_back(c);
        }
    }
    return out;
}

inline Plan make_plan(const Bytes& old, const Bytes& now, size_t unit = 1, size_t key = 8) {
    return join(match(Index(old.data(), old.size(), unit, key), now.data(), now.size()));
}

inline void write_plan(const Plan& plan, size_t unit, BufW* st, PlanId id) {
    auto put = [&](size_t add, size_t extra, int64_t seek) {
        st[id].uvar(add / unit);
        st[id + 1].uvar(extra / unit);
        st[id + 2].svar(seek / (int64_t)unit);
    };
    int64_t at = 0;
    if (!plan.empty() && plan[0].add > 0 && plan[0].from != 0) {
        at = (int64_t)plan[0].from;
        put(0, 0, at);
    }
    for (size_t i = 0; i < plan.size(); ++i) {
        const int64_t end = at + (int64_t)plan[i].add;
        at = i + 1 < plan.size() ? (int64_t)plan[i + 1].from : end;
        put(plan[i].add, plan[i].extra, at - end);
    }
}
