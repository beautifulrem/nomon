#include "common.h"
#include "elf_common.h"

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

static std::vector<uint8_t> unpack_bsdiff_raw(const uint8_t* old_d, size_t old_n, uint64_t new_sz_u64,
                                              BufR& add_r, BufR& ext_r, BufR& seek_r,
                                              BufR& diff_r, BufR& extra_r, uint64_t max_bytes) {
    if (new_sz_u64 > max_bytes) die("unpack_bsdiff_raw: size exceeds limit");
    size_t new_sz = (size_t)new_sz_u64;
    std::vector<uint8_t> out(new_sz);
    bsdiff_apply_sparse(old_d, old_n, add_r, ext_r, seek_r, diff_r, extra_r, out.data(), new_sz);
    return out;
}

static std::vector<uint8_t> unpack_zip_diff(const std::vector<uint8_t>& old_buf, BufR st[NUM_STREAMS],
                                            uint64_t max_bytes) {
    BufR& mr = st[ST_META];
    BufR& zr = st[ST_ZIP_DATA];
    uint64_t new_sz_u64 = mr.uvar();
    if (new_sz_u64 > max_bytes) die("unpack_zip_diff: size exceeds limit");
    size_t new_sz = (size_t)new_sz_u64;
    std::vector<ZipEntry> old_entries;
    uint32_t old_cd_off = 0, old_cd_sz = 0, old_eocd = 0;
    if (!parse_zip(old_buf.data(), old_buf.size(), old_entries, old_cd_off, old_cd_sz, old_eocd))
        die("unpack_zip_diff: failed to parse old zip");
    std::vector<uint8_t> old_skel;
    std::vector<uint32_t> old_order;
    if (!zip_extract_skeleton(old_buf.data(), old_buf.size(), old_entries, old_cd_off, old_cd_sz, old_skel, old_order))
        die("unpack_zip_diff: failed to extract old skeleton");

    uint64_t new_skel_sz = mr.uvar();
    auto new_skel = unpack_bsdiff_raw(old_skel.data(), old_skel.size(), new_skel_sz,
                                      st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                      st[ST_DATA_DIFF], zr, max_bytes);

    uint64_t num_entries_u64 = mr.uvar();
    if (num_entries_u64 > max_bytes) die("unpack_zip_diff: entry count exceeds limit");
    size_t num_entries = (size_t)num_entries_u64;
    uint32_t new_eocd_in_out = (uint32_t)mr.uvar();

    std::vector<uint8_t> out;
    out.reserve(new_sz);
    std::vector<uint32_t> new_lhoff(num_entries, 0);
    size_t skel_pos = 0;

    for (size_t k = 0; k < num_entries; ++k) {
        size_t pre_gap = (size_t)mr.uvar();
        int64_t cd_idx_delta = mr.svar();
        size_t cd_idx = (size_t)((int64_t)k + cd_idx_delta);
        uint8_t emode = mr.u8();
        uint64_t csize_u64 = mr.uvar();
        if (csize_u64 > new_sz || csize_u64 > new_sz - out.size()) die("zip entry size exceeds limit");
        size_t csize = (size_t)csize_u64;

        if (skel_pos + pre_gap > new_skel.size()) die("zip pre_gap overflow");
        out.insert(out.end(), new_skel.begin() + skel_pos, new_skel.begin() + skel_pos + pre_gap);
        skel_pos += pre_gap;

        if (skel_pos + 30 > new_skel.size() || cd_idx >= num_entries) die("zip lh overflow");
        new_lhoff[cd_idx] = (uint32_t)out.size();
        uint16_t lnlen = rd16(new_skel.data() + skel_pos + 26);
        uint16_t lelen = rd16(new_skel.data() + skel_pos + 28);
        size_t lh_sz = 30 + lnlen + lelen;
        if (skel_pos + lh_sz > new_skel.size()) die("zip lh_sz overflow");
        out.insert(out.end(), new_skel.begin() + skel_pos, new_skel.begin() + skel_pos + lh_sz);
        skel_pos += lh_sz;

        if (emode == 0) {
            size_t old_idx = (size_t)mr.uvar();
            if (old_idx >= old_entries.size() || old_entries[old_idx].csize != csize)
                die("zip copy old_idx invalid");
            const uint8_t* src = old_buf.data() + old_entries[old_idx].data_off;
            out.insert(out.end(), src, src + csize);
        } else if (emode == 1) {
            size_t old_idx = (size_t)mr.uvar();
            if (old_idx >= old_entries.size()) die("zip diff old_idx invalid");
            const uint8_t* osrc = old_buf.data() + old_entries[old_idx].data_off;
            size_t osz = old_entries[old_idx].csize;
            size_t out_start = out.size();
            out.resize(out_start + csize);
            bsdiff_apply_sparse(osrc, osz, st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                st[ST_DATA_DIFF], zr, out.data() + out_start, csize);
        } else if (emode == 2) {
            const uint8_t* rp = zr.slice(csize);
            out.insert(out.end(), rp, rp + csize);
        } else {
            die("zip unknown emode");
        }
    }
    if (skel_pos < new_skel.size())
        out.insert(out.end(), new_skel.begin() + skel_pos, new_skel.end());
    if (out.size() != new_sz) die("zip final size mismatch");

    if (new_eocd_in_out + 22 > out.size()) die("zip eocd out of range");
    uint32_t new_cd_off = rd32(out.data() + new_eocd_in_out + 16);
    size_t pos = new_cd_off;
    for (size_t i = 0; i < num_entries; ++i) {
        if (pos + 46 > out.size()) die("zip cd patch overflow");
        wr32(out.data() + pos + 42, new_lhoff[i]);
        uint16_t nlen = rd16(out.data() + pos + 28);
        uint16_t elen = rd16(out.data() + pos + 30);
        uint16_t clen = rd16(out.data() + pos + 32);
        pos += 46 + nlen + elen + clen;
    }
    return out;
}

