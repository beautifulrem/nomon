#ifndef NOMON_ANDROID_DEX_PARSE_H
#define NOMON_ANDROID_DEX_PARSE_H
// Structured section-by-section DEX (035..041) parser and exact byte-for-byte serializer.
#include "dex.h"

inline bool dex_zero_range(const uint8_t* b, size_t from, size_t to) {
    if (to < from) return false;
    for (size_t i = from; i < to; ++i) if (b[i] != 0) return false;
    return true;
}

inline bool dex_align4_in(const uint8_t* b, size_t& pos, size_t limit) {
    size_t nxt = (pos + 3u) & ~(size_t)3u;
    if (nxt > limit || !dex_zero_range(b, pos, nxt)) return false;
    pos = nxt;
    return true;
}

inline void dex_align4_out(Bytes* out) {
    if (out) while (out->size() & 3u) out->push_back(0);
}

inline void dex_align4_vec(Bytes& out) {
    while (out.size() & 3u) out.push_back(0);
}

inline bool transcode_encoded_array(const uint8_t* b, size_t& pos, size_t end, Bytes* out, bool& canon, int depth);
inline bool transcode_encoded_annot(const uint8_t* b, size_t& pos, size_t end, Bytes* out, bool& canon, int depth);

inline bool transcode_encoded_val(const uint8_t* b, size_t& pos, size_t end, Bytes* out, bool& canon, int depth) {
    if (pos >= end || depth > 64) return false;
    const uint8_t hdr = b[pos++];
    const uint8_t vt = hdr & 0x1Fu, va = hdr >> 5;
    if (out) out->push_back(hdr);
    auto copy_n = [&](uint8_t max_va) {
        size_t n = (size_t)va + 1u;
        if (va > max_va || n > end - pos) return false;
        if (out) out->insert(out->end(), b + pos, b + pos + n);
        pos += n;
        return true;
    };
    switch (vt) {
    case 0x00: return copy_n(0);
    case 0x02: case 0x03: return copy_n(1);
    case 0x04: case 0x10: return copy_n(3);
    case 0x06: case 0x11: return copy_n(7);
    case 0x15: case 0x16: case 0x17: case 0x18: case 0x19: case 0x1A: case 0x1B: {
        if (va > 3 || (size_t)va + 1u > end - pos) return false;
        if (out) out->insert(out->end(), b + pos, b + pos + (size_t)va + 1u);
        pos += (size_t)va + 1u;
        return true;
    }
    case 0x1C: return va == 0 && transcode_encoded_array(b, pos, end, out, canon, depth + 1);
    case 0x1D: return va == 0 && transcode_encoded_annot(b, pos, end, out, canon, depth + 1);
    case 0x1E: return va == 0;
    case 0x1F: return va <= 1;
    default: return false;
    }
}

inline bool transcode_encoded_array(const uint8_t* b, size_t& pos, size_t end, Bytes* out, bool& canon, int depth) {
    uint32_t n = 0;
    if (!read_uleb(b, pos, end, n, &canon)) return false;
    if (out) put_uleb(*out, n);
    for (uint32_t i = 0; i < n; ++i)
        if (!transcode_encoded_val(b, pos, end, out, canon, depth)) return false;
    return true;
}

inline bool transcode_encoded_annot(const uint8_t* b, size_t& pos, size_t end, Bytes* out, bool& canon, int depth) {
    uint32_t tidx = 0, cnt = 0;
    if (!read_uleb(b, pos, end, tidx, &canon) || !read_uleb(b, pos, end, cnt, &canon)) return false;
    if (out) { put_uleb(*out, tidx); put_uleb(*out, cnt); }
    for (uint32_t i = 0; i < cnt; ++i) {
        uint32_t nidx = 0;
        if (!read_uleb(b, pos, end, nidx, &canon)) return false;
        if (out) put_uleb(*out, nidx);
        if (!transcode_encoded_val(b, pos, end, out, canon, depth)) return false;
    }
    return true;
}

