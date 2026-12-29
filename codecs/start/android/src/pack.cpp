// The Android start-line packer: old tree and new tree in, patch out.
#include "compress.h"
#include "likeness.h"
#include "pack_dex.h"
#include "zip.h"

#include <optional>

namespace {

constexpr uint64_t MAX_DEX_POOL = 24ULL << 20;

bool same_bytes(const Range& a, const Range& b) {
    bool same = a.size == b.size;
    if (same) for_pieces(a, [&](uint64_t at, const Bytes& piece) { return same = piece == load(b.part(at, piece.size())); });
    return same;
}

bool looks_dex(const Range& r) {
    return r.size >= 0x70 && r.size <= (uint64_t)INT32_MAX && memcmp(load(r.part(0, 5)).data(), "dex\n0", 5) == 0;
}

struct OldDexPool {
    std::vector<uint32_t> file_idx;
    std::vector<DexFile> parsed;
    std::vector<uint8_t> unchanged;
    std::map<std::string, uint32_t> by_path;

    OldDexPool(const std::vector<TreeFile>& old, const std::vector<TreeFile>& now) {
        std::map<std::string, Range> now_by_path;
        for (const TreeFile& nf : now) now_by_path[nf.path] = nf.body;
        uint64_t total = 0;
        for (uint32_t i = 0; i < old.size() && parsed.size() < MAX_DEX_SHARDS; ++i) {
            if (!looks_dex(old[i].body) || total + old[i].body.size > (128ULL << 20)) continue;
            auto nit = now_by_path.find(old[i].path);
            const bool is_same = nit != now_by_path.end() && same_bytes(old[i].body, nit->second);
            DexFile df;
            if (parse_dex_fast(load(old[i].body), df)) {
                total += df.raw.size();
                by_path[old[i].path] = (uint32_t)parsed.size();
                file_idx.push_back(i);
                unchanged.push_back(is_same ? 1 : 0);
                parsed.push_back(std::move(df));
            }
        }
    }

    // Origin shard first, then changed sibling DEX shards up to MAX_DEX_POOL so spilled/merged classes match across shards.
    std::vector<uint32_t> select_for(const std::string& origin_path, std::vector<OldDexRef>& refs) const {
        std::vector<uint32_t> chosen;
        uint64_t used = 0;
        auto add_id = [&](uint32_t id, bool require_changed) {
            if (require_changed && unchanged[id]) return;
            for (uint32_t c : chosen) if (c == id) return;
            if (!chosen.empty() && used + parsed[id].raw.size() > MAX_DEX_POOL) return;
            chosen.push_back(id);
            used += parsed[id].raw.size();
            for (const LogicalDex& p : parsed[id].parts) refs.push_back({&parsed[id], &p});
        };
        if (auto it = by_path.find(origin_path); it != by_path.end()) add_id(it->second, false);
        for (uint32_t id = 0; id < parsed.size() && chosen.size() < 6; ++id) add_id(id, true);
        return chosen;
    }
};

void pack_zip(const Zip& old, const Zip& now, Patch& patch) {
    enum : uint8_t { SAME, CORRECTED, NEW };
    BufW& meta = patch.st[ST_META];
    const Bytes frame = zip_frame(now);
    meta.uvar(now.file.size);
    meta.uvar(frame.size());
    patch.write_plain(zip_frame(old), frame, ST_ZIP);
    meta.uvar(now.entries.size());
    meta.uvar(now.end);

    std::map<std::string, uint32_t> old_index;
    for (uint32_t i = 0; i < old.entries.size(); ++i) old_index[old.entries[i].name] = i;
    uint64_t at = 0;
    for (size_t k = 0; k < now.order.size(); ++k) {
        const ZipEntry& e = now.entries[now.order[k]];
        meta.uvar(e.header - at);
        meta.svar((int64_t)now.order[k] - (int64_t)k);
        at = (uint64_t)e.data + e.size;

        const auto found = old_index.find(e.name);
        const ZipEntry* was = found == old_index.end() ? nullptr : &old.entries[found->second];
        const bool same = was && same_bytes(old.data(*was), now.data(e));
        const bool plain = was && was->method == 0 && e.method == 0 && was->size > 0 && e.size > 0;
        meta.u8(same ? SAME : plain ? CORRECTED : NEW);
        meta.uvar(e.size);
        if (same || plain) meta.uvar(found->second);
        if (same) continue;
        const Bytes data = load(now.data(e));
        if (plain) patch.write_plain(load(old.data(*was)), data, ST_ZIP);
        else patch.st[ST_ZIP].bytes(data.data(), data.size());
    }
}

void pack_changed(const std::string& path, const Range& old, const Range& now, const OldDexPool& dex_pool,
                  Patch& patch) {
    BufW& meta = patch.st[ST_META];
    auto start = [&](FileOp op) {
        meta.u8(op);
        meta.str(path);
    };
    if (!dex_pool.parsed.empty() && looks_dex(now)) {
        DexFile new_dex;
        if (parse_dex(load(now), new_dex)) {
            std::vector<OldDexRef> refs;
            std::vector<uint32_t> shard_ids = dex_pool.select_for(path, refs);
            if (!refs.empty()) {
                start(OP_DEX);
                DexPacker(patch, new_dex, refs).run(shard_ids);
                return;
            }
        }
    }
    Zip old_zip, new_zip;
    Elf old_elf, new_elf;
    if (read_zip(old, old_zip) && read_zip(now, new_zip)) {
        start(OP_ZIP);
        pack_zip(old_zip, new_zip, patch);
    } else if (read_elf(old, old_elf) && read_elf(now, new_elf)) {
        start(OP_ELF);
        ElfPacker(patch, std::move(old_elf), new_elf).run();
    } else {
        start(OP_PLAIN);
        meta.uvar(now.size);
        patch.write_plain(load(old), load(now));
    }
}

class Origins {
    const std::vector<TreeFile>& old;
    std::map<std::string, const TreeFile*> by_path;
    std::optional<Likeness> likeness;

public:
    explicit Origins(const std::vector<TreeFile>& old_files) : old(old_files) {
        for (const TreeFile& f : old) by_path[f.path] = &f;
    }

