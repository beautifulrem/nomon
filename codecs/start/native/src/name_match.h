#pragma once
// Finds names that stayed the same apart from their hashes. Only the packer needs this.
#include "names.h"

inline size_t function_hash_length(std::string_view s) {
    if (s.size() < 20 || s.substr(0, 3) != "17h" || s[19] != 'E') return 0;
    for (char c : s.substr(3, 16))
        if (!is_digit(c) && (c < 'a' || c > 'f')) return 0;
    return 20;
}

// Equal for names that differ in hashes alone. 64 bits: among a million names a wrong match is unlikely, and it would
// cost a few bytes, not correctness.
inline uint64_t name_key(std::string_view s) {
    uint64_t key = 0xcbf29ce484222325;
    auto add = [&](std::string_view part) {
        for (char c : part) key = (key ^ (uint8_t)c) * 0x100000001b3;
    };
    for (size_t i = 0; i < s.size();) {
        const std::string_view rest = s.substr(i);
        if (const size_t len = hash_length(rest, s.size(), s.size())) {
            add(rest[0] == 'C' ? "Cs_" : ".llvm.X");
            i += len;
        } else if (const size_t size = function_hash_length(rest)) {
            add("17hXE");
            i += size;
        } else {
            add(rest.substr(0, 1));
            i++;
        }
    }
    return key;
}

using Hashes = std::vector<std::string_view>;

inline Hashes hashes_in(std::string_view s) {
    Hashes out;
    for (size_t i = 0; i < s.size();) {
        const size_t len = replaceable(s.substr(i));
        if (len) out.push_back(s.substr(i, len));
        i += len ? len : 1;
    }
    return out;
}

// Calls use(name, hashes) for every name of a string table that holds hashes.
template <class Use>
void for_hashed_names(const Bytes& table, Use use) {
    const char* s = (const char*)table.data();
    for (size_t p = 1; p < table.size();) {
        const std::string_view name(s + p, strnlen(s + p, table.size() - p));
        p += name.size() + 1;
        if (name.size() < 10) continue;
        const Hashes hashes = hashes_in(name);
        if (!hashes.empty()) use(name, hashes);
    }
}

// Pairs the names of both tables and lets each pair vote which new hash stands for which old one.
inline Rules find_rules(const Bytes& old, const Bytes& now) {
    std::vector<std::pair<uint64_t, std::string_view>> names;
    for_hashed_names(old, [&](std::string_view name, const Hashes&) { names.emplace_back(name_key(name), name); });
    merge_sort(names, [](const auto& a, const auto& b) { return a.first < b.first; });

    std::map<std::string_view, std::map<std::string_view, int>> votes;
    for_hashed_names(now, [&](std::string_view name, const Hashes& to) {
        const uint64_t key = name_key(name);
        auto at = std::lower_bound(names.begin(), names.end(), key, [](const auto& a, uint64_t k) { return a.first < k; });
        if (at == names.end() || at->first != key || (at + 1 != names.end() && at[1].first == key)) return;
        const Hashes from = hashes_in(at->second);
        if (from.size() != to.size()) return;
        for (size_t i = 0; i < from.size(); ++i) votes[from[i]][to[i]]++;
    });

    Rules rules;
    for (const auto& [from, targets] : votes) {
        int all = 0;
        for (const auto& [to, count] : targets) all += count;
        // Three quarters of the votes: at most one target can have them.
        for (const auto& [to, count] : targets)
            if (to != from && count >= 2 && count * 4 >= all * 3) rules.emplace(from, to);
    }
    return rules;
}
