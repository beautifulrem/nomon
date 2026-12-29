#include "elf_zip.h"
#include <brotli/decode.h>
#include <iostream>

enum ElfSecKind : uint8_t {
  SK_RAW = 0,
  SK_TEXT_ARM64 = 1,
  SK_DATA_RELOC = 2,
  SK_RELR = 3,
  SK_RELA = 4,
  SK_EH_FRAME = 5,
  SK_EH_FRAME_HDR = 6,
  SK_STRTAB = 7,
  SK_SYMTAB = 8,
};

static std::vector<uint8_t> brotli_decompress(const uint8_t *in, size_t in_len, size_t expected_out) {
  std::vector<uint8_t> out(expected_out);
  size_t out_len = expected_out;
  auto res = BrotliDecoderDecompress(in_len, in, &out_len, out.data());
  if (res != BROTLI_DECODER_RESULT_SUCCESS || out_len != expected_out)
    throw std::runtime_error("brotli decode failed");
  return out;
}

static void decode_sparse_bsdiff_into(PoolReader &pr, const uint8_t *base_p, size_t base_l,
                                      uint8_t *dst, size_t dst_l, bool text_pool = false,
                                      Slice *cadd_o = nullptr, Slice *cext_o = nullptr,
                                      Slice *cseek_o = nullptr) {
  Slice cadd = pr.next(text_pool ? P_S_CADD : P_B_CADD);
  Slice cext = pr.next(text_pool ? P_S_CEXT : P_B_CEXT);
  Slice cseek = pr.next(text_pool ? P_S_CSEEK : P_B_CSEEK);
  Slice dskip = pr.next(text_pool ? P_S_DSKIP : P_B_DSKIP);
  Slice dval = pr.next(text_pool ? P_S_DVAL : P_B_DVAL);
  Slice extra = pr.next(text_pool ? P_S_EXTRA : P_B_EXTRA);
  apply_sparse_bsdiff(base_p, base_l, cadd, cext, cseek, dskip, dval, extra, dst, dst_l);
  if (cadd_o) *cadd_o = cadd;
  if (cext_o) *cext_o = cext;
  if (cseek_o) *cseek_o = cseek;
}

static std::vector<uint8_t> build_zip_meta(const uint8_t *d, size_t len, const ZipParsed &z) {
  std::vector<uint8_t> m;
  m.reserve(z.cdsz + z.entries.size() * 64 + 64);
  for (const auto &e : z.entries) {
    size_t st = m.size();
    m.insert(m.end(), d + e.cd_pos, d + e.cd_pos + e.cd_len);
    wr32(m.data() + st + 42, 0);
  }
  if (z.preloaded && z.inner_eocd_len > 0) {
    m.insert(m.end(), d + z.cdoff + z.cdsz, d + z.cdoff + z.cdsz + z.inner_eocd_len);
  }
  for (const auto &e : z.entries) {
    m.insert(m.end(), d + e.lhoff, d + e.lhoff + e.lh_len);
  }
  size_t et = m.size();
  m.insert(m.end(), d + z.eocd_pos, d + len);
  if (!z.preloaded && m.size() >= et + 20) wr32(m.data() + et + 16, 0);
  return m;
}

