#ifndef NOMON_ANDROID_DEX_MAP_H
#define NOMON_ANDROID_DEX_MAP_H
// Deterministic pure-integer DEX index and offset maps, shared identically by DexPacker and DexUnpacker.
#include "dex_parse.h"
#include "match.h"
#include "sort.h"

class DexHashTable {
    uint32_t mask = 0;
    std::vector<uint64_t> keys;
    std::vector<int32_t> head;
    std::vector<int32_t> tail;

public:
    std::vector<int32_t> next;

    void init(uint32_t count) {
        next.assign(count, -1);
        if (!count) return;
        uint32_t cap = 16;
        while (cap < count * 2u && cap < (1u << 26)) cap <<= 1;
        mask = cap - 1u;
        keys.assign(cap, 0);
        head.assign(cap, -1);
        tail.assign(cap, -1);
    }

    // Appends item `idx` under `key` in O(1), preserving arrival order so k-th match finds k-th item.
    void add(uint64_t key, uint32_t idx) {
        if (!mask) return;
        uint32_t s = (uint32_t)hash64(key) & mask;
        while (head[s] != -1 && keys[s] != key) s = (s + 1u) & mask;
        if (head[s] == -1) {
            keys[s] = key;
            head[s] = tail[s] = (int32_t)idx;
        } else {
            next[(size_t)tail[s]] = (int32_t)idx;
            tail[s] = (int32_t)idx;
        }
    }

    int32_t slot_of(uint64_t key) const {
        if (!mask) return -1;
        uint32_t s = (uint32_t)hash64(key) & mask;
        while (head[s] != -1) {
            if (keys[s] == key) return (int32_t)s;
            s = (s + 1u) & mask;
        }
        return -1;
    }

    int32_t first(uint64_t key) const {
        int32_t s = slot_of(key);
        return s >= 0 ? head[(size_t)s] : -1;
    }

    const std::vector<int32_t>& heads() const { return head; }
};

inline uint64_t hash_bytes(const uint8_t* p, size_t n) {
    uint64_t h = hash64(n ^ 0x9E3779B97F4A7C15ULL);
    size_t i = 0;
    for (; i + 8 <= n; i += 8) h = hash64(h ^ rd64(p + i));
    if (i < n) {
        uint64_t tail = 0;
        memcpy(&tail, p + i, n - i);
        h = hash64(h ^ tail);
    }
    return h;
}

struct IdMap {
    uint32_t target_count = 0;
    std::vector<uint32_t> near;  // maps old_id -> new_id (exact if present, else monotonic neighbor)

    uint32_t operator()(uint32_t old_id) const {
        if (old_id == DEX_NO_INDEX) return DEX_NO_INDEX;
        if (old_id < near.size()) return near[old_id];
        return target_count ? target_count - 1u : 0u;
    }
};

struct OffMap {
    struct Pair {
        uint32_t old_off, new_off;
        bool operator<(const Pair& o) const { return old_off < o.old_off; }
    };
    std::vector<Pair> pairs;
    int64_t default_shift = 0;

    uint32_t operator()(uint32_t old_off) const {
        if (old_off == 0) return 0;
        auto it = std::lower_bound(pairs.begin(), pairs.end(), Pair{old_off, 0});
        if (it != pairs.end() && it->old_off == old_off) return it->new_off;
        if (pairs.empty()) {
            int64_t g = (int64_t)old_off + default_shift;
            return g > 0 && g <= INT32_MAX ? (uint32_t)g : old_off;
        }
        const Pair& ref = (it == pairs.begin()) ? *it : *(it - 1);
        int64_t g = (int64_t)old_off + ((int64_t)ref.new_off - (int64_t)ref.old_off);
        return g > 0 && g <= INT32_MAX ? (uint32_t)g : ref.new_off;
    }
};

inline Bytes predict_string_ids(const uint8_t* raw, const DexSec* sdata, uint32_t n_str) {
    Bytes guess((size_t)n_str * 4u, 0);
    if (!sdata || !n_str) return guess;
    size_t pos = sdata->offset, end = (size_t)sdata->offset + sdata->byte_len;
    for (uint32_t i = 0; i < n_str && pos < end; ++i) {
        wr32(&guess[(size_t)i * 4u], (uint32_t)pos);
        uint32_t dummy = 0;
        if (!read_uleb(raw, pos, end, dummy)) break;
        const void* nul = memchr(raw + pos, 0, end - pos);
        if (!nul) break;
        pos = ((const uint8_t*)nul - raw) + 1u;
    }
    return guess;
}

