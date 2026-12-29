#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <lzma.h>
#include <string>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

namespace fs = std::filesystem;

static inline uint16_t ru16(const uint8_t* p) { uint16_t v; memcpy(&v, p, 2); return v; }
static inline uint32_t ru32(const uint8_t* p) { uint32_t v; memcpy(&v, p, 4); return v; }
static inline int32_t  ri32(const uint8_t* p) { int32_t v;  memcpy(&v, p, 4); return v; }
static inline uint64_t ru64(const uint8_t* p) { uint64_t v; memcpy(&v, p, 8); return v; }
static inline void wu16(uint8_t* p, uint16_t v) { memcpy(p, &v, 2); }
static inline void wu32(uint8_t* p, uint32_t v) { memcpy(p, &v, 4); }
static inline void wi32(uint8_t* p, int32_t v)  { memcpy(p, &v, 4); }
static inline void wu64(uint8_t* p, uint64_t v) { memcpy(p, &v, 8); }

static constexpr uint64_t MAX_STUDY_OUT_BYTES = 1ULL << 30;
static void require(bool ok) { if (!ok) std::exit(1); }
static void require_limit(bool ok) {
    if (!ok) {
        fprintf(stderr, "Error: size exceeds byte limit\n");
        std::exit(1);
    }
}
static void require_range(uint64_t off, uint64_t sz, size_t lim) { require(off <= lim && sz <= lim - off); }

static uint64_t parse_max_bytes(int argc, char** argv, int idx) {
    if (argc <= idx) return MAX_STUDY_OUT_BYTES;
    char* end = nullptr;
    errno = 0;
    unsigned long long v = std::strtoull(argv[idx], &end, 10);
    require(errno == 0 && end && *end == '\0' && v > 0);
    return uint64_t(v);
}

static void check_rel_path(const std::string& p) {
    if (p.empty() || p[0] == '/') std::exit(1);
    size_t start = 0;
    while (start <= p.size()) {
        size_t slash = p.find('/', start);
        size_t end = (slash == std::string::npos) ? p.size() : slash;
        size_t len = end - start;
        if (len == 0 || (len == 1 && p[start] == '.') || (len == 2 && p[start] == '.' && p[start + 1] == '.'))
            std::exit(1);
        for (size_t i = start; i < end; ++i)
            if (p[i] == '\0') std::exit(1);
        if (slash == std::string::npos) break;
        start = slash + 1;
    }
}

static int open_root_dir(const fs::path& out_dir) {
    fs::create_directories(out_dir);
    int fd = open(out_dir.c_str(), O_RDONLY | O_DIRECTORY);
    require(fd >= 0);
    return fd;
}

static int open_parent_nofollow(int root_fd, const std::string& rel, std::string& leaf) {
    check_rel_path(rel);
    int cur = dup(root_fd);
    require(cur >= 0);
    size_t start = 0;
    for (;;) {
        size_t slash = rel.find('/', start);
        if (slash == std::string::npos) {
            leaf = rel.substr(start);
            return cur;
        }
        std::string comp = rel.substr(start, slash - start);
        if (mkdirat(cur, comp.c_str(), 0755) != 0 && errno != EEXIST) { close(cur); std::exit(1); }
        int next = openat(cur, comp.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
        close(cur);
        require(next >= 0);
        cur = next;
        start = slash + 1;
    }
}

static void mkdir_confined(int root_fd, const std::string& drel) {
    std::string leaf;
    int pfd = open_parent_nofollow(root_fd, drel, leaf);
    if (mkdirat(pfd, leaf.c_str(), 0755) != 0 && errno != EEXIST) { close(pfd); std::exit(1); }
    int dfd = openat(pfd, leaf.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    close(pfd);
    require(dfd >= 0);
    close(dfd);
}

static void symlink_confined(int root_fd, const std::string& rel, const std::string& tgt) {
    std::string leaf;
    int pfd = open_parent_nofollow(root_fd, rel, leaf);
    unlinkat(pfd, leaf.c_str(), 0);
    bool ok = symlinkat(tgt.c_str(), pfd, leaf.c_str()) == 0;
    close(pfd);
    require(ok);
}

static std::vector<uint8_t> read_file(const fs::path& p) {
    std::ifstream f(p, std::ios::binary | std::ios::ate);
    if (!f) std::exit(1);
    auto sz = f.tellg();
    if (sz < 0) std::exit(1);
    std::vector<uint8_t> b(static_cast<size_t>(sz));
    f.seekg(0);
    if (sz > 0 && !f.read(reinterpret_cast<char*>(b.data()), sz)) std::exit(1);
    return b;
}

static void write_confined(int root_fd, const std::string& rel, const uint8_t* data, size_t len, uint16_t mode,
                           uint64_t& written_total, uint64_t max_bytes) {
    require_limit(len <= max_bytes && len <= max_bytes - written_total);
    written_total += len;
    std::string leaf;
    int pfd = open_parent_nofollow(root_fd, rel, leaf);
    int fd = openat(pfd, leaf.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0644);
    close(pfd);
    require(fd >= 0);
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, data + off, len - off);
        if (n <= 0) { close(fd); std::exit(1); }
        off += size_t(n);
    }
    fchmod(fd, mode);
    require(close(fd) == 0);
}

