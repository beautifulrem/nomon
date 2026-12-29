//! Facts that the program needs and that have their one place elsewhere: the limits of
//! `rules.toml`, the version of Wasmtime in the lock file, and the target.

use std::env;
use std::fs;
use std::path::Path;

const RULES: [&str; 13] = [
    "max_function_weight",
    "max_functions",
    "max_items",
    "max_locals",
    "max_module_weight",
    "max_packer_bytes",
    "max_stack_bytes",
    "max_table_entries",
    "max_unpacker_bytes",
    "weight_beside",
    "weight_dear",
    "weight_entry",
    "weight_library",
];

fn main() {
    println!("cargo::rerun-if-changed=../rules.toml");
    println!("cargo::rerun-if-changed=Cargo.lock");
    let rules = fs::read_to_string("../rules.toml").expect("rules.toml is in the repository");
    let lock = fs::read_to_string("Cargo.lock").expect("Cargo.lock is part of the package");

    let mut facts = String::new();
    for name in RULES {
        let value = after(&rules, &format!("\n[param.{name}]\nvalue = "), '\n');
        facts += &format!("pub const {}: u64 = {value};\n", name.to_uppercase());
    }
    let wasmtime = after(&lock, "name = \"wasmtime\"\nversion = \"", '"');
    facts += &format!("pub const WASMTIME: &str = {wasmtime:?};\n");
    let target = env::var("TARGET").expect("cargo sets it");
    facts += &format!("pub const TARGET: &str = {target:?};\n");

    let out = env::var("OUT_DIR").expect("cargo sets it");
    fs::write(Path::new(&out).join("facts.rs"), facts).expect("the build directory is writable");
}

/// The text between `start` and the next `end`. A file of another shape stops the build.
fn after<'a>(text: &'a str, start: &str, end: char) -> &'a str {
    let rest = text.split(start).nth(1).unwrap_or_else(|| panic!("no {start:?}"));
    rest.split(end).next().expect("split gives at least one part")
}