inline bool slice_string_item(const uint8_t* raw, size_t total, uint32_t off, const uint8_t*& p, size_t& len) {
    if (off >= total) return false;
    size_t pos = off;
    uint32_t u16 = 0;
    if (!read_uleb(raw, pos, total, u16)) return false;
    const void* nul = memchr(raw + pos, 0, total - pos);
    if (!nul) return false;
    p = raw + off;
    len = ((const uint8_t*)nul - (raw + off)) + 1u;
    return true;
}

struct StrIndex {
    uint32_t n_new = 0;
    std::vector<const uint8_t*> ptr;
    std::vector<uint32_t> len;
    DexHashTable ht;

    static bool valid_sids(const DexSec* sids, size_t total) {
        return sids && sids->count > 0 && sids->offset <= total &&
               (uint64_t)sids->count * 4u <= sids->byte_len &&
               sids->byte_len <= total - sids->offset;
    }

    // Only strings in the string section of this part count: when the unpacker builds this, it has not rebuilt the
    // rest of the file, so a string anywhere else would give the two sides different maps.
    StrIndex(const uint8_t* new_raw, size_t new_total, const DexSec* new_sids, const DexSec* new_data)
        : n_new(valid_sids(new_sids, new_total) ? new_sids->count : 0), ptr(n_new, nullptr), len(n_new, 0) {
        if (!n_new) return;
        ht.init(n_new);
        if (!new_data) return;
        const size_t end = (size_t)new_data->offset + new_data->byte_len;
        for (uint32_t j = 0; j < n_new; ++j) {
            uint32_t off = rd32(new_raw + new_sids->offset + 4u * j);
            size_t l = 0;
            if (off >= new_data->offset && slice_string_item(new_raw, end, off, ptr[j], l)) {
                len[j] = (uint32_t)l;
                ht.add(hash_bytes(ptr[j], l), j);
            }
        }
    }

    IdMap map_old(const uint8_t* old_raw, size_t old_total, const DexSec* old_sids) const {
        IdMap m;
        const uint32_t n_old = valid_sids(old_sids, old_total) ? old_sids->count : 0;
        m.target_count = n_new;
        m.near.assign(n_old, 0);
        if (!n_old || !n_new) return m;
        uint32_t last = 0;
        for (uint32_t i = 0; i < n_old; ++i) {
            uint32_t off = rd32(old_raw + old_sids->offset + 4u * i);
            const uint8_t* p = nullptr;
            size_t l = 0;
            int32_t found = -1;
            if (slice_string_item(old_raw, old_total, off, p, l)) {
                for (int32_t j = ht.first(hash_bytes(p, l)); j != -1; j = ht.next[(size_t)j]) {
                    if (len[(size_t)j] == l && memcmp(ptr[(size_t)j], p, l) == 0) { found = j; break; }
                }
            }
            if (found >= 0) last = (uint32_t)found;
            m.near[i] = last;
        }
        return m;
    }
};

struct FixedIndex {
    const uint8_t* new_sec = nullptr;
    uint32_t n_new = 0, stride = 0;
    DexHashTable ht;

    FixedIndex(const uint8_t* sec, uint32_t count, uint32_t st) : new_sec(sec), n_new(count), stride(st) {
        if (!n_new) return;
        ht.init(n_new);
        for (uint32_t j = 0; j < n_new; ++j) ht.add(hash_bytes(new_sec + (size_t)j * stride, stride), j);
    }

    IdMap map_old(const Bytes& old_trans, uint32_t n_old) const {
        IdMap m;
        m.target_count = n_new;
        m.near.assign(n_old, 0);
        if (!n_old || !n_new || old_trans.size() < (uint64_t)n_old * stride) return m;
        uint32_t last = 0;
        for (uint32_t i = 0; i < n_old; ++i) {
            const uint8_t* p = old_trans.data() + (size_t)i * stride;
            int32_t found = -1;
            for (int32_t j = ht.first(hash_bytes(p, stride)); j != -1; j = ht.next[(size_t)j]) {
                if (memcmp(new_sec + (size_t)j * stride, p, stride) == 0) { found = j; break; }
            }
            if (found >= 0) last = (uint32_t)found;
            m.near[i] = last;
        }
        return m;
    }
};

struct OffIndex {
    const uint8_t* new_raw = nullptr;
    const std::vector<uint32_t>* new_offs = nullptr;
    uint32_t n_new = 0;
    DexHashTable ht;