static std::vector<uint8_t> unpack_zip(PoolReader &pr, const std::vector<uint8_t> &old_d) {
  auto za = parse_zip(old_d.data(), old_d.size());
  if (!za.valid) throw std::runtime_error("invalid old zip");

  size_t out_len = pr.meta.uvar();
  bool preloaded = pr.meta.u8() != 0;
  int32_t preload_idx = -1;
  uint32_t preload_raw = 0;
  uint32_t inner_eocd_len = 0;
  if (preloaded) {
    uint8_t pmode = pr.meta.u8();
    if (pmode == 0) preload_idx = int32_t(pr.meta.uvar());
    else preload_raw = pr.meta.u32();
    inner_eocd_len = uint32_t(pr.meta.uvar());
  }
  size_t n_ent = pr.meta.uvar();

  auto meta_a = build_zip_meta(old_d.data(), old_d.size(), za);
  size_t meta_b_len = pr.meta.uvar();
  std::vector<uint8_t> meta_b(meta_b_len);
  decode_sparse_bsdiff_into(pr, meta_a.data(), meta_a.size(), meta_b.data(), meta_b_len, true);

  std::vector<uint8_t> ops(n_ent);
  pr.meta.read_bytes(ops.data(), n_ent);

  struct EntMeta {
    size_t cd_off, cd_len, lh_off, lh_len;
    uint32_t csz;
    std::string name;
  };
  std::vector<EntMeta> ents(n_ent);
  size_t mp = 0;
  for (size_t i = 0; i < n_ent; ++i) {
    uint16_t fnlen = rd16(meta_b.data() + mp + 28);
    uint16_t exlen = rd16(meta_b.data() + mp + 30);
    uint16_t cmlen = rd16(meta_b.data() + mp + 32);
    ents[i].cd_off = mp;
    ents[i].cd_len = 46u + fnlen + exlen + cmlen;
    ents[i].csz = rd32(meta_b.data() + mp + 20);
    ents[i].name.assign(reinterpret_cast<const char *>(meta_b.data() + mp + 46), fnlen);
    mp += ents[i].cd_len;
  }
  size_t cd_total = mp;
  size_t inner_off = mp;
  mp += inner_eocd_len;
  for (size_t i = 0; i < n_ent; ++i) {
    uint16_t lf_fn = rd16(meta_b.data() + mp + 26);
    uint16_t lf_ex = rd16(meta_b.data() + mp + 28);
    ents[i].lh_off = mp;
    ents[i].lh_len = 30u + lf_fn + lf_ex;
    mp += ents[i].lh_len;
  }
  size_t tail_off = mp;
  size_t tail_len = meta_b.size() - tail_off;

  std::unordered_map<std::string, size_t> old_map;
  old_map.reserve(za.entries.size() * 2);
  for (size_t i = 0; i < za.entries.size(); ++i) old_map[za.entries[i].name] = i;

  std::vector<std::vector<uint8_t>> diffed;
  for (size_t i = 0; i < n_ent; ++i) {
    if (ops[i] == 1) {
      const auto &ea = za.entries[old_map.at(ents[i].name)];
      std::vector<uint8_t> buf(ents[i].csz);
      decode_sparse_bsdiff_into(pr, old_d.data() + ea.lhoff + ea.lh_len, ea.csz, buf.data(), ents[i].csz, true);
      diffed.push_back(std::move(buf));
    }
  }
  Slice all_new = pr.next(P_S_EXTRA);

  std::vector<uint8_t> out(out_len);
  size_t cur = preloaded ? (4 + cd_total + inner_eocd_len) : 0;
  std::vector<uint32_t> lhoffs(n_ent);
  size_t di = 0, np = 0;

  for (size_t i = 0; i < n_ent; ++i) {
    lhoffs[i] = uint32_t(cur);
    std::memcpy(out.data() + cur, meta_b.data() + ents[i].lh_off, ents[i].lh_len);
    cur += ents[i].lh_len;
    if (ops[i] == 0) {
      const auto &ea = za.entries[old_map.at(ents[i].name)];
      std::memcpy(out.data() + cur, old_d.data() + ea.lhoff + ea.lh_len, ents[i].csz);
    } else if (ops[i] == 1) {
      std::memcpy(out.data() + cur, diffed[di++].data(), ents[i].csz);
    } else {
      std::memcpy(out.data() + cur, all_new.d + np, ents[i].csz);
      np += ents[i].csz;
    }
    cur += ents[i].csz;
  }

  if (preloaded) {
    uint32_t pval = (preload_idx >= 0) ? lhoffs[size_t(preload_idx)] : preload_raw;
    wr32(out.data(), pval);
    std::memcpy(out.data() + 4, meta_b.data(), cd_total);
    for (size_t i = 0; i < n_ent; ++i) wr32(out.data() + 4 + ents[i].cd_off + 42, lhoffs[i]);
    if (inner_eocd_len > 0)
      std::memcpy(out.data() + 4 + cd_total, meta_b.data() + inner_off, inner_eocd_len);
    std::memcpy(out.data() + cur, meta_b.data() + tail_off, tail_len);
  } else {
    uint32_t cdoff = uint32_t(cur);
    std::memcpy(out.data() + cur, meta_b.data(), cd_total);
    for (size_t i = 0; i < n_ent; ++i) wr32(out.data() + cur + ents[i].cd_off + 42, lhoffs[i]);
    cur += cd_total;
    std::memcpy(out.data() + cur, meta_b.data() + tail_off, tail_len);
    wr32(out.data() + cur + 16, cdoff);
  }
  return out;
}

