//! What `check` lets into a round, and what it refuses with which code.

use crate::bench::{Bench, COPY, sha256};
use serde_json::{Value, json};

/// A number of `rules.toml`.
fn rule(name: &str) -> usize {
    let start = format!("[param.{name}]\nvalue = ");
    let value = include_str!("../../../rules.toml").split(&start).nth(1).unwrap();
    value.lines().next().unwrap().replace('_', "").parse().unwrap()
}

fn check(name: &str, file: &str, wasm: &[u8]) -> Value {
    Bench::empty(name, "check", file, wasm).run().1
}

/// The code for a module that has all it needs, and `more`.
fn check_with(name: &str, more: &str) -> String {
    let wat = format!(
        "(module {more} (memory (export \"memory\") 1)
           (func (export \"nomon_run\") (result i32) (i32.const 0)))"
    );
    let result = check(name, "unpack.wasm", &wat::parse_str(wat).unwrap());
    result["code"].as_str().unwrap().into()
}

/// `COPY` with a custom section of random letters, up to the wanted size.
fn padded(size: usize) -> Vec<u8> {
    let mut wasm = wat::parse_str(COPY).unwrap();
    // The section has a length of five bytes and an empty name.
    let fill = size - wasm.len() - 6;
    wasm.push(0);
    wasm.extend((0..5).map(|i| (fill >> (7 * i)) as u8 & 0x7f | if i < 4 { 0x80 } else { 0 }));
    wasm.push(0);
    let mut state = 1u32;
    wasm.resize_with(size, || {
        state = state.wrapping_mul(1_103_515_245).wrapping_add(12_345);
        b'a' + (state >> 28) as u8
    });
    wasm
}

#[test]
fn a_good_module_passes_and_its_compressed_size_is_known() {
    let job = Bench::empty("good", "check", "unpack.wasm", &padded(300_000));
    let (exit, result) = job.run();
    assert!(exit.status.success(), "{exit:?}");
    assert_eq!(result["code"], "ok");
    // The size decides a cost, so it must be this one with every build of the runner.
    assert_eq!(result["compressed"], 151_562);
    assert!(result["compile_ms"].is_u64());
    for key in ["fuel", "memory", "output", "run_ms"] {
        assert_eq!(result[key], json!(null), "{key}");
    }
    assert!(!job.out.join("out").exists());
}

/// Each module lacks nothing but the feature, and the log names it.
#[test]
fn features_outside_the_list_are_refused() {
    let one_memory = "(memory (export \"memory\") 1)";
    let features = [
        (
            "relaxed SIMD",
            "(func (param v128) (result v128) local.get 0 local.get 0 i8x16.relaxed_swizzle)",
        ),
        ("threads support", "(func atomic.fence)"),
        ("threads must be enabled", "(memory (export \"memory\") 1 1 shared)"),
        ("memory64", "(memory (export \"memory\") i64 1)"),
        ("multiple memories", "(memory 1)"),
        ("custom page sizes", "(memory (export \"memory\") 1 (pagesize 1))"),
        ("tail calls", "(func $f return_call $f)"),
        ("constant expression", "(global i32 (i32.add (i32.const 1) (i32.const 2)))"),
        ("exceptions", "(tag)"),
        ("requires gc", "(func (param externref))"),
        ("function references", "(type $t (func)) (func (param (ref $t)))"),
        ("gc feature", "(type (struct (field i32)))"),
        ("wide arithmetic", "(func (result i64 i64) i64.const 1 i64.const 2 i64.mul_wide_u)"),
        ("stack switching", "(type $f (func)) (type (cont $f))"),
    ];
    for (reason, more) in features {
        let memory = if more.starts_with("(memory (export") { "" } else { one_memory };
        let run = "(func (export \"nomon_run\") (result i32) (i32.const 0))";
        let wasm = wat::parse_str(format!("(module {memory} {more} {run})")).unwrap();
        let (exit, result) = Bench::empty("feature", "check", "unpack.wasm", &wasm).run();
        let log = String::from_utf8(exit.stderr).unwrap();
        assert_eq!(result["code"], "B_MODULE", "{reason}");
        assert!(log.contains(reason), "{reason}: {log}");
    }
}

#[test]
fn only_our_five_functions_can_be_imported() {
    let read = "(func (param i32 i64 i32 i32) (result i32))";
    assert_eq!(check_with("import", &format!("(import \"nomon\" \"read\" {read})")), "ok");
    let refused = [
        ("unknown", "(import \"nomon\" \"clock\" (func (result i64)))"),
        ("wasi", "(import \"wasi_snapshot_preview1\" \"proc_exit\" (func (param i32)))"),
        ("other_type", "(import \"nomon\" \"read\" (func (param i32) (result i32)))"),
        ("memory", "(import \"nomon\" \"read\" (global i32))"),
        ("other_module", &format!("(import \"env\" \"read\" {read})")),
    ];
    for (name, import) in refused {
        assert_eq!(check_with(&format!("import_{name}"), import), "B_MODULE", "{name}");
    }
}

#[test]
fn both_exports_are_needed_with_their_types() {
    let modules = [
        "(module)",
        "(module (func (export \"nomon_run\") (result i32) (i32.const 0)))",
        "(module (memory (export \"memory\") 1))",
        "(module (func (export \"memory\")) (func (export \"nomon_run\") (result i32) (i32.const 0)))",
        "(module (memory (export \"memory\") 1) (func (export \"nomon_run\")))",
        "(module (memory (export \"memory\") 1) (func (export \"nomon_run\") (result i64) (i64.const 0)))",
        "(module (memory (export \"memory\") 1)
           (func (export \"nomon_run\") (param i32) (result i32) (i32.const 0)))",
        "(module (memory (export \"memory\") 1) (global (export \"nomon_run\") i32 (i32.const 0)))",
    ];
    for (number, wat) in modules.into_iter().enumerate() {
        let result =
            check(&format!("exports_{number}"), "pack.wasm", &wat::parse_str(wat).unwrap());
        assert_eq!(result["code"], "B_MODULE", "{wat}");
    }
}

#[test]
fn bytes_that_are_no_module_are_refused() {
    let wasm = wat::parse_str(COPY).unwrap();
    let mut version = wasm.clone();
    version[4] = 2;
    for (name, bytes) in [
        ("nothing", &[][..]),
        ("cut", &wasm[..wasm.len() - 1]),
        ("text", b"(module)"),
        ("component", b"\0asm\x0d\0\x01\0"),
        ("version", &version),
    ] {
        assert_eq!(check(name, "pack.wasm", bytes)["code"], "B_MODULE", "{name}");
    }
}

/// Counts are compared before the compiler sees the module.
#[test]
fn counts_are_limited_to_the_number_in_the_rules() {
    type Module = fn(usize) -> String;
    let counts: [(&str, &str, usize, Module); 9] = [
        // `nomon_run` is a function too, and has a type and is an export. So is `memory`.
        ("max_functions", "functions", 1, |n| "(func)".repeat(n)),
        ("max_locals", "locals", 0, |n| format!("(func (local{}))", " i64".repeat(n))),
        ("max_locals", "parameters", 1, |n| {
            format!("(func (param{}) (local f32))", " i64".repeat(n))
        }),
        ("max_table_entries", "entries", 0, |n| format!("(table {n} funcref)")),
        ("max_items", "types", 1, |n| {
            (0..n).map(|i| format!("(type (func (param{})))", " i32".repeat(i + 1))).collect()
        }),
        ("max_items", "globals", 0, |n| "(global i32 (i32.const 0))".repeat(n)),
        ("max_items", "exports", 2, |n| {
            (0..n).map(|i| format!("(export \"e{i}\" (memory 0))")).collect()
        }),
        ("max_items", "elements", 0, |n| {
            format!("(table 1 funcref) {}", "(elem (i32.const 0) func)".repeat(n))
        }),
        ("max_items", "data", 0, |n| "(data (i32.const 0) \"\")".repeat(n)),
    ];
    for (rule_name, name, there, module) in counts {
        let most = rule(rule_name) - there;
        assert_eq!(check_with(&format!("{name}_reached"), &module(most)), "ok", "{name}");
        assert_eq!(check_with(&format!("{name}_passed"), &module(most + 1)), "B_MODULE", "{name}");
    }
    assert_eq!(check_with("two_tables", "(table 1 funcref) (table 1 funcref)"), "B_MODULE");
    let import = "(import \"nomon\" \"output_len\" (func (result i64)))";
    let imports = import.repeat(rule("max_functions"));
    assert_eq!(check_with("imports", &imports), "B_MODULE", "an import is a function too");

    // Also where no function follows: such a module is counted, not compiled and then refused.
    let wat = format!("(module {imports} {import})");
    let job = Bench::empty("only_imports", "check", "pack.wasm", &wat::parse_str(wat).unwrap());
    let (exit, result) = job.run();
    let log = String::from_utf8(exit.stderr).unwrap();
    assert_eq!(result["code"], "B_MODULE");
    assert!(log.contains(&format!("{} functions", rule("max_functions") + 1)), "{log}");
}

/// Any other segment would become code that the engine compiles for the start of the module.
#[test]
fn an_element_segment_is_placed_before_the_start_or_refused() {
    let segments = [
        ("last_entry", "(elem (i32.const 1) func $f)", "ok"),
        ("declared", "(elem declare func $f $f)", "ok"),
        ("behind_the_table", "(elem (i32.const 1) func $f $f)", "B_MODULE"),
        ("far_behind", "(elem (i32.const -1) func $f)", "B_MODULE"),
        ("passive", "(elem func $f)", "B_MODULE"),
        ("expressions", "(elem (i32.const 0) funcref (ref.func $f))", "B_MODULE"),
    ];
    for (name, segment, code) in segments {
        let module = format!("(table 2 funcref) (func $f) {segment}");
        assert_eq!(check_with(&format!("element_{name}"), &module), code, "{name}");
    }
}

/// A function with `locals` locals and `blocks` empty blocks, and then `more`.
fn function(locals: usize, blocks: usize, more: &str) -> String {
    format!("(func (local{}) {} {more})", " i64".repeat(locals), "(block)".repeat(blocks))
}

/// What that function weighs without `more`: bytes + width * steps (`docs/engine.md`, section 3).
/// And what is in every module of `check_with`: `nomon_run` and the two types.
fn weights(locals: usize, blocks: usize) -> (usize, usize) {
    let (beside, entry) = (rule("weight_beside"), rule("weight_entry"));
    // Bytes: the locals in one group, `block`, its type and `end` for each block, the last `end`.
    let bytes = if locals == 0 { 1 } else { 3 } + 3 * blocks + 1;
    let types = (1 + beside + beside) * entry;
    (bytes + (locals + beside) * (entry + blocks), 4 + (1 + beside) * entry + types)
}

/// No clock is asked: a module is refused by what it weighs, at the same weight everywhere.
#[test]
fn the_weight_of_a_function_and_of_a_module_is_limited() {
    let (limit, module) = (rule("max_function_weight"), rule("max_module_weight"));
    // 96 locals and no operand: each block more weighs 3 + 128. `nop` is one byte.
    let blocks = (limit - weights(96, 0).0) / 131;
    let nops = limit - weights(96, blocks).0;
    let heavy = |nops: usize| function(96, blocks, &"(nop)".repeat(nops));
    assert!(nops < 131);
    assert_eq!(check_with("function_reached", &heavy(nops)), "ok");
    assert_eq!(check_with("function_passed", &heavy(nops + 1)), "B_COMPILE");

    // Functions of a tenth of that limit, as many as fit, and one that fills what is left.
    let blocks = (limit / 10 - weights(96, 0).0) / 131;
    let (one, base) = weights(96, blocks);
    let many = (module - base) / one - 1;
    let left = module - base - many * one - weights(0, 0).0;
    let full = |nops: usize| {
        function(96, blocks, "").repeat(many) + &function(0, 0, &"(nop)".repeat(nops))
    };
    assert!(left < limit);
    assert_eq!(check_with("module_reached", &full(left)), "ok");
    assert_eq!(check_with("module_passed", &full(left + 1)), "B_COMPILE");
}

/// A dear operator weighs more than its bytes, and an operator of the runtime is more steps.
#[test]
fn dear_operators_and_operators_of_the_runtime_have_their_weight() {
    let (function, dear) = (rule("max_function_weight"), rule("weight_dear"));
    let (beside, entry, library) =
        (rule("weight_beside"), rule("weight_entry"), rule("weight_library"));
    // One of each kind of `docs/engine.md`, section 3, with its bytes beside `local.get` and
    // `drop` and the operands that it takes from its one parameter.
    for (name, kind, bytes, operands) in [
        ("f64.add", "f64", 1, 2),
        ("i64.trunc_f64_u", "f64", 1, 1),
        ("i32.trunc_sat_f32_u", "f32", 2, 1),
        ("i64.trunc_sat_f64_s", "f64", 2, 1),
        ("f64.convert_i64_u", "i64", 1, 1),
        ("f32.convert_i64_u", "i64", 1, 1),
        ("i64.popcnt", "i64", 1, 1),
        ("i32x4.extadd_pairwise_i16x8_u", "v128", 2, 1),
    ] {
        let fixed = 2 + (1 + operands + beside) * entry;
        let one = 2 * operands + bytes + 1 + dear;
        let (many, nops) = ((function - fixed) / one, (function - fixed) % one);
        let unit = format!("(drop ({name}{}))", " (local.get 0)".repeat(operands));
        let full = |nops: usize| {
            format!("(func (param {kind}) {} {})", unit.repeat(many), "(nop)".repeat(nops))
        };
        assert_eq!(check_with(&format!("{name}_reached"), &full(nops)), "ok", "{name}");
        assert_eq!(check_with(&format!("{name}_passed"), &full(nops + 1)), "B_COMPILE", "{name}");
    }

    // No local and one operand: `memory.size` and `drop` are 3 bytes.
    let fixed = 2 + (1 + beside) * entry;
    let sizes = (function - fixed) / (3 + (1 + beside) * library);
    let nops = function - fixed - sizes * (3 + (1 + beside) * library);
    let size = "(drop (memory.size))";
    let library = |nops: usize| format!("(func {} {})", size.repeat(sizes), "(nop)".repeat(nops));
    assert_eq!(check_with("library_reached", &library(nops)), "ok");
    assert_eq!(check_with("library_passed", &library(nops + 1)), "B_COMPILE");
}

/// What a block hands on is one more of the width for the whole function, and a call weighs
/// what it moves.
#[test]
fn values_that_a_type_names_have_their_weight() {
    let (function, beside) = (rule("max_function_weight"), rule("weight_beside"));
    let (entry, library) = (rule("weight_entry"), rule("weight_library"));
    let through = "(type $t (func (param i32) (result i32)))";
    let wide = "(func $f (param i32 i32 i32) (result i32 i32) (local.get 0) (local.get 1))";
    let table = "(table 1 funcref) (type $t (func (param i32 i32 i32) (result i32 i32)))";
    let choice = "local.get 0 if (result i32) i32.const 0 else i32.const 1 end drop";
    let call = "local.get 0 local.get 0 local.get 0 call $f drop drop";
    let indirect =
        "local.get 0 local.get 0 local.get 0 local.get 0 call_indirect (type $t) drop drop";
    // What stands before the function, then one unit of it: its text, its bytes, its steps, the
    // values that it hands on, those that it moves, and the operands that it has at most.
    let units = [
        ("block", "", "block (result i32) i32.const 0 end drop", 6, 1, 1, 0, 1),
        ("if", "", choice, 11, 2, 1, 0, 1),
        ("loop", through, "local.get 0 loop (type $t) end drop", 6, 1, 2, 0, 1),
        ("call", wide, call, 10, 1, 0, 5, 3),
        ("call_indirect", table, indirect, 13, library, 0, 5, 4),
    ];
    for (name, before, unit, bytes, steps, handed, moved, operands) in units {
        // One parameter and no local: two bytes beside the units.
        let weight = |many: usize| {
            let width = 1 + many * handed + operands + beside;
            2 + many * bytes + width * (entry + many * steps) + entry * many * moved
        };
        let many = (1..).find(|&many| weight(many + 1) > function).unwrap();
        let full = |nops: usize| {
            let units = format!("{unit} ").repeat(many);
            format!("{before} (func (param i32) {units} {})", "(nop)".repeat(nops))
        };
        let nops = function - weight(many);
        assert_eq!(check_with(&format!("{name}_reached"), &full(nops)), "ok", "{name}");
        assert_eq!(check_with(&format!("{name}_passed"), &full(nops + 1)), "B_COMPILE", "{name}");
    }
}

/// On x86-64 the engine is told which processor to write for and asks none (D30). One with
/// AVX-512 would get one instruction of six bytes for each multiplication here; the level that
/// is named needs 35 bytes, and arm64 has one answer for every processor, 28 bytes.
#[test]
fn a_processor_that_has_more_gets_no_other_code() {
    let compiled = |count: usize| {
        let wat = format!(
            "(module (memory (export \"memory\") 1)
               (func (export \"nomon_run\") (result i32) (i32.const 0))
               (func (param v128) (result v128) (local.get 0) {}))",
            "(i64x2.mul (local.get 0))".repeat(count)
        );
        let wasm = wat::parse_str(wat).unwrap();
        let (exit, result) =
            Bench::empty(&format!("code_{count}"), "check", "pack.wasm", &wasm).run();
        assert_eq!(result["code"], "ok");
        let log = String::from_utf8(exit.stderr).unwrap();
        let bytes = log.split("compiled: ").nth(1).unwrap().split(' ').next().unwrap();
        bytes.parse::<usize>().unwrap()
    };
    // The size is counted in whole pages, so there are enough of them to see through that.
    assert!(compiled(20_000) - compiled(0) > 20 * 20_000);
}

/// The file name says which of the two limits applies. The job names a hash that the module does
/// not have: one that is read is refused for it, and one over its limit is refused for its size,
/// so nothing of it was read.
#[test]
fn the_size_of_a_module_is_limited_before_it_is_read() {
    let (unpacker, packer) = (rule("max_unpacker_bytes"), rule("max_packer_bytes"));
    for (file, size, code, unread) in [
        ("unpack.wasm", unpacker, "ok", "I_HOST"),
        ("unpack.wasm", unpacker + 1, "B_SIZE", "B_SIZE"),
        ("pack.wasm", unpacker + 1, "ok", "I_HOST"),
        ("pack.wasm", packer, "ok", "I_HOST"),
        ("pack.wasm", packer + 1, "B_SIZE", "B_SIZE"),
        ("other.wasm", unpacker, "I_HOST", "I_HOST"),
    ] {
        let mut job = Bench::empty(&format!("{file}_{size}"), "check", file, &padded(size));
        assert_eq!(job.run().1["code"], code, "{file} with {size} bytes");
        job.json["module"]["sha256"] = json!(sha256("another"));
        assert_eq!(job.run().1["code"], unread, "{file} with {size} bytes and another hash");
    }
}

/// The limits of size hold in a run as well, where passing one is a mistake of the host.
#[test]
fn a_module_over_its_size_does_not_run() {
    let (unpacker, packer) = (rule("max_unpacker_bytes"), rule("max_packer_bytes"));
    let new = sha256("new");
    for (kind, size, expect, code) in [
        ("pack", unpacker + 1, None, "ok"),
        ("pack", packer + 1, None, "I_HOST"),
        ("unpack", unpacker, Some(&new), "ok"),
        ("unpack", unpacker + 1, Some(&new), "I_HOST"),
    ] {
        let mut job = Bench::of(&format!("run_{kind}_{size}"), &padded(size), [b"old", b"new"]);
        job.json["kind"] = json!(kind);
        job.json["expect"] = json!(expect);
        let (exit, result) = job.run();
        assert_eq!(result["code"], code, "{kind} with {size} bytes");
        // The log says that it was the size, and both codes of a run are `I_HOST` otherwise.
        let log = String::from_utf8(exit.stderr).unwrap();
        assert_eq!(log.contains("B_SIZE"), code != "ok", "{kind} with {size} bytes: {log}");
    }
}

/// A module that `check` weighs is within what the compiler may be asked, so the clock can only
/// show a slow host: the same code for every kind of job.
#[test]
fn a_module_that_compiles_too_slowly_blames_the_host() {
    let wasm = wat::parse_str(COPY).unwrap();
    let mut job = Bench::empty("slow_check", "check", "pack.wasm", &wasm);
    job.json["limits"]["compile_ms"] = json!(0);
    assert_eq!(job.run().1["code"], "I_TIMEOUT");
    let mut job = Bench::new("slow_pack", COPY, [b"old", b"new"]);
    job.json["limits"]["compile_ms"] = json!(0);
    assert_eq!(job.run().1["code"], "I_TIMEOUT");
}

/// Such a module was never admitted, so running it is a mistake of the host.
#[test]
fn a_module_that_check_refuses_does_not_run() {
    let wat = "(module (memory (export \"memory\") 1) (table 1 funcref) (table 1 funcref)
        (func (export \"nomon_run\") (result i32) (i32.const 0)))";
    assert_eq!(Bench::new("unchecked", wat, [b"old", b"new"]).run().1["code"], "I_HOST");
}