inline bool parse_code_section(const uint8_t* b, DexSec& sec, size_t limit, Bytes* out, bool& canon) {
    size_t pos = sec.offset;
    if (sec.count > (limit - pos) / 16u) return false;
    sec.item_offs.reserve((size_t)sec.count * 2u);
    for (uint32_t i = 0; i < sec.count; ++i) {
        if (i && !dex_align4_in(b, pos, limit)) return false;
        if (i) dex_align4_out(out);
        if (pos + 16 > limit) return false;
        sec.item_offs.push_back((uint32_t)pos);
        const uint16_t tries = rd16(b + pos + 6);
        const uint32_t insns_sz = rd32(b + pos + 12);
        const size_t item_hdr = pos;
        pos += 16;
        if ((uint64_t)insns_sz * 2u > limit - pos) return false;
        for (uint32_t ip = 0; ip < insns_sz;) {
            uint32_t step = dex_insn_step_bytes(b + pos, ip, insns_sz);
            if (!step) return false;
            ip += step;
        }
        const size_t insns_bytes = (size_t)insns_sz * 2u;
        if (out) out->insert(out->end(), b + item_hdr, b + pos + insns_bytes);
        pos += insns_bytes;
        if (tries) {
            if (insns_sz & 1u) {
                if (pos + 2 > limit || rd16(b + pos) != 0) return false;
                pos += 2;
                if (out) { out->push_back(0); out->push_back(0); }
            }
            if ((uint64_t)tries * 8u > limit - pos) return false;
            if (out) out->insert(out->end(), b + pos, b + pos + (size_t)tries * 8u);
            pos += (size_t)tries * 8u;
            uint32_t hcnt = 0;
            if (!read_uleb(b, pos, limit, hcnt, &canon)) return false;
            if (out) put_uleb(*out, hcnt);
            for (uint32_t h = 0; h < hcnt; ++h) {
                int32_t hsz = 0;
                if (!read_sleb(b, pos, limit, hsz, &canon) || hsz == INT32_MIN) return false;
                if (out) put_sleb(*out, hsz);
                uint32_t pairs = (uint32_t)(hsz < 0 ? -hsz : hsz);
                for (uint32_t k = 0; k < pairs; ++k) {
                    uint32_t ti = 0, ad = 0;
                    if (!read_uleb(b, pos, limit, ti, &canon) || !read_uleb(b, pos, limit, ad, &canon)) return false;
                    if (out) { put_uleb(*out, ti); put_uleb(*out, ad); }
                }
                if (hsz <= 0) {
                    uint32_t ca = 0;
                    if (!read_uleb(b, pos, limit, ca, &canon)) return false;
                    if (out) put_uleb(*out, ca);
                }
            }
        }
        sec.item_offs.push_back((uint32_t)pos);
    }
    sec.byte_len = (uint32_t)(pos - sec.offset);
    return canon;
}

inline bool parse_debug_section(const uint8_t* b, DexSec& sec, size_t limit, Bytes* out, bool& canon) {
    size_t pos = sec.offset;
    if (sec.count > limit - pos) return false;
    sec.item_offs.reserve((size_t)sec.count * 2u);
    for (uint32_t i = 0; i < sec.count; ++i) {
        sec.item_offs.push_back((uint32_t)pos);
        uint32_t lstart = 0, psize = 0;
        if (!read_uleb(b, pos, limit, lstart, &canon) || !read_uleb(b, pos, limit, psize, &canon)) return false;
        if (out) { put_uleb(*out, lstart); put_uleb(*out, psize); }
        for (uint32_t k = 0; k < psize; ++k) {
            uint32_t pn = 0;
            if (!read_uleb(b, pos, limit, pn, &canon)) return false;
            if (out) put_uleb(*out, pn);
        }
        for (;;) {
            if (pos >= limit) return false;
            uint8_t op = b[pos++];
            if (out) out->push_back(op);
            if (op == 0x00) break;
            if (op == 0x02) {
                int32_t v = 0;
                if (!read_sleb(b, pos, limit, v, &canon)) return false;
                if (out) put_sleb(*out, v);
            } else if (op == 0x01 || op == 0x03 || op == 0x04 || op == 0x05 || op == 0x06 || op == 0x09) {
                int args = op == 0x03 ? 3 : op == 0x04 ? 4 : 1;
                for (int a = 0; a < args; ++a) {
                    uint32_t v = 0;
                    if (!read_uleb(b, pos, limit, v, &canon)) return false;
                    if (out) put_uleb(*out, v);
                }
            }
        }
        sec.item_offs.push_back((uint32_t)pos);
    }
    sec.byte_len = (uint32_t)(pos - sec.offset);
    return canon;
}

