#include "elf_zip.h"
#include <brotli/encode.h>
#include <algorithm>
#include <chrono>
#include <iostream>
#include <map>
#include <set>

// ---------------- Pack-only writer & encoder helpers ----------------
struct BufWriter {
  std::vector<uint8_t> buf;
  void u8(uint8_t v) { buf.push_back(v); }
  void u32(uint32_t v) {
    uint8_t b[4] = {uint8_t(v), uint8_t(v >> 8), uint8_t(v >> 16), uint8_t(v >> 24)};
    buf.insert(buf.end(), b, b + 4);
  }
  void uvar(uint64_t v) {
    while (v >= 0x80) {
      buf.push_back(uint8_t((v & 0x7f) | 0x80));
      v >>= 7;
    }
    buf.push_back(uint8_t(v));
  }
  void svar(int64_t v) {
    uint64_t z = (uint64_t(v) << 1) ^ uint64_t(v >> 63);
    uvar(z);
  }
  void bytes(const void *p, size_t n) {
    if (n == 0) return;
    const auto *b = static_cast<const uint8_t *>(p);
    buf.insert(buf.end(), b, b + n);
  }
  void str(const std::string &s) { uvar(s.size()); bytes(s.data(), s.size()); }
};

struct PoolWriter {
  std::array<BufWriter, P_COUNT> pools;
  BufWriter &meta() { return pools[P_META]; }
  void push(PoolId id, const void *d, size_t n) {
    pools[P_META].uvar(n);
    pools[id].bytes(d, n);
  }
  void push(PoolId id, const std::vector<uint8_t> &v) { push(id, v.data(), v.size()); }
};

struct RangeEnc {
  static constexpr bool is_enc = true;
  uint32_t x1 = 0, x2 = 0xffffffffu;
  std::vector<uint8_t> out;
  inline int code_bit(int y, uint32_t p) {
    if (p < 1) p = 1;
    if (p > 65535) p = 65535;
    uint32_t xmid = x1 + uint32_t((uint64_t(x2 - x1) * p) >> 16);
    if (y) x2 = xmid; else x1 = xmid + 1;
    while (((x1 ^ x2) & 0xff000000u) == 0) {
      out.push_back(uint8_t(x2 >> 24));
      x1 <<= 8;
      x2 = (x2 << 8) | 0xffu;
    }
    return y;
  }
  void finish() {
    for (int i = 0; i < 4; ++i) { out.push_back(uint8_t(x1 >> 24)); x1 <<= 8; }
  }
};

static std::vector<uint8_t> lzma_compress(const uint8_t *in, size_t in_len,
                                          uint32_t lc = 3, uint32_t lp = 0, uint32_t pb = 2) {
  if (in_len == 0) return {};
  lzma_options_lzma opt;
  lzma_lzma_preset(&opt, 9 | LZMA_PRESET_EXTREME);
  opt.lc = lc; opt.lp = lp; opt.pb = pb;
  uint32_t dict = 4096;
  while (dict < (64u << 20) && dict < in_len) dict <<= 1;
  opt.dict_size = dict;
  lzma_filter filters[2] = {{LZMA_FILTER_LZMA2, &opt}, {LZMA_VLI_UNKNOWN, nullptr}};
  lzma_stream strm = LZMA_STREAM_INIT;
  if (lzma_raw_encoder(&strm, filters) != LZMA_OK) throw std::runtime_error("lzma");
  std::vector<uint8_t> out;
  out.push_back(uint8_t(lc)); out.push_back(uint8_t(lp)); out.push_back(uint8_t(pb));
  uint8_t dlog = 0; for (uint32_t t = dict; t > 1; t >>= 1) dlog++;
  out.push_back(dlog);
  strm.next_in = in; strm.avail_in = in_len;
  uint8_t chunk[1 << 16];
  while (true) {
    strm.next_out = chunk; strm.avail_out = sizeof(chunk);
    lzma_ret ret = lzma_code(&strm, LZMA_FINISH);
    out.insert(out.end(), chunk, chunk + (sizeof(chunk) - strm.avail_out));
    if (ret == LZMA_STREAM_END) break;
    if (ret != LZMA_OK) { lzma_end(&strm); throw std::runtime_error("lzma"); }
  }
  lzma_end(&strm);
  return out;
}

static void encode_sparse_diff(const std::vector<uint8_t> &diff,
                               std::vector<uint8_t> &dskip, std::vector<uint8_t> &dval) {
  BufWriter sw;
  size_t run = 0;
  for (uint8_t b : diff) {
    if (b == 0) run++;
    else { sw.uvar(run); run = 0; dval.push_back(b); }
  }
  dskip = std::move(sw.buf);
}

static std::vector<uint8_t> cm_byte_compress(const uint8_t *in, size_t len) {
  if (len == 0) return {};
  Order1ByteCM cm;
  RangeEnc enc;
  enc.out.reserve(len);
  std::vector<uint8_t> tmp(in, in + len);
  cm.run(enc, tmp.data(), len);
  enc.finish();
  return enc.out;
}

static std::vector<uint8_t> cm_varint_compress(const uint8_t *in, size_t len) {
  if (len == 0) return {};
  VarintCM cm;
  RangeEnc enc;
  enc.out.reserve(len);
  size_t pos = 0;
  while (pos < len) {
    uint64_t v = 0; int sh = 0;
    while (pos < len) {
      uint8_t b = in[pos++];
      v |= uint64_t(b & 0x7fu) << sh;
      if (!(b & 0x80u)) break;
      sh += 7;
    }
    cm.code_uvar(enc, v);
  }
  enc.finish();
  return enc.out;
}

static void serialize_vamap(const VaMap &vm, PoolWriter &pw) {
  pw.meta().uvar(vm.vas.size());
  BufWriter vbuf, dbuf;
  uint64_t prev_va = 0;
  int64_t prev_d = 0;
  for (size_t i = 0; i < vm.vas.size(); ++i) {
    vbuf.uvar(vm.vas[i] - prev_va);
    dbuf.svar(vm.deltas[i] - prev_d);
    prev_va = vm.vas[i];
    prev_d = vm.deltas[i];
  }
  pw.push(P_VM_VA, vbuf.buf);
  pw.push(P_VM_DEL, dbuf.buf);
}

static void merge_text_spans_into_vamap(VaMap &vm, const std::vector<TextSpan> &spans,
                                        uint64_t va_a, uint64_t va_b) {
  struct Pt { uint64_t va; int64_t d; uint8_t prio; };
  std::vector<Pt> pts;
  pts.reserve(vm.vas.size() + spans.size());
  for (size_t i = 0; i < vm.vas.size(); ++i) pts.push_back({vm.vas[i], vm.deltas[i], 2});
  for (const auto &sp : spans) {
    if (sp.len_ins >= 2) {
      uint64_t oa = va_a + uint64_t(sp.old_ins) * 4;
      int64_t d = int64_t(va_b + uint64_t(sp.new_ins) * 4) - int64_t(oa);
      pts.push_back({oa, d, 1});
    }
  }
  std::sort(pts.begin(), pts.end(), [](const Pt &a, const Pt &b) {
    return a.va < b.va || (a.va == b.va && a.prio > b.prio);
  });
  vm.vas.clear();
  vm.deltas.clear();
  for (const auto &p : pts) {
    if (!vm.vas.empty() && p.va == vm.vas.back()) continue;
    if (!vm.deltas.empty() && p.d == vm.deltas.back()) continue;
    vm.vas.push_back(p.va);
    vm.deltas.push_back(p.d);
  }
}

static inline uint64_t hash8(const uint8_t *p) {
  uint64_t v;
  std::memcpy(&v, p, 8);
  v ^= v >> 33;
  v *= 0xff51afd7ed558ccdULL;
  v ^= v >> 33;
  v *= 0xc4ceb9fe1a85ec53ULL;
  v ^= v >> 33;
  return v;
}

struct BsdiffOut {
  std::vector<uint8_t> cadd, cext, cseek;
  std::vector<uint8_t> diff;
  std::vector<uint8_t> extra;
};

