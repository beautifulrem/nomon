#pragma once
#include "arith.h"
#include "common.h"
#include <algorithm>
#include <array>
#include <map>
#include <unordered_map>

// ---------------- ELF64 structures & parser ----------------
struct ElfSec {
  uint16_t idx = 0;
  std::string name;
  uint32_t type = 0;
  uint64_t flags = 0;
  uint64_t addr = 0;
  uint64_t offset = 0;
  uint64_t size = 0;
  uint32_t link = 0;
  uint32_t info = 0;
  uint64_t align = 0;
  uint64_t entsize = 0;
};

struct ElfInfo {
  bool valid = false;
  std::vector<ElfSec> secs;
  std::unordered_map<std::string, int> by_name;
  int find(const std::string &n) const {
    auto it = by_name.find(n);
    return it == by_name.end() ? -1 : it->second;
  }
};

static inline uint16_t rd16(const uint8_t *p) {
  return uint16_t(p[0]) | (uint16_t(p[1]) << 8);
}
static inline uint32_t rd32(const uint8_t *p) {
  return uint32_t(p[0]) | (uint32_t(p[1]) << 8) | (uint32_t(p[2]) << 16) | (uint32_t(p[3]) << 24);
}
static inline uint64_t rd64(const uint8_t *p) {
  uint64_t v = 0;
  for (int i = 0; i < 8; ++i) v |= uint64_t(p[i]) << (i * 8);
  return v;
}
static inline void wr16(uint8_t *p, uint16_t v) {
  p[0] = uint8_t(v); p[1] = uint8_t(v >> 8);
}
static inline void wr32(uint8_t *p, uint32_t v) {
  p[0] = uint8_t(v); p[1] = uint8_t(v >> 8); p[2] = uint8_t(v >> 16); p[3] = uint8_t(v >> 24);
}
static inline void wr64(uint8_t *p, uint64_t v) {
  for (int i = 0; i < 8; ++i) p[i] = uint8_t(v >> (i * 8));
}

inline ElfInfo parse_elf(const uint8_t *d, size_t len) {
  ElfInfo e;
  if (len < 64) return e;
  if (d[0] != 0x7f || d[1] != 'E' || d[2] != 'L' || d[3] != 'F') return e;
  if (d[4] != 2 || d[5] != 1) return e; // 64-bit LE
  if (rd16(d + 18) != 183) return e;    // EM_AARCH64
  uint64_t shoff = rd64(d + 40);
  uint16_t shentsize = rd16(d + 58);
  uint16_t shnum = rd16(d + 60);
  uint16_t shstrndx = rd16(d + 62);
  if (shentsize != 64 || shnum == 0 || shstrndx >= shnum) return e;
  if (shoff + uint64_t(shnum) * 64 > len) return e;

  uint64_t str_off = rd64(d + shoff + uint64_t(shstrndx) * 64 + 24);
  uint64_t str_sz = rd64(d + shoff + uint64_t(shstrndx) * 64 + 32);
  if (str_off + str_sz > len) return e;

  e.secs.resize(shnum);
  for (uint16_t i = 0; i < shnum; ++i) {
    const uint8_t *s = d + shoff + uint64_t(i) * 64;
    ElfSec &sec = e.secs[i];
    sec.idx = i;
    uint32_t noff = rd32(s);
    sec.type = rd32(s + 4);
    sec.flags = rd64(s + 8);
    sec.addr = rd64(s + 16);
    sec.offset = rd64(s + 24);
    sec.size = rd64(s + 32);
    sec.link = rd32(s + 40);
    sec.info = rd32(s + 44);
    sec.align = rd64(s + 48);
    sec.entsize = rd64(s + 56);
    if (noff < str_sz) {
      const char *nm = reinterpret_cast<const char *>(d + str_off + noff);
      size_t maxlen = str_sz - noff;
      size_t slen = strnlen(nm, maxlen);
      sec.name.assign(nm, slen);
    }
    if (sec.type != 8 && sec.size > 0 && sec.offset + sec.size > len) return e;
    if (!sec.name.empty() && e.by_name.find(sec.name) == e.by_name.end())
      e.by_name[sec.name] = i;
  }
  e.valid = true;
  return e;
}

// ---------------- Piecewise-constant VA Map ----------------
struct VaMap {
  std::vector<uint64_t> vas;
  std::vector<int64_t> deltas;

  uint64_t map(uint64_t va) const {
    if (vas.empty()) return va;
    auto it = std::upper_bound(vas.begin(), vas.end(), va);
    if (it == vas.begin()) return va;
    size_t idx = size_t(it - vas.begin()) - 1;
    return uint64_t(int64_t(va) + deltas[idx]);
  }

  void deserialize_pool(PoolReader &pr) {
    size_t n = pr.meta.uvar();
    Slice vs = pr.next(P_VM_VA);
    Slice ds = pr.next(P_VM_DEL);
    BufReader vr(vs.d, vs.n), dr(ds.d, ds.n);
    vas.resize(n);
    deltas.resize(n);
    uint64_t prev_va = 0;
    int64_t prev_d = 0;
    for (size_t i = 0; i < n; ++i) {
      prev_va += vr.uvar();
      prev_d += dr.svar();
      vas[i] = prev_va;
      deltas[i] = prev_d;
    }
  }
};

struct InvVaMap {
  std::vector<uint64_t> new_vas;
  std::vector<int64_t> neg_deltas; // old_va = new_va + neg_delta