inline bool parse_section(const uint8_t* b, uint32_t hsize, uint32_t cdefs_cnt, DexSec& sec, size_t limit,
                          Bytes* out, const char** why) {
    bool canon = true;
    size_t pos = sec.offset;
    auto fail = [&](const char* msg) { if (why) *why = msg; return false; };
    auto fixed = [&](uint32_t stride) {
        uint64_t bytes = (uint64_t)sec.count * stride;
        if (bytes > limit - pos) return fail("fixed section out of bounds");
        sec.byte_len = (uint32_t)bytes;
        if (out) out->insert(out->end(), b + pos, b + pos + sec.byte_len);
        return true;
    };
    switch (sec.type) {
    case TY_HEADER:
        if (sec.count != 1 || pos + hsize > limit) return fail("bad header section");
        sec.byte_len = hsize;
        if (out) out->resize(pos + hsize, 0);
        return true;
    case TY_STRING_ID: case TY_TYPE_ID: case TY_CALL_SITE_ID: return fixed(4);
    case TY_FIELD_ID: case TY_METHOD_ID: case TY_METHOD_HANDLE: return fixed(8);
    case TY_PROTO_ID: return fixed(12);
    case TY_CLASS_DEF: return fixed(32);
    case TY_MAP_LIST: {
        if (sec.count != 1 || pos + 4 > limit) return fail("bad map_list");
        uint32_t mcnt = rd32(b + pos);
        if ((uint64_t)mcnt * 12u + 4u > limit - pos) return fail("map_list oob");
        sec.byte_len = 4u + 12u * mcnt;
        if (out) out->resize(pos + sec.byte_len, 0);
        return true;
    }
    case TY_TYPE_LIST: case TY_ANNOT_REF_LIST: case TY_ANNOT_SET: {
        if (pos & 3u) return fail("unaligned list section");
        if (sec.count > (limit - pos) / 4u) return fail("list count oob");
        uint32_t elem = sec.type == TY_TYPE_LIST ? 2u : 4u;
        sec.item_offs.reserve((size_t)sec.count * 2u);
        for (uint32_t i = 0; i < sec.count; ++i) {
            if (i && !dex_align4_in(b, pos, limit)) return fail("unaligned list");
            if (i) dex_align4_out(out);
            if (pos + 4 > limit) return fail("list header oob");
            sec.item_offs.push_back((uint32_t)pos);
            uint32_t cnt = rd32(b + pos);
            pos += 4;
            if ((uint64_t)cnt * elem > limit - pos) return fail("list body oob");
            if (out) out->insert(out->end(), b + pos - 4, b + pos + (size_t)cnt * elem);
            pos += (size_t)cnt * elem;
            sec.item_offs.push_back((uint32_t)pos);
        }
        sec.byte_len = (uint32_t)(pos - sec.offset);
        return true;
    }
    case TY_CLASS_DATA: {
        if (sec.count > limit - pos) return fail("class_data count oob");
        sec.item_offs.reserve((size_t)sec.count * 2u);
        for (uint32_t i = 0; i < sec.count; ++i) {
            sec.item_offs.push_back((uint32_t)pos);
            uint32_t n[4];
            for (int g = 0; g < 4; ++g) {
                if (!read_uleb(b, pos, limit, n[g], &canon)) return fail("class_data counts");
                if (out) put_uleb(*out, n[g]);
            }
            for (int g = 0; g < 4; ++g) {
                int cols = g < 2 ? 2 : 3;
                for (uint32_t k = 0; k < n[g]; ++k)
                    for (int c = 0; c < cols; ++c) {
                        uint32_t v = 0;
                        if (!read_uleb(b, pos, limit, v, &canon)) return fail("class_data member");
                        if (out) put_uleb(*out, v);
                    }
            }
            sec.item_offs.push_back((uint32_t)pos);
        }
        sec.byte_len = (uint32_t)(pos - sec.offset);
        return canon ? true : fail("non-canonical class_data uleb");
    }
    case TY_CODE:
        if (pos & 3u) return fail("unaligned code section");
        return parse_code_section(b, sec, limit, out, canon) ? true : fail("non-canonical code_item");
    case TY_STRING_DATA: {
        if (sec.count > limit - pos) return fail("string_data count oob");
        if (out) sec.item_offs.reserve((size_t)sec.count * 2u);
        for (uint32_t i = 0; i < sec.count; ++i) {
            if (out) sec.item_offs.push_back((uint32_t)pos);
            uint32_t u16_len = 0;
            if (!read_uleb(b, pos, limit, u16_len, &canon)) return fail("string_data uleb");
            const void* nul = memchr(b + pos, 0, limit - pos);
            if (!nul) return fail("unterminated string_data");
            size_t slen = (const uint8_t*)nul - (b + pos);
            if (out) {
                put_uleb(*out, u16_len);
                out->insert(out->end(), b + pos, b + pos + slen + 1);
            }
            pos += slen + 1;
            if (out) sec.item_offs.push_back((uint32_t)pos);
        }
        sec.byte_len = (uint32_t)(pos - sec.offset);
        return canon ? true : fail("non-canonical string_data uleb");
    }
    case TY_DEBUG_INFO: return parse_debug_section(b, sec, limit, out, canon) ? true : fail("non-canonical debug_info");
    case TY_ANNOTATION: {
        if (sec.count > limit - pos) return fail("annotation count oob");
        sec.item_offs.reserve((size_t)sec.count * 2u);
        for (uint32_t i = 0; i < sec.count; ++i) {
            if (pos >= limit) return fail("annotation eof");
            sec.item_offs.push_back((uint32_t)pos);
            uint8_t vis = b[pos++];
            if (out) out->push_back(vis);
            if (!transcode_encoded_annot(b, pos, limit, out, canon, 0)) return fail("bad annotation");
            sec.item_offs.push_back((uint32_t)pos);
        }
        sec.byte_len = (uint32_t)(pos - sec.offset);
        return canon ? true : fail("non-canonical annotation");
    }
    case TY_ENCODED_ARRAY: {
        if (sec.count > limit - pos) return fail("encoded_array count oob");
        sec.item_offs.reserve((size_t)sec.count * 2u);
        for (uint32_t i = 0; i < sec.count; ++i) {
            sec.item_offs.push_back((uint32_t)pos);
            if (!transcode_encoded_array(b, pos, limit, out, canon, 0)) return fail("bad encoded_array");
            sec.item_offs.push_back((uint32_t)pos);
        }
        sec.byte_len = (uint32_t)(pos - sec.offset);
        return canon ? true : fail("non-canonical encoded_array");
    }
    case TY_ANNOT_DIR: {
        if (pos & 3u) return fail("unaligned annot_dir section");
        if (sec.count > (limit - pos) / 16u) return fail("annot_dir count oob");
        sec.item_offs.reserve((size_t)sec.count * 2u);
        for (uint32_t i = 0; i < sec.count; ++i) {
            if (i && !dex_align4_in(b, pos, limit)) return fail("unaligned annot_dir");
            if (i) dex_align4_out(out);
            if (pos + 16 > limit) return fail("annot_dir hdr oob");
            sec.item_offs.push_back((uint32_t)pos);
            uint64_t pairs = (uint64_t)rd32(b + pos + 4) + rd32(b + pos + 8) + rd32(b + pos + 12);
            if (pairs * 8u > limit - (pos + 16)) return fail("annot_dir body oob");
            size_t len = 16u + (size_t)pairs * 8u;
            if (out) out->insert(out->end(), b + pos, b + pos + len);
            pos += len;
            sec.item_offs.push_back((uint32_t)pos);
        }
        sec.byte_len = (uint32_t)(pos - sec.offset);
        return true;
    }
    case TY_HIDDENAPI: {
        if (sec.count != 1 || pos + 4 > limit) return fail("hiddenapi hdr oob");
        uint32_t tsz = rd32(b + pos);
        if (tsz < 4u + 4u * cdefs_cnt || tsz > limit - pos) return fail("hiddenapi body oob");
        sec.byte_len = tsz;
        if (out) out->insert(out->end(), b + pos, b + pos + tsz);
        return true;
    }
    default: return fail("unknown map section type");
    }
}

