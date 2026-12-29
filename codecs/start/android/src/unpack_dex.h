#ifndef NOMON_ANDROID_UNPACK_DEX_H
#define NOMON_ANDROID_UNPACK_DEX_H
// Rebuilds a DEX file byte-for-byte from old DEX shards and the streams written by src/pack_dex.h.
#include "dex_map.h"
#include "unpack_elf.h"

struct OldDexRef {
    const DexFile* dex = nullptr;
    const LogicalDex* part = nullptr;
};

class DexUnpacker {
    Streams& s;
    const std::vector<OldDexRef>& refs;
    Bytes out;
    std::vector<LogicalDex> parts;

    void read_planned(const Bytes& old_cat, uint8_t* dst, uint32_t len, size_t unit, StreamId diff_id,
                      StreamId extra_id) {
        if (!len) return;
        const size_t u = common_unit(old_cat.size(), len, unit);
        const Plan plan = read_plan(s.st, (PlanId)ST_DEX_ADD, len, u);
        copy_planned(old_cat, plan, dst);
        apply_residual(plan, dst, s.st[diff_id], s.st[extra_id]);
    }

    template <class Make>
    DexSec* unpack_step(LogicalDex& np, uint16_t ty, size_t unit, StreamId diff_id, StreamId extra_id, bool var_items,
                        Make make_for_ref) {
        DexSec* ns = nullptr;
        for (DexSec& sec : np.secs) if (sec.type == ty) { ns = &sec; break; }
        if (!ns || !ns->byte_len) return ns;
        Bytes cat;
        for (size_t r = 0; r < refs.size(); ++r) {
            Bytes piece = make_for_ref(r);
            cat.insert(cat.end(), piece.begin(), piece.end());
        }
        read_planned(cat, out.data() + ns->offset, ns->byte_len, unit, diff_id, extra_id);
        if (var_items && !scan_section_offs(out.data(), out.size(), *ns)) die("corrupt reconstructed dex section");
        return ns;
    }

    LogicalDex read_part_meta(size_t hoff, size_t total) {
        BufR& m = s.st[ST_DEX_META];
        LogicalDex d;
        d.hoff = (uint32_t)hoff;
        d.ver = m.u8();
        d.hdr_flags = m.u8();
        if (d.ver < 35 || d.ver == 36 || d.ver > 41 || d.hdr_flags > 3) die("bad dex header meta");
        const uint32_t hsize = d.ver >= 41 ? 0x78u : 0x70u;
        if (!(d.hdr_flags & 1u)) memcpy(d.raw_sig, m.slice(20), 20);
        if (!(d.hdr_flags & 2u)) d.raw_csum = m.u32();
        d.fsize = (uint32_t)m.size();
        if (d.fsize < hsize || d.fsize > total - hoff) die("dex part outside file");
        const size_t lend = hoff + d.fsize;
        d.link_size = (uint32_t)m.size();
        d.link_off = (uint32_t)m.size();
        d.data_size = (uint32_t)m.size();
        d.data_off = (uint32_t)m.size();
        if (d.link_size && (d.link_off < hoff + hsize || d.link_off > lend || d.link_size > lend - d.link_off))
            die("bad dex link bounds");
        d.std_tables = m.u8() != 0;
        if (!d.std_tables)
            for (uint32_t& v : d.hdr_tables) v = (uint32_t)m.size();
        const size_t mcnt = m.size();
        if (mcnt == 0 || mcnt > MAX_DEX_SECTIONS) die("bad dex map count");
        d.secs.resize(mcnt);
        size_t pos = hoff;
        bool has_map = false;
        for (size_t i = 0; i < mcnt; ++i) {
            DexSec& sec = d.secs[i];
            sec.type = (uint16_t)m.size();
            sec.unused = (uint16_t)m.size();
            sec.count = (uint32_t)m.size();
            sec.offset = (uint32_t)m.size();
            sec.byte_len = (uint32_t)m.size();
            for (size_t j = 0; j < i; ++j)
                if (d.secs[j].type == sec.type) die("duplicate dex section");
            if (sec.offset < pos || sec.offset > lend || sec.byte_len > lend - sec.offset)
                die("overlapping dex sections");
            pos = (size_t)sec.offset + sec.byte_len;
            if (sec.type == TY_HEADER && (sec.offset != hoff || sec.byte_len != hsize)) die("bad header sec");
            if (sec.type == TY_MAP_LIST) {
                if (has_map || sec.byte_len != 4u + 12u * mcnt) die("bad map_list sec");
                d.map_off = sec.offset;
                has_map = true;
            }
        }
        if (!has_map) die("missing map_list");
        if (d.link_size && d.link_off < pos) die("link_data overlaps sections");
        if (d.std_tables) {
            for (uint16_t ty = TY_STRING_ID; ty <= TY_CLASS_DEF; ++ty) {
                const DexSec* sec = d.find(ty);
                int k = (ty - TY_STRING_ID) * 2;
                d.hdr_tables[k] = sec ? sec->count : 0;
                d.hdr_tables[k + 1] = sec ? sec->offset : 0;
            }
        }
        return d;
    }

