# Baselines

**Reader:** a miner. **Questions:** what must I beat, and how do I get the same modules? **Owner:** Nomon maintainers. **Source:** `codecs/start/`. **Review:** 2027-01-17.

The start line of a domain is a free codec of ours. It earns nothing. The first record in a domain has to beat it.

<!-- begin baselines -->
| Domain | Module | SHA-256 | Source |
|---|---|---|---|
| android | pack.wasm | `f8e8fd7ea85f51dd897f9e54c3301743e45d4780e9b0b1d064b0a5284bba4250` | `codecs/start/android/` |
| android | unpack.wasm | `6a8b19ebbc4e547f788dea772aeebd5f6debf2f62f8293b202da56c53107cce4` | `codecs/start/android/` |
| native | pack.wasm | `e6c1a6eaba83ca78307b14fa75e22e5d3223d2f9f41454b80a0e5ccbd8a7f740` | `codecs/start/native/` |
| native | unpack.wasm | `efaf95244c56dda3903fb76b88d3d811de386d109491f103e42c281399dbf0e6` | `codecs/start/native/` |
| weights | pack.wasm | `5f4a0801dd16657455d9cb3150dd4906b672b797786210684dde707e474cf614` | `codecs/start/weights/` |
| weights | unpack.wasm | `6dc148cfc9d73e7905384023d2fc9b29c09682be080598f1939abecad08115eb` | `codecs/start/weights/` |
<!-- end baselines -->

A domain without a row has no start line on `main` yet.

## Build them yourself

`make -C codecs/start/native` fetches the pinned compiler, builds both modules, tests them and compares the hashes. The modules for AI weights come from Rust:

<!-- test: deploy/check.sh::check_rust -->
```sh
cargo build --release --locked --manifest-path codecs/Cargo.toml -p weights --target wasm32-unknown-unknown
```

CI builds them on Linux x86-64, Linux arm64 and macOS and compares the result with the hashes above.