  static InvVaMap build(const VaMap &vm, uint64_t va_a, uint64_t a_len,
                        uint64_t va_b, uint64_t b_len) {
    struct Pt { uint64_t nv; int64_t nd; };
    std::vector<Pt> pts;
    uint64_t a_end = va_a + a_len, b_end = va_b + b_len;
    if (!vm.vas.empty()) {
      auto it = std::upper_bound(vm.vas.begin(), vm.vas.end(), va_a);
      size_t i = (it == vm.vas.begin()) ? 0 : size_t(it - vm.vas.begin()) - 1;
      for (; i < vm.vas.size(); ++i) {
        uint64_t ov = std::max(vm.vas[i], va_a);
        if (ov >= a_end) break;
        int64_t nv = int64_t(ov) + vm.deltas[i];
        if (nv >= int64_t(va_b) && uint64_t(nv) < b_end) {
          pts.push_back({uint64_t(nv), -vm.deltas[i]});
        }
      }
    }
    std::sort(pts.begin(), pts.end(), [](const Pt &a, const Pt &b) { return a.nv < b.nv; });
    InvVaMap iv;
    for (const auto &p : pts) {
      if (!iv.new_vas.empty() && p.nv == iv.new_vas.back()) continue;
      if (!iv.neg_deltas.empty() && p.nd == iv.neg_deltas.back()) continue;
      iv.new_vas.push_back(p.nv);
      iv.neg_deltas.push_back(p.nd);
    }
    return iv;
  }

  int64_t pred_old_ins(uint32_t new_ins, uint64_t va_a, uint64_t va_b) const {
    uint64_t nv = va_b + uint64_t(new_ins) * 4;
    if (new_vas.empty()) return int64_t(new_ins);
    auto it = std::upper_bound(new_vas.begin(), new_vas.end(), nv);
    if (it == new_vas.begin()) return int64_t(new_ins);
    size_t idx = size_t(it - new_vas.begin()) - 1;
    int64_t ov = int64_t(nv) + neg_deltas[idx];
    return (ov - int64_t(va_a)) / 4;
  }
};

static inline int64_t sext(uint64_t v, int bits) {
  uint64_t m = 1ULL << (bits - 1);
  return int64_t((v ^ m) - m);
}

// ---------------- Relative relocation decoder (.relr.dyn + .rela.dyn) ----------------
inline std::vector<uint64_t> decode_reloc_addrs(const uint8_t *d, const ElfInfo &ei) {
  std::vector<uint64_t> addrs;
  int ridx = ei.find(".relr.dyn");
  if (ridx >= 0) {
    const auto &s = ei.secs[ridx];
    uint64_t where = 0;
    for (uint64_t off = 0; off + 8 <= s.size; off += 8) {
      uint64_t e = rd64(d + s.offset + off);
      if ((e & 1) == 0) {
        where = e;
        addrs.push_back(where);
        where += 8;
      } else {
        uint64_t bm = e >> 1;
        while (bm) {
          unsigned b = __builtin_ctzll(bm);
          addrs.push_back(where + uint64_t(b) * 8);
          bm &= bm - 1;
        }
        where += 63 * 8;
      }
    }
  }
  int aidx = ei.find(".rela.dyn");
  if (aidx >= 0) {
    const auto &s = ei.secs[aidx];
    for (uint64_t off = 0; off + 24 <= s.size; off += 24) {
      uint64_t r_offset = rd64(d + s.offset + off);
      uint64_t r_info = rd64(d + s.offset + off + 8);
      if ((r_info & 0xffffffffULL) == 1027) { // R_AARCH64_RELATIVE
        addrs.push_back(r_offset);
      }
    }
  }
  std::sort(addrs.begin(), addrs.end());
  addrs.erase(std::unique(addrs.begin(), addrs.end()), addrs.end());
  return addrs;
}

inline std::vector<uint8_t> relocate_data_section(const uint8_t *src, size_t len, uint64_t va,
                                                  const std::vector<uint64_t> &relocs,
                                                  const VaMap &vm) {
  std::vector<uint8_t> out(src, src + len);
  auto it = std::lower_bound(relocs.begin(), relocs.end(), va);
  while (it != relocs.end() && *it + 8 <= va + len) {
    size_t off = size_t(*it - va);
    uint64_t val = rd64(out.data() + off);
    if (val != 0) wr64(out.data() + off, vm.map(val));
    ++it;
  }
  return out;
}

inline std::vector<uint8_t> predict_relr(const uint8_t *old_d, const ElfInfo &ea,
                                         const VaMap &vm) {
  int ridx = ea.find(".relr.dyn");
  if (ridx < 0) return {};
  const auto &s = ea.secs[ridx];
  std::vector<uint64_t> addrs;
  uint64_t where = 0;
  for (uint64_t off = 0; off + 8 <= s.size; off += 8) {
    uint64_t e = rd64(old_d + s.offset + off);
    if ((e & 1) == 0) {
      where = e;
      addrs.push_back(vm.map(where));
      where += 8;
    } else {
      uint64_t bm = e >> 1;
      while (bm) {
        unsigned b = __builtin_ctzll(bm);
        addrs.push_back(vm.map(where + uint64_t(b) * 8));
        bm &= bm - 1;
      }
      where += 63 * 8;
    }
  }
  std::sort(addrs.begin(), addrs.end());
  addrs.erase(std::unique(addrs.begin(), addrs.end()), addrs.end());

  std::vector<uint64_t> enc;
  size_t i = 0;
  while (i < addrs.size()) {
    uint64_t base = addrs[i++];
    enc.push_back(base);
    uint64_t cur = base + 8;
    while (i < addrs.size()) {
      uint64_t bm = 0;
      while (i < addrs.size() && addrs[i] >= cur && addrs[i] < cur + 63 * 8 &&
             ((addrs[i] - cur) & 7) == 0) {
        bm |= 1ULL << ((addrs[i] - cur) / 8);
        ++i;
      }
      if (bm == 0) break;
      enc.push_back((bm << 1) | 1ULL);
      cur += 63 * 8;
    }
  }
  std::vector<uint8_t> out(enc.size() * 8);
  for (size_t k = 0; k < enc.size(); ++k) wr64(out.data() + k * 8, enc[k]);
  return out;
}

