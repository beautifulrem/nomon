#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <type_traits>
#include <vector>

struct RangeDec {
  static constexpr bool is_enc = false;
  uint32_t x1 = 0, x2 = 0xffffffffu, x = 0;
  const uint8_t *in = nullptr;
  size_t len = 0, pos = 0;

  void init(const uint8_t *d, size_t l) {
    in = d;
    len = l;
    pos = 0;
    x1 = 0;
    x2 = 0xffffffffu;
    x = 0;
    for (int i = 0; i < 4; ++i) x = (x << 8) | next_b();
  }

  inline uint8_t next_b() { return (pos < len) ? in[pos++] : 0; }

  inline int code_bit(int, uint32_t p) {
    if (p < 1) p = 1;
    if (p > 65535) p = 65535;
    uint32_t xmid = x1 + uint32_t((uint64_t(x2 - x1) * p) >> 16);
    int y = (x <= xmid) ? 1 : 0;
    if (y) x2 = xmid;
    else x1 = xmid + 1;
    while (((x1 ^ x2) & 0xff000000u) == 0) {
      x1 <<= 8;
      x2 = (x2 << 8) | 0xffu;
      x = (x << 8) | next_b();
    }
    return y;
  }
};

struct LogitLut16 {
  int16_t str[65536];
  uint16_t sq[8193]; // maps [-4096..+4096] -> [1..65535]
  LogitLut16() {
    for (int i = 0; i < 65536; ++i) {
      double p = (i < 1 ? 1 : (i > 65535 ? 65535 : i)) / 65536.0;
      double s = std::log(p / (1.0 - p)) * 256.0;
      if (s < -4095) s = -4095;
      if (s > 4095) s = 4095;
      str[i] = int16_t(std::lround(s));
    }
    for (int i = 0; i <= 8192; ++i) {
      double d = (i - 4096) / 256.0;
      int v = int(std::lround(65536.0 / (1.0 + std::exp(-d))));
      if (v < 1) v = 1;
      if (v > 65535) v = 65535;
      sq[i] = uint16_t(v);
    }
  }
  inline int stretch(uint32_t p) const { return str[p & 65535u]; }
  inline uint32_t squash(int d) const {
    if (d < -4096) return 1;
    if (d > 4096) return 65535;
    return sq[d + 4096];
  }
};

inline const LogitLut16 &logit_lut16() {
  static const LogitLut16 lut;
  return lut;
}

struct BitProb16 {
  uint16_t p = 32768;
  uint16_t n = 0;
  inline void update(int y, int max_rate = 8) {
    int rate = (n < 4) ? 2 : (n < 16 ? 3 : (n < 64 ? 4 : (n < 256 ? 5 : (n < 1024 ? 6 : (n < 4096 ? 7 : max_rate)))));
    if (n < 65535) n++;
    if (y) p = uint16_t(p + ((65536u - p) >> rate));
    else p = uint16_t(p - (p >> rate));
    if (p < 1) p = 1;
    if (p > 65535) p = 65535;
  }
};

template <int N> struct Mixer16 {
  int32_t w[N];
  Mixer16() {
    for (int i = 0; i < N; ++i) w[i] = 4096 / N;
  }
  inline uint32_t predict(const int s[N]) const {
    int64_t sum = 0;
    for (int i = 0; i < N; ++i) sum += int64_t(w[i]) * s[i];
    return logit_lut16().squash(int(sum >> 12));
  }
  inline void update(int y, uint32_t p, const int s[N]) {
    int err = (y << 16) - int(p);
    for (int i = 0; i < N; ++i) {
      w[i] += int32_t((int64_t(err) * s[i]) >> 20);
      if (w[i] < -16384) w[i] = -16384;
      if (w[i] > 16384) w[i] = 16384;
    }
  }
};

