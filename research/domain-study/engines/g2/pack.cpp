#include "common.h"
#include "elf_common.h"
#include <brotli/encode.h>
#include <dirent.h>
#include <unistd.h>
#include <unordered_map>
#include <chrono>

static std::vector<uint8_t> lzma_compress_buf(const uint8_t* src, size_t len, uint32_t preset,
                                              uint32_t lc, uint32_t lp, uint32_t pb, uint32_t delta_dist = 0) {
    if (len == 0) return {};
    lzma_options_lzma opt;
    if (lzma_lzma_preset(&opt, preset)) die("lzma_lzma_preset failed");
    opt.lc = lc;
    opt.lp = lp;
    opt.pb = pb;
    uint32_t min_d = 1u << 16;
    uint32_t cap = (len < (1u << 26)) ? (uint32_t)std::max<size_t>(min_d, len) : (1u << 26);
    if (opt.dict_size > cap) opt.dict_size = cap;
    lzma_options_delta dopt;
    dopt.type = LZMA_DELTA_TYPE_BYTE;
    dopt.dist = delta_dist;
    lzma_filter filters[3];
    int nf = 0;
    if (delta_dist > 0) filters[nf++] = { LZMA_FILTER_DELTA, &dopt };
    filters[nf++] = { LZMA_FILTER_LZMA2, &opt };
    filters[nf++] = { LZMA_VLI_UNKNOWN, nullptr };
    size_t out_cap = lzma_stream_buffer_bound(len);
    std::vector<uint8_t> out(out_cap);
    size_t out_pos = 0;
    lzma_ret ret = lzma_stream_buffer_encode(filters, LZMA_CHECK_NONE, nullptr,
                                             src, len, out.data(), &out_pos, out.size());
    if (ret != LZMA_OK) die("lzma_stream_buffer_encode failed: " + std::to_string((int)ret));
    out.resize(out_pos);
    return out;
}

static std::vector<uint8_t> brotli_compress_buf(const uint8_t* src, size_t len) {
    if (len == 0) return {};
    size_t out_cap = BrotliEncoderMaxCompressedSize(len);
    if (out_cap == 0) out_cap = len + 1024;
    std::vector<uint8_t> out(out_cap);
    size_t out_sz = out_cap;
    int lgwin = 24;
    while (lgwin > 16 && (1ULL << (lgwin - 1)) > len) lgwin--;
    if (!BrotliEncoderCompress(11, lgwin, BROTLI_MODE_GENERIC, len, src, &out_sz, out.data())) {
        return {};
    }
    out.resize(out_sz);
    return out;
}

static size_t write_best_comp_blob(BufW& w, const uint8_t* data, size_t len, bool is_4byte, const char** best_name) {
    size_t start = w.d.size();
    w.uvar(len);
    if (len == 0) { *best_name = "empty"; return w.d.size() - start; }

    uint8_t best_mode = 0;
    std::vector<uint8_t> best_buf(data, data + len);
    *best_name = "raw";

    auto try_lz = [&](uint32_t lc, uint32_t lp, uint32_t pb, const char* nm, uint32_t dd = 0) {
        auto c = lzma_compress_buf(data, len, 9 | LZMA_PRESET_EXTREME, lc, lp, pb, dd);
        if (!c.empty() && c.size() < best_buf.size()) {
            best_mode = 1; best_buf = std::move(c); *best_name = nm;
        }
    };
    if (is_4byte) {
        try_lz(0, 2, 2, "lz022");
        try_lz(1, 2, 2, "lz122");
        try_lz(2, 2, 2, "lz222");
        try_lz(3, 0, 2, "lz302");
        try_lz(0, 2, 2, "lzd4", 4);
    } else {
        try_lz(0, 0, 0, "lz000");
        try_lz(1, 0, 0, "lz100");
        try_lz(2, 0, 0, "lz200");
        try_lz(3, 0, 0, "lz300");
        try_lz(3, 0, 2, "lz302");
    }
    auto br = brotli_compress_buf(data, len);
    if (!br.empty() && br.size() < best_buf.size()) {
        best_mode = 2; best_buf = std::move(br); *best_name = "br11";
    }
    if (len <= (2u << 20)) {
        auto cm = cm_compress_buf(data, len);
        if (!cm.empty() && cm.size() < best_buf.size()) {
            best_mode = 3; best_buf = std::move(cm); *best_name = "cm5";
        }
    }

    w.u8(best_mode);
    w.uvar(best_buf.size());
    w.bytes(best_buf.data(), best_buf.size());
    return w.d.size() - start;
}

static inline uint64_t hash64(uint64_t x) {
    x ^= x >> 33;
    x *= 0xff51afd7ed558ccdULL;
    x ^= x >> 33;
    x *= 0xc4ceb9fe1a85ec53ULL;
    x ^= x >> 33;
    return x;
}

static inline uint64_t hash_bytes(const uint8_t* p, size_t k) {
    if (k == 8) return hash64(rd64(p));
    if (k == 12) return hash64(rd64(p) ^ hash64((uint64_t)rd32(p + 8)));
    if (k == 16) return hash64(rd64(p) ^ hash64(rd64(p + 8)));
    if (k == 24) return hash64(rd64(p) ^ hash64(rd64(p + 8) ^ hash64(rd64(p + 16))));
    uint64_t h = 1469598103934665603ULL;
    for (size_t i = 0; i < k; ++i) { h ^= p[i]; h *= 1099511628211ULL; }
    return hash64(h);
}

struct HashIndex {
    const uint8_t* old_d = nullptr;
    size_t old_n = 0;
    size_t align = 1;
    size_t step = 1;
    size_t key_len = 8;
    int max_chain = 48;
    uint32_t hmask = 0;
    std::vector<int32_t> head;
    std::vector<int32_t> next;

    void build(const uint8_t* d, size_t n, size_t align_, size_t key_len_, int max_chain_ = 0) {
        old_d = d; old_n = n; align = align_; key_len = key_len_;
        head.clear(); next.clear();
        if (n < key_len) return;
        step = align;
        if (align == 1 && n > (16u << 20)) step = 4;
        max_chain = max_chain_ ? max_chain_ : ((n > (16u << 20)) ? 32 : 64);
        size_t num_slots = (n - key_len) / step + 1;
        uint32_t hbits = 10;
        while ((1ULL << hbits) < num_slots && hbits < 24) hbits++;
        hmask = (1u << hbits) - 1;
        head.assign(1u << hbits, -1);
        next.assign(num_slots, -1);
        for (size_t idx = 0; idx < num_slots; ++idx) {
            size_t pos = idx * step;
            uint32_t h = (uint32_t)(hash_bytes(d + pos, key_len) & hmask);
            next[idx] = head[h];
            head[h] = (int32_t)idx;
        }
    }

    size_t find_best(const uint8_t* new_d, size_t new_n, size_t scan, int64_t prefer_old, size_t& out_pos) const {
        if (head.empty() || scan + key_len > new_n) return 0;
        uint32_t h = (uint32_t)(hash_bytes(new_d + scan, key_len) & hmask);
        int32_t idx = head[h];
        size_t best_len = 0, best_pos = 0;
        int64_t best_score = INT64_MIN;
        int64_t best_dist = INT64_MAX;
        int chain = 0;
        while (idx >= 0 && chain < max_chain) {
            size_t opos = (size_t)idx * step;
            if (memcmp(old_d + opos, new_d + scan, key_len) == 0) {
                size_t l = key_len;
                size_t max_l = std::min(old_n - opos, new_n - scan);
                if (align == 1) {
                    while (l + 8 <= max_l && rd64(old_d + opos + l) == rd64(new_d + scan + l)) l += 8;
                    while (l < max_l && old_d[opos + l] == new_d[scan + l]) l++;
                } else {
                    max_l = (max_l / align) * align;
                    while (l + align <= max_l && memcmp(old_d + opos + l, new_d + scan + l, align) == 0) l += align;
                }
                int64_t dist = std::llabs((int64_t)opos - prefer_old);
                int64_t bonus = (dist <= 256) ? 16 : (dist <= 4096 ? 8 : 0);
                int64_t score = (int64_t)l + bonus;
                if (score > best_score || (score == best_score && dist < best_dist)) {
                    best_score = score; best_len = l; best_pos = opos; best_dist = dist;
                    if (best_len >= std::max<size_t>(64, key_len * 4) && dist <= 4096) break;
                }
            }
            idx = next[idx];
            chain++;
        }
        out_pos = best_pos;
        return best_len;
    }
};