    OffIndex(const uint8_t* raw, const std::vector<uint32_t>& offs)
        : new_raw(raw), new_offs(&offs), n_new((uint32_t)(offs.size() / 2)) {
        if (!n_new) return;
        ht.init(n_new);
        for (uint32_t j = 0; j < n_new; ++j) {
            uint32_t s = offs[2u * j], e = offs[2u * j + 1u];
            ht.add(hash_bytes(new_raw + s, e - s), j);
        }
    }

    OffMap map_old(const Bytes& old_trans, const std::vector<uint32_t>& old_orig_offs,
                   const std::vector<uint32_t>& old_trans_offs, int64_t fallback_shift) const {
        OffMap om;
        om.default_shift = fallback_shift;
        if (old_orig_offs.size() < 2 || old_trans_offs.size() != old_orig_offs.size() || !n_new) return om;
        const uint32_t n_old = (uint32_t)(old_orig_offs.size() / 2);
        const std::vector<uint32_t>& noffs = *new_offs;
        std::vector<int32_t> head_u = ht.heads();
        std::vector<int32_t> next_u = ht.next;
        std::vector<int32_t> slot_last(head_u.size(), -1);
        auto eq_new = [&](int32_t j, const uint8_t* p, uint32_t len) {
            uint32_t ns = noffs[2u * (size_t)j], ne = noffs[2u * (size_t)j + 1u];
            return ne - ns == len && memcmp(new_raw + ns, p, len) == 0;
        };
        om.pairs.reserve(n_old);
        for (uint32_t i = 0; i < n_old; ++i) {
            uint32_t ts = old_trans_offs[2u * i], te = old_trans_offs[2u * i + 1u], len = te - ts;
            const uint8_t* p = old_trans.data() + ts;
            int32_t s = ht.slot_of(hash_bytes(p, len)), chosen = -1;
            if (s >= 0) {
                for (int32_t prev = -1, j = head_u[(size_t)s]; j != -1; prev = j, j = next_u[(size_t)j]) {
                    if (eq_new(j, p, len)) {
                        chosen = j;
                        if (prev < 0) head_u[(size_t)s] = next_u[(size_t)j];
                        else next_u[(size_t)prev] = next_u[(size_t)j];
                        slot_last[(size_t)s] = j;
                        break;
                    }
                }
                if (chosen < 0) {
                    int32_t last = slot_last[(size_t)s];
                    if (last >= 0 && eq_new(last, p, len)) {
                        chosen = last;
                    } else {
                        for (int32_t j = ht.heads()[(size_t)s]; j != -1; j = ht.next[(size_t)j])
                            if (eq_new(j, p, len)) chosen = j;
                        if (chosen >= 0) slot_last[(size_t)s] = chosen;
                    }
                }
            }
            if (chosen >= 0) om.pairs.push_back({old_orig_offs[2u * i], noffs[2u * (size_t)chosen]});
        }
        merge_sort(om.pairs);
        return om;
    }
};

// Re-scans a reconstructed variable-length section on the unpacker to populate sec.item_offs without copying bytes.
inline bool scan_section_offs(const uint8_t* raw, size_t total, DexSec& sec) {
    if ((uint64_t)sec.offset + sec.byte_len > total) return false;
    DexSec tmp = sec;
    tmp.item_offs.clear();
    if (!parse_section(raw, 0x70, 0, tmp, (size_t)sec.offset + sec.byte_len, nullptr, nullptr)) return false;
    if (tmp.byte_len != sec.byte_len) return false;
    sec.item_offs = std::move(tmp.item_offs);
    return true;
}

struct DexMaps {
    IdMap str, type, proto, field, method, mh, cs;
    OffMap tlist, ann, earr, aset, aref, adir, dbg, code, cdata;
};

inline Bytes translate_types(const uint8_t* raw, const DexSec* sec, const IdMap& str) {
    if (!sec) return {};
    Bytes out((size_t)sec->count * 4u);
    for (uint32_t i = 0; i < sec->count; ++i)
        wr32(&out[(size_t)i * 4u], str(rd32(raw + sec->offset + 4u * i)));
    return out;
}

inline Bytes translate_call_sites(const uint8_t* raw, const DexSec* sec, const OffMap& earr) {
    if (!sec) return {};
    Bytes out((size_t)sec->count * 4u);
    for (uint32_t i = 0; i < sec->count; ++i)
        wr32(&out[(size_t)i * 4u], earr(rd32(raw + sec->offset + 4u * i)));
    return out;
}