// ARM64 instruction class (0..15)
static inline int arm64_insn_class(uint32_t w) {
  if ((w & 0xfc000000u) == 0x94000000u) return 0; // BL
  if ((w & 0xfc000000u) == 0x14000000u) return 1; // B
  if ((w & 0x9f000000u) == 0x90000000u) return 2; // ADRP
  if ((w & 0x9f000000u) == 0x10000000u) return 3; // ADR
  if ((w & 0xffc00000u) == 0x91000000u) return 4; // ADD imm12
  if ((w & 0x3b000000u) == 0x39000000u) return 5; // LDR/STR uimm12
  if ((w & 0xff000010u) == 0x54000000u) return 6; // B.cond
  if ((w & 0x7e000000u) == 0x34000000u) return 7; // CBZ/CBNZ
  if ((w & 0x7e000000u) == 0x36000000u) return 8; // TBZ/TBNZ
  if ((w & 0x3b000000u) == 0x18000000u) return 9; // LDR literal
  if ((w & 0x1f800000u) == 0x12800000u) return 10; // MOVZ/MOVK/MOVN
  if ((w & 0x1fc00000u) == 0x11000000u) return 11; // ADD/SUB/CMP imm12
  if ((w & 0x3a000000u) == 0x28000000u) return 12; // STP/LDP
  if ((w & 0x0a000000u) == 0x08000000u) return 13; // other LD/ST
  if ((w & 0x0e000000u) == 0x0a000000u) return 14; // DP reg
  return 15;
}

// 16-bit Context-Mixing coder for (.text is_diff + tag) conditioned on ARM64 instruction & ADRP tracking
struct TextMaskTagCM {
  BitProb16 m_ic_dist[16][10][3];      // (ic, dist_bkt, span_ctx: 0=long, 1=short<24, 2=boundary)
  BitProb16 m_ic_prev[16][4][6][4];    // (ic, dist<=2?dist:3, prev_tag, prev_ic&3)
  BitProb16 m_hist_ic[32][16];         // (diff_hist5, ic)
  BitProb16 m_adrp_link[16][4];        // (ic, adrp_state: 0=none, 1=live_ok, 2=live_missed, 3=sp_rel)
  BitProb16 m_pair_ic[16][16][2];      // (ic, prev_ic, dist==0)
  Mixer16<5> mix[16][4];               // (ic, dist<=2?dist:3)

  BitProb16 p_tag[192][5];

  uint32_t dist = 1000;
  int prev_tag = 0;
  int prev_ic = 15;
  int diff_hist = 0;
  uint8_t adrp_reg[32] = {}; // 0=none, 1=live_ok, 2=live_missed

  uint64_t bytes_isdiff = 0, bytes_tag = 0;

  void reset_span() {
    std::fill(std::begin(adrp_reg), std::end(adrp_reg), 0);
  }

  static inline int dist_bucket(uint32_t d) {
    if (d == 0) return 0;
    if (d == 1) return 1;
    if (d == 2) return 2;
    if (d <= 4) return 3;
    if (d <= 8) return 4;
    if (d <= 16) return 5;
    if (d <= 40) return 6;
    if (d <= 120) return 7;
    if (d <= 400) return 8;
    return 9;
  }

  // Returns -1 if exact match (no diff), else tag in 0..5
  template <class Coder>
  int step(Coder &c, uint32_t wp, int enc_tag, int span_ctx) {
    size_t sz0 = 0;
    if constexpr (Coder::is_enc) sz0 = c.out.size();

    int ic = arm64_insn_class(wp);
    int db = dist_bucket(dist);
    int db4 = (dist <= 2) ? int(dist) : 3;

    int alink = 0;
    if (ic == 4 || ic == 5) {
      uint32_t rn = (wp >> 5) & 31u;
      if (rn == 31) alink = 3;
      else alink = adrp_reg[rn];
    }

    BitProb16 &b0 = m_ic_dist[ic][db][span_ctx];
    BitProb16 &b1 = m_ic_prev[ic][db4][prev_tag][prev_ic & 3];
    BitProb16 &b2 = m_hist_ic[diff_hist & 31][ic];
    BitProb16 &b3 = m_adrp_link[ic][alink];
    BitProb16 &b4 = m_pair_ic[ic][prev_ic][dist == 0 ? 1 : 0];

    const auto &lut = logit_lut16();
    int s[5] = {lut.stretch(b0.p), lut.stretch(b1.p), lut.stretch(b2.p),
                lut.stretch(b3.p), lut.stretch(b4.p)};
    Mixer16<5> &mx = mix[ic][db4];
    uint32_t pmix = mx.predict(s);

    int is_diff = c.code_bit(enc_tag >= 0 ? 1 : 0, pmix);
    b0.update(is_diff, 9);
    b1.update(is_diff, 7);
    b2.update(is_diff, 7);
    b3.update(is_diff, 8);
    b4.update(is_diff, 8);
    mx.update(is_diff, pmix, s);

    if constexpr (Coder::is_enc) bytes_isdiff += c.out.size() - sz0;

    // Update ADRP register tracking from wp + is_diff
    if (ic == 2) {
      uint32_t rd = wp & 31u;
      if (rd < 31) adrp_reg[rd] = is_diff ? 2 : 1;
    } else if (ic == 0) {
      for (int r = 0; r <= 18; ++r) adrp_reg[r] = 0;
      adrp_reg[30] = 0;
    } else if (ic == 1 || (wp & 0xfe1ffc1fu) == 0xd61f0000u) {
      reset_span();
    } else if (ic == 3 || ic == 4 || ic == 10 || ic == 11 || ic == 14) {
      uint32_t rd = wp & 31u;
      if (rd < 31) adrp_reg[rd] = 0;
    } else if (ic == 5 && !((wp >> 26) & 1u) && ((wp >> 22) & 3u) != 0) {
      uint32_t rt = wp & 31u;
      if (rt < 31) adrp_reg[rt] = 0;
    }

    diff_hist = ((diff_hist << 1) | is_diff) & 31;
    if (!is_diff) {
      if (dist < 1000000) dist++;
      prev_ic = ic;
      return -1;
    }

    size_t sz1 = 0;
    if constexpr (Coder::is_enc) sz1 = c.out.size();

    int tctx = (ic * 6 + prev_tag) * 2 + (dist == 0 ? 1 : 0);
    static constexpr int t_order[5] = {3, 1, 5, 2, 4};
    int tag = 0;
    for (int k = 0; k < 5; ++k) {
      int hit = c.code_bit(enc_tag == t_order[k] ? 1 : 0, p_tag[tctx][k].p);
      p_tag[tctx][k].update(hit, 6);
      if (hit) { tag = t_order[k]; break; }
    }
    if constexpr (Coder::is_enc) bytes_tag += c.out.size() - sz1;

    dist = 0;
    prev_tag = tag;
    prev_ic = ic;
    return tag;
  }
};