struct Reader {
    const uint8_t* p;
    size_t len;
    size_t pos = 0;
    uint8_t u8() {
        if (pos >= len) std::exit(1);
        return p[pos++];
    }
    uint64_t uvar() {
        uint64_t v = 0;
        int sh = 0;
        for (;;) {
            if (pos >= len || sh >= 64) std::exit(1);
            uint8_t b = p[pos++];
            v |= uint64_t(b & 0x7F) << sh;
            if (!(b & 0x80)) return v;
            sh += 7;
        }
    }
    int64_t svar() {
        uint64_t u = uvar();
        return int64_t((u >> 1) ^ (~(u & 1) + 1));
    }
    std::string str() {
        uint64_t n = uvar();
        if (n > len - pos) std::exit(1);
        std::string s(reinterpret_cast<const char*>(p + pos), size_t(n));
        pos += size_t(n);
        return s;
    }
};

static std::vector<uint8_t> lzma_dec(const uint8_t* in, size_t in_len, size_t out_len) {
    std::vector<uint8_t> out(out_len);
    if (out_len == 0) return out;
    lzma_stream strm = LZMA_STREAM_INIT;
    if (lzma_stream_decoder(&strm, UINT64_MAX, 0) != LZMA_OK) std::exit(1);
    strm.next_in = in; strm.avail_in = in_len;
    strm.next_out = out.data(); strm.avail_out = out.size();
    lzma_ret r = lzma_code(&strm, LZMA_FINISH);
    lzma_end(&strm);
    if (r != LZMA_STREAM_END || strm.total_out != out_len) std::exit(1);
    return out;
}

struct CopyOp { size_t dlen, elen, old_off, new_off; };

static std::vector<CopyOp> read_ops(Reader& cr, size_t ctrl_len) {
    if (ctrl_len > cr.len - cr.pos) std::exit(1);
    std::vector<CopyOp> ops;
    size_t end = cr.pos + ctrl_len;
    size_t npos = 0;
    int64_t opos = 0;
    while (cr.pos < end) {
        size_t dlen = cr.uvar();
        size_t elen = cr.uvar();
        int64_t seek = cr.svar();
        if (dlen > 0 && opos < 0) std::exit(1);
        ops.push_back({dlen, elen, size_t(opos), npos});
        npos += dlen + elen;
        opos += int64_t(dlen) + seek;
    }
    return ops;
}

static void apply_diff(
    const uint8_t* base, size_t base_len, uint8_t* out, size_t out_len,
    const std::vector<CopyOp>& ops,
    const uint8_t* diff, size_t diff_len, size_t& dpos,
    const uint8_t* extra, size_t extra_len, size_t& epos,
    bool base_is_pred)
{
    for (const auto& op : ops) {
        size_t boff = base_is_pred ? op.new_off : op.old_off;
        if (op.new_off > out_len || op.dlen > out_len - op.new_off) std::exit(1);
        if (op.elen > out_len - op.new_off - op.dlen) std::exit(1);
        if (op.dlen > 0 && (boff > base_len || op.dlen > base_len - boff)) std::exit(1);
        if (op.dlen > diff_len - dpos) std::exit(1);
        if (op.elen > extra_len - epos) std::exit(1);
        const uint8_t* b = base + boff;
        for (size_t i = 0; i < op.dlen; ++i) out[op.new_off + i] = uint8_t(b[i] + diff[dpos++]);
        if (op.elen > 0) {
            memcpy(out + op.new_off + op.dlen, extra + epos, op.elen);
            epos += op.elen;
        }
    }
}

struct Interval { uint64_t start, end; int64_t delta; };
struct AddrMap {
    struct SecRegion { uint64_t old_va, old_end; int64_t coarse_delta; std::vector<Interval> fine; };
    std::vector<SecRegion> secs;
    void add_sec(uint64_t va, uint64_t sz, int64_t d) { if (sz) secs.push_back({va, va + sz, d, {}}); }
    void finalize_secs() {
        std::sort(secs.begin(), secs.end(), [](const auto& a, const auto& b) { return a.old_va < b.old_va; });
    }
    void add_fine(uint64_t va, uint64_t len, int64_t d) {
        if (!len) return;
        auto it = std::upper_bound(secs.begin(), secs.end(), va, [](uint64_t v, const auto& r) { return v < r.old_va; });
        if (it == secs.begin()) return;
        --it;
        if (va < it->old_end) it->fine.push_back({va, va + len, d});
    }
    void finalize_fine() {
        for (auto& s : secs) {
            std::sort(s.fine.begin(), s.fine.end(), [](const auto& a, const auto& b) {
                return a.start != b.start ? a.start < b.start : a.end > b.end;
            });
            std::vector<Interval> clean;
            clean.reserve(s.fine.size());
            for (const auto& iv : s.fine) {
                if (!clean.empty() && iv.end <= clean.back().end) continue;
                clean.push_back(iv);
            }
            s.fine.swap(clean);
        }
    }
    uint64_t map(uint64_t va) const {
        if (secs.empty()) return va;
        auto it = std::upper_bound(secs.begin(), secs.end(), va, [](uint64_t v, const auto& r) { return v < r.old_va; });
        if (it == secs.begin()) return va;
        --it;
        if (va > it->old_end + 64) return va;
        const auto& f = it->fine;
        if (f.empty()) return uint64_t(int64_t(va) + it->coarse_delta);
        auto fit = std::upper_bound(f.begin(), f.end(), va, [](uint64_t v, const auto& iv) { return v < iv.start; });
        if (fit != f.begin()) {
            auto prev = fit - 1;
            if (va < prev->end) return uint64_t(int64_t(va) + prev->delta);
            uint64_t dp = va - prev->end;
            if (fit != f.end() && fit->start - va < dp && fit->start - va <= 4096) return uint64_t(int64_t(va) + fit->delta);
            if (dp <= 4096) return uint64_t(int64_t(va) + prev->delta);
        } else if (fit != f.end() && fit->start - va <= 4096) {
            return uint64_t(int64_t(va) + fit->delta);
        }
        return uint64_t(int64_t(va) + it->coarse_delta);
    }
};