inline Bytes translate_type_lists(const uint8_t* raw, const DexSec* sec, const IdMap& type,
                                  std::vector<uint32_t>& trans_offs) {
    trans_offs.clear();
    if (!sec) return {};
    Bytes out;
    out.reserve(sec->byte_len);
    trans_offs.reserve((size_t)sec->count * 2u);
    for (uint32_t i = 0; i < sec->count; ++i) {
        if (i) dex_align4_vec(out);
        uint32_t at = sec->item_offs[2u * i];
        uint32_t cnt = rd32(raw + at);
        trans_offs.push_back((uint32_t)out.size());
        size_t base_pos = out.size();
        out.resize(base_pos + 4u + (size_t)cnt * 2u);
        wr32(&out[base_pos], cnt);
        for (uint32_t k = 0; k < cnt; ++k) {
            uint16_t mapped = (uint16_t)std::min<uint32_t>(0xFFFFu, type(rd16(raw + at + 4u + 2u * k)));
            wr16(&out[base_pos + 4u + 2u * k], mapped);
        }
        trans_offs.push_back((uint32_t)out.size());
    }
    return out;
}

inline Bytes translate_protos(const uint8_t* raw, const DexSec* sec, const DexMaps& m) {
    if (!sec) return {};
    Bytes out((size_t)sec->count * 12u);
    for (uint32_t i = 0; i < sec->count; ++i) {
        const uint8_t* p = raw + sec->offset + 12u * i;
        uint8_t* q = &out[(size_t)i * 12u];
        wr32(q, m.str(rd32(p)));
        wr32(q + 4, m.type(rd32(p + 4)));
        wr32(q + 8, m.tlist(rd32(p + 8)));
    }
    return out;
}

inline Bytes translate_members(const uint8_t* raw, const DexSec* sec, const IdMap& cls, const IdMap& second,
                               const IdMap& name) {
    if (!sec) return {};
    Bytes out((size_t)sec->count * 8u);
    for (uint32_t i = 0; i < sec->count; ++i) {
        const uint8_t* p = raw + sec->offset + 8u * i;
        uint8_t* q = &out[(size_t)i * 8u];
        wr16(q, (uint16_t)std::min<uint32_t>(0xFFFFu, cls(rd16(p))));
        wr16(q + 2, (uint16_t)std::min<uint32_t>(0xFFFFu, second(rd16(p + 2))));
        wr32(q + 4, name(rd32(p + 4)));
    }
    return out;
}

inline Bytes translate_method_handles(const uint8_t* raw, const DexSec* sec, const DexMaps& m) {
    if (!sec) return {};
    Bytes out((size_t)sec->count * 8u);
    for (uint32_t i = 0; i < sec->count; ++i) {
        const uint8_t* p = raw + sec->offset + 8u * i;
        uint8_t* q = &out[(size_t)i * 8u];
        uint16_t htype = rd16(p), id = rd16(p + 4);
        uint32_t mapped = htype <= 3 ? m.field(id) : m.method(id);
        wr16(q, htype);
        wr16(q + 2, rd16(p + 2));
        wr16(q + 4, (uint16_t)std::min<uint32_t>(0xFFFFu, mapped));
        wr16(q + 6, rd16(p + 6));
    }
    return out;
}

inline void emit_ev_index(uint8_t vt, uint32_t idx, Bytes& out) {
    uint8_t va = idx <= 0xFFu ? 0 : idx <= 0xFFFFu ? 1 : idx <= 0xFFFFFFu ? 2 : 3;
    out.push_back((uint8_t)((va << 5) | vt));
    for (uint8_t i = 0; i <= va; ++i) out.push_back((uint8_t)(idx >> (8 * i)));
}

inline void map_ev_array(const uint8_t* b, size_t& pos, size_t end, const DexMaps& m, Bytes& out);
inline void map_ev_annot(const uint8_t* b, size_t& pos, size_t end, const DexMaps& m, Bytes& out);