// Standalone Order-1/2 Bit-Level Adaptive Byte Arithmetic Coder (competes against LZMA2 & Brotli on every pool!)
struct Order1ByteCM {
  std::vector<BitProb16> p0; // 256
  std::vector<BitProb16> p1; // 256 * 256
  std::vector<BitProb16> p2; // 4096 * 256 (hash of prev2 bytes)
  Mixer16<3> mix[256];       // keyed by prev1

  Order1ByteCM() : p0(256), p1(256 * 256), p2(4096 * 256) {}

  template <class Coder> void run(Coder &c, uint8_t *buf, size_t len) {
    uint8_t b1 = 0, b2 = 0;
    const auto &lut = logit_lut16();
    for (size_t i = 0; i < len; ++i) {
      uint32_t h2 = ((uint32_t(b2) * 31u + b1) & 4095u);
      BitProb16 *q0 = p0.data();
      BitProb16 *q1 = p1.data() + size_t(b1) * 256;
      BitProb16 *q2 = p2.data() + size_t(h2) * 256;
      Mixer16<3> &mx = mix[b1];
      uint32_t node = 1;
      uint8_t v = Coder::is_enc ? buf[i] : 0;
      for (int bit = 7; bit >= 0; --bit) {
        int s[3] = {lut.stretch(q0[node].p), lut.stretch(q1[node].p), lut.stretch(q2[node].p)};
        uint32_t pm = mx.predict(s);
        int y = c.code_bit((v >> bit) & 1, pm);
        q0[node].update(y, 7);
        q1[node].update(y, 6);
        q2[node].update(y, 5);
        mx.update(y, pm, s);
        node = (node << 1) | uint32_t(y);
      }
      uint8_t out_b = uint8_t(node & 0xffu);
      if constexpr (!Coder::is_enc) buf[i] = out_b;
      b2 = b1;
      b1 = out_b;
    }
  }
};

inline std::vector<uint8_t> cm_byte_decompress(const uint8_t *in, size_t in_len, size_t out_len) {
  if (out_len == 0) return {};
  Order1ByteCM cm;
  RangeDec dec;
  dec.init(in, in_len);
  std::vector<uint8_t> out(out_len);
  cm.run(dec, out.data(), out_len);
  return out;
}

// Standalone MRU-8 + Exponent/Mantissa Arithmetic Coder for LEB128 uvar streams!
struct VarintCM {
  uint64_t mru[8] = {0, 1, 2, 3, 4, 5, 6, 7};
  BitProb16 p_mru[16];
  BitProb16 p_mru_idx[8][8];
  BitProb16 p_lsb[16];       // separates sign bit of zigzag svar!
  BitProb16 p_small[16][9];  // mag 0..7 or >=8
  BitProb16 p_exp[16][64];
  BitProb16 p_hi[64][8];
  BitProb16 p_lo[64][8];
  int prev_cls = 0;

