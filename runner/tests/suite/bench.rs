//! Shared by the tests: builds a job directory, runs the real program on it, reads the result.

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::PathBuf;
use std::process::{Command, Output};

/// A codec that stores the new tree as it is.
pub const COPY: &str = include_str!("../../../codecs/hostile/copy.wat");

pub fn sha256(bytes: impl AsRef<[u8]>) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

pub fn runner() -> Command {
    Command::new(env!("CARGO_BIN_EXE_nomon-runner"))
}

pub struct Bench {
    pub job: PathBuf,
    pub out: PathBuf,
    pub json: Value,
}

impl Bench {
    /// A job that runs `wat` on two inputs. `name` must be unique among all tests.
    pub fn new(name: &str, wat: &str, inputs: [&[u8]; 2]) -> Self {
        Self::of(name, &wat::parse_str(wat).unwrap(), inputs)
    }

    /// The same for a module that is compiled already.
    pub fn of(name: &str, wasm: &[u8], inputs: [&[u8]; 2]) -> Self {
        let mut bench = Self::empty(name, "pack", "codec.wasm", wasm);
        bench.json["inputs"] = json!([
            {"file": "old", "sha256": sha256(inputs[0])},
            {"file": "second", "sha256": sha256(inputs[1])},
        ]);
        fs::write(bench.job.join("old"), inputs[0]).unwrap();
        fs::write(bench.job.join("second"), inputs[1]).unwrap();
        bench
    }

    /// A job without inputs, as `check` has it.
    pub fn empty(name: &str, kind: &str, file: &str, wasm: &[u8]) -> Self {
        let dir = PathBuf::from(env!("CARGO_TARGET_TMPDIR")).join(name);
        drop(fs::remove_dir_all(&dir));
        let (job, out) = (dir.join("job"), dir.join("out"));
        fs::create_dir_all(&job).unwrap();
        fs::create_dir_all(&out).unwrap();
        fs::write(job.join(file), wasm).unwrap();
        let json = json!({
            "expect": null,
            "inputs": [],
            "kind": kind,
            // An hour for both clocks: only a test of a clock may depend on how busy the machine is.
            "limits": {
                "compile_ms": 3_600_000, "fuel": "1000000000", "memory": 1 << 30,
                "output": 1 << 20, "wall_ms": 3_600_000,
            },
            "module": {"file": file, "sha256": sha256(wasm)},
            "rules": sha256(["nomon:fuel:1\n", include_str!("../../fuel.json")].concat()),
            "v": 1,
        });
        Self { job, out, json }
    }

    /// Writes `job.json`.
    pub fn write(&self) {
        fs::write(self.job.join("job.json"), self.json.to_string()).unwrap();
    }

    /// Writes `job.json` and runs it.
    pub fn run(&self) -> (Output, Value) {
        self.write();
        self.start()
    }

    /// The program's exit and the content of `result.json`.
    pub fn start(&self) -> (Output, Value) {
        (runner().arg("run").args([&self.job, &self.out]).output().unwrap(), self.result())
    }

    pub fn result(&self) -> Value {
        let bytes = fs::read(self.out.join("result.json")).expect("every run leaves a result");
        let result: Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(result.to_string().as_bytes(), bytes, "canonical form");
        result
    }
}
