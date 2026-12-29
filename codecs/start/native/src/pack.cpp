// The packer: old tree and new tree in, patch out.
#include "compress.h"
#include "likeness.h"
#include "pack_elf.h"
#include "zip.h"

#include <optional>

namespace {

bool same_bytes(const Range& a, const Range& b) {
    bool same = a.size == b.size;
    if (same) for_pieces(a, [&](uint64_t at, const Bytes& piece) { return same = piece == load(b.part(at, piece.size())); });
    return same;
}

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

void pack_changed(const std::string& path, const Range& old, const Range& now, Patch& patch) {
    BufW& meta = patch.st[ST_META];
    auto start = [&](FileOp op) {
        meta.u8(op);
        meta.str(path);
    };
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

// `old` is the file that `f` came from, under whatever path, or nothing.
void pack_file(const TreeFile& f, const TreeFile* old, Patch& patch) {
    BufW& meta = patch.st[ST_META];
    meta.str(f.path);
    if (!old) {
        meta.u8(OP_NEW);
        meta.uvar(f.body.size);
        const Bytes data = load(f.body);
        patch.st[ST_FILES].bytes(data.data(), data.size());
    } else if (same_bytes(old->body, f.body)) {
        meta.u8(OP_SAME);
        meta.str(old->path);
    } else {
        pack_changed(old->path, old->body, f.body, patch);
    }
}

// The old file that a new file came from: the one of its path, else the one that is most like it.
class Origins {
    const std::vector<TreeFile>& old;
    std::map<std::string, const TreeFile*> by_path;
    std::optional<Likeness> likeness;  // made for the first file whose path is new

public:
    explicit Origins(const std::vector<TreeFile>& old) : old(old) {
        for (const TreeFile& f : old) by_path[f.path] = &f;
    }

    const TreeFile* of(const TreeFile& f) {
        const auto found = by_path.find(f.path);
        if (found != by_path.end()) return found->second;
        if (!likeness) likeness.emplace(old);
        const int64_t like = likeness->best(f.body);
        return like < 0 ? nullptr : &old[(size_t)like];
    }
};

}  // namespace

int32_t nomon_run() {
    const std::vector<TreeFile> old = read_tree(0), now = read_tree(1);
    Origins origins(old);
    Patch patch;
    patch.st[ST_META].uvar(now.size());
    for (const TreeFile& f : now) pack_file(f, origins.of(f), patch);
    patch.text.bits.finish();
    patch.st[ST_TEXT_MISS].d = std::move(patch.text.bits.out);

    BufW out;
    out.u8(PATCH);
    for (int i = 0; i < STREAMS; ++i) {
        const Bytes& raw = patch.st[i].d;
        if (i == ST_TEXT_MISS) write_blob(raw.size(), STORED, raw, out);  // coded already
        else Compressor(raw, i == ST_TEXT_WORD || i == ST_TEXT_EXTRA).write(out);
        patch.st[i] = {};
    }
    // The runner refuses a patch that is longer than the new tree.
    const Range tree{1, 0, (uint64_t)nomon_input_len(1)};
    if (out.d.size() <= tree.size) write_out(out.d);
    else copy_out(tree);
    return 0;
}
