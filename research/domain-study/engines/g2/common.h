#pragma once
#include <cstdint>
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
#include <algorithm>
#include <sys/stat.h>
#include <lzma.h>
#include <brotli/decode.h>

static inline void die(const std::string& msg) {
    fprintf(stderr, "ERROR: %s\n", msg.c_str());
    std::exit(1);
}

static inline uint16_t rd16(const uint8_t* p) { uint16_t v; memcpy(&v, p, 2); return v; }
static inline uint32_t rd32(const uint8_t* p) { uint32_t v; memcpy(&v, p, 4); return v; }
static inline uint64_t rd64(const uint8_t* p) { uint64_t v; memcpy(&v, p, 8); return v; }
static inline void wr16(uint8_t* p, uint16_t v) { memcpy(p, &v, 2); }
static inline void wr32(uint8_t* p, uint32_t v) { memcpy(p, &v, 4); }
static inline void wr64(uint8_t* p, uint64_t v) { memcpy(p, &v, 8); }

static inline uint64_t zz_enc64(int64_t v) { return ((uint64_t)v << 1) ^ (uint64_t)(v >> 63); }
static inline int64_t zz_dec64(uint64_t u) { return (int64_t)((u >> 1) ^ -(int64_t)(u & 1)); }
static inline uint32_t zz_enc32(int32_t v) { return ((uint32_t)v << 1) ^ (uint32_t)(v >> 31); }
static inline int32_t zz_dec32(uint32_t u) { return (int32_t)((u >> 1) ^ -(int32_t)(u & 1)); }

struct BufW {
    std::vector<uint8_t> d;
    void u8(uint8_t v) { d.push_back(v); }
    void u32(uint32_t v) { size_t n = d.size(); d.resize(n + 4); wr32(d.data() + n, v); }
    void u64(uint64_t v) { size_t n = d.size(); d.resize(n + 8); wr64(d.data() + n, v); }
    void uvar(uint64_t v) {
        while (v >= 0x80) { d.push_back((uint8_t)((v & 0x7F) | 0x80)); v >>= 7; }
        d.push_back((uint8_t)v);
    }
    void svar(int64_t v) { uvar(zz_enc64(v)); }
    void bytes(const uint8_t* p, size_t n) { d.insert(d.end(), p, p + n); }
    void str(const std::string& s) { uvar(s.size()); bytes((const uint8_t*)s.data(), s.size()); }
};

struct BufR {
    const uint8_t* p = nullptr;
    size_t n = 0, pos = 0;
    BufR() = default;
    BufR(const uint8_t* p_, size_t n_) : p(p_), n(n_) {}
    BufR(const std::vector<uint8_t>& v) : p(v.data()), n(v.size()) {}
    uint8_t u8() { if (pos >= n) die("EOF u8"); return p[pos++]; }
    uint32_t u32() { if (pos + 4 > n) die("EOF u32"); uint32_t v = rd32(p + pos); pos += 4; return v; }
    uint64_t u64() { if (pos + 8 > n) die("EOF u64"); uint64_t v = rd64(p + pos); pos += 8; return v; }
    uint64_t uvar() {
        uint64_t v = 0; int sh = 0;
        while (true) {
            uint8_t b = u8();
            v |= (uint64_t)(b & 0x7F) << sh;
            if (!(b & 0x80)) break;
            sh += 7;
        }
        return v;
    }
    int64_t svar() { return zz_dec64(uvar()); }
    const uint8_t* slice(size_t len) {
        if (len > n - pos) die("EOF slice");
        const uint8_t* r = p + pos; pos += len; return r;
    }
    std::string str() {
        size_t len = (size_t)uvar();
        const uint8_t* s = slice(len);
        return std::string((const char*)s, len);
    }
};

enum StreamId : uint8_t {
    ST_META = 0,
    ST_TEXT_CTRL_ADD,
    ST_TEXT_CTRL_EXT,
    ST_TEXT_CTRL_SEEK,
    ST_TEXT_MISS_AC,
    ST_IMM_BBL,
    ST_IMM_ADRP,
    ST_IMM_ADDLD,
    ST_IMM_BCOND,
    ST_TEXT_SWAP,
    ST_TEXT_SOP_MASK,
    ST_TEXT_SAME_OP,
    ST_TEXT_RAW_MISS,
    ST_TEXT_EXTRA,
    ST_DATA_CTRL_ADD,
    ST_DATA_CTRL_EXT,
    ST_DATA_CTRL_SEEK,
    ST_DATA_DIFF,
    ST_DATA_EXTRA,
    ST_SYM_CTRL_ADD,
    ST_SYM_CTRL_EXT,
    ST_SYM_CTRL_SEEK,
    ST_SYM_DIFF,
    ST_SYM_EXTRA,
    ST_ZIP_DATA,
    ST_RAW_FILES,
    NUM_STREAMS
};