static BsdiffOut make_bsdiff(const uint8_t *old_d, size_t old_len,
                             const uint8_t *new_d, size_t new_len,
                             size_t stride = 0) {
  BsdiffOut res;
  BufWriter wa, we, wk;
  if (new_len == 0) return res;
  if (old_len < 16) {
    wa.uvar(0);
    we.uvar(new_len);
    wk.svar(0);
    res.cadd = std::move(wa.buf);
    res.cext = std::move(we.buf);
    res.cseek = std::move(wk.buf);
    res.extra.assign(new_d, new_d + new_len);
    return res;
  }

  if (stride == 0) {
    if (old_len > (32u << 20)) stride = 8;
    else if (old_len > (2u << 20)) stride = 4;
    else stride = 2;
  }
  size_t n_idx = (old_len - 8) / stride + 1;
  uint32_t hbits = 14;
  while ((1u << hbits) < n_idx && hbits < 25) hbits++;
  uint32_t hmask = (1u << hbits) - 1;

  std::vector<uint32_t> head(1u << hbits, UINT32_MAX);
  std::vector<uint32_t> prev(n_idx, UINT32_MAX);
  for (size_t i = 0; i < n_idx; ++i) {
    uint32_t h = uint32_t(hash8(old_d + i * stride)) & hmask;
    prev[i] = head[h];
    head[h] = uint32_t(i);
  }

  auto match_exact = [&](size_t op, size_t np) -> size_t {
    size_t max_l = std::min(old_len - op, new_len - np);
    size_t l = 0;
    while (l + 8 <= max_l && std::memcmp(old_d + op + l, new_d + np + l, 8) == 0) l += 8;
    while (l < max_l && old_d[op + l] == new_d[np + l]) l++;
    return l;
  };

  size_t scan = 0, len = 0, pos = 0;
  size_t lastscan = 0, lastpos = 0, lastoffset = 0;

  while (scan < new_len) {
    size_t oldscore = 0;
    for (size_t scsc = scan += len; scan < new_len; scan++) {
      size_t best_len = 0, best_pos = 0;
      if (scan + 8 <= new_len) {
        if (scan + 8 <= old_len && std::memcmp(old_d + scan, new_d + scan, 8) == 0) {
          best_len = match_exact(scan, scan);
          best_pos = scan;
        }
        int64_t pred = int64_t(scan) + int64_t(lastoffset);
        if (pred != int64_t(scan) && pred >= 0 && size_t(pred) + 8 <= old_len &&
            std::memcmp(old_d + pred, new_d + scan, 8) == 0) {
          size_t l = match_exact(size_t(pred), scan);
          if (l > best_len) { best_len = l; best_pos = size_t(pred); }
        }
        if (best_len < 24 && stride <= 4) {
          static const int offs[] = {4, -4, 8, -8, 12, -12, 16, -16, 20, -20, 24, -24, 32, -32, 48, -48, 64, -64};
          for (int d : offs) {
            int64_t p2 = pred + d;
            if (p2 >= 0 && size_t(p2) + 8 <= old_len &&
                std::memcmp(old_d + p2, new_d + scan, 8) == 0) {
              size_t l = match_exact(size_t(p2), scan);
              if (l > best_len) {
                best_len = l;
                best_pos = size_t(p2);
                if (best_len >= 32) break;
              }
            }
          }
        }
        if (best_len < 32) {
          uint32_t h = uint32_t(hash8(new_d + scan)) & hmask;
          uint32_t idx = head[h];
          int steps = 0;
          while (idx != UINT32_MAX && steps < 64) {
            size_t cand = size_t(idx) * stride;
            if (std::memcmp(old_d + cand, new_d + scan, 8) == 0) {
              size_t l = match_exact(cand, scan);
              if (l > best_len) {
                best_len = l;
                best_pos = cand;
                if (best_len >= 64) break;
              }
            }
            idx = prev[idx];
            steps++;
          }
        }
      }
      len = best_len;
      pos = best_pos;

      for (; scsc < scan + len; scsc++) {
        int64_t op = int64_t(scsc) + int64_t(lastoffset);
        if (op >= 0 && size_t(op) < old_len && old_d[op] == new_d[scsc]) oldscore++;
      }

      if ((len == oldscore && len != 0) || len > oldscore + 8) break;

      int64_t op = int64_t(scan) + int64_t(lastoffset);
      if (op >= 0 && size_t(op) < old_len && old_d[op] == new_d[scan]) oldscore--;
    }

    if (len != oldscore || scan == new_len) {
      int64_t s = 0, Sf = 0;
      size_t lenf = 0;
      for (size_t i = 0; (lastscan + i < scan) && (lastpos + i < old_len);) {
        if (old_d[lastpos + i] == new_d[lastscan + i]) s++;
        i++;
        if (s * 2 - int64_t(i) > Sf * 2 - int64_t(lenf)) {
          Sf = s;
          lenf = i;
        }
      }

      size_t lenb = 0;
      if (scan < new_len) {
        int64_t sb = 0, Sb = 0;
        for (size_t i = 1; (scan >= lastscan + i) && (pos >= i); i++) {
          if (old_d[pos - i] == new_d[scan - i]) sb++;
          if (sb * 2 - int64_t(i) > Sb * 2 - int64_t(lenb)) {
            Sb = sb;
            lenb = i;
          }
        }
      }

      if (lastscan + lenf > scan - lenb) {
        size_t overlap = (lastscan + lenf) - (scan - lenb);
        int64_t ss = 0, Ss = 0;
        size_t lens = 0;
        for (size_t i = 0; i < overlap; i++) {
          if (new_d[lastscan + lenf - overlap + i] == old_d[lastpos + lenf - overlap + i]) ss++;
          if (new_d[scan - lenb + i] == old_d[pos - lenb + i]) ss--;
          if (ss > Ss) {
            Ss = ss;
            lens = i + 1;
          }
        }
        lenf += lens - overlap;
        lenb -= lens;
      }

      for (size_t i = 0; i < lenf; i++)
        res.diff.push_back(uint8_t(new_d[lastscan + i] - old_d[lastpos + i]));
      size_t ext_len = (scan - lenb) - (lastscan + lenf);
      if (ext_len > 0)
        res.extra.insert(res.extra.end(), new_d + lastscan + lenf, new_d + scan - lenb);

      wa.uvar(lenf);
      we.uvar(ext_len);
      wk.svar(int64_t(pos - lenb) - int64_t(lastpos + lenf));

      lastscan = scan - lenb;
      lastpos = pos - lenb;
      lastoffset = pos - scan;
    }
  }
  res.cadd = std::move(wa.buf);
  res.cext = std::move(we.buf);
  res.cseek = std::move(wk.buf);
  return res;
}

static void push_sparse_bsdiff(PoolWriter &pw, const BsdiffOut &bd, bool text_pool = false) {
  std::vector<uint8_t> dskip, dval;
  encode_sparse_diff(bd.diff, dskip, dval);
  pw.push(text_pool ? P_S_CADD : P_B_CADD, bd.cadd);
  pw.push(text_pool ? P_S_CEXT : P_B_CEXT, bd.cext);
  pw.push(text_pool ? P_S_CSEEK : P_B_CSEEK, bd.cseek);
  pw.push(text_pool ? P_S_DSKIP : P_B_DSKIP, dskip);
  pw.push(text_pool ? P_S_DVAL : P_B_DVAL, dval);
  pw.push(text_pool ? P_S_EXTRA : P_B_EXTRA, bd.extra);
}

// ---------------- ZIP / omni.ja encoder ----------------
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

