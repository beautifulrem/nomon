//! Many pieces with one module: compiled once, and nothing is carried from one to the next.

use crate::bench::{Bench, COPY, runner};
use serde_json::json;
use std::fs;
use std::io::Write;
use std::process::{Output, Stdio};

/// Runs the jobs in one process.
pub fn batch(jobs: &[&Bench]) -> Output {
    let mut child =
        runner().arg("batch").stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
    let mut lines = child.stdin.take().unwrap();
    for job in jobs {
        job.write();
        // The program may have ended after an earlier job.
        drop(writeln!(lines, "{}\t{}", job.job.display(), job.out.display()));
    }
    drop(lines);
    child.wait_with_output().unwrap()
}

/// Writes how often it was started, by a counter in memory and by one in a global.
const COUNTER: &str = r#"(module
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 1)
  (global $runs (mut i32) (i32.const 0))
  (func (export "nomon_run") (result i32)
    (global.set $runs (i32.add (global.get $runs) (i32.const 1)))
    (i32.store8 (i32.const 0) (global.get $runs))
    (i32.store8 (i32.const 1) (i32.add (i32.load8_u (i32.const 1)) (i32.const 1)))
    (call $write (i32.const 0) (i32.const 2))
    (i32.const 0)))"#;

#[test]
fn every_piece_gets_a_fresh_instance() {
    let jobs = [
        Bench::new("piece_1", COUNTER, [b"old", b"new"]),
        Bench::new("piece_2", COUNTER, [b"old", b"new"]),
        Bench::new("piece_3", COPY, [b"old", b"another module"]),
        Bench::new("piece_4", COUNTER, [b"old", b"new"]),
    ];
    let exit = batch(&jobs.each_ref());
    assert!(exit.status.success(), "{exit:?}");
    assert_eq!(exit.stdout, b"ok\nok\nok\nok\n");
    for (job, output) in
        jobs.iter().zip([&b"\x01\x01"[..], b"\x01\x01", b"another module", b"\x01\x01"])
    {
        assert_eq!(job.result()["code"], "ok");
        assert_eq!(fs::read(job.out.join("out")).unwrap(), output);
        let (batched, single) = (job.result()["fuel"].clone(), job.run().1["fuel"].clone());
        assert_eq!(batched, single);
    }
}

#[test]
fn a_failed_piece_does_not_stop_the_others() {
    let mut poor = Bench::new("poor_piece", COPY, [b"old", b"new"]);
    poor.json["limits"]["fuel"] = json!("1");
    let rich = Bench::new("rich_piece", COPY, [b"old", b"new"]);
    let exit = batch(&[&poor, &rich]);
    assert!(exit.status.success(), "{exit:?}");
    assert_eq!(exit.stdout, b"X_FUEL\nok\n");
}

/// After a failure of the machine, a thread may still be at work. Only a new process is clean.
#[test]
fn a_failure_of_the_host_ends_the_batch() {
    let mut slow = Bench::new("slow_piece", COPY, [b"old", b"new"]);
    slow.json["limits"]["compile_ms"] = json!(0);
    let next = Bench::new("next_piece", COPY, [b"old", b"new"]);
    let exit = batch(&[&slow, &next]);
    assert_eq!(exit.status.code(), Some(1));
    assert_eq!(exit.stdout, b"I_TIMEOUT\n");
    assert!(!next.out.join("result.json").exists());
}