static constexpr uint64_t MAX_STUDY_OUT_BYTES = 1ULL << 30;

static inline uint64_t parse_max_bytes(int argc, char** argv, int idx) {
    if (argc <= idx) return MAX_STUDY_OUT_BYTES;
    char* end = nullptr;
    errno = 0;
    unsigned long long v = strtoull(argv[idx], &end, 10);
    if (errno != 0 || !end || *end != '\0' || v == 0) die("invalid max_bytes argument");
    return (uint64_t)v;
}

static inline void check_rel_path(const std::string& p) {
    if (p.empty() || p[0] == '/') die("invalid relative path: " + p);
    size_t start = 0;
    while (start <= p.size()) {
        size_t slash = p.find('/', start);
        size_t end = (slash == std::string::npos) ? p.size() : slash;
        size_t len = end - start;
        if (len == 0 || (len == 1 && p[start] == '.') || (len == 2 && p[start] == '.' && p[start + 1] == '.'))
            die("invalid relative path component: " + p);
        for (size_t i = start; i < end; ++i)
            if (p[i] == '\0') die("NUL byte in path");
        if (slash == std::string::npos) break;
        start = slash + 1;
    }
}

static inline int open_root_dir(const std::string& outdir) {
    if (mkdir(outdir.c_str(), 0755) != 0 && errno != EEXIST) die("mkdir outdir failed: " + outdir);
    int fd = open(outdir.c_str(), O_RDONLY | O_DIRECTORY);
    if (fd < 0) die("open outdir failed: " + outdir);
    return fd;
}

static inline int open_parent_nofollow(int root_fd, const std::string& rel, std::string& leaf) {
    check_rel_path(rel);
    int cur = dup(root_fd);
    if (cur < 0) die("dup failed");
    size_t start = 0;
    for (;;) {
        size_t slash = rel.find('/', start);
        if (slash == std::string::npos) {
            leaf = rel.substr(start);
            return cur;
        }
        std::string comp = rel.substr(start, slash - start);
        if (mkdirat(cur, comp.c_str(), 0755) != 0 && errno != EEXIST) {
            close(cur);
            die("mkdirat failed: " + comp);
        }
        int next = openat(cur, comp.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
        close(cur);
        if (next < 0) die("openat dir failed: " + comp);
        cur = next;
        start = slash + 1;
    }
}

static inline void mkdir_confined(int root_fd, const std::string& drel, mode_t mode) {
    std::string leaf;
    int pfd = open_parent_nofollow(root_fd, drel, leaf);
    if (mkdirat(pfd, leaf.c_str(), 0755) != 0 && errno != EEXIST) {
        close(pfd);
        die("mkdirat failed: " + drel);
    }
    int dfd = openat(pfd, leaf.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    close(pfd);
    if (dfd < 0) die("openat dir failed: " + drel);
    fchmod(dfd, mode);
    close(dfd);
}

static inline void symlink_confined(int root_fd, const std::string& rel, const std::string& target) {
    std::string leaf;
    int pfd = open_parent_nofollow(root_fd, rel, leaf);
    unlinkat(pfd, leaf.c_str(), 0);
    if (symlinkat(target.c_str(), pfd, leaf.c_str()) != 0) {
        close(pfd);
        die("symlinkat failed: " + rel);
    }
    close(pfd);
}

static inline void write_confined_file(int root_fd, const std::string& rel, const uint8_t* data, size_t sz,
                                       mode_t mode, uint64_t& written_total, uint64_t max_bytes) {
    if (sz > max_bytes || sz > max_bytes - written_total) die("output tree exceeds byte limit");
    written_total += sz;
    std::string leaf;
    int pfd = open_parent_nofollow(root_fd, rel, leaf);
    int fd = openat(pfd, leaf.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0644);
    close(pfd);
    if (fd < 0) die("openat file failed: " + rel);
    size_t off = 0;
    while (off < sz) {
        ssize_t n = write(fd, data + off, sz - off);
        if (n <= 0) {
            close(fd);
            die("short write: " + rel);
        }
        off += (size_t)n;
    }
    fchmod(fd, mode);
    if (close(fd) != 0) die("close failed: " + rel);
}

static inline std::vector<uint8_t> read_file_all(const std::string& path) {
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) die("Cannot open for reading: " + path);
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); die("Seek failed: " + path); }
    long sz = ftell(f);
    if (sz < 0 || fseek(f, 0, SEEK_SET) != 0) { fclose(f); die("Tell/seek failed: " + path); }
    std::vector<uint8_t> buf((size_t)sz);
    if (sz > 0 && fread(buf.data(), 1, (size_t)sz, f) != (size_t)sz) {
        fclose(f); die("Short read: " + path);
    }
    if (fclose(f) != 0) die("Close failed: " + path);
    return buf;
}

