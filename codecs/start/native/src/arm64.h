#pragma once
// ARM64 instructions that hold an address, and what they become when their targets move.
#include "addr_map.h"
#include "plan.h"

// The numbers select contexts in the coded streams.
enum ImmKind : uint8_t {
    IMM_BRANCH,  // B, BL
    IMM_ADRP,    // page of an address
    IMM_LOW12,   // ADD, loads and stores: the rest of that address
    IMM_COND,    // B.cond, CBZ, CBNZ, LDR of a literal
    IMM_TEST,    // TBZ, TBNZ
    IMM_ADR,
    IMM_NONE
};

struct ImmField {
    uint32_t mask;
    int at, bits;
};
constexpr ImmField IMM_FIELDS[IMM_NONE] = {{0x03FFFFFF, 0, 26}, {0x60FFFFE0, 5, 21}, {0x003FFC00, 10, 12},
                                           {0x00FFFFE0, 5, 19}, {0x0007FFE0, 5, 14}, {0x60FFFFE0, 5, 21}};

inline bool is_low12_add(uint32_t w) { return (w & 0xFFC00000) == 0x91000000; }
inline bool is_low12_access(uint32_t w) { return (w & 0x3B000000) == 0x39000000; }
inline bool is_literal_load(uint32_t w) { return (w & 0x3B000000) == 0x18000000; }
inline bool is_call(uint32_t w) { return (w & 0xFC000000) == 0x94000000; }
inline bool is_jump_to_register(uint32_t w) {  // RET, BR
    return (w & 0xFFFFFC1F) == 0xD65F0000 || (w & 0xFFFFFC1F) == 0xD61F0000;
}

inline ImmKind imm_kind(uint32_t w) {
    if ((w & 0x7C000000) == 0x14000000) return IMM_BRANCH;
    if ((w & 0x9F000000) == 0x90000000) return IMM_ADRP;
    if (is_low12_add(w) || is_low12_access(w)) return IMM_LOW12;
    if ((w & 0xFF000010) == 0x54000000 || (w & 0x7E000000) == 0x34000000 || is_literal_load(w)) return IMM_COND;
    if ((w & 0x7E000000) == 0x36000000) return IMM_TEST;
    if ((w & 0x9F000000) == 0x10000000) return IMM_ADR;
    return IMM_NONE;
}

// ADR and ADRP keep the lowest two bits of their number apart from the others.
inline bool is_split(ImmKind k) { return k == IMM_ADRP || k == IMM_ADR; }

inline uint32_t get_imm(uint32_t w, ImmKind k) {
    const ImmField f = IMM_FIELDS[k];
    if (is_split(k)) return ((w >> 5) & 0x7FFFF) << 2 | ((w >> 29) & 3);
    return (w & f.mask) >> f.at;
}

// Takes the number modulo the width of the field.
inline uint32_t set_imm(uint32_t w, ImmKind k, uint32_t v) {
    const ImmField f = IMM_FIELDS[k];
    const uint32_t placed = is_split(k) ? (v & 3) << 29 | ((v >> 2) & 0x7FFFF) << 5 : v << f.at;
    return (w & ~f.mask) | (placed & f.mask);
}

inline int64_t sign_extend(uint64_t v, int bits) { return (int64_t)(v << (64 - bits)) >> (64 - bits); }
inline int64_t signed_imm(uint32_t w, ImmKind k) { return sign_extend(get_imm(w, k), IMM_FIELDS[k].bits); }

// Calls of one function look alike once their target counts from address 0 and not from the call.
inline uint32_t add_pc(uint32_t w, uint64_t pc, int sign) {
    const ImmKind k = imm_kind(w);
    if (k != IMM_BRANCH && k != IMM_ADRP) return w;
    const uint32_t base = (uint32_t)(pc >> (k == IMM_BRANCH ? 2 : 12));
    return set_imm(w, k, sign > 0 ? get_imm(w, k) + base : get_imm(w, k) - base);
}
inline uint32_t to_absolute(uint32_t w, uint64_t pc) { return add_pc(w, pc, 1); }
inline uint32_t from_absolute(uint32_t w, uint64_t pc) { return add_pc(w, pc, -1); }

inline uint32_t base_register(uint32_t w) { return (w >> 5) & 31; }

// Loads and stores count in units of the size they move.
inline int low12_shift(uint32_t w) {
    if (is_low12_add(w)) return 0;
    const bool vector = (w >> 26) & 1;
    const int size = (int)(w >> 30);
    return vector && size == 0 && ((w >> 23) & 1) ? 4 : size;
}

// Registers that an instruction overwrites, as a set of bits, so far as it matters for addresses built in two steps.
inline uint32_t overwritten(uint32_t w) {
    const uint32_t rd = 1u << (w & 31);
    if (is_call(w)) return 0xFF;
    if (is_jump_to_register(w)) return ~0u;
    const bool vector = (w >> 26) & 1;
    if (is_literal_load(w)) return vector ? 0 : rd;
    if (is_low12_access(w)) {
        const uint32_t size = w >> 30, op = (w >> 22) & 3;
        return !vector && op != 0 && !(size == 3 && op == 2) ? rd : 0;
    }
    const uint32_t group = (w >> 25) & 15;
    return group == 5 || group == 8 || group == 9 || group == 13 ? rd : 0;  // data processing
}