inline std::vector<uint8_t> predict_rela(const uint8_t *src, size_t len, const VaMap &vm) {
  std::vector<uint8_t> out(src, src + len);
  for (size_t off = 0; off + 24 <= len; off += 24) {
    uint64_t r_off = rd64(src + off);
    uint64_t r_info = rd64(src + off + 8);
    uint64_t r_add = rd64(src + off + 16);
    wr64(out.data() + off, vm.map(r_off));
    if ((r_info & 0xffffffffULL) == 1027 && r_add != 0) {
      wr64(out.data() + off + 16, vm.map(r_add));
    }
  }
  return out;
}

// ---------------- .eh_frame normalization & .eh_frame_hdr synthesis ----------------
struct CieMeta {
  uint32_t pos = 0;
  uint8_t fde_enc = 0;
  uint8_t lsda_enc = 0;
  bool has_z = false;
};

static inline uint64_t read_uleb(const uint8_t *d, size_t len, size_t &p) {
  uint64_t v = 0;
  int sh = 0;
  while (p < len) {
    uint8_t b = d[p++];
    v |= uint64_t(b & 0x7f) << sh;
    if (!(b & 0x80)) break;
    sh += 7;
  }
  return v;
}
static inline void skip_leb(const uint8_t *d, size_t len, size_t &p) {
  while (p < len && (d[p++] & 0x80)) {}
}

inline bool parse_cie_meta(const uint8_t *d, size_t len, size_t pos, uint32_t rec_len, CieMeta &m) {
  m = {};
  m.pos = uint32_t(pos);
  size_t end = pos + 4 + rec_len;
  if (end > len || pos + 10 > end) return false;
  size_t p = pos + 9;
  std::string aug;
  while (p < end && d[p] != 0) aug.push_back(char(d[p++]));
  if (p >= end) return false;
  ++p; // skip NUL
  skip_leb(d, end, p); // code_align
  skip_leb(d, end, p); // data_align
  skip_leb(d, end, p); // ret_reg
  if (!aug.empty() && aug[0] == 'z') {
    m.has_z = true;
    uint64_t alen = read_uleb(d, end, p);
    size_t ap = p, aend = p + size_t(alen);
    if (aend > end) return false;
    for (size_t k = 1; k < aug.size() && ap < aend; ++k) {
      char c = aug[k];
      if (c == 'R') { m.fde_enc = d[ap++]; }
      else if (c == 'L') { m.lsda_enc = d[ap++]; }
      else if (c == 'P') {
        uint8_t pe = d[ap++];
        uint8_t fmt = pe & 0xf;
        if (fmt == 3 || fmt == 0xb) ap += 4;
        else if (fmt == 4 || fmt == 0xc || fmt == 0) ap += 8;
        else return false;
      } else if (c == 'S') {}
      else return false;
    }
  }
  return true;
}

// mode: 0 = normalize B (absolute values), 1 = normalize A + map through vm, 2 = denormalize B
inline bool transform_eh_frame(const uint8_t *src, size_t len, uint64_t eh_va,
                               const VaMap *vm, int mode, std::vector<uint8_t> &out) {
  out.assign(src, src + len);
  std::vector<CieMeta> cies;
  std::unordered_map<uint32_t, uint32_t> pos_to_idx;
  size_t pos = 0;
  while (pos + 4 <= len) {
    uint32_t rlen = rd32(src + pos);
    if (rlen == 0) break;
    if (rlen == 0xffffffffu || pos + 4 + rlen > len || rlen < 4) return false;
    uint32_t cid = rd32(src + pos + 4);
    if (cid == 0) {
      CieMeta cm;
      if (!parse_cie_meta(src, len, pos, rlen, cm)) return false;
      pos_to_idx[uint32_t(pos)] = uint32_t(cies.size());
      cies.push_back(cm);
    } else {
      uint32_t cidx = 0;
      if (mode == 2) {
        cidx = cid - 1;
        if (cidx >= cies.size()) return false;
        uint32_t cie_ptr = uint32_t(pos + 4) - cies[cidx].pos;
        wr32(out.data() + pos + 4, cie_ptr);
      } else {
        if (pos + 4 < cid) return false;
        uint32_t cpos = uint32_t(pos + 4) - cid;
        auto it = pos_to_idx.find(cpos);
        if (it == pos_to_idx.end()) return false;
        cidx = it->second;
        wr32(out.data() + pos + 4, cidx + 1);
      }
      const CieMeta &cm = cies[cidx];
      size_t p = pos + 8;
      if (cm.fde_enc == 0x1b && p + 8 <= pos + 4 + rlen) {
        uint64_t field_va = eh_va + p;
        if (mode == 0) {
          int32_t rel = int32_t(rd32(src + p));
          uint32_t ab = uint32_t(int64_t(field_va) + rel);
          wr32(out.data() + p, ab);
        } else if (mode == 1) {
          int32_t rel = int32_t(rd32(src + p));
          uint64_t ab = uint64_t(int64_t(field_va) + rel);
          wr32(out.data() + p, uint32_t(vm->map(ab)));
        } else {
          uint32_t ab = rd32(src + p);
          int32_t rel = int32_t(int64_t(ab) - int64_t(field_va));
          wr32(out.data() + p, uint32_t(rel));
        }
        p += 8; // pc_begin (4) + pc_range (4)
        if (cm.has_z && cm.lsda_enc != 0 && p < pos + 4 + rlen) {
          uint64_t alen = read_uleb(src, pos + 4 + rlen, p);
          if (cm.lsda_enc == 0x1b && alen >= 4 && p + 4 <= pos + 4 + rlen) {
            uint64_t lva = eh_va + p;
            if (mode == 0) {
              wr32(out.data() + p, uint32_t(int64_t(lva) + int32_t(rd32(src + p))));
            } else if (mode == 1) {
              uint64_t ab = uint64_t(int64_t(lva) + int32_t(rd32(src + p)));
              wr32(out.data() + p, uint32_t(vm->map(ab)));
            } else {
              wr32(out.data() + p, uint32_t(int32_t(int64_t(rd32(src + p)) - int64_t(lva))));
            }
          } else if (cm.lsda_enc == 0x1c && alen >= 8 && p + 8 <= pos + 4 + rlen) {
            uint64_t lva = eh_va + p;
            if (mode == 0) {
              wr64(out.data() + p, uint64_t(int64_t(lva) + int64_t(rd64(src + p))));
            } else if (mode == 1) {
              uint64_t ab = uint64_t(int64_t(lva) + int64_t(rd64(src + p)));
              wr64(out.data() + p, vm->map(ab));
            } else {
              wr64(out.data() + p, uint64_t(int64_t(rd64(src + p)) - int64_t(lva)));
            }
          }
        }
      }
    }
    pos += 4 + rlen;
  }
  return true;
}