inline void map_ev_val(const uint8_t* b, size_t& pos, size_t end, const DexMaps& m, Bytes& out) {
    const uint8_t hdr = b[pos++];
    const uint8_t vt = hdr & 0x1Fu, va = hdr >> 5;
    if (vt == 0x1C) { out.push_back(hdr); map_ev_array(b, pos, end, m, out); return; }
    if (vt == 0x1D) { out.push_back(hdr); map_ev_annot(b, pos, end, m, out); return; }
    if (vt == 0x1E || vt == 0x1F) { out.push_back(hdr); return; }
    if (vt >= 0x15 && vt <= 0x1B) {
        uint32_t v = 0;
        for (uint8_t i = 0; i <= va; ++i) v |= (uint32_t)b[pos + i] << (8 * i);
        pos += (size_t)va + 1u;
        uint32_t mv = vt == 0x15 ? m.proto(v) : vt == 0x16 ? m.mh(v) : vt == 0x17 ? m.str(v)
                    : vt == 0x18 ? m.type(v)  : vt == 0x1A ? m.method(v) : m.field(v);
        emit_ev_index(vt, mv, out);
        return;
    }
    size_t n = (size_t)va + 1u;
    out.push_back(hdr);
    out.insert(out.end(), b + pos, b + pos + n);
    pos += n;
}

inline void map_ev_array(const uint8_t* b, size_t& pos, size_t end, const DexMaps& m, Bytes& out) {
    uint32_t n = 0;
    read_uleb(b, pos, end, n);
    put_uleb(out, n);
    for (uint32_t i = 0; i < n; ++i) map_ev_val(b, pos, end, m, out);
}

inline void map_ev_annot(const uint8_t* b, size_t& pos, size_t end, const DexMaps& m, Bytes& out) {
    uint32_t tidx = 0, cnt = 0;
    read_uleb(b, pos, end, tidx);
    read_uleb(b, pos, end, cnt);
    put_uleb(out, m.type(tidx));
    put_uleb(out, cnt);
    for (uint32_t i = 0; i < cnt; ++i) {
        uint32_t nidx = 0;
        read_uleb(b, pos, end, nidx);
        put_uleb(out, m.str(nidx));
        map_ev_val(b, pos, end, m, out);
    }
}

inline Bytes translate_annotations(const uint8_t* raw, const DexSec* sec, const DexMaps& m,
                                   std::vector<uint32_t>& trans_offs) {
    trans_offs.clear();
    if (!sec) return {};
    Bytes out;
    out.reserve(sec->byte_len);
    trans_offs.reserve((size_t)sec->count * 2u);
    size_t end = (size_t)sec->offset + sec->byte_len;
    for (uint32_t i = 0; i < sec->count; ++i) {
        size_t pos = sec->item_offs[2u * i];
        trans_offs.push_back((uint32_t)out.size());
        out.push_back(raw[pos++]);
        map_ev_annot(raw, pos, end, m, out);
        trans_offs.push_back((uint32_t)out.size());
    }
    return out;
}

inline Bytes translate_encoded_arrays(const uint8_t* raw, const DexSec* sec, const DexMaps& m,
                                      std::vector<uint32_t>& trans_offs) {
    trans_offs.clear();
    if (!sec) return {};
    Bytes out;
    out.reserve(sec->byte_len);
    trans_offs.reserve((size_t)sec->count * 2u);
    size_t end = (size_t)sec->offset + sec->byte_len;
    for (uint32_t i = 0; i < sec->count; ++i) {
        size_t pos = sec->item_offs[2u * i];
        trans_offs.push_back((uint32_t)out.size());
        map_ev_array(raw, pos, end, m, out);
        trans_offs.push_back((uint32_t)out.size());
    }
    return out;
}

inline Bytes translate_off_lists(const uint8_t* raw, const DexSec* sec, const OffMap& om, bool sort_entries,
                                 std::vector<uint32_t>& trans_offs) {
    trans_offs.clear();
    if (!sec) return {};
    Bytes out;
    out.reserve(sec->byte_len);
    trans_offs.reserve((size_t)sec->count * 2u);
    std::vector<uint32_t> vals;
    for (uint32_t i = 0; i < sec->count; ++i) {
        if (i) dex_align4_vec(out);
        uint32_t at = sec->item_offs[2u * i], cnt = rd32(raw + at);
        trans_offs.push_back((uint32_t)out.size());
        vals.resize(cnt);
        for (uint32_t k = 0; k < cnt; ++k) vals[k] = om(rd32(raw + at + 4u + 4u * k));
        if (sort_entries) merge_sort(vals);
        size_t base_pos = out.size();
        out.resize(base_pos + 4u + (size_t)cnt * 4u);
        wr32(&out[base_pos], cnt);
        for (uint32_t k = 0; k < cnt; ++k) wr32(&out[base_pos + 4u + 4u * k], vals[k]);
        trans_offs.push_back((uint32_t)out.size());
    }
    return out;
}