static std::vector<CopyChunk> match_chunks_with_index(
    const HashIndex& idx, const uint8_t* new_d, size_t new_n, int64_t init_offset = 0, size_t min_thresh = 0)
{
    std::vector<CopyChunk> out;
    if (new_n == 0) return out;
    size_t align = idx.align;
    size_t usable_n = (new_n / align) * align;
    if (idx.head.empty() || usable_n < idx.key_len) {
        out.push_back({0, 0, 0, new_n});
        return out;
    }

    const uint8_t* old_d = idx.old_d;
    size_t old_n = idx.old_n;
    auto unit_eq = [&](size_t oi, size_t ni) -> bool {
        if (align == 1) return old_d[oi] == new_d[ni];
        if (align == 4) return rd32(old_d + oi) == rd32(new_d + ni);
        return memcmp(old_d + oi, new_d + ni, align) == 0;
    };

    size_t scan = 0, len = 0, pos = 0;
    size_t lastscan = 0, lastpos = 0;
    int64_t lastoffset = init_offset;
    size_t thresh = min_thresh ? min_thresh : std::max<size_t>(8, align * 2);

    while (scan < usable_n) {
        size_t oldscore = 0;
        for (size_t scsc = scan += len; scan < usable_n; scan += align) {
            len = idx.find_best(new_d, usable_n, scan, (int64_t)scan + lastoffset, pos);
            for (; scsc < scan + len; scsc += align) {
                int64_t oi = (int64_t)scsc + lastoffset;
                if (oi >= 0 && (size_t)oi + align <= old_n && unit_eq((size_t)oi, scsc))
                    oldscore += align;
            }
            if ((len == oldscore && len != 0) || (len > oldscore + thresh)) break;
            int64_t oi = (int64_t)scan + lastoffset;
            if (oi >= 0 && (size_t)oi + align <= old_n && unit_eq((size_t)oi, scan))
                oldscore -= align;
        }

        if (len != oldscore || scan == usable_n) {
            int64_t s = 0, Sf = 0;
            size_t lenf = 0;
            for (size_t i = 0; (lastscan + i + align <= scan) && (lastpos + i + align <= old_n); ) {
                if (unit_eq(lastpos + i, lastscan + i)) s += (int64_t)align;
                i += align;
                if (s * 2 - (int64_t)i > Sf * 2 - (int64_t)lenf) { Sf = s; lenf = i; }
            }

            size_t lenb = 0;
            if (scan < usable_n) {
                s = 0; int64_t Sb = 0;
                for (size_t i = align; (scan >= lastscan + i) && (pos >= i); i += align) {
                    if (unit_eq(pos - i, scan - i)) s += (int64_t)align;
                    if (s * 2 - (int64_t)i > Sb * 2 - (int64_t)lenb) { Sb = s; lenb = i; }
                }
            }

            if (lastscan + lenf > scan - lenb) {
                size_t overlap = (lastscan + lenf) - (scan - lenb);
                s = 0; int64_t Ss = 0; size_t lens = 0;
                for (size_t i = 0; i < overlap; i += align) {
                    if (unit_eq(lastpos + lenf - overlap + i, lastscan + lenf - overlap + i)) s += (int64_t)align;
                    if (unit_eq(pos - lenb + i, scan - lenb + i)) s -= (int64_t)align;
                    if (s > Ss) { Ss = s; lens = i + align; }
                }
                lenf += lens - overlap;
                lenb -= lens;
            }

            size_t ext_len = (scan - lenb) - (lastscan + lenf);
            out.push_back({lastscan, lastpos, lenf, ext_len});

            lastscan = scan - lenb;
            lastpos = pos - lenb;
            lastoffset = (int64_t)pos - (int64_t)scan;
        }
    }
    if (usable_n < new_n) {
        if (!out.empty()) out.back().ext_len += (new_n - usable_n);
        else out.push_back({0, 0, 0, new_n});
    }
    return out;
}

static std::vector<CopyChunk> normalize_and_merge_chunks(std::vector<CopyChunk> chunks, size_t new_sz,
                                                         size_t old_sz = 0, size_t bridge_ext_max = 0) {
    std::vector<CopyChunk> out;
    for (const auto& c : chunks) {
        if (c.add_len == 0 && c.ext_len == 0) continue;
        if (!out.empty() && out.back().ext_len == 0 && c.add_len > 0 &&
            out.back().new_off + out.back().add_len == c.new_off &&
            out.back().old_off + out.back().add_len == c.old_off) {
            out.back().add_len += c.add_len;
            out.back().ext_len = c.ext_len;
        } else if (!out.empty() && bridge_ext_max > 0 && out.back().add_len > 0 && c.add_len > 0 &&
                   out.back().ext_len <= bridge_ext_max &&
                   out.back().new_off + out.back().add_len + out.back().ext_len == c.new_off &&
                   out.back().old_off + out.back().add_len + out.back().ext_len == c.old_off &&
                   c.old_off + c.add_len <= old_sz) {
            out.back().add_len += out.back().ext_len + c.add_len;
            out.back().ext_len = c.ext_len;
        } else if (!out.empty() && c.add_len == 0 &&
                   out.back().new_off + out.back().add_len + out.back().ext_len == c.new_off) {
            out.back().ext_len += c.ext_len;
        } else {
            out.push_back(c);
        }
    }
    if (out.empty() && new_sz > 0) out.push_back({0, 0, 0, new_sz});
    return out;
}

static void encode_split_ctrl(const std::vector<CopyChunk>& chunks,
                              BufW& add_w, BufW& ext_w, BufW& seek_w, size_t unit = 1) {
    int64_t cur_old = 0;
    for (size_t i = 0; i < chunks.size(); ++i) {
        const auto& c = chunks[i];
        if (i == 0 && c.add_len > 0 && (int64_t)c.old_off != 0) {
            add_w.uvar(0);
            ext_w.uvar(0);
            seek_w.svar((int64_t)c.old_off / (int64_t)unit);
            cur_old = (int64_t)c.old_off;
        }
        int64_t next_old = (i + 1 < chunks.size()) ? (int64_t)chunks[i + 1].old_off : (cur_old + (int64_t)c.add_len);
        int64_t seek = next_old - (cur_old + (int64_t)c.add_len);
        add_w.uvar(c.add_len / unit);
        ext_w.uvar(c.ext_len / unit);
        seek_w.svar(seek / (int64_t)unit);
        cur_old = next_old;
    }
}

static void encode_pred_sparse_residual(
    const std::vector<CopyChunk>& chunks,
    const uint8_t* pred, const uint8_t* new_d,
    BufW& diff_w, BufW& extra_w)
{
    std::vector<uint8_t> tmp;
    for (const auto& c : chunks) {
        if (c.add_len > 0) {
            tmp.resize(c.add_len);
            for (size_t i = 0; i < c.add_len; ++i)
                tmp[i] = (uint8_t)(new_d[c.new_off + i] - pred[c.new_off + i]);
            encode_sparse_bytes(tmp.data(), c.add_len, diff_w);
        }
        if (c.ext_len > 0) extra_w.bytes(new_d + c.new_off + c.add_len, c.ext_len);
    }
}

static void encode_symtab_residual(
    const std::vector<CopyChunk>& chunks,
    const uint8_t* pred, const uint8_t* new_d,
    BufW& diff_w, BufW& extra_w)
{
    std::vector<uint8_t> tmp;
    for (const auto& c : chunks) {
        if (c.add_len > 0) {
            tmp.resize(c.add_len);
            if ((c.new_off % 24) == 0 && (c.add_len % 24) == 0) {
                size_t cnt = c.add_len / 24;
                for (size_t i = 0; i < cnt; ++i) {
                    const uint8_t* p = pred + c.new_off + i * 24;
                    const uint8_t* n = new_d + c.new_off + i * 24;
                    uint8_t* r = tmp.data() + i * 24;
                    wr32(r + 0, zz_enc32((int32_t)(rd32(n + 0) - rd32(p + 0))));
                    for (int k = 4; k < 8; ++k) r[k] = (uint8_t)(n[k] - p[k]);
                    wr64(r + 8, zz_enc64((int64_t)(rd64(n + 8) - rd64(p + 8))));
                    wr64(r + 16, zz_enc64((int64_t)(rd64(n + 16) - rd64(p + 16))));
                }
            } else {
                for (size_t i = 0; i < c.add_len; ++i)
                    tmp[i] = (uint8_t)(new_d[c.new_off + i] - pred[c.new_off + i]);
            }
            encode_sparse_bytes(tmp.data(), c.add_len, diff_w);
        }
        if (c.ext_len > 0) extra_w.bytes(new_d + c.new_off + c.add_len, c.ext_len);
    }
}

static inline void tm_encode_flag(TextMissModel& tm, BinArithEnc& enc, uint32_t pw, uint8_t pk, uint8_t flag) {
    uint32_t fc = tm.flag_ctx(pw, pk);
    int b0 = (flag != 0) ? 1 : 0;
    enc.encode(b0, tm.fb0[fc] >> 4); TextMissModel::upd_f(tm.fb0[fc], b0);
    if (b0) {
        int b1 = (flag == 1) ? 1 : 0;
        enc.encode(b1, tm.fb1[fc] >> 4); TextMissModel::upd_f(tm.fb1[fc], b1);
        if (!b1 && pk <= 5) {
            int b2 = (flag == 2) ? 1 : 0;
            enc.encode(b2, tm.fb2[fc] >> 4); TextMissModel::upd_f(tm.fb2[fc], b2);
        }
    }
    tm.prev_flag = flag;
}

