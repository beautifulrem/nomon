// Standalone CLI verifier for src/dex_parse.h: parses a DEX file into structured sections, writes it back, and prints
// JSON line {"exact": bool, "reason": "...", "versions": [...], "hdr_flags": [...]}.
#include "dex_parse.h"

#include <cstdio>

int main(int argc, char** argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: %s FILE.dex\n", argv[0]);
        return 2;
    }
    FILE* f = fopen(argv[1], "rb");
    if (!f) {
        fprintf(stderr, "cannot open %s\n", argv[1]);
        return 2;
    }
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz < 0) { fclose(f); return 2; }
    Bytes raw((size_t)sz);
    if (sz > 0 && fread(raw.data(), 1, (size_t)sz, f) != (size_t)sz) { fclose(f); return 2; }
    fclose(f);

    DexFile dex;
    const char* reason = "exact";
    bool ok = parse_dex(std::move(raw), dex, &reason);
    printf("{\"exact\":%s,\"reason\":\"%s\",\"parts\":%zu,\"ver\":%d,\"hdr_flags\":%d}\n",
           ok ? "true" : "false", reason, dex.parts.size(),
           dex.parts.empty() ? 0 : (int)dex.parts[0].ver,
           dex.parts.empty() ? 0 : (int)dex.parts[0].hdr_flags);
    return ok ? 0 : 1;
}