inline Bytes translate_annot_dirs(const uint8_t* raw, const DexSec* sec, const DexMaps& m,
                                  std::vector<uint32_t>& trans_offs) {
    trans_offs.clear();
    if (!sec) return {};
    struct Pair { uint32_t id, off; bool operator<(const Pair& o) const { return id < o.id; } };
    Bytes out;
    out.reserve(sec->byte_len);
    trans_offs.reserve((size_t)sec->count * 2u);
    for (uint32_t i = 0; i < sec->count; ++i) {
        if (i) dex_align4_vec(out);
        uint32_t at = sec->item_offs[2u * i];
        uint32_t ca = m.aset(rd32(raw + at)), fs = rd32(raw + at + 4), ms = rd32(raw + at + 8), ps = rd32(raw + at + 12);
        trans_offs.push_back((uint32_t)out.size());
        uint8_t hb[16];
        wr32(hb, ca); wr32(hb + 4, fs); wr32(hb + 8, ms); wr32(hb + 12, ps);
        out.insert(out.end(), hb, hb + 16);
        size_t pos = at + 16;
        auto do_group = [&](uint32_t cnt, const IdMap& idm, const OffMap& ofm) {
            std::vector<Pair> v(cnt);
            for (uint32_t k = 0; k < cnt; ++k, pos += 8) v[k] = {idm(rd32(raw + pos)), ofm(rd32(raw + pos + 4))};
            merge_sort(v);
            for (const Pair& pr : v) { wr32(hb, pr.id); wr32(hb + 4, pr.off); out.insert(out.end(), hb, hb + 8); }
        };
        do_group(fs, m.field, m.aset);
        do_group(ms, m.method, m.aset);
        do_group(ps, m.method, m.aref);
        trans_offs.push_back((uint32_t)out.size());
    }
    return out;
}

inline Bytes translate_debug_info(const uint8_t* raw, const DexSec* sec, const DexMaps& m,
                                  std::vector<uint32_t>& trans_offs) {
    trans_offs.clear();
    if (!sec) return {};
    Bytes out;
    out.reserve(sec->byte_len);
    trans_offs.reserve((size_t)sec->count * 2u);
    size_t end = (size_t)sec->offset + sec->byte_len;
    auto map_p1 = [](uint32_t v, const IdMap& idm) { return v == 0 ? 0u : idm(v - 1u) + 1u; };
    for (uint32_t i = 0; i < sec->count; ++i) {
        size_t pos = sec->item_offs[2u * i];
        trans_offs.push_back((uint32_t)out.size());
        uint32_t lstart = 0, psize = 0;
        read_uleb(raw, pos, end, lstart); read_uleb(raw, pos, end, psize);
        put_uleb(out, lstart); put_uleb(out, psize);
        for (uint32_t k = 0; k < psize; ++k) {
            uint32_t pn = 0; read_uleb(raw, pos, end, pn);
            put_uleb(out, map_p1(pn, m.str));
        }
        for (;;) {
            uint8_t op = raw[pos++];
            out.push_back(op);
            if (op == 0x00) break;
            if (op == 0x02) { int32_t v = 0; read_sleb(raw, pos, end, v); put_sleb(out, v); }
            else if (op == 0x01 || op == 0x05 || op == 0x06) { uint32_t v = 0; read_uleb(raw, pos, end, v); put_uleb(out, v); }
            else if (op == 0x09) { uint32_t v = 0; read_uleb(raw, pos, end, v); put_uleb(out, map_p1(v, m.str)); }
            else if (op == 0x03 || op == 0x04) {
                uint32_t r = 0, n = 0, t = 0;
                read_uleb(raw, pos, end, r); read_uleb(raw, pos, end, n); read_uleb(raw, pos, end, t);
                put_uleb(out, r); put_uleb(out, map_p1(n, m.str)); put_uleb(out, map_p1(t, m.type));
                if (op == 0x04) { uint32_t s = 0; read_uleb(raw, pos, end, s); put_uleb(out, map_p1(s, m.str)); }
            }
        }
        trans_offs.push_back((uint32_t)out.size());
    }
    return out;
}