static inline void write_file_all(const std::string& path, const uint8_t* data, size_t sz) {
    FILE* f = fopen(path.c_str(), "wb");
    if (!f) die("Cannot open for writing: " + path);
    if (sz > 0 && fwrite(data, 1, sz, f) != sz) {
        fclose(f); die("Short write: " + path);
    }
    if (fclose(f) != 0) die("Close failed: " + path);
}

static inline std::vector<uint8_t> lzma_decompress_buf(const uint8_t* src, size_t src_len, size_t out_len) {
    std::vector<uint8_t> out(out_len);
    if (out_len == 0) return out;
    lzma_stream strm = LZMA_STREAM_INIT;
    if (lzma_stream_decoder(&strm, UINT64_MAX, 0) != LZMA_OK) die("lzma_stream_decoder init failed");
    strm.next_in = src;
    strm.avail_in = src_len;
    strm.next_out = out.data();
    strm.avail_out = out_len;
    lzma_ret ret = lzma_code(&strm, LZMA_FINISH);
    lzma_end(&strm);
    if (ret != LZMA_STREAM_END || strm.total_out != out_len)
        die("lzma_decompress failed: ret=" + std::to_string((int)ret));
    return out;
}

// Deterministic 100% integer stretch/squash tables (PAQ-style logit in [-2047..2047] <-> p in [1..4095])
struct LogitTbl {
    int16_t str[4096];
    uint16_t sq[4097]; // index d + 2048
    LogitTbl() {
        static const int knots[17] = {
            2048, 2549, 2994, 3349, 3608, 3785, 3902, 3976,
            4022, 4051, 4068, 4079, 4086, 4090, 4092, 4094, 4095
        };
        for (int d = 0; d <= 2048; ++d) {
            int seg = d >> 7;
            int rem = d & 127;
            int v = (seg >= 16) ? 4095 : (knots[seg] + ((knots[seg + 1] - knots[seg]) * rem + 64) / 128);
            if (v > 4095) v = 4095;
            sq[2048 + d] = (uint16_t)v;
            int nv = 4096 - v;
            if (nv < 1) nv = 1;
            sq[2048 - d] = (uint16_t)nv;
        }
        int d = 0;
        for (int p = 0; p < 4096; ++p) {
            while (d < 4096 && sq[d] < p) d++;
            str[p] = (int16_t)(d - 2048);
        }
    }
    inline uint32_t squash(int32_t d) const {
        if (d < -2048) d = -2048;
        if (d > 2048) d = 2048;
        return sq[d + 2048];
    }
    inline int32_t stretch(uint32_t p12) const { return str[p12 & 4095]; }
};

static inline const LogitTbl& logit_tbl() {
    static const LogitTbl tbl;
    return tbl;
}

struct BinArithEnc {
    std::vector<uint8_t> out;
    uint32_t x1 = 0, x2 = 0xFFFFFFFFu;
    inline void encode(int bit, uint32_t p12) {
        if (p12 < 1) p12 = 1; else if (p12 > 4095) p12 = 4095;
        uint32_t xmid = x1 + (uint32_t)(((uint64_t)(x2 - x1) * p12) >> 12);
        if (bit) x2 = xmid; else x1 = xmid + 1;
        while (((x1 ^ x2) & 0xFF000000u) == 0) {
            out.push_back((uint8_t)(x2 >> 24));
            x1 <<= 8;
            x2 = (x2 << 8) | 0xFFu;
        }
    }
    void finish() {
        for (int k = 0; k < 4; ++k) { out.push_back((uint8_t)(x1 >> 24)); x1 <<= 8; }
    }
};

