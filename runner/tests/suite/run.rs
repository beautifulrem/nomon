//! Jobs that end well, and jobs that are wrong before the module even starts.

use crate::bench::{Bench, COPY, runner, sha256};
use serde_json::{Value, json};
use std::fs;

#[test]
fn pack_and_unpack_give_the_new_tree_back() {
    let new: Vec<u8> = (0..200_000u32).flat_map(u32::to_le_bytes).collect();
    let mut pack = Bench::new("pack", COPY, [b"old", &new]);
    pack.json["limits"]["output"] = json!(new.len());
    let (exit, packed) = pack.run();
    assert!(exit.status.success(), "{exit:?}");
    assert_eq!(packed["code"], "ok");
    assert_eq!(packed["output"], json!({"sha256": sha256(&new), "size": new.len()}));
    assert_eq!(packed["memory"], 65_536);
    let patch = fs::read(pack.out.join("out")).unwrap();

    let mut unpack = Bench::new("unpack", COPY, [b"old", &patch]);
    unpack.json["kind"] = json!("unpack");
    unpack.json["expect"] = json!(sha256(&new));
    let (exit, unpacked) = unpack.run();
    assert!(exit.status.success(), "{exit:?}");
    assert_eq!(unpacked["fuel"], packed["fuel"]);
    assert_eq!(fs::read(unpack.out.join("out")).unwrap(), new);
}

#[test]
fn a_wrong_result_is_not_a_success() {
    let mut job = Bench::new("wrong_result", COPY, [b"old", b"patch"]);
    job.json["kind"] = json!("unpack");
    job.json["expect"] = json!(sha256("new"));
    let (exit, result) = job.run();
    assert_eq!(exit.status.code(), Some(1));
    assert_eq!(result["code"], "X_HASH");
    // What a failed run used depends on where it stopped, so it is no result.
    for key in ["fuel", "memory", "output"] {
        assert_eq!(result[key], json!(null), "{key}");
    }
    assert!(!job.out.join("out").exists() && !job.out.join("out.part").exists());
}

/// Nothing runs unless the job is exactly what the format says and its files are the named ones.
#[test]
fn a_wrong_job_blames_the_host() {
    let wrong = [
        ("changed_input", "/inputs/0/sha256", json!(sha256("another"))),
        ("changed_module", "/module/sha256", json!(sha256("another"))),
        ("path_outside", "/inputs/1/file", json!("../job/second")),
        ("directory", "/inputs/1/file", json!("..")),
        ("missing_input", "/inputs/1/file", json!("third")),
        ("one_input", "/inputs", json!([])),
        ("other_table", "/rules", json!(sha256("another"))),
        ("other_format", "/v", json!(2)),
        ("expect_in_pack", "/expect", json!(sha256("patch"))),
        ("unpack_without_expect", "/kind", json!("unpack")),
        ("limit_as_fraction", "/limits/memory", json!(65536.5)),
        ("fuel_as_number", "/limits/fuel", json!(1000)),
        ("fuel_with_sign", "/limits/fuel", json!("+1000")),
        ("fuel_with_zero", "/limits/fuel", json!("01000")),
        ("unknown_key", "/limits", json!({"fuel": "1", "more": 1})),
    ];
    for (name, pointer, value) in wrong {
        let mut job = Bench::new(name, COPY, [b"old", b"patch"]);
        *job.json.pointer_mut(pointer).unwrap() = value;
        let (exit, result) = job.run();
        assert_eq!(exit.status.code(), Some(1), "{name}: {exit:?}");
        assert_eq!(result["code"], "I_HOST", "{name}");
        assert!(!job.out.join("out").exists(), "{name}");
    }
}