static void encode_arm64_text_residual(
    const std::vector<CopyChunk>& chunks,
    const uint8_t* pred, const uint8_t* new_d, uint64_t new_addr,
    TextMissModel& tm, BinArithEnc& menc,
    BufW& imm_bbl_w, BufW& imm_adrp_w, BufW& imm_addld_w, BufW& imm_bcond_w,
    BufW& swap_w, BufW& sop_mask_w, BufW& same_op_w, BufW& raw_miss_w,
    BufW& extra_w, BufW& edge_diff_w)
{
    tm.reset_sec();
    std::vector<uint8_t> tmp;
    for (const auto& c : chunks) {
        if ((c.new_off & 3) == 0 && (c.add_len & 3) == 0 && c.add_len > 0) {
            size_t ni = c.add_len / 4;
            for (size_t k = 0; k < ni; ++k) {
                size_t noff = c.new_off + k * 4;
                uint32_t pw = rd32(pred + noff);
                uint32_t nw = rd32(new_d + noff);
                uint8_t pk = arm64_pw_imm_kind(pw);
                uint32_t c0, c1, c2, c3, c4, c5, wc;
                int32_t s[6];
                uint32_t p = tm.predict_miss(pw, pk, k, ni, c0, c1, c2, c3, c4, c5, wc, s);
                int is_miss = (pw != nw) ? 1 : 0;
                menc.encode(is_miss, p);
                uint32_t old_dist = tm.dist;
                tm.update_miss(c0, c1, c2, c3, c4, c5, wc, s, is_miss, p);
                if (!is_miss) continue;

                bool imm_ok = false;
                int64_t delta = 0;
                if (pk == 0 && ((pw ^ nw) & 0xFC000000u) == 0) {
                    delta = sext(((nw & 0x03FFFFFFu) - (pw & 0x03FFFFFFu)) & 0x03FFFFFFu, 26);
                    imm_ok = true;
                } else if ((pk == 1 || pk == 5) && ((pw ^ nw) & 0x9F00001Fu) == 0) {
                    uint32_t up = (((pw >> 5) & 0x7FFFFu) << 2) | ((pw >> 29) & 3u);
                    uint32_t un = (((nw >> 5) & 0x7FFFFu) << 2) | ((nw >> 29) & 3u);
                    delta = sext((un - up) & 0x1FFFFFu, 21);
                    imm_ok = true;
                } else if (pk == 2 && ((pw ^ nw) & 0xFFC003FFu) == 0) {
                    uint32_t up = (pw >> 10) & 0xFFFu;
                    uint32_t un = (nw >> 10) & 0xFFFu;
                    delta = sext((un - up) & 0xFFFu, 12);
                    imm_ok = true;
                } else if (pk == 3 && ((pw ^ nw) & 0xFF00001Fu) == 0) {
                    uint32_t up = (pw >> 5) & 0x7FFFFu;
                    uint32_t un = (nw >> 5) & 0x7FFFFu;
                    delta = sext((un - up) & 0x7FFFFu, 19);
                    imm_ok = true;
                } else if (pk == 4 && ((pw ^ nw) & 0xFFF8001Fu) == 0) {
                    uint32_t up = (pw >> 5) & 0x3FFFu;
                    uint32_t un = (nw >> 5) & 0x3FFFu;
                    delta = sext((un - up) & 0x3FFFu, 14);
                    imm_ok = true;
                }
                if (imm_ok && arm64_apply_imm_delta(pw, pk, delta) != nw) imm_ok = false;

                int swap_d = 0;
                if (!imm_ok) {
                    for (int dist = 1; dist <= 128; ++dist) {
                        if (k >= (size_t)dist && rd32(pred + c.new_off + (k - dist) * 4) == nw) { swap_d = -dist; break; }
                        if (k + dist < ni && rd32(pred + c.new_off + (k + dist) * 4) == nw) { swap_d = dist; break; }
                    }
                }
                uint32_t xw = nw ^ pw;
                uint8_t flag;
                if (pk <= 5) {
                    if (imm_ok) flag = 0;
                    else if (swap_d != 0) flag = 1;
                    else if ((xw >> 24) == 0) flag = 2;
                    else flag = 3;
                } else {
                    if (swap_d != 0) flag = 1;
                    else if ((xw >> 24) == 0) flag = 0;
                    else flag = 2;
                }
                uint32_t saved_d = tm.dist; tm.dist = old_dist;
                tm_encode_flag(tm, menc, pw, pk, flag);
                tm.dist = saved_d;

                if (pk <= 5 && flag == 0) {
                    if (pk == 0) imm_bbl_w.svar(delta);
                    else if (pk == 1 || pk == 5) imm_adrp_w.svar(delta);
                    else if (pk == 2) imm_addld_w.svar(delta);
                    else imm_bcond_w.svar(delta);
                } else if (flag == 1) {
                    uint8_t sidx = (swap_d < 0) ? (uint8_t)(-swap_d - 1) : (uint8_t)(swap_d + 127);
                    swap_w.u8(sidx);
                } else if ((pk <= 5 && flag == 2) || (pk == 6 && flag == 0)) {
                    uint8_t smask = (uint8_t)(((xw & 0xFF) ? 1 : 0) | (((xw >> 8) & 0xFF) ? 2 : 0) | (((xw >> 16) & 0xFF) ? 4 : 0));
                    sop_mask_w.u8(smask);
                    if (smask & 1) same_op_w.u8((uint8_t)(xw & 0xFF));
                    if (smask & 2) same_op_w.u8((uint8_t)((xw >> 8) & 0xFF));
                    if (smask & 4) same_op_w.u8((uint8_t)((xw >> 16) & 0xFF));
                } else {
                    raw_miss_w.u32(arm64_pc_to_abs(nw, new_addr + noff));
                }
            }
        } else if (c.add_len > 0) {
            tmp.resize(c.add_len);
            for (size_t i = 0; i < c.add_len; ++i)
                tmp[i] = (uint8_t)(new_d[c.new_off + i] - pred[c.new_off + i]);
            encode_sparse_bytes(tmp.data(), c.add_len, edge_diff_w);
        }
        if (c.ext_len > 0) {
            size_t eoff = c.new_off + c.add_len;
            if ((eoff & 3) == 0 && (c.ext_len & 3) == 0) {
                for (size_t j = 0; j < c.ext_len; j += 4)
                    extra_w.u32(arm64_pc_to_abs(rd32(new_d + eoff + j), new_addr + eoff + j));
            } else {
                extra_w.bytes(new_d + eoff, c.ext_len);
            }
        }
    }
}

static void bsdiff_emit_sparse(
    const uint8_t* old_d, size_t old_n,
    const uint8_t* new_d, size_t new_n,
    BufW& add_w, BufW& ext_w, BufW& seek_w, BufW& diff_w, BufW& extra_w)
{
    HashIndex idx;
    idx.build(old_d, old_n, 1, 8);
    auto chunks = normalize_and_merge_chunks(match_chunks_with_index(idx, new_d, new_n), new_n);
    encode_split_ctrl(chunks, add_w, ext_w, seek_w, 1);
    std::vector<uint8_t> tmp;
    for (const auto& c : chunks) {
        if (c.add_len > 0) {
            tmp.resize(c.add_len);
            for (size_t i = 0; i < c.add_len; ++i) {
                size_t oi = c.old_off + i;
                uint8_t ob = (oi < old_n) ? old_d[oi] : 0;
                tmp[i] = (uint8_t)(new_d[c.new_off + i] - ob);
            }
            encode_sparse_bytes(tmp.data(), c.add_len, diff_w);
        }
        if (c.ext_len > 0) extra_w.bytes(new_d + c.new_off + c.add_len, c.ext_len);
    }
}

static std::vector<uint8_t> mask_arm64_text(const uint8_t* d, size_t n) {
    std::vector<uint8_t> out(d, d + n);
    size_t ni = n / 4;
    bool adrp_v[32] = {};
    for (size_t i = 0; i < ni; ++i) {
        uint32_t w = rd32(d + i * 4);
        uint32_t mw = w;
        if (is_arm64_b_bl(w)) {
            mw = w & 0xFC000000u;
            if (w & 0x80000000u) { for (int r = 0; r <= 7; ++r) adrp_v[r] = false; }
        } else if (is_arm64_adrp(w)) {
            mw = w & 0x9F00001Fu;
            if ((w & 31) < 31) adrp_v[w & 31] = true;
        } else if (is_arm64_adr(w)) {
            mw = w & 0x9F00001Fu;
            if ((w & 31) < 31) adrp_v[w & 31] = false;
        } else if (is_arm64_add_imm12(w)) {
            uint32_t rn = (w >> 5) & 31, rd = w & 31;
            if (rn < 31 && adrp_v[rn]) mw = w & 0xFFC003FFu;
            if (rd < 31) adrp_v[rd] = false;
        } else if (is_arm64_ldst_uimm(w)) {
            uint32_t rn = (w >> 5) & 31, rt = w & 31;
            if (rn < 31 && adrp_v[rn]) mw = w & 0xFFC003FFu;
            if (arm64_ldst_is_gpr_load(w) && rt < 31) adrp_v[rt] = false;
        } else if (is_arm64_bcond(w) || is_arm64_cbz(w) || is_arm64_ldr_lit(w)) {
            mw = w & 0xFF00001Fu;
            if (is_arm64_ldr_lit(w) && ((w >> 26) & 1) == 0 && (w & 31) < 31) adrp_v[w & 31] = false;
        } else if (is_arm64_tbz(w)) {
            mw = w & 0xFFF8001Fu;
        } else if (arm64_is_ret_or_br(w)) {
            memset(adrp_v, 0, sizeof(adrp_v));
        } else {
            uint32_t op0 = (w >> 25) & 0xF;
            if (op0 == 0x8 || op0 == 0x9 || op0 == 0x5 || op0 == 0xD) {
                if ((w & 31) < 31) adrp_v[w & 31] = false;
            }
        }
        wr32(out.data() + i * 4, mw);
    }
    return out;
}

static std::string normalize_symbol_name(const char* s, size_t len) {
    std::string out;
    out.reserve(len);
    for (size_t i = 0; i < len; ) {
        if (i + 3 < len && s[i] == 'C' && s[i+1] == 's') {
            size_t j = i + 2;
            while (j < len && ((s[j] >= '0' && s[j] <= '9') || (s[j] >= 'A' && s[j] <= 'Z') || (s[j] >= 'a' && s[j] <= 'z'))) j++;
            if (j > i + 4 && j < len && s[j] == '_') { out.append("Cs_"); i = j + 1; continue; }
        }
        if (i + 6 < len && memcmp(s + i, ".llvm.", 6) == 0) {
            size_t j = i + 6;
            while (j < len && s[j] >= '0' && s[j] <= '9') j++;
            if (j > i + 6) { out.append(".llvm.X"); i = j; continue; }
        }
        if (i + 20 <= len && s[i] == '1' && s[i+1] == '7' && s[i+2] == 'h' && s[i+19] == 'E') {
            bool hex = true;
            for (size_t k = 3; k < 19; ++k) {
                char c = s[i+k];
                if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) { hex = false; break; }
            }
            if (hex) { out.append("17hXE"); i += 20; continue; }
        }
        out.push_back(s[i++]);
    }
    return out;
}