struct BinArithDec {
    const uint8_t* src = nullptr;
    size_t src_len = 0, sp = 0;
    uint32_t x1 = 0, x2 = 0xFFFFFFFFu, x = 0;
    void init(const uint8_t* s, size_t n) {
        src = s; src_len = n; sp = 0; x1 = 0; x2 = 0xFFFFFFFFu; x = 0;
        for (int k = 0; k < 4; ++k) x = (x << 8) | nextb();
    }
    inline uint32_t nextb() { return (sp < src_len) ? src[sp++] : 0; }
    inline int decode(uint32_t p12) {
        if (p12 < 1) p12 = 1; else if (p12 > 4095) p12 = 4095;
        uint32_t xmid = x1 + (uint32_t)(((uint64_t)(x2 - x1) * p12) >> 12);
        int bit = (x <= xmid) ? 1 : 0;
        if (bit) x2 = xmid; else x1 = xmid + 1;
        while (((x1 ^ x2) & 0xFF000000u) == 0) {
            x1 <<= 8;
            x2 = (x2 << 8) | 0xFFu;
            x = (x << 8) | nextb();
        }
        return bit;
    }
};

// 5-input PAQ-style logistic context mixer (Order-0/1/2/3 + 4-byte Match Model)
struct CmModel {
    std::vector<uint16_t> t0, t1, t2, t3;
    std::vector<int32_t> mtab; // hash(last 4 bytes) -> pos
    std::vector<uint8_t> hist;
    int32_t w[256][5];
    uint8_t p1 = 0, p2 = 0, p3 = 0, p4 = 0;
    int32_t mpos = -1, mlen = 0;

    CmModel(size_t reserve_n) : t0(256, 32768), t1(65536, 32768), t2(1 << 18, 32768), t3(1 << 19, 32768),
                                mtab(1 << 18, -1) {
        hist.reserve(reserve_n);
        for (int i = 0; i < 256; ++i) {
            w[i][0] = 64; w[i][1] = 256; w[i][2] = 320; w[i][3] = 256; w[i][4] = 320;
        }
    }
    static inline uint32_t hmix(uint32_t x) {
        x ^= x >> 16; x *= 0x7feb352du; x ^= x >> 15; x *= 0x846ca68bu; x ^= x >> 16; return x;
    }
    inline uint32_t predict(uint32_t c0, int bit_k, uint32_t& i1, uint32_t& i2, uint32_t& i3, int32_t s[5]) const {
        const auto& lt = logit_tbl();
        i1 = ((uint32_t)p1 << 8) | c0;
        i2 = hmix(((uint32_t)p2 << 16) | i1) & ((1u << 18) - 1);
        i3 = hmix(((uint32_t)p3 << 24) ^ ((uint32_t)p2 << 16) ^ i1) & ((1u << 19) - 1);
        s[0] = lt.stretch(t0[c0] >> 4);
        s[1] = lt.stretch(t1[i1] >> 4);
        s[2] = lt.stretch(t2[i2] >> 4);
        s[3] = lt.stretch(t3[i3] >> 4);
        s[4] = 0;
        if (mpos >= 0 && (size_t)mpos < hist.size()) {
            uint8_t mb = hist[mpos];
            // Check that bits decoded so far in current byte match mb
            uint32_t prefix_mb = (uint32_t)(mb >> (bit_k + 1)) | (1u << (7 - bit_k));
            if (prefix_mb == c0) {
                int mbit = (mb >> bit_k) & 1;
                int conf = std::min(mlen * 220, 1400);
                s[4] = mbit ? conf : -conf;
            }
        }
        int64_t sum = 0;
        for (int k = 0; k < 5; ++k) sum += (int64_t)w[c0][k] * s[k];
        return lt.squash((int32_t)(sum >> 10));
    }
    inline void update(uint32_t c0, uint32_t i1, uint32_t i2, uint32_t i3, const int32_t s[5], int bit, uint32_t p12) {
        int32_t err = (bit ? 4096 : 0) - (int32_t)p12;
        for (int k = 0; k < 5; ++k) {
            int32_t nw = w[c0][k] + (int32_t)(((int64_t)err * s[k]) >> 16);
            if (nw < -4096) nw = -4096;
            if (nw > 16384) nw = 16384;
            w[c0][k] = nw;
        }
        int32_t target = bit ? 65535 : 0;
        auto upd = [&](uint16_t& cell, int sh) {
            int32_t v = (int32_t)cell + ((target - (int32_t)cell) >> sh);
            if (v < 1) v = 1; else if (v > 65534) v = 65534;
            cell = (uint16_t)v;
        };
        upd(t0[c0], 5); upd(t1[i1], 4); upd(t2[i2], 4); upd(t3[i3], 3);
    }
    inline void push_byte(uint8_t b) {
        if (mpos >= 0 && (size_t)mpos < hist.size() && hist[mpos] == b) {
            mpos++;
            if (mlen < 32) mlen++;
        } else {
            mlen = 0; mpos = -1;
        }
        uint32_t h4 = hmix(((uint32_t)p4 << 24) | ((uint32_t)p3 << 16) | ((uint32_t)p2 << 8) | p1) & ((1u << 18) - 1);
        int32_t cur_pos = (int32_t)hist.size();
        hist.push_back(b);
        p4 = p3; p3 = p2; p2 = p1; p1 = b;
        uint32_t nh4 = hmix(((uint32_t)p4 << 24) | ((uint32_t)p3 << 16) | ((uint32_t)p2 << 8) | p1) & ((1u << 18) - 1);
        if (mlen == 0) {
            int32_t cand = mtab[nh4];
            if (cand >= 4 && (size_t)cand < hist.size() &&
                hist[cand - 1] == p1 && hist[cand - 2] == p2 && hist[cand - 3] == p3) {
                mpos = cand;
                mlen = (hist[cand - 4] == p4) ? 4 : 3;
            }
        }
        mtab[h4] = cur_pos;
    }
};