inline std::vector<uint8_t> build_eh_frame_hdr(const uint8_t *eh, size_t eh_len,
                                               uint64_t eh_va, uint64_t hdr_va) {
  std::vector<CieMeta> cies;
  std::unordered_map<uint32_t, uint32_t> pos_to_idx;
  std::vector<std::pair<int32_t, int32_t>> tbl;
  size_t pos = 0;
  while (pos + 4 <= eh_len) {
    uint32_t rlen = rd32(eh + pos);
    if (rlen == 0) break;
    if (rlen == 0xffffffffu || pos + 4 + rlen > eh_len || rlen < 4) return {};
    uint32_t cid = rd32(eh + pos + 4);
    if (cid == 0) {
      CieMeta cm;
      if (!parse_cie_meta(eh, eh_len, pos, rlen, cm)) return {};
      pos_to_idx[uint32_t(pos)] = uint32_t(cies.size());
      cies.push_back(cm);
    } else {
      uint32_t cpos = uint32_t(pos + 4) - cid;
      auto it = pos_to_idx.find(cpos);
      if (it == pos_to_idx.end()) return {};
      const CieMeta &cm = cies[it->second];
      if (cm.fde_enc != 0x1b || pos + 12 > eh_len) return {};
      int32_t rel = int32_t(rd32(eh + pos + 8));
      int64_t pc = int64_t(eh_va + pos + 8) + rel;
      int32_t pc_rel = int32_t(pc - int64_t(hdr_va));
      int32_t fde_rel = int32_t(int64_t(eh_va + pos) - int64_t(hdr_va));
      tbl.push_back({pc_rel, fde_rel});
    }
    pos += 4 + rlen;
  }
  std::sort(tbl.begin(), tbl.end());
  std::vector<uint8_t> out(12 + tbl.size() * 8);
  out[0] = 1;
  out[1] = 0x1b;
  out[2] = 0x03;
  out[3] = 0x3b;
  wr32(out.data() + 4, uint32_t(int32_t(int64_t(eh_va) - int64_t(hdr_va + 4))));
  wr32(out.data() + 8, uint32_t(tbl.size()));
  for (size_t i = 0; i < tbl.size(); ++i) {
    wr32(out.data() + 12 + i * 8, uint32_t(tbl[i].first));
    wr32(out.data() + 12 + i * 8 + 4, uint32_t(tbl[i].second));
  }
  return out;
}

// ---------------- Strtab copy-map & Symtab predictor ----------------
struct OffsetMap {
  std::vector<uint32_t> old_offs;
  std::vector<int32_t> deltas;
  uint32_t map(uint32_t off) const {
    if (old_offs.empty()) return off;
    auto it = std::upper_bound(old_offs.begin(), old_offs.end(), off);
    if (it == old_offs.begin()) return off;
    size_t idx = size_t(it - old_offs.begin()) - 1;
    int64_t r = int64_t(off) + deltas[idx];
    return r >= 0 ? uint32_t(r) : off;
  }
};

inline OffsetMap build_offset_map_from_bsdiff(Slice cadd, Slice cext, Slice cseek, size_t out_len) {
  struct Span { uint32_t o; int32_t d; uint32_t len; };
  std::vector<Span> spans;
  BufReader ra(cadd.d, cadd.n), re(cext.d, cext.n), rk(cseek.d, cseek.n);
  size_t opos = 0, npos = 0;
  while (npos < out_len) {
    size_t add_len = ra.uvar();
    size_t ext_len = re.uvar();
    int64_t seek = rk.svar();
    if (add_len >= 4) {
      spans.push_back({uint32_t(opos), int32_t(int64_t(npos) - int64_t(opos)), uint32_t(add_len)});
    }
    npos += add_len + ext_len;
    opos = size_t(int64_t(opos + add_len) + seek);
  }
  std::sort(spans.begin(), spans.end(), [](const Span &a, const Span &b) {
    return a.o < b.o || (a.o == b.o && a.len > b.len);
  });
  OffsetMap om;
  for (const auto &sp : spans) {
    if (!om.old_offs.empty() && sp.o == om.old_offs.back()) continue;
    if (!om.deltas.empty() && sp.d == om.deltas.back()) continue;
    om.old_offs.push_back(sp.o);
    om.deltas.push_back(sp.d);
  }
  return om;
}

