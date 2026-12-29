#ifndef NOMON_ANDROID_PACK_DEX_H
#define NOMON_ANDROID_PACK_DEX_H
// Encodes a parsed DEX file against one or more old DEX shards in bottom-up index/offset dependency order.
#include "dex_map.h"
#include "pack_elf.h"

struct OldDexRef {
    const DexFile* dex = nullptr;
    const LogicalDex* part = nullptr;
};

class DexPacker {
    Patch& patch;
    const DexFile& now;
    const std::vector<OldDexRef>& refs;

    void write_planned(const Bytes& old_cat, const uint8_t* now_p, uint32_t len, size_t unit, size_t key,
                       StreamId diff_id, StreamId extra_id) {
        if (!len) return;
        const Bytes target(now_p, now_p + len);
        const size_t u = common_unit(old_cat.size(), target.size(), unit);
        const Plan plan = join(match(Index(old_cat.data(), old_cat.size(), u, key), target.data(), target.size()));
        write_plan(plan, u, patch.st, (PlanId)ST_DEX_ADD);
        Bytes guess(target.size());
        copy_planned(old_cat, plan, guess.data());
        write_residual(plan, target, guess, patch.st[diff_id], patch.st[extra_id]);
    }

    template <class Make>
    void pack_step(const LogicalDex& np, uint16_t ty, size_t unit, size_t key, StreamId diff_id, StreamId extra_id,
                   Make make_for_ref) {
        const DexSec* ns = np.find(ty);
        if (!ns || !ns->byte_len) return;
        Bytes cat;
        for (size_t r = 0; r < refs.size(); ++r) {
            Bytes piece = make_for_ref(r);
            cat.insert(cat.end(), piece.begin(), piece.end());
        }
        write_planned(cat, now.raw.data() + ns->offset, ns->byte_len, unit, key, diff_id, extra_id);
    }

    void write_part_meta(const LogicalDex& d) {
        BufW& m = patch.st[ST_DEX_META];
        m.u8(d.ver);
        m.u8(d.hdr_flags);
        if (!(d.hdr_flags & 1u)) m.bytes(d.raw_sig, 20);
        if (!(d.hdr_flags & 2u)) m.u32(d.raw_csum);
        m.uvar(d.fsize);
        m.uvar(d.link_size);
        m.uvar(d.link_off);
        m.uvar(d.data_size);
        m.uvar(d.data_off);
        m.u8(d.std_tables ? 1 : 0);
        if (!d.std_tables)
            for (uint32_t v : d.hdr_tables) m.uvar(v);
        m.uvar(d.secs.size());
        for (const DexSec& s : d.secs) {
            m.uvar(s.type);
            m.uvar(s.unused);
            m.uvar(s.count);
            m.uvar(s.offset);
            m.uvar(s.byte_len);
        }
    }