static bool pack_zip(PoolWriter &pw, const std::vector<uint8_t> &old_d,
                     const std::vector<uint8_t> &new_d) {
  auto za = parse_zip(old_d.data(), old_d.size());
  auto zb = parse_zip(new_d.data(), new_d.size());
  if (!za.valid || !zb.valid || za.preloaded != zb.preloaded) return false;

  pw.meta().u8(OP_ZIP);
  pw.meta().uvar(new_d.size());
  pw.meta().u8(zb.preloaded ? 1 : 0);
  if (zb.preloaded) {
    int32_t pidx = -1;
    for (size_t i = 0; i < zb.entries.size(); ++i) {
      if (zb.entries[i].lhoff == zb.preload_val) { pidx = int32_t(i); break; }
    }
    if (pidx >= 0) {
      pw.meta().u8(0);
      pw.meta().uvar(size_t(pidx));
    } else {
      pw.meta().u8(1);
      pw.meta().u32(zb.preload_val);
    }
    pw.meta().uvar(zb.inner_eocd_len);
  }
  pw.meta().uvar(zb.entries.size());

  auto meta_a = build_zip_meta(old_d.data(), old_d.size(), za);
  auto meta_b = build_zip_meta(new_d.data(), new_d.size(), zb);
  pw.meta().uvar(meta_b.size());
  auto mbd = make_bsdiff(meta_a.data(), meta_a.size(), meta_b.data(), meta_b.size(), 2);
  push_sparse_bsdiff(pw, mbd, true);

  std::unordered_map<std::string, size_t> old_map;
  old_map.reserve(za.entries.size() * 2);
  for (size_t i = 0; i < za.entries.size(); ++i) old_map[za.entries[i].name] = i;

  std::vector<uint8_t> ops(zb.entries.size(), 0);
  std::vector<uint8_t> all_new;
  std::vector<std::pair<size_t, size_t>> diff_pairs;

  for (size_t i = 0; i < zb.entries.size(); ++i) {
    const auto &eb = zb.entries[i];
    const uint8_t *pb = new_d.data() + eb.lhoff + eb.lh_len;
    auto it = old_map.find(eb.name);
    if (it == old_map.end()) {
      ops[i] = 2;
      all_new.insert(all_new.end(), pb, pb + eb.csz);
      continue;
    }
    const auto &ea = za.entries[it->second];
    const uint8_t *pa = old_d.data() + ea.lhoff + ea.lh_len;
    if (ea.csz == eb.csz && ea.crc == eb.crc && ea.method == eb.method &&
        std::memcmp(pa, pb, eb.csz) == 0) {
      ops[i] = 0;
    } else {
      ops[i] = 1;
      diff_pairs.push_back({it->second, i});
    }
  }
  pw.meta().bytes(ops.data(), ops.size());
  for (auto [ia, ib] : diff_pairs) {
    const auto &ea = za.entries[ia], &eb = zb.entries[ib];
    auto bd = make_bsdiff(old_d.data() + ea.lhoff + ea.lh_len, ea.csz,
                          new_d.data() + eb.lhoff + eb.lh_len, eb.csz,
                          eb.csz > (1u << 20) ? 4 : 1);
    push_sparse_bsdiff(pw, bd, true);
  }
  pw.push(P_S_EXTRA, all_new);
  return true;
}

// ---------------- ARM64 ELF encoder ----------------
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

struct VaPoint {
  uint64_t va;
  int64_t delta;
  uint8_t prio;
};

static VaMap build_va_map(const uint8_t *da, const ElfInfo &ea,
                          const uint8_t *db, const ElfInfo &eb,
                          const BsdiffOut *rodata_bd, uint64_t ro_va_a, uint64_t ro_va_b) {
  std::vector<VaPoint> pts;
  for (const auto &sa : ea.secs) {
    if (!(sa.flags & 2) || sa.addr == 0) continue;
    int bi = eb.find(sa.name);
    if (bi >= 0 && eb.secs[bi].addr != 0) {
      pts.push_back({sa.addr, int64_t(eb.secs[bi].addr) - int64_t(sa.addr), 0});
    }
  }

  if (rodata_bd && !rodata_bd->cadd.empty()) {
    int rbi = eb.find(".rodata");
    size_t ro_sz_b = (rbi >= 0) ? size_t(eb.secs[rbi].size) : 0;
    BufReader ra(rodata_bd->cadd), re(rodata_bd->cext), rk(rodata_bd->cseek);
    size_t opos = 0, npos = 0, dpos = 0;
    while (npos < ro_sz_b) {
      size_t add_len = ra.uvar();
      size_t ext_len = re.uvar();
      int64_t seek = rk.svar();
      if (add_len >= 32 && dpos + add_len <= rodata_bd->diff.size()) {
        size_t zeros = 0;
        for (size_t k = 0; k < add_len; ++k) if (rodata_bd->diff[dpos + k] == 0) zeros++;
        if (zeros * 10 >= add_len * 8) {
          int64_t d = int64_t(ro_va_b + npos) - int64_t(ro_va_a + opos);
          pts.push_back({ro_va_a + opos, d, 2});
        }
      }
      dpos += add_len;
      npos += add_len + ext_len;
      opos = size_t(int64_t(opos + add_len) + seek);
    }
  }

  int syma_i = ea.find(".symtab"), stra_i = ea.find(".strtab");
  int symb_i = eb.find(".symtab"), strb_i = eb.find(".strtab");
  int roa_sec = ea.find(".rodata"), rob_sec = eb.find(".rodata");
  if (syma_i >= 0 && stra_i >= 0 && symb_i >= 0 && strb_i >= 0) {
    struct SymEnt { uint64_t va; uint64_t sz; uint16_t sh; };
    auto extract_syms = [](const uint8_t *d, const ElfInfo &ei, int symi, int stri) {
      const auto &ss = ei.secs[symi];
      const auto &st = ei.secs[stri];
      std::unordered_map<std::string_view, std::vector<SymEnt>> m;
      m.reserve(size_t(ss.size / 24));
      for (uint64_t off = 0; off + 24 <= ss.size; off += 24) {
        uint32_t noff = rd32(d + ss.offset + off);
        uint16_t shndx = rd16(d + ss.offset + off + 6);
        uint64_t val = rd64(d + ss.offset + off + 8);
        uint64_t sz = rd64(d + ss.offset + off + 16);
        if (noff == 0 || val == 0 || shndx == 0 || shndx >= 0xff00) continue;
        if (noff >= st.size) continue;
        const char *s = reinterpret_cast<const char *>(d + st.offset + noff);
        size_t slen = strnlen(s, size_t(st.size - noff));
        if (slen == 0 || s[0] == '$' || s[0] == '.') continue;
        if (slen >= 5 && std::memcmp(s, "anon.", 5) == 0) continue;
        m[std::string_view(s, slen)].push_back({val, sz, shndx});
      }
      return m;
    };
    auto add_sym_match = [&](const SymEnt &a, const SymEnt &b) {
      if (roa_sec >= 0 && rob_sec >= 0 && a.sh == roa_sec && b.sh == rob_sec) {
        const auto &sa = ea.secs[roa_sec], &sb = eb.secs[rob_sec];
        if (a.va >= sa.addr && b.va >= sb.addr) {
          uint64_t oa = a.va - sa.addr, ob = b.va - sb.addr;
          size_t chk = size_t(std::min<uint64_t>({a.sz ? a.sz : 16, b.sz ? b.sz : 16, 32}));
          if (oa + chk <= sa.size && ob + chk <= sb.size && chk >= 4) {
            size_t eq = 0;
            for (size_t k = 0; k < chk; ++k) if (da[sa.offset + oa + k] == db[sb.offset + ob + k]) eq++;
            if (eq * 2 < chk) return;
          }
        }
      }
      pts.push_back({a.va, int64_t(b.va) - int64_t(a.va), 2});
    };
    auto ma = extract_syms(da, ea, syma_i, stra_i);
    auto mb = extract_syms(db, eb, symb_i, strb_i);
    std::unordered_map<std::string, std::vector<SymEnt>> ma_norm, mb_norm;
    auto by_va = [](const SymEnt &x, const SymEnt &y) { return x.va < y.va; };
    for (auto &[name, va_list] : ma) {
      auto it = mb.find(name);
      if (it != mb.end()) {
        auto &vb_list = it->second;
        if (va_list.size() == vb_list.size()) {
          if (va_list.size() > 1) {
            std::sort(va_list.begin(), va_list.end(), by_va);
            std::sort(vb_list.begin(), vb_list.end(), by_va);
          }
          for (size_t k = 0; k < va_list.size(); ++k) add_sym_match(va_list[k], vb_list[k]);
        }
      } else {
        std::string ns = norm_sym_name(name);
        if (ns != name) {
          auto &v = ma_norm[std::move(ns)];
          v.insert(v.end(), va_list.begin(), va_list.end());
        }
      }
    }
    for (auto &[name, vb_list] : mb) {
      if (ma.find(name) == ma.end()) {
        std::string ns = norm_sym_name(name);
        if (ns != name) {
          auto &v = mb_norm[std::move(ns)];
          v.insert(v.end(), vb_list.begin(), vb_list.end());
        }
      }
    }
    for (auto &[base, va_list] : ma_norm) {
      auto it = mb_norm.find(base);
      if (it == mb_norm.end()) continue;
      auto &vb_list = it->second;
      if (va_list.size() == vb_list.size()) {
        if (va_list.size() > 1) {
          std::sort(va_list.begin(), va_list.end(), by_va);
          std::sort(vb_list.begin(), vb_list.end(), by_va);
        }
        for (size_t k = 0; k < va_list.size(); ++k) add_sym_match(va_list[k], vb_list[k]);
      }
    }
  }

  // 2b. .rela.dyn GOT symbol offsets (catches internal .got shifts!)
  int rda_i = ea.find(".rela.dyn"), rdb_i = eb.find(".rela.dyn");
  int dsa_i = ea.find(".dynsym"), dsb_i = eb.find(".dynsym");
  int dsta_i = ea.find(".dynstr"), dstb_i = eb.find(".dynstr");
  if (rda_i >= 0 && rdb_i >= 0 && dsa_i >= 0 && dsb_i >= 0 && dsta_i >= 0 && dstb_i >= 0) {
    auto extract_got = [](const uint8_t *d, const ElfInfo &ei, int ri, int di, int si) {
      const auto &rs = ei.secs[ri], &ds = ei.secs[di], &st = ei.secs[si];
      std::unordered_map<std::string_view, uint64_t> m;
      for (uint64_t off = 0; off + 24 <= rs.size; off += 24) {
        uint64_t ro = rd64(d + rs.offset + off), ri_v = rd64(d + rs.offset + off + 8);
        uint32_t sym = uint32_t(ri_v >> 32);
        if (sym && uint64_t(sym) * 24 + 24 <= ds.size) {
          uint32_t no = rd32(d + ds.offset + uint64_t(sym) * 24);
          if (no && no < st.size) {
            const char *s = reinterpret_cast<const char *>(d + st.offset + no);
            m[std::string_view(s, strnlen(s, size_t(st.size - no)))] = ro;
          }
        }
      }
      return m;
    };
    auto ga = extract_got(da, ea, rda_i, dsa_i, dsta_i);
    auto gb = extract_got(db, eb, rdb_i, dsb_i, dstb_i);
    for (auto &[nm, va] : ga) {
      auto it = gb.find(nm);
      if (it != gb.end()) pts.push_back({va, int64_t(it->second) - int64_t(va), 2});
    }
  }

  std::sort(pts.begin(), pts.end(), [](const VaPoint &a, const VaPoint &b) {
    return a.va < b.va || (a.va == b.va && a.prio > b.prio);
  });

  VaMap vm;
  for (const auto &p : pts) {
    if (!vm.vas.empty() && p.va == vm.vas.back()) continue;
    if (!vm.deltas.empty() && p.delta == vm.deltas.back()) continue;
    vm.vas.push_back(p.va);
    vm.deltas.push_back(p.delta);
  }
  return vm;
}