// ---------------- V5 ARM64 span relocation & sparse semantic residuals ----------------
struct TextSpan {
  uint32_t old_ins = 0;
  uint32_t new_ins = 0;
  uint32_t len_ins = 0;
};

static inline int64_t get_imm21(uint32_t w) {
  return sext((uint64_t((w >> 5) & 0x7ffffu) << 2) | ((w >> 29) & 3u), 21);
}
static inline uint32_t set_imm21(uint32_t w, int64_t v) {
  uint32_t u = uint32_t(v) & 0x1fffffu;
  return (w & 0x9f00001fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7ffffu) << 5);
}

inline std::vector<TextSpan> parse_text_ctrl_v7(Slice c_copy, Slice c_ext,
                                                Slice c_smode, Slice c_seek,
                                                uint32_t n_ins_b, uint64_t va_a, uint64_t va_b,
                                                const InvVaMap &ivm) {
  BufReader rc(c_copy.d, c_copy.n), re(c_ext.d, c_ext.n), rs(c_seek.d, c_seek.n);
  std::vector<TextSpan> spans;
  int64_t opos = 0;
  uint32_t npos = 0;
  size_t mi = 0;
  while (npos < n_ins_b) {
    uint32_t clen = uint32_t(rc.uvar());
    uint32_t elen = uint32_t(re.uvar());
    if (clen > 0) {
      spans.push_back({uint32_t(opos), npos, clen});
    }
    npos += clen + elen;
    opos += int64_t(clen);
    if (npos < n_ins_b) {
      uint8_t mode = c_smode.d[mi++];
      int64_t pred = ivm.pred_old_ins(npos, va_a, va_b);
      if (mode == 0) {
      } else if (mode == 1) {
        opos = pred;
      } else if (mode == 2) {
        opos += rs.svar();
      } else {
        opos = pred + rs.svar();
      }
    }
  }
  return spans;
}

