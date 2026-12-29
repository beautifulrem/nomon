#pragma once
#include "common.h"
#include <unordered_map>
#include <string_view>

struct ElfSec {
    std::string name;
    uint32_t index = 0;
    uint32_t type = 0;
    uint64_t flags = 0;
    uint64_t addr = 0;
    uint64_t offset = 0;
    uint64_t size = 0;
    uint64_t entsize = 0;
    bool has_file_data() const { return type != 8 && size > 0; } // SHT_NOBITS == 8
    bool is_alloc() const { return (flags & 2) != 0; }           // SHF_ALLOC == 2
    bool is_exec() const { return (flags & 4) != 0; }            // SHF_EXECINSTR == 4
};

static inline bool range_ok(uint64_t off, uint64_t sz, size_t n) {
    return off <= n && sz <= n - off;
}

static inline bool parse_elf64_arm64(const uint8_t* d, size_t n, std::vector<ElfSec>& secs) {
    if (n < 64) return false;
    if (d[0] != 0x7F || d[1] != 'E' || d[2] != 'L' || d[3] != 'F') return false;
    if (d[4] != 2 || d[5] != 1) return false; // ELF64 little-endian
    if (rd16(d + 18) != 183) return false;    // EM_AARCH64
    uint64_t shoff = rd64(d + 40);
    uint16_t shent = rd16(d + 58);
    uint16_t shnum = rd16(d + 60);
    uint16_t shstrndx = rd16(d + 62);
    if (shnum == 0 || shent < 64 || shstrndx >= shnum) return false;
    if (!range_ok(shoff, (uint64_t)shnum * shent, n)) return false;
    uint64_t str_off = rd64(d + shoff + (uint64_t)shstrndx * shent + 24);
    uint64_t str_sz = rd64(d + shoff + (uint64_t)shstrndx * shent + 32);
    if (!range_ok(str_off, str_sz, n)) return false;

    secs.clear();
    secs.reserve(shnum);
    for (uint16_t i = 0; i < shnum; ++i) {
        size_t o = (size_t)(shoff + (uint64_t)i * shent);
        ElfSec s;
        s.index = i;
        uint32_t nm = rd32(d + o);
        s.type = rd32(d + o + 4);
        s.flags = rd64(d + o + 8);
        s.addr = rd64(d + o + 16);
        s.offset = rd64(d + o + 24);
        s.size = rd64(d + o + 32);
        s.entsize = rd64(d + o + 56);
        if (nm < str_sz) {
            const char* p = (const char*)(d + str_off + nm);
            size_t maxl = (size_t)(str_sz - nm);
            size_t l = 0;
            while (l < maxl && p[l] != 0) l++;
            s.name.assign(p, l);
        }
        if (s.has_file_data() && !range_ok(s.offset, s.size, n)) return false;
        secs.push_back(std::move(s));
    }
    // Check that file-backed sections don't overlap
    std::vector<size_t> order;
    for (size_t i = 0; i < secs.size(); ++i)
        if (secs[i].has_file_data()) order.push_back(i);
    std::sort(order.begin(), order.end(), [&](size_t a, size_t b) {
        return secs[a].offset < secs[b].offset;
    });
    uint64_t prev_end = 0;
    for (size_t idx : order) {
        if (secs[idx].offset < prev_end) return false;
        prev_end = secs[idx].offset + secs[idx].size;
    }
    return true;
}

static inline std::vector<uint8_t> elf_extract_gaps(const uint8_t* d, size_t n, const std::vector<ElfSec>& secs) {
    std::vector<std::pair<uint64_t, uint64_t>> ranges;
    for (const auto& s : secs)
        if (s.has_file_data()) ranges.push_back({s.offset, s.offset + s.size});
    std::sort(ranges.begin(), ranges.end());
    std::vector<uint8_t> gaps;
    uint64_t cur = 0;
    for (auto [s, e] : ranges) {
        if (s > cur) gaps.insert(gaps.end(), d + cur, d + s);
        cur = e;
    }
    if (cur < n) gaps.insert(gaps.end(), d + cur, d + n);
    return gaps;
}

// Piecewise-linear address map (sorted non-overlapping old ranges -> delta)
struct AddrMap {
    struct Range {
        uint64_t old_s, old_e;
        int64_t delta;
    };
    std::vector<Range> fine;
    std::vector<Range> coarse; // section-level fallback

    void add_fine(uint64_t os, uint64_t len, int64_t delta) {
        if (len == 0) return;
        fine.push_back({os, os + len, delta});
    }
    void add_coarse(uint64_t os, uint64_t len, int64_t delta) {
        if (len == 0) return;
        coarse.push_back({os, os + len, delta});
    }
    void finalize() {
        auto clean = [](std::vector<Range>& v) {
            if (v.empty()) return;
            std::sort(v.begin(), v.end(), [](const Range& a, const Range& b) {
                if (a.old_s != b.old_s) return a.old_s < b.old_s;
                return (a.old_e - a.old_s) > (b.old_e - b.old_s);
            });
            std::vector<Range> out;
            out.reserve(v.size());
            for (const auto& r : v) {
                if (out.empty()) { out.push_back(r); continue; }
                auto& bk = out.back();
                if (r.old_s == bk.old_e && r.delta == bk.delta) {
                    bk.old_e = r.old_e;
                } else if (r.old_s >= bk.old_e) {
                    out.push_back(r);
                } else if (r.old_e > bk.old_e) {
                    // Trim overlap
                    Range nr = r;
                    nr.old_s = bk.old_e;
                    if (nr.old_s == bk.old_e && nr.delta == bk.delta) bk.old_e = nr.old_e;
                    else out.push_back(nr);
                }
            }
            v.swap(out);
        };
        clean(fine);
        clean(coarse);
    }

    bool lookup(uint64_t old_v, uint64_t& new_v) const {
        if (!fine.empty()) {
            auto it = std::upper_bound(fine.begin(), fine.end(), old_v,
                [](uint64_t val, const Range& r) { return val < r.old_s; });
            if (it != fine.begin()) {
                auto prev = it - 1;
                if (old_v < prev->old_e) {
                    new_v = (uint64_t)((int64_t)old_v + prev->delta);
                    return true;
                }
                // Check end-of-range or small gap within 4096 bytes
                uint64_t dist_prev = old_v - prev->old_e;
                uint64_t dist_next = (it != fine.end()) ? (it->old_s - old_v) : UINT64_MAX;
                if (dist_prev <= dist_next && dist_prev <= 4096) {
                    new_v = (uint64_t)((int64_t)old_v + prev->delta);
                    return true;
                }
                if (dist_next < dist_prev && dist_next <= 4096) {
                    new_v = (uint64_t)((int64_t)old_v + it->delta);
                    return true;
                }
            } else if (it != fine.end() && it->old_s - old_v <= 4096) {
                new_v = (uint64_t)((int64_t)old_v + it->delta);
                return true;
            }
        }
        if (!coarse.empty()) {
            auto it = std::upper_bound(coarse.begin(), coarse.end(), old_v,
                [](uint64_t val, const Range& r) { return val < r.old_s; });
            if (it != coarse.begin()) {
                auto prev = it - 1;
                if (old_v <= prev->old_e) {
                    new_v = (uint64_t)((int64_t)old_v + prev->delta);
                    return true;
                }
            }
        }
        return false;
    }
};

