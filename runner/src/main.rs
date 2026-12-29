//! Runs one codec module under exact limits. `docs/engine.md`, sections 2 to 4, is the design.

use nomon_runner::code::{Code, log};
use nomon_runner::probe::Found;
use nomon_runner::{engine, facts, job, probe};
use serde_json::{Value, json};
use std::env;
use std::path::Path;
use std::process::ExitCode;

const USAGE: &str = "usage: nomon-runner run <job directory> <output directory>
       nomon-runner batch    (reads lines: job directory, tab, output directory)
       nomon-runner probe    (lists what the jail must refuse)
       nomon-runner probe <attempt> <file outside of the jail>
       nomon-runner version";

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    let code = match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["run", ..] | ["batch"] if !pinned() => return ExitCode::from(2),
        ["run", job, out] => job::run(Path::new(job), Path::new(out), &mut None),
        ["batch"] => job::batch(),
        ["probe"] => {
            probe::ATTEMPTS.iter().for_each(|(name, _)| println!("{name}"));
            return ExitCode::SUCCESS;
        }
        ["probe", name, secret] => return probe(name, Path::new(secret)),
        ["version"] => {
            println!("{}", version());
            return ExitCode::SUCCESS;
        }
        _ => {
            eprintln!("{USAGE}");
            return ExitCode::from(2);
        }
    };
    match code {
        Ok(Code::Ok) => ExitCode::SUCCESS,
        Ok(_) => ExitCode::from(1),
        Err(error) => {
            log(format!("no result written: {error}"));
            ExitCode::from(2)
        }
    }
}

/// Says at every start which engine this is. `false` if it is not the one of the rules.
fn pinned() -> bool {
    let build = engine::pinned(facts::WASMTIME, &engine::feature_names());
    log(build.as_ref().map_or_else(|error| format!("no job is run: {error}"), String::clone));
    build.is_ok()
}

/// Success means that the attempt was refused. One that could not look has an exit of its own,
/// so that a jail which hides what the attempt reads does not pass for one that refuses.
fn probe(name: &str, secret: &Path) -> ExitCode {
    let Some((_, attempt)) = probe::ATTEMPTS.iter().find(|(known, _)| *known == name) else {
        log(format!("no attempt has the name {name}"));
        return ExitCode::from(2);
    };
    let (said, exit) = match attempt(secret) {
        Found::Possible => ("possible".into(), 1),
        Found::Refused(why) => (format!("refused, {why}"), 0),
        Found::Unknown(error) => (format!("could not look, {error}"), 3),
    };
    log(format!("{name}: {said}"));
    ExitCode::from(exit)
}

fn version() -> Value {
    json!({
        "features": engine::feature_names(),
        "fuel": engine::fuel_table_hash(),
        "runner": env!("CARGO_PKG_VERSION"),
        "target": facts::TARGET,
        "v": 1,
        "wasmtime": facts::WASMTIME,
    })
}