inline void relocate_text_spans(const uint8_t *old_d, size_t old_len,
                                uint64_t va_a, uint64_t va_b,
                                const std::vector<TextSpan> &spans,
                                const VaMap &vm, uint8_t *out) {
  size_t old_n = old_len / 4;
  struct AdrpState {
    bool valid = false, resolved = false;
    uint32_t out_ins = 0;
    uint32_t orig_w = 0;
    uint64_t old_page = 0, new_pc = 0;
  };
  AdrpState reg[32];

  auto encode_adrp = [&](uint32_t out_ins, uint32_t orig_w, uint64_t new_pc, uint64_t tgt_b) {
    int64_t pdiff = (int64_t(tgt_b & ~0xFFFULL) - int64_t(new_pc & ~0xFFFULL)) >> 12;
    if (pdiff >= -(1LL << 20) && pdiff < (1LL << 20)) {
      wr32(out + size_t(out_ins) * 4, set_imm21(orig_w, pdiff));
    }
  };

  for (size_t si = 0; si < spans.size(); ++si) {
    const auto &sp = spans[si];
    size_t lo_s = (si > 32) ? (si - 32) : 0;
    size_t hi_s = std::min(spans.size(), si + 33);

    auto map_local_or_vm = [&](uint64_t tgt_a) -> uint64_t {
      if (tgt_a >= va_a && ((tgt_a - va_a) & 3) == 0) {
        uint64_t ti = (tgt_a - va_a) / 4;
        // Fast check: same span
        if (ti >= sp.old_ins && ti < sp.old_ins + sp.len_ins) {
          return va_b + (uint64_t(sp.new_ins) + (ti - sp.old_ins)) * 4;
        }
        // Check neighboring spans (intra-function jump across an edit)
        for (size_t j = lo_s; j < hi_s; ++j) {
          const auto &sj = spans[j];
          if (ti >= sj.old_ins && ti < sj.old_ins + sj.len_ins) {
            int64_t new_dist = int64_t(sj.new_ins) - int64_t(sp.new_ins);
            if (new_dist > -32768 && new_dist < 32768) {
              return va_b + (uint64_t(sj.new_ins) + (ti - sj.old_ins)) * 4;
            }
          }
        }
      }
      return vm.map(tgt_a);
    };

    for (int r = 0; r < 31; ++r) reg[r].valid = false;
    for (uint32_t k = 0; k < sp.len_ins; ++k) {
      uint32_t oi = sp.old_ins + k;
      uint32_t ni = sp.new_ins + k;
      uint32_t w = (oi < old_n) ? rd32(old_d + size_t(oi) * 4) : 0;
      wr32(out + size_t(ni) * 4, w);

      uint64_t pc_a = va_a + uint64_t(oi) * 4;
      uint64_t pc_b = va_b + uint64_t(ni) * 4;

      // B / BL
      if ((w & 0x7c000000u) == 0x14000000u) {
        int64_t imm = sext(w & 0x03ffffffu, 26);
        uint64_t tgt_a = uint64_t(int64_t(pc_a) + imm * 4);
        uint64_t tgt_b = (w & 0x80000000u) ? vm.map(tgt_a) : map_local_or_vm(tgt_a);
        int64_t nimm = (int64_t(tgt_b) - int64_t(pc_b)) >> 2;
        if (nimm >= -(1LL << 25) && nimm < (1LL << 25))
          wr32(out + size_t(ni) * 4, (w & 0xfc000000u) | (uint32_t(nimm) & 0x03ffffffu));
        if (w & 0x80000000u) {
          for (int r = 0; r <= 18; ++r) reg[r].valid = false;
          reg[30].valid = false;
        } else {
          for (int r = 0; r < 31; ++r) reg[r].valid = false;
        }
        continue;
      }
      // ADRP
      if ((w & 0x9f000000u) == 0x90000000u) {
        uint32_t rd = w & 31u;
        uint64_t page_a = uint64_t(int64_t(pc_a & ~0xFFFULL) + (get_imm21(w) << 12));
        if (rd < 31) reg[rd] = {true, false, ni, w, page_a, pc_b};
        encode_adrp(ni, w, pc_b, vm.map(page_a));
        continue;
      }
      // ADR
      if ((w & 0x9f000000u) == 0x10000000u) {
        uint32_t rd = w & 31u;
        uint64_t tgt_b = map_local_or_vm(uint64_t(int64_t(pc_a) + get_imm21(w)));
        int64_t nd = int64_t(tgt_b) - int64_t(pc_b);
        if (nd >= -(1LL << 20) && nd < (1LL << 20))
          wr32(out + size_t(ni) * 4, set_imm21(w, nd));
        if (rd < 31) reg[rd].valid = false;
        continue;
      }
      // ADD Xd, Xn, #imm12 (shift=0)
      if ((w & 0xffc00000u) == 0x91000000u) {
        uint32_t rn = (w >> 5) & 31u, rd = w & 31u;
        if (rn < 31 && reg[rn].valid) {
          uint64_t tgt_b = vm.map(reg[rn].old_page + ((w >> 10) & 0xfffu));
          if (!reg[rn].resolved) {
            encode_adrp(reg[rn].out_ins, reg[rn].orig_w, reg[rn].new_pc, tgt_b);
            reg[rn].resolved = true;
          }
          wr32(out + size_t(ni) * 4, (w & ~0x3ffc00u) | (uint32_t(tgt_b & 0xfffu) << 10));
        }
        if (rd < 31) reg[rd].valid = false;
        continue;
      }
      // Unsigned offset LDR/STR
      if ((w & 0x3b000000u) == 0x39000000u) {
        uint32_t rn = (w >> 5) & 31u, rt = w & 31u;
        uint32_t is_fp = (w >> 26) & 1u, sz = (w >> 30) & 3u, opc = (w >> 22) & 3u;
        uint32_t scale = (is_fp && sz == 0 && (opc & 2u)) ? 4u : sz;
        if (rn < 31 && reg[rn].valid) {
          uint64_t tgt_b = vm.map(reg[rn].old_page + (uint64_t((w >> 10) & 0xfffu) << scale));
          if ((tgt_b & ((1ULL << scale) - 1)) == 0) {
            if (!reg[rn].resolved) {
              encode_adrp(reg[rn].out_ins, reg[rn].orig_w, reg[rn].new_pc, tgt_b);
              reg[rn].resolved = true;
            }
            wr32(out + size_t(ni) * 4, (w & ~0x3ffc00u) | (uint32_t((tgt_b & 0xfffu) >> scale) << 10));
          }
        }
        if (!is_fp && opc != 0 && !(sz == 3 && opc == 2) && rt < 31) reg[rt].valid = false;
        continue;
      }
      // B.cond / CBZ / CBNZ / LDR literal (imm19)
      if ((w & 0xff000010u) == 0x54000000u || (w & 0x7e000000u) == 0x34000000u ||
          (w & 0x3b000000u) == 0x18000000u) {
        int64_t imm = sext((w >> 5) & 0x7ffffu, 19);
        uint64_t tgt_b = map_local_or_vm(uint64_t(int64_t(pc_a) + imm * 4));
        int64_t nimm = (int64_t(tgt_b) - int64_t(pc_b)) >> 2;
        if (nimm >= -(1LL << 18) && nimm < (1LL << 18))
          wr32(out + size_t(ni) * 4, (w & ~0x00ffffe0u) | ((uint32_t(nimm) & 0x7ffffu) << 5));
        if ((w & 0x3b000000u) == 0x18000000u && !((w >> 26) & 1u) && ((w >> 30) & 3u) != 3u) {
          uint32_t rt = w & 31u;
          if (rt < 31) reg[rt].valid = false;
        }
        continue;
      }
      // TBZ / TBNZ (imm14)
      if ((w & 0x7e000000u) == 0x36000000u) {
        int64_t imm = sext((w >> 5) & 0x3fffu, 14);
        uint64_t tgt_b = map_local_or_vm(uint64_t(int64_t(pc_a) + imm * 4));
        int64_t nimm = (int64_t(tgt_b) - int64_t(pc_b)) >> 2;
        if (nimm >= -(1LL << 13) && nimm < (1LL << 13))
          wr32(out + size_t(ni) * 4, (w & ~0x0007ffe0u) | ((uint32_t(nimm) & 0x3fffu) << 5));
        continue;
      }
      // BR / BLR / RET
      if ((w & 0xfe1ffc1fu) == 0xd61f0000u) {
        if (((w >> 21) & 3u) == 1) {
          for (int r = 0; r <= 18; ++r) reg[r].valid = false;
          reg[30].valid = false;
        } else {
          for (int r = 0; r < 31; ++r) reg[r].valid = false;
        }
        continue;
      }
      // Clobber tracking
      uint32_t op0 = (w >> 25) & 0xfu;
      if ((op0 & 0xeu) == 0x8u || (op0 & 0x7u) == 0x5u) {
        uint32_t rd = w & 31u;
        if (rd < 31) reg[rd].valid = false;
      } else if ((op0 & 0x5u) == 0x4u && !((w >> 26) & 1u)) {
        if ((w & 0x3a400000u) == 0x28400000u) {
          uint32_t rt = w & 31u, rt2 = (w >> 10) & 31u;
          if (rt < 31) reg[rt].valid = false;
          if (rt2 < 31) reg[rt2].valid = false;
        } else if (((w >> 22) & 3u) != 0) {
          uint32_t rt = w & 31u;
          if (rt < 31) reg[rt].valid = false;
        }
      }
    }
  }
}

