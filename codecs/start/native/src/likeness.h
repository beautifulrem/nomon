#pragma once
// Finds the old file that a new file came from when no old file has its path. Real trees carry version numbers and
// hashes in their paths (docs/formats.md, section 4), so a path that is gone says little. As git does for renames,
// both sides are sampled and the old file that shares the most samples wins.
#include "match.h"
#include "sort.h"
#include "tree.h"

class Likeness {
    static constexpr size_t WINDOW = 16, OWNERS = 8;
    static constexpr size_t MOST = 1 << 22;  // samples that are kept, whatever the content
    struct Sample {
        uint32_t key, file;
        bool operator<(const Sample& o) const { return key != o.key ? key < o.key : file < o.file; }
        bool operator==(const Sample& o) const { return key == o.key && file == o.file; }
    };
    std::vector<Sample> samples;  // of all old files, in order
    uint32_t shift = 60;          // one place in 2^(64 - shift) is a sample

    // The bytes at a place decide whether it is a sample, so equal content gives equal samples wherever it stands.
    // A run of equal bytes gives one sample again and again, which the callers take once.
    template <class Use>
    void each_sample(const Range& file, Use use) const {
        for_pieces(file, [&](uint64_t, const Bytes& piece) {
            for (size_t i = 0; i + WINDOW <= piece.size(); ++i)
                if ((rd64(&piece[i]) * 0x9E3779B97F4A7C15u) >> shift == 1)
                    use((uint32_t)hash64(rd64(&piece[i]) ^ hash64(rd64(&piece[i + 8]))));
            return true;
        });
    }

    template <class T>
    static void sort_once(std::vector<T>& v) {
        merge_sort(v);
        v.erase(std::unique(v.begin(), v.end()), v.end());
    }

public:
    explicit Likeness(const std::vector<TreeFile>& old) {
        uint64_t bytes = 0;
        for (const TreeFile& f : old) bytes += f.body.size;
        while (shift > 48 && bytes >> (64 - shift) > 1 << 20) --shift;  // about a million samples at most
        for (uint32_t i = 0; i < old.size(); ++i)
            each_sample(old[i].body, [&](uint32_t key) {
                const Sample s{key, i};
                if (samples.size() < MOST && (samples.empty() || !(samples.back() == s))) samples.push_back(s);
            });
        sort_once(samples);
    }

    // The old file that has the most samples of `file`, or -1 if none has an eighth of them.
    int64_t best(const Range& file) const {
        std::vector<uint32_t> keys, owners;
        each_sample(file, [&](uint32_t key) {
            if (keys.size() < MOST && (keys.empty() || keys.back() != key)) keys.push_back(key);
        });
        sort_once(keys);
        auto at = samples.begin();
        for (uint32_t key : keys) {
            at = std::lower_bound(at, samples.end(), Sample{key, 0});
            // Content that many files share says nothing: only its first owners are counted.
            for (size_t i = 0; i < OWNERS && at + i < samples.end() && at[i].key == key; ++i) owners.push_back(at[i].file);
        }
        merge_sort(owners);
        int64_t found = -1;
        size_t most = 0, run = 0;
        for (size_t i = 0; i < owners.size(); ++i) {
            run = i > 0 && owners[i] == owners[i - 1] ? run + 1 : 1;
            if (run > most) most = run, found = owners[i];
        }
        return most * 8 >= keys.size() ? found : -1;
    }
};