    void pack_part(const LogicalDex& np) {
        std::vector<DexMaps> maps(refs.size());
        const uint8_t* nr = now.raw.data();
        const size_t ntot = now.raw.size();
        auto shift_of = [&](size_t r, uint16_t ty) -> int64_t {
            const DexSec *os = refs[r].part->find(ty), *ns = np.find(ty);
            return os && ns ? (int64_t)ns->offset - (int64_t)os->offset : 0;
        };

        // 1. string_data -> string_ids -> map_str
        pack_step(np, TY_STRING_DATA, 1, 8, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, [&](size_t r) {
            const DexSec* os = refs[r].part->find(TY_STRING_DATA);
            return os ? Bytes(refs[r].dex->raw.data() + os->offset, refs[r].dex->raw.data() + os->offset + os->byte_len)
                      : Bytes{};
        });
        if (const DexSec* sids = np.find(TY_STRING_ID); sids && sids->byte_len) {
            Bytes guess = predict_string_ids(nr, np.find(TY_STRING_DATA), sids->count);
            subtract(nr + sids->offset, guess.data(), guess.size());
            write_sparse(guess.data(), guess.size(), patch.st[ST_DEX_ID_DIFF]);
        }
        {
            StrIndex sidx(nr, ntot, np.find(TY_STRING_ID), np.find(TY_STRING_DATA));
            for (size_t r = 0; r < refs.size(); ++r)
                maps[r].str = sidx.map_old(refs[r].dex->raw.data(), refs[r].dex->raw.size(),
                                           refs[r].part->find(TY_STRING_ID));
        }

        // 2. type_ids -> map_type
        std::vector<Bytes> trans(refs.size());
        std::vector<std::vector<uint32_t>> toffs(refs.size());
        auto map_fixed = [&](uint16_t ty, uint32_t stride, IdMap DexMaps::* field) {
            if (const DexSec* ns = np.find(ty)) {
                FixedIndex fidx(nr + ns->offset, ns->count, stride);
                for (size_t r = 0; r < refs.size(); ++r) {
                    const DexSec* os = refs[r].part->find(ty);
                    maps[r].*field = fidx.map_old(trans[r], os ? os->count : 0);
                }
            }
        };
        auto map_offs = [&](uint16_t ty, OffMap DexMaps::* field) {
            if (const DexSec* ns = np.find(ty)) {
                OffIndex oidx(nr, ns->item_offs);
                for (size_t r = 0; r < refs.size(); ++r)
                    if (const DexSec* os = refs[r].part->find(ty))
                        maps[r].*field = oidx.map_old(trans[r], os->item_offs, toffs[r], shift_of(r, ty));
            }
        };

        pack_step(np, TY_TYPE_ID, 4, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_types(refs[r].dex->raw.data(), refs[r].part->find(TY_TYPE_ID), maps[r].str);
        });
        map_fixed(TY_TYPE_ID, 4, &DexMaps::type);