static inline uint32_t transform_extra_insn(uint32_t w, uint64_t pc_b, bool encode) {
  if ((w & 0xfc000000u) == 0x94000000u) { // BL
    uint32_t imm = w & 0x03ffffffu;
    uint32_t pc_w = uint32_t(pc_b >> 2);
    uint32_t nimm = encode ? ((imm + pc_w) & 0x03ffffffu) : ((imm - pc_w) & 0x03ffffffu);
    return (w & 0xfc000000u) | nimm;
  }
  if ((w & 0x9f000000u) == 0x90000000u) { // ADRP
    int64_t imm = get_imm21(w);
    int64_t pc_p = int64_t(pc_b >> 12);
    int64_t nimm = encode ? (imm + pc_p) : (imm - pc_p);
    return set_imm21(w, nimm);
  }
  return w;
}

inline void fill_text_extra_decode(uint8_t *out, size_t b_len,
                                   const std::vector<TextSpan> &spans,
                                   uint64_t va_b, Slice extra_bytes) {
  size_t ep = 0;
  uint32_t cur_ins = 0;
  uint32_t n_ins_b = uint32_t(b_len / 4);
  auto emit_gap = [&](uint32_t from, uint32_t to) {
    for (uint32_t ins = from; ins < to; ++ins) {
      uint32_t w = rd32(extra_bytes.d + ep);
      ep += 4;
      wr32(out + size_t(ins) * 4, transform_extra_insn(w, va_b + uint64_t(ins) * 4, false));
    }
  };
  for (const auto &sp : spans) {
    if (sp.new_ins > cur_ins) emit_gap(cur_ins, sp.new_ins);
    cur_ins = sp.new_ins + sp.len_ins;
  }
  if (cur_ins < n_ins_b) emit_gap(cur_ins, n_ins_b);
  if (b_len & 3) std::memcpy(out + (b_len & ~size_t(3)), extra_bytes.d + ep, b_len & 3);
}

inline std::string norm_sym_name(std::string_view s) {
  size_t lp = s.find(".llvm.");
  if (lp != std::string_view::npos) s = s.substr(0, lp);
  if (s.size() < 6 || s[0] != '_' || s[1] != 'R') return std::string(s);
  std::string out;
  out.reserve(s.size());
  size_t i = 0;
  while (i < s.size()) {
    if (i + 6 < s.size() && s[i] == 'C' && s[i + 1] == 's') {
      size_t j = i + 2;
      while (j < s.size() && j - (i + 2) < 16 &&
             ((s[j] >= '0' && s[j] <= '9') || (s[j] >= 'a' && s[j] <= 'z') ||
              (s[j] >= 'A' && s[j] <= 'Z'))) {
        ++j;
      }
      if (j - (i + 2) >= 4 && j < s.size() && s[j] == '_') {
        out += "Cs_";
        i = j + 1;
        continue;
      }
    }
    out.push_back(s[i++]);
  }
  return out;
}

inline std::vector<uint8_t> predict_symtab(const uint8_t *src, size_t len,
                                           const uint8_t *str_a, size_t str_a_len,
                                           const uint8_t *str_b, size_t str_b_len,
                                           const VaMap &vm, const OffsetMap &strmap,
                                           const std::vector<uint16_t> &shndx_map) {
  std::unordered_map<std::string_view, uint32_t> b_full, b_suf;
  std::unordered_map<std::string, uint32_t> b_norm;
  if (str_b && str_b_len > 1) {
    b_full.reserve(str_b_len / 48 + 1024);
    b_norm.reserve(32768);
    size_t p = 1;
    while (p < str_b_len) {
      const uint8_t *nul = static_cast<const uint8_t *>(std::memchr(str_b + p, 0, str_b_len - p));
      if (!nul) break;
      size_t slen = size_t(nul - (str_b + p));
      if (slen > 0) {
        std::string_view sv(reinterpret_cast<const char *>(str_b + p), slen);
        b_full.emplace(sv, uint32_t(p));
        bool need_norm = (sv.find(".llvm.") != std::string_view::npos) ||
                         (slen >= 6 && sv[0] == '_' && sv[1] == 'R');
        if (need_norm) {
          std::string ns = norm_sym_name(sv);
          auto it = b_norm.find(ns);
          if (it == b_norm.end()) b_norm.emplace(std::move(ns), uint32_t(p));
          else it->second = UINT32_MAX;
        }
        if (slen >= 2) {
          size_t dpos = sv.rfind('$');
          if (dpos != std::string_view::npos && slen - dpos <= 6) {
            b_suf.emplace(sv.substr(dpos), uint32_t(p + dpos));
          }
        }
      }
      p += slen + 1;
    }
  }

  std::vector<uint8_t> out(src, src + len);
  for (size_t off = 0; off + 24 <= len; off += 24) {
    uint32_t st_name = rd32(src + off);
    uint16_t st_shndx = rd16(src + off + 6);
    uint64_t st_value = rd64(src + off + 8);
    if (st_name != 0) {
      uint32_t pred_name = UINT32_MAX;
      if (str_a && st_name < str_a_len) {
        const char *cs = reinterpret_cast<const char *>(str_a + st_name);
        size_t slen = strnlen(cs, str_a_len - st_name);
        std::string_view sv(cs, slen);
        auto it = b_full.find(sv);
        if (it != b_full.end()) {
          pred_name = it->second;
        } else {
          if (sv.size() >= 2 && sv[0] == '$') {
            auto sit = b_suf.find(sv);
            if (sit != b_suf.end()) pred_name = sit->second;
          }
          if (pred_name == UINT32_MAX) {
            bool need_norm = (sv.find(".llvm.") != std::string_view::npos) ||
                             (slen >= 6 && sv[0] == '_' && sv[1] == 'R');
            if (need_norm) {
              auto lit = b_norm.find(norm_sym_name(sv));
              if (lit != b_norm.end() && lit->second != UINT32_MAX) pred_name = lit->second;
            }
          }
        }
      }
      if (pred_name == UINT32_MAX) pred_name = strmap.map(st_name);
      wr32(out.data() + off, pred_name);
    }
    if (st_shndx < shndx_map.size()) wr16(out.data() + off + 6, shndx_map[st_shndx]);
    if (st_value != 0 && st_shndx != 0 && st_shndx < 0xff00) {
      wr64(out.data() + off + 8, vm.map(st_value));
    }
  }
  return out;
}