    void unpack_part(LogicalDex& np) {
        std::vector<DexMaps> maps(refs.size());
        const uint8_t* nr = out.data();
        const size_t ntot = out.size();
        auto shift_of = [&](size_t r, uint16_t ty) -> int64_t {
            const DexSec *os = refs[r].part->find(ty), *ns = np.find(ty);
            return os && ns ? (int64_t)ns->offset - (int64_t)os->offset : 0;
        };

        unpack_step(np, TY_STRING_DATA, 1, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, false, [&](size_t r) {
            const DexSec* os = refs[r].part->find(TY_STRING_DATA);
            return os ? Bytes(refs[r].dex->raw.data() + os->offset, refs[r].dex->raw.data() + os->offset + os->byte_len)
                      : Bytes{};
        });
        if (const DexSec* sids = np.find(TY_STRING_ID)) {
            if ((uint64_t)sids->count * 4u != sids->byte_len) die("bad string_ids len");
            if (sids->byte_len) {
                Bytes guess = predict_string_ids(nr, np.find(TY_STRING_DATA), sids->count);
                memcpy(out.data() + sids->offset, guess.data(), guess.size());
                add_sparse(out.data() + sids->offset, guess.size(), s.st[ST_DEX_ID_DIFF]);
            }
        }
        {
            StrIndex sidx(nr, ntot, np.find(TY_STRING_ID), np.find(TY_STRING_DATA));
            for (size_t r = 0; r < refs.size(); ++r)
                maps[r].str = sidx.map_old(refs[r].dex->raw.data(), refs[r].dex->raw.size(),
                                           refs[r].part->find(TY_STRING_ID));
        }

        std::vector<Bytes> trans(refs.size());
        std::vector<std::vector<uint32_t>> toffs(refs.size());
        auto map_fixed = [&](const DexSec* ns, uint16_t ty, uint32_t stride, IdMap DexMaps::* field) {
            if (!ns) return;
            if ((uint64_t)ns->count * stride != ns->byte_len) die("bad fixed dex section len");
            if (!ns->byte_len) return;
            FixedIndex fidx(nr + ns->offset, ns->count, stride);
            for (size_t r = 0; r < refs.size(); ++r) {
                const DexSec* os = refs[r].part->find(ty);
                maps[r].*field = fidx.map_old(trans[r], os ? os->count : 0);
            }
        };
        auto map_offs = [&](const DexSec* ns, uint16_t ty, OffMap DexMaps::* field) {
            if (!ns) return;  // but an empty section counts: the packer moves offsets into it as well
            OffIndex oidx(nr, ns->item_offs);
            for (size_t r = 0; r < refs.size(); ++r)
                if (const DexSec* os = refs[r].part->find(ty))
                    maps[r].*field = oidx.map_old(trans[r], os->item_offs, toffs[r], shift_of(r, ty));
        };

        map_fixed(
            unpack_step(np, TY_TYPE_ID, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, false,
                        [&](size_t r) {
                            return trans[r] = translate_types(refs[r].dex->raw.data(), refs[r].part->find(TY_TYPE_ID),
                                                              maps[r].str);
                        }),
            TY_TYPE_ID, 4, &DexMaps::type);

        map_offs(
            unpack_step(np, TY_TYPE_LIST, 2, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, true,
                        [&](size_t r) {
                            return trans[r] = translate_type_lists(
                                       refs[r].dex->raw.data(), refs[r].part->find(TY_TYPE_LIST), maps[r].type, toffs[r]);
                        }),
            TY_TYPE_LIST, &DexMaps::tlist);

        map_fixed(
            unpack_step(np, TY_PROTO_ID, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, false,
                        [&](size_t r) {
                            return trans[r] =
                                       translate_protos(refs[r].dex->raw.data(), refs[r].part->find(TY_PROTO_ID), maps[r]);
                        }),
            TY_PROTO_ID, 12, &DexMaps::proto);

        map_fixed(
            unpack_step(np, TY_FIELD_ID, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, false,
                        [&](size_t r) {
                            return trans[r] = translate_members(refs[r].dex->raw.data(), refs[r].part->find(TY_FIELD_ID),
                                                                maps[r].type, maps[r].type, maps[r].str);
                        }),
            TY_FIELD_ID, 8, &DexMaps::field);

        map_fixed(
            unpack_step(np, TY_METHOD_ID, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, false,
                        [&](size_t r) {
                            return trans[r] = translate_members(refs[r].dex->raw.data(), refs[r].part->find(TY_METHOD_ID),
                                                                maps[r].type, maps[r].proto, maps[r].str);
                        }),
            TY_METHOD_ID, 8, &DexMaps::method);

        map_fixed(
            unpack_step(np, TY_METHOD_HANDLE, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, false,
                        [&](size_t r) {
                            return trans[r] = translate_method_handles(
                                       refs[r].dex->raw.data(), refs[r].part->find(TY_METHOD_HANDLE), maps[r]);
                        }),
            TY_METHOD_HANDLE, 8, &DexMaps::mh);

        map_offs(
            unpack_step(np, TY_ANNOTATION, 1, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, true,
                        [&](size_t r) {
                            return trans[r] = translate_annotations(
                                       refs[r].dex->raw.data(), refs[r].part->find(TY_ANNOTATION), maps[r], toffs[r]);
                        }),
            TY_ANNOTATION, &DexMaps::ann);

        map_offs(
            unpack_step(np, TY_ENCODED_ARRAY, 1, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, true,
                        [&](size_t r) {
                            return trans[r] = translate_encoded_arrays(
                                       refs[r].dex->raw.data(), refs[r].part->find(TY_ENCODED_ARRAY), maps[r], toffs[r]);
                        }),
            TY_ENCODED_ARRAY, &DexMaps::earr);

        map_fixed(
            unpack_step(np, TY_CALL_SITE_ID, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, false,
                        [&](size_t r) {
                            return trans[r] = translate_call_sites(
                                       refs[r].dex->raw.data(), refs[r].part->find(TY_CALL_SITE_ID), maps[r].earr);
                        }),
            TY_CALL_SITE_ID, 4, &DexMaps::cs);

        map_offs(
            unpack_step(np, TY_ANNOT_SET, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, true,
                        [&](size_t r) {
                            return trans[r] = translate_off_lists(
                                       refs[r].dex->raw.data(), refs[r].part->find(TY_ANNOT_SET), maps[r].ann, true, toffs[r]);
                        }),
            TY_ANNOT_SET, &DexMaps::aset);

        map_offs(
            unpack_step(np, TY_ANNOT_REF_LIST, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, true,
                        [&](size_t r) {
                            return trans[r] = translate_off_lists(refs[r].dex->raw.data(),
                                                                  refs[r].part->find(TY_ANNOT_REF_LIST), maps[r].aset,
                                                                  false, toffs[r]);
                        }),
            TY_ANNOT_REF_LIST, &DexMaps::aref);

        map_offs(
            unpack_step(np, TY_ANNOT_DIR, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, true,
                        [&](size_t r) {
                            return trans[r] = translate_annot_dirs(
                                       refs[r].dex->raw.data(), refs[r].part->find(TY_ANNOT_DIR), maps[r], toffs[r]);
                        }),
            TY_ANNOT_DIR, &DexMaps::adir);

        map_offs(
            unpack_step(np, TY_DEBUG_INFO, 1, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, true,
                        [&](size_t r) {
                            return trans[r] = translate_debug_info(
                                       refs[r].dex->raw.data(), refs[r].part->find(TY_DEBUG_INFO), maps[r], toffs[r]);
                        }),
            TY_DEBUG_INFO, &DexMaps::dbg);

        map_offs(
            unpack_step(np, TY_CODE, 2, ST_DEX_CODE_DIFF, ST_DEX_CODE_EXTRA, true,
                        [&](size_t r) {
                            return trans[r] = translate_code_items(refs[r].dex->raw.data(), refs[r].part->find(TY_CODE),
                                                                   maps[r], toffs[r]);
                        }),
            TY_CODE, &DexMaps::code);

        const bool need_cdata_map = np.find(TY_CLASS_DEF) != nullptr;
        const DexSec* cdata_ns = unpack_step(np, TY_CLASS_DATA, 1, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, need_cdata_map,
                                             [&](size_t r) {
                                                 return trans[r] = translate_class_data(
                                                            refs[r].dex->raw.data(), refs[r].part->find(TY_CLASS_DATA),
                                                            maps[r], toffs[r]);
                                             });
        if (need_cdata_map) map_offs(cdata_ns, TY_CLASS_DATA, &DexMaps::cdata);

        if (const DexSec* ns = unpack_step(np, TY_CLASS_DEF, 4, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, false, [&](size_t r) {
                return translate_class_defs(refs[r].dex->raw.data(), refs[r].part->find(TY_CLASS_DEF), maps[r]);
            })) {
            if ((uint64_t)ns->count * 32u != ns->byte_len) die("bad class_defs len");
        }
        unpack_step(np, TY_HIDDENAPI, 1, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, false, [&](size_t r) {
            const DexSec* os = refs[r].part->find(TY_HIDDENAPI);
            return os ? Bytes(refs[r].dex->raw.data() + os->offset, refs[r].dex->raw.data() + os->offset + os->byte_len)
                      : Bytes{};
        });
        if (np.link_size) {
            Bytes old_links;
            for (const OldDexRef& ref : refs)
                if (ref.part->link_size)
                    old_links.insert(old_links.end(), ref.dex->raw.data() + ref.part->link_off,
                                     ref.dex->raw.data() + ref.part->link_off + ref.part->link_size);
            read_planned(old_links, out.data() + np.link_off, np.link_size, 1, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA);
        }
    }

public:
    DexUnpacker(Streams& streams, const std::vector<OldDexRef>& old_refs) : s(streams), refs(old_refs) {}

    Bytes run(size_t total_size) {
        BufR& m = s.st[ST_DEX_META];
        out.assign(total_size, 0);
        const size_t part_cnt = m.size();
        if (part_cnt == 0 || part_cnt > MAX_DEX_PARTS) die("bad dex container part count");
        parts.reserve(part_cnt);
        size_t pos = 0;
        for (size_t i = 0; i < part_cnt; ++i) {
            parts.push_back(read_part_meta(pos, total_size));
            pos += parts.back().fsize;
        }
        if (pos != total_size) die("dex parts do not fill file");
        for (LogicalDex& part : parts) unpack_part(part);
        for (const LogicalDex& part : parts) write_logical_frame(part, (uint32_t)total_size, out);
        return out;
    }
};

#endif