inline Bytes translate_code_items(const uint8_t* raw, const DexSec* sec, const DexMaps& m,
                                  std::vector<uint32_t>& trans_offs) {
    trans_offs.clear();
    if (!sec) return {};
    Bytes out;
    out.reserve(sec->byte_len);
    trans_offs.reserve((size_t)sec->count * 2u);
    size_t end = (size_t)sec->offset + sec->byte_len;
    auto clamp16 = [](uint32_t v) { return (uint16_t)std::min<uint32_t>(0xFFFFu, v); };
    Bytes hbuf;
    std::vector<std::pair<uint16_t, uint16_t>> hoff_map;
    for (uint32_t i = 0; i < sec->count; ++i) {
        if (i) dex_align4_vec(out);
        size_t pos = sec->item_offs[2u * i];
        trans_offs.push_back((uint32_t)out.size());
        uint8_t hdr[16];
        memcpy(hdr, raw + pos, 16);
        const uint16_t tries = rd16(hdr + 6);
        const uint32_t insns_sz = rd32(hdr + 12);
        wr32(hdr + 8, m.dbg(rd32(hdr + 8)));
        out.insert(out.end(), hdr, hdr + 16);
        pos += 16;

        const size_t insn_base = out.size();
        const size_t insns_bytes = (size_t)insns_sz * 2u;
        out.insert(out.end(), raw + pos, raw + pos + insns_bytes);
        uint8_t* ub = out.data() + insn_base;
        for (uint32_t ip = 0; ip < insns_sz;) {
            uint32_t step = dex_insn_step_bytes(ub, ip, insns_sz);
            if (!step) break;
            uint16_t w0 = rd16(ub + 2u * ip);
            uint8_t op = (uint8_t)(w0 & 0xFFu);
            if (op != 0) {
                switch (dex_op_ref(op)) {
                case REF_STR16: wr16(ub + 2u * (ip + 1u), clamp16(m.str(rd16(ub + 2u * (ip + 1u))))); break;
                case REF_STR32: {
                    uint32_t s = m.str((uint32_t)rd16(ub + 2u * (ip + 1u)) | ((uint32_t)rd16(ub + 2u * (ip + 2u)) << 16));
                    wr16(ub + 2u * (ip + 1u), (uint16_t)(s & 0xFFFFu));
                    wr16(ub + 2u * (ip + 2u), (uint16_t)(s >> 16));
                    break;
                }
                case REF_TYPE: wr16(ub + 2u * (ip + 1u), clamp16(m.type(rd16(ub + 2u * (ip + 1u))))); break;
                case REF_FIELD: wr16(ub + 2u * (ip + 1u), clamp16(m.field(rd16(ub + 2u * (ip + 1u))))); break;
                case REF_METHOD: wr16(ub + 2u * (ip + 1u), clamp16(m.method(rd16(ub + 2u * (ip + 1u))))); break;
                case REF_POLY:
                    wr16(ub + 2u * (ip + 1u), clamp16(m.method(rd16(ub + 2u * (ip + 1u)))));
                    wr16(ub + 2u * (ip + 3u), clamp16(m.proto(rd16(ub + 2u * (ip + 3u)))));
                    break;
                case REF_CS: wr16(ub + 2u * (ip + 1u), clamp16(m.cs(rd16(ub + 2u * (ip + 1u))))); break;
                case REF_MH: wr16(ub + 2u * (ip + 1u), clamp16(m.mh(rd16(ub + 2u * (ip + 1u))))); break;
                case REF_PROTO: wr16(ub + 2u * (ip + 1u), clamp16(m.proto(rd16(ub + 2u * (ip + 1u))))); break;
                case REF_NONE: break;
                }
            }
            ip += step;
        }
        pos += insns_bytes;

        if (tries) {
            if (insns_sz & 1u) { pos += 2; out.push_back(0); out.push_back(0); }
            size_t tries_pos = pos;
            pos += (size_t)tries * 8u;
            size_t hlist_start = pos;
            hbuf.clear();
            hoff_map.clear();
            uint32_t hcnt = 0;
            read_uleb(raw, pos, end, hcnt);
            put_uleb(hbuf, hcnt);
            hoff_map.reserve(hcnt);
            for (uint32_t h = 0; h < hcnt; ++h) {
                // In rising order. A try has 16 bits for the offset and reaches no handler behind them.
                if (pos - hlist_start <= 0xFFFFu)
                    hoff_map.push_back({(uint16_t)(pos - hlist_start), (uint16_t)hbuf.size()});
                int32_t hsz = 0;
                read_sleb(raw, pos, end, hsz);
                put_sleb(hbuf, hsz);
                uint32_t pairs = (uint32_t)(hsz < 0 ? -hsz : hsz);
                for (uint32_t k = 0; k < pairs; ++k) {
                    uint32_t ti = 0, ad = 0;
                    read_uleb(raw, pos, end, ti); read_uleb(raw, pos, end, ad);
                    put_uleb(hbuf, m.type(ti)); put_uleb(hbuf, ad);
                }
                if (hsz <= 0) { uint32_t ca = 0; read_uleb(raw, pos, end, ca); put_uleb(hbuf, ca); }
            }
            for (uint16_t t = 0; t < tries; ++t) {
                uint8_t tb[8];
                memcpy(tb, raw + tries_pos + 8u * t, 8);
                const uint16_t old_ho = rd16(tb + 6);
                auto at = std::lower_bound(hoff_map.begin(), hoff_map.end(), std::pair<uint16_t, uint16_t>{old_ho, 0});
                if (at != hoff_map.end() && at->first == old_ho) wr16(tb + 6, at->second);
                out.insert(out.end(), tb, tb + 8);
            }
            out.insert(out.end(), hbuf.begin(), hbuf.end());
        }
        trans_offs.push_back((uint32_t)out.size());
    }
    return out;
}