// ---------------- ZIP / omni.ja parser ----------------
struct ZipEntry {
  std::string name;
  uint32_t cd_pos = 0;
  uint32_t cd_len = 0;
  uint32_t lhoff = 0;
  uint32_t lh_len = 0; // 30 + lf_fnlen + lf_exlen
  uint32_t csz = 0;
  uint32_t crc = 0;
  uint16_t method = 0;
};

struct ZipParsed {
  bool valid = false;
  bool preloaded = false; // Mozilla omni.ja (CD at offset 4)
  uint32_t preload_val = 0;
  uint32_t eocd_pos = 0;
  uint32_t cdoff = 0;
  uint32_t cdsz = 0;
  uint32_t inner_eocd_len = 0;
  std::vector<ZipEntry> entries; // in CD order
};

inline ZipParsed parse_zip(const uint8_t *d, size_t len) {
  ZipParsed z;
  if (len < 22) return z;
  // Find EOCD near end
  size_t search_start = (len > 65560) ? (len - 65560) : 0;
  size_t eocd = SIZE_MAX;
  for (size_t i = len - 22; ; --i) {
    if (d[i] == 'P' && d[i + 1] == 'K' && d[i + 2] == 5 && d[i + 3] == 6) {
      uint16_t clen = rd16(d + i + 20);
      if (i + 22 + clen == len) { eocd = i; break; }
    }
    if (i == search_start) break;
  }
  if (eocd == SIZE_MAX) return z;
  uint16_t n_ent = rd16(d + eocd + 10);
  uint32_t cdsz = rd32(d + eocd + 12);
  uint32_t cdoff = rd32(d + eocd + 16);
  if (uint64_t(cdoff) + cdsz > len) return z;

  z.eocd_pos = uint32_t(eocd);
  z.cdoff = cdoff;
  z.cdsz = cdsz;
  z.preloaded = (cdoff == 4);
  if (z.preloaded) z.preload_val = rd32(d);

  size_t pos = cdoff;
  z.entries.reserve(n_ent);
  for (uint16_t i = 0; i < n_ent; ++i) {
    if (pos + 46 > len || rd32(d + pos) != 0x02014b50u) return z;
    ZipEntry e;
    e.cd_pos = uint32_t(pos);
    e.method = rd16(d + pos + 10);
    e.crc = rd32(d + pos + 16);
    e.csz = rd32(d + pos + 20);
    uint16_t fnlen = rd16(d + pos + 28);
    uint16_t exlen = rd16(d + pos + 30);
    uint16_t cmlen = rd16(d + pos + 32);
    e.lhoff = rd32(d + pos + 42);
    e.cd_len = 46u + fnlen + exlen + cmlen;
    if (pos + e.cd_len > len) return z;
    e.name.assign(reinterpret_cast<const char *>(d + pos + 46), fnlen);
    pos += e.cd_len;
    if (uint64_t(e.lhoff) + 30 > len || rd32(d + e.lhoff) != 0x04034b50u) return z;
    uint16_t lf_fn = rd16(d + e.lhoff + 26);
    uint16_t lf_ex = rd16(d + e.lhoff + 28);
    e.lh_len = 30u + lf_fn + lf_ex;
    if (uint64_t(e.lhoff) + e.lh_len + e.csz > len) return z;
    z.entries.push_back(std::move(e));
  }
  if (pos != cdoff + cdsz) return z;

  // Verify contiguous local headers in CD order with zero inter-entry gaps
  if (z.entries.empty()) return z;
  uint32_t expected_start = z.preloaded ? z.entries[0].lhoff : 0;
  if (z.preloaded) {
    if (expected_start < cdoff + cdsz) return z;
    z.inner_eocd_len = expected_start - (cdoff + cdsz);
  }
  uint32_t cur = expected_start;
  for (const auto &e : z.entries) {
    if (e.lhoff != cur) return z;
    cur += e.lh_len + e.csz;
  }
  if (z.preloaded) {
    if (cur != eocd) return z;
  } else {
    if (cur != cdoff) return z;
  }
  z.valid = true;
  return z;
}
