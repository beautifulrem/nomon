#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <lzma.h>
#include <string>
#include <sys/stat.h>
#include <unordered_map>
#include <vector>

namespace fs = std::filesystem;

static inline uint16_t read_u16_le(const uint8_t* p) { uint16_t v; memcpy(&v, p, 2); return v; }
static inline uint32_t read_u32_le(const uint8_t* p) { uint32_t v; memcpy(&v, p, 4); return v; }
static inline int32_t  read_i32_le(const uint8_t* p) { int32_t v;  memcpy(&v, p, 4); return v; }
static inline uint64_t read_u64_le(const uint8_t* p) { uint64_t v; memcpy(&v, p, 8); return v; }
static inline void write_u32_le(uint8_t* p, uint32_t v) { memcpy(p, &v, 4); }
static inline void write_i32_le(uint8_t* p, int32_t v)  { memcpy(p, &v, 4); }
static inline void write_u64_le(uint8_t* p, uint64_t v) { memcpy(p, &v, 8); }

static inline void put_uvarint(std::vector<uint8_t>& out, uint64_t v) {
    while (v >= 0x80) { out.push_back(uint8_t((v & 0x7F) | 0x80)); v >>= 7; }
    out.push_back(uint8_t(v));
}
static inline void put_svarint(std::vector<uint8_t>& out, int64_t v) {
    uint64_t u = (uint64_t(v) << 1) ^ uint64_t(v >> 63);
    put_uvarint(out, u);
}
static inline void put_str(std::vector<uint8_t>& out, const std::string& s) {
    put_uvarint(out, s.size());
    out.insert(out.end(), s.begin(), s.end());
}

static std::vector<uint8_t> read_file(const fs::path& p) {
    std::ifstream f(p, std::ios::binary | std::ios::ate);
    if (!f) { std::cerr << "Failed to open " << p << "\n"; std::exit(1); }
    std::streamsize sz = f.tellg();
    if (sz < 0) { std::cerr << "Failed to size " << p << "\n"; std::exit(1); }
    std::vector<uint8_t> buf(static_cast<size_t>(sz));
    f.seekg(0);
    if (sz > 0 && !f.read(reinterpret_cast<char*>(buf.data()), sz)) {
        std::cerr << "Failed to read " << p << "\n";
        std::exit(1);
    }
    return buf;
}

static std::vector<uint8_t> lzma_compress(const std::vector<uint8_t>& in, uint32_t preset, uint32_t pb) {
    if (in.empty()) return {};
    lzma_options_lzma opt;
    lzma_lzma_preset(&opt, preset);
    opt.pb = pb;
    if (in.size() < opt.dict_size) {
        uint32_t d = 4096;
        while (d < in.size() && d < opt.dict_size) d <<= 1;
        opt.dict_size = d;
    }
    lzma_filter filters[] = { {LZMA_FILTER_LZMA2, &opt}, {LZMA_VLI_UNKNOWN, nullptr} };
    lzma_stream strm = LZMA_STREAM_INIT;
    if (lzma_stream_encoder(&strm, filters, LZMA_CHECK_NONE) != LZMA_OK) std::exit(1);
    std::vector<uint8_t> out(in.size() + in.size() / 10 + 65536);
    strm.next_in = in.data();
    strm.avail_in = in.size();
    strm.next_out = out.data();
    strm.avail_out = out.size();
    while (true) {
        lzma_ret r = lzma_code(&strm, LZMA_FINISH);
        if (r == LZMA_STREAM_END) break;
        if (r != LZMA_OK) std::exit(1);
        if (strm.avail_out == 0) {
            size_t cur = out.size();
            out.resize(cur * 2);
            strm.next_out = out.data() + cur;
            strm.avail_out = cur;
        }
    }
    out.resize(strm.total_out);
    lzma_end(&strm);
    return out;
}

// ============================================================
// Generic bsdiff-style matcher returning Op list
// ============================================================
struct CopyOp {
    size_t dlen;
    size_t elen;
    int64_t seek;
    size_t old_off;
    size_t new_off;
};

static inline uint64_t hash16(const uint8_t* p) {
    uint64_t a = read_u64_le(p);
    uint64_t b = read_u64_le(p + 8);
    a ^= b * 0x9e3779b97f4a7c15ULL;
    a ^= a >> 33;
    a *= 0xff51afd7ed558ccdULL;
    a ^= a >> 33;
    return a;
}

static std::vector<CopyOp> match_bsdiff_ops(
    const uint8_t* old_data, size_t old_len,
    const uint8_t* new_data, size_t new_len,
    size_t unit = 1, size_t custom_stride = 0)
{
    std::vector<CopyOp> ops;
    if (new_len == 0) return ops;
    if (old_len < 16 || new_len < 16 || old_len < unit * 4 || new_len < unit * 4) {
        ops.push_back({0, new_len, 0, 0, 0});
        return ops;
    }

    const size_t K = std::max<size_t>(16, unit * 2);
    if (old_len < K || new_len < K) {
        ops.push_back({0, new_len, 0, 0, 0});
        return ops;
    }

    size_t stride = custom_stride;
    if (stride == 0) {
        if (unit > 1) stride = unit;
        else stride = (old_len > 32 * 1024 * 1024) ? 8 : (old_len > 4 * 1024 * 1024 ? 4 : 1);
    }
    const size_t n_slots = (old_len - K) / stride + 1;

    size_t hbits = 12;
    while ((size_t(1) << hbits) < n_slots && hbits < 24) ++hbits;
    const size_t hmask = (size_t(1) << hbits) - 1;

    std::vector<uint32_t> head(size_t(1) << hbits, 0);
    std::vector<uint32_t> prev(n_slots + 1, 0);

    for (size_t i = 0; i < n_slots; ++i) {
        size_t pos = i * stride;
        size_t h = hash16(old_data + pos) & hmask;
        prev[i + 1] = head[h];
        head[h] = uint32_t(i + 1);
    }

    auto match_len_fwd = [&](size_t op, size_t np) -> size_t {
        size_t maxl = std::min(old_len - op, new_len - np);
        size_t l = 0;
        while (l + 8 <= maxl && read_u64_le(old_data + op + l) == read_u64_le(new_data + np + l)) l += 8;
        while (l < maxl && old_data[op + l] == new_data[np + l]) ++l;
        if (unit > 1) l = (l / unit) * unit;
        return l;
    };

    size_t scan = 0, lastscan = 0, lastpos = 0;
    int64_t cur_offset = 0;

    auto emit_op = [&](size_t lenf, size_t elen, int64_t seek, size_t op_old, size_t op_new) {
        ops.push_back({lenf, elen, seek, op_old, op_new});
    };

    while (scan < new_len) {
        size_t oldscore = 0, best_pos = 0, best_len = 0, scsc = scan;

        while (scan < new_len) {
            best_len = 0;
            best_pos = 0;
            if (scan + K <= new_len) {
                // Check sticky cur_offset first
                int64_t expected_op = int64_t(scan) + cur_offset;
                if (expected_op >= 0 && size_t(expected_op) + K <= old_len) {
                    size_t cand = size_t(expected_op);
                    if (read_u64_le(old_data + cand) == read_u64_le(new_data + scan) &&
                        read_u64_le(old_data + cand + 8) == read_u64_le(new_data + scan + 8)) {
                        best_len = 16 + match_len_fwd(cand + 16, scan + 16);
                        if (unit > 1) best_len = (best_len / unit) * unit;
                        best_pos = cand;
                    }
                }
                if (best_len < 64) {
                    size_t h = hash16(new_data + scan) & hmask;
                    uint32_t idx = head[h];
                    int steps = 0;
                    const int MAX_STEPS = 48;
                    uint64_t best_dist = UINT64_MAX;
                    if (best_len > 0) best_dist = 0;
                    while (idx != 0 && steps < MAX_STEPS) {
                        size_t cand = size_t(idx - 1) * stride;
                        if (read_u64_le(old_data + cand) == read_u64_le(new_data + scan) &&
                            read_u64_le(old_data + cand + 8) == read_u64_le(new_data + scan + 8)) {
                            size_t l = 16 + match_len_fwd(cand + 16, scan + 16);
                            if (unit > 1) l = (l / unit) * unit;
                            uint64_t dist = uint64_t(std::llabs(int64_t(cand) - expected_op));
                            if (l > best_len || (l == best_len && dist < best_dist)) {
                                best_len = l;
                                best_pos = cand;
                                best_dist = dist;
                                if (l >= 256 && dist < 65536) break;
                            }
                        }
                        idx = prev[idx];
                        ++steps;
                    }
                }
            }

            size_t end_sc = std::min(new_len, scan + std::max<size_t>(best_len, unit));
            for (; scsc < end_sc; ++scsc) {
                int64_t op = int64_t(scsc) + cur_offset;
                if (op >= 0 && size_t(op) < old_len && old_data[op] == new_data[scsc]) ++oldscore;
            }

            if ((best_len == oldscore && best_len != 0) || (best_len > oldscore + std::max<size_t>(8, unit * 2))) {
                break;
            }

            for (size_t u = 0; u < unit && scan < new_len; ++u, ++scan) {
                int64_t op = int64_t(scan) + cur_offset;
                if (op >= 0 && size_t(op) < old_len && old_data[op] == new_data[scan]) --oldscore;
            }
        }

        if (best_len != oldscore || scan == new_len) {
            size_t lenf = 0;
            {
                int64_t s = 0, Sf = 0;
                size_t limit = std::min(scan - lastscan, old_len - lastpos);
                if (unit > 1) limit = (limit / unit) * unit;
                for (size_t i = 0; i < limit; i += unit) {
                    size_t eq = 0;
                    for (size_t u = 0; u < unit; ++u) eq += (old_data[lastpos + i + u] == new_data[lastscan + i + u]);
                    s += int64_t(eq);
                    if (s * 2 - int64_t(i + unit) > Sf * 2 - int64_t(lenf)) {
                        Sf = s;
                        lenf = i + unit;
                    }
                }
            }
            size_t lenb = 0;
            if (scan < new_len) {
                int64_t s = 0, Sb = 0;
                size_t limit = std::min(scan - lastscan, best_pos);
                if (unit > 1) limit = (limit / unit) * unit;
                for (size_t i = unit; i <= limit; i += unit) {
                    size_t eq = 0;
                    for (size_t u = 0; u < unit; ++u) eq += (old_data[best_pos - i + u] == new_data[scan - i + u]);
                    s += int64_t(eq);
                    if (s * 2 - int64_t(i) > Sb * 2 - int64_t(lenb)) {
                        Sb = s;
                        lenb = i;
                    }
                }
            }
            if (lastscan + lenf > scan - lenb) {
                size_t overlap = (lastscan + lenf) - (scan - lenb);
                int64_t s = 0, Ss = 0;
                size_t lens = 0;
                for (size_t i = 0; i < overlap; i += unit) {
                    for (size_t u = 0; u < unit; ++u) {
                        if (new_data[lastscan + lenf - overlap + i + u] == old_data[lastpos + lenf - overlap + i + u]) ++s;
                        if (new_data[lastscan + lenf - overlap + i + u] == old_data[best_pos - lenb + i + u]) --s;
                    }
                    if (s > Ss) { Ss = s; lens = i + unit; }
                }
                lenf += lens - overlap;
                lenb -= lens;
            }

            size_t extra_len = (scan - lenb) - (lastscan + lenf);
            int64_t seek_delta = (scan == new_len) ? 0 : (int64_t(best_pos - lenb) - int64_t(lastpos + lenf));
            emit_op(lenf, extra_len, seek_delta, lastpos, lastscan);

            lastscan = scan - lenb;
            lastpos = best_pos - lenb;
            cur_offset = int64_t(best_pos) - int64_t(scan);
        }
        if (scan < new_len) {
            scan += (best_len > 0 ? best_len : unit);
            if (scan > new_len) scan = new_len;
        }
    }

    if (lastscan < new_len) {
        size_t lenf = 0;
        {
            int64_t s = 0, Sf = 0;
            size_t limit = std::min(new_len - lastscan, old_len - lastpos);
            if (unit > 1) limit = (limit / unit) * unit;
            for (size_t i = 0; i < limit; i += unit) {
                size_t eq = 0;
                for (size_t u = 0; u < unit; ++u) eq += (old_data[lastpos + i + u] == new_data[lastscan + i + u]);
                s += int64_t(eq);
                if (s * 2 - int64_t(i + unit) > Sf * 2 - int64_t(lenf)) {
                    Sf = s;
                    lenf = i + unit;
                }
            }
        }
        size_t extra_len = (new_len - lastscan) - lenf;
        emit_op(lenf, extra_len, 0, lastpos, lastscan);
    }
    return ops;
}

