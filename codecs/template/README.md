# Your codec starts here

This folder is a complete codec. Copy it, make its patches smaller, and enter it.

A codec is two WebAssembly modules. The **packer** gets the old and the new version of a software package or of AI weights and writes a patch. The **unpacker** gets the old version and the patch and writes the new version, byte for byte. How small the patches are is all that counts.

1. **Install** [rustup](https://rustup.rs), [uv](https://docs.astral.sh/uv/) and Git. The right compiler then comes by itself.
2. **Fork** this repository and clone your fork. The code of a winner must be public, and an entry names the commit that it was built from. The commands below run in the root folder of the clone, unless a step names another.
3. **Copy** this folder and give the copy a name of its own, here `mine`: letters, digits and `_`.

   ```sh
   cp -r codecs/template codecs/mine
   perl -pi -e 's/\btemplate\b/mine/g' codecs/mine/Cargo.toml codecs/mine/src/bin/*.rs codecs/mine/tests/*.rs
   ```

   The second line changes the name of the package and of its two programs in `Cargo.toml`, and the three places where programs and tests call the codec. All codecs of this repository are built into one folder, so two of them may not share a name.
4. **Read** `src/lib.rs`. It copies blocks that it already knows and codes every other byte with the old byte in its place as a hint. The crate `nomon_guest` beside this folder has the host's functions, a reader for the tree that both versions arrive as, and the coder.
5. **Test**: `cargo test -p mine`, in the folder `codecs`. The tests damage patches on purpose. Whatever a patch contains, the unpacker must end; a wrong tree, a crash or too much work loses the task. This sample leaves one bound to the host: a damaged patch can ask for one copy after another, each as long as all that stands before it, until the memory of the sandbox ends. For a range-coded patch, which begins with a zero byte, the start line has a bound of its own: its new tree has the size of the old one, or it stops with an error. A raw patch, which begins with any other byte, is written out verbatim, bounded by the host's output limit and expected hash. The first run adds your codec to `Cargo.lock`.
6. **Try** it on two versions of any file. Outside the sandbox the same code runs as two normal programs, on trees of less than 2 GiB. In the folder `codecs`:

   ```sh
   as_tree() { printf '%s\0%d\n' "$1" "$(wc -c < "$2")"; cat "$2"; }    # one file as a tree
   as_tree bf16 old.bin > old.tree
   as_tree bf16 new.bin > new.tree
   cargo run --release -p mine --bin mine-pack old.tree new.tree patch
   cargo run --release -p mine --bin mine-unpack old.tree patch back.tree
   cmp new.tree back.tree
   ```

7. **Improve** it. The path in the tree says what a file is. For AI weights it is the type, `bf16`, `f16` or `f32`, and the content is 8 MiB of such numbers; `codecs/start/weights` shows what reading them as numbers brings. It is the start line, the first codec that you have to beat: on 48 real pairs of weights, 8 MiB each, its patches have 32.6% of the size of the new versions, those of this folder 36.7% (`research/wasm-cost/weights/tasks.py`).
8. **Know the limits**: memory, fuel and module sizes are in `docs/engine.md`, section 4. Step 10 shows how much of them your codec needs.
9. **Build**: commit everything, `Cargo.lock` too, then

   ```sh
   uv run python -m nomon.bundle codecs/mine n 5YourHotkey
   ```

   The letters are the domains that you enter: `a` Android, `n` native software, `w` AI weights, or several, such as `nw`. You get what a miner publishes: `pack.wasm`, `unpack.wasm`, `LICENSE` and a filled `manifest.json`. The manifest names the commit and the address of your fork, so the command refuses changes that are not committed; with `--dirty` at the end it writes the files anyway, for a look at their sizes. It also refuses modules above the size limits and a licence that is not on the list.
10. **Score** it on a real update, with the runner, the limits and the cost of a round:

    ```sh
    cargo build --release --locked --manifest-path runner/Cargo.toml    # once
    uv run nomon score codecs/target/bundle/mine old.deb new.deb
    ```

    Each side may be a `.deb`, a wheel, an app, a tar, or any other file. For AI weights give each file the name of its type, `old/bf16` and `new/bf16`. You see the bytes that count, and beside them fuel, time and memory of both runs. Whatever a round would refuse is refused here with the same code. On Linux, `nomon score` runs the codec inside the OS jail once set up with `sudo deploy/jail/setup.sh`; pass `--without-jail` to bypass the jail on Linux, or outside Linux for any bundle other than our own start lines.
11. **Enter**: push, and choose the HTTPS address at which the four files will be. Then

    ```sh
    uv run nomon submit codecs/target/bundle/mine https://example.org/mine --network testnet --wallet your_wallet
    ```

    checks the files as a validator would, seals your claim until the tasks of its first rounds are known, and puts it on the chain. The hotkey of that wallet signs, so it must be the one of step 9. The files must be at the address when the entry opens.