static std::vector<uint32_t> mask_arm64_insns(const uint8_t *src, size_t len) {
  size_t n = len / 4;
  std::vector<uint32_t> out(n);
  bool adrp_live[32] = {};
  for (size_t i = 0; i < n; ++i) {
    uint32_t w = rd32(src + i * 4);
    uint32_t m = w;
    if ((w & 0x7c000000u) == 0x14000000u) {
      m = w & 0xfc000000u;
      if (w & 0x80000000u) {
        for (int r = 0; r <= 18; ++r) adrp_live[r] = false;
        adrp_live[30] = false;
      } else {
        std::memset(adrp_live, 0, sizeof(adrp_live));
      }
    } else if ((w & 0x9f000000u) == 0x90000000u) {
      m = w & 0x9f00001fu;
      uint32_t rd = w & 31u;
      if (rd < 31) adrp_live[rd] = true;
    } else if ((w & 0x9f000000u) == 0x10000000u) {
      m = w & 0x9f00001fu;
      uint32_t rd = w & 31u;
      if (rd < 31) adrp_live[rd] = false;
    } else if ((w & 0x7fc00000u) == 0x11000000u || (w & 0x7fc00000u) == 0x51000000u) { // ADD/SUB imm12
      uint32_t rn = (w >> 5) & 31u, rd = w & 31u;
      if (rn == 31 || ((w & 0xffc00000u) == 0x91000000u && adrp_live[rn])) m = w & ~0x3ffc00u;
      if (rd < 31) adrp_live[rd] = false;
    } else if ((w & 0x3b000000u) == 0x39000000u) {
      uint32_t rn = (w >> 5) & 31u, rt = w & 31u;
      uint32_t is_fp = (w >> 26) & 1u, sz = (w >> 30) & 3u, opc = (w >> 22) & 3u;
      if (rn == 31 || adrp_live[rn]) m = w & ~0x3ffc00u;
      if (!is_fp && opc != 0 && !(sz == 3 && opc == 2) && rt < 31) adrp_live[rt] = false;
    } else if ((w & 0xff000010u) == 0x54000000u || (w & 0x7e000000u) == 0x34000000u ||
               (w & 0x3b000000u) == 0x18000000u) {
      m = w & ~0x00ffffe0u;
      if ((w & 0x3b000000u) == 0x18000000u && !((w >> 26) & 1u) && ((w >> 30) & 3u) != 3u) {
        uint32_t rt = w & 31u;
        if (rt < 31) adrp_live[rt] = false;
      }
    } else if ((w & 0x7e000000u) == 0x36000000u) {
      m = w & ~0x0007ffe0u;
    } else if ((w & 0xfe1ffc1fu) == 0xd61f0000u) {
      if (((w >> 21) & 3u) == 1) {
        for (int r = 0; r <= 18; ++r) adrp_live[r] = false;
        adrp_live[30] = false;
      } else {
        std::memset(adrp_live, 0, sizeof(adrp_live));
      }
    } else {
      uint32_t op0 = (w >> 25) & 0xfu;
      if ((op0 & 0xeu) == 0x8u || (op0 & 0x7u) == 0x5u) {
        uint32_t rd = w & 31u;
        if (rd < 31) adrp_live[rd] = false;
      } else if ((op0 & 0x5u) == 0x4u && !((w >> 26) & 1u)) {
        if ((w & 0x3a400000u) == 0x28400000u) {
          uint32_t rt = w & 31u, rt2 = (w >> 10) & 31u;
          if (rt < 31) adrp_live[rt] = false;
          if (rt2 < 31) adrp_live[rt2] = false;
        } else if (((w >> 22) & 3u) != 0) {
          uint32_t rt = w & 31u;
          if (rt < 31) adrp_live[rt] = false;
        }
      }
    }
    out[i] = m;
  }
  return out;
}

static inline uint64_t hash4ins(const uint32_t *p) {
  uint64_t a = uint64_t(p[0]) | (uint64_t(p[1]) << 32);
  uint64_t b = uint64_t(p[2]) | (uint64_t(p[3]) << 32);
  uint64_t v = a ^ (b * 0x9e3779b97f4a7c15ULL);
  v ^= v >> 33;
  v *= 0xff51afd7ed558ccdULL;
  v ^= v >> 33;
  return v;
}

struct TextRawOp { uint32_t clen, elen; int64_t seek; };