static void write_ops_ctrl(const std::vector<CopyOp>& ops, std::vector<uint8_t>& ctrl) {
    for (const auto& op : ops) {
        put_uvarint(ctrl, op.dlen);
        put_uvarint(ctrl, op.elen);
        put_svarint(ctrl, op.seek);
    }
}

static void emit_raw_diff(
    const uint8_t* old_data, const uint8_t* new_data,
    const std::vector<CopyOp>& ops,
    std::vector<uint8_t>& diff_out, std::vector<uint8_t>& extra_out)
{
    for (const auto& op : ops) {
        for (size_t i = 0; i < op.dlen; ++i) {
            diff_out.push_back(uint8_t(new_data[op.new_off + i] - old_data[op.old_off + i]));
        }
        if (op.elen > 0) {
            extra_out.insert(extra_out.end(), new_data + op.new_off + op.dlen, new_data + op.new_off + op.dlen + op.elen);
        }
    }
}

static void emit_pred_diff(
    const uint8_t* pred_data, const uint8_t* new_data,
    const std::vector<CopyOp>& ops,
    std::vector<uint8_t>& diff_out, std::vector<uint8_t>& extra_out)
{
    for (const auto& op : ops) {
        for (size_t i = 0; i < op.dlen; ++i) {
            diff_out.push_back(uint8_t(new_data[op.new_off + i] - pred_data[op.new_off + i]));
        }
        if (op.elen > 0) {
            extra_out.insert(extra_out.end(), new_data + op.new_off + op.dlen, new_data + op.new_off + op.dlen + op.elen);
        }
    }
}

// ============================================================
// Interval Address Map (identical in pack and unpack)
// ============================================================
struct Interval {
    uint64_t start;
    uint64_t end;
    int64_t delta;
};

struct AddrMap {
    struct SecRegion {
        uint64_t old_va;
        uint64_t old_end;
        int64_t coarse_delta;
        std::vector<Interval> fine;
    };
    std::vector<SecRegion> secs;

    void add_sec(uint64_t old_va, uint64_t old_sz, int64_t coarse_delta) {
        if (old_sz == 0) return;
        secs.push_back({old_va, old_va + old_sz, coarse_delta, {}});
    }

    void finalize_secs() {
        std::sort(secs.begin(), secs.end(), [](const SecRegion& a, const SecRegion& b) {
            return a.old_va < b.old_va;
        });
    }

    void add_fine(uint64_t old_va, uint64_t len, int64_t delta) {
        if (len == 0) return;
        auto it = std::upper_bound(secs.begin(), secs.end(), old_va,
            [](uint64_t v, const SecRegion& r) { return v < r.old_va; });
        if (it == secs.begin()) return;
        --it;
        if (old_va < it->old_end) {
            it->fine.push_back({old_va, old_va + len, delta});
        }
    }

    void finalize_fine() {
        for (auto& s : secs) {
            std::sort(s.fine.begin(), s.fine.end(), [](const Interval& a, const Interval& b) {
                return a.start != b.start ? a.start < b.start : a.end > b.end;
            });
            std::vector<Interval> clean;
            clean.reserve(s.fine.size());
            for (const auto& iv : s.fine) {
                if (!clean.empty() && iv.end <= clean.back().end) continue;
                clean.push_back(iv);
            }
            s.fine.swap(clean);
        }
    }

    uint64_t map(uint64_t old_va) const {
        if (secs.empty()) return old_va;
        auto it = std::upper_bound(secs.begin(), secs.end(), old_va,
            [](uint64_t v, const SecRegion& r) { return v < r.old_va; });
        if (it == secs.begin()) return old_va;
        --it;
        if (old_va > it->old_end + 64) return old_va; // allow slightly past end (e.g. end-of-section symbol)
        const auto& f = it->fine;
        if (f.empty()) return uint64_t(int64_t(old_va) + it->coarse_delta);
        auto fit = std::upper_bound(f.begin(), f.end(), old_va,
            [](uint64_t v, const Interval& iv) { return v < iv.start; });
        if (fit != f.begin()) {
            auto prev = fit - 1;
            if (old_va < prev->end) return uint64_t(int64_t(old_va) + prev->delta);
            // In a gap between prev->end and fit->start: pick closer
            uint64_t d_prev = old_va - prev->end;
            if (fit != f.end()) {
                uint64_t d_next = fit->start - old_va;
                if (d_next < d_prev && d_next <= 4096) return uint64_t(int64_t(old_va) + fit->delta);
            }
            if (d_prev <= 4096) return uint64_t(int64_t(old_va) + prev->delta);
        } else if (fit != f.end() && fit->start - old_va <= 4096) {
            return uint64_t(int64_t(old_va) + fit->delta);
        }
        return uint64_t(int64_t(old_va) + it->coarse_delta);
    }
};

