#pragma once
// Maps an old address to the new one: every copied range moves by a constant.
#include "sort.h"

#include <cstdint>

struct AddrMap {
    struct Moved {
        uint64_t begin, end;  // old addresses
        int64_t delta;
    };

    void add(uint64_t begin, uint64_t len, int64_t delta) { push(fine, begin, len, delta); }
    // Whole sections. They answer only where no copied range is near.
    void add_section(uint64_t begin, uint64_t len, int64_t delta) { push(coarse, begin, len, delta); }

    void finish() {
        untangle(fine);
        untangle(coarse);
    }

    bool lookup(uint64_t old, uint64_t& now) const {
        size_t i = after(fine, old);
        const Moved* prev = i > 0 ? &fine[i - 1] : nullptr;
        const Moved* next = i < fine.size() ? &fine[i] : nullptr;
        uint64_t back = !prev ? UINT64_MAX : (old < prev->end ? 0 : old - prev->end);
        uint64_t ahead = next ? next->begin - old : UINT64_MAX;
        if (std::min(back, ahead) <= NEAR) {
            now = old + (uint64_t)(back <= ahead ? prev : next)->delta;
            return true;
        }
        i = after(coarse, old);
        if (i == 0 || old > coarse[i - 1].end) return false;
        now = old + (uint64_t)coarse[i - 1].delta;
        return true;
    }

private:
    static constexpr uint64_t NEAR = 4096;
    std::vector<Moved> fine, coarse;

    static void push(std::vector<Moved>& v, uint64_t begin, uint64_t len, int64_t delta) {
        if (len) v.push_back({begin, begin + len, delta});
    }

    // Index of the first range that begins behind the address.
    static size_t after(const std::vector<Moved>& v, uint64_t old) {
        auto it = std::upper_bound(v.begin(), v.end(), old, [](uint64_t a, const Moved& m) { return a < m.begin; });
        return (size_t)(it - v.begin());
    }

    // Sorts, merges neighbours and cuts overlaps, so that each address has one answer. Of equal ranges with different
    // deltas, which occur, the first one wins.
    static void untangle(std::vector<Moved>& v) {
        merge_sort(v, [](const Moved& a, const Moved& b) {
            return a.begin != b.begin ? a.begin < b.begin : a.end > b.end;
        });
        size_t n = 0;
        for (Moved m : v) {
            if (n > 0) {
                Moved& last = v[n - 1];
                if (m.end <= last.end) continue;
                m.begin = std::max(m.begin, last.end);
                if (m.begin == last.end && m.delta == last.delta) {
                    last.end = m.end;
                    continue;
                }
            }
            v[n++] = m;
        }
        v.resize(n);
        v.shrink_to_fit();
    }
};