inline uint32_t overwritten_by_pair_load(uint32_t w) {
    const bool pair_load = (w & 0x3E400000) == 0x28400000;
    return pair_load ? 1u << (w & 31) | 1u << ((w >> 10) & 31) : 0;
}

// Pages that ADRP put into registers. Register 31 is no address register here.
struct Pages {
    uint32_t known = 0;
    uint64_t page[32];
    bool has(uint32_t r) const { return (known >> r) & 1; }
    void set(uint32_t r, uint64_t p) {
        page[r] = p;
        known |= (1u << r) & 0x7FFFFFFF;
    }
    void forget(uint32_t set) { known &= ~set; }
};

// Offset in the page that the instructions after an ADRP add to its register, 0 if none is found.
inline uint32_t page_offset(const uint8_t* code, size_t i, size_t n) {
    const uint32_t reg = rd32(code + i * 4) & 31;
    for (size_t j = i + 1; j < std::min(n, i + 129); ++j) {
        const uint32_t w = rd32(code + j * 4);
        const ImmKind k = imm_kind(w);
        if (k == IMM_LOW12 && base_register(w) == reg) return get_imm(w, k) << low12_shift(w);
        if (k == IMM_ADRP && (w & 31) == reg) return 0;
        if (is_jump_to_register(w) || (is_call(w) && reg <= 7)) return 0;
    }
    return 0;
}

// Moves the instructions of one copied run.
class CodeMover {
    const AddrMap& moved;
    Pages pages;

    // Targets that count from the instruction, in units of 4 bytes.
    uint32_t branch(uint32_t w, ImmKind k, uint64_t old_pc, uint64_t new_pc) const {
        uint64_t target;
        if (!moved.lookup(old_pc + (uint64_t)(signed_imm(w, k) * 4), target)) return w;
        const int64_t way = (int64_t)(target - new_pc), reach = 1LL << (IMM_FIELDS[k].bits + 1);
        return (way & 3) == 0 && way >= -reach && way < reach ? set_imm(w, k, (uint32_t)(way >> 2)) : w;
    }

    uint32_t adr(uint32_t w, uint64_t old_pc, uint64_t new_pc) const {
        uint64_t target;
        if (!moved.lookup(old_pc + (uint64_t)signed_imm(w, IMM_ADR), target)) return w;
        const int64_t way = (int64_t)(target - new_pc);
        return way >= -(1 << 20) && way < 1 << 20 ? set_imm(w, IMM_ADR, (uint32_t)way) : w;
    }

    uint32_t adrp(uint32_t w, uint64_t old_pc, uint64_t new_pc, uint32_t offset) {
        const uint32_t reg = w & 31;
        const uint64_t page = (old_pc & ~0xFFFULL) + (uint64_t)(signed_imm(w, IMM_ADRP) * 4096);
        pages.forget(1u << reg);
        uint64_t target;
        if (!moved.lookup(page + offset, target)) return w;
        const int64_t way = (int64_t)((target & ~0xFFFULL) - (new_pc & ~0xFFFULL)) >> 12;
        if (way < -(1 << 20) || way >= 1 << 20) return w;
        pages.set(reg, page);
        return set_imm(w, IMM_ADRP, (uint32_t)way);
    }

    uint32_t low12(uint32_t w) const {
        const uint32_t reg = base_register(w);
        const int shift = low12_shift(w);
        uint64_t target;
        if (!pages.has(reg) || !moved.lookup(pages.page[reg] + (get_imm(w, IMM_LOW12) << shift), target)) return w;
        const uint32_t offset = (uint32_t)target & 0xFFF;
        return offset % (1u << shift) == 0 ? set_imm(w, IMM_LOW12, offset >> shift) : w;
    }

public:
    explicit CodeMover(const AddrMap& map) : moved(map) {}

    void run(const uint8_t* old, size_t n, uint64_t old_pc, uint8_t* out, uint64_t new_pc) {
        for (size_t i = 0; i < n; ++i, old_pc += 4, new_pc += 4) {
            const uint32_t w = rd32(old + i * 4);
            uint32_t now = w;
            switch (const ImmKind k = imm_kind(w)) {
            case IMM_BRANCH: case IMM_COND: case IMM_TEST: now = branch(w, k, old_pc, new_pc); break;
            case IMM_ADR: now = adr(w, old_pc, new_pc); break;
            case IMM_LOW12: now = low12(w); break;
            case IMM_ADRP: wr32(out + i * 4, adrp(w, old_pc, new_pc, page_offset(old, i, n))); continue;
            case IMM_NONE: break;
            }
            pages.forget(overwritten(w) | overwritten_by_pair_load(w));
            wr32(out + i * 4, now);
        }
    }
};

inline void move_text(const Bytes& old, uint64_t old_addr, uint8_t* out, uint64_t new_addr, const Plan& plan,
                      const AddrMap& moved) {
    for (const Chunk& c : plan) {
        const size_t skip = (0 - c.to) & 3;
        if (c.add < skip + 4) continue;
        CodeMover(moved).run(old.data() + c.from + skip, (c.add - skip) / 4, old_addr + c.from + skip,
                             out + c.to + skip, new_addr + c.to + skip);
    }
}