// ============================================================
// ARM64 Helpers (Normalization & Prediction)
// ============================================================
static inline int64_t sext(uint32_t v, int bits) {
    int sh = 32 - bits;
    return int64_t(int32_t(v << sh) >> sh);
}

static inline int ldst_uoff_scale(uint32_t insn) {
    uint32_t size = (insn >> 30) & 3;
    uint32_t V = (insn >> 26) & 1;
    uint32_t opc = (insn >> 22) & 3;
    if (V == 1 && size == 0 && (opc & 2)) return 4;
    return int(size);
}

static inline bool is_add_imm_s0(uint32_t insn) { return (insn & 0xFFC00000u) == 0x91000000u; }
static inline bool is_ldst_uoff(uint32_t insn)  { return (insn & 0x3B000000u) == 0x39000000u; }
static inline bool is_ldst_load(uint32_t insn)  {
    uint32_t opc = (insn >> 22) & 3;
    uint32_t V = (insn >> 26) & 1;
    if (V == 0) return opc != 0;
    return (opc & 1) != 0;
}
static inline bool is_adrp(uint32_t insn)       { return (insn & 0x9F000000u) == 0x90000000u; }
static inline bool is_adr(uint32_t insn)        { return (insn & 0x9F000000u) == 0x10000000u; }
static inline bool is_b_bl(uint32_t insn)       { return (insn & 0x7C000000u) == 0x14000000u; }
static inline bool is_bcond(uint32_t insn)      { return (insn & 0xFF000010u) == 0x54000000u; }
static inline bool is_cbz(uint32_t insn)        { return (insn & 0x7E000000u) == 0x34000000u; }
static inline bool is_ldrlit(uint32_t insn)     { return (insn & 0x3B000000u) == 0x18000000u; }
static inline bool is_tbz(uint32_t insn)        { return (insn & 0x7E000000u) == 0x36000000u; }
static inline bool is_call_or_ret(uint32_t insn){
    return (insn & 0xFC000000u) == 0x94000000u || // BL
           (insn & 0xFFFFFC1Fu) == 0xD63F0000u || // BLR
           (insn & 0xFFFFFC1Fu) == 0xD65F0000u || // RET
           (insn & 0xFC000000u) == 0x14000000u;   // B
}

static std::vector<uint8_t> normalize_arm64(const uint8_t* data, size_t len) {
    std::vector<uint8_t> norm(data, data + len);
    bool adrp_reg[32] = {};
    for (size_t off = 0; off + 4 <= len; off += 4) {
        uint32_t insn = read_u32_le(data + off);
        uint32_t n = insn;
        if (is_b_bl(insn)) {
            n &= 0xFC000000u;
            memset(adrp_reg, 0, sizeof(adrp_reg));
        } else if (is_bcond(insn) || is_cbz(insn) || is_ldrlit(insn)) {
            n &= 0xFF00001Fu;
        } else if (is_tbz(insn)) {
            n &= 0xFFF8001Fu;
        } else if (is_adr(insn)) {
            n &= 0x9F00001Fu;
            adrp_reg[insn & 31] = false;
        } else if (is_adrp(insn)) {
            n &= 0x9F00001Fu;
            adrp_reg[insn & 31] = true;
        } else if (is_add_imm_s0(insn)) {
            uint32_t rn = (insn >> 5) & 31, rd = insn & 31;
            if (rn < 31 && adrp_reg[rn]) n &= ~0x003FFC00u;
            if (rd < 31) adrp_reg[rd] = false;
        } else if (is_ldst_uoff(insn)) {
            uint32_t rn = (insn >> 5) & 31, rt = insn & 31;
            uint32_t V = (insn >> 26) & 1;
            if (rn < 31 && adrp_reg[rn]) n &= ~0x003FFC00u;
            if (V == 0 && is_ldst_load(insn) && rt < 31) adrp_reg[rt] = false;
        } else if (is_call_or_ret(insn)) {
            memset(adrp_reg, 0, sizeof(adrp_reg));
        }
        write_u32_le(norm.data() + off, n);
    }
    return norm;
}