inline void write_logical_frame(const LogicalDex& d, uint32_t total_size, Bytes& out) {
    const uint32_t hoff = d.hoff, hsize = d.ver >= 41 ? 0x78u : 0x70u, lend = hoff + d.fsize;
    // Write map_list (0x1000)
    wr32(&out[d.map_off], (uint32_t)d.secs.size());
    for (size_t i = 0; i < d.secs.size(); ++i) {
        uint8_t* m = &out[d.map_off + 4 + 12 * i];
        wr16(m, d.secs[i].type);
        wr16(m + 2, d.secs[i].unused);
        wr32(m + 4, d.secs[i].count);
        wr32(m + 8, d.secs[i].offset);
    }
    // Write header_item (0x0000)
    uint8_t* h = &out[hoff];
    memcpy(h, "dex\n0", 5);
    h[5] = (uint8_t)('0' + d.ver / 10);
    h[6] = (uint8_t)('0' + d.ver % 10);
    h[7] = 0;
    wr32(h + 32, d.fsize);
    wr32(h + 36, hsize);
    wr32(h + 40, DEX_ENDIAN);
    wr32(h + 44, d.link_size);
    wr32(h + 48, d.link_off);
    wr32(h + 52, d.map_off);
    for (int i = 0; i < 12; ++i) wr32(h + 56 + 4 * i, d.hdr_tables[i]);
    wr32(h + 104, d.data_size);
    wr32(h + 108, d.data_off);
    if (d.ver >= 41) {
        wr32(h + 112, total_size);
        wr32(h + 116, hoff);
    }
    if (d.hdr_flags & 1u) dex_sha1(&out[hoff + 32], d.fsize - 32u, h + 12);
    else memcpy(h + 12, d.raw_sig, 20);
    const uint32_t csum = (d.hdr_flags & 2u) ? dex_adler32(&out[hoff + 12], lend - (hoff + 12u)) : d.raw_csum;
    wr32(h + 8, csum);
}