static std::vector<TextRawOp> match_arm64_norm(const uint8_t *old_d, size_t old_len,
                                               const uint8_t *new_d, size_t new_len,
                                               const std::vector<int64_t> &sym_hints) {
  std::vector<TextRawOp> ops;
  size_t old_n = old_len / 4;
  size_t new_n = new_len / 4;
  if (new_n == 0) return ops;
  if (old_n < 8) {
    ops.push_back({0, uint32_t(new_n), 0});
    return ops;
  }

  auto oa = mask_arm64_insns(old_d, old_len);
  auto nb = mask_arm64_insns(new_d, new_len);

  uint32_t hbits = 14;
  while ((1u << hbits) < old_n && hbits < 25) hbits++;
  uint32_t hmask = (1u << hbits) - 1;
  std::vector<uint32_t> head(1u << hbits, UINT32_MAX);
  std::vector<uint8_t> bcnt(1u << hbits, 0);
  std::vector<uint32_t> prev(old_n, UINT32_MAX);
  for (size_t i = 0; i + 4 <= old_n; ++i) {
    uint32_t h = uint32_t(hash4ins(oa.data() + i)) & hmask;
    if (bcnt[h] < 128) {
      prev[i] = head[h];
      head[h] = uint32_t(i);
      bcnt[h]++;
    }
  }

  auto match_ins = [&](size_t op, size_t np) -> size_t {
    size_t ml = std::min(old_n - op, new_n - np);
    size_t l = 0;
    while (l < ml && oa[op + l] == nb[np + l]) l++;
    return l;
  };

  size_t scan = 0, len = 0, pos = 0;
  size_t lastscan = 0, lastpos = 0;
  int64_t lastoffset = 0;

  while (scan < new_n) {
    size_t oldscore = 0;
    for (size_t scsc = scan += len; scan < new_n; scan++) {
      size_t best_len = 0, best_pos = 0;
      if (scan + 2 <= new_n) {
        if (scan < sym_hints.size() && sym_hints[scan] != INT64_MIN) {
          int64_t cand = int64_t(scan) + sym_hints[scan];
          if (cand >= 0 && size_t(cand) + 2 <= old_n &&
              oa[size_t(cand)] == nb[scan] && oa[size_t(cand) + 1] == nb[scan + 1]) {
            best_len = match_ins(size_t(cand), scan);
            best_pos = size_t(cand);
          }
        }
        int64_t pred = int64_t(scan) + lastoffset;
        if (best_len < 16) {
          static const int offs[] = {
              0, 1, -1, 2, -2, 3, -3, 4, -4, 5, -5, 6, -6, 7, -7, 8, -8,
              10, -10, 12, -12, 16, -16, 20, -20, 24, -24, 32, -32, 48, -48,
              64, -64, 96, -96, 128, -128};
          for (int d : offs) {
            int64_t cand = pred + d;
            if (cand >= 0 && size_t(cand) + 2 <= old_n &&
                oa[size_t(cand)] == nb[scan] && oa[size_t(cand) + 1] == nb[scan + 1]) {
              size_t l = match_ins(size_t(cand), scan);
              if (l > best_len) {
                best_len = l;
                best_pos = size_t(cand);
                if (best_len >= 16) break;
              }
            }
          }
        }
        if (best_len < 12 && scan + 6 <= new_n) {
          uint32_t h = uint32_t(hash4ins(nb.data() + scan)) & hmask;
          uint32_t idx = head[h];
          int steps = 0;
          while (idx != UINT32_MAX && steps < 80) {
            if (oa[idx] == nb[scan] && oa[idx + 1] == nb[scan + 1] &&
                oa[idx + 2] == nb[scan + 2] && oa[idx + 3] == nb[scan + 3]) {
              size_t l = match_ins(idx, scan);
              bool is_near = (std::abs(int64_t(idx) - pred) <= 1024);
              size_t min_far = is_near ? 4 : 6;
              if (l >= min_far && l > best_len) {
                best_len = l;
                best_pos = idx;
                if (best_len >= 32) break;
              }
            }
            idx = prev[idx];
            steps++;
          }
        }
      }
      len = best_len;
      pos = best_pos;

      for (; scsc < scan + len; scsc++) {
        int64_t op = int64_t(scsc) + lastoffset;
        if (op >= 0 && size_t(op) < old_n && oa[size_t(op)] == nb[scsc]) oldscore++;
      }

      bool is_near_jump = (std::abs(int64_t(pos) - (int64_t(scan) + lastoffset)) <= 512);
      size_t thresh = is_near_jump ? 3 : 5;
      if ((len == oldscore && len != 0) || len > oldscore + thresh) break;

      int64_t op = int64_t(scan) + lastoffset;
      if (op >= 0 && size_t(op) < old_n && oa[size_t(op)] == nb[scan]) oldscore--;
    }

    if (len != oldscore || scan == new_n) {
      int64_t s = 0, Sf = 0;
      size_t lenf = 0;
      for (size_t i = 0; (lastscan + i < scan) && (lastpos + i < old_n);) {
        if (oa[lastpos + i] == nb[lastscan + i]) s++;
        i++;
        if (s * 2 - int64_t(i) > Sf * 2 - int64_t(lenf)) {
          Sf = s;
          lenf = i;
        }
      }

      size_t lenb = 0;
      if (scan < new_n) {
        int64_t sb = 0, Sb = 0;
        for (size_t i = 1; (scan >= lastscan + i) && (pos >= i); i++) {
          if (oa[pos - i] == nb[scan - i]) sb++;
          if (sb * 2 - int64_t(i) > Sb * 2 - int64_t(lenb)) {
            Sb = sb;
            lenb = i;
          }
        }
      }

      if (lastscan + lenf > scan - lenb) {
        size_t overlap = (lastscan + lenf) - (scan - lenb);
        int64_t ss = 0, Ss = 0;
        size_t lens = 0;
        for (size_t i = 0; i < overlap; i++) {
          if (nb[lastscan + lenf - overlap + i] == oa[lastpos + lenf - overlap + i]) ss++;
          if (nb[scan - lenb + i] == oa[pos - lenb + i]) ss--;
          if (ss > Ss) {
            Ss = ss;
            lens = i + 1;
          }
        }
        lenf += lens - overlap;
        lenb -= lens;
      }

      size_t ext_len = (scan - lenb) - (lastscan + lenf);
      int64_t seek = int64_t(pos - lenb) - int64_t(lastpos + lenf);
      if (!ops.empty() && ops.back().elen == 0 && ops.back().seek == 0) {
        ops.back().clen += uint32_t(lenf);
        ops.back().elen = uint32_t(ext_len);
        ops.back().seek = seek;
      } else {
        ops.push_back({uint32_t(lenf), uint32_t(ext_len), seek});
      }

      lastscan = scan - lenb;
      lastpos = pos - lenb;
      lastoffset = int64_t(pos) - int64_t(scan);
    }
  }
  return ops;
}