static inline int64_t sext(uint32_t v, int bits) { return int64_t(int32_t(v << (32 - bits)) >> (32 - bits)); }
static inline int ldst_sc(uint32_t c) {
    uint32_t sz = (c >> 30) & 3, V = (c >> 26) & 1, opc = (c >> 22) & 3;
    return (V == 1 && sz == 0 && (opc & 2)) ? 4 : int(sz);
}
static inline bool is_add_s0(uint32_t c) { return (c & 0xFFC00000u) == 0x91000000u; }
static inline bool is_ldst_u(uint32_t c) { return (c & 0x3B000000u) == 0x39000000u; }
static inline bool is_load(uint32_t c)   { uint32_t opc = (c >> 22) & 3; return ((c >> 26) & 1) ? (opc & 1) : (opc != 0); }
static inline bool is_call_ret(uint32_t c){
    return (c & 0xFC000000u) == 0x94000000u || (c & 0xFFFFFC1Fu) == 0xD63F0000u ||
           (c & 0xFFFFFC1Fu) == 0xD65F0000u || (c & 0xFC000000u) == 0x14000000u;
}

static void predict_arm64(const uint8_t* old_sec, uint64_t old_va, uint8_t* pred, uint64_t new_va,
                          const std::vector<CopyOp>& ops, const AddrMap& M) {
    struct AS { bool v; uint64_t op, np; };
    for (const auto& op : ops) {
        if (!op.dlen) continue;
        memcpy(pred + op.new_off, old_sec + op.old_off, op.dlen);
        if ((op.old_off & 3) || (op.new_off & 3)) continue;
        AS reg[32] = {};
        size_t n = op.dlen / 4;
        for (size_t i = 0; i < n; ++i) {
            size_t k = i * 4;
            uint32_t c = ru32(old_sec + op.old_off + k), o = c;
            uint64_t opc = old_va + op.old_off + k, npc = new_va + op.new_off + k;
            if ((c & 0x7C000000u) == 0x14000000u) {
                int64_t ni = (int64_t(M.map(uint64_t(int64_t(opc) + sext(c & 0x03FFFFFFu, 26) * 4))) - int64_t(npc)) >> 2;
                if (ni >= -(1 << 25) && ni < (1 << 25)) o = (c & 0xFC000000u) | (uint32_t(ni) & 0x03FFFFFFu);
                memset(reg, 0, sizeof(reg));
            } else if ((c & 0xFF000010u) == 0x54000000u || (c & 0x7E000000u) == 0x34000000u || (c & 0x3B000000u) == 0x18000000u) {
                int64_t ni = (int64_t(M.map(uint64_t(int64_t(opc) + sext((c >> 5) & 0x7FFFFu, 19) * 4))) - int64_t(npc)) >> 2;
                if (ni >= -(1 << 18) && ni < (1 << 18)) o = (c & 0xFF00001Fu) | ((uint32_t(ni) & 0x7FFFFu) << 5);
            } else if ((c & 0x7E000000u) == 0x36000000u) {
                int64_t ni = (int64_t(M.map(uint64_t(int64_t(opc) + sext((c >> 5) & 0x3FFFu, 14) * 4))) - int64_t(npc)) >> 2;
                if (ni >= -(1 << 13) && ni < (1 << 13)) o = (c & 0xFFF8001Fu) | ((uint32_t(ni) & 0x3FFFu) << 5);
            } else if ((c & 0x9F000000u) == 0x10000000u) {
                int64_t ni = int64_t(M.map(uint64_t(int64_t(opc) + sext((((c >> 5) & 0x7FFFFu) << 2) | ((c >> 29) & 3u), 21)))) - int64_t(npc);
                if (ni >= -(1 << 20) && ni < (1 << 20)) {
                    uint32_t u = uint32_t(ni) & 0x1FFFFFu;
                    o = (c & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
                }
                reg[c & 31].v = false;
            } else if ((c & 0x9F000000u) == 0x90000000u) {
                uint32_t rd = c & 31;
                uint64_t opage = (opc & ~4095ULL) + uint64_t(sext((((c >> 5) & 0x7FFFFu) << 2) | ((c >> 29) & 3u), 21) << 12);
                uint64_t otgt = opage;
                for (size_t j = i + 1, lim = std::min(n, i + 32); j < lim; ++j) {
                    uint32_t x = ru32(old_sec + op.old_off + j * 4);
                    if (is_add_s0(x) && ((x >> 5) & 31) == rd) { otgt = opage + ((x >> 10) & 0xFFFu); break; }
                    if (is_ldst_u(x) && ((x >> 5) & 31) == rd) { otgt = opage + (((x >> 10) & 0xFFFu) << ldst_sc(x)); break; }
                    if (is_call_ret(x) || ((x & 0x9F000000u) == 0x90000000u && (x & 31) == rd)) break;
                }
                uint64_t npage = M.map(otgt) & ~4095ULL;
                int64_t np_off = (int64_t(npage) - int64_t(npc & ~4095ULL)) >> 12;
                if (np_off >= -(1 << 20) && np_off < (1 << 20)) {
                    uint32_t u = uint32_t(np_off) & 0x1FFFFFu;
                    o = (c & 0x9F00001Fu) | ((u & 3u) << 29) | (((u >> 2) & 0x7FFFFu) << 5);
                }
                if (rd < 31) reg[rd] = {true, opage, npage};
            } else if (is_add_s0(c)) {
                uint32_t rn = (c >> 5) & 31, rd = c & 31;
                if (rn < 31 && reg[rn].v) {
                    uint64_t nt = M.map(reg[rn].op + ((c >> 10) & 0xFFFu));
                    if ((nt & ~4095ULL) == reg[rn].np) o = (c & ~0x003FFC00u) | (uint32_t(nt & 0xFFFu) << 10);
                }
                if (rd < 31) reg[rd].v = false;
            } else if (is_ldst_u(c)) {
                uint32_t rn = (c >> 5) & 31, rt = c & 31;
                if (rn < 31 && reg[rn].v) {
                    int sc = ldst_sc(c);
                    uint64_t nt = M.map(reg[rn].op + (((c >> 10) & 0xFFFu) << sc));
                    if ((nt & ~4095ULL) == reg[rn].np && !(nt & ((1ULL << sc) - 1)))
                        o = (c & ~0x003FFC00u) | (uint32_t((nt & 0xFFFu) >> sc) << 10);
                }
                if (!((c >> 26) & 1) && is_load(c) && rt < 31) reg[rt].v = false;
            } else if (is_call_ret(c)) {
                memset(reg, 0, sizeof(reg));
            }
            wu32(pred + op.new_off + k, o);
        }
    }
}

static std::vector<size_t> parse_fdes(const uint8_t* d, size_t len) {
    std::vector<size_t> f;
    for (size_t pos = 0; pos + 4 <= len;) {
        uint32_t l = ru32(d + pos);
        if (!l || l == 0xFFFFFFFFu || pos + 4 + l > len) break;
        if (l >= 8 && ru32(d + pos + 4) != 0) f.push_back(pos);
        pos += 4 + l;
    }
    return f;
}

static std::vector<uint64_t> decode_relr(const uint8_t* d, size_t len) {
    std::vector<uint64_t> a;
    uint64_t w = 0;
    for (size_t off = 0; off + 8 <= len; off += 8) {
        uint64_t e = ru64(d + off);
        if (!(e & 1)) { w = e; a.push_back(w); w += 8; }
        else { for (int b = 0; b < 63; ++b) if ((e >> (b + 1)) & 1) a.push_back(w + uint64_t(b) * 8); w += 63 * 8; }
    }
    std::sort(a.begin(), a.end());
    return a;
}

static std::vector<fs::path> scan_old_files(const fs::path& root) {
    struct E { std::string rel; fs::path full; };
    std::vector<E> v;
    std::vector<fs::path> dirs{root};
    for (size_t i = 0; i < dirs.size(); ++i) {
        for (const auto& ent : fs::directory_iterator(dirs[i])) {
            struct stat st;
            if (lstat(ent.path().c_str(), &st) != 0) continue;
            if (S_ISDIR(st.st_mode)) dirs.push_back(ent.path());
            else if (S_ISREG(st.st_mode) || S_ISLNK(st.st_mode))
                v.push_back({fs::relative(ent.path(), root).generic_string(), ent.path()});
        }
    }
    std::sort(v.begin(), v.end(), [](const auto& a, const auto& b) { return a.rel < b.rel; });
    std::vector<fs::path> out;
    out.reserve(v.size());
    for (auto& e : v) out.push_back(std::move(e.full));
    return out;
}

int main(int argc, char** argv) {
    if (argc != 4 && argc != 5) {
        fprintf(stderr, "Usage: %s OLDDIR PATCHFILE OUTDIR [MAX_BYTES]\n", argv[0]);
        return 1;
    }
    auto old_files = scan_old_files(argv[1]);
    auto patch = read_file(argv[2]);
    fs::path out_dir = argv[3];
    uint64_t max_bytes = parse_max_bytes(argc, argv, 4);
    if (patch.size() < 4 || memcmp(patch.data(), "FXP2", 4) != 0) return 1;

    size_t off = 4;
    uint64_t stream_budget = max_bytes > (UINT64_MAX / 4) ? UINT64_MAX : max_bytes * 4;
    uint64_t stream_used = 0;
    auto read_blk = [&]() {
        require_range(off, 16, patch.size());
        uint64_t rsz = ru64(patch.data() + off); off += 8;
        uint64_t csz = ru64(patch.data() + off); off += 8;
        require_limit(rsz <= max_bytes && rsz <= stream_budget - stream_used);
        require_range(off, csz, patch.size());
        auto b = lzma_dec(patch.data() + off, csz, rsz);
        off += csz;
        stream_used += rsz;
        return b;
    };
    auto meta = read_blk();
    auto ctrl = read_blk();
    auto dgen = read_blk();
    auto dtxt = read_blk();
    auto ddat = read_blk();
    auto extr = read_blk();

    Reader mr{meta.data(), meta.size(), 0}, cr{ctrl.data(), ctrl.size(), 0};
    size_t p_dgen = 0, p_dtxt = 0, p_ddat = 0, p_extr = 0;

    int out_fd = open_root_dir(out_dir);
    uint64_t written_total = 0;
    for (size_t i = 0, n = mr.uvar(); i < n; ++i) mkdir_confined(out_fd, mr.str());

    auto read_old = [&]() {
        uint64_t idx = mr.uvar();
        require(idx < old_files.size());
        return read_file(old_files[size_t(idx)]);
    };

    for (size_t fi = 0, nf = mr.uvar(); fi < nf; ++fi) {
        std::string rel = mr.str();
        uint16_t mode = uint16_t(mr.uvar());
        uint8_t type = mr.u8();

        if (type == 3) {
            symlink_confined(out_fd, rel, mr.str());
        } else if (type == 0) {
            auto od = read_old();
            write_confined(out_fd, rel, od.data(), od.size(), mode, written_total, max_bytes);
        } else if (type == 2) {
            uint64_t nsz = mr.uvar();
            require_limit(nsz <= max_bytes);
            require_range(p_extr, nsz, extr.size());
            write_confined(out_fd, rel, extr.data() + p_extr, size_t(nsz), mode, written_total, max_bytes);
            p_extr += size_t(nsz);
        } else if (type == 1) {
            auto od = read_old();
            uint64_t nsz = mr.uvar();
            size_t clen = mr.uvar();
            require_limit(nsz <= max_bytes);
            auto ops = read_ops(cr, clen);
            std::vector<uint8_t> out((size_t)nsz);
            apply_diff(od.data(), od.size(), out.data(), out.size(), ops,
                       dgen.data(), dgen.size(), p_dgen, extr.data(), extr.size(), p_extr, false);
            write_confined(out_fd, rel, out.data(), out.size(), mode, written_total, max_bytes);
        } else if (type == 4) {
            // ZIP / omni.ja
            auto od = read_old();
            require(od.size() >= 22);
            uint8_t lflags = mr.u8();
            int layout = lflags & 1;
            bool mid_eocd = (lflags & 2) != 0;
            uint32_t preload = layout ? uint32_t(mr.uvar()) : 0;
            uint64_t nent_u64 = mr.uvar();
            require_limit(nent_u64 <= max_bytes);
            size_t nent = size_t(nent_u64);

            // Parse old CD
            size_t oeocd = od.size() - 22;
            uint16_t oent = ru16(od.data() + oeocd + 10);
            uint32_t ocd_off = ru32(od.data() + oeocd + 16);
            require(ocd_off <= od.size());
            struct ZE {
                std::string name;
                uint16_t vm, vn, fl, mt, tm, dt, ia;
                uint32_t crc, csz, usz, ea, lhoff;
                std::vector<uint8_t> data;
            };
            std::vector<ZE> old_z(oent);
            size_t p = ocd_off;
            for (uint16_t i = 0; i < oent; ++i) {
                require_range(p, 46, od.size());
                auto& e = old_z[i];
                e.vm = ru16(od.data() + p + 4); e.vn = ru16(od.data() + p + 6);
                e.fl = ru16(od.data() + p + 8); e.mt = ru16(od.data() + p + 10);
                e.tm = ru16(od.data() + p + 12); e.dt = ru16(od.data() + p + 14);
                e.crc = ru32(od.data() + p + 16); e.csz = ru32(od.data() + p + 20);
                e.usz = ru32(od.data() + p + 24);
                uint16_t nl = ru16(od.data() + p + 28), el = ru16(od.data() + p + 30), cl = ru16(od.data() + p + 32);
                require_range(p + 46, size_t(nl) + el + cl, od.size());
                e.ia = ru16(od.data() + p + 36); e.ea = ru32(od.data() + p + 38);
                e.lhoff = ru32(od.data() + p + 42);
                e.name.assign(reinterpret_cast<const char*>(od.data() + p + 46), nl);
                p += 46 + nl + el + cl;
            }

            std::vector<ZE> new_z(nent);
            int64_t prev_oi = -1;
            size_t cd_sz = 0, data_tot = 0;
            for (size_t i = 0; i < nent; ++i) {
                uint8_t st = mr.u8();
                auto& e = new_z[i];
                if (st == 0) {
                    int64_t oi = prev_oi + 1 + mr.svar();
                    require(oi >= 0 && size_t(oi) < old_z.size());
                    prev_oi = oi;
                    const auto& oe = old_z[size_t(oi)];
                    e = oe;
                    size_t doff = size_t(oe.lhoff) + 30 + oe.name.size();
                    require_range(doff, oe.csz, od.size());
                    e.data.assign(od.data() + doff, od.data() + doff + oe.csz);
                } else if (st == 1) {
                    int64_t oi = prev_oi + 1 + mr.svar();
                    require(oi >= 0 && size_t(oi) < old_z.size());
                    prev_oi = oi;
                    const auto& oe = old_z[size_t(oi)];
                    e.name = oe.name;
                    e.vm = uint16_t(mr.uvar()); e.vn = uint16_t(mr.uvar());
                    e.fl = uint16_t(mr.uvar()); e.mt = uint16_t(mr.uvar());
                    e.tm = uint16_t(mr.uvar()); e.dt = uint16_t(mr.uvar());
                    e.ia = uint16_t(mr.uvar()); e.ea = uint32_t(mr.uvar());
                    e.crc = uint32_t(mr.uvar()); e.csz = uint32_t(mr.uvar()); e.usz = uint32_t(mr.uvar());
                    require_limit(e.csz <= max_bytes);
                    auto ops = read_ops(cr, mr.uvar());
                    e.data.resize(e.csz);
                    size_t odoff = size_t(oe.lhoff) + 30 + oe.name.size();
                    require_range(odoff, oe.csz, od.size());
                    apply_diff(od.data() + odoff, oe.csz, e.data.data(), e.data.size(), ops,
                               dgen.data(), dgen.size(), p_dgen, extr.data(), extr.size(), p_extr, false);
                } else {
                    e.name = mr.str();
                    e.vm = uint16_t(mr.uvar()); e.vn = uint16_t(mr.uvar());
                    e.fl = uint16_t(mr.uvar()); e.mt = uint16_t(mr.uvar());
                    e.tm = uint16_t(mr.uvar()); e.dt = uint16_t(mr.uvar());
                    e.ia = uint16_t(mr.uvar()); e.ea = uint32_t(mr.uvar());
                    e.crc = uint32_t(mr.uvar()); e.csz = uint32_t(mr.uvar()); e.usz = uint32_t(mr.uvar());
                    require_range(p_extr, e.csz, extr.size());
                    e.data.assign(extr.data() + p_extr, extr.data() + p_extr + e.csz);
                    p_extr += e.csz;
                }
                cd_sz += 46 + e.name.size();
                data_tot += 30 + e.name.size() + e.csz;
            }

            uint32_t cd_off = layout ? 4 : uint32_t(data_tot);
            uint32_t lh_cur = layout ? uint32_t(4 + cd_sz + (mid_eocd ? 22 : 0)) : 0;
            for (auto& e : new_z) { e.lhoff = lh_cur; lh_cur += uint32_t(30 + e.name.size() + e.csz); }

            uint8_t eocd_buf[22] = {};
            memcpy(eocd_buf, "PK\x05\x06", 4);
            wu16(eocd_buf + 8, uint16_t(nent)); wu16(eocd_buf + 10, uint16_t(nent));
            wu32(eocd_buf + 12, uint32_t(cd_sz)); wu32(eocd_buf + 16, cd_off);

            std::vector<uint8_t> out;
            require_limit(data_tot <= max_bytes && cd_sz <= max_bytes - data_tot);
            out.reserve(data_tot + cd_sz + 48);
            auto emit_cd = [&]() {
                for (const auto& e : new_z) {
                    size_t p0 = out.size(); out.resize(p0 + 46);
                    uint8_t* q = out.data() + p0;
                    memcpy(q, "PK\x01\x02", 4);
                    wu16(q+4, e.vm); wu16(q+6, e.vn); wu16(q+8, e.fl); wu16(q+10, e.mt);
                    wu16(q+12, e.tm); wu16(q+14, e.dt); wu32(q+16, e.crc); wu32(q+20, e.csz);
                    wu32(q+24, e.usz); wu16(q+28, uint16_t(e.name.size()));
                    wu16(q+30, 0); wu16(q+32, 0); wu16(q+34, 0);
                    wu16(q+36, e.ia); wu32(q+38, e.ea); wu32(q+42, e.lhoff);
                    out.insert(out.end(), e.name.begin(), e.name.end());
                }
            };
            auto emit_lh = [&]() {
                for (const auto& e : new_z) {
                    size_t p0 = out.size(); out.resize(p0 + 30);
                    uint8_t* q = out.data() + p0;
                    memcpy(q, "PK\x03\x04", 4);
                    wu16(q+4, e.vn); wu16(q+6, e.fl); wu16(q+8, e.mt);
                    wu16(q+10, e.tm); wu16(q+12, e.dt); wu32(q+14, e.crc);
                    wu32(q+18, e.csz); wu32(q+22, e.usz); wu16(q+26, uint16_t(e.name.size())); wu16(q+28, 0);
                    out.insert(out.end(), e.name.begin(), e.name.end());
                    out.insert(out.end(), e.data.begin(), e.data.end());
                }
            };
            if (layout) {
                out.resize(4); wu32(out.data(), preload);
                emit_cd();
                if (mid_eocd) out.insert(out.end(), eocd_buf, eocd_buf + 22);
                emit_lh();
                out.insert(out.end(), eocd_buf, eocd_buf + 22);
            } else {
                emit_lh();
                emit_cd();
                out.insert(out.end(), eocd_buf, eocd_buf + 22);
            }
            write_confined(out_fd, rel, out.data(), out.size(), mode, written_total, max_bytes);
        } else if (type == 5) {
            // ELF64 AArch64 smart diff
            auto od = read_old();
            require(od.size() >= 64);
            // Parse old non-NOBITS sections sorted by sh_offset
            struct OSec { uint64_t addr, offset, size; };
            std::vector<OSec> old_fsecs;
            uint64_t oshoff = ru64(od.data() + 40);
            uint16_t oshent = ru16(od.data() + 58), oshnum = ru16(od.data() + 60);
            require(oshent >= 64);
            require_range(oshoff, uint64_t(oshnum) * oshent, od.size());
            for (uint16_t i = 0; i < oshnum; ++i) {
                const uint8_t* h = od.data() + oshoff + uint64_t(i) * oshent;
                uint32_t tp = ru32(h + 4);
                uint64_t so = ru64(h + 24);
                uint64_t sz = ru64(h + 32);
                if (tp != 8 && sz > 0) {
                    require_range(so, sz, od.size());
                    old_fsecs.push_back({ru64(h + 16), so, sz});
                }
            }
            std::sort(old_fsecs.begin(), old_fsecs.end(), [](const auto& a, const auto& b) { return a.offset < b.offset; });

            uint64_t new_fsz_u64 = mr.uvar();
            require_limit(new_fsz_u64 <= max_bytes);
            size_t new_fsz = size_t(new_fsz_u64);
            AddrMap M, S;
            for (size_t i = 0, nfb = mr.uvar(); i < nfb; ++i) {
                uint64_t ova = mr.uvar(), osz = mr.uvar();
                int64_t d = mr.svar();
                M.add_sec(ova, osz, d);
            }
            M.finalize_secs();

            uint64_t nsec_u64 = mr.uvar();
            require_limit(nsec_u64 <= max_bytes);
            size_t nsec = size_t(nsec_u64);
            struct NSec { uint64_t off, sz, addr; uint8_t fl, kind; int old_i; std::vector<CopyOp> ops; };
            std::vector<NSec> nsecs(nsec);
            int relr_idx = -1, eh_idx = -1;
            for (size_t i = 0; i < nsec; ++i) {
                auto& s = nsecs[i];
                s.off = mr.uvar(); s.sz = mr.uvar(); s.addr = mr.uvar();
                s.fl = mr.u8(); s.kind = mr.u8();
                s.old_i = int(mr.uvar()) - 1;
                require_range(s.off, s.sz, new_fsz);
                require(s.kind == 4 || s.kind == 7 || (s.old_i >= 0 && size_t(s.old_i) < old_fsecs.size()));
                if (s.fl & 2) relr_idx = int(i);
                if (s.fl & 4) eh_idx = int(i);
                if (s.kind != 4 && s.kind != 7) {
                    s.ops = read_ops(cr, mr.uvar());
                    if ((s.fl & 1) && s.old_i >= 0) {
                        const auto& os = old_fsecs[s.old_i];
                        for (const auto& op : s.ops)
                            M.add_fine(os.addr + op.old_off, op.dlen, int64_t(s.addr + op.new_off) - int64_t(os.addr + op.old_off));
                    }
                    if (s.kind == 5 && s.old_i >= 0) {
                        S.add_sec(0, old_fsecs[s.old_i].size, 0);
                        S.finalize_secs();
                        for (const auto& op : s.ops) S.add_fine(op.old_off, op.dlen, int64_t(op.new_off) - int64_t(op.old_off));
                        S.finalize_fine();
                    }
                }
            }
            M.finalize_fine();

            uint64_t new_gaps_sz_u64 = mr.uvar();
            require(new_gaps_sz_u64 <= new_fsz);
            size_t new_gaps_sz = size_t(new_gaps_sz_u64);
            auto gap_ops = read_ops(cr, mr.uvar());

            std::vector<uint8_t> out(new_fsz, 0);

            // Group A: kind 0, 5, 7
            for (const auto& s : nsecs) {
                if (s.kind == 7) {
                    require_range(p_extr, s.sz, extr.size());
                    memcpy(out.data() + s.off, extr.data() + p_extr, s.sz);
                    p_extr += s.sz;
                } else if (s.kind == 0 || s.kind == 5) {
                    const auto& os = old_fsecs[s.old_i];
                    apply_diff(od.data() + os.offset, os.size, out.data() + s.off, s.sz, s.ops,
                               dgen.data(), dgen.size(), p_dgen, extr.data(), extr.size(), p_extr, false);
                }
            }
            // Decode new .relr.dyn
            std::vector<uint64_t> new_relocs;
            if (relr_idx >= 0) new_relocs = decode_relr(out.data() + nsecs[relr_idx].off, nsecs[relr_idx].sz);

            // Group B: kind 1 (.text)
            for (const auto& s : nsecs) {
                if (s.kind != 1) continue;
                const auto& os = old_fsecs[s.old_i];
                std::vector<uint8_t> pred(s.sz, 0);
                predict_arm64(od.data() + os.offset, os.addr, pred.data(), s.addr, s.ops, M);
                apply_diff(pred.data(), pred.size(), out.data() + s.off, s.sz, s.ops,
                           dtxt.data(), dtxt.size(), p_dtxt, extr.data(), extr.size(), p_extr, true);
            }
            // Group C: kind 2 (relr data)
            for (const auto& s : nsecs) {
                if (s.kind != 2) continue;
                const auto& os = old_fsecs[s.old_i];
                std::vector<uint8_t> pred(s.sz, 0);
                for (const auto& op : s.ops) {
                    if (!op.dlen) continue;
                    require_range(op.old_off, op.dlen, os.size);
                    require_range(op.new_off, op.dlen, pred.size());
                    memcpy(pred.data() + op.new_off, od.data() + os.offset + op.old_off, op.dlen);
                    uint64_t ss = s.addr + op.new_off, se = ss + op.dlen;
                    auto it = std::lower_bound(new_relocs.begin(), new_relocs.end(), ss);
                    while (it != new_relocs.end() && *it + 8 <= se) {
                        size_t r = size_t(*it - ss);
                        wu64(pred.data() + op.new_off + r, M.map(ru64(od.data() + os.offset + op.old_off + r)));
                        ++it;
                    }
                }
                apply_diff(pred.data(), pred.size(), out.data() + s.off, s.sz, s.ops,
                           ddat.data(), ddat.size(), p_ddat, extr.data(), extr.size(), p_extr, true);
            }
            // Group D: kind 3 (.eh_frame)
            for (const auto& s : nsecs) {
                if (s.kind != 3) continue;
                const auto& os = old_fsecs[s.old_i];
                std::vector<uint8_t> pred(s.sz, 0);
                auto old_fdes = parse_fdes(od.data() + os.offset, os.size);
                for (const auto& op : s.ops) {
                    if (!op.dlen) continue;
                    require_range(op.old_off, op.dlen, os.size);
                    require_range(op.new_off, op.dlen, pred.size());
                    memcpy(pred.data() + op.new_off, od.data() + os.offset + op.old_off, op.dlen);
                    auto it = std::lower_bound(old_fdes.begin(), old_fdes.end(), op.old_off);
                    while (it != old_fdes.end() && *it + 12 <= op.old_off + op.dlen) {
                        size_t oo = *it, no = op.new_off + (oo - op.old_off);
                        uint64_t ocie = os.addr + oo + 4 - ru32(od.data() + os.offset + oo + 4);
                        wu32(pred.data() + no + 4, uint32_t((s.addr + no + 4) - M.map(ocie)));
                        uint64_t opc = uint64_t(int64_t(os.addr + oo + 8) + ri32(od.data() + os.offset + oo + 8));
                        wi32(pred.data() + no + 8, int32_t(int64_t(M.map(opc)) - int64_t(s.addr + no + 8)));
                        ++it;
                    }
                }
                apply_diff(pred.data(), pred.size(), out.data() + s.off, s.sz, s.ops,
                           ddat.data(), ddat.size(), p_ddat, extr.data(), extr.size(), p_extr, true);
            }
            // Kind 4 (.eh_frame_hdr regeneration)
            for (const auto& s : nsecs) {
                if (s.kind != 4) continue;
                require(eh_idx >= 0);
                const auto& eh = nsecs[eh_idx];
                auto fdes = parse_fdes(out.data() + eh.off, eh.sz);
                std::vector<std::pair<int32_t, int32_t>> tbl;
                tbl.reserve(fdes.size());
                for (size_t fo : fdes) {
                    int64_t pc = int64_t(eh.addr + fo + 8) + ri32(out.data() + eh.off + fo + 8);
                    tbl.push_back({int32_t(pc - int64_t(s.addr)), int32_t(int64_t(eh.addr + fo) - int64_t(s.addr))});
                }
                std::sort(tbl.begin(), tbl.end());
                require(s.sz >= 12 + tbl.size() * 8);
                uint8_t* q = out.data() + s.off;
                q[0] = 1; q[1] = 0x1b; q[2] = 0x03; q[3] = 0x3b;
                wi32(q + 4, int32_t(int64_t(eh.addr) - int64_t(s.addr + 4)));
                wi32(q + 8, int32_t(tbl.size()));
                for (size_t j = 0; j < tbl.size(); ++j) {
                    wi32(q + 12 + j * 8, tbl[j].first);
                    wi32(q + 12 + j * 8 + 4, tbl[j].second);
                }
            }
            // Group E: kind 6 (.symtab)
            for (const auto& s : nsecs) {
                if (s.kind != 6) continue;
                const auto& os = old_fsecs[s.old_i];
                std::vector<uint8_t> pred(s.sz, 0);
                for (const auto& op : s.ops) {
                    if (!op.dlen) continue;
                    require_range(op.old_off, op.dlen, os.size);
                    require_range(op.new_off, op.dlen, pred.size());
                    memcpy(pred.data() + op.new_off, od.data() + os.offset + op.old_off, op.dlen);
                    if ((op.old_off % 24) || (op.new_off % 24)) continue;
                    for (size_t k = 0; k + 24 <= op.dlen; k += 24) {
                        const uint8_t* oe = od.data() + os.offset + op.old_off + k;
                        uint8_t* pe = pred.data() + op.new_off + k;
                        uint32_t on = ru32(oe);
                        if (on) wu32(pe, uint32_t(S.map(on)));
                        uint16_t sh = ru16(oe + 6);
                        uint64_t ov = ru64(oe + 8);
                        if (ov && sh && sh < 0xFF00) wu64(pe + 8, M.map(ov));
                    }
                }
                apply_diff(pred.data(), pred.size(), out.data() + s.off, s.sz, s.ops,
                           ddat.data(), ddat.size(), p_ddat, extr.data(), extr.size(), p_extr, true);
            }
            // Gaps
            std::vector<uint8_t> old_gaps;
            {
                size_t cur = 0;
                for (const auto& os : old_fsecs) {
                    if (os.offset > cur) old_gaps.insert(old_gaps.end(), od.data() + cur, od.data() + os.offset);
                    cur = size_t(os.offset + os.size);
                }
                if (cur < od.size()) old_gaps.insert(old_gaps.end(), od.data() + cur, od.data() + od.size());
            }
            std::vector<uint8_t> new_gaps(new_gaps_sz);
            apply_diff(old_gaps.data(), old_gaps.size(), new_gaps.data(), new_gaps.size(), gap_ops,
                       dgen.data(), dgen.size(), p_dgen, extr.data(), extr.size(), p_extr, false);
            {
                size_t cur = 0, gp = 0;
                for (const auto& s : nsecs) {
                    require(s.off >= cur);
                    if (s.off > cur) {
                        size_t gl = size_t(s.off - cur);
                        require_range(gp, gl, new_gaps.size());
                        memcpy(out.data() + cur, new_gaps.data() + gp, gl);
                        gp += gl;
                    }
                    cur = size_t(s.off + s.sz);
                }
                if (cur < new_fsz) {
                    size_t gl = new_fsz - cur;
                    require_range(gp, gl, new_gaps.size());
                    memcpy(out.data() + cur, new_gaps.data() + gp, gl);
                }
            }
            write_confined(out_fd, rel, out.data(), out.size(), mode, written_total, max_bytes);
        } else {
            return 1;
        }
    }
    close(out_fd);
    return 0;
}