inline Bytes translate_class_data(const uint8_t* raw, const DexSec* sec, const DexMaps& m,
                                  std::vector<uint32_t>& trans_offs) {
    trans_offs.clear();
    if (!sec) return {};
    struct Fld { uint32_t idx, acc; bool operator<(const Fld& o) const { return idx < o.idx; } };
    struct Mth { uint32_t idx, acc, coff; bool operator<(const Mth& o) const { return idx < o.idx; } };
    Bytes out;
    out.reserve(sec->byte_len);
    trans_offs.reserve((size_t)sec->count * 2u);
    size_t end = (size_t)sec->offset + sec->byte_len;
    std::vector<Fld> fs;
    std::vector<Mth> ms;
    for (uint32_t i = 0; i < sec->count; ++i) {
        size_t pos = sec->item_offs[2u * i];
        trans_offs.push_back((uint32_t)out.size());
        uint32_t n[4];
        for (int g = 0; g < 4; ++g) { read_uleb(raw, pos, end, n[g]); put_uleb(out, n[g]); }
        for (int g = 0; g < 2; ++g) {
            fs.resize(n[g]);
            uint32_t cur = 0;
            for (uint32_t k = 0; k < n[g]; ++k) {
                uint32_t d = 0, a = 0;
                read_uleb(raw, pos, end, d); read_uleb(raw, pos, end, a);
                cur += d;
                fs[k] = {m.field(cur), a};
            }
            merge_sort(fs);
            uint32_t prev = 0;
            for (uint32_t k = 0; k < n[g]; ++k) {
                put_uleb(out, k == 0 ? fs[k].idx : fs[k].idx - prev);
                put_uleb(out, fs[k].acc);
                prev = fs[k].idx;
            }
        }
        for (int g = 2; g < 4; ++g) {
            ms.resize(n[g]);
            uint32_t cur = 0;
            for (uint32_t k = 0; k < n[g]; ++k) {
                uint32_t d = 0, a = 0, co = 0;
                read_uleb(raw, pos, end, d); read_uleb(raw, pos, end, a); read_uleb(raw, pos, end, co);
                cur += d;
                ms[k] = {m.method(cur), a, co ? m.code(co) : 0u};
            }
            merge_sort(ms);
            uint32_t prev = 0;
            for (uint32_t k = 0; k < n[g]; ++k) {
                put_uleb(out, k == 0 ? ms[k].idx : ms[k].idx - prev);
                put_uleb(out, ms[k].acc);
                put_uleb(out, ms[k].coff);
                prev = ms[k].idx;
            }
        }
        trans_offs.push_back((uint32_t)out.size());
    }
    return out;
}

inline Bytes translate_class_defs(const uint8_t* raw, const DexSec* sec, const DexMaps& m) {
    if (!sec) return {};
    Bytes out((size_t)sec->count * 32u);
    for (uint32_t i = 0; i < sec->count; ++i) {
        const uint8_t* p = raw + sec->offset + 32u * i;
        uint8_t* q = &out[(size_t)i * 32u];
        wr32(q, m.type(rd32(p)));
        wr32(q + 4, rd32(p + 4));
        wr32(q + 8, m.type(rd32(p + 8)));
        wr32(q + 12, m.tlist(rd32(p + 12)));
        wr32(q + 16, m.str(rd32(p + 16)));
        wr32(q + 20, m.adir(rd32(p + 20)));
        wr32(q + 24, m.cdata(rd32(p + 24)));
        wr32(q + 28, m.earr(rd32(p + 28)));
    }
    return out;
}

#endif
