#![cfg_attr(target_arch = "wasm32", no_std, no_main)]
nomon_guest::main!(template::unpack);