inline bool parse_logical(const uint8_t* b, size_t total, size_t hoff, LogicalDex& d, Bytes* rebuilt, const char** why) {
    auto fail = [&](const char* msg) { if (why) *why = msg; return false; };
    if (total - hoff < 0x70 || memcmp(b + hoff, "dex\n0", 5) != 0 || b[hoff + 7] != 0) return fail("bad magic");
    if (b[hoff + 5] < '0' || b[hoff + 5] > '9' || b[hoff + 6] < '0' || b[hoff + 6] > '9') return fail("bad ver");
    d.ver = (uint8_t)((b[hoff + 5] - '0') * 10 + (b[hoff + 6] - '0'));
    if (d.ver < 35 || d.ver == 36 || d.ver > 41) return fail("unsupported dex version");
    const uint32_t hsize = d.ver >= 41 ? 0x78u : 0x70u;
    if (total - hoff < hsize) return fail("truncated header");
    d.hoff = (uint32_t)hoff;
    d.fsize = rd32(b + hoff + 32);
    if (rd32(b + hoff + 36) != hsize || rd32(b + hoff + 40) != DEX_ENDIAN) return fail("bad header_size or endian");
    if (d.fsize < hsize || d.fsize > total - hoff) return fail("bad file_size");
    if (d.ver >= 41) {
        if (rd32(b + hoff + 112) != total || rd32(b + hoff + 116) != hoff) return fail("bad v041 container bounds");
    } else if (hoff != 0 || d.fsize != total) {
        return fail("single dex size mismatch");
    }
    const size_t lend = hoff + d.fsize;
    for (size_t at = 44; at < 112; at += 4)
        if (rd32(b + hoff + at) > INT32_MAX) return fail("header word too large");
    d.link_size = rd32(b + hoff + 44);
    d.link_off = rd32(b + hoff + 48);
    d.map_off = rd32(b + hoff + 52);
    for (int i = 0; i < 12; ++i) d.hdr_tables[i] = rd32(b + hoff + 56 + 4 * i);
    d.data_size = rd32(b + hoff + 104);
    d.data_off = rd32(b + hoff + 108);
    if (d.link_size && (d.link_off < hoff + hsize || d.link_off > lend || d.link_size > lend - d.link_off))
        return fail("bad link bounds");
    if (d.map_off < hoff + hsize || d.map_off > lend - 4) return fail("bad map_off");
    const uint32_t mcnt = rd32(b + d.map_off);
    if (mcnt == 0 || mcnt > MAX_DEX_SECTIONS || mcnt * 12u + 4u > lend - d.map_off) return fail("bad map_list count");

    d.secs.resize(mcnt);
    for (uint32_t i = 0; i < mcnt; ++i) {
        const uint8_t* m = b + d.map_off + 4 + 12 * i;
        d.secs[i].type = rd16(m);
        d.secs[i].unused = rd16(m + 2);
        d.secs[i].count = rd32(m + 4);
        d.secs[i].offset = rd32(m + 8);
        for (uint32_t j = 0; j < i; ++j)
            if (d.secs[j].type == d.secs[i].type) return fail("duplicate map section type");
    }

    const DexSec *header = d.find(TY_HEADER), *map = d.find(TY_MAP_LIST);
    if ((header && header->offset != hoff) || !map || map->offset != d.map_off) return fail("misplaced header or map");

    size_t pos = hoff;
    for (uint32_t i = 0; i < mcnt; ++i) {
        DexSec& s = d.secs[i];
        if (s.offset < pos || s.offset > lend || !dex_zero_range(b, pos, s.offset)) return fail("non-zero section gap");
        if (rebuilt) rebuilt->resize(s.offset, 0);
        size_t next_bound = i + 1 < mcnt ? d.secs[i + 1].offset : (d.link_size && d.link_off >= s.offset ? d.link_off : lend);
        if (next_bound < s.offset || next_bound > lend) return fail("unsorted map_list");
        if (!parse_section(b, hsize, d.hdr_tables[10], s, next_bound, rebuilt, why)) return false;
        pos = (size_t)s.offset + s.byte_len;
    }
    if (d.link_size) {
        if (d.link_off < pos || !dex_zero_range(b, pos, d.link_off)) return fail("gap before link_data");
        if (rebuilt) {
            rebuilt->resize(d.link_off, 0);
            rebuilt->insert(rebuilt->end(), b + d.link_off, b + d.link_off + d.link_size);
        }
        pos = (size_t)d.link_off + d.link_size;
    }
    if (!dex_zero_range(b, pos, lend)) return fail("non-zero trailing bytes");
    if (rebuilt) rebuilt->resize(lend, 0);

    d.std_tables = true;
    for (uint16_t ty = TY_STRING_ID; ty <= TY_CLASS_DEF; ++ty) {
        const DexSec* s = d.find(ty);
        uint32_t exp_cnt = s ? s->count : 0, exp_off = s ? s->offset : 0;
        int k = (ty - TY_STRING_ID) * 2;
        if (d.hdr_tables[k] != exp_cnt || d.hdr_tables[k + 1] != exp_off) d.std_tables = false;
    }
    d.raw_csum = rd32(b + hoff + 8);
    memcpy(d.raw_sig, b + hoff + 12, 20);
    if (rebuilt) {
        uint8_t calc_sig[20];
        dex_sha1(b + hoff + 32, d.fsize - 32u, calc_sig);
        uint32_t calc_csum = dex_adler32(b + hoff + 12, d.fsize - 12u);
        d.hdr_flags = (uint8_t)((memcmp(d.raw_sig, calc_sig, 20) == 0 ? 1u : 0u) | (d.raw_csum == calc_csum ? 2u : 0u));
        write_logical_frame(d, (uint32_t)total, *rebuilt);
    }
    return true;
}

