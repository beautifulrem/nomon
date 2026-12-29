#pragma once
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <lzma.h>
#include <stdexcept>
#include <string>
#include <sys/stat.h>
#include <vector>

namespace fs = std::filesystem;

static constexpr uint32_t PATCH_MAGIC = 0x32515846; // "FXQ2"

enum FileOp : uint8_t {
  OP_COPY = 0,
  OP_RAW = 1,
  OP_BSDIFF = 2,
  OP_ZIP = 3,
  OP_ELF = 4,
  OP_SYMLINK = 5,
  OP_DIR = 6,
};

enum CodecId : uint8_t {
  CODEC_RAW = 0,
  CODEC_LZMA2 = 1,
  CODEC_BROTLI = 2,
  CODEC_CM_BYTE = 3,
  CODEC_CM_VARINT = 4,
};

enum PoolId : uint8_t {
  P_META = 0,
  P_VM_VA,
  P_VM_DEL,
  P_T_COPY,
  P_T_EXT,
  P_T_SMODE,
  P_T_SEEK,
  P_T_CM,
  P_T_BL,
  P_T_ADRP,
  P_T_I12,
  P_T_BR19,
  P_T_BR14,
  P_T_GEN0,
  P_T_GEN1,
  P_T_GEN2,
  P_T_GEN3,
  P_T_EXTRA,
  P_B_CADD,
  P_B_CEXT,
  P_B_CSEEK,
  P_B_DSKIP,
  P_B_DVAL,
  P_B_EXTRA,
  P_S_CADD,
  P_S_CEXT,
  P_S_CSEEK,
  P_S_DSKIP,
  P_S_DVAL,
  P_S_EXTRA,
  P_COUNT
};

struct BufReader {
  const uint8_t *p;
  size_t len, pos = 0;
  BufReader(const uint8_t *d, size_t l) : p(d), len(l) {}
  explicit BufReader(const std::vector<uint8_t> &v) : p(v.data()), len(v.size()) {}
  void need(size_t n) const {
    if (pos + n > len) throw std::runtime_error("EOF");
  }
  uint8_t u8() { need(1); return p[pos++]; }
  uint32_t u32() {
    need(4);
    uint32_t v = uint32_t(p[pos]) | (uint32_t(p[pos + 1]) << 8) |
                 (uint32_t(p[pos + 2]) << 16) | (uint32_t(p[pos + 3]) << 24);
    pos += 4;
    return v;
  }
  uint64_t uvar() {
    uint64_t v = 0;
    int sh = 0;
    while (true) {
      uint8_t b = u8();
      v |= uint64_t(b & 0x7f) << sh;
      if (!(b & 0x80)) return v;
      sh += 7;
    }
  }
  int64_t svar() {
    uint64_t z = uvar();
    return int64_t((z >> 1) ^ -(z & 1));
  }
  void read_bytes(void *dst, size_t n) {
    need(n);
    if (n > 0) std::memcpy(dst, p + pos, n);
    pos += n;
  }
  std::string str() {
    size_t n = uvar();
    need(n);
    std::string s(reinterpret_cast<const char *>(p + pos), n);
    pos += n;
    return s;
  }
};

struct Slice {
  const uint8_t *d = nullptr;
  size_t n = 0;
};

struct PoolReader {
  std::array<std::vector<uint8_t>, P_COUNT> pools;
  std::array<size_t, P_COUNT> cursors{};
  BufReader meta{nullptr, 0};

  void init_meta() { meta = BufReader(pools[P_META]); }
  Slice next(PoolId id) {
    size_t n = meta.uvar();
    if (cursors[id] + n > pools[id].size()) throw std::runtime_error("pool");
    Slice s{pools[id].data() + cursors[id], n};
    cursors[id] += n;
    return s;
  }
};

