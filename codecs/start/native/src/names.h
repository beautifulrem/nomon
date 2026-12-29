#pragma once
// Symbol names. Rust and LLVM put hashes into them that change with every build: "Cs1a2b3c_" names a crate,
// ".llvm.123" a module, and "17h0123456789abcdefE" a function.
#include "addr_map.h"
#include "bytes.h"

#include <map>
#include <string_view>

inline bool is_digit(char c) { return c >= '0' && c <= '9'; }
inline bool is_alnum(char c) { return is_digit(c) || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z'); }

// Length of a crate or module hash at the start of `s`, 0 if there is none.
inline size_t hash_length(std::string_view s, size_t longest_crate, size_t longest_module) {
    if (s.empty() || (s[0] != 'C' && s[0] != '.')) return 0;  // asked for every byte of a table
    size_t i = 0;
    if (s.substr(0, 2) == "Cs") {
        for (i = 2; i < s.size() && i < longest_crate && is_alnum(s[i]);) i++;
        return i > 4 && i < s.size() && s[i] == '_' ? i + 1 : 0;
    }
    if (s.substr(0, 6) == ".llvm.") {
        for (i = 6; i < s.size() && i < longest_module && is_digit(s[i]);) i++;
        return i > 6 ? i : 0;
    }
    return 0;
}

// The same for the hashes that get replaced in a string table.
inline size_t replaceable(std::string_view s) { return hash_length(s, 20, 32); }

using Rules = std::map<std::string, std::string, std::less<>>;  // old hash → new hash

// The old string table with the new hashes. `map` tells where its offsets went.
inline Bytes replace_hashes(Bytes old, const Rules& rules, AddrMap& map) {
    if (rules.empty()) {
        map.add(0, old.size(), 0);
        map.finish();
        return old;
    }
    BufW out;
    out.d.reserve(old.size() + 4096);
    const std::string_view all((const char*)old.data(), old.size());
    size_t from = 0, to = 0;  // start of the part that moves as one
    auto close = [&](size_t end) { map.add(from, end - from, (int64_t)to - (int64_t)from); };
    for (size_t i = 0; i < old.size();) {
        const size_t len = replaceable(all.substr(i));
        const auto rule = len ? rules.find(all.substr(i, len)) : rules.end();
        if (rule == rules.end()) {
            out.u8(old[i++]);
            continue;
        }
        const std::string& now = rule->second;
        out.bytes((const uint8_t*)now.data(), now.size());
        if (now.size() != len) close(i);
        i += len;
        if (now.size() != len) from = i, to = out.d.size();
    }
    close(old.size());
    map.finish();
    return std::move(out.d);
}