inline bool parse_dex_fast(Bytes raw, DexFile& dex) {
    if (raw.size() < 0x70 || raw.size() > (size_t)INT32_MAX || memcmp(raw.data(), "dex\n0", 5) != 0) return false;
    dex.parts.clear();
    for (size_t pos = 0; pos < raw.size();) {
        LogicalDex part;
        if (!parse_logical(raw.data(), raw.size(), pos, part, nullptr, nullptr)) return false;
        pos += part.fsize;
        dex.parts.push_back(std::move(part));
    }
    dex.raw = std::move(raw);
    return true;
}

inline bool parse_dex(Bytes raw, DexFile& dex, const char** reason = nullptr) {
    if (raw.size() < 0x70 || raw.size() > (size_t)INT32_MAX || memcmp(raw.data(), "dex\n0", 5) != 0) {
        if (reason) *reason = "not a dex header";
        return false;
    }
    dex.parts.clear();
    Bytes rebuilt;
    rebuilt.reserve(raw.size());
    for (size_t pos = 0; pos < raw.size();) {
        LogicalDex part;
        if (!parse_logical(raw.data(), raw.size(), pos, part, &rebuilt, reason)) return false;
        if (dex.parts.size() == MAX_DEX_PARTS) {
            if (reason) *reason = "too many dex parts";
            return false;
        }
        pos += part.fsize;
        dex.parts.push_back(std::move(part));
    }
    if (rebuilt.size() != raw.size() || memcmp(rebuilt.data(), raw.data(), raw.size()) != 0) {
        if (reason) *reason = "rebuilt bytes differ from input";
        return false;
    }
    dex.raw = std::move(raw);
    return true;
}

#endif
