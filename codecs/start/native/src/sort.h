#pragma once
// The only sort of this codec. It is stable, so the order of equal elements follows from the data and not from the
// library. And it is short: 1% of the compressed unpacker counts in every task, and the sorts of the C++ library took
// 6% of the unpacker.
#include <algorithm>
#include <functional>
#include <vector>

template <class T, class Less = std::less<>>
void merge_sort(std::vector<T>& v, Less less = {}) {
    std::vector<T> from(v.size());
    for (size_t width = 1; width < v.size(); width *= 2) {
        from.swap(v);
        for (size_t at = 0; at < v.size(); at += 2 * width) {
            const size_t middle = std::min(at + width, v.size()), end = std::min(at + 2 * width, v.size());
            std::merge(from.data() + at, from.data() + middle, from.data() + middle, from.data() + end, v.data() + at, less);
        }
    }
}