// Decode .relr.dyn into sorted list of virtual addresses
static inline std::vector<uint64_t> decode_relr(const uint8_t* d, size_t n) {
    std::vector<uint64_t> out;
    uint64_t where = 0;
    for (size_t p = 0; p + 8 <= n; p += 8) {
        uint64_t v = rd64(d + p);
        if ((v & 1) == 0) {
            where = v;
            out.push_back(where);
            where += 8;
        } else {
            uint64_t bits = v >> 1;
            for (int b = 0; b < 63; ++b) {
                if (bits & (1ULL << b)) out.push_back(where + (uint64_t)b * 8);
            }
            where += 63 * 8;
        }
    }
    return out;
}

static inline std::vector<uint8_t> encode_relr(const std::vector<uint64_t>& addrs) {
    std::vector<uint8_t> out;
    auto push64 = [&](uint64_t v) {
        size_t p = out.size(); out.resize(p + 8); wr64(out.data() + p, v);
    };
    size_t i = 0, n = addrs.size();
    while (i < n) {
        uint64_t where = addrs[i++];
        push64(where);
        where += 8;
        while (i < n && addrs[i] >= where && addrs[i] < where + 63 * 8 && ((addrs[i] - where) & 7) == 0) {
            uint64_t bits = 0;
            while (i < n && addrs[i] >= where && addrs[i] < where + 63 * 8 && ((addrs[i] - where) & 7) == 0) {
                bits |= 1ULL << ((addrs[i] - where) >> 3);
                i++;
            }
            push64((bits << 1) | 1);
            where += 63 * 8;
        }
    }
    return out;
}

// Copy-plan chunk for a section
struct CopyChunk {
    size_t new_off;
    size_t old_off;
    size_t add_len;
    size_t ext_len;
};

static inline std::vector<CopyChunk> parse_split_ctrl(
    BufR& add_r, BufR& ext_r, BufR& seek_r, size_t new_sz, size_t unit = 1) {
    std::vector<CopyChunk> chunks;
    size_t newpos = 0;
    int64_t oldpos = 0;
    while (newpos < new_sz) {
        size_t add_len = (size_t)add_r.uvar() * unit;
        size_t ext_len = (size_t)ext_r.uvar() * unit;
        int64_t seek = seek_r.svar() * (int64_t)unit;
        if (newpos + add_len + ext_len > new_sz) die("ctrl stream overflow");
        chunks.push_back({newpos, (size_t)oldpos, add_len, ext_len});
        newpos += add_len + ext_len;
        oldpos += (int64_t)add_len + seek;
    }
    return chunks;
}

// ARM64 instruction decoder helpers
static inline int64_t sext(uint64_t v, int bits) {
    int sh = 64 - bits;
    return (int64_t)(v << sh) >> sh;
}

static inline bool is_arm64_adrp(uint32_t w) { return (w & 0x9F000000u) == 0x90000000u; }
static inline bool is_arm64_adr(uint32_t w)  { return (w & 0x9F000000u) == 0x10000000u; }
static inline bool is_arm64_b_bl(uint32_t w) { return (w & 0x7C000000u) == 0x14000000u; }
static inline bool is_arm64_add_imm12(uint32_t w) { return (w & 0xFFC00000u) == 0x91000000u; }
static inline bool is_arm64_ldst_uimm(uint32_t w) { return (w & 0x3B000000u) == 0x39000000u; }
static inline bool is_arm64_bcond(uint32_t w) { return (w & 0xFF000010u) == 0x54000000u; }
static inline bool is_arm64_cbz(uint32_t w)   { return (w & 0x7E000000u) == 0x34000000u; }
static inline bool is_arm64_tbz(uint32_t w)   { return (w & 0x7E000000u) == 0x36000000u; }
static inline bool is_arm64_ldr_lit(uint32_t w) { return (w & 0x3B000000u) == 0x18000000u; }

static inline int arm64_ldst_shift(uint32_t w) {
    uint32_t sz = (w >> 30) & 3;
    uint32_t V = (w >> 26) & 1;
    uint32_t opc = (w >> 22) & 3;
    if (V == 1 && sz == 0 && (opc & 2) == 2) return 4;
    return (int)sz;
}

static inline bool arm64_ldst_is_gpr_load(uint32_t w) {
    uint32_t sz = (w >> 30) & 3;
    uint32_t V = (w >> 26) & 1;
    uint32_t opc = (w >> 22) & 3;
    return V == 0 && opc != 0 && !(sz == 3 && opc == 2);
}

static inline bool arm64_is_ret_or_br(uint32_t w) {
    if ((w & 0xFFFFFC1Fu) == 0xD65F0000u) return true; // RET
    if ((w & 0xFFFFFC1Fu) == 0xD61F0000u) return true; // BR
    return false;
}

