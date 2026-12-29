#pragma once
// Copy plans: the new bytes are pieces of the old ones, slightly changed, with new pieces between them.
#include "streams.h"

struct Chunk {
    size_t to, from, add, extra;  // `add` bytes copied and corrected, then `extra` new ones
};
using Plan = std::vector<Chunk>;

// The three streams that hold a plan start at one of these.
enum PlanId { PLAN_TEXT = ST_TEXT_ADD, PLAN_DATA = ST_DATA_ADD, PLAN_SYM = ST_SYM_ADD };

inline Plan read_plan(BufR* st, PlanId id, size_t new_size, size_t unit) {
    Plan plan;
    size_t to = 0;
    int64_t from = 0;
    while (to < new_size) {
        // All three count units. Each is checked before it is used, so that no product and no sum can overflow.
        const size_t left = (new_size - to) / unit, add = st[id].size(), extra = st[id + 1].size();
        const int64_t seek = st[id + 2].svar();
        if (add > left || extra > left - add) die("plan leaves its section");
        if (seek < -INT32_MAX || seek > INT32_MAX) die("plan leaves the old bytes");
        plan.push_back({to, (size_t)from, add * unit, extra * unit});
        to += (add + extra) * unit;
        from += ((int64_t)add + seek) * (int64_t)unit;
        if (from < 0 || from > INT32_MAX) die("plan leaves the old bytes");
    }
    return plan;
}

inline void copy_planned(const Bytes& old, const Plan& plan, uint8_t* out) {
    for (const Chunk& c : plan) {
        if (c.add == 0) continue;
        if (c.from > old.size() || c.add > old.size() - c.from) die("plan leaves the old bytes");
        memcpy(out + c.to, old.data() + c.from, c.add);
    }
}

// Tables of fixed records are planned in whole records if both sides consist of them.
inline size_t common_unit(uint64_t old_size, uint64_t new_size, size_t record) {
    return old_size % record == 0 && new_size % record == 0 ? record : 1;
}