static bool pack_elf(PoolWriter &pw, TextMaskTagCM &cm_enc, RangeEnc &re_enc,
                     const std::vector<uint8_t> &old_d, const std::vector<uint8_t> &new_d) {
  auto ea = parse_elf(old_d.data(), old_d.size());
  auto eb = parse_elf(new_d.data(), new_d.size());
  if (!ea.valid || !eb.valid) return false;

  int roa_i = ea.find(".rodata"), rob_i = eb.find(".rodata");
  BsdiffOut ro_bd;
  uint64_t ro_va_a = 0, ro_va_b = 0;
  bool has_ro = (roa_i >= 0 && rob_i >= 0 && ea.secs[roa_i].size > 0 && eb.secs[rob_i].size > 0);
  if (has_ro) {
    const auto &sa = ea.secs[roa_i], &sb = eb.secs[rob_i];
    ro_va_a = sa.addr;
    ro_va_b = sb.addr;
    ro_bd = make_bsdiff(old_d.data() + sa.offset, size_t(sa.size),
                        new_d.data() + sb.offset, size_t(sb.size), 2);
  }

  VaMap vm = build_va_map(old_d.data(), ea, new_d.data(), eb,
                          has_ro ? &ro_bd : nullptr, ro_va_a, ro_va_b);

  int ta_i = ea.find(".text"), tb_i = eb.find(".text");
  bool has_text = (ta_i >= 0 && tb_i >= 0 && ea.secs[ta_i].size > 0 && eb.secs[tb_i].size > 0);
  std::vector<TextRawOp> text_ops;
  if (has_text) {
    const auto &sta = ea.secs[ta_i], &stb = eb.secs[tb_i];
    size_t new_ins = size_t(stb.size) / 4;
    std::vector<int64_t> sym_hints(new_ins, INT64_MIN);
    uint64_t a_end = sta.addr + sta.size, b_end = stb.addr + stb.size;
    if (!vm.vas.empty()) {
      auto it = std::upper_bound(vm.vas.begin(), vm.vas.end(), sta.addr);
      size_t idx = (it == vm.vas.begin()) ? 0 : size_t(it - vm.vas.begin()) - 1;
      for (; idx < vm.vas.size(); ++idx) {
        uint64_t s = std::max(vm.vas[idx], sta.addr);
        if (s >= a_end) break;
        uint64_t e = (idx + 1 < vm.vas.size()) ? std::min(vm.vas[idx + 1], a_end) : a_end;
        if (e <= s) continue;
        int64_t nb_va = int64_t(s) + vm.deltas[idx];
        if (nb_va < int64_t(stb.addr) || uint64_t(nb_va) >= b_end) continue;
        uint64_t oi = (s - sta.addr) / 4;
        uint64_t ni = (uint64_t(nb_va) - stb.addr) / 4;
        int64_t delta_ins = int64_t(oi) - int64_t(ni);
        uint64_t len_ins = std::min<uint64_t>((e - s) / 4, new_ins - ni);
        for (uint64_t k = 0; k < len_ins; ++k) sym_hints[ni + k] = delta_ins;
      }
    }
    text_ops = match_arm64_norm(old_d.data() + sta.offset, size_t(sta.size),
                                new_d.data() + stb.offset, size_t(stb.size), sym_hints);
    if (ea.find(".symtab") < 0 || eb.find(".symtab") < 0) {
      std::vector<TextSpan> long_sp;
      int64_t op = 0;
      uint32_t np = 0;
      for (const auto &o : text_ops) {
        if (o.clen >= 16) long_sp.push_back({uint32_t(op), np, o.clen});
        np += o.clen + o.elen;
        op += int64_t(o.clen) + o.seek;
      }
      merge_text_spans_into_vamap(vm, long_sp, sta.addr, stb.addr);
    }
  }

  static const std::vector<std::pair<std::string, ElfSecKind>> order = {
      {".rodata", SK_RAW},
      {".text", SK_TEXT_ARM64},
      {".data.rel.ro", SK_DATA_RELOC},
      {".data", SK_DATA_RELOC},
      {".init_array", SK_DATA_RELOC},
      {".fini_array", SK_DATA_RELOC},
      {".got", SK_DATA_RELOC},
      {".got.plt", SK_DATA_RELOC},
      {".dynamic", SK_DATA_RELOC},
      {".relr.dyn", SK_RELR},
      {".rela.dyn", SK_RELA},
      {".rela.plt", SK_RELA},
      {".eh_frame", SK_EH_FRAME},
      {".eh_frame_hdr", SK_EH_FRAME_HDR},
      {".strtab", SK_STRTAB},
      {".symtab", SK_SYMTAB},
  };

  struct Handled { std::string name; ElfSecKind kind; int idx_a, idx_b; };
  std::vector<Handled> handled;
  for (const auto &[nm, kind] : order) {
    int bi = eb.find(nm);
    if (bi < 0 || eb.secs[bi].type == 8 || eb.secs[bi].size == 0) continue;
    int ai = ea.find(nm);
    if (ai >= 0 && (ea.secs[ai].type == 8 || ea.secs[ai].size == 0)) ai = -1;
    if (ai < 0 && kind != SK_EH_FRAME_HDR) continue;
    handled.push_back({nm, kind, ai, bi});
  }
  if (handled.empty()) return false;

  pw.meta().u8(OP_ELF);
  pw.meta().uvar(new_d.size());
  serialize_vamap(vm, pw);

  std::vector<uint16_t> shndx_map(ea.secs.size(), 0);
  for (size_t i = 0; i < ea.secs.size(); ++i) {
    int bi = eb.find(ea.secs[i].name);
    shndx_map[i] = (bi >= 0) ? uint16_t(bi) : uint16_t(i);
  }
  pw.meta().uvar(shndx_map.size());
  for (uint16_t v : shndx_map) pw.meta().uvar(v);

  auto reloc_addrs = decode_reloc_addrs(old_d.data(), ea);

  pw.meta().uvar(handled.size());
  OffsetMap strmap;
  const uint8_t *str_a_ptr = nullptr, *str_b_ptr = nullptr;
  size_t str_a_len = 0, str_b_len = 0;
  bool have_eh_b = false;
  uint64_t eh_va_b = 0, eh_off_b = 0, eh_sz_b = 0;
  std::vector<std::pair<uint64_t, uint64_t>> cov_a, cov_b;

  for (const auto &h : handled) {
    const auto &sb = eb.secs[h.idx_b];
    pw.meta().u8(h.kind);
    pw.meta().uvar(sb.addr);
    pw.meta().uvar(sb.offset);
    pw.meta().uvar(sb.size);
    pw.meta().svar(h.idx_a);

    cov_b.push_back({sb.offset, sb.offset + sb.size});
    if (h.idx_a >= 0) {
      const auto &sa = ea.secs[h.idx_a];
      cov_a.push_back({sa.offset, sa.offset + sa.size});
    }

    const uint8_t *bd_ptr = new_d.data() + sb.offset;
    size_t b_len = size_t(sb.size);

    if (h.kind == SK_RAW) {
      if (h.name == ".rodata" && has_ro) {
        push_sparse_bsdiff(pw, ro_bd, true);
      } else {
        const auto &sa = ea.secs[h.idx_a];
        auto bd = make_bsdiff(old_d.data() + sa.offset, size_t(sa.size), bd_ptr, b_len);
        push_sparse_bsdiff(pw, bd, true);
      }
    } else if (h.kind == SK_TEXT_ARM64) {
      const auto &sa = ea.secs[h.idx_a];
      uint32_t n_ins_b = uint32_t(b_len / 4);
      auto ivm = InvVaMap::build(vm, sa.addr, sa.size, sb.addr, sb.size);

      BufWriter wc, we, ws;
      std::vector<uint8_t> smodes;
      std::vector<TextSpan> spans;
      int64_t cur_opos = 0;
      uint32_t npos = 0;
      for (const auto &op : text_ops) {
        wc.uvar(op.clen);
        we.uvar(op.elen);
        if (op.clen > 0) spans.push_back({uint32_t(cur_opos), npos, op.clen});
        npos += op.clen + op.elen;
        int64_t seq_opos = cur_opos + int64_t(op.clen);
        int64_t next_opos = seq_opos + op.seek;
        if (npos < n_ins_b) {
          int64_t pred = ivm.pred_old_ins(npos, sa.addr, sb.addr);
          if (next_opos == seq_opos) {
            smodes.push_back(0);
          } else if (next_opos == pred) {
            smodes.push_back(1);
          } else {
            int64_t d_seq = next_opos - seq_opos;
            int64_t d_pred = next_opos - pred;
            if (std::abs(d_seq) <= std::abs(d_pred)) {
              smodes.push_back(2);
              ws.svar(d_seq);
            } else {
              smodes.push_back(3);
              ws.svar(d_pred);
            }
          }
        }
        cur_opos = next_opos;
      }

      std::vector<uint8_t> pred_out(b_len, 0);
      relocate_text_spans(old_d.data() + sa.offset, size_t(sa.size), sa.addr, sb.addr,
                          spans, vm, pred_out.data());

      // Encode (is_diff, tag) via 16-bit Context-Mixing, and mod-wrapped deltas into solid pools!
      BufWriter w_bl, w_adrp, w_i12, w_br19, w_br14;
      std::vector<uint8_t> g0, g1, g2, g3;
      auto gi21 = [](uint32_t w) -> uint64_t {
        return (uint64_t((w >> 5) & 0x7ffffu) << 2) | ((w >> 29) & 3u);
      };
      auto wrap_s = [](uint64_t diff, int bits) -> int64_t {
        uint64_t mask = (1ULL << bits) - 1;
        return sext(diff & mask, bits);
      };

      for (const auto &sp : spans) {
        cm_enc.reset_span();
        for (uint32_t k = 0; k < sp.len_ins; ++k) {
          uint32_t ni = sp.new_ins + k;
          uint32_t wp = rd32(pred_out.data() + size_t(ni) * 4);
          uint32_t wb = rd32(bd_ptr + size_t(ni) * 4);
          int sctx = (k < 2 || k + 2 >= sp.len_ins) ? 2 : (sp.len_ins < 24 ? 1 : 0);
          int tag = -1;
          if (wp != wb) {
            if ((wp & 0x9f00001fu) == (wb & 0x9f00001fu) && (wp & 0x1f000000u) == 0x10000000u) tag = 2;
            else if ((wp & 0xfc000000u) == (wb & 0xfc000000u) && (wp & 0x7c000000u) == 0x14000000u) tag = 1;
            else if ((wp & 0xffc003ffu) == (wb & 0xffc003ffu)) tag = 3;
            else if ((wp & 0xfff8001fu) == (wb & 0xfff8001fu)) tag = 5;
            else if ((wp & 0xff00001fu) == (wb & 0xff00001fu)) tag = 4;
            else tag = 0;
          }
          cm_enc.step(re_enc, wp, tag, sctx);
          if (tag == 1) w_bl.svar(wrap_s((wb & 0x03ffffffu) - (wp & 0x03ffffffu), 26));
          else if (tag == 2) w_adrp.svar(wrap_s(gi21(wb) - gi21(wp), 21));
          else if (tag == 3) w_i12.svar(wrap_s(((wb >> 10) & 0xfffu) - ((wp >> 10) & 0xfffu), 12));
          else if (tag == 4) w_br19.svar(wrap_s(((wb >> 5) & 0x7ffffu) - ((wp >> 5) & 0x7ffffu), 19));
          else if (tag == 5) w_br14.svar(wrap_s(((wb >> 5) & 0x3fffu) - ((wp >> 5) & 0x3fffu), 14));
          else if (tag == 0) {
            uint32_t x = wb ^ wp;
            g0.push_back(uint8_t(x));
            g1.push_back(uint8_t(x >> 8));
            g2.push_back(uint8_t(x >> 16));
            g3.push_back(uint8_t(x >> 24));
          }
        }
      }

      // Collect extra bytes with exact-PC ARM64 target transform!
      std::vector<uint8_t> extra_bytes;
      auto emit_gap = [&](uint32_t from, uint32_t to) {
        size_t base = extra_bytes.size();
        extra_bytes.resize(base + size_t(to - from) * 4);
        for (uint32_t ins = from; ins < to; ++ins) {
          uint32_t w = rd32(bd_ptr + size_t(ins) * 4);
          wr32(extra_bytes.data() + base + size_t(ins - from) * 4,
               transform_extra_insn(w, sb.addr + uint64_t(ins) * 4, true));
        }
      };
      uint32_t cur_ins = 0;
      for (const auto &sp : spans) {
        if (sp.new_ins > cur_ins) emit_gap(cur_ins, sp.new_ins);
        cur_ins = sp.new_ins + sp.len_ins;
      }
      if (cur_ins < n_ins_b) emit_gap(cur_ins, n_ins_b);
      if (b_len & 3)
        extra_bytes.insert(extra_bytes.end(), bd_ptr + (b_len & ~size_t(3)), bd_ptr + b_len);

      pw.push(P_T_COPY, wc.buf);
      pw.push(P_T_EXT, we.buf);
      pw.push(P_T_SMODE, smodes);
      pw.push(P_T_SEEK, ws.buf);
      pw.push(P_T_BL, w_bl.buf);
      pw.push(P_T_ADRP, w_adrp.buf);
      pw.push(P_T_I12, w_i12.buf);
      pw.push(P_T_BR19, w_br19.buf);
      pw.push(P_T_BR14, w_br14.buf);
      pw.push(P_T_GEN0, g0);
      pw.push(P_T_GEN1, g1);
      pw.push(P_T_GEN2, g2);
      pw.push(P_T_GEN3, g3);
      pw.push(P_T_EXTRA, extra_bytes);
    } else if (h.kind == SK_DATA_RELOC) {
      const auto &sa = ea.secs[h.idx_a];
      auto pred = relocate_data_section(old_d.data() + sa.offset, size_t(sa.size), sa.addr, reloc_addrs, vm);
      auto bd = make_bsdiff(pred.data(), pred.size(), bd_ptr, b_len);
      push_sparse_bsdiff(pw, bd);
    } else if (h.kind == SK_RELR) {
      auto pred = predict_relr(old_d.data(), ea, vm);
      auto bd = make_bsdiff(pred.data(), pred.size(), bd_ptr, b_len);
      push_sparse_bsdiff(pw, bd);
    } else if (h.kind == SK_RELA) {
      const auto &sa = ea.secs[h.idx_a];
      auto pred = predict_rela(old_d.data() + sa.offset, size_t(sa.size), vm);
      auto bd = make_bsdiff(pred.data(), pred.size(), bd_ptr, b_len);
      push_sparse_bsdiff(pw, bd);
    } else if (h.kind == SK_EH_FRAME) {
      const auto &sa = ea.secs[h.idx_a];
      std::vector<uint8_t> na, nb, check_b;
      bool ok = transform_eh_frame(old_d.data() + sa.offset, size_t(sa.size), sa.addr, &vm, 1, na) &&
                transform_eh_frame(bd_ptr, b_len, sb.addr, nullptr, 0, nb) &&
                transform_eh_frame(nb.data(), nb.size(), sb.addr, nullptr, 2, check_b) &&
                check_b.size() == b_len && std::memcmp(check_b.data(), bd_ptr, b_len) == 0;
      if (ok) {
        pw.meta().u8(1);
        auto bd = make_bsdiff(na.data(), na.size(), nb.data(), nb.size());
        push_sparse_bsdiff(pw, bd);
      } else {
        pw.meta().u8(0);
        auto bd = make_bsdiff(old_d.data() + sa.offset, size_t(sa.size), bd_ptr, b_len);
        push_sparse_bsdiff(pw, bd);
      }
      have_eh_b = true;
      eh_va_b = sb.addr;
      eh_off_b = sb.offset;
      eh_sz_b = sb.size;
    } else if (h.kind == SK_EH_FRAME_HDR) {
      std::vector<uint8_t> pred;
      if (have_eh_b) pred = build_eh_frame_hdr(new_d.data() + eh_off_b, size_t(eh_sz_b), eh_va_b, sb.addr);
      if (pred.size() == b_len && std::memcmp(pred.data(), bd_ptr, b_len) == 0) {
        pw.meta().u8(0);
      } else {
        pw.meta().u8(1);
        const uint8_t *base_p = pred.empty() ? (h.idx_a >= 0 ? old_d.data() + ea.secs[h.idx_a].offset : nullptr) : pred.data();
        size_t base_l = pred.empty() ? (h.idx_a >= 0 ? size_t(ea.secs[h.idx_a].size) : 0) : pred.size();
        auto bd = make_bsdiff(base_p, base_l, bd_ptr, b_len);
        push_sparse_bsdiff(pw, bd);
      }
    } else if (h.kind == SK_STRTAB) {
      const auto &sa = ea.secs[h.idx_a];
      auto bd = make_bsdiff(old_d.data() + sa.offset, size_t(sa.size), bd_ptr, b_len, 2);
      strmap = build_offset_map_from_bsdiff({bd.cadd.data(), bd.cadd.size()},
                                            {bd.cext.data(), bd.cext.size()},
                                            {bd.cseek.data(), bd.cseek.size()}, b_len);
      str_a_ptr = old_d.data() + sa.offset;
      str_a_len = size_t(sa.size);
      str_b_ptr = bd_ptr;
      str_b_len = b_len;
      push_sparse_bsdiff(pw, bd, true);
    } else if (h.kind == SK_SYMTAB) {
      const auto &sa = ea.secs[h.idx_a];
      auto pred = predict_symtab(old_d.data() + sa.offset, size_t(sa.size),
                                 str_a_ptr, str_a_len, str_b_ptr, str_b_len,
                                 vm, strmap, shndx_map);
      auto bd = make_bsdiff(pred.data(), pred.size(), bd_ptr, b_len, 4);
      push_sparse_bsdiff(pw, bd);
    }
  }

  auto gather_uncovered = [](const std::vector<uint8_t> &buf,
                             std::vector<std::pair<uint64_t, uint64_t>> ivs) {
    std::sort(ivs.begin(), ivs.end());
    std::vector<uint8_t> rest;
    uint64_t cur = 0;
    for (auto [s, e] : ivs) {
      if (s > cur) rest.insert(rest.end(), buf.begin() + cur, buf.begin() + s);
      if (e > cur) cur = e;
    }
    if (cur < buf.size()) rest.insert(rest.end(), buf.begin() + cur, buf.end());
    return rest;
  };
  auto a_rest = gather_uncovered(old_d, cov_a);
  auto b_rest = gather_uncovered(new_d, cov_b);
  pw.meta().uvar(b_rest.size());
  auto rbd = make_bsdiff(a_rest.data(), a_rest.size(), b_rest.data(), b_rest.size(), 2);
  push_sparse_bsdiff(pw, rbd);
  return true;
}