struct SymRange { uint64_t off, sz; };
static std::unordered_map<std::string, std::vector<SymRange>> extract_norm_sec_syms(
    const uint8_t* d, const std::vector<ElfSec>& secs, const ElfSec& target_sec, uint8_t want_type)
{
    std::unordered_map<std::string, std::vector<SymRange>> res;
    const ElfSec *sym = nullptr, *str = nullptr;
    for (const auto& s : secs) {
        if (s.name == ".symtab" && s.has_file_data()) sym = &s;
        if (s.name == ".strtab" && s.has_file_data()) str = &s;
    }
    if (!sym || !str) return res;
    const uint8_t* sp = d + sym->offset;
    const char* st = (const char*)(d + str->offset);
    size_t st_sz = (size_t)str->size;
    size_t n = (size_t)sym->size / 24;
    for (size_t i = 0; i < n; ++i) {
        const uint8_t* e = sp + i * 24;
        if ((e[4] & 0xF) != want_type) continue;
        uint64_t val = rd64(e + 8);
        uint64_t sz = rd64(e + 16);
        if (sz == 0 || val < target_sec.addr || val + sz > target_sec.addr + target_sec.size) continue;
        uint32_t nm = rd32(e);
        if (nm == 0 || nm >= st_sz) continue;
        size_t l = strnlen(st + nm, st_sz - nm);
        res[normalize_symbol_name(st + nm, l)].push_back({val - target_sec.addr, sz});
    }
    return res;
}

static std::vector<std::pair<std::string, std::string>> discover_strtab_subst_rules(
    const uint8_t* old_st, size_t old_n, const uint8_t* new_st, size_t new_n)
{
    auto extract_tokens = [](const char* s, size_t len, std::vector<std::string>& toks) {
        toks.clear();
        size_t i = 0;
        while (i < len) {
            if (s[i] == 'C' && i + 4 < len && s[i+1] == 's') {
                size_t j = i + 2;
                while (j < len && j - i < 20 &&
                       ((s[j] >= '0' && s[j] <= '9') || (s[j] >= 'A' && s[j] <= 'Z') || (s[j] >= 'a' && s[j] <= 'z'))) j++;
                if (j > i + 4 && j < len && s[j] == '_') { toks.emplace_back(s + i, j - i + 1); i = j + 1; continue; }
            } else if (s[i] == '.' && i + 7 <= len && memcmp(s + i, ".llvm.", 6) == 0) {
                size_t j = i + 6;
                while (j < len && j - i < 32 && s[j] >= '0' && s[j] <= '9') j++;
                if (j > i + 6) { toks.emplace_back(s + i, j - i); i = j; continue; }
            }
            i++;
        }
    };
    // Index unique normalized strings in old_st that contain a Cs or .llvm. token
    std::unordered_map<std::string, std::pair<size_t, size_t>> old_norm;
    std::unordered_map<std::string, int> old_cnt;
    std::vector<std::string> toks, toks2;
    size_t p = 1;
    while (p < old_n) {
        size_t l = strnlen((const char*)(old_st + p), old_n - p);
        if (l >= 10) {
            extract_tokens((const char*)(old_st + p), l, toks);
            if (!toks.empty()) {
                std::string nk = normalize_symbol_name((const char*)(old_st + p), l);
                int& c = old_cnt[nk];
                c++;
                if (c == 1) old_norm[nk] = {p, l};
                else old_norm.erase(nk);
            }
        }
        p += l + 1;
    }
    std::unordered_map<std::string, std::unordered_map<std::string, int>> votes;
    p = 1;
    while (p < new_n) {
        size_t l = strnlen((const char*)(new_st + p), new_n - p);
        if (l >= 10) {
            extract_tokens((const char*)(new_st + p), l, toks2);
            if (!toks2.empty()) {
                std::string nk = normalize_symbol_name((const char*)(new_st + p), l);
                auto it = old_norm.find(nk);
                if (it != old_norm.end()) {
                    extract_tokens((const char*)(old_st + it->second.first), it->second.second, toks);
                    if (toks.size() == toks2.size()) {
                        for (size_t k = 0; k < toks.size(); ++k) {
                            votes[toks[k]][toks2[k]]++;
                        }
                    }
                }
            }
        }
        p += l + 1;
    }
    std::vector<std::pair<std::string, std::string>> rules;
    for (const auto& [otok, m] : votes) {
        std::string best; int best_c = 0, tot = 0;
        for (const auto& [ntok, cnt] : m) {
            tot += cnt;
            if (cnt > best_c) { best_c = cnt; best = ntok; }
        }
        if (best != otok && best_c >= 2 && best_c * 4 >= tot * 3) {
            rules.emplace_back(otok, best);
        }
    }
    std::sort(rules.begin(), rules.end());
    return rules;
}

static std::vector<CopyChunk> match_arm64_text(
    const uint8_t* old_elf, const std::vector<ElfSec>& old_secs, const ElfSec& os,
    const uint8_t* new_elf, const std::vector<ElfSec>& new_secs, const ElfSec& ns)
{
    auto old_masked = mask_arm64_text(old_elf + os.offset, (size_t)os.size);
    auto new_masked = mask_arm64_text(new_elf + ns.offset, (size_t)ns.size);

    HashIndex global_idx;
    global_idx.build(old_masked.data(), old_masked.size(), 4, 12, 48);

    struct MatchedSpan {
        size_t new_off, new_len;
        std::vector<CopyChunk> sub_chunks;
    };
    std::vector<MatchedSpan> spans;

    if (ns.size >= 4096) {
        auto old_syms = extract_norm_sec_syms(old_elf, old_secs, os, 2);
        auto new_syms = extract_norm_sec_syms(new_elf, new_secs, ns, 2);
        for (const auto& [name, nlist] : new_syms) {
            auto it = old_syms.find(name);
            if (it == old_syms.end()) continue;
            const auto& olist = it->second;
            if (nlist.size() == 1 && olist.size() == 1) {
                const auto& nr = nlist[0];
                const auto& orng = olist[0];
                if (nr.sz < 8 || (nr.off & 3) || (orng.off & 3) || (nr.sz & 3) || (orng.sz & 3)) continue;
                if (nr.sz == orng.sz) {
                    size_t ni = (size_t)nr.sz / 4, matches = 0;
                    for (size_t k = 0; k < ni; ++k)
                        if (rd32(old_masked.data() + orng.off + k * 4) == rd32(new_masked.data() + nr.off + k * 4))
                            matches++;
                    if (matches * 10 >= ni * 7) {
                        spans.push_back({(size_t)nr.off, (size_t)nr.sz,
                                         {{(size_t)nr.off, (size_t)orng.off, (size_t)nr.sz, 0}}});
                        continue;
                    }
                }
                if (orng.sz >= 8 && nr.sz <= (4u << 20) && orng.sz <= (4u << 20)) {
                    HashIndex local_idx;
                    local_idx.build(old_masked.data() + orng.off, (size_t)orng.sz, 4, 8, 256);
                    auto sub = normalize_and_merge_chunks(
                        match_chunks_with_index(local_idx, new_masked.data() + nr.off, (size_t)nr.sz, 0, 8),
                        (size_t)nr.sz, (size_t)orng.sz, 24);
                    size_t matched_b = 0;
                    for (auto& c : sub) {
                        matched_b += c.add_len;
                        c.new_off += (size_t)nr.off;
                        c.old_off += (size_t)orng.off;
                    }
                    if (matched_b * 3 >= nr.sz) {
                        // Second pass: catch inlined callees in large ext holes (>= 48 bytes) via global_idx!
                        std::vector<CopyChunk> sub2;
                        for (const auto& c : sub) {
                            if (c.add_len > 0) sub2.push_back({c.new_off, c.old_off, c.add_len, 0});
                            if (c.ext_len >= 48) {
                                size_t eoff = c.new_off + c.add_len;
                                auto gch = match_chunks_with_index(global_idx, new_masked.data() + eoff, c.ext_len,
                                                                   (int64_t)c.old_off - (int64_t)c.new_off, 32);
                                for (auto& gc : gch) { gc.new_off += eoff; sub2.push_back(gc); }
                            } else if (c.ext_len > 0) {
                                sub2.push_back({c.new_off + c.add_len, c.old_off + c.add_len, 0, c.ext_len});
                            }
                        }
                        spans.push_back({(size_t)nr.off, (size_t)nr.sz, std::move(sub2)});
                    }
                }
            } else if (nlist.size() <= 16 && olist.size() <= 16) {
                std::vector<bool> used(olist.size(), false);
                for (const auto& nr : nlist) {
                    if (nr.sz < 8 || (nr.off & 3) || (nr.sz & 3)) continue;
                    int best_j = -1; size_t best_m = 0;
                    size_t ni = (size_t)nr.sz / 4;
                    for (size_t j = 0; j < olist.size(); ++j) {
                        if (used[j] || olist[j].sz != nr.sz || (olist[j].off & 3)) continue;
                        size_t m = 0;
                        for (size_t k = 0; k < ni; ++k)
                            if (rd32(old_masked.data() + olist[j].off + k * 4) == rd32(new_masked.data() + nr.off + k * 4)) m++;
                        if (m > best_m) { best_m = m; best_j = (int)j; }
                    }
                    if (best_j >= 0 && best_m * 10 >= ni * 8) {
                        used[best_j] = true;
                        spans.push_back({(size_t)nr.off, (size_t)nr.sz,
                                         {{(size_t)nr.off, (size_t)olist[best_j].off, (size_t)nr.sz, 0}}});
                    }
                }
            }
        }
    }

    std::sort(spans.begin(), spans.end(), [](const MatchedSpan& a, const MatchedSpan& b) {
        if (a.new_off != b.new_off) return a.new_off < b.new_off;
        return a.new_len > b.new_len;
    });

    std::vector<CopyChunk> chunks;
    size_t cur = 0;
    int64_t last_delta = 0;
    bool has_last = false;
    for (auto& sp : spans) {
        if (sp.new_off < cur) continue;
        if (sp.new_off > cur) {
            size_t gap_len = sp.new_off - cur;
            bool bridged = false;
            // Check if next span has the SAME delta as previous span across a small inter-function gap!
            if (has_last && gap_len <= 128 && (gap_len & 3) == 0 && !sp.sub_chunks.empty() && sp.sub_chunks[0].add_len > 0) {
                int64_t next_delta = (int64_t)sp.sub_chunks[0].old_off - (int64_t)sp.sub_chunks[0].new_off;
                int64_t old_g = (int64_t)cur + last_delta;
                if (next_delta == last_delta && old_g >= 0 && (size_t)old_g + gap_len <= os.size) {
                    chunks.push_back({cur, (size_t)old_g, gap_len, 0});
                    bridged = true;
                }
            }
            // Also check if the gap directly matches old at last_delta (e.g. NOP padding)
            if (!bridged && has_last && gap_len <= 64 && (gap_len & 3) == 0) {
                int64_t old_g = (int64_t)cur + last_delta;
                if (old_g >= 0 && (size_t)old_g + gap_len <= os.size) {
                    size_t ni = gap_len / 4, m = 0;
                    for (size_t k = 0; k < ni; ++k)
                        if (rd32(old_masked.data() + old_g + k * 4) == rd32(new_masked.data() + cur + k * 4)) m++;
                    if (m * 2 >= ni) {
                        chunks.push_back({cur, (size_t)old_g, gap_len, 0});
                        bridged = true;
                    }
                }
            }
            if (!bridged) {
                auto gchunks = match_chunks_with_index(global_idx, new_masked.data() + cur, gap_len, last_delta, 16);
                for (auto& gc : gchunks) {
                    gc.new_off += cur;
                    chunks.push_back(gc);
                }
            }
        }
        for (const auto& sc : sp.sub_chunks) {
            chunks.push_back(sc);
            if (sc.add_len > 0) { last_delta = (int64_t)sc.old_off - (int64_t)sc.new_off; has_last = true; }
        }
        cur = sp.new_off + sp.new_len;
    }
    if (cur < ns.size) {
        auto gchunks = match_chunks_with_index(global_idx, new_masked.data() + cur, (size_t)ns.size - cur, last_delta, 16);
        for (auto& gc : gchunks) {
            gc.new_off += cur;
            chunks.push_back(gc);
        }
    }
    return normalize_and_merge_chunks(std::move(chunks), (size_t)ns.size, (size_t)os.size, 32);
}