static void predict_arm64_text(
    const uint8_t* old_sec, uint64_t old_va,
    uint8_t* pred, uint64_t new_va,
    const std::vector<CopyOp>& ops,
    const AddrMap& M)
{
    struct AdrpState { bool valid; uint64_t old_page; uint64_t new_page; };
    for (const auto& op : ops) {
        if (op.dlen == 0) continue;
        memcpy(pred + op.new_off, old_sec + op.old_off, op.dlen);
        if ((op.old_off & 3) != 0 || (op.new_off & 3) != 0) continue;
        AdrpState reg[32] = {};
        size_t n_insns = op.dlen / 4;
        for (size_t i = 0; i < n_insns; ++i) {
            size_t k = i * 4;
            uint32_t insn = read_u32_le(old_sec + op.old_off + k);
            uint64_t old_pc = old_va + op.old_off + k;
            uint64_t new_pc = new_va + op.new_off + k;
            uint32_t out_insn = insn;

            if (is_b_bl(insn)) {
                int64_t imm = sext(insn & 0x03FFFFFFu, 26);
                uint64_t new_tgt = M.map(uint64_t(int64_t(old_pc) + imm * 4));
                int64_t nimm = (int64_t(new_tgt) - int64_t(new_pc)) >> 2;
                if (nimm >= -(1 << 25) && nimm < (1 << 25)) {
                    out_insn = (insn & 0xFC000000u) | (uint32_t(nimm) & 0x03FFFFFFu);
                }
                memset(reg, 0, sizeof(reg));
            } else if (is_bcond(insn) || is_cbz(insn) || is_ldrlit(insn)) {
                int64_t imm = sext((insn >> 5) & 0x7FFFFu, 19);
                uint64_t new_tgt = M.map(uint64_t(int64_t(old_pc) + imm * 4));
                int64_t nimm = (int64_t(new_tgt) - int64_t(new_pc)) >> 2;
                if (nimm >= -(1 << 18) && nimm < (1 << 18)) {
                    out_insn = (insn & 0xFF00001Fu) | ((uint32_t(nimm) & 0x7FFFFu) << 5);
                }
            } else if (is_tbz(insn)) {
                int64_t imm = sext((insn >> 5) & 0x3FFFu, 14);
                uint64_t new_tgt = M.map(uint64_t(int64_t(old_pc) + imm * 4));
                int64_t nimm = (int64_t(new_tgt) - int64_t(new_pc)) >> 2;
                if (nimm >= -(1 << 13) && nimm < (1 << 13)) {
                    out_insn = (insn & 0xFFF8001Fu) | ((uint32_t(nimm) & 0x3FFFu) << 5);
                }
            } else if (is_adr(insn)) {
                uint32_t raw = (((insn >> 5) & 0x7FFFFu) << 2) | ((insn >> 29) & 3u);
                int64_t imm = sext(raw, 21);
                uint64_t new_tgt = M.map(uint64_t(int64_t(old_pc) + imm));
                int64_t nimm = int64_t(new_tgt) - int64_t(new_pc);
                if (nimm >= -(1 << 20) && nimm < (1 << 20)) {
                    uint32_t u = uint32_t(nimm) & 0x1FFFFFu;
                    out_insn = (insn & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
                }
                reg[insn & 31].valid = false;
            } else if (is_adrp(insn)) {
                uint32_t rd = insn & 31;
                uint32_t raw = (((insn >> 5) & 0x7FFFFu) << 2) | ((insn >> 29) & 3u);
                int64_t imm = sext(raw, 21);
                uint64_t old_page = (old_pc & ~4095ULL) + uint64_t(imm << 12);
                uint64_t old_tgt = old_page;
                // Look ahead for paired ADD/LDR/STR using rd
                size_t lim = std::min(n_insns, i + 32);
                for (size_t j = i + 1; j < lim; ++j) {
                    uint32_t c = read_u32_le(old_sec + op.old_off + j * 4);
                    if (is_add_imm_s0(c) && ((c >> 5) & 31) == rd) {
                        old_tgt = old_page + ((c >> 10) & 0xFFFu);
                        break;
                    }
                    if (is_ldst_uoff(c) && ((c >> 5) & 31) == rd) {
                        int sc = ldst_uoff_scale(c);
                        old_tgt = old_page + (((c >> 10) & 0xFFFu) << sc);
                        break;
                    }
                    if (is_call_or_ret(c)) break;
                    if (is_adrp(c) && (c & 31) == rd) break;
                }
                uint64_t new_tgt = M.map(old_tgt);
                uint64_t new_page = new_tgt & ~4095ULL;
                int64_t npage_off = (int64_t(new_page) - int64_t(new_pc & ~4095ULL)) >> 12;
                if (npage_off >= -(1 << 20) && npage_off < (1 << 20)) {
                    uint32_t u = uint32_t(npage_off) & 0x1FFFFFu;
                    out_insn = (insn & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
                }
                if (rd < 31) reg[rd] = {true, old_page, new_page};
            } else if (is_add_imm_s0(insn)) {
                uint32_t rn = (insn >> 5) & 31, rd = insn & 31;
                if (rn < 31 && reg[rn].valid) {
                    uint64_t old_tgt = reg[rn].old_page + ((insn >> 10) & 0xFFFu);
                    uint64_t new_tgt = M.map(old_tgt);
                    if ((new_tgt & ~4095ULL) == reg[rn].new_page) {
                        out_insn = (insn & ~0x003FFC00u) | (uint32_t(new_tgt & 0xFFFu) << 10);
                    }
                }
                if (rd < 31) reg[rd].valid = false;
            } else if (is_ldst_uoff(insn)) {
                uint32_t rn = (insn >> 5) & 31, rt = insn & 31;
                uint32_t V = (insn >> 26) & 1;
                if (rn < 31 && reg[rn].valid) {
                    int sc = ldst_uoff_scale(insn);
                    uint64_t old_tgt = reg[rn].old_page + (((insn >> 10) & 0xFFFu) << sc);
                    uint64_t new_tgt = M.map(old_tgt);
                    if ((new_tgt & ~4095ULL) == reg[rn].new_page && ((new_tgt & ((1ULL << sc) - 1)) == 0)) {
                        uint32_t lo = uint32_t((new_tgt & 0xFFFu) >> sc);
                        out_insn = (insn & ~0x003FFC00u) | (lo << 10);
                    }
                }
                if (V == 0 && is_ldst_load(insn) && rt < 31) reg[rt].valid = false;
            } else if (is_call_or_ret(insn)) {
                memset(reg, 0, sizeof(reg));
            }
            write_u32_le(pred + op.new_off + k, out_insn);
        }
    }
}

// ============================================================
// RELR & EH_FRAME & SYMTAB Helpers
// ============================================================
static std::vector<uint64_t> decode_relr(const uint8_t* data, size_t len) {
    std::vector<uint64_t> addrs;
    uint64_t where = 0;
    for (size_t off = 0; off + 8 <= len; off += 8) {
        uint64_t ent = read_u64_le(data + off);
        if ((ent & 1) == 0) {
            where = ent;
            addrs.push_back(where);
            where += 8;
        } else {
            uint64_t bits = ent >> 1;
            for (int b = 0; b < 63; ++b) {
                if ((bits >> b) & 1) addrs.push_back(where + uint64_t(b) * 8);
            }
            where += 63 * 8;
        }
    }
    std::sort(addrs.begin(), addrs.end());
    return addrs;
}

static std::vector<uint8_t> normalize_relr_sec(
    const uint8_t* sec, size_t len, uint64_t sec_va, const std::vector<uint64_t>& relocs)
{
    std::vector<uint8_t> norm(sec, sec + len);
    auto it = std::lower_bound(relocs.begin(), relocs.end(), sec_va);
    while (it != relocs.end() && *it + 8 <= sec_va + len) {
        memset(norm.data() + (*it - sec_va), 0, 8);
        ++it;
    }
    return norm;
}

static void predict_relr_sec(
    const uint8_t* old_sec, uint64_t old_va,
    uint8_t* pred, uint64_t new_va,
    const std::vector<CopyOp>& ops,
    const std::vector<uint64_t>& new_relocs,
    const AddrMap& M)
{
    for (const auto& op : ops) {
        if (op.dlen == 0) continue;
        memcpy(pred + op.new_off, old_sec + op.old_off, op.dlen);
        uint64_t seg_start = new_va + op.new_off;
        uint64_t seg_end = seg_start + op.dlen;
        auto it = std::lower_bound(new_relocs.begin(), new_relocs.end(), seg_start);
        while (it != new_relocs.end() && *it + 8 <= seg_end) {
            size_t rel = size_t(*it - seg_start);
            uint64_t old_ptr = read_u64_le(old_sec + op.old_off + rel);
            uint64_t new_ptr = M.map(old_ptr);
            write_u64_le(pred + op.new_off + rel, new_ptr);
            ++it;
        }
    }
}

static std::vector<size_t> parse_eh_fdes(const uint8_t* data, size_t len) {
    std::vector<size_t> fdes;
    size_t pos = 0;
    while (pos + 4 <= len) {
        uint32_t l = read_u32_le(data + pos);
        if (l == 0 || l == 0xFFFFFFFFu || pos + 4 + l > len) break;
        if (l >= 8 && read_u32_le(data + pos + 4) != 0) {
            fdes.push_back(pos);
        }
        pos += 4 + l;
    }
    return fdes;
}

static std::vector<uint8_t> normalize_eh_frame(const uint8_t* data, size_t len) {
    std::vector<uint8_t> norm(data, data + len);
    auto fdes = parse_eh_fdes(data, len);
    for (size_t off : fdes) {
        if (off + 12 <= len) memset(norm.data() + off + 4, 0, 8);
    }
    return norm;
}

static void predict_eh_frame(
    const uint8_t* old_sec, size_t old_len, uint64_t old_va,
    uint8_t* pred, uint64_t new_va,
    const std::vector<CopyOp>& ops,
    const AddrMap& M)
{
    auto old_fdes = parse_eh_fdes(old_sec, old_len);
    for (const auto& op : ops) {
        if (op.dlen == 0) continue;
        memcpy(pred + op.new_off, old_sec + op.old_off, op.dlen);
        auto it = std::lower_bound(old_fdes.begin(), old_fdes.end(), op.old_off);
        while (it != old_fdes.end() && *it + 12 <= op.old_off + op.dlen) {
            size_t o_off = *it;
            size_t n_off = op.new_off + (o_off - op.old_off);
            uint32_t old_cie_ptr = read_u32_le(old_sec + o_off + 4);
            uint64_t old_cie_va = old_va + o_off + 4 - old_cie_ptr;
            uint64_t new_cie_va = M.map(old_cie_va);
            write_u32_le(pred + n_off + 4, uint32_t((new_va + n_off + 4) - new_cie_va));

            int32_t old_pc_rel = read_i32_le(old_sec + o_off + 8);
            uint64_t old_pc_va = uint64_t(int64_t(old_va + o_off + 8) + old_pc_rel);
            uint64_t new_pc_va = M.map(old_pc_va);
            write_i32_le(pred + n_off + 8, int32_t(int64_t(new_pc_va) - int64_t(new_va + n_off + 8)));
            ++it;
        }
    }
}

static std::vector<uint8_t> build_eh_frame_hdr(
    const uint8_t* eh_data, size_t eh_len, uint64_t eh_va, uint64_t hdr_va)
{
    auto fdes = parse_eh_fdes(eh_data, eh_len);
    std::vector<std::pair<int32_t, int32_t>> tbl;
    tbl.reserve(fdes.size());
    for (size_t off : fdes) {
        int32_t pc_rel = read_i32_le(eh_data + off + 8);
        int64_t pc_va = int64_t(eh_va + off + 8) + pc_rel;
        int64_t fde_va = int64_t(eh_va + off);
        tbl.push_back({int32_t(pc_va - int64_t(hdr_va)), int32_t(fde_va - int64_t(hdr_va))});
    }
    std::sort(tbl.begin(), tbl.end());
    std::vector<uint8_t> out(12 + tbl.size() * 8);
    out[0] = 1; out[1] = 0x1b; out[2] = 0x03; out[3] = 0x3b;
    write_i32_le(out.data() + 4, int32_t(int64_t(eh_va) - int64_t(hdr_va + 4)));
    write_i32_le(out.data() + 8, int32_t(tbl.size()));
    for (size_t i = 0; i < tbl.size(); ++i) {
        write_i32_le(out.data() + 12 + i * 8, tbl[i].first);
        write_i32_le(out.data() + 12 + i * 8 + 4, tbl[i].second);
    }
    return out;
}

static std::vector<uint8_t> hash_symtab(const uint8_t* sym, size_t sym_len, const uint8_t* str, size_t str_len) {
    size_t n = sym_len / 24;
    std::vector<uint8_t> tok(n * 8);
    for (size_t i = 0; i < n; ++i) {
        const uint8_t* e = sym + i * 24;
        uint32_t st_name = read_u32_le(e);
        uint64_t h = 14695981039346656037ULL;
        h ^= uint64_t(e[4]) | (uint64_t(e[5]) << 8) | (uint64_t(read_u16_le(e + 6)) << 16);
        h *= 1099511628211ULL;
        if (st_name < str_len) {
            for (size_t p = st_name; p < str_len && str[p] != 0; ++p) {
                h ^= str[p];
                h *= 1099511628211ULL;
            }
        }
        write_u64_le(tok.data() + i * 8, h);
    }
    return tok;
}

static void predict_symtab(
    const uint8_t* old_sym,
    uint8_t* pred,
    const std::vector<CopyOp>& ops,
    const AddrMap& S,
    const AddrMap& M)
{
    for (const auto& op : ops) {
        if (op.dlen == 0) continue;
        memcpy(pred + op.new_off, old_sym + op.old_off, op.dlen);
        if ((op.old_off % 24) != 0 || (op.new_off % 24) != 0) continue;
        for (size_t k = 0; k + 24 <= op.dlen; k += 24) {
            const uint8_t* oe = old_sym + op.old_off + k;
            uint8_t* pe = pred + op.new_off + k;
            uint32_t old_name = read_u32_le(oe);
            if (old_name != 0) write_u32_le(pe, uint32_t(S.map(old_name)));
            uint16_t shndx = read_u16_le(oe + 6);
            uint64_t old_val = read_u64_le(oe + 8);
            if (old_val != 0 && shndx != 0 && shndx < 0xFF00) {
                write_u64_le(pe + 8, M.map(old_val));
            }
        }
    }
}

// ============================================================
// ELF64 Parsing
// ============================================================
struct ElfSec {
    std::string name;
    uint32_t type;
    uint64_t flags;
    uint64_t addr;
    uint64_t offset;
    uint64_t size;
};

static bool parse_elf64_aarch64(const std::vector<uint8_t>& data, std::vector<ElfSec>& all_secs, std::vector<ElfSec>& file_secs) {
    if (data.size() < 64) return false;
    if (memcmp(data.data(), "\x7f""ELF\x02\x01", 6) != 0) return false;
    uint16_t machine = read_u16_le(data.data() + 18);
    if (machine != 183) return false;
    uint64_t shoff = read_u64_le(data.data() + 40);
    uint16_t shentsize = read_u16_le(data.data() + 58);
    uint16_t shnum = read_u16_le(data.data() + 60);
    uint16_t shstrndx = read_u16_le(data.data() + 62);
    if (shentsize < 64 || shnum == 0 || shstrndx >= shnum) return false;
    if (shoff > data.size() || uint64_t(shnum) * shentsize > data.size() - shoff) return false;

    const uint8_t* shstr_hdr = data.data() + shoff + uint64_t(shstrndx) * shentsize;
    uint64_t shstr_off = read_u64_le(shstr_hdr + 24);
    uint64_t shstr_sz = read_u64_le(shstr_hdr + 32);
    if (shstr_off > data.size() || shstr_sz > data.size() - shstr_off) return false;

    all_secs.clear();
    file_secs.clear();
    for (uint16_t i = 0; i < shnum; ++i) {
        const uint8_t* h = data.data() + shoff + uint64_t(i) * shentsize;
        uint32_t noff = read_u32_le(h);
        ElfSec s;
        if (noff < shstr_sz) {
            size_t end = noff;
            while (end < shstr_sz && data[shstr_off + end] != 0) ++end;
            s.name.assign(reinterpret_cast<const char*>(data.data() + shstr_off + noff), end - noff);
        }
        s.type = read_u32_le(h + 4);
        s.flags = read_u64_le(h + 8);
        s.addr = read_u64_le(h + 16);
        s.offset = read_u64_le(h + 24);
        s.size = read_u64_le(h + 32);
        all_secs.push_back(s);
        if (s.type != 8 && s.size > 0) { // not SHT_NOBITS
            if (s.offset > data.size() || s.size > data.size() - s.offset) return false;
            file_secs.push_back(s);
        }
    }
    std::sort(file_secs.begin(), file_secs.end(), [](const ElfSec& a, const ElfSec& b) {
        return a.offset < b.offset;
    });
    for (size_t i = 1; i < file_secs.size(); ++i) {
        if (file_secs[i - 1].offset + file_secs[i - 1].size > file_secs[i].offset) return false;
    }
    return true;
}

static std::vector<uint8_t> collect_gaps(const std::vector<uint8_t>& data, const std::vector<ElfSec>& file_secs) {
    std::vector<uint8_t> gaps;
    size_t cur = 0;
    for (const auto& s : file_secs) {
        if (s.offset > cur) gaps.insert(gaps.end(), data.data() + cur, data.data() + s.offset);
        cur = size_t(s.offset + s.size);
    }
    if (cur < data.size()) gaps.insert(gaps.end(), data.data() + cur, data.data() + data.size());
    return gaps;
}

// ============================================================
// ZIP / Mozilla Optimized omni.ja Parsing
// ============================================================
struct ZipEntry {
    std::string name;
    uint16_t ver_m, ver_n, flags, method, mtime, mdate, iattr;
    uint32_t crc, csize, usize, eattr, lhoff;
    size_t data_off;
};

struct ZipArchive {
    int layout = -1; // 0=standard, 1=mozilla_opt
    uint32_t preload = 0;
    bool has_mid_eocd = false;
    std::vector<ZipEntry> entries;
};

static bool parse_zip(const std::vector<uint8_t>& data, ZipArchive& z) {
    if (data.size() < 22) return false;
    size_t eocd = data.size() - 22;
    if (memcmp(data.data() + eocd, "PK\x05\x06", 4) != 0) return false;
    uint16_t disk = read_u16_le(data.data() + eocd + 4);
    uint16_t cd_disk = read_u16_le(data.data() + eocd + 6);
    uint16_t ent_disk = read_u16_le(data.data() + eocd + 8);
    uint16_t entries = read_u16_le(data.data() + eocd + 10);
    uint32_t cd_size = read_u32_le(data.data() + eocd + 12);
    uint32_t cd_off = read_u32_le(data.data() + eocd + 16);
    uint16_t comm_len = read_u16_le(data.data() + eocd + 20);
    if (disk != 0 || cd_disk != 0 || ent_disk != entries || comm_len != 0) return false;
    if (uint64_t(cd_off) + cd_size > eocd) return false;

    z.entries.clear();
    z.entries.reserve(entries);
    size_t pos = cd_off;
    for (uint16_t i = 0; i < entries; ++i) {
        if (pos + 46 > cd_off + cd_size) return false;
        if (memcmp(data.data() + pos, "PK\x01\x02", 4) != 0) return false;
        ZipEntry e;
        e.ver_m = read_u16_le(data.data() + pos + 4);
        e.ver_n = read_u16_le(data.data() + pos + 6);
        e.flags = read_u16_le(data.data() + pos + 8);
        e.method = read_u16_le(data.data() + pos + 10);
        e.mtime = read_u16_le(data.data() + pos + 12);
        e.mdate = read_u16_le(data.data() + pos + 14);
        e.crc = read_u32_le(data.data() + pos + 16);
        e.csize = read_u32_le(data.data() + pos + 20);
        e.usize = read_u32_le(data.data() + pos + 24);
        uint16_t nlen = read_u16_le(data.data() + pos + 28);
        uint16_t elen = read_u16_le(data.data() + pos + 30);
        uint16_t clen = read_u16_le(data.data() + pos + 32);
        uint16_t dstart = read_u16_le(data.data() + pos + 34);
        e.iattr = read_u16_le(data.data() + pos + 36);
        e.eattr = read_u32_le(data.data() + pos + 38);
        e.lhoff = read_u32_le(data.data() + pos + 42);
        if (elen != 0 || clen != 0 || dstart != 0) return false;
        if (pos + 46 + nlen > cd_off + cd_size) return false;
        e.name.assign(reinterpret_cast<const char*>(data.data() + pos + 46), nlen);
        pos += 46 + nlen;
        z.entries.push_back(std::move(e));
    }
    if (pos != cd_off + cd_size) return false;

    size_t cur = 0;
    if (cd_off == 4) {
        z.layout = 1;
        z.preload = read_u32_le(data.data());
        cur = cd_off + cd_size;
        if (cur + 22 <= eocd && memcmp(data.data() + cur, data.data() + eocd, 22) == 0) {
            z.has_mid_eocd = true;
            cur += 22;
        } else {
            z.has_mid_eocd = false;
        }
    } else {
        z.layout = 0;
        cur = 0;
    }

    for (auto& e : z.entries) {
        if (e.lhoff != cur) return false;
        if (cur + 30 + e.name.size() + e.csize > eocd) return false;
        const uint8_t* lh = data.data() + cur;
        if (memcmp(lh, "PK\x03\x04", 4) != 0) return false;
        if (read_u16_le(lh + 4) != e.ver_n || read_u16_le(lh + 6) != e.flags ||
            read_u16_le(lh + 8) != e.method || read_u16_le(lh + 10) != e.mtime ||
            read_u16_le(lh + 12) != e.mdate || read_u32_le(lh + 14) != e.crc ||
            read_u32_le(lh + 18) != e.csize || read_u32_le(lh + 22) != e.usize ||
            read_u16_le(lh + 26) != e.name.size() || read_u16_le(lh + 28) != 0) return false;
        if (memcmp(lh + 30, e.name.data(), e.name.size()) != 0) return false;
        e.data_off = cur + 30 + e.name.size();
        cur = e.data_off + e.csize;
    }
    if (z.layout == 1) {
        return cur == eocd;
    } else {
        return cur == cd_off && cd_off + cd_size == eocd;
    }
}

// ============================================================
// Global Streams
// ============================================================
struct Streams {
    std::vector<uint8_t> meta;
    std::vector<uint8_t> ctrl;
    std::vector<uint8_t> diff_gen;
    std::vector<uint8_t> diff_text;
    std::vector<uint8_t> diff_data;
    std::vector<uint8_t> extra;
};

struct FileEntry {
    std::string rel;
    fs::path full;
    uint16_t mode;
    bool is_symlink = false;
    std::string symlink_target;
};

static void scan_dir(const fs::path& root, std::vector<FileEntry>& files, std::vector<std::string>& empty_dirs) {
    std::vector<fs::path> dirs{root};
    for (size_t idx = 0; idx < dirs.size(); ++idx) {
        fs::path d = dirs[idx];
        bool has_child = false;
        for (const auto& ent : fs::directory_iterator(d)) {
            has_child = true;
            fs::path p = ent.path();
            struct stat st;
            if (lstat(p.c_str(), &st) != 0) continue;
            if (S_ISDIR(st.st_mode)) {
                dirs.push_back(p);
            } else if (S_ISLNK(st.st_mode)) {
                FileEntry fe{fs::relative(p, root).generic_string(), p, uint16_t(st.st_mode & 07777), true, fs::read_symlink(p).string()};
                files.push_back(std::move(fe));
            } else if (S_ISREG(st.st_mode)) {
                FileEntry fe{fs::relative(p, root).generic_string(), p, uint16_t(st.st_mode & 07777), false, ""};
                files.push_back(std::move(fe));
            }
        }
        if (!has_child && d != root) empty_dirs.push_back(fs::relative(d, root).generic_string());
    }
    std::sort(files.begin(), files.end(), [](const FileEntry& a, const FileEntry& b) { return a.rel < b.rel; });
    std::sort(empty_dirs.begin(), empty_dirs.end());
}

static bool pack_zip_file(
    const std::vector<uint8_t>& old_data, const std::vector<uint8_t>& new_data,
    size_t oidx, Streams& st)
{
    ZipArchive za, zb;
    if (!parse_zip(old_data, za) || !parse_zip(new_data, zb)) return false;

    std::unordered_map<std::string, size_t> old_idx_map;
    for (size_t i = 0; i < za.entries.size(); ++i) old_idx_map[za.entries[i].name] = i;

    st.meta.push_back(4); // ZIP archive diff
    put_uvarint(st.meta, oidx);
    st.meta.push_back(uint8_t((zb.layout & 1) | (zb.has_mid_eocd ? 2 : 0)));
    if (zb.layout == 1) put_uvarint(st.meta, zb.preload);
    put_uvarint(st.meta, zb.entries.size());

    int64_t prev_oidx = -1;
    size_t n_same = 0, n_mod = 0, n_new = 0;
    for (const auto& eb : zb.entries) {
        auto it = old_idx_map.find(eb.name);
        if (it != old_idx_map.end()) {
            size_t oi = it->second;
            const auto& ea = za.entries[oi];
            bool exact = (ea.ver_m == eb.ver_m && ea.ver_n == eb.ver_n && ea.flags == eb.flags &&
                          ea.method == eb.method && ea.mtime == eb.mtime && ea.mdate == eb.mdate &&
                          ea.crc == eb.crc && ea.csize == eb.csize && ea.usize == eb.usize &&
                          ea.iattr == eb.iattr && ea.eattr == eb.eattr &&
                          (ea.csize == 0 || memcmp(old_data.data() + ea.data_off, new_data.data() + eb.data_off, ea.csize) == 0));
            if (exact) {
                st.meta.push_back(0);
                put_svarint(st.meta, int64_t(oi) - (prev_oidx + 1));
                prev_oidx = int64_t(oi);
                ++n_same;
                continue;
            }
            st.meta.push_back(1);
            put_svarint(st.meta, int64_t(oi) - (prev_oidx + 1));
            prev_oidx = int64_t(oi);
            put_uvarint(st.meta, eb.ver_m); put_uvarint(st.meta, eb.ver_n);
            put_uvarint(st.meta, eb.flags); put_uvarint(st.meta, eb.method);
            put_uvarint(st.meta, eb.mtime); put_uvarint(st.meta, eb.mdate);
            put_uvarint(st.meta, eb.iattr); put_uvarint(st.meta, eb.eattr);
            put_uvarint(st.meta, eb.crc);
            put_uvarint(st.meta, eb.csize);
            put_uvarint(st.meta, eb.usize);
            auto ops = match_bsdiff_ops(old_data.data() + ea.data_off, ea.csize,
                                        new_data.data() + eb.data_off, eb.csize, 1);
            size_t c0 = st.ctrl.size();
            write_ops_ctrl(ops, st.ctrl);
            put_uvarint(st.meta, st.ctrl.size() - c0);
            emit_raw_diff(old_data.data() + ea.data_off, new_data.data() + eb.data_off, ops, st.diff_gen, st.extra);
            ++n_mod;
        } else {
            st.meta.push_back(2);
            put_str(st.meta, eb.name);
            put_uvarint(st.meta, eb.ver_m); put_uvarint(st.meta, eb.ver_n);
            put_uvarint(st.meta, eb.flags); put_uvarint(st.meta, eb.method);
            put_uvarint(st.meta, eb.mtime); put_uvarint(st.meta, eb.mdate);
            put_uvarint(st.meta, eb.iattr); put_uvarint(st.meta, eb.eattr);
            put_uvarint(st.meta, eb.crc);
            put_uvarint(st.meta, eb.csize);
            put_uvarint(st.meta, eb.usize);
            st.extra.insert(st.extra.end(), new_data.data() + eb.data_off, new_data.data() + eb.data_off + eb.csize);
            ++n_new;
        }
    }
    fprintf(stderr, "  [ZIP] same=%zu mod=%zu new=%zu\n", n_same, n_mod, n_new);
    return true;
}

static bool pack_elf_file(
    const std::string& rel,
    const std::vector<uint8_t>& old_data, const std::vector<uint8_t>& new_data,
    size_t oidx, Streams& st)
{
    std::vector<ElfSec> old_all, old_fsecs, new_all, new_fsecs;
    if (!parse_elf64_aarch64(old_data, old_all, old_fsecs) ||
        !parse_elf64_aarch64(new_data, new_all, new_fsecs)) return false;

    std::unordered_map<std::string, int> old_by_name;
    for (size_t i = 0; i < old_fsecs.size(); ++i) {
        if (!old_fsecs[i].name.empty() && old_by_name.find(old_fsecs[i].name) == old_by_name.end()) {
            old_by_name[old_fsecs[i].name] = int(i);
        }
    }
    std::unordered_map<std::string, size_t> old_all_by_name;
    for (size_t i = 0; i < old_all.size(); ++i) {
        if (!old_all[i].name.empty() && (old_all[i].flags & 2)) old_all_by_name[old_all[i].name] = i;
    }

    // Decode old & new .relr.dyn for normalization
    std::vector<uint64_t> old_relocs, new_relocs;
    int new_eh_idx = -1, new_strtab_idx = -1, old_strtab_idx = -1;
    for (size_t i = 0; i < old_fsecs.size(); ++i) {
        if (old_fsecs[i].name == ".relr.dyn")
            old_relocs = decode_relr(old_data.data() + old_fsecs[i].offset, old_fsecs[i].size);
        if (old_fsecs[i].name == ".strtab") old_strtab_idx = int(i);
    }
    for (size_t i = 0; i < new_fsecs.size(); ++i) {
        if (new_fsecs[i].name == ".relr.dyn")
            new_relocs = decode_relr(new_data.data() + new_fsecs[i].offset, new_fsecs[i].size);
        if (new_fsecs[i].name == ".eh_frame") new_eh_idx = int(i);
        if (new_fsecs[i].name == ".strtab") new_strtab_idx = int(i);
    }

    // Build coarse alloc fallback list (including .bss!)
    struct AllocFb { uint64_t old_va, old_sz; int64_t delta; };
    std::vector<AllocFb> fallbacks;
    AddrMap M, S;
    for (const auto& ns : new_all) {
        if ((ns.flags & 2) && ns.size > 0 && !ns.name.empty()) {
            auto it = old_all_by_name.find(ns.name);
            if (it != old_all_by_name.end()) {
                const auto& os = old_all[it->second];
                if (os.size > 0) {
                    int64_t d = int64_t(ns.addr) - int64_t(os.addr);
                    fallbacks.push_back({os.addr, os.size, d});
                    M.add_sec(os.addr, os.size, d);
                }
            }
        }
    }
    M.finalize_secs();

    // Assign section kinds & compute copy ops for every new file section
    size_t nsec = new_fsecs.size();
    std::vector<int> old_match(nsec, -1);
    std::vector<uint8_t> sec_kind(nsec, 0);
    std::vector<std::vector<CopyOp>> sec_ops(nsec);

    for (size_t i = 0; i < nsec; ++i) {
        const auto& ns = new_fsecs[i];
        auto it = old_by_name.find(ns.name);
        if (it == old_by_name.end()) {
            sec_kind[i] = 7; // unmatched/new
            continue;
        }
        int oi = it->second;
        old_match[i] = oi;
        const auto& os = old_fsecs[oi];

        if (ns.name == ".eh_frame_hdr" && new_eh_idx >= 0) {
            const auto& eh = new_fsecs[new_eh_idx];
            auto regen = build_eh_frame_hdr(new_data.data() + eh.offset, eh.size, eh.addr, ns.addr);
            if (regen.size() == ns.size && memcmp(regen.data(), new_data.data() + ns.offset, ns.size) == 0) {
                sec_kind[i] = 4; // 0-byte regenerated!
                continue;
            }
        }

        if (ns.name == ".text") {
            sec_kind[i] = 1;
            auto no = normalize_arm64(old_data.data() + os.offset, os.size);
            auto nn = normalize_arm64(new_data.data() + ns.offset, ns.size);
            sec_ops[i] = match_bsdiff_ops(no.data(), no.size(), nn.data(), nn.size(), 4, 4);
        } else if ((ns.name == ".data.rel.ro" || ns.name == ".data" || ns.name == ".init_array" || ns.name == ".fini_array") && !new_relocs.empty()) {
            sec_kind[i] = 2;
            auto no = normalize_relr_sec(old_data.data() + os.offset, os.size, os.addr, old_relocs);
            auto nn = normalize_relr_sec(new_data.data() + ns.offset, ns.size, ns.addr, new_relocs);
            sec_ops[i] = match_bsdiff_ops(no.data(), no.size(), nn.data(), nn.size(), 1);
        } else if (ns.name == ".eh_frame") {
            sec_kind[i] = 3;
            auto no = normalize_eh_frame(old_data.data() + os.offset, os.size);
            auto nn = normalize_eh_frame(new_data.data() + ns.offset, ns.size);
            sec_ops[i] = match_bsdiff_ops(no.data(), no.size(), nn.data(), nn.size(), 1);
        } else if (ns.name == ".strtab") {
            sec_kind[i] = 5;
            sec_ops[i] = match_bsdiff_ops(old_data.data() + os.offset, os.size, new_data.data() + ns.offset, ns.size, 1);
            S.add_sec(0, os.size, 0);
            S.finalize_secs();
            for (const auto& op : sec_ops[i]) S.add_fine(op.old_off, op.dlen, int64_t(op.new_off) - int64_t(op.old_off));
            S.finalize_fine();
        } else if (ns.name == ".symtab" && old_strtab_idx >= 0 && new_strtab_idx >= 0 && (os.size % 24 == 0) && (ns.size % 24 == 0)) {
            sec_kind[i] = 6;
            auto ho = hash_symtab(old_data.data() + os.offset, os.size,
                                  old_data.data() + old_fsecs[old_strtab_idx].offset, old_fsecs[old_strtab_idx].size);
            auto hn = hash_symtab(new_data.data() + ns.offset, ns.size,
                                  new_data.data() + new_fsecs[new_strtab_idx].offset, new_fsecs[new_strtab_idx].size);
            auto hops = match_bsdiff_ops(ho.data(), ho.size(), hn.data(), hn.size(), 8, 8);
            // Scale 8-byte token ops -> 24-byte Elf64_Sym ops
            for (auto& op : hops) {
                sec_ops[i].push_back({op.dlen * 3, op.elen * 3, op.seek * 3, op.old_off * 3, op.new_off * 3});
            }
        } else {
            sec_kind[i] = 0;
            sec_ops[i] = match_bsdiff_ops(old_data.data() + os.offset, os.size, new_data.data() + ns.offset, ns.size, 1);
        }

        // Add fine intervals to M for SHF_ALLOC sections
        if (ns.flags & 2) {
            for (const auto& op : sec_ops[i]) {
                M.add_fine(os.addr + op.old_off, op.dlen, int64_t(ns.addr + op.new_off) - int64_t(os.addr + op.old_off));
            }
        }
    }
    M.finalize_fine();

    // Gaps diff
    auto old_gaps = collect_gaps(old_data, old_fsecs);
    auto new_gaps = collect_gaps(new_data, new_fsecs);
    auto gap_ops = match_bsdiff_ops(old_gaps.data(), old_gaps.size(), new_gaps.data(), new_gaps.size(), 1);

    // Emit metadata header
    st.meta.push_back(5); // ELF64 AArch64 smart diff
    put_uvarint(st.meta, oidx);
    put_uvarint(st.meta, new_data.size());
    put_uvarint(st.meta, fallbacks.size());
    for (const auto& fb : fallbacks) {
        put_uvarint(st.meta, fb.old_va);
        put_uvarint(st.meta, fb.old_sz);
        put_svarint(st.meta, fb.delta);
    }
    put_uvarint(st.meta, nsec);
    for (size_t i = 0; i < nsec; ++i) {
        const auto& ns = new_fsecs[i];
        put_uvarint(st.meta, ns.offset);
        put_uvarint(st.meta, ns.size);
        put_uvarint(st.meta, ns.addr);
        uint8_t flags_byte = (ns.flags & 2) ? 1 : 0;
        if (ns.name == ".relr.dyn") flags_byte |= 2;
        if (ns.name == ".eh_frame") flags_byte |= 4;
        st.meta.push_back(flags_byte);
        st.meta.push_back(sec_kind[i]);
        put_uvarint(st.meta, uint64_t(old_match[i] + 1));
        if (sec_kind[i] != 4 && sec_kind[i] != 7) {
            size_t c0 = st.ctrl.size();
            write_ops_ctrl(sec_ops[i], st.ctrl);
            put_uvarint(st.meta, st.ctrl.size() - c0);
        }
    }
    put_uvarint(st.meta, new_gaps.size());
    {
        size_t c0 = st.ctrl.size();
        write_ops_ctrl(gap_ops, st.ctrl);
        put_uvarint(st.meta, st.ctrl.size() - c0);
    }

    // Pass 2: Emit diff/extra in deterministic dependency order!
    // Order: (0, 5, 7) -> 1 (.text) -> 2 (relr data) -> 3 (.eh_frame) -> 6 (.symtab) -> gaps
    size_t stat_text_nz = 0, stat_data_nz = 0, stat_eh_nz = 0, stat_sym_nz = 0, stat_gen_nz = 0, stat_extra = 0;
    auto count_nz = [](const std::vector<uint8_t>& v, size_t from) {
        size_t c = 0;
        for (size_t k = from; k < v.size(); ++k) c += (v[k] != 0);
        return c;
    };

    // Group A: kind 0, 5, 7
    for (size_t i = 0; i < nsec; ++i) {
        const auto& ns = new_fsecs[i];
        if (sec_kind[i] == 7) {
            size_t e0 = st.extra.size();
            st.extra.insert(st.extra.end(), new_data.data() + ns.offset, new_data.data() + ns.offset + ns.size);
            stat_extra += st.extra.size() - e0;
        } else if (sec_kind[i] == 0 || sec_kind[i] == 5) {
            const auto& os = old_fsecs[old_match[i]];
            size_t d0 = st.diff_gen.size(), e0 = st.extra.size();
            emit_raw_diff(old_data.data() + os.offset, new_data.data() + ns.offset, sec_ops[i], st.diff_gen, st.extra);
            stat_gen_nz += count_nz(st.diff_gen, d0);
            stat_extra += st.extra.size() - e0;
        }
    }
    // Group B: kind 1 (.text)
    for (size_t i = 0; i < nsec; ++i) {
        if (sec_kind[i] != 1) continue;
        const auto& ns = new_fsecs[i];
        const auto& os = old_fsecs[old_match[i]];
        std::vector<uint8_t> pred(ns.size, 0);
        predict_arm64_text(old_data.data() + os.offset, os.addr, pred.data(), ns.addr, sec_ops[i], M);
        size_t d0 = st.diff_text.size(), e0 = st.extra.size();
        emit_pred_diff(pred.data(), new_data.data() + ns.offset, sec_ops[i], st.diff_text, st.extra);
        stat_text_nz += count_nz(st.diff_text, d0);
        stat_extra += st.extra.size() - e0;
    }
    // Group C: kind 2 (relr data)
    for (size_t i = 0; i < nsec; ++i) {
        if (sec_kind[i] != 2) continue;
        const auto& ns = new_fsecs[i];
        const auto& os = old_fsecs[old_match[i]];
        std::vector<uint8_t> pred(ns.size, 0);
        predict_relr_sec(old_data.data() + os.offset, os.addr, pred.data(), ns.addr, sec_ops[i], new_relocs, M);
        size_t d0 = st.diff_data.size(), e0 = st.extra.size();
        emit_pred_diff(pred.data(), new_data.data() + ns.offset, sec_ops[i], st.diff_data, st.extra);
        stat_data_nz += count_nz(st.diff_data, d0);
        stat_extra += st.extra.size() - e0;
    }
    // Group D: kind 3 (.eh_frame)
    for (size_t i = 0; i < nsec; ++i) {
        if (sec_kind[i] != 3) continue;
        const auto& ns = new_fsecs[i];
        const auto& os = old_fsecs[old_match[i]];
        std::vector<uint8_t> pred(ns.size, 0);
        predict_eh_frame(old_data.data() + os.offset, os.size, os.addr, pred.data(), ns.addr, sec_ops[i], M);
        size_t d0 = st.diff_data.size(), e0 = st.extra.size();
        emit_pred_diff(pred.data(), new_data.data() + ns.offset, sec_ops[i], st.diff_data, st.extra);
        stat_eh_nz += count_nz(st.diff_data, d0);
        stat_extra += st.extra.size() - e0;
    }
    // Group E: kind 6 (.symtab)
    for (size_t i = 0; i < nsec; ++i) {
        if (sec_kind[i] != 6) continue;
        const auto& ns = new_fsecs[i];
        const auto& os = old_fsecs[old_match[i]];
        std::vector<uint8_t> pred(ns.size, 0);
        predict_symtab(old_data.data() + os.offset, pred.data(), sec_ops[i], S, M);
        size_t d0 = st.diff_data.size(), e0 = st.extra.size();
        emit_pred_diff(pred.data(), new_data.data() + ns.offset, sec_ops[i], st.diff_data, st.extra);
        stat_sym_nz += count_nz(st.diff_data, d0);
        stat_extra += st.extra.size() - e0;
    }
    // Gaps
    {
        size_t d0 = st.diff_gen.size(), e0 = st.extra.size();
        emit_raw_diff(old_gaps.data(), new_gaps.data(), gap_ops, st.diff_gen, st.extra);
        stat_gen_nz += count_nz(st.diff_gen, d0);
        stat_extra += st.extra.size() - e0;
    }
    fprintf(stderr, "  [ELF] %-28s nz: text=%8zu data=%7zu eh=%7zu sym=%7zu gen=%8zu extra=%8zu\n",
            rel.c_str(), stat_text_nz, stat_data_nz, stat_eh_nz, stat_sym_nz, stat_gen_nz, stat_extra);
    return true;
}

int main(int argc, char** argv) {
    if (argc != 4) {
        std::cerr << "Usage: pack OLDDIR NEWDIR PATCHFILE\n";
        return 1;
    }
    fs::path old_dir = argv[1], new_dir = argv[2], patch_path = argv[3];

    std::vector<FileEntry> old_files, new_files;
    std::vector<std::string> old_empty, new_empty;
    scan_dir(old_dir, old_files, old_empty);
    scan_dir(new_dir, new_files, new_empty);

    std::unordered_map<std::string, size_t> old_by_path;
    for (size_t i = 0; i < old_files.size(); ++i) old_by_path[old_files[i].rel] = i;

    Streams st;
    put_uvarint(st.meta, new_empty.size());
    for (const auto& d : new_empty) put_str(st.meta, d);
    put_uvarint(st.meta, new_files.size());

    size_t identical_cnt = 0;
    for (const auto& nf : new_files) {
        put_str(st.meta, nf.rel);
        put_uvarint(st.meta, nf.mode);

        if (nf.is_symlink) {
            st.meta.push_back(3);
            put_str(st.meta, nf.symlink_target);
            continue;
        }

        auto new_data = read_file(nf.full);
        auto it = old_by_path.find(nf.rel);
        if (it != old_by_path.end() && !old_files[it->second].is_symlink) {
            size_t oidx = it->second;
            auto old_data = read_file(old_files[oidx].full);
            if (old_data.size() == new_data.size() &&
                (old_data.empty() || memcmp(old_data.data(), new_data.data(), old_data.size()) == 0)) {
                st.meta.push_back(0);
                put_uvarint(st.meta, oidx);
                ++identical_cnt;
                continue;
            }
            if (pack_elf_file(nf.rel, old_data, new_data, oidx, st)) continue;
            if (pack_zip_file(old_data, new_data, oidx, st)) {
                fprintf(stderr, "    -> ZIP: %s\n", nf.rel.c_str());
                continue;
            }
            // Type 1: generic bsdiff
            st.meta.push_back(1);
            put_uvarint(st.meta, oidx);
            put_uvarint(st.meta, new_data.size());
            auto ops = match_bsdiff_ops(old_data.data(), old_data.size(), new_data.data(), new_data.size(), 1);
            size_t c0 = st.ctrl.size();
            write_ops_ctrl(ops, st.ctrl);
            put_uvarint(st.meta, st.ctrl.size() - c0);
            emit_raw_diff(old_data.data(), new_data.data(), ops, st.diff_gen, st.extra);
        } else {
            st.meta.push_back(2);
            put_uvarint(st.meta, new_data.size());
            st.extra.insert(st.extra.end(), new_data.begin(), new_data.end());
        }
    }

    uint32_t preset = (getenv("FXP_FAST") ? 6 : (9 | LZMA_PRESET_EXTREME));
    auto c_meta = lzma_compress(st.meta, preset, 0);
    auto c_ctrl = lzma_compress(st.ctrl, preset, 0);
    auto c_dgen = lzma_compress(st.diff_gen, preset, 0);
    auto c_dtxt = lzma_compress(st.diff_text, preset, 2);
    auto c_ddat = lzma_compress(st.diff_data, preset, 2);
    auto c_extr = lzma_compress(st.extra, preset, 2);

    size_t total = 4 + 6 * 16 + c_meta.size() + c_ctrl.size() + c_dgen.size() + c_dtxt.size() + c_ddat.size() + c_extr.size();
    fprintf(stderr, "Identical: %zu/%zu\n", identical_cnt, new_files.size());
    fprintf(stderr, "Raw:  meta=%zu ctrl=%zu dgen=%zu dtxt=%zu ddat=%zu extra=%zu\n",
            st.meta.size(), st.ctrl.size(), st.diff_gen.size(), st.diff_text.size(), st.diff_data.size(), st.extra.size());
    fprintf(stderr, "Comp: meta=%zu ctrl=%zu dgen=%zu dtxt=%zu ddat=%zu extra=%zu  TOTAL=%zu\n",
            c_meta.size(), c_ctrl.size(), c_dgen.size(), c_dtxt.size(), c_ddat.size(), c_extr.size(), total);

    std::ofstream out(patch_path, std::ios::binary);
    if (!out) return 1;
    out.write("FXP2", 4);
    auto write_block = [&](const std::vector<uint8_t>& raw, const std::vector<uint8_t>& comp) {
        uint64_t rsz = raw.size(), csz = comp.size();
        out.write(reinterpret_cast<const char*>(&rsz), 8);
        out.write(reinterpret_cast<const char*>(&csz), 8);
        if (!comp.empty()) out.write(reinterpret_cast<const char*>(comp.data()), comp.size());
    };
    write_block(st.meta, c_meta);
    write_block(st.ctrl, c_ctrl);
    write_block(st.diff_gen, c_dgen);
    write_block(st.diff_text, c_dtxt);
    write_block(st.diff_data, c_ddat);
    write_block(st.extra, c_extr);
    out.close();
    if (!out) return 1;
    return 0;
}
