// Dated 01-09 fallback unpacker for Android: HPatch (HDiffPatch 5.1.3) + liblzma (XZ Utils 5.8.5), integers only.
#include "bytes.h"
#include "tree.h"

#include <lzma.h>
#include "libHDiffPatch/HPatch/patch.h"

int32_t nomon_run() {
    const Range patch_range{1, 0, (uint64_t)nomon_input_len(1)};
    if (patch_range.size == 0 || load(patch_range.part(0, 1))[0] != 0) {
        (void)read_tree(1);
        copy_out(patch_range);
        return 0;
    }
    const Bytes patch_bytes = load(patch_range);
    BufR in(patch_bytes);
    (void)in.u8();
    const size_t new_size = in.size(), diff_size = in.size();
    const size_t comp_size = in.n - in.pos;
    const uint8_t* comp_data = in.slice(comp_size);

    Bytes raw_diff(diff_size);
    if (diff_size > 0) {
        uint64_t mem_limit = 1ULL << 30;
        size_t in_pos = 0, out_pos = 0;
        const lzma_ret r = lzma_stream_buffer_decode(&mem_limit, 0, nullptr, comp_data, &in_pos, comp_size,
                                                     raw_diff.data(), &out_pos, diff_size);
        if (r != LZMA_OK || in_pos != comp_size || out_pos != diff_size) die("broken fallback LZMA stream");
    } else if (comp_size != 0) {
        die("unexpected trailing bytes");
    }

    const Bytes old_bytes = load({0, 0, (uint64_t)nomon_input_len(0)});
    Bytes out(new_size);
    if (!patch(out.data(), out.data() + out.size(),
               old_bytes.data(), old_bytes.data() + old_bytes.size(),
               raw_diff.data(), raw_diff.data() + raw_diff.size())) {
        die("HPatch rejected diff");
    }
    write_out(out);
    return 0;
}