static inline std::vector<uint8_t> cm_compress_buf(const uint8_t* src, size_t len) {
    BinArithEnc enc;
    enc.out.reserve(len / 2 + 16);
    CmModel m(len);
    for (size_t i = 0; i < len; ++i) {
        uint8_t b = src[i];
        uint32_t c0 = 1;
        for (int k = 7; k >= 0; --k) {
            int bit = (b >> k) & 1;
            uint32_t i1, i2, i3;
            int32_t s[5];
            uint32_t p = m.predict(c0, k, i1, i2, i3, s);
            enc.encode(bit, p);
            m.update(c0, i1, i2, i3, s, bit, p);
            c0 = (c0 << 1) | (uint32_t)bit;
        }
        m.push_byte(b);
    }
    enc.finish();
    return enc.out;
}

static inline std::vector<uint8_t> cm_decompress_buf(const uint8_t* src, size_t src_len, size_t out_len) {
    std::vector<uint8_t> out(out_len);
    if (out_len == 0) return out;
    BinArithDec dec;
    dec.init(src, src_len);
    CmModel m(out_len);
    for (size_t i = 0; i < out_len; ++i) {
        uint32_t c0 = 1;
        for (int k = 7; k >= 0; --k) {
            uint32_t i1, i2, i3;
            int32_t s[5];
            uint32_t p = m.predict(c0, k, i1, i2, i3, s);
            int bit = dec.decode(p);
            m.update(c0, i1, i2, i3, s, bit, p);
            c0 = (c0 << 1) | (uint32_t)bit;
        }
        uint8_t b = (uint8_t)(c0 & 0xFFu);
        out[i] = b;
        m.push_byte(b);
    }
    return out;
}

static inline std::vector<uint8_t> read_comp_blob(BufR& r, uint64_t max_bytes = MAX_STUDY_OUT_BYTES) {
    uint64_t raw_u64 = r.uvar();
    if (raw_u64 > max_bytes) die("compressed stream decoded size exceeds limit");
    size_t raw_len = (size_t)raw_u64;
    if (raw_len == 0) return {};
    uint8_t mode = r.u8();
    size_t comp_len = (size_t)r.uvar();
    const uint8_t* comp = r.slice(comp_len);
    if (mode == 0) {
        if (comp_len != raw_len) die("raw blob len mismatch");
        return std::vector<uint8_t>(comp, comp + comp_len);
    } else if (mode == 1) {
        return lzma_decompress_buf(comp, comp_len, raw_len);
    } else if (mode == 2) {
        std::vector<uint8_t> out(raw_len);
        size_t decoded = raw_len;
        if (BrotliDecoderDecompress(comp_len, comp, &decoded, out.data()) != BROTLI_DECODER_RESULT_SUCCESS ||
            decoded != raw_len)
            die("brotli decompress failed");
        return out;
    } else if (mode == 3) {
        return cm_decompress_buf(comp, comp_len, raw_len);
    }
    die("unknown comp mode");
    return {};
}