static std::vector<uint8_t> brotli_compress(const uint8_t *in, size_t in_len,
                                            BrotliEncoderMode mode = BROTLI_MODE_GENERIC) {
  if (in_len == 0) return {};
  size_t max_out = BrotliEncoderMaxCompressedSize(in_len);
  if (max_out == 0) max_out = in_len + (in_len >> 2) + 1024;
  std::vector<uint8_t> out(max_out);
  size_t out_len = max_out;
  BROTLI_BOOL ok = BrotliEncoderCompress(11, 24, mode, in_len, in, &out_len, out.data());
  if (!ok) return {};
  out.resize(out_len);
  return out;
}

int main(int argc, char **argv) {
  if (argc != 4) {
    std::cerr << "Usage: " << argv[0] << " OLDDIR NEWDIR PATCHFILE" << std::endl;
    return 1;
  }
  auto t0 = std::chrono::steady_clock::now();
  fs::path old_dir = argv[1], new_dir = argv[2], patch_path = argv[3];

  struct Entry {
    std::string rel;
    uint32_t mode;
    bool is_dir = false;
    bool is_symlink = false;
  };
  std::vector<Entry> entries;
  for (auto it = fs::recursive_directory_iterator(new_dir);
       it != fs::recursive_directory_iterator(); ++it) {
    std::string rel = it->path().lexically_relative(new_dir).generic_string();
    struct stat st{};
    if (::lstat(it->path().c_str(), &st) != 0) throw std::runtime_error("lstat failed");
    if (S_ISDIR(st.st_mode)) {
      if (fs::is_empty(it->path())) entries.push_back({rel, uint32_t(st.st_mode & 07777), true, false});
    } else if (S_ISLNK(st.st_mode)) {
      entries.push_back({rel, uint32_t(st.st_mode & 07777), false, true});
    } else if (S_ISREG(st.st_mode)) {
      entries.push_back({rel, uint32_t(st.st_mode & 07777), false, false});
    }
  }
  std::sort(entries.begin(), entries.end(),
            [](const Entry &a, const Entry &b) { return a.rel < b.rel; });

  PoolWriter pw;
  TextMaskTagCM cm_enc;
  RangeEnc re_enc;
  pw.meta().uvar(entries.size());

  for (const auto &e : entries) {
    pw.meta().str(e.rel);
    pw.meta().uvar(e.mode);
    fs::path np = new_dir / e.rel;
    fs::path op = old_dir / e.rel;

    if (e.is_dir) {
      pw.meta().u8(OP_DIR);
      continue;
    }
    if (e.is_symlink) {
      pw.meta().u8(OP_SYMLINK);
      pw.meta().str(fs::read_symlink(np).generic_string());
      continue;
    }

    auto new_data = read_file(np);
    bool has_old = fs::exists(op) && fs::is_regular_file(op);
    std::vector<uint8_t> old_data;
    if (has_old) old_data = read_file(op);

    if (has_old && old_data == new_data) {
      pw.meta().u8(OP_COPY);
      continue;
    }

    if (!has_old || old_data.size() < 64 || new_data.size() < 64) {
      pw.meta().u8(OP_RAW);
      pw.push(P_S_EXTRA, new_data);
    } else {
      bool done = false;
      if (new_data.size() >= 64 && new_data[0] == 0x7f && new_data[1] == 'E' &&
          new_data[2] == 'L' && new_data[3] == 'F') {
        done = pack_elf(pw, cm_enc, re_enc, old_data, new_data);
      }
      if (!done && (e.rel.ends_with(".ja") || e.rel.ends_with(".zip") || e.rel.ends_with(".xpi"))) {
        done = pack_zip(pw, old_data, new_data);
      }
      if (!done) {
        pw.meta().u8(OP_BSDIFF);
        pw.meta().uvar(new_data.size());
        auto bd = make_bsdiff(old_data.data(), old_data.size(), new_data.data(), new_data.size());
        push_sparse_bsdiff(pw, bd, true);
      }
    }
  }
  re_enc.finish();
  pw.pools[P_T_CM].buf = std::move(re_enc.out);

  std::cerr << "  [CM16 .text] isdiff=" << cm_enc.bytes_isdiff
            << " tag=" << cm_enc.bytes_tag << std::endl;

  static const char *pool_names[P_COUNT] = {
      "META", "VM_VA", "VM_DEL", "T_COPY", "T_EXT", "T_SMODE", "T_SEEK",
      "T_CM", "T_BL", "T_ADRP", "T_I12", "T_BR19", "T_BR14",
      "T_GEN0", "T_GEN1", "T_GEN2", "T_GEN3", "T_EXTRA",
      "B_CADD", "B_CEXT", "B_CSEEK", "B_DSKIP", "B_DVAL", "B_EXTRA",
      "S_CADD", "S_CEXT", "S_CSEEK", "S_DSKIP", "S_DVAL", "S_EXTRA"};

  auto is_varint_pool = [](int p) {
    return p == P_VM_VA || p == P_VM_DEL || p == P_T_COPY || p == P_T_EXT || p == P_T_SEEK ||
           p == P_T_BL || p == P_T_ADRP || p == P_T_I12 || p == P_T_BR19 || p == P_T_BR14 ||
           p == P_B_CADD || p == P_B_CEXT || p == P_B_CSEEK || p == P_B_DSKIP ||
           p == P_S_CADD || p == P_S_CEXT || p == P_S_CSEEK || p == P_S_DSKIP;
  };

  BufWriter final_out;
  final_out.u32(PATCH_MAGIC);
  final_out.u8(P_COUNT);

  for (int p = 0; p < P_COUNT; ++p) {
    const auto &raw = pw.pools[p].buf;
    final_out.uvar(raw.size());
    if (raw.empty()) continue;

    uint8_t best_codec = CODEC_RAW;
    std::vector<uint8_t> best = raw;

    if (p != P_T_CM) {
      auto try_lz = [&](uint32_t lc, uint32_t lp, uint32_t pb) {
        auto c = lzma_compress(raw.data(), raw.size(), lc, lp, pb);
        if (c.size() < best.size()) { best_codec = CODEC_LZMA2; best = std::move(c); }
      };
      if (p == P_T_EXTRA) {
        try_lz(3, 0, 2);
        try_lz(4, 0, 2);
        try_lz(2, 2, 2);
        try_lz(1, 2, 2);
        try_lz(0, 2, 2);
      } else {
        try_lz(3, 0, 0);
        try_lz(1, 0, 0);
        if (p == P_B_DVAL || p == P_T_BL || p == P_T_BR14 || p == P_T_I12 || p == P_T_COPY) {
          try_lz(0, 0, 0);
          try_lz(4, 0, 0);
        }
      }

      auto c_br = brotli_compress(raw.data(), raw.size(), BROTLI_MODE_GENERIC);
      if (!c_br.empty() && c_br.size() < best.size()) { best_codec = CODEC_BROTLI; best = std::move(c_br); }
      if (p == P_S_EXTRA || p == P_S_DVAL || p == P_META) {
        auto c_bt = brotli_compress(raw.data(), raw.size(), BROTLI_MODE_TEXT);
        if (!c_bt.empty() && c_bt.size() < best.size()) { best_codec = CODEC_BROTLI; best = std::move(c_bt); }
      }

      if (raw.size() <= (2u << 20)) {
        auto c_cm = cm_byte_compress(raw.data(), raw.size());
        if (c_cm.size() < best.size()) { best_codec = CODEC_CM_BYTE; best = std::move(c_cm); }
      }
      if (is_varint_pool(p) && raw.size() <= (2u << 20)) {
        auto c_cv = cm_varint_compress(raw.data(), raw.size());
        if (c_cv.size() < best.size()) { best_codec = CODEC_CM_VARINT; best = std::move(c_cv); }
      }
    }

    final_out.u8(best_codec);
    final_out.uvar(best.size());
    final_out.bytes(best.data(), best.size());

    static const char *cnames[] = {"RAW", "LZMA2", "BROTLI", "CM_BYTE", "CM_VAR"};
    std::cerr << "  Pool " << pool_names[p] << ": raw=" << raw.size()
              << " -> " << best.size() << " B [" << cnames[best_codec] << "]" << std::endl;
  }

  write_file(patch_path, final_out.buf.data(), final_out.buf.size(), 0644);
  double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  std::cerr << "V12 Patch size: " << final_out.buf.size() << " bytes in " << sec << " s" << std::endl;
  return 0;
}