        // 3. type_list -> map_tlist
        pack_step(np, TY_TYPE_LIST, 2, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_type_lists(refs[r].dex->raw.data(), refs[r].part->find(TY_TYPE_LIST),
                                                   maps[r].type, toffs[r]);
        });
        map_offs(TY_TYPE_LIST, &DexMaps::tlist);

        // 4. proto_ids -> map_proto
        pack_step(np, TY_PROTO_ID, 4, 12, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_protos(refs[r].dex->raw.data(), refs[r].part->find(TY_PROTO_ID), maps[r]);
        });
        map_fixed(TY_PROTO_ID, 12, &DexMaps::proto);

        // 5. field_ids, method_ids, method_handles
        pack_step(np, TY_FIELD_ID, 4, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_members(refs[r].dex->raw.data(), refs[r].part->find(TY_FIELD_ID),
                                                maps[r].type, maps[r].type, maps[r].str);
        });
        map_fixed(TY_FIELD_ID, 8, &DexMaps::field);

        pack_step(np, TY_METHOD_ID, 4, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_members(refs[r].dex->raw.data(), refs[r].part->find(TY_METHOD_ID),
                                                maps[r].type, maps[r].proto, maps[r].str);
        });
        map_fixed(TY_METHOD_ID, 8, &DexMaps::method);

        pack_step(np, TY_METHOD_HANDLE, 4, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_method_handles(refs[r].dex->raw.data(), refs[r].part->find(TY_METHOD_HANDLE),
                                                       maps[r]);
        });
        map_fixed(TY_METHOD_HANDLE, 8, &DexMaps::mh);

        // 6. annotations, encoded_arrays, call_sites, annotation_sets, annotations_directory
        pack_step(np, TY_ANNOTATION, 1, 8, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, [&](size_t r) {
            return trans[r] = translate_annotations(refs[r].dex->raw.data(), refs[r].part->find(TY_ANNOTATION),
                                                    maps[r], toffs[r]);
        });
        map_offs(TY_ANNOTATION, &DexMaps::ann);

        pack_step(np, TY_ENCODED_ARRAY, 1, 8, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, [&](size_t r) {
            return trans[r] = translate_encoded_arrays(refs[r].dex->raw.data(), refs[r].part->find(TY_ENCODED_ARRAY),
                                                       maps[r], toffs[r]);
        });
        map_offs(TY_ENCODED_ARRAY, &DexMaps::earr);

        pack_step(np, TY_CALL_SITE_ID, 4, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_call_sites(refs[r].dex->raw.data(), refs[r].part->find(TY_CALL_SITE_ID),
                                                   maps[r].earr);
        });
        map_fixed(TY_CALL_SITE_ID, 4, &DexMaps::cs);

        pack_step(np, TY_ANNOT_SET, 4, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_off_lists(refs[r].dex->raw.data(), refs[r].part->find(TY_ANNOT_SET),
                                                  maps[r].ann, true, toffs[r]);
        });
        map_offs(TY_ANNOT_SET, &DexMaps::aset);

        pack_step(np, TY_ANNOT_REF_LIST, 4, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_off_lists(refs[r].dex->raw.data(), refs[r].part->find(TY_ANNOT_REF_LIST),
                                                  maps[r].aset, false, toffs[r]);
        });
        map_offs(TY_ANNOT_REF_LIST, &DexMaps::aref);

        pack_step(np, TY_ANNOT_DIR, 4, 8, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return trans[r] = translate_annot_dirs(refs[r].dex->raw.data(), refs[r].part->find(TY_ANNOT_DIR),
                                                   maps[r], toffs[r]);
        });
        map_offs(TY_ANNOT_DIR, &DexMaps::adir);

        // 7. debug_info -> map_dbg
        pack_step(np, TY_DEBUG_INFO, 1, 8, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, [&](size_t r) {
            return trans[r] = translate_debug_info(refs[r].dex->raw.data(), refs[r].part->find(TY_DEBUG_INFO),
                                                   maps[r], toffs[r]);
        });
        map_offs(TY_DEBUG_INFO, &DexMaps::dbg);

        // 8. code_item -> map_code
        pack_step(np, TY_CODE, 2, 12, ST_DEX_CODE_DIFF, ST_DEX_CODE_EXTRA, [&](size_t r) {
            return trans[r] = translate_code_items(refs[r].dex->raw.data(), refs[r].part->find(TY_CODE),
                                                   maps[r], toffs[r]);
        });
        map_offs(TY_CODE, &DexMaps::code);

        // 9. class_data -> map_cdata
        pack_step(np, TY_CLASS_DATA, 1, 8, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, [&](size_t r) {
            return trans[r] = translate_class_data(refs[r].dex->raw.data(), refs[r].part->find(TY_CLASS_DATA),
                                                   maps[r], toffs[r]);
        });
        if (np.find(TY_CLASS_DEF)) map_offs(TY_CLASS_DATA, &DexMaps::cdata);

        // 10. class_defs, hiddenapi, link_data
        pack_step(np, TY_CLASS_DEF, 4, 16, ST_DEX_ID_DIFF, ST_DEX_ID_EXTRA, [&](size_t r) {
            return translate_class_defs(refs[r].dex->raw.data(), refs[r].part->find(TY_CLASS_DEF), maps[r]);
        });
        pack_step(np, TY_HIDDENAPI, 1, 8, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA, [&](size_t r) {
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
            write_planned(old_links, nr + np.link_off, np.link_size, 1, 8, ST_DEX_DATA_DIFF, ST_DEX_DATA_EXTRA);
        }
    }

public:
    DexPacker(Patch& out, const DexFile& target, const std::vector<OldDexRef>& old_refs)
        : patch(out), now(target), refs(old_refs) {}

    void run(const std::vector<uint32_t>& shard_ids) {
        BufW& m = patch.st[ST_DEX_META];
        m.uvar(now.raw.size());
        m.uvar(shard_ids.size());
        for (uint32_t id : shard_ids) m.uvar(id);
        m.uvar(now.parts.size());
        for (const LogicalDex& part : now.parts) write_part_meta(part);
        for (const LogicalDex& part : now.parts) pack_part(part);
    }
};

#endif