  void update_mru(uint64_t v, int hit_slot) {
    int end = (hit_slot >= 0) ? hit_slot : 7;
    for (int i = end; i > 0; --i) mru[i] = mru[i - 1];
    mru[0] = v;
  }

  template <class Coder> uint64_t code_uvar(Coder &c, uint64_t val) {
    int ctx = prev_cls & 15;
    int hit = -1;
    if constexpr (Coder::is_enc) {
      for (int i = 0; i < 8; ++i) if (mru[i] == val) { hit = i; break; }
    }
    int is_mru = c.code_bit(hit >= 0 ? 1 : 0, p_mru[ctx].p);
    p_mru[ctx].update(is_mru, 6);
    if (is_mru) {
      int node = 1;
      for (int k = 2; k >= 0; --k) {
        int b = c.code_bit((hit >> k) & 1, p_mru_idx[ctx & 7][node].p);
        p_mru_idx[ctx & 7][node].update(b, 6);
        node = (node << 1) | b;
      }
      int slot = node & 7;
      uint64_t res = mru[slot];
      update_mru(res, slot);
      uint64_t mg = res >> 1;
      prev_cls = (mg < 8) ? int(mg) : std::min(15, 8 + ((63 - __builtin_clzll(mg)) >> 1));
      return res;
    }

    int lsb = c.code_bit(int(val & 1ULL), p_lsb[ctx].p);
    p_lsb[ctx].update(lsb, 6);
    uint64_t mag = Coder::is_enc ? (val >> 1) : 0;

    int is_small = c.code_bit(mag < 8 ? 1 : 0, p_small[ctx][0].p);
    p_small[ctx][0].update(is_small, 6);
    if (is_small) {
      int node = 1;
      for (int k = 2; k >= 0; --k) {
        int b = c.code_bit(int((mag >> k) & 1), p_small[ctx][node].p);
        p_small[ctx][node].update(b, 6);
        node = (node << 1) | b;
      }
      uint64_t mg = uint64_t(node & 7);
      uint64_t res = (mg << 1) | uint64_t(lsb);
      update_mru(res, -1);
      prev_cls = int(mg);
      return res;
    }

    int exp = 3;
    if constexpr (Coder::is_enc) exp = 63 - __builtin_clzll(mag);
    for (int e = 3; e < 63; ++e) {
      int stop = c.code_bit(e == exp ? 1 : 0, p_exp[ctx][e].p);
      p_exp[ctx][e].update(stop, 6);
      if (stop) { exp = e; break; }
      if (e == 62) exp = 63;
    }
    uint64_t mg = Coder::is_enc ? mag : (1ULL << exp);
    int top_bits = std::min(exp, 3);
    int node = 1;
    for (int k = 0; k < top_bits; ++k) {
      int bpos = exp - 1 - k;
      int b = c.code_bit(int((mg >> bpos) & 1ULL), p_hi[exp][node].p);
      p_hi[exp][node].update(b, 6);
      if constexpr (!Coder::is_enc) if (b) mg |= (1ULL << bpos);
      node = (node << 1) | b;
    }
    for (int bpos = exp - 1 - top_bits; bpos >= 0; --bpos) {
      int b = c.code_bit(int((mg >> bpos) & 1ULL), p_lo[exp][bpos & 7].p);
      p_lo[exp][bpos & 7].update(b, 7);
      if constexpr (!Coder::is_enc) if (b) mg |= (1ULL << bpos);
    }
    uint64_t res = (mg << 1) | uint64_t(lsb);
    update_mru(res, -1);
    prev_cls = std::min(15, 8 + (exp >> 1));
    return res;
  }
};

inline std::vector<uint8_t> cm_varint_decompress(const uint8_t *in, size_t in_len, size_t out_len) {
  if (out_len == 0) return {};
  VarintCM cm;
  RangeDec dec;
  dec.init(in, in_len);
  std::vector<uint8_t> out;
  out.reserve(out_len);
  while (out.size() < out_len) {
    uint64_t v = cm.code_uvar(dec, 0);
    while (v >= 0x80u) {
      out.push_back(uint8_t((v & 0x7fu) | 0x80u));
      v >>= 7;
    }
    out.push_back(uint8_t(v));
  }
  return out;
}