static void copy_chunks_from_old(const uint8_t* old_d, size_t old_n,
                                 const std::vector<CopyChunk>& chunks, uint8_t* out_d) {
    for (const auto& c : chunks) {
        if (c.add_len > 0) {
            if (c.old_off + c.add_len <= old_n) {
                memcpy(out_d + c.new_off, old_d + c.old_off, c.add_len);
            } else {
                for (size_t i = 0; i < c.add_len; ++i) {
                    size_t oi = c.old_off + i;
                    out_d[c.new_off + i] = (oi < old_n) ? old_d[oi] : 0;
                }
            }
        }
    }
}

static bool try_pack_elf_diff(const std::vector<uint8_t>& old_buf, const std::vector<uint8_t>& new_buf,
                              BufW st[NUM_STREAMS], TextMissModel& tm, BinArithEnc& menc, bool verbose) {
    std::vector<ElfSec> old_secs, new_secs;
    if (!parse_elf64_arm64(old_buf.data(), old_buf.size(), old_secs)) return false;
    if (!parse_elf64_arm64(new_buf.data(), new_buf.size(), new_secs)) return false;

    std::unordered_map<std::string, int32_t> old_by_name;
    for (size_t i = 0; i < old_secs.size(); ++i)
        if (!old_secs[i].name.empty()) old_by_name[old_secs[i].name] = (int32_t)i;

    size_t num_new = new_secs.size();
    std::vector<int32_t> old_idx(num_new, -1);
    std::vector<uint8_t> kinds(num_new, SEC_RAW);
    bool has_eh_frame = false, has_strtab = false;

    std::vector<uint64_t> old_rel_vaddrs;
    for (const auto& os : old_secs) {
        if (!os.has_file_data()) continue;
        if (os.name == ".relr.dyn") {
            auto v = decode_relr(old_buf.data() + os.offset, (size_t)os.size);
            old_rel_vaddrs.insert(old_rel_vaddrs.end(), v.begin(), v.end());
        } else if (os.name == ".rela.dyn") {
            for (size_t p = 0; p + 24 <= os.size; p += 24) {
                uint64_t roff = rd64(old_buf.data() + os.offset + p);
                uint64_t rinfo = rd64(old_buf.data() + os.offset + p + 8);
                if ((rinfo & 0xFFFFFFFFu) == 1027) old_rel_vaddrs.push_back(roff);
            }
        }
    }
    std::sort(old_rel_vaddrs.begin(), old_rel_vaddrs.end());
    old_rel_vaddrs.erase(std::unique(old_rel_vaddrs.begin(), old_rel_vaddrs.end()), old_rel_vaddrs.end());

    auto sec_has_rel = [&](const ElfSec& s) -> bool {
        if (old_rel_vaddrs.empty() || !s.is_alloc() || s.size < 8) return false;
        auto it = std::lower_bound(old_rel_vaddrs.begin(), old_rel_vaddrs.end(), s.addr);
        return it != old_rel_vaddrs.end() && *it + 8 <= s.addr + s.size;
    };

    for (size_t i = 0; i < num_new; ++i) {
        const auto& ns = new_secs[i];
        auto it = old_by_name.find(ns.name);
        if (it != old_by_name.end()) old_idx[i] = it->second;
        if (!ns.has_file_data()) { kinds[i] = SEC_RAW; continue; }
        if (old_idx[i] < 0 || !old_secs[old_idx[i]].has_file_data()) { kinds[i] = SEC_RAW; continue; }
        const auto& os = old_secs[old_idx[i]];
        if (ns.name == ".eh_frame") { kinds[i] = SEC_EH_FRAME; has_eh_frame = true; }
        else if (ns.name == ".eh_frame_hdr") { kinds[i] = SEC_EH_HDR; }
        else if (ns.name == ".relr.dyn") { kinds[i] = SEC_RELR; }
        else if (ns.name == ".rela.dyn" || ns.name == ".rela.plt") { kinds[i] = SEC_RELA; }
        else if (ns.name == ".strtab") { kinds[i] = SEC_STRTAB; has_strtab = true; }
        else if (ns.name == ".symtab") { kinds[i] = SEC_SYMTAB; }
        else if (ns.is_alloc() && ns.is_exec() && os.is_exec()) { kinds[i] = SEC_TEXT; }
        else if (ns.is_alloc() && sec_has_rel(os)) { kinds[i] = SEC_DATA_PTR; }
        else if (ns.is_alloc() && ns.name != ".dynsym" && ns.name != ".dynstr" &&
                 ns.name != ".gnu.hash" && ns.name.rfind(".gnu.version", 0) != 0 &&
                 ns.name.rfind(".note", 0) != 0) { kinds[i] = SEC_BASE_RAW; }
        else { kinds[i] = SEC_BSDIFF; }
    }
    for (size_t i = 0; i < num_new; ++i) {
        if (kinds[i] == SEC_EH_HDR && !has_eh_frame) kinds[i] = SEC_BSDIFF;
        if (kinds[i] == SEC_SYMTAB && !has_strtab) kinds[i] = SEC_BSDIFF;
    }

    std::vector<uint16_t> shndx_map(old_secs.size(), 0xFFFF);
    for (size_t i = 0; i < num_new; ++i)
        if (old_idx[i] >= 0) shndx_map[old_idx[i]] = (uint16_t)i;

    BufW& mw = st[ST_META];
    mw.uvar(new_buf.size());
    auto old_gaps = elf_extract_gaps(old_buf.data(), old_buf.size(), old_secs);
    auto new_gaps = elf_extract_gaps(new_buf.data(), new_buf.size(), new_secs);
    mw.uvar(new_gaps.size());
    bsdiff_emit_sparse(old_gaps.data(), old_gaps.size(), new_gaps.data(), new_gaps.size(),
                       st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                       st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);

    mw.uvar(num_new);
    for (size_t i = 0; i < num_new; ++i) {
        mw.str(new_secs[i].name);
        mw.uvar(new_secs[i].type);
        mw.uvar(new_secs[i].flags);
        mw.uvar(new_secs[i].addr);
        mw.uvar(new_secs[i].offset);
        mw.uvar(new_secs[i].size);
        mw.u8(kinds[i]);
        mw.svar(old_idx[i]);
    }

    // Phase A1: Match SEC_TEXT and SEC_BASE_RAW -> build M_partial
    std::vector<std::vector<CopyChunk>> base_chunks(num_new);
    AddrMap M_partial;
    for (size_t i = 0; i < num_new; ++i) {
        if (old_idx[i] >= 0 && new_secs[i].is_alloc() && new_secs[i].addr != 0) {
            const auto& os = old_secs[old_idx[i]];
            if (os.addr != 0 && os.size > 0)
                M_partial.add_coarse(os.addr, os.size, (int64_t)new_secs[i].addr - (int64_t)os.addr);
        }
        if (kinds[i] == SEC_TEXT) {
            const auto& os = old_secs[old_idx[i]];
            base_chunks[i] = match_arm64_text(old_buf.data(), old_secs, os,
                                              new_buf.data(), new_secs, new_secs[i]);
            for (const auto& c : base_chunks[i])
                if (c.add_len > 0)
                    M_partial.add_fine(os.addr + c.old_off, c.add_len,
                                       (int64_t)(new_secs[i].addr + c.new_off) - (int64_t)(os.addr + c.old_off));
        } else if (kinds[i] == SEC_BASE_RAW) {
            const auto& os = old_secs[old_idx[i]];
            HashIndex hi;
            hi.build(old_buf.data() + os.offset, (size_t)os.size, 1, 8);
            base_chunks[i] = normalize_and_merge_chunks(
                match_chunks_with_index(hi, new_buf.data() + new_secs[i].offset, (size_t)new_secs[i].size),
                (size_t)new_secs[i].size);
            for (const auto& c : base_chunks[i])
                if (c.add_len > 0)
                    M_partial.add_fine(os.addr + c.old_off, c.add_len,
                                       (int64_t)(new_secs[i].addr + c.new_off) - (int64_t)(os.addr + c.old_off));
        }
    }
    M_partial.finalize();

    // Phase A2: Match SEC_DATA_PTR using M_partial
    for (size_t i = 0; i < num_new; ++i) {
        if (kinds[i] != SEC_DATA_PTR) continue;
        const auto& os = old_secs[old_idx[i]];
        const auto& ns = new_secs[i];
        std::vector<uint8_t> old_xform(old_buf.data() + os.offset, old_buf.data() + os.offset + os.size);
        auto it = std::lower_bound(old_rel_vaddrs.begin(), old_rel_vaddrs.end(), os.addr);
        for (; it != old_rel_vaddrs.end() && *it + 8 <= os.addr + os.size; ++it) {
            size_t rel = (size_t)(*it - os.addr);
            uint64_t op = rd64(old_xform.data() + rel);
            uint64_t np = 0;
            if (op != 0 && M_partial.lookup(op, np)) wr64(old_xform.data() + rel, np);
        }
        HashIndex hi;
        hi.build(old_xform.data(), old_xform.size(), 1, 8);
        base_chunks[i] = normalize_and_merge_chunks(
            match_chunks_with_index(hi, new_buf.data() + ns.offset, (size_t)ns.size), (size_t)ns.size);
    }

    // Emit Phase A ctrl streams & build COMPLETE M
    AddrMap M;
    for (size_t i = 0; i < num_new; ++i) {
        if (old_idx[i] >= 0 && new_secs[i].is_alloc() && new_secs[i].addr != 0) {
            const auto& os = old_secs[old_idx[i]];
            if (os.addr != 0 && os.size > 0)
                M.add_coarse(os.addr, os.size, (int64_t)new_secs[i].addr - (int64_t)os.addr);
        }
        if (kinds[i] == SEC_TEXT || kinds[i] == SEC_DATA_PTR || kinds[i] == SEC_BASE_RAW) {
            const auto& os = old_secs[old_idx[i]];
            size_t unit = (kinds[i] == SEC_TEXT && (new_secs[i].size & 3) == 0 && (os.size & 3) == 0) ? 4 : 1;
            BufW aw, ew, sw;
            encode_split_ctrl(base_chunks[i], aw, ew, sw, unit);
            if (kinds[i] == SEC_TEXT) {
                st[ST_TEXT_CTRL_ADD].bytes(aw.d.data(), aw.d.size());
                st[ST_TEXT_CTRL_EXT].bytes(ew.d.data(), ew.d.size());
                st[ST_TEXT_CTRL_SEEK].bytes(sw.d.data(), sw.d.size());
            } else {
                st[ST_DATA_CTRL_ADD].bytes(aw.d.data(), aw.d.size());
                st[ST_DATA_CTRL_EXT].bytes(ew.d.data(), ew.d.size());
                st[ST_DATA_CTRL_SEEK].bytes(sw.d.data(), sw.d.size());
            }
            BufR ar(aw.d), er(ew.d), sr(sw.d);
            base_chunks[i] = parse_split_ctrl(ar, er, sr, (size_t)new_secs[i].size, unit);
            for (const auto& c : base_chunks[i])
                if (c.add_len > 0)
                    M.add_fine(os.addr + c.old_off, c.add_len,
                               (int64_t)(new_secs[i].addr + c.new_off) - (int64_t)(os.addr + c.old_off));
        }
    }
    M.finalize();

    // Phase B: Predict & encode residuals for Base Alloc sections
    for (size_t i = 0; i < num_new; ++i) {
        uint8_t k = kinds[i];
        if (k != SEC_TEXT && k != SEC_DATA_PTR && k != SEC_BASE_RAW) continue;
        const auto& ns = new_secs[i];
        const auto& os = old_secs[old_idx[i]];
        const uint8_t* osrc = old_buf.data() + os.offset;
        const uint8_t* nsrc = new_buf.data() + ns.offset;

        std::vector<uint8_t> pred((size_t)ns.size, 0);
        copy_chunks_from_old(osrc, (size_t)os.size, base_chunks[i], pred.data());
        if (k == SEC_TEXT) {
            predict_arm64_text(osrc, (size_t)os.size, os.addr, pred.data(), ns.addr, base_chunks[i], M);
            if (verbose && ns.size >= 100000) {
                size_t tot_i=0, exact_i=0, ext_i=0;
                size_t m_bbl=0, m_adrp=0, m_add=0, m_ldst=0, m_bcond=0, m_sameop=0, m_raw=0;
                for (const auto& c : base_chunks[i]) {
                    ext_i += c.ext_len / 4;
                    if ((c.new_off & 3) || (c.add_len & 3)) continue;
                    for (size_t j = 0; j < c.add_len; j += 4) {
                        tot_i++;
                        uint32_t pw = rd32(pred.data() + c.new_off + j);
                        uint32_t nw = rd32(nsrc + c.new_off + j);
                        if (pw == nw) { exact_i++; continue; }
                        if (is_arm64_b_bl(pw) && ((pw ^ nw) & 0xFC000000u) == 0) m_bbl++;
                        else if (is_arm64_adrp(pw) && ((pw ^ nw) & 0x9F00001Fu) == 0) m_adrp++;
                        else if (is_arm64_add_imm12(pw) && ((pw ^ nw) & 0xFFC003FFu) == 0) m_add++;
                        else if (is_arm64_ldst_uimm(pw) && ((pw ^ nw) & 0xFFC003FFu) == 0) m_ldst++;
                        else if ((is_arm64_bcond(pw)||is_arm64_cbz(pw)||is_arm64_ldr_lit(pw)) && ((pw^nw)&0xFF00001Fu)==0) m_bcond++;
                        else if (((pw ^ nw) >> 24) == 0) m_sameop++;
                        else m_raw++;
                    }
                }
                fprintf(stderr, "    TEXT %s: chunks=%zu tot=%zu exact=%.3f%% ext=%zu | miss: b/bl=%zu adrp=%zu add=%zu ldst=%zu bcond=%zu sop=%zu raw=%zu\n",
                        ns.name.c_str(), base_chunks[i].size(), tot_i, 100.0*exact_i/std::max<size_t>(1,tot_i),
                        ext_i, m_bbl, m_adrp, m_add, m_ldst, m_bcond, m_sameop, m_raw);
            }
            encode_arm64_text_residual(base_chunks[i], pred.data(), nsrc, ns.addr,
                                       tm, menc,
                                       st[ST_IMM_BBL], st[ST_IMM_ADRP], st[ST_IMM_ADDLD], st[ST_IMM_BCOND],
                                       st[ST_TEXT_SWAP], st[ST_TEXT_SOP_MASK], st[ST_TEXT_SAME_OP], st[ST_TEXT_RAW_MISS],
                                       st[ST_TEXT_EXTRA], st[ST_DATA_DIFF]);
        } else {
            if (k == SEC_DATA_PTR)
                predict_data_ptrs(osrc, (size_t)os.size, os.addr, pred.data(), base_chunks[i], old_rel_vaddrs, M);
            encode_pred_sparse_residual(base_chunks[i], pred.data(), nsrc, st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
        }
        base_chunks[i].clear();
        base_chunks[i].shrink_to_fit();
    }

    // Phase C1: Remaining sections except SEC_SYMTAB and SEC_EH_HDR
    AddrMap X_str, S;
    int eh_frame_new_idx = -1;
    for (size_t i = 0; i < num_new; ++i) {
        if (!new_secs[i].has_file_data()) continue;
        uint8_t k = kinds[i];
        if (k == SEC_TEXT || k == SEC_DATA_PTR || k == SEC_BASE_RAW || k == SEC_SYMTAB || k == SEC_EH_HDR)
            continue;
        const auto& ns = new_secs[i];
        const uint8_t* nsrc = new_buf.data() + ns.offset;

        if (k == SEC_RAW) {
            st[ST_DATA_EXTRA].bytes(nsrc, (size_t)ns.size);
        } else if (k == SEC_BSDIFF) {
            const auto& os = old_secs[old_idx[i]];
            bsdiff_emit_sparse(old_buf.data() + os.offset, (size_t)os.size, nsrc, (size_t)ns.size,
                               st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                               st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
        } else if (k == SEC_STRTAB) {
            const auto& os = old_secs[old_idx[i]];
            const uint8_t* osrc = old_buf.data() + os.offset;
            std::vector<std::pair<std::string, std::string>> rules;
            if (ns.size >= 65536) rules = discover_strtab_subst_rules(osrc, (size_t)os.size, nsrc, (size_t)ns.size);
            mw.uvar(rules.size());
            for (const auto& kv : rules) { mw.str(kv.first); mw.str(kv.second); }
            std::vector<uint8_t> xform_st;
            apply_strtab_subst(osrc, (size_t)os.size, rules, xform_st, X_str);
            HashIndex hi;
            hi.build(xform_st.data(), xform_st.size(), 1, 8);
            auto chunks = normalize_and_merge_chunks(
                match_chunks_with_index(hi, nsrc, (size_t)ns.size), (size_t)ns.size);
            BufW aw, ew, sw;
            encode_split_ctrl(chunks, aw, ew, sw, 1);
            st[ST_SYM_CTRL_ADD].bytes(aw.d.data(), aw.d.size());
            st[ST_SYM_CTRL_EXT].bytes(ew.d.data(), ew.d.size());
            st[ST_SYM_CTRL_SEEK].bytes(sw.d.data(), sw.d.size());
            BufR ar(aw.d), er(ew.d), sr(sw.d);
            chunks = parse_split_ctrl(ar, er, sr, (size_t)ns.size, 1);
            for (const auto& c : chunks)
                if (c.add_len > 0) S.add_fine(c.old_off, c.add_len, (int64_t)c.new_off - (int64_t)c.old_off);
            S.finalize();
            std::vector<uint8_t> pred((size_t)ns.size, 0);
            copy_chunks_from_old(xform_st.data(), xform_st.size(), chunks, pred.data());
            encode_pred_sparse_residual(chunks, pred.data(), nsrc, st[ST_SYM_DIFF], st[ST_SYM_EXTRA]);
        } else if (k == SEC_EH_FRAME) {
            eh_frame_new_idx = (int)i;
            const auto& os = old_secs[old_idx[i]];
            const uint8_t* osrc = old_buf.data() + os.offset;
            std::vector<uint8_t> old_key(osrc, osrc + os.size);
            std::vector<uint8_t> new_key(nsrc, nsrc + ns.size);
            std::vector<EhFdeInfo> ofdes, nfdes;
            parse_eh_frame(osrc, (size_t)os.size, os.addr, ofdes);
            parse_eh_frame(nsrc, (size_t)ns.size, ns.addr, nfdes);
            for (const auto& f : ofdes) {
                if (f.off + 12 <= old_key.size()) {
                    wr32(old_key.data() + f.off + 4, 0);
                    uint64_t np = 0;
                    wr32(old_key.data() + f.off + 8, M.lookup(f.pc_begin, np) ? (uint32_t)np : 0);
                }
                if (f.lsda_field_off != 0 && f.lsda_field_off + 4 <= old_key.size()) {
                    uint64_t ol = 0, nl = 0;
                    if (decode_eh_ptr(osrc, (size_t)os.size, f.lsda_field_off, os.addr, f.lsda_enc, ol) && M.lookup(ol, nl))
                        wr32(old_key.data() + f.lsda_field_off, (uint32_t)nl);
                    else wr32(old_key.data() + f.lsda_field_off, 0);
                }
            }
            for (const auto& f : nfdes) {
                if (f.off + 12 <= new_key.size()) {
                    wr32(new_key.data() + f.off + 4, 0);
                    wr32(new_key.data() + f.off + 8, (uint32_t)f.pc_begin);
                }
                if (f.lsda_field_off != 0 && f.lsda_field_off + 4 <= new_key.size()) {
                    uint64_t nl = 0;
                    if (decode_eh_ptr(nsrc, (size_t)ns.size, f.lsda_field_off, ns.addr, f.lsda_enc, nl))
                        wr32(new_key.data() + f.lsda_field_off, (uint32_t)nl);
                    else wr32(new_key.data() + f.lsda_field_off, 0);
                }
            }
            size_t unit = ((ns.size & 3) == 0 && (os.size & 3) == 0) ? 4 : 1;
            HashIndex hi;
            hi.build(old_key.data(), old_key.size(), unit, std::max<size_t>(unit, 16));
            auto chunks = normalize_and_merge_chunks(
                match_chunks_with_index(hi, new_key.data(), new_key.size()), (size_t)ns.size);
            BufW aw, ew, sw;
            encode_split_ctrl(chunks, aw, ew, sw, unit);
            st[ST_DATA_CTRL_ADD].bytes(aw.d.data(), aw.d.size());
            st[ST_DATA_CTRL_EXT].bytes(ew.d.data(), ew.d.size());
            st[ST_DATA_CTRL_SEEK].bytes(sw.d.data(), sw.d.size());
            BufR ar(aw.d), er(ew.d), sr(sw.d);
            chunks = parse_split_ctrl(ar, er, sr, (size_t)ns.size, unit);
            std::vector<uint8_t> pred((size_t)ns.size, 0);
            copy_chunks_from_old(osrc, (size_t)os.size, chunks, pred.data());
            predict_eh_frame(osrc, (size_t)os.size, os.addr, pred.data(), (size_t)ns.size, ns.addr, chunks, M);
            encode_pred_sparse_residual(chunks, pred.data(), nsrc, st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
        } else if (k == SEC_RELR) {
            const auto& os = old_secs[old_idx[i]];
            auto old_v = decode_relr(old_buf.data() + os.offset, (size_t)os.size);
            std::vector<uint64_t> pred_v;
            pred_v.reserve(old_v.size());
            for (uint64_t v : old_v) {
                uint64_t nv = 0;
                if (M.lookup(v, nv)) pred_v.push_back(nv);
            }
            std::sort(pred_v.begin(), pred_v.end());
            pred_v.erase(std::unique(pred_v.begin(), pred_v.end()), pred_v.end());
            auto pred_relr = encode_relr(pred_v);
            bsdiff_emit_sparse(pred_relr.data(), pred_relr.size(), nsrc, (size_t)ns.size,
                               st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                               st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
        } else if (k == SEC_RELA) {
            const auto& os = old_secs[old_idx[i]];
            const uint8_t* osrc = old_buf.data() + os.offset;
            std::vector<uint8_t> old_xform(osrc, osrc + os.size);
            std::vector<CopyChunk> id = {{0, 0, (size_t)os.size, 0}};
            predict_rela(osrc, (size_t)os.size, old_xform.data(), old_xform.size(), id, M);
            size_t unit = ((ns.size % 24) == 0 && (os.size % 24) == 0) ? 24 : 1;
            HashIndex hi;
            hi.build(old_xform.data(), old_xform.size(), unit, std::max<size_t>(unit, 8));
            auto chunks = normalize_and_merge_chunks(
                match_chunks_with_index(hi, nsrc, (size_t)ns.size), (size_t)ns.size);
            BufW aw, ew, sw;
            encode_split_ctrl(chunks, aw, ew, sw, unit);
            st[ST_DATA_CTRL_ADD].bytes(aw.d.data(), aw.d.size());
            st[ST_DATA_CTRL_EXT].bytes(ew.d.data(), ew.d.size());
            st[ST_DATA_CTRL_SEEK].bytes(sw.d.data(), sw.d.size());
            BufR ar(aw.d), er(ew.d), sr(sw.d);
            chunks = parse_split_ctrl(ar, er, sr, (size_t)ns.size, unit);
            std::vector<uint8_t> pred((size_t)ns.size, 0);
            copy_chunks_from_old(osrc, (size_t)os.size, chunks, pred.data());
            predict_rela(osrc, (size_t)os.size, pred.data(), (size_t)ns.size, chunks, M);
            encode_pred_sparse_residual(chunks, pred.data(), nsrc, st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
        }
    }

    // Phase C2: SEC_SYMTAB and SEC_EH_HDR
    for (size_t i = 0; i < num_new; ++i) {
        if (!new_secs[i].has_file_data()) continue;
        uint8_t k = kinds[i];
        const auto& ns = new_secs[i];
        const uint8_t* nsrc = new_buf.data() + ns.offset;
        if (k == SEC_SYMTAB) {
            const auto& os = old_secs[old_idx[i]];
            const uint8_t* osrc = old_buf.data() + os.offset;
            std::vector<uint8_t> old_xform(osrc, osrc + os.size);
            std::vector<uint8_t> new_key(nsrc, nsrc + ns.size);
            std::vector<CopyChunk> id = {{0, 0, (size_t)os.size, 0}};
            predict_symtab(osrc, (size_t)os.size, old_xform.data(), old_xform.size(), id, M, X_str, S, shndx_map);
            for (size_t p = 0; p + 24 <= old_xform.size(); p += 24)
                if (rd64(old_xform.data() + p + 8) != 0) wr32(old_xform.data() + p, 0);
            for (size_t p = 0; p + 24 <= new_key.size(); p += 24)
                if (rd64(new_key.data() + p + 8) != 0) wr32(new_key.data() + p, 0);
            size_t unit = ((ns.size % 24) == 0 && (os.size % 24) == 0) ? 24 : 1;
            HashIndex hi;
            hi.build(old_xform.data(), old_xform.size(), unit, std::max<size_t>(unit, 8));
            auto chunks = normalize_and_merge_chunks(
                match_chunks_with_index(hi, new_key.data(), new_key.size()), (size_t)ns.size);
            BufW aw, ew, sw;
            encode_split_ctrl(chunks, aw, ew, sw, unit);
            st[ST_SYM_CTRL_ADD].bytes(aw.d.data(), aw.d.size());
            st[ST_SYM_CTRL_EXT].bytes(ew.d.data(), ew.d.size());
            st[ST_SYM_CTRL_SEEK].bytes(sw.d.data(), sw.d.size());
            BufR ar(aw.d), er(ew.d), sr(sw.d);
            chunks = parse_split_ctrl(ar, er, sr, (size_t)ns.size, unit);
            std::vector<uint8_t> pred((size_t)ns.size, 0);
            copy_chunks_from_old(osrc, (size_t)os.size, chunks, pred.data());
            predict_symtab(osrc, (size_t)os.size, pred.data(), (size_t)ns.size, chunks, M, X_str, S, shndx_map);
            encode_symtab_residual(chunks, pred.data(), nsrc, st[ST_SYM_DIFF], st[ST_SYM_EXTRA]);
        } else if (k == SEC_EH_HDR) {
            const auto& ehs = new_secs[eh_frame_new_idx];
            auto pred = predict_eh_frame_hdr(new_buf.data() + ehs.offset, (size_t)ehs.size, ehs.addr,
                                             ns.addr, (size_t)ns.size);
            std::vector<uint8_t> diff((size_t)ns.size);
            for (size_t j = 0; j < ns.size; ++j) diff[j] = (uint8_t)(nsrc[j] - pred[j]);
            encode_sparse_bytes(diff.data(), diff.size(), st[ST_DATA_DIFF]);
        }
    }
    return true;
}

static bool try_pack_zip_diff(const std::vector<uint8_t>& old_buf, const std::vector<uint8_t>& new_buf,
                              BufW st[NUM_STREAMS]) {
    std::vector<ZipEntry> old_e, new_e;
    uint32_t o_cdo, o_cds, o_eocd, n_cdo, n_cds, n_eocd;
    if (!parse_zip(old_buf.data(), old_buf.size(), old_e, o_cdo, o_cds, o_eocd)) return false;
    if (!parse_zip(new_buf.data(), new_buf.size(), new_e, n_cdo, n_cds, n_eocd)) return false;

    std::vector<uint8_t> old_skel, new_skel;
    std::vector<uint32_t> old_order, new_order;
    if (!zip_extract_skeleton(old_buf.data(), old_buf.size(), old_e, o_cdo, o_cds, old_skel, old_order)) return false;
    if (!zip_extract_skeleton(new_buf.data(), new_buf.size(), new_e, n_cdo, n_cds, new_skel, new_order)) return false;

    size_t cur_file = 0;
    for (uint32_t idx : new_order) {
        if (new_e[idx].lhoff < cur_file) return false;
        cur_file = new_e[idx].data_off + new_e[idx].csize;
    }

    std::unordered_map<std::string, uint32_t> old_by_name;
    old_by_name.reserve(old_e.size() * 2);
    for (uint32_t i = 0; i < old_e.size(); ++i) old_by_name[old_e[i].name] = i;

    BufW& mw = st[ST_META];
    BufW& zw = st[ST_ZIP_DATA];
    mw.uvar(new_buf.size());
    mw.uvar(new_skel.size());
    bsdiff_emit_sparse(old_skel.data(), old_skel.size(), new_skel.data(), new_skel.size(),
                       st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                       st[ST_DATA_DIFF], zw);

    mw.uvar(new_e.size());
    mw.uvar(n_eocd);

    size_t prev_end = 0;
    for (size_t k = 0; k < new_order.size(); ++k) {
        uint32_t idx = new_order[k];
        const auto& ne = new_e[idx];
        mw.uvar(ne.lhoff - prev_end);
        mw.svar((int64_t)idx - (int64_t)k);

        auto it = old_by_name.find(ne.name);
        if (it != old_by_name.end()) {
            uint32_t oidx = it->second;
            const auto& oe = old_e[oidx];
            if (oe.csize == ne.csize &&
                (ne.csize == 0 || memcmp(old_buf.data() + oe.data_off, new_buf.data() + ne.data_off, ne.csize) == 0)) {
                mw.u8(0);
                mw.uvar(ne.csize);
                mw.uvar(oidx);
            } else if (oe.comp_method == 0 && ne.comp_method == 0 && oe.csize > 0 && ne.csize > 0) {
                mw.u8(1);
                mw.uvar(ne.csize);
                mw.uvar(oidx);
                bsdiff_emit_sparse(old_buf.data() + oe.data_off, oe.csize,
                                   new_buf.data() + ne.data_off, ne.csize,
                                   st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                   st[ST_DATA_DIFF], zw);
            } else {
                mw.u8(2);
                mw.uvar(ne.csize);
                zw.bytes(new_buf.data() + ne.data_off, ne.csize);
            }
        } else {
            mw.u8(2);
            mw.uvar(ne.csize);
            zw.bytes(new_buf.data() + ne.data_off, ne.csize);
        }
        prev_end = ne.data_off + ne.csize;
    }
    return true;
}

struct DirEntry {
    std::string rel;
    bool is_dir = false;
    bool is_link = false;
    uint32_t mode = 0;
    std::string link_target;
};

static void walk_dir(const std::string& base, const std::string& rel, std::vector<DirEntry>& out) {
    std::string full = rel.empty() ? base : (base + "/" + rel);
    DIR* d = opendir(full.c_str());
    if (!d) die("opendir failed: " + full);
    std::vector<std::string> names;
    while (struct dirent* de = readdir(d)) {
        std::string n = de->d_name;
        if (n == "." || n == "..") continue;
        names.push_back(n);
    }
    closedir(d);
    std::sort(names.begin(), names.end());
    for (const auto& n : names) {
        std::string nrel = rel.empty() ? n : (rel + "/" + n);
        std::string nfull = base + "/" + nrel;
        struct stat st;
        if (lstat(nfull.c_str(), &st) != 0) die("lstat failed: " + nfull);
        DirEntry e;
        e.rel = nrel;
        e.mode = st.st_mode & 07777;
        if (S_ISDIR(st.st_mode)) {
            e.is_dir = true;
            out.push_back(e);
            walk_dir(base, nrel, out);
        } else if (S_ISLNK(st.st_mode)) {
            e.is_link = true;
            char buf[4096];
            ssize_t r = readlink(nfull.c_str(), buf, sizeof(buf));
            if (r < 0) die("readlink failed: " + nfull);
            e.link_target.assign(buf, (size_t)r);
            out.push_back(e);
        } else if (S_ISREG(st.st_mode)) {
            out.push_back(e);
        }
    }
}

int main(int argc, char** argv) {
    if (argc != 4) {
        fprintf(stderr, "Usage: %s OLDDIR NEWDIR PATCHFILE\n", argv[0]);
        return 1;
    }
    auto t0 = std::chrono::steady_clock::now();
    std::string olddir = argv[1];
    std::string newdir = argv[2];
    std::string patchfile = argv[3];

    std::vector<DirEntry> old_entries, new_entries;
    walk_dir(olddir, "", old_entries);
    walk_dir(newdir, "", new_entries);

    std::unordered_map<std::string, bool> old_files;
    for (const auto& e : old_entries)
        if (!e.is_dir && !e.is_link) old_files[e.rel] = true;

    std::vector<DirEntry> dirs, files;
    for (const auto& e : new_entries) {
        if (e.is_dir) dirs.push_back(e);
        else files.push_back(e);
    }

    BufW st[NUM_STREAMS];
    TextMissModel tm;
    BinArithEnc menc;
    BufW& mw = st[ST_META];
    mw.uvar(dirs.size());
    for (const auto& d : dirs) { mw.str(d.rel); mw.uvar(d.mode); }
    mw.uvar(files.size());

    for (const auto& f : files) {
        mw.str(f.rel);
        mw.u8(f.is_link ? 1 : 0);
        mw.uvar(f.mode);
        if (f.is_link) { mw.str(f.link_target); continue; }
        auto new_buf = read_file_all(newdir + "/" + f.rel);
        if (old_files.count(f.rel)) {
            auto old_buf = read_file_all(olddir + "/" + f.rel);
            if (old_buf.size() == new_buf.size() &&
                (new_buf.empty() || memcmp(old_buf.data(), new_buf.data(), new_buf.size()) == 0)) {
                mw.u8(OP_COPY_IDENTICAL);
                mw.str(f.rel);
                continue;
            }
            std::vector<ZipEntry> ze1, ze2;
            uint32_t a1,a2,a3,b1,b2,b3;
            std::vector<ElfSec> es1, es2;
            if (parse_zip(old_buf.data(), old_buf.size(), ze1, a1, a2, a3) &&
                parse_zip(new_buf.data(), new_buf.size(), ze2, b1, b2, b3)) {
                size_t saved_meta = mw.d.size();
                mw.u8(OP_ZIP_DIFF);
                mw.str(f.rel);
                if (!try_pack_zip_diff(old_buf, new_buf, st)) {
                    mw.d.resize(saved_meta);
                    mw.u8(OP_BSDIFF);
                    mw.str(f.rel);
                    mw.uvar(new_buf.size());
                    bsdiff_emit_sparse(old_buf.data(), old_buf.size(), new_buf.data(), new_buf.size(),
                                       st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                       st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
                }
            } else if (parse_elf64_arm64(old_buf.data(), old_buf.size(), es1) &&
                       parse_elf64_arm64(new_buf.data(), new_buf.size(), es2)) {
                mw.u8(OP_ELF_DIFF);
                mw.str(f.rel);
                try_pack_elf_diff(old_buf, new_buf, st, tm, menc, new_buf.size() > 1000000);
            } else {
                mw.u8(OP_BSDIFF);
                mw.str(f.rel);
                mw.uvar(new_buf.size());
                bsdiff_emit_sparse(old_buf.data(), old_buf.size(), new_buf.data(), new_buf.size(),
                                   st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                   st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
            }
        } else {
            mw.u8(OP_RAW_NEW);
            mw.uvar(new_buf.size());
            st[ST_RAW_FILES].bytes(new_buf.data(), new_buf.size());
        }
    }
    menc.finish();
    st[ST_TEXT_MISS_AC].d = std::move(menc.out);

    static const char* sname[NUM_STREAMS] = {
        "ST_META", "ST_TEXT_CTRL_ADD", "ST_TEXT_CTRL_EXT", "ST_TEXT_CTRL_SEEK",
        "ST_TEXT_MISS_AC",
        "ST_IMM_BBL", "ST_IMM_ADRP", "ST_IMM_ADDLD", "ST_IMM_BCOND",
        "ST_TEXT_SWAP", "ST_TEXT_SOP_MASK", "ST_TEXT_SAME_OP", "ST_TEXT_RAW_MISS", "ST_TEXT_EXTRA",
        "ST_DATA_CTRL_ADD", "ST_DATA_CTRL_EXT", "ST_DATA_CTRL_SEEK", "ST_DATA_DIFF", "ST_DATA_EXTRA",
        "ST_SYM_CTRL_ADD", "ST_SYM_CTRL_EXT", "ST_SYM_CTRL_SEEK", "ST_SYM_DIFF", "ST_SYM_EXTRA",
        "ST_ZIP_DATA", "ST_RAW_FILES"
    };

    BufW final_w;
    final_w.bytes((const uint8_t*)"FFX3", 4);
    for (int i = 0; i < NUM_STREAMS; ++i) {
        const char* best_nm = "";
        size_t cb = 0;
        if (i == ST_TEXT_MISS_AC) {
            size_t s0 = final_w.d.size();
            final_w.uvar(st[i].d.size());
            if (!st[i].d.empty()) {
                final_w.u8(0);
                final_w.uvar(st[i].d.size());
                final_w.bytes(st[i].d.data(), st[i].d.size());
            }
            cb = final_w.d.size() - s0;
            best_nm = "ac_sem";
        } else {
            bool is4 = (i == ST_TEXT_EXTRA || i == ST_TEXT_RAW_MISS);
            cb = write_best_comp_blob(final_w, st[i].d.data(), st[i].d.size(), is4, &best_nm);
        }
        fprintf(stderr, "  %-20s raw=%9zu -> comp=%8zu B [%s]\n", sname[i], st[i].d.size(), cb, best_nm);
    }

    write_file_all(patchfile, final_w.d.data(), final_w.d.size());
    auto t1 = std::chrono::steady_clock::now();
    double sec = std::chrono::duration<double>(t1 - t0).count();
    fprintf(stderr, "TOTAL PATCH: %zu bytes in %.2fs\n", final_w.d.size(), sec);
    return 0;
}