static std::vector<uint8_t> unpack_elf(PoolReader &pr, TextMaskTagCM &cm_dec, RangeDec &re_dec,
                                       const std::vector<uint8_t> &old_d) {
  auto ea = parse_elf(old_d.data(), old_d.size());
  if (!ea.valid) throw std::runtime_error("invalid old elf");

  size_t out_len = pr.meta.uvar();
  VaMap vm;
  vm.deserialize_pool(pr);

  size_t sm_n = pr.meta.uvar();
  std::vector<uint16_t> shndx_map(sm_n);
  for (size_t i = 0; i < sm_n; ++i) shndx_map[i] = uint16_t(pr.meta.uvar());

  auto reloc_addrs = decode_reloc_addrs(old_d.data(), ea);

  std::vector<uint8_t> out(out_len);
  size_t n_sec = pr.meta.uvar();
  OffsetMap strmap;
  const uint8_t *str_a_ptr = nullptr, *str_b_ptr = nullptr;
  size_t str_a_len = 0, str_b_len = 0;
  bool have_eh_b = false;
  uint64_t eh_va_b = 0, eh_off_b = 0, eh_sz_b = 0;
  std::vector<std::pair<uint64_t, uint64_t>> cov_a, cov_b;

  for (size_t i = 0; i < n_sec; ++i) {
    uint8_t kind = pr.meta.u8();
    uint64_t va_b = pr.meta.uvar();
    uint64_t off_b = pr.meta.uvar();
    uint64_t sz_b = pr.meta.uvar();
    int64_t idx_a = pr.meta.svar();

    cov_b.push_back({off_b, off_b + sz_b});
    if (idx_a >= 0) {
      const auto &sa = ea.secs[size_t(idx_a)];
      cov_a.push_back({sa.offset, sa.offset + sa.size});
    }

    uint8_t *dst = out.data() + off_b;
    size_t b_len = size_t(sz_b);

    if (kind == SK_RAW) {
      const auto &sa = ea.secs[size_t(idx_a)];
      decode_sparse_bsdiff_into(pr, old_d.data() + sa.offset, size_t(sa.size), dst, b_len, true);
    } else if (kind == SK_TEXT_ARM64) {
      const auto &sa = ea.secs[size_t(idx_a)];
      auto ivm = InvVaMap::build(vm, sa.addr, sa.size, va_b, sz_b);
      Slice c_copy = pr.next(P_T_COPY);
      Slice c_ext = pr.next(P_T_EXT);
      Slice c_smode = pr.next(P_T_SMODE);
      Slice c_seek = pr.next(P_T_SEEK);
      Slice s_bl = pr.next(P_T_BL);
      Slice s_adrp = pr.next(P_T_ADRP);
      Slice s_i12 = pr.next(P_T_I12);
      Slice s_br19 = pr.next(P_T_BR19);
      Slice s_br14 = pr.next(P_T_BR14);
      Slice g0 = pr.next(P_T_GEN0);
      Slice g1 = pr.next(P_T_GEN1);
      Slice g2 = pr.next(P_T_GEN2);
      Slice g3 = pr.next(P_T_GEN3);
      Slice extra_bytes = pr.next(P_T_EXTRA);
      auto spans = parse_text_ctrl_v7(c_copy, c_ext, c_smode, c_seek,
                                      uint32_t(b_len / 4), sa.addr, va_b, ivm);
      relocate_text_spans(old_d.data() + sa.offset, size_t(sa.size), sa.addr, va_b,
                          spans, vm, dst);
      BufReader r_bl(s_bl.d, s_bl.n), r_adrp(s_adrp.d, s_adrp.n), r_i12(s_i12.d, s_i12.n),
          r_br19(s_br19.d, s_br19.n), r_br14(s_br14.d, s_br14.n);
      size_t gi = 0;
      auto gi21 = [](uint32_t w) -> uint64_t {
        return (uint64_t((w >> 5) & 0x7ffffu) << 2) | ((w >> 29) & 3u);
      };
      for (const auto &sp : spans) {
        cm_dec.reset_span();
        for (uint32_t k = 0; k < sp.len_ins; ++k) {
          uint32_t ni = sp.new_ins + k;
          uint32_t wp = rd32(dst + size_t(ni) * 4);
          int sctx = (k < 2 || k + 2 >= sp.len_ins) ? 2 : (sp.len_ins < 24 ? 1 : 0);
          int tag = cm_dec.step(re_dec, wp, -1, sctx);
          if (tag < 0) continue;
          uint32_t wb = wp;
          if (tag == 1) {
            int64_t d = r_bl.svar();
            wb = (wp & 0xfc000000u) | (uint32_t(int64_t(wp & 0x03ffffffu) + d) & 0x03ffffffu);
          } else if (tag == 2) {
            int64_t d = r_adrp.svar();
            wb = set_imm21(wp, int64_t(gi21(wp)) + d);
          } else if (tag == 3) {
            int64_t d = r_i12.svar();
            wb = (wp & ~0x3ffc00u) | ((uint32_t(int64_t((wp >> 10) & 0xfffu) + d) & 0xfffu) << 10);
          } else if (tag == 4) {
            int64_t d = r_br19.svar();
            wb = (wp & ~0x00ffffe0u) | ((uint32_t(int64_t((wp >> 5) & 0x7ffffu) + d) & 0x7ffffu) << 5);
          } else if (tag == 5) {
            int64_t d = r_br14.svar();
            wb = (wp & ~0x0007ffe0u) | ((uint32_t(int64_t((wp >> 5) & 0x3fffu) + d) & 0x3fffu) << 5);
          } else {
            uint32_t x = uint32_t(g0.d[gi]) | (uint32_t(g1.d[gi]) << 8) |
                         (uint32_t(g2.d[gi]) << 16) | (uint32_t(g3.d[gi]) << 24);
            gi++;
            wb = wp ^ x;
          }
          wr32(dst + size_t(ni) * 4, wb);
        }
      }
      fill_text_extra_decode(dst, b_len, spans, va_b, extra_bytes);
    } else if (kind == SK_DATA_RELOC) {
      const auto &sa = ea.secs[size_t(idx_a)];
      auto pred = relocate_data_section(old_d.data() + sa.offset, size_t(sa.size), sa.addr, reloc_addrs, vm);
      decode_sparse_bsdiff_into(pr, pred.data(), pred.size(), dst, b_len, false);
    } else if (kind == SK_RELR) {
      auto pred = predict_relr(old_d.data(), ea, vm);
      decode_sparse_bsdiff_into(pr, pred.data(), pred.size(), dst, b_len, false);
    } else if (kind == SK_RELA) {
      const auto &sa = ea.secs[size_t(idx_a)];
      auto pred = predict_rela(old_d.data() + sa.offset, size_t(sa.size), vm);
      decode_sparse_bsdiff_into(pr, pred.data(), pred.size(), dst, b_len, false);
    } else if (kind == SK_EH_FRAME) {
      const auto &sa = ea.secs[size_t(idx_a)];
      uint8_t normed = pr.meta.u8();
      if (normed) {
        std::vector<uint8_t> na, nb(b_len), raw_b;
        transform_eh_frame(old_d.data() + sa.offset, size_t(sa.size), sa.addr, &vm, 1, na);
        decode_sparse_bsdiff_into(pr, na.data(), na.size(), nb.data(), b_len, false);
        transform_eh_frame(nb.data(), nb.size(), va_b, nullptr, 2, raw_b);
        std::memcpy(dst, raw_b.data(), b_len);
      } else {
        decode_sparse_bsdiff_into(pr, old_d.data() + sa.offset, size_t(sa.size), dst, b_len, false);
      }
      have_eh_b = true;
      eh_va_b = va_b;
      eh_off_b = off_b;
      eh_sz_b = sz_b;
    } else if (kind == SK_EH_FRAME_HDR) {
      std::vector<uint8_t> pred;
      if (have_eh_b) pred = build_eh_frame_hdr(out.data() + eh_off_b, size_t(eh_sz_b), eh_va_b, va_b);
      uint8_t mode = pr.meta.u8();
      if (mode == 0) {
        std::memcpy(dst, pred.data(), b_len);
      } else {
        const uint8_t *base_p = pred.empty() ? (idx_a >= 0 ? old_d.data() + ea.secs[size_t(idx_a)].offset : nullptr) : pred.data();
        size_t base_l = pred.empty() ? (idx_a >= 0 ? size_t(ea.secs[size_t(idx_a)].size) : 0) : pred.size();
        decode_sparse_bsdiff_into(pr, base_p, base_l, dst, b_len, false);
      }
    } else if (kind == SK_STRTAB) {
      const auto &sa = ea.secs[size_t(idx_a)];
      Slice ca, ce, ck;
      decode_sparse_bsdiff_into(pr, old_d.data() + sa.offset, size_t(sa.size), dst, b_len, true, &ca, &ce, &ck);
      strmap = build_offset_map_from_bsdiff(ca, ce, ck, b_len);
      str_a_ptr = old_d.data() + sa.offset;
      str_a_len = size_t(sa.size);
      str_b_ptr = dst;
      str_b_len = b_len;
    } else if (kind == SK_SYMTAB) {
      const auto &sa = ea.secs[size_t(idx_a)];
      auto pred = predict_symtab(old_d.data() + sa.offset, size_t(sa.size),
                                 str_a_ptr, str_a_len, str_b_ptr, str_b_len,
                                 vm, strmap, shndx_map);
      decode_sparse_bsdiff_into(pr, pred.data(), pred.size(), dst, b_len, false);
    } else {
      throw std::runtime_error("unknown elf sec kind");
    }
  }

  std::sort(cov_a.begin(), cov_a.end());
  std::vector<uint8_t> a_rest;
  uint64_t cur = 0;
  for (auto [s, e] : cov_a) {
    if (s > cur) a_rest.insert(a_rest.end(), old_d.begin() + cur, old_d.begin() + s);
    if (e > cur) cur = e;
  }
  if (cur < old_d.size()) a_rest.insert(a_rest.end(), old_d.begin() + cur, old_d.end());

  size_t b_rest_len = pr.meta.uvar();
  std::vector<uint8_t> b_rest(b_rest_len);
  decode_sparse_bsdiff_into(pr, a_rest.data(), a_rest.size(), b_rest.data(), b_rest_len, false);

  std::sort(cov_b.begin(), cov_b.end());
  size_t rp = 0;
  cur = 0;
  for (auto [s, e] : cov_b) {
    if (s > cur) {
      size_t n = size_t(s - cur);
      std::memcpy(out.data() + cur, b_rest.data() + rp, n);
      rp += n;
    }
    if (e > cur) cur = e;
  }
  if (cur < out_len) {
    std::memcpy(out.data() + cur, b_rest.data() + rp, out_len - size_t(cur));
  }
  return out;
}