static inline void encode_sparse_bytes(const uint8_t* diff, size_t len, BufW& out) {
    size_t pos = 0;
    while (pos < len) {
        size_t z = 0;
        while (pos + z < len && diff[pos + z] == 0) z++;
        out.uvar(z);
        pos += z;
        if (pos >= len) break;
        size_t nz = 0;
        while (pos + nz < len) {
            if (diff[pos + nz] == 0) {
                size_t tz = 0;
                while (pos + nz + tz < len && diff[pos + nz + tz] == 0 && tz < 4) tz++;
                if (tz >= 4 || pos + nz + tz == len) break;
                nz += tz;
            } else {
                nz++;
            }
        }
        out.uvar(nz);
        out.bytes(diff + pos, nz);
        pos += nz;
    }
}

static inline void apply_sparse_bytes_add(uint8_t* dst, size_t len, BufR& in) {
    size_t pos = 0;
    while (pos < len) {
        size_t z = (size_t)in.uvar();
        if (z > len - pos) die("sparse diff zero overflow");
        pos += z;
        if (pos == len) break;
        size_t nz = (size_t)in.uvar();
        if (nz > len - pos) die("sparse diff nz overflow");
        const uint8_t* p = in.slice(nz);
        for (size_t i = 0; i < nz; ++i) dst[pos + i] = (uint8_t)(dst[pos + i] + p[i]);
        pos += nz;
    }
}

static inline void bsdiff_apply_sparse(
    const uint8_t* old_d, size_t old_n,
    BufR& add_r, BufR& ext_r, BufR& seek_r,
    BufR& diff_r, BufR& extra_r,
    uint8_t* out_d, size_t new_n)
{
    size_t newpos = 0;
    int64_t oldpos = 0;
    while (newpos < new_n) {
        size_t add_len = (size_t)add_r.uvar();
        size_t ext_len = (size_t)ext_r.uvar();
        int64_t seek = seek_r.svar();
        if (add_len > new_n - newpos) die("bsdiff add overflow");
        if (add_len > 0) {
            for (size_t i = 0; i < add_len; ++i) {
                int64_t oi = oldpos + (int64_t)i;
                out_d[newpos + i] = (oi >= 0 && (size_t)oi < old_n) ? old_d[oi] : 0;
            }
            apply_sparse_bytes_add(out_d + newpos, add_len, diff_r);
            newpos += add_len;
            oldpos += (int64_t)add_len;
        }
        if (ext_len > new_n - newpos) die("bsdiff ext overflow");
        if (ext_len > 0) {
            const uint8_t* ep = extra_r.slice(ext_len);
            memcpy(out_d + newpos, ep, ext_len);
            newpos += ext_len;
        }
        oldpos += seek;
    }
}

struct ZipEntry {
    std::string name;
    uint16_t comp_method;
    uint32_t crc;
    uint32_t csize;
    uint32_t usize;
    uint32_t lhoff;
    uint32_t data_off;
    uint32_t cd_pos;
};

