//! The modules of `codecs/hostile/`. Each ends with the code that `docs/engine.md`, section 4,
//! names for it, and a job that fails has no numbers.

use crate::batch::batch;
use crate::bench::{Bench, sha256};
use serde_json::{Value, json};
use std::fs;

/// What `known.wat` writes.
const KNOWN: &str = "the new tree of a task that is known";

/// A module of the corpus. A line that ends in `;; times N` stands for N copies of itself.
fn hostile(name: &str) -> Vec<u8> {
    let path = format!("{}/../codecs/hostile/{name}.wat", env!("CARGO_MANIFEST_DIR"));
    let mut wat = String::new();
    for line in fs::read_to_string(path).unwrap().lines() {
        let (code, times) = line.split_once(";; times ").unwrap_or((line, "1"));
        (0..times.parse().unwrap()).for_each(|_| wat.extend([code, "\n"]));
    }
    wat::parse_str(wat).unwrap()
}

/// A job that runs a module of the corpus. The limits are small, so that each is soon reached.
fn job(name: &str, module: &str, kind: &str, second: &[u8]) -> Bench {
    let mut bench = Bench::of(name, &hostile(module), [b"old", second]);
    bench.json["kind"] = json!(kind);
    bench.json["limits"]["fuel"] = json!("50000000");
    bench.json["limits"]["memory"] = json!(64 << 20);
    bench
}

fn unpack(name: &str, module: &str, patch: &[u8], new: &[u8]) -> Bench {
    let mut bench = job(name, module, "unpack", patch);
    bench.json["expect"] = json!(sha256(new));
    bench
}

/// The exit status says whether the job ended well, and a job that did not has no numbers and
/// no output.
fn ends_with(bench: &Bench, code: &str) -> Value {
    let (exit, result) = bench.run();
    let log = String::from_utf8_lossy(&exit.stderr);
    assert_eq!(result["code"], code, "{}: {log}", bench.job.display());
    assert_eq!(exit.status.code(), Some(i32::from(code != "ok")), "{log}");
    if code != "ok" {
        for key in ["compressed", "fuel", "memory", "output"] {
            assert_eq!(result[key], json!(null), "{key} after {code}");
        }
        assert!(!bench.out.join("out").exists() && !bench.out.join("out.part").exists());
    }
    result
}

#[test]
fn every_hostile_run_ends_with_its_code() {
    let runs = [
        ("loop", "X_FUEL"),
        ("start", "X_FUEL"),
        ("storm", "X_FUEL"),
        ("grow", "X_MEMORY"),
        ("huge", "X_MEMORY"),
        ("table", "X_MEMORY"),
        ("output", "X_OUTPUT"),
        ("outside", "X_BAD_CALL"),
        ("input", "X_BAD_CALL"),
        ("unreachable", "X_TRAP"),
        ("recursion", "I_STACK"),
    ];
    for (module, code) in runs {
        ends_with(&job(&format!("hostile_{module}"), module, "pack", b"new"), code);
    }
}

#[test]
fn every_hostile_module_is_refused_with_its_code() {
    let modules = [
        ("import", "B_MODULE"),
        ("functions", "B_MODULE"),
        ("locals", "B_MODULE"),
        ("heavy", "B_COMPILE"),
        ("through", "B_COMPILE"),
        ("wide", "B_COMPILE"),
        ("oversized", "B_SIZE"),
    ];
    for (module, code) in modules {
        let name = format!("hostile_{module}");
        ends_with(&Bench::empty(&name, "check", "unpack.wasm", &hostile(module)), code);
    }
}

/// The clock of the host ends what fuel would end much later.
#[test]
fn a_run_that_outlasts_the_wall_clock_is_stopped() {
    let mut bench = job("hostile_wall", "loop", "pack", b"new");
    bench.json["limits"]["fuel"] = json!("1000000000000000");
    bench.json["limits"]["wall_ms"] = json!(500);
    ends_with(&bench, "I_TIMEOUT");
}

/// The packer leaves the new tree in its memory, in a global and in nothing else that it can
/// reach. The unpacker is a new process that gets the old tree and the patch.
#[test]
fn a_packer_cannot_leave_data_for_the_unpacker() {
    let new = b"what only the packer may see";
    let pack = job("hostile_leave_pack", "leave", "pack", new);
    assert_eq!(ends_with(&pack, "ok")["output"]["size"], 0);
    let patch = fs::read(pack.out.join("out")).unwrap();
    ends_with(&unpack("hostile_leave_unpack", "leave", &patch, new), "X_HASH");

    // Not even in one process, where the module is compiled once for both.
    let pack = job("hostile_leave_batch_pack", "leave", "pack", new);
    let unpack = unpack("hostile_leave_batch_unpack", "leave", &patch, new);
    let exit = batch(&[&pack, &unpack]);
    assert_eq!(String::from_utf8(exit.stdout).unwrap(), "ok\nX_HASH\n");
    assert_eq!(unpack.result()["output"], json!(null));
}

#[test]
fn an_unpacker_that_knows_one_task_fails_every_other() {
    ends_with(&unpack("hostile_known", "known", b"patch", KNOWN.as_bytes()), "ok");
    ends_with(
        &unpack("hostile_unknown", "known", b"patch", b"the new tree of the next task"),
        "X_HASH",
    );
}

/// The entries of our own hostile miners are made of these three. Their modules are kept beside
/// the texts, so that nobody needs a tool to make them again.
#[test]
fn the_modules_of_our_hostile_miners_are_their_texts() {
    for name in ["copy", "bit", "output"] {
        let path = format!("{}/../codecs/hostile/{name}.wasm", env!("CARGO_MANIFEST_DIR"));
        assert_eq!(fs::read(path).unwrap(), hostile(name), "{name}");
    }
}

#[test]
fn an_unpacker_that_turns_one_bit_fails() {
    let new = b"the new tree";
    let pack = job("hostile_bit_pack", "copy", "pack", new);
    ends_with(&pack, "ok");
    let patch = fs::read(pack.out.join("out")).unwrap();
    ends_with(&unpack("hostile_bit_unpack", "bit", &patch, new), "X_HASH");
    ends_with(&unpack("hostile_bit_copy", "copy", &patch, new), "ok");
}

/// These two end well. Their fuel and their output are the same on every processor and with
/// every build, so they are written here.
#[test]
fn reads_past_the_input_and_nan_bits_are_the_same_everywhere() {
    let pinned = [
        ("past", "1433", "3d7b95edee123e44bd14c36f201ecab782c4fb1199c4622d757eeaee15b5a588"),
        ("nan", "820", "bb8f055f59c8ba7c5d1e10ad2c1b0cdf4cee151c8e7cc8060dc0b2af9291db5b"),
    ];
    for (module, fuel, hash) in pinned {
        let result = ends_with(&job(&format!("hostile_{module}"), module, "pack", b"new"), "ok");
        assert_eq!(
            (result["fuel"].as_str(), result["output"]["sha256"].as_str()),
            (Some(fuel), Some(hash)),
            "{module}"
        );
    }
}