int main(int argc, char **argv) {
  if (argc != 4) {
    std::cerr << "Usage: " << argv[0] << " OLDDIR PATCHFILE OUTDIR" << std::endl;
    return 1;
  }
  fs::path old_dir = argv[1], patch_path = argv[2], out_dir = argv[3];
  fs::create_directories(out_dir);

  auto pdata = read_file(patch_path);
  BufReader fr(pdata);
  if (fr.u32() != PATCH_MAGIC) throw std::runtime_error("bad patch magic");
  uint8_t n_pools = fr.u8();
  if (n_pools != P_COUNT) throw std::runtime_error("pool count mismatch");

  PoolReader pr;
  for (int p = 0; p < P_COUNT; ++p) {
    size_t raw_len = fr.uvar();
    if (raw_len == 0) continue;
    uint8_t codec = fr.u8();
    size_t comp_len = fr.uvar();
    fr.need(comp_len);
    const uint8_t *cp = fr.p + fr.pos;
    fr.pos += comp_len;
    if (codec == CODEC_RAW) {
      pr.pools[p].assign(cp, cp + comp_len);
    } else if (codec == CODEC_LZMA2) {
      pr.pools[p] = lzma_decompress(cp, comp_len, raw_len);
    } else if (codec == CODEC_BROTLI) {
      pr.pools[p] = brotli_decompress(cp, comp_len, raw_len);
    } else if (codec == CODEC_CM_BYTE) {
      pr.pools[p] = cm_byte_decompress(cp, comp_len, raw_len);
    } else if (codec == CODEC_CM_VARINT) {
      pr.pools[p] = cm_varint_decompress(cp, comp_len, raw_len);
    } else {
      throw std::runtime_error("unknown codec");
    }
  }
  pr.init_meta();
  TextMaskTagCM cm_dec;
  RangeDec re_dec;
  re_dec.init(pr.pools[P_T_CM].data(), pr.pools[P_T_CM].size());

  size_t n_entries = pr.meta.uvar();
  for (size_t i = 0; i < n_entries; ++i) {
    std::string rel = pr.meta.str();
    uint32_t mode = uint32_t(pr.meta.uvar());
    uint8_t op = pr.meta.u8();
    fs::path out_p = out_dir / rel;
    fs::path old_p = old_dir / rel;

    if (op == OP_DIR) {
      fs::create_directories(out_p);
      ::chmod(out_p.c_str(), mode & 07777);
    } else if (op == OP_SYMLINK) {
      std::string target = pr.meta.str();
      if (!out_p.parent_path().empty()) fs::create_directories(out_p.parent_path());
      fs::create_symlink(target, out_p);
    } else if (op == OP_COPY) {
      auto d = read_file(old_p);
      write_file(out_p, d.data(), d.size(), mode);
    } else if (op == OP_RAW) {
      Slice s = pr.next(P_S_EXTRA);
      write_file(out_p, s.d, s.n, mode);
    } else if (op == OP_BSDIFF) {
      size_t out_len = pr.meta.uvar();
      auto old_d = read_file(old_p);
      std::vector<uint8_t> out_d(out_len);
      decode_sparse_bsdiff_into(pr, old_d.data(), old_d.size(), out_d.data(), out_len, true);
      write_file(out_p, out_d.data(), out_d.size(), mode);
    } else if (op == OP_ZIP) {
      auto old_d = read_file(old_p);
      auto out_d = unpack_zip(pr, old_d);
      write_file(out_p, out_d.data(), out_d.size(), mode);
    } else if (op == OP_ELF) {
      auto old_d = read_file(old_p);
      auto out_d = unpack_elf(pr, cm_dec, re_dec, old_d);
      write_file(out_p, out_d.data(), out_d.size(), mode);
    } else {
      throw std::runtime_error("unknown op");
    }
  }
  return 0;
}