    const TreeFile* of(const TreeFile& f, const OldDexPool& dex_pool) {
        const auto found = by_path.find(f.path);
        if (found != by_path.end()) return found->second;
        if (!likeness) likeness.emplace(old);
        const int64_t like = likeness->best(f.body);
        if (like >= 0) return &old[(size_t)like];
        if (!dex_pool.file_idx.empty() && looks_dex(f.body)) return &old[dex_pool.file_idx[0]];
        return nullptr;
    }
};

}  // namespace

int32_t nomon_run() {
    const std::vector<TreeFile> old = read_tree(0), now = read_tree(1);
    OldDexPool dex_pool(old, now);
    Origins origins(old);
    Patch patch;
    patch.st[ST_META].uvar(now.size());
    patch.st[ST_DEX_META].uvar(dex_pool.file_idx.size());
    for (uint32_t idx : dex_pool.file_idx) patch.st[ST_DEX_META].str(old[idx].path);

    for (const TreeFile& f : now) {
        BufW& meta = patch.st[ST_META];
        meta.str(f.path);
        const TreeFile* was = origins.of(f, dex_pool);
        if (!was) {
            meta.u8(OP_NEW);
            meta.uvar(f.body.size);
            const Bytes data = load(f.body);
            patch.st[ST_FILES].bytes(data.data(), data.size());
        } else if (same_bytes(was->body, f.body)) {
            meta.u8(OP_SAME);
            meta.str(was->path);
        } else {
            pack_changed(was->path, was->body, f.body, dex_pool, patch);
        }
    }
    patch.text.bits.finish();
    patch.st[ST_TEXT_MISS].d = std::move(patch.text.bits.out);

    BufW out;
    out.u8(PATCH);
    for (int i = 0; i < STREAMS; ++i) {
        const Bytes& raw = patch.st[i].d;
        if (i == ST_TEXT_MISS) write_blob(raw.size(), STORED, raw, out);
        else Compressor(raw, stream_align(i)).write(out);
        patch.st[i] = {};
    }
    const Range tree{1, 0, (uint64_t)nomon_input_len(1)};
    if (out.d.size() <= tree.size) write_out(out.d);
    else copy_out(tree);
    return 0;
}
