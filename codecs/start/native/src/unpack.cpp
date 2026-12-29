// The unpacker: old tree and patch in, new tree out.
#include "unpack_elf.h"
#include "zip.h"

namespace {

Bytes unpack_zip(const Zip& old, Streams& s) {
    enum : uint8_t { SAME, CORRECTED, NEW };
    BufR& meta = s.st[ST_META];
    BufW out;
    const size_t size = meta.size(), frame_size = meta.size();
    out.d.reserve(size);
    const Bytes frame = s.read_plain(zip_frame(old), frame_size, ST_ZIP);
    BufR rest(frame);
    std::vector<uint32_t> headers(meta.size());
    const size_t end = meta.size();
    for (size_t k = 0; k < headers.size(); ++k) {
        const size_t gap = meta.size();
        out.bytes(rest.slice(gap), gap);
        const size_t i = k + (size_t)meta.svar();
        if (i >= headers.size()) die("unknown entry");
        headers[i] = (uint32_t)out.d.size();
        const uint8_t* h = rest.slice(30);
        const size_t names = (size_t)rd16(h + 26) + rd16(h + 28);
        out.bytes(h, 30);
        out.bytes(rest.slice(names), names);

        const uint8_t how = meta.u8();
        const size_t length = meta.size();
        if (how == NEW) {
            out.bytes(s.st[ST_ZIP].slice(length), length);
            continue;
        }
        const size_t from = meta.size();
        if (from >= old.entries.size()) die("unknown old entry");
        Bytes data = load(old.data(old.entries[from]));
        if (how == CORRECTED) data = s.read_plain(data, length, ST_ZIP);
        out.bytes(data.data(), data.size());
    }
    out.bytes(frame.data() + rest.pos, frame.size() - rest.pos);

    // The directory says where the local headers are.
    BufR all(out.d);
    all.pos = std::min(end, all.n);
    size_t at = rd32(all.slice(22) + 16);
    for (uint32_t header : headers) {
        all.pos = std::min(at, all.n);
        const uint8_t* record = all.slice(46);
        wr32(&out.d[at + 42], header);
        at += 46 + (size_t)rd16(record + 28) + rd16(record + 30) + rd16(record + 32);
    }
    return std::move(out.d);
}

void write_header(const std::string& path, uint64_t size) {
    const std::string h = path + '\0' + std::to_string(size) + '\n';
    write_out((const uint8_t*)h.data(), h.size());
}

void write_file(const std::string& path, const Bytes& data) {
    write_header(path, data.size());
    write_out(data);
}

void unpack_changed(uint8_t op, const std::string& path, const Range& old, Streams& s, TextDecoder& text) {
    Zip zip;
    Elf elf;
    if (op == OP_PLAIN) {
        const size_t size = s.st[ST_META].size();
        write_file(path, s.read_plain(load(old), size));
    } else if (op == OP_ZIP && read_zip(old, zip)) {
        write_file(path, unpack_zip(zip, s));
    } else if (op == OP_ELF && read_elf(old, elf)) {
        write_file(path, ElfUnpacker(s, text, std::move(elf)).run());
    } else {
        die("the patch does not fit the old file");
    }
}

}  // namespace

int32_t nomon_run() {
    const Range patch{1, 0, (uint64_t)nomon_input_len(1)};
    if (patch.size == 0 || load(patch.part(0, 1))[0] != PATCH) {
        (void)read_tree(1);  // ends the run if this is no tree either
        copy_out(patch);
        return 0;
    }
    std::map<std::string, Range> old;
    for (const TreeFile& f : read_tree(0)) old[f.path] = f.body;
    Streams s(load(patch));
    TextDecoder text{{}, {s.data[ST_TEXT_MISS].data(), s.data[ST_TEXT_MISS].size()}};
    BufR& meta = s.st[ST_META];
    for (size_t files = meta.size(); files > 0; --files) {
        const std::string path = meta.str();
        const uint8_t op = meta.u8();
        if (op == OP_NEW) {
            const size_t size = meta.size();
            write_header(path, size);
            write_out(s.st[ST_FILES].slice(size), size);
            continue;
        }
        const auto from = old.find(meta.str());
        if (from == old.end()) die("missing old file");
        if (op != OP_SAME) {
            unpack_changed(op, path, from->second, s, text);
            continue;
        }
        write_header(path, from->second.size);
        copy_out(from->second);
    }
    return 0;
}