static void validate_elf_secs(const std::vector<ElfSec>& new_secs, const std::vector<uint8_t>& kinds,
                              const std::vector<int32_t>& old_idx, size_t new_sz, size_t old_count) {
    for (size_t i = 0; i < new_secs.size(); ++i) {
        if (new_secs[i].has_file_data() && !range_ok(new_secs[i].offset, new_secs[i].size, new_sz))
            die("unpack_elf_diff: new section out of bounds");
        if (kinds[i] != SEC_RAW && kinds[i] != SEC_EH_HDR &&
            (old_idx[i] < 0 || (size_t)old_idx[i] >= old_count))
            die("unpack_elf_diff: invalid old section index");
    }
}

static std::vector<uint8_t> unpack_elf_diff(const std::vector<uint8_t>& old_buf, BufR st[NUM_STREAMS],
                                            TextMissModel& tm, BinArithDec& mdec, uint64_t max_bytes) {
    BufR& mr = st[ST_META];
    uint64_t new_sz_u64 = mr.uvar();
    if (new_sz_u64 > max_bytes) die("unpack_elf_diff: size exceeds limit");
    size_t new_sz = (size_t)new_sz_u64;
    std::vector<ElfSec> old_secs;
    if (!parse_elf64_arm64(old_buf.data(), old_buf.size(), old_secs))
        die("unpack_elf_diff: failed to parse old ELF");

    auto old_gaps = elf_extract_gaps(old_buf.data(), old_buf.size(), old_secs);
    uint64_t new_gaps_sz = mr.uvar();
    auto new_gaps = unpack_bsdiff_raw(old_gaps.data(), old_gaps.size(), new_gaps_sz,
                                      st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                      st[ST_DATA_DIFF], st[ST_DATA_EXTRA], max_bytes);

    uint64_t num_new_u64 = mr.uvar();
    if (num_new_u64 > max_bytes) die("unpack_elf_diff: section count exceeds limit");
    size_t num_new = (size_t)num_new_u64;
    std::vector<ElfSec> new_secs(num_new);
    std::vector<uint8_t> kinds(num_new);
    std::vector<int32_t> old_idx(num_new);
    for (size_t i = 0; i < num_new; ++i) {
        new_secs[i].index = (uint32_t)i;
        new_secs[i].name = mr.str();
        new_secs[i].type = (uint32_t)mr.uvar();
        new_secs[i].flags = mr.uvar();
        new_secs[i].addr = mr.uvar();
        new_secs[i].offset = mr.uvar();
        new_secs[i].size = mr.uvar();
        kinds[i] = mr.u8();
        old_idx[i] = (int32_t)mr.svar();
    }
    validate_elf_secs(new_secs, kinds, old_idx, new_sz, old_secs.size());

    std::vector<uint16_t> shndx_map(old_secs.size(), 0xFFFF);
    for (size_t i = 0; i < num_new; ++i)
        if (old_idx[i] >= 0 && (size_t)old_idx[i] < old_secs.size()) shndx_map[old_idx[i]] = (uint16_t)i;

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

    // Phase A: Parse ctrl streams for base alloc sections & build M
    AddrMap M;
    std::vector<std::vector<CopyChunk>> base_chunks(num_new);
    for (size_t i = 0; i < num_new; ++i) {
        if (old_idx[i] >= 0 && new_secs[i].is_alloc() && new_secs[i].addr != 0) {
            const auto& os = old_secs[old_idx[i]];
            if (os.addr != 0 && os.size > 0)
                M.add_coarse(os.addr, os.size, (int64_t)new_secs[i].addr - (int64_t)os.addr);
        }
        if (kinds[i] == SEC_TEXT) {
            size_t unit = ((new_secs[i].size & 3) == 0 && (old_secs[old_idx[i]].size & 3) == 0) ? 4 : 1;
            base_chunks[i] = parse_split_ctrl(st[ST_TEXT_CTRL_ADD], st[ST_TEXT_CTRL_EXT], st[ST_TEXT_CTRL_SEEK],
                                              (size_t)new_secs[i].size, unit);
        } else if (kinds[i] == SEC_DATA_PTR || kinds[i] == SEC_BASE_RAW) {
            base_chunks[i] = parse_split_ctrl(st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                              (size_t)new_secs[i].size, 1);
        }
        if (kinds[i] == SEC_TEXT || kinds[i] == SEC_DATA_PTR || kinds[i] == SEC_BASE_RAW) {
            const auto& os = old_secs[old_idx[i]];
            for (const auto& c : base_chunks[i]) {
                if (c.add_len > 0)
                    M.add_fine(os.addr + c.old_off, c.add_len,
                               (int64_t)(new_secs[i].addr + c.new_off) - (int64_t)(os.addr + c.old_off));
            }
        }
    }
    M.finalize();

    std::vector<uint8_t> out(new_sz, 0);

    // Phase B: Reconstruct Base Alloc sections
    for (size_t i = 0; i < num_new; ++i) {
        uint8_t k = kinds[i];
        if (k != SEC_TEXT && k != SEC_DATA_PTR && k != SEC_BASE_RAW) continue;
        const auto& ns = new_secs[i];
        const auto& os = old_secs[old_idx[i]];
        uint8_t* dst = out.data() + ns.offset;
        const uint8_t* osrc = old_buf.data() + os.offset;

        copy_chunks_from_old(osrc, (size_t)os.size, base_chunks[i], dst);
        if (k == SEC_TEXT) {
            predict_arm64_text(osrc, (size_t)os.size, os.addr, dst, ns.addr, base_chunks[i], M);
            apply_arm64_text_residual(dst, (size_t)ns.size, ns.addr, base_chunks[i],
                                      tm, mdec,
                                      st[ST_IMM_BBL], st[ST_IMM_ADRP], st[ST_IMM_ADDLD], st[ST_IMM_BCOND],
                                      st[ST_TEXT_SWAP], st[ST_TEXT_SOP_MASK], st[ST_TEXT_SAME_OP], st[ST_TEXT_RAW_MISS],
                                      st[ST_TEXT_EXTRA], st[ST_DATA_DIFF]);
        } else {
            if (k == SEC_DATA_PTR)
                predict_data_ptrs(osrc, (size_t)os.size, os.addr, dst, base_chunks[i], old_rel_vaddrs, M);
            apply_pred_sparse_residual(dst, base_chunks[i], st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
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
        uint8_t* dst = out.data() + ns.offset;

        if (k == SEC_RAW) {
            const uint8_t* p = st[ST_DATA_EXTRA].slice((size_t)ns.size);
            memcpy(dst, p, (size_t)ns.size);
        } else if (k == SEC_BSDIFF) {
            const auto& os = old_secs[old_idx[i]];
            bsdiff_apply_sparse(old_buf.data() + os.offset, (size_t)os.size,
                                st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                st[ST_DATA_DIFF], st[ST_DATA_EXTRA], dst, (size_t)ns.size);
        } else if (k == SEC_STRTAB) {
            const auto& os = old_secs[old_idx[i]];
            size_t nrules = (size_t)mr.uvar();
            std::vector<std::pair<std::string, std::string>> rules(nrules);
            for (size_t r = 0; r < nrules; ++r) { rules[r].first = mr.str(); rules[r].second = mr.str(); }
            std::vector<uint8_t> xform_st;
            apply_strtab_subst(old_buf.data() + os.offset, (size_t)os.size, rules, xform_st, X_str);
            auto chunks = parse_split_ctrl(st[ST_SYM_CTRL_ADD], st[ST_SYM_CTRL_EXT], st[ST_SYM_CTRL_SEEK],
                                           (size_t)ns.size, 1);
            for (const auto& c : chunks)
                if (c.add_len > 0) S.add_fine(c.old_off, c.add_len, (int64_t)c.new_off - (int64_t)c.old_off);
            S.finalize();
            copy_chunks_from_old(xform_st.data(), xform_st.size(), chunks, dst);
            apply_pred_sparse_residual(dst, chunks, st[ST_SYM_DIFF], st[ST_SYM_EXTRA]);
        } else if (k == SEC_EH_FRAME) {
            eh_frame_new_idx = (int)i;
            const auto& os = old_secs[old_idx[i]];
            size_t unit = ((ns.size & 3) == 0 && (os.size & 3) == 0) ? 4 : 1;
            auto chunks = parse_split_ctrl(st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                           (size_t)ns.size, unit);
            const uint8_t* osrc = old_buf.data() + os.offset;
            copy_chunks_from_old(osrc, (size_t)os.size, chunks, dst);
            predict_eh_frame(osrc, (size_t)os.size, os.addr, dst, (size_t)ns.size, ns.addr, chunks, M);
            apply_pred_sparse_residual(dst, chunks, st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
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
            bsdiff_apply_sparse(pred_relr.data(), pred_relr.size(),
                                st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                st[ST_DATA_DIFF], st[ST_DATA_EXTRA], dst, (size_t)ns.size);
        } else if (k == SEC_RELA) {
            const auto& os = old_secs[old_idx[i]];
            size_t unit = ((ns.size % 24) == 0 && (os.size % 24) == 0) ? 24 : 1;
            auto chunks = parse_split_ctrl(st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                           (size_t)ns.size, unit);
            const uint8_t* osrc = old_buf.data() + os.offset;
            copy_chunks_from_old(osrc, (size_t)os.size, chunks, dst);
            predict_rela(osrc, (size_t)os.size, dst, (size_t)ns.size, chunks, M);
            apply_pred_sparse_residual(dst, chunks, st[ST_DATA_DIFF], st[ST_DATA_EXTRA]);
        }
    }

    // Phase C2: SEC_SYMTAB and SEC_EH_HDR
    for (size_t i = 0; i < num_new; ++i) {
        if (!new_secs[i].has_file_data()) continue;
        uint8_t k = kinds[i];
        const auto& ns = new_secs[i];
        uint8_t* dst = out.data() + ns.offset;
        if (k == SEC_SYMTAB) {
            const auto& os = old_secs[old_idx[i]];
            size_t unit = ((ns.size % 24) == 0 && (os.size % 24) == 0) ? 24 : 1;
            auto chunks = parse_split_ctrl(st[ST_SYM_CTRL_ADD], st[ST_SYM_CTRL_EXT], st[ST_SYM_CTRL_SEEK],
                                           (size_t)ns.size, unit);
            const uint8_t* osrc = old_buf.data() + os.offset;
            copy_chunks_from_old(osrc, (size_t)os.size, chunks, dst);
            predict_symtab(osrc, (size_t)os.size, dst, (size_t)ns.size, chunks, M, X_str, S, shndx_map);
            apply_symtab_residual(dst, chunks, st[ST_SYM_DIFF], st[ST_SYM_EXTRA]);
        } else if (k == SEC_EH_HDR) {
            if (eh_frame_new_idx < 0) die("SEC_EH_HDR without SEC_EH_FRAME");
            const auto& ehs = new_secs[eh_frame_new_idx];
            auto pred = predict_eh_frame_hdr(out.data() + ehs.offset, (size_t)ehs.size, ehs.addr,
                                             ns.addr, (size_t)ns.size);
            if (pred.size() != (size_t)ns.size) die("SEC_EH_HDR prediction size mismatch");
            memcpy(dst, pred.data(), (size_t)ns.size);
            apply_sparse_bytes_add(dst, (size_t)ns.size, st[ST_DATA_DIFF]);
        }
    }

    // Fill non-section gaps
    std::vector<std::pair<uint64_t, uint64_t>> ranges;
    for (const auto& s : new_secs)
        if (s.has_file_data()) ranges.push_back({s.offset, s.offset + s.size});
    std::sort(ranges.begin(), ranges.end());
    uint64_t cur = 0;
    size_t gpos = 0;
    for (auto [s, e] : ranges) {
        if (s < cur) die("overlapping ELF sections");
        if (s > cur) {
            size_t gl = (size_t)(s - cur);
            if (gpos + gl > new_gaps.size()) die("elf gap overflow");
            memcpy(out.data() + cur, new_gaps.data() + gpos, gl);
            gpos += gl;
        }
        cur = e;
    }
    if (cur < new_sz) {
        size_t gl = (size_t)(new_sz - cur);
        if (gpos + gl != new_gaps.size()) die("elf tail gap size mismatch");
        memcpy(out.data() + cur, new_gaps.data() + gpos, gl);
    }
    return out;
}

int main(int argc, char** argv) {
    if (argc != 4 && argc != 5) {
        fprintf(stderr, "Usage: %s OLDDIR PATCHFILE OUTDIR [MAX_BYTES]\n", argv[0]);
        return 1;
    }
    std::string olddir = argv[1];
    std::string patchfile = argv[2];
    std::string outdir = argv[3];
    uint64_t max_bytes = parse_max_bytes(argc, argv, 4);

    auto patch_raw = read_file_all(patchfile);
    BufR pr(patch_raw);
    if (patch_raw.size() < 4 || memcmp(patch_raw.data(), "FFX3", 4) != 0)
        die("Invalid patch magic");
    pr.pos = 4;

    std::vector<uint8_t> sbufs[NUM_STREAMS];
    BufR st[NUM_STREAMS];
    uint64_t stream_budget = max_bytes > (UINT64_MAX / 4) ? UINT64_MAX : max_bytes * 4;
    uint64_t stream_used = 0;
    for (int i = 0; i < NUM_STREAMS; ++i) {
        sbufs[i] = read_comp_blob(pr, std::min(max_bytes, stream_budget - stream_used));
        stream_used += sbufs[i].size();
        st[i] = BufR(sbufs[i]);
    }
    TextMissModel tm;
    BinArithDec mdec;
    mdec.init(sbufs[ST_TEXT_MISS_AC].data(), sbufs[ST_TEXT_MISS_AC].size());

    int out_fd = open_root_dir(outdir);
    uint64_t written_total = 0;

    BufR& mr = st[ST_META];
    size_t num_dirs = (size_t)mr.uvar();
    for (size_t i = 0; i < num_dirs; ++i) {
        std::string drel = mr.str();
        uint32_t dmode = (uint32_t)mr.uvar();
        mkdir_confined(out_fd, drel, dmode);
    }

    size_t num_entries = (size_t)mr.uvar();
    for (size_t i = 0; i < num_entries; ++i) {
        std::string rel = mr.str();
        uint8_t is_link = mr.u8();
        uint32_t mode = (uint32_t)mr.uvar();
        if (is_link) {
            std::string target = mr.str();
            symlink_confined(out_fd, rel, target);
            continue;
        }
        uint8_t op = mr.u8();
        std::string old_rel = (op == OP_RAW_NEW) ? "" : mr.str();
        if (op != OP_RAW_NEW) check_rel_path(old_rel);
        if (op == OP_COPY_IDENTICAL) {
            auto buf = read_file_all(olddir + "/" + old_rel);
            write_confined_file(out_fd, rel, buf.data(), buf.size(), mode, written_total, max_bytes);
        } else if (op == OP_RAW_NEW) {
            uint64_t sz = mr.uvar();
            if (sz > max_bytes) die("OP_RAW_NEW exceeds limit");
            const uint8_t* p = st[ST_RAW_FILES].slice((size_t)sz);
            write_confined_file(out_fd, rel, p, (size_t)sz, mode, written_total, max_bytes);
        } else if (op == OP_BSDIFF) {
            auto old_buf = read_file_all(olddir + "/" + old_rel);
            uint64_t new_sz = mr.uvar();
            auto new_buf = unpack_bsdiff_raw(old_buf.data(), old_buf.size(), new_sz,
                                             st[ST_DATA_CTRL_ADD], st[ST_DATA_CTRL_EXT], st[ST_DATA_CTRL_SEEK],
                                             st[ST_DATA_DIFF], st[ST_DATA_EXTRA], max_bytes);
            write_confined_file(out_fd, rel, new_buf.data(), new_buf.size(), mode, written_total, max_bytes);
        } else if (op == OP_ZIP_DIFF) {
            auto old_buf = read_file_all(olddir + "/" + old_rel);
            auto new_buf = unpack_zip_diff(old_buf, st, max_bytes);
            write_confined_file(out_fd, rel, new_buf.data(), new_buf.size(), mode, written_total, max_bytes);
        } else if (op == OP_ELF_DIFF) {
            auto old_buf = read_file_all(olddir + "/" + old_rel);
            auto new_buf = unpack_elf_diff(old_buf, st, tm, mdec, max_bytes);
            write_confined_file(out_fd, rel, new_buf.data(), new_buf.size(), mode, written_total, max_bytes);
        } else {
            die("Unknown FileOp: " + std::to_string(op));
        }
    }
    close(out_fd);
    return 0;
}