inline std::vector<uint8_t> read_file(const fs::path &path) {
  std::ifstream f(path, std::ios::binary | std::ios::ate);
  if (!f) throw std::runtime_error("open " + path.string());
  auto sz = f.tellg();
  std::vector<uint8_t> out(static_cast<size_t>(sz));
  f.seekg(0);
  if (sz > 0) f.read(reinterpret_cast<char *>(out.data()), sz);
  return out;
}

inline void write_file(const fs::path &path, const uint8_t *data, size_t len, uint32_t mode) {
  if (!path.parent_path().empty()) fs::create_directories(path.parent_path());
  std::ofstream f(path, std::ios::binary | std::ios::trunc);
  if (!f) throw std::runtime_error("create " + path.string());
  if (len > 0) f.write(reinterpret_cast<const char *>(data), static_cast<std::streamsize>(len));
  f.close();
  ::chmod(path.c_str(), mode & 07777);
}

inline std::vector<uint8_t> lzma_decompress(const uint8_t *in, size_t in_len, size_t expected_out) {
  if (expected_out == 0) return {};
  if (in_len < 4) throw std::runtime_error("lzma");
  lzma_options_lzma opt{};
  opt.lc = in[0];
  opt.lp = in[1];
  opt.pb = in[2];
  opt.dict_size = 1u << in[3];

  lzma_filter filters[2] = {{LZMA_FILTER_LZMA2, &opt}, {LZMA_VLI_UNKNOWN, nullptr}};
  lzma_stream strm = LZMA_STREAM_INIT;
  if (lzma_raw_decoder(&strm, filters) != LZMA_OK) throw std::runtime_error("lzma");

  std::vector<uint8_t> out(expected_out);
  strm.next_in = in + 4;
  strm.avail_in = in_len - 4;
  strm.next_out = out.data();
  strm.avail_out = expected_out;
  lzma_ret ret = lzma_code(&strm, LZMA_FINISH);
  lzma_end(&strm);
  if (ret != LZMA_STREAM_END || strm.avail_out != 0) throw std::runtime_error("lzma");
  return out;
}

inline void apply_sparse_bsdiff(const uint8_t *old_d, size_t old_len,
                                Slice cadd, Slice cext, Slice cseek,
                                Slice dskip, Slice dval, Slice extra,
                                uint8_t *out_d, size_t out_len) {
  BufReader ra(cadd.d, cadd.n), re(cext.d, cext.n), rk(cseek.d, cseek.n);
  BufReader sr(dskip.d, dskip.n);
  size_t opos = 0, npos = 0, epos = 0, vi = 0;
  size_t next_nz = (vi < dval.n) ? sr.uvar() : SIZE_MAX;

  while (npos < out_len) {
    size_t add_len = ra.uvar();
    size_t ext_len = re.uvar();
    int64_t seek = rk.svar();
    if (npos + add_len > out_len) throw std::runtime_error("bsdiff");
    size_t avail = (opos < old_len) ? std::min(add_len, old_len - opos) : 0;
    if (avail > 0) std::memcpy(out_d + npos, old_d + opos, avail);
    if (avail < add_len) std::memset(out_d + npos + avail, 0, add_len - avail);
    size_t pos_in_add = 0;
    while (vi < dval.n && pos_in_add + next_nz < add_len) {
      pos_in_add += next_nz;
      out_d[npos + pos_in_add] = uint8_t(out_d[npos + pos_in_add] + dval.d[vi++]);
      pos_in_add++;
      next_nz = (vi < dval.n) ? sr.uvar() : SIZE_MAX;
    }
    if (vi < dval.n) next_nz -= (add_len - pos_in_add);
    npos += add_len;
    opos += add_len;
    if (npos + ext_len > out_len || epos + ext_len > extra.n) throw std::runtime_error("bsdiff");
    if (ext_len > 0) std::memcpy(out_d + npos, extra.d + epos, ext_len);
    npos += ext_len;
    epos += ext_len;
    opos = size_t(int64_t(opos) + seek);
  }
}