/// Two ways to write one job would be two hashes for it.
#[test]
fn a_job_in_another_form_blames_the_host() {
    let job = Bench::new("form", COPY, [b"old", b"patch"]);
    let text = job.json.to_string();
    let other_forms = [
        text.replacen("\"v\":1", "\"v\":1,\"v\":1", 1),
        text.replacen("\"v\":1", "\"v\": 1", 1),
        text.replacen("\"pack\"", "\"p\\u0061ck\"", 1),
        format!("{text}\n"),
        text.replacen("{\"expect\":null,", "{", 1).replacen("\"v\"", "\"expect\":null,\"v\"", 1),
    ];
    for other in other_forms {
        assert_ne!(other, text);
        fs::write(job.job.join("job.json"), &other).unwrap();
        let (exit, result) = job.start();
        assert_eq!((exit.status.code(), &result["code"]), (Some(1), &json!("I_HOST")), "{other}");
    }
}

/// `X_HASH` would blame the codec for a mistake of ours.
#[test]
fn an_expectation_that_is_no_hash_blames_the_host() {
    for expect in ["", "abc", &sha256("new").to_uppercase()] {
        let mut job = Bench::new("no_hash", COPY, [b"old", b"new"]);
        job.json["kind"] = json!("unpack");
        job.json["expect"] = json!(expect);
        assert_eq!(job.run().1["code"], "I_HOST", "{expect:?}");
    }
}

/// The output of an earlier run must never be taken for the output of this one.
#[test]
fn an_old_output_does_not_survive_a_failure() {
    let mut job = Bench::new("old_output", COPY, [b"old", b"patch"]);
    assert_eq!(job.run().1["code"], "ok");
    assert!(job.out.join("out").exists());
    job.json["limits"]["fuel"] = json!("1");
    assert_eq!(job.run().1["code"], "X_FUEL");
    assert!(!job.out.join("out").exists());
}

#[test]
fn the_fuel_limit_is_exact() {
    let mut job = Bench::new("exact_fuel", COPY, [b"old", &[7; 100_000]]);
    let used = job.run().1["fuel"].as_str().unwrap().parse::<u64>().unwrap();
    // 100 per call and 1 per byte: two reads with data, one empty, and as many writes.
    assert!(used > 2 * (3 * 100 + 100_000), "{used}");
    job.json["limits"]["fuel"] = json!(used.to_string());
    let (_, enough) = job.run();
    assert_eq!((&enough["code"], &enough["fuel"]), (&json!("ok"), &json!(used.to_string())));
    job.json["limits"]["fuel"] = json!((used - 1).to_string());
    assert_eq!(job.run().1["code"], "X_FUEL");
}

/// Names in a module are a stranger's text. They must not forge lines of our log or fill it.
#[test]
fn names_of_a_module_are_cut_and_escaped_in_the_log() {
    let import = format!("(import \"nomon\" \"x\\0aok\\1b[2J{}\" (func))", "y".repeat(50_000));
    let rest =
        "(memory (export \"memory\") 1) (func (export \"nomon_run\") (result i32) (i32.const 0))";
    let job = Bench::new("names", &format!("(module {import} {rest})"), [b"old", b"new"]);
    let (exit, result) = job.run();
    assert_eq!(result["code"], "I_HOST");
    let log = String::from_utf8(exit.stderr).unwrap();
    assert!(log.contains("x\\nok\\u{1b}[2Jyyy"), "{log}");
    assert!(log.len() < 2_000 && log.lines().all(|line| line != "ok"), "{log}");
}

/// SBX-01: one release of the engine and one list of features, said at every start.
#[test]
fn the_version_names_the_pinned_engine_and_its_features() {
    let features = [
        "MUTABLE_GLOBAL",
        "SATURATING_FLOAT_TO_INT",
        "SIGN_EXTENSION",
        "REFERENCE_TYPES",
        "MULTI_VALUE",
        "BULK_MEMORY",
        "SIMD",
        "FLOATS",
    ];
    let exit = runner().arg("version").output().unwrap();
    let version: Value = serde_json::from_slice(&exit.stdout).unwrap();
    assert_eq!(version["wasmtime"], "48.0.12");
    assert_eq!(version["features"], json!(features));

    let (exit, result) = Bench::new("says_version", COPY, [b"old", b"new"]).run();
    let log = String::from_utf8(exit.stderr).unwrap();
    let first = format!("Wasmtime 48.0.12 with {}\n", features.join(", "));
    assert!(log.starts_with(&first), "{log}");
    assert_eq!(result["wasmtime"], "48.0.12");
}