// Predict ARM64 executable section in-place on pred_buf (which already has copied old bytes for add_len ranges)
static inline void predict_arm64_text(
    const uint8_t* old_sec, size_t old_sz, uint64_t old_addr,
    uint8_t* pred_sec, uint64_t new_addr,
    const std::vector<CopyChunk>& chunks,
    const AddrMap& M)
{
    for (const auto& c : chunks) {
        if (c.add_len < 4) continue;
        // Align to 4 bytes relative to section start
        size_t start = (c.new_off + 3) & ~size_t(3);
        size_t skip = start - c.new_off;
        if (skip >= c.add_len) continue;
        size_t n_insns = (c.add_len - skip) / 4;
        size_t old_base = c.old_off + skip;
        if (old_base + n_insns * 4 > old_sz) continue;

        bool adrp_valid[32] = {};
        uint64_t adrp_old_page[32] = {};

        for (size_t i = 0; i < n_insns; ++i) {
            size_t ooff = old_base + i * 4;
            size_t noff = start + i * 4;
            uint64_t old_pc = old_addr + ooff;
            uint64_t new_pc = new_addr + noff;
            uint32_t w = rd32(old_sec + ooff);
            uint32_t pw = w;

            if (is_arm64_b_bl(w)) {
                int64_t imm26 = sext(w & 0x03FFFFFFu, 26);
                uint64_t old_tgt = (uint64_t)((int64_t)old_pc + (imm26 << 2));
                uint64_t new_tgt = 0;
                if (M.lookup(old_tgt, new_tgt)) {
                    int64_t disp = (int64_t)new_tgt - (int64_t)new_pc;
                    if ((disp & 3) == 0 && disp >= -(1LL << 27) && disp < (1LL << 27)) {
                        pw = (w & 0xFC000000u) | ((uint32_t)(disp >> 2) & 0x03FFFFFFu);
                    }
                }
                if (w & 0x80000000u) { // BL clobbers arg/ret regs X0..X7 (keep X8..X28 for if/else diamonds!)
                    for (int r = 0; r <= 7; ++r) adrp_valid[r] = false;
                }
            } else if (is_arm64_adrp(w)) {
                uint32_t rd = w & 31;
                uint32_t imm21_u = (((w >> 5) & 0x7FFFFu) << 2) | ((w >> 29) & 3u);
                int64_t imm21 = sext(imm21_u, 21);
                uint64_t old_page = (uint64_t)((int64_t)(old_pc & ~0xFFFULL) + (imm21 << 12));
                uint64_t target_old = old_page;
                // Look ahead up to 128 instructions for paired ADD/LDR/STR using rd
                size_t max_la = std::min(n_insns, i + 129);
                for (size_t j = i + 1; j < max_la; ++j) {
                    uint32_t w2 = rd32(old_sec + old_base + j * 4);
                    if (is_arm64_add_imm12(w2) && ((w2 >> 5) & 31) == rd) {
                        target_old = old_page + ((w2 >> 10) & 0xFFFu);
                        break;
                    }
                    if (is_arm64_ldst_uimm(w2) && ((w2 >> 5) & 31) == rd) {
                        int sh = arm64_ldst_shift(w2);
                        target_old = old_page + (((w2 >> 10) & 0xFFFu) << sh);
                        break;
                    }
                    if (is_arm64_adrp(w2) && (w2 & 31) == rd) break;
                    if (arm64_is_ret_or_br(w2)) break;
                    if (is_arm64_b_bl(w2) && (w2 & 0x80000000u) && rd <= 7) break;
                }
                uint64_t new_tgt = 0;
                if (M.lookup(target_old, new_tgt)) {
                    uint64_t new_page = new_tgt & ~0xFFFULL;
                    int64_t pdisp = ((int64_t)new_page - (int64_t)(new_pc & ~0xFFFULL)) >> 12;
                    if (pdisp >= -(1LL << 20) && pdisp < (1LL << 20)) {
                        uint32_t u = (uint32_t)pdisp & 0x1FFFFFu;
                        pw = (w & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
                        if (rd < 31) {
                            adrp_valid[rd] = true;
                            adrp_old_page[rd] = old_page;
                        }
                    } else if (rd < 31) {
                        adrp_valid[rd] = false;
                    }
                } else if (rd < 31) {
                    adrp_valid[rd] = false;
                }
            } else if (is_arm64_adr(w)) {
                uint32_t rd = w & 31;
                uint32_t imm21_u = (((w >> 5) & 0x7FFFFu) << 2) | ((w >> 29) & 3u);
                int64_t imm21 = sext(imm21_u, 21);
                uint64_t old_tgt = (uint64_t)((int64_t)old_pc + imm21);
                uint64_t new_tgt = 0;
                if (M.lookup(old_tgt, new_tgt)) {
                    int64_t disp = (int64_t)new_tgt - (int64_t)new_pc;
                    if (disp >= -(1LL << 20) && disp < (1LL << 20)) {
                        uint32_t u = (uint32_t)disp & 0x1FFFFFu;
                        pw = (w & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
                    }
                }
                if (rd < 31) adrp_valid[rd] = false;
            } else if (is_arm64_add_imm12(w)) {
                uint32_t rn = (w >> 5) & 31;
                uint32_t rd = w & 31;
                if (rn < 31 && adrp_valid[rn]) {
                    uint64_t old_tgt = adrp_old_page[rn] + ((w >> 10) & 0xFFFu);
                    uint64_t new_tgt = 0;
                    if (M.lookup(old_tgt, new_tgt)) {
                        pw = (w & 0xFFC003FFu) | (((uint32_t)new_tgt & 0xFFFu) << 10);
                    }
                }
                if (rd < 31) adrp_valid[rd] = false;
            } else if (is_arm64_ldst_uimm(w)) {
                uint32_t rn = (w >> 5) & 31;
                uint32_t rt = w & 31;
                if (rn < 31 && adrp_valid[rn]) {
                    int sh = arm64_ldst_shift(w);
                    uint64_t old_tgt = adrp_old_page[rn] + (((w >> 10) & 0xFFFu) << sh);
                    uint64_t new_tgt = 0;
                    if (M.lookup(old_tgt, new_tgt)) {
                        uint32_t boff = (uint32_t)(new_tgt & 0xFFFu);
                        if ((boff & ((1u << sh) - 1u)) == 0) {
                            pw = (w & 0xFFC003FFu) | ((boff >> sh) << 10);
                        }
                    }
                }
                if (arm64_ldst_is_gpr_load(w) && rt < 31) adrp_valid[rt] = false;
            } else if (is_arm64_bcond(w) || is_arm64_cbz(w) || is_arm64_ldr_lit(w)) {
                int64_t imm19 = sext((w >> 5) & 0x7FFFFu, 19);
                uint64_t old_tgt = (uint64_t)((int64_t)old_pc + (imm19 << 2));
                uint64_t new_tgt = 0;
                if (M.lookup(old_tgt, new_tgt)) {
                    int64_t disp = (int64_t)new_tgt - (int64_t)new_pc;
                    if ((disp & 3) == 0 && disp >= -(1LL << 20) && disp < (1LL << 20)) {
                        pw = (w & 0xFF00001Fu) | (((uint32_t)(disp >> 2) & 0x7FFFFu) << 5);
                    }
                }
                if (is_arm64_ldr_lit(w) && ((w >> 26) & 1) == 0) {
                    uint32_t rt = w & 31;
                    if (rt < 31) adrp_valid[rt] = false;
                }
            } else if (is_arm64_tbz(w)) {
                int64_t imm14 = sext((w >> 5) & 0x3FFFu, 14);
                uint64_t old_tgt = (uint64_t)((int64_t)old_pc + (imm14 << 2));
                uint64_t new_tgt = 0;
                if (M.lookup(old_tgt, new_tgt)) {
                    int64_t disp = (int64_t)new_tgt - (int64_t)new_pc;
                    if ((disp & 3) == 0 && disp >= -(1LL << 15) && disp < (1LL << 15)) {
                        pw = (w & 0xFFF8001Fu) | (((uint32_t)(disp >> 2) & 0x3FFFu) << 5);
                    }
                }
            } else if (arm64_is_ret_or_br(w)) {
                memset(adrp_valid, 0, sizeof(adrp_valid));
            } else {
                uint32_t op0 = (w >> 25) & 0xF;
                if (op0 == 0x8 || op0 == 0x9 || op0 == 0x5 || op0 == 0xD) {
                    uint32_t rd = w & 31;
                    if (rd < 31) adrp_valid[rd] = false;
                } else if ((w & 0x3A000000u) == 0x28000000u && ((w >> 22) & 1) == 1 && ((w >> 26) & 1) == 0) {
                    uint32_t rt = w & 31, rt2 = (w >> 10) & 31;
                    if (rt < 31) adrp_valid[rt] = false;
                    if (rt2 < 31) adrp_valid[rt2] = false;
                }
            }
            wr32(pred_sec + noff, pw);
        }
    }
}

// Predict 64-bit relative pointers in a data section using sorted old_rel_vaddrs
static inline void predict_data_ptrs(
    const uint8_t* old_sec, size_t old_sz, uint64_t old_addr,
    uint8_t* pred_sec,
    const std::vector<CopyChunk>& chunks,
    const std::vector<uint64_t>& old_rel_vaddrs,
    const AddrMap& M)
{
    if (old_rel_vaddrs.empty()) return;
    for (const auto& c : chunks) {
        if (c.add_len < 8 || c.old_off + c.add_len > old_sz) continue;
        uint64_t vs = old_addr + c.old_off;
        uint64_t ve = vs + c.add_len;
        auto it = std::lower_bound(old_rel_vaddrs.begin(), old_rel_vaddrs.end(), vs);
        for (; it != old_rel_vaddrs.end() && *it + 8 <= ve; ++it) {
            size_t rel = (size_t)(*it - vs);
            uint64_t old_ptr = rd64(old_sec + c.old_off + rel);
            uint64_t new_ptr = 0;
            if (old_ptr != 0 && M.lookup(old_ptr, new_ptr)) {
                wr64(pred_sec + c.new_off + rel, new_ptr);
            }
        }
    }
}

// Parse .eh_frame CIEs & FDEs to find all FDEs (offset, pc_begin, cie_off, lsda_rel_off)
struct EhCieInfo {
    uint8_t fde_enc = 0;
    uint8_t lsda_enc = 0xFF; // 0xFF = none
    bool has_z = false;
};

static inline uint64_t read_uleb(const uint8_t* d, size_t n, size_t& pos) {
    uint64_t v = 0; int sh = 0;
    while (pos < n) {
        uint8_t b = d[pos++];
        v |= (uint64_t)(b & 0x7F) << sh;
        if (!(b & 0x80)) break;
        sh += 7;
    }
    return v;
}
static inline void skip_sleb(const uint8_t* d, size_t n, size_t& pos) {
    while (pos < n && (d[pos++] & 0x80)) {}
}

static inline size_t eh_enc_size(uint8_t enc) {
    switch (enc & 0x0F) {
        case 0x02: case 0x0A: return 2;
        case 0x03: case 0x0B: return 4;
        case 0x04: case 0x0C: return 8;
        default: return 0;
    }
}

static inline bool decode_eh_ptr(const uint8_t* d, size_t n, size_t pos, uint64_t base_vaddr, uint8_t enc, uint64_t& out) {
    if (enc == 0xFF) return false;
    uint8_t fmt = enc & 0x0F;
    uint8_t app = enc & 0x70;
    int64_t val = 0;
    if (fmt == 0x0B) { if (pos + 4 > n) return false; val = (int32_t)rd32(d + pos); }
    else if (fmt == 0x03) { if (pos + 4 > n) return false; val = (uint32_t)rd32(d + pos); }
    else if (fmt == 0x0C) { if (pos + 8 > n) return false; val = (int64_t)rd64(d + pos); }
    else if (fmt == 0x04) { if (pos + 8 > n) return false; val = (int64_t)rd64(d + pos); }
    else return false;
    if (app == 0x00) out = (uint64_t)val;
    else if (app == 0x10) out = (uint64_t)((int64_t)(base_vaddr + pos) + val);
    else return false;
    return true;
}

struct EhFdeInfo {
    uint32_t off;
    uint32_t len;
    uint32_t cie_off;
    uint64_t pc_begin;
    uint8_t fde_enc;
    uint8_t lsda_enc;
    uint32_t lsda_field_off; // offset within .eh_frame, 0 if none
};

static inline void parse_eh_frame(const uint8_t* d, size_t n, uint64_t eh_addr, std::vector<EhFdeInfo>& fdes) {
    fdes.clear();
    std::vector<std::pair<uint32_t, EhCieInfo>> cies;
    size_t pos = 0;
    while (pos + 4 <= n) {
        uint32_t len = rd32(d + pos);
        if (len < 4 || len == 0xFFFFFFFFu || len > n - pos - 4) break;
        uint32_t cid = rd32(d + pos + 4);
        size_t rec_end = pos + 4 + len;
        if (cid == 0) {
            EhCieInfo ci;
            size_t p = pos + 8;
            if (p < rec_end) {
                uint8_t ver = d[p++];
                (void)ver;
                size_t aug_start = p;
                while (p < rec_end && d[p] != 0) p++;
                std::string aug((const char*)(d + aug_start), p - aug_start);
                if (p < rec_end) p++;
                read_uleb(d, rec_end, p); // code align
                skip_sleb(d, rec_end, p); // data align
                if (ver == 1) { if (p < rec_end) p++; } else read_uleb(d, rec_end, p); // ret reg
                if (!aug.empty() && aug[0] == 'z') {
                    ci.has_z = true;
                    uint64_t alen = read_uleb(d, rec_end, p);
                    size_t aend = (alen > rec_end - p) ? rec_end : p + (size_t)alen;
                    for (size_t k = 1; k < aug.size() && p < aend; ++k) {
                        char ch = aug[k];
                        if (ch == 'R') { ci.fde_enc = d[p++]; }
                        else if (ch == 'L') { ci.lsda_enc = d[p++]; }
                        else if (ch == 'P') {
                            uint8_t penc = d[p++];
                            size_t esz = eh_enc_size(penc);
                            if (esz > aend - p) break;
                            p += esz;
                        }
                    }
                }
            }
            cies.push_back({(uint32_t)pos, ci});
        } else {
            uint32_t cie_off = (uint32_t)(pos + 4 - cid);
            // Binary search CIE
            auto it = std::lower_bound(cies.begin(), cies.end(), cie_off,
                [](const std::pair<uint32_t, EhCieInfo>& a, uint32_t v) { return a.first < v; });
            if (it != cies.end() && it->first == cie_off) {
                const auto& ci = it->second;
                EhFdeInfo fi;
                fi.off = (uint32_t)pos;
                fi.len = len;
                fi.cie_off = cie_off;
                fi.fde_enc = ci.fde_enc;
                fi.lsda_enc = ci.lsda_enc;
                fi.lsda_field_off = 0;
                fi.pc_begin = 0;
                if (decode_eh_ptr(d, rec_end, pos + 8, eh_addr, ci.fde_enc, fi.pc_begin)) {
                    size_t fsz = eh_enc_size(ci.fde_enc);
                    if (ci.has_z && ci.lsda_enc != 0xFF) {
                        size_t p = pos + 8 + 2 * fsz;
                        if (p < rec_end) {
                            uint64_t alen = read_uleb(d, rec_end, p);
                            if (alen >= eh_enc_size(ci.lsda_enc) && p + eh_enc_size(ci.lsda_enc) <= rec_end) {
                                fi.lsda_field_off = (uint32_t)p;
                            }
                        }
                    }
                    fdes.push_back(fi);
                }
            }
        }
        pos = rec_end;
    }
}

// Deterministically predict .eh_frame_hdr from reconstructed .eh_frame
static inline std::vector<uint8_t> predict_eh_frame_hdr(
    const uint8_t* eh_d, size_t eh_n, uint64_t eh_addr,
    uint64_t hdr_addr, size_t hdr_sz)
{
    std::vector<uint8_t> out(hdr_sz, 0);
    if (hdr_sz < 12) return out;
    std::vector<EhFdeInfo> fdes;
    parse_eh_frame(eh_d, eh_n, eh_addr, fdes);
    out[0] = 1;
    out[1] = 0x1B; // pcrel | sdata4
    out[2] = 0x03; // udata4
    out[3] = 0x3B; // datarel | sdata4
    wr32(out.data() + 4, (uint32_t)(int32_t)((int64_t)eh_addr - (int64_t)(hdr_addr + 4)));
    wr32(out.data() + 8, (uint32_t)fdes.size());
    std::vector<std::pair<int32_t, int32_t>> tbl;
    tbl.reserve(fdes.size());
    for (const auto& f : fdes) {
        int32_t po = (int32_t)((int64_t)f.pc_begin - (int64_t)hdr_addr);
        int32_t fo = (int32_t)((int64_t)(eh_addr + f.off) - (int64_t)hdr_addr);
        tbl.push_back({po, fo});
    }
    std::sort(tbl.begin(), tbl.end());
    size_t max_entries = (hdr_sz - 12) / 8;
    size_t cnt = std::min(tbl.size(), max_entries);
    for (size_t i = 0; i < cnt; ++i) {
        wr32(out.data() + 12 + i * 8, (uint32_t)tbl[i].first);
        wr32(out.data() + 12 + i * 8 + 4, (uint32_t)tbl[i].second);
    }
    return out;
}

// Predict .eh_frame FDEs copied from old .eh_frame
static inline void predict_eh_frame(
    const uint8_t* old_eh, size_t old_sz, uint64_t old_eh_addr,
    uint8_t* pred_eh, size_t new_sz, uint64_t new_eh_addr,
    const std::vector<CopyChunk>& chunks,
    const AddrMap& M)
{
    std::vector<EhFdeInfo> old_fdes;
    parse_eh_frame(old_eh, old_sz, old_eh_addr, old_fdes);
    if (old_fdes.empty()) return;

    // Build eh_map (old_eh_off -> new_eh_off) from chunks
    AddrMap eh_map;
    for (const auto& c : chunks) {
        eh_map.add_fine(c.old_off, c.add_len, (int64_t)c.new_off - (int64_t)c.old_off);
    }
    eh_map.finalize();

    for (const auto& c : chunks) {
        if (c.add_len < 16) continue;
        auto it = std::lower_bound(old_fdes.begin(), old_fdes.end(), (uint32_t)c.old_off,
            [](const EhFdeInfo& f, uint32_t v) { return f.off < v; });
        for (; it != old_fdes.end() && it->off + 4 + it->len <= c.old_off + c.add_len; ++it) {
            size_t new_off = c.new_off + (it->off - c.old_off);
            if (new_off + 4 + it->len > new_sz) break;
            // 1. Predict CIE pointer
            uint64_t new_cie_off = 0;
            if (eh_map.lookup(it->cie_off, new_cie_off)) {
                wr32(pred_eh + new_off + 4, (uint32_t)((new_off + 4) - new_cie_off));
            }
            // 2. Predict pc_begin (0x1B = pcrel sdata4)
            if (it->fde_enc == 0x1B) {
                uint64_t new_pc = 0;
                if (M.lookup(it->pc_begin, new_pc)) {
                    int32_t rel = (int32_t)((int64_t)new_pc - (int64_t)(new_eh_addr + new_off + 8));
                    wr32(pred_eh + new_off + 8, (uint32_t)rel);
                }
            }
            // 3. Predict LSDA pointer if pcrel 4-byte (0x1B or 0x1C)
            if (it->lsda_field_off != 0 && (it->lsda_enc == 0x1B || it->lsda_enc == 0x13 || it->lsda_enc == 0x1C)) {
                uint64_t old_lsda = 0;
                if (decode_eh_ptr(old_eh, old_sz, it->lsda_field_off, old_eh_addr, it->lsda_enc, old_lsda)) {
                    uint64_t new_lsda = 0;
                    if (M.lookup(old_lsda, new_lsda)) {
                        size_t new_lo = new_off + (it->lsda_field_off - it->off);
                        if (new_lo + 4 <= new_sz) {
                            int32_t rel = (int32_t)((int64_t)new_lsda - (int64_t)(new_eh_addr + new_lo));
                            wr32(pred_eh + new_lo, (uint32_t)rel);
                        }
                    }
                }
            }
        }
    }
}

// Apply Rust/LLVM token substitutions to old .strtab and build old_off -> xform_off map
static inline void apply_strtab_subst(
    const uint8_t* old_st, size_t old_n,
    const std::vector<std::pair<std::string, std::string>>& rules,
    std::vector<uint8_t>& out, AddrMap& old_to_xform)
{
    if (rules.empty()) {
        out.assign(old_st, old_st + old_n);
        old_to_xform.add_fine(0, old_n, 0);
        old_to_xform.finalize();
        return;
    }
    std::unordered_map<std::string_view, std::string_view> rmap;
    rmap.reserve(rules.size() * 2);
    for (const auto& kv : rules) rmap[kv.first] = kv.second;

    out.clear();
    out.reserve(old_n + 4096);
    size_t seg_o = 0, seg_n = 0;
    size_t i = 0;
    while (i < old_n) {
        size_t tlen = 0;
        if (old_st[i] == 'C' && i + 4 < old_n && old_st[i+1] == 's') {
            size_t j = i + 2;
            while (j < old_n && j - i < 20 &&
                   ((old_st[j] >= '0' && old_st[j] <= '9') ||
                    (old_st[j] >= 'A' && old_st[j] <= 'Z') ||
                    (old_st[j] >= 'a' && old_st[j] <= 'z'))) j++;
            if (j > i + 4 && j < old_n && old_st[j] == '_') tlen = j - i + 1;
        } else if (old_st[i] == '.' && i + 7 <= old_n && memcmp(old_st + i, ".llvm.", 6) == 0) {
            size_t j = i + 6;
            while (j < old_n && j - i < 32 && old_st[j] >= '0' && old_st[j] <= '9') j++;
            if (j > i + 6) tlen = j - i;
        }
        if (tlen > 0) {
            auto it = rmap.find(std::string_view((const char*)(old_st + i), tlen));
            if (it != rmap.end()) {
                if (it->second.size() != tlen) {
                    if (i > seg_o) old_to_xform.add_fine(seg_o, i - seg_o, (int64_t)seg_n - (int64_t)seg_o);
                    out.insert(out.end(), it->second.begin(), it->second.end());
                    i += tlen;
                    seg_o = i;
                    seg_n = out.size();
                } else {
                    out.insert(out.end(), it->second.begin(), it->second.end());
                    i += tlen;
                }
                continue;
            }
        }
        out.push_back(old_st[i++]);
    }
    if (old_n > seg_o) old_to_xform.add_fine(seg_o, old_n - seg_o, (int64_t)seg_n - (int64_t)seg_o);
    old_to_xform.finalize();
}

// Predict .symtab entries (24 bytes each) using M (vaddr map), X_str + S_str (strtab maps), and shndx_map
static inline void predict_symtab(
    const uint8_t* old_sym, size_t old_sz,
    uint8_t* pred_sym, size_t new_sz,
    const std::vector<CopyChunk>& chunks,
    const AddrMap& M, const AddrMap& X_str, const AddrMap& S_str,
    const std::vector<uint16_t>& shndx_map)
{
    for (const auto& c : chunks) {
        if (c.add_len < 24 || (c.new_off % 24) != 0 || (c.old_off % 24) != 0) continue;
        size_t cnt = c.add_len / 24;
        for (size_t i = 0; i < cnt; ++i) {
            size_t oo = c.old_off + i * 24;
            size_t no = c.new_off + i * 24;
            if (oo + 24 > old_sz || no + 24 > new_sz) break;
            uint32_t old_name = rd32(old_sym + oo);
            uint16_t old_shndx = rd16(old_sym + oo + 6);
            uint64_t old_val = rd64(old_sym + oo + 8);
            uint64_t x_name = 0, new_name = 0;
            if (old_name != 0 && X_str.lookup(old_name, x_name) && S_str.lookup(x_name, new_name)) {
                wr32(pred_sym + no, (uint32_t)new_name);
            }
            if (old_shndx < shndx_map.size() && shndx_map[old_shndx] != 0xFFFF) {
                wr16(pred_sym + no + 6, shndx_map[old_shndx]);
            }
            if (old_shndx != 0 && old_shndx < 0xFF00 && old_val != 0) {
                uint64_t new_val = 0;
                if (M.lookup(old_val, new_val)) {
                    wr64(pred_sym + no + 8, new_val);
                }
            }
        }
    }
}

// Predict .rela.dyn / .rela.plt entries (24 bytes each: r_offset, r_info, r_addend)
static inline void predict_rela(
    const uint8_t* old_r, size_t old_sz,
    uint8_t* pred_r, size_t new_sz,
    const std::vector<CopyChunk>& chunks,
    const AddrMap& M)
{
    for (const auto& c : chunks) {
        if (c.add_len < 24 || (c.new_off % 24) != 0 || (c.old_off % 24) != 0) continue;
        size_t cnt = c.add_len / 24;
        for (size_t i = 0; i < cnt; ++i) {
            size_t oo = c.old_off + i * 24;
            size_t no = c.new_off + i * 24;
            if (oo + 24 > old_sz || no + 24 > new_sz) break;
            uint64_t roff = rd64(old_r + oo);
            uint64_t rinfo = rd64(old_r + oo + 8);
            int64_t radd = (int64_t)rd64(old_r + oo + 16);
            uint64_t n_off = 0;
            if (M.lookup(roff, n_off)) wr64(pred_r + no, n_off);
            uint32_t rtype = (uint32_t)(rinfo & 0xFFFFFFFFu);
            if (rtype == 1027 && radd > 0) { // R_AARCH64_RELATIVE
                uint64_t n_add = 0;
                if (M.lookup((uint64_t)radd, n_add)) wr64(pred_r + no + 16, n_add);
            }
        }
    }
}

// Classify ELF section into reconstruction mode
enum ElfSecKind : uint8_t {
    SEC_RAW = 0,       // literal / unmatched
    SEC_BSDIFF = 1,    // plain bsdiff against old same-name section
    SEC_TEXT = 2,      // base alloc ARM64 executable (word32 residual)
    SEC_DATA_PTR = 3,  // base alloc data with relr/rela pointers (byte residual)
    SEC_BASE_RAW = 4,  // base alloc (.rodata etc.) -> contributes to M
    SEC_STRTAB = 5,    // .strtab -> builds S map
    SEC_SYMTAB = 6,    // .symtab -> predicted with M + S
    SEC_EH_FRAME = 7,  // .eh_frame -> predicted with M + eh_map
    SEC_EH_HDR = 8,    // .eh_frame_hdr -> predicted from new .eh_frame!
    SEC_RELR = 9,      // .relr.dyn -> predicted from M(old .relr.dyn)
    SEC_RELA = 10,     // .rela.dyn / .rela.plt -> predicted with M
};

static inline uint32_t arm64_apply_imm_delta(uint32_t pw, uint8_t kind, int64_t delta) {
    if (kind == 0) { // B / BL imm26
        int64_t v = sext(pw & 0x03FFFFFFu, 26) + delta;
        return (pw & 0xFC000000u) | ((uint32_t)v & 0x03FFFFFFu);
    } else if (kind == 1 || kind == 5) { // ADRP / ADR imm21
        uint32_t u0 = (((pw >> 5) & 0x7FFFFu) << 2) | ((pw >> 29) & 3u);
        int64_t v = sext(u0, 21) + delta;
        uint32_t u = (uint32_t)v & 0x1FFFFFu;
        return (pw & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
    } else if (kind == 2) { // ADD imm12 / LDST uimm12
        uint32_t v = (((pw >> 10) & 0xFFFu) + (uint32_t)delta) & 0xFFFu;
        return (pw & 0xFFC003FFu) | (v << 10);
    } else if (kind == 3) { // B.cond / CBZ / LDR lit imm19
        int64_t v = sext((pw >> 5) & 0x7FFFFu, 19) + delta;
        return (pw & 0xFF00001Fu) | (((uint32_t)v & 0x7FFFFu) << 5);
    } else if (kind == 4) { // TBZ / TBNZ imm14
        int64_t v = sext((pw >> 5) & 0x3FFFu, 14) + delta;
        return (pw & 0xFFF8001Fu) | (((uint32_t)v & 0x3FFFu) << 5);
    }
    return pw;
}

static inline uint8_t arm64_pw_imm_kind(uint32_t pw) {
    if (is_arm64_b_bl(pw)) return 0;
    if (is_arm64_adrp(pw)) return 1;
    if (is_arm64_add_imm12(pw) || is_arm64_ldst_uimm(pw)) return 2;
    if (is_arm64_bcond(pw) || is_arm64_cbz(pw) || is_arm64_ldr_lit(pw)) return 3;
    if (is_arm64_tbz(pw)) return 4;
    if (is_arm64_adr(pw)) return 5;
    return 6;
}

static inline uint32_t arm64_pc_to_abs(uint32_t w, uint64_t pc) {
    if (is_arm64_b_bl(w)) {
        int64_t v = sext(w & 0x03FFFFFFu, 26) + (int64_t)(pc >> 2);
        return (w & 0xFC000000u) | ((uint32_t)v & 0x03FFFFFFu);
    }
    if (is_arm64_adrp(w)) {
        uint32_t u0 = (((w >> 5) & 0x7FFFFu) << 2) | ((w >> 29) & 3u);
        int64_t v = sext(u0, 21) + (int64_t)(pc >> 12);
        uint32_t u = (uint32_t)v & 0x1FFFFFu;
        return (w & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
    }
    return w;
}

static inline uint32_t arm64_abs_to_pc(uint32_t w, uint64_t pc) {
    if (is_arm64_b_bl(w)) {
        int64_t v = sext(w & 0x03FFFFFFu, 26) - (int64_t)(pc >> 2);
        return (w & 0xFC000000u) | ((uint32_t)v & 0x03FFFFFFu);
    }
    if (is_arm64_adrp(w)) {
        uint32_t u0 = (((w >> 5) & 0x7FFFFu) << 2) | ((w >> 29) & 3u);
        int64_t v = sext(u0, 21) - (int64_t)(pc >> 12);
        uint32_t u = (uint32_t)v & 0x1FFFFFu;
        return (w & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
    }
    return w;
}

// Semantic 6-context logistic mixer for ARM64 .text (is_miss, flag) coding
struct TextMissModel {
    uint16_t m0[128], m1[256], m2[512], m3[1024], m4[512], m5[256];
    int32_t w[64][6];
    uint16_t fb0[512], fb1[512], fb2[512];
    uint32_t prev_bits = 0;
    uint32_t dist = 256;
    uint32_t ewma = 0;
    uint8_t prev_flag = 0;

    TextMissModel() {
        for (auto& v : m0) v = 1024;
        for (auto& v : m1) v = 1024;
        for (auto& v : m2) v = 1024;
        for (auto& v : m3) v = 1024;
        for (auto& v : m4) v = 1024;
        for (auto& v : m5) v = 1024;
        for (int i = 0; i < 64; ++i)
            for (int k = 0; k < 6; ++k) w[i][k] = 220;
        for (auto& v : fb0) v = 16384;
        for (auto& v : fb1) v = 32768;
        for (auto& v : fb2) v = 32768;
    }

    void reset_sec() { prev_bits = 0; dist = 256; ewma = 0; prev_flag = 0; }

    static inline uint32_t dist_bucket(uint32_t d) {
        if (d <= 3) return d;
        if (d <= 7) return 4;
        if (d <= 15) return 5;
        if (d <= 63) return 6;
        if (d <= 255) return 7;
        return 8;
    }
    static inline uint32_t dens_bucket(uint32_t e) {
        if (e == 0) return 0;
        if (e < 64) return 1;
        if (e < 160) return 2;
        if (e < 320) return 3;
        if (e < 640) return 4;
        if (e < 1280) return 5;
        if (e < 2048) return 6;
        return 7;
    }
    static inline uint32_t chunk_bucket(size_t ni) {
        if (ni <= 8) return 0;
        if (ni <= 32) return 1;
        if (ni <= 128) return 2;
        if (ni <= 512) return 3;
        if (ni <= 2048) return 4;
        if (ni <= 8192) return 5;
        if (ni <= 32768) return 6;
        return 7;
    }

    inline uint32_t predict_miss(uint32_t pw, uint8_t pk, size_t k, size_t ni,
                                 uint32_t& c0, uint32_t& c1, uint32_t& c2, uint32_t& c3, uint32_t& c4, uint32_t& c5,
                                 uint32_t& wc, int32_t s[6]) const {
        const auto& lt = logit_tbl();
        uint32_t pk8 = (pk == 2 && (((pw >> 5) & 31) >= 29)) ? 7u : (uint32_t)pk;
        uint32_t db = dist_bucket(dist);
        uint32_t dens = dens_bucket(ewma);
        uint32_t cb = chunk_bucket(ni);
        uint32_t edge = (k < 2 || k + 2 >= ni) ? 0u : ((k < 8 || k + 8 >= ni) ? 1u : ((k < 32 || k + 32 >= ni) ? 2u : 3u));
        c0 = (pk8 << 4) | db;
        c1 = (dens << 5) | (edge << 3) | pk8;
        c2 = ((prev_bits & 63u) << 3) | pk8;
        c3 = ((pw >> 24) << 2) | (db == 0 ? 0u : (db <= 3 ? 1u : (dens > 0 ? 2u : 3u)));
        c4 = (pk8 << 6) | (dens << 3) | (prev_bits & 7u);
        c5 = (cb << 5) | (edge << 3) | pk8;
        wc = (pk8 << 3) | (cb <= 2 ? 4u : 0u) | (db <= 3 ? 2u : 0u) | (dens > 0 ? 1u : 0u);
        s[0] = lt.stretch(m0[c0] >> 4);
        s[1] = lt.stretch(m1[c1] >> 4);
        s[2] = lt.stretch(m2[c2] >> 4);
        s[3] = lt.stretch(m3[c3] >> 4);
        s[4] = lt.stretch(m4[c4] >> 4);
        s[5] = lt.stretch(m5[c5] >> 4);
        int64_t sum = 0;
        for (int j = 0; j < 6; ++j) sum += (int64_t)w[wc][j] * s[j];
        return lt.squash((int32_t)(sum >> 10));
    }

    inline void update_miss(uint32_t c0, uint32_t c1, uint32_t c2, uint32_t c3, uint32_t c4, uint32_t c5,
                            uint32_t wc, const int32_t s[6], int bit, uint32_t p12) {
        int32_t err = (bit ? 4096 : 0) - (int32_t)p12;
        for (int j = 0; j < 6; ++j) {
            int32_t nw = w[wc][j] + (int32_t)(((int64_t)err * s[j]) >> 16);
            if (nw < -2048) nw = -2048; else if (nw > 16384) nw = 16384;
            w[wc][j] = nw;
        }
        int32_t tgt = bit ? 65535 : 0;
        auto upd = [&](uint16_t& cell, int sh) {
            int32_t v = (int32_t)cell + ((tgt - (int32_t)cell) >> sh);
            if (v < 1) v = 1; else if (v > 65534) v = 65534;
            cell = (uint16_t)v;
        };
        upd(m0[c0], 6); upd(m1[c1], 6); upd(m2[c2], 6); upd(m3[c3], 6); upd(m4[c4], 6); upd(m5[c5], 6);
        prev_bits = ((prev_bits << 1) | (uint32_t)bit) & 63u;
        ewma = ewma - (ewma >> 6) + (bit ? 64u : 0u);
        if (bit) dist = 0; else if (dist < 512) dist++;
    }

    inline uint32_t flag_ctx(uint32_t pw, uint8_t pk) const {
        uint32_t pk8 = (pk == 2 && (((pw >> 5) & 31) >= 29)) ? 7u : (uint32_t)pk;
        uint32_t db2 = (dist == 0) ? 0u : ((dist <= 3) ? 1u : ((ewma >= 256) ? 2u : 3u));
        return (pk8 << 4) | ((uint32_t)(prev_flag & 3u) << 2) | db2;
    }
    static inline void upd_f(uint16_t& cell, int bit) {
        int32_t tgt = bit ? 65535 : 0;
        int32_t v = (int32_t)cell + ((tgt - (int32_t)cell) >> 4);
        if (v < 1) v = 1; else if (v > 65534) v = 65534;
        cell = (uint16_t)v;
    }

    inline uint8_t decode_flag(BinArithDec& dec, uint32_t pw, uint8_t pk) {
        uint32_t fc = flag_ctx(pw, pk);
        int b0 = dec.decode(fb0[fc] >> 4); upd_f(fb0[fc], b0);
        uint8_t flag = 0;
        if (b0) {
            int b1 = dec.decode(fb1[fc] >> 4); upd_f(fb1[fc], b1);
            if (b1) flag = 1;
            else if (pk <= 5) {
                int b2 = dec.decode(fb2[fc] >> 4); upd_f(fb2[fc], b2);
                flag = b2 ? 2 : 3;
            } else {
                flag = 2;
            }
        }
        prev_flag = flag;
        return flag;
    }
};

// Apply semantic AC ARM64 text residual (with SWAP ±128, compact SOP_MASK, separate raw_miss) + PC-filtered extra
static inline void apply_arm64_text_residual(
    uint8_t* pred, size_t new_sz, uint64_t new_addr,
    const std::vector<CopyChunk>& chunks,
    TextMissModel& tm, BinArithDec& mdec,
    BufR& imm_bbl_r, BufR& imm_adrp_r, BufR& imm_addld_r, BufR& imm_bcond_r,
    BufR& swap_r, BufR& sop_mask_r, BufR& same_op_r, BufR& raw_miss_r,
    BufR& extra_r, BufR& edge_diff_r)
{
    tm.reset_sec();
    size_t mod_off[128];
    uint32_t mod_pw[128];

    for (const auto& c : chunks) {
        if ((c.new_off & 3) == 0 && (c.add_len & 3) == 0 && c.add_len > 0) {
            size_t ni = c.add_len / 4;
            size_t mod_cnt = 0;
            for (size_t k = 0; k < ni; ++k) {
                size_t noff = c.new_off + k * 4;
                uint32_t pw = rd32(pred + noff);
                uint8_t pk = arm64_pw_imm_kind(pw);
                uint32_t c0, c1, c2, c3, c4, c5, wc;
                int32_t s[6];
                uint32_t p = tm.predict_miss(pw, pk, k, ni, c0, c1, c2, c3, c4, c5, wc, s);
                int is_miss = mdec.decode(p);
                uint32_t old_dist = tm.dist;
                tm.update_miss(c0, c1, c2, c3, c4, c5, wc, s, is_miss, p);
                if (!is_miss) continue;
                uint32_t saved_d = tm.dist; tm.dist = old_dist;
                uint8_t flag = tm.decode_flag(mdec, pw, pk);
                tm.dist = saved_d;

                uint32_t nw = pw;
                if (pk <= 5 && flag == 0) {
                    if (pk == 0) nw = arm64_apply_imm_delta(pw, 0, imm_bbl_r.svar());
                    else if (pk == 1 || pk == 5) nw = arm64_apply_imm_delta(pw, pk, imm_adrp_r.svar());
                    else if (pk == 2) nw = arm64_apply_imm_delta(pw, 2, imm_addld_r.svar());
                    else nw = arm64_apply_imm_delta(pw, pk, imm_bcond_r.svar());
                } else if (flag == 1) { // SWAP ±128
                    uint8_t idx = swap_r.u8();
                    int d = (idx < 128) ? -(int)(idx + 1) : (int)(idx - 127);
                    int64_t j = (int64_t)k + d;
                    if (j < 0 || (size_t)j >= ni) die("swap target out of bounds");
                    size_t toff = c.new_off + (size_t)j * 4;
                    nw = rd32(pred + toff);
                    if (d < 0) {
                        size_t lim = std::min<size_t>(mod_cnt, 128);
                        for (size_t r = 0; r < lim; ++r) {
                            size_t slot = (mod_cnt - 1 - r) & 127;
                            if (mod_off[slot] == toff) { nw = mod_pw[slot]; break; }
                        }
                    }
                } else if ((pk <= 5 && flag == 2) || (pk == 6 && flag == 0)) {
                    uint8_t mask = sop_mask_r.u8();
                    uint32_t x = 0;
                    if (mask & 1) x |= (uint32_t)same_op_r.u8();
                    if (mask & 2) x |= (uint32_t)same_op_r.u8() << 8;
                    if (mask & 4) x |= (uint32_t)same_op_r.u8() << 16;
                    nw = pw ^ x;
                } else {
                    nw = arm64_abs_to_pc(raw_miss_r.u32(), new_addr + noff);
                }
                mod_off[mod_cnt & 127] = noff;
                mod_pw[mod_cnt & 127] = pw;
                mod_cnt++;
                wr32(pred + noff, nw);
            }
        } else if (c.add_len > 0) {
            apply_sparse_bytes_add(pred + c.new_off, c.add_len, edge_diff_r);
        }
        if (c.ext_len > 0) {
            size_t eoff = c.new_off + c.add_len;
            const uint8_t* ep = extra_r.slice(c.ext_len);
            if ((eoff & 3) == 0 && (c.ext_len & 3) == 0) {
                for (size_t j = 0; j < c.ext_len; j += 4)
                    wr32(pred + eoff + j, arm64_abs_to_pc(rd32(ep + j), new_addr + eoff + j));
            } else {
                memcpy(pred + eoff, ep, c.ext_len);
            }
        }
    }
    (void)new_sz;
}

// Apply sparse byte residual on top of predicted section
static inline void apply_pred_sparse_residual(
    uint8_t* pred,
    const std::vector<CopyChunk>& chunks,
    BufR& diff_r, BufR& extra_r)
{
    for (const auto& c : chunks) {
        if (c.add_len > 0) apply_sparse_bytes_add(pred + c.new_off, c.add_len, diff_r);
        if (c.ext_len > 0) {
            const uint8_t* ep = extra_r.slice(c.ext_len);
            memcpy(pred + c.new_off + c.add_len, ep, c.ext_len);
        }
    }
}

// Apply zigzag field-wise residual for 24-byte .symtab entries
static inline void apply_symtab_residual(
    uint8_t* pred,
    const std::vector<CopyChunk>& chunks,
    BufR& diff_r, BufR& extra_r)
{
    for (const auto& c : chunks) {
        if (c.add_len > 0) {
            if ((c.new_off % 24) == 0 && (c.add_len % 24) == 0) {
                std::vector<uint8_t> rbuf(c.add_len, 0);
                apply_sparse_bytes_add(rbuf.data(), c.add_len, diff_r);
                size_t cnt = c.add_len / 24;
                for (size_t i = 0; i < cnt; ++i) {
                    uint8_t* p = pred + c.new_off + i * 24;
                    const uint8_t* r = rbuf.data() + i * 24;
                    wr32(p + 0, rd32(p + 0) + (uint32_t)zz_dec32(rd32(r + 0)));
                    for (int k = 4; k < 8; ++k) p[k] = (uint8_t)(p[k] + r[k]);
                    wr64(p + 8, rd64(p + 8) + (uint64_t)zz_dec64(rd64(r + 8)));
                    wr64(p + 16, rd64(p + 16) + (uint64_t)zz_dec64(rd64(r + 16)));
                }
            } else {
                apply_sparse_bytes_add(pred + c.new_off, c.add_len, diff_r);
            }
        }
        if (c.ext_len > 0) {
            const uint8_t* ep = extra_r.slice(c.ext_len);
            memcpy(pred + c.new_off + c.add_len, ep, c.ext_len);
        }
    }
}