static inline bool parse_zip(const uint8_t* d, size_t n, std::vector<ZipEntry>& entries,
                             uint32_t& cd_off_out, uint32_t& cd_size_out, uint32_t& eocd_off_out) {
    if (n < 22) return false;
    size_t min_pos = (n > 65557) ? n - 65557 : 0;
    size_t eocd = std::string::npos;
    for (size_t p = n - 22; ; --p) {
        if (d[p] == 'P' && d[p+1] == 'K' && d[p+2] == 5 && d[p+3] == 6) {
            uint16_t clen = rd16(d + p + 20);
            if (p + 22 + clen == n) { eocd = p; break; }
        }
        if (p == min_pos) break;
    }
    if (eocd == std::string::npos) return false;
    uint16_t disk = rd16(d + eocd + 4);
    uint16_t cd_disk = rd16(d + eocd + 6);
    uint16_t cd_count = rd16(d + eocd + 10);
    uint32_t cd_size = rd32(d + eocd + 12);
    uint32_t cd_off = rd32(d + eocd + 16);
    if (disk != 0 || cd_disk != 0 || cd_count == 0xFFFF || cd_size == 0xFFFFFFFF || cd_off == 0xFFFFFFFF)
        return false;
    if ((uint64_t)cd_off + cd_size > n) return false;

    entries.clear();
    entries.reserve(cd_count);
    size_t pos = cd_off;
    for (uint16_t i = 0; i < cd_count; ++i) {
        if (pos + 46 > cd_off + cd_size) return false;
        if (d[pos] != 'P' || d[pos+1] != 'K' || d[pos+2] != 1 || d[pos+3] != 2) return false;
        ZipEntry e;
        e.cd_pos = (uint32_t)pos;
        e.comp_method = rd16(d + pos + 10);
        e.crc = rd32(d + pos + 16);
        e.csize = rd32(d + pos + 20);
        e.usize = rd32(d + pos + 24);
        uint16_t nlen = rd16(d + pos + 28);
        uint16_t elen = rd16(d + pos + 30);
        uint16_t clen = rd16(d + pos + 32);
        e.lhoff = rd32(d + pos + 42);
        if (pos + 46 + nlen + elen + clen > cd_off + cd_size) return false;
        e.name.assign((const char*)(d + pos + 46), nlen);
        if ((uint64_t)e.lhoff + 30 > n) return false;
        if (d[e.lhoff] != 'P' || d[e.lhoff+1] != 'K' || d[e.lhoff+2] != 3 || d[e.lhoff+3] != 4) return false;
        uint16_t lnlen = rd16(d + e.lhoff + 26);
        uint16_t lelen = rd16(d + e.lhoff + 28);
        e.data_off = e.lhoff + 30 + lnlen + lelen;
        if ((uint64_t)e.data_off + e.csize > n) return false;
        entries.push_back(std::move(e));
        pos += 46 + nlen + elen + clen;
    }
    if (pos != cd_off + cd_size) return false;
    cd_off_out = cd_off;
    cd_size_out = cd_size;
    eocd_off_out = (uint32_t)eocd;
    return true;
}

static inline bool zip_extract_skeleton(
    const uint8_t* d, size_t n,
    const std::vector<ZipEntry>& entries,
    uint32_t cd_off, uint32_t cd_size,
    std::vector<uint8_t>& skel,
    std::vector<uint32_t>& data_order)
{
    data_order.resize(entries.size());
    for (size_t i = 0; i < entries.size(); ++i) data_order[i] = (uint32_t)i;
    std::sort(data_order.begin(), data_order.end(), [&](uint32_t a, uint32_t b) {
        if (entries[a].data_off != entries[b].data_off) return entries[a].data_off < entries[b].data_off;
        return entries[a].csize < entries[b].csize;
    });
    size_t cur = 0;
    for (uint32_t idx : data_order) {
        uint32_t s = entries[idx].data_off;
        uint32_t e = s + entries[idx].csize;
        if (s < cur) return false;
        if (entries[idx].csize > 0 && !(e <= cd_off || s >= cd_off + cd_size)) return false;
        cur = e;
    }
    skel.clear();
    size_t total_payload = 0;
    for (auto& e : entries) total_payload += e.csize;
    skel.reserve(n - total_payload);
    cur = 0;
    size_t skel_cd_off = 0;
    bool cd_found = false;
    for (uint32_t idx : data_order) {
        uint32_t s = entries[idx].data_off;
        if (s > cur) {
            if (!cd_found && cur <= cd_off && cd_off < s) {
                skel_cd_off = skel.size() + (cd_off - cur);
                cd_found = true;
            }
            skel.insert(skel.end(), d + cur, d + s);
        }
        cur = s + entries[idx].csize;
    }
    if (cur < n) {
        if (!cd_found && cur <= cd_off && cd_off < n) {
            skel_cd_off = skel.size() + (cd_off - cur);
            cd_found = true;
        }
        skel.insert(skel.end(), d + cur, d + n);
    }
    if (!cd_found && cd_size > 0) return false;
    for (const auto& e : entries) {
        size_t p = skel_cd_off + (e.cd_pos - cd_off) + 42;
        if (p + 4 <= skel.size()) wr32(skel.data() + p, 0);
    }
    return true;
}

enum FileOp : uint8_t {
    OP_COPY_IDENTICAL = 0,
    OP_RAW_NEW = 1,
    OP_BSDIFF = 2,
    OP_ZIP_DIFF = 3,
    OP_ELF_DIFF = 4,
};
