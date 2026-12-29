//! One job: reads `job.json`, runs the module, writes `result.json`. Both are described in
//! `docs/formats.md`, section 8.

use crate::canonical;
use crate::code::{Code, Stop, log};
use crate::codec::Codec;
use crate::engine;
use crate::facts::{
    MAX_PACKER_BYTES, MAX_STACK_BYTES, MAX_TABLE_ENTRIES, MAX_UNPACKER_BYTES, TARGET, WASMTIME,
};
use crate::host::{Host, Input, Output};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{self, Read, Seek, Write};
use std::path::Path;
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};
use wasmtime::{Error, Result, bail, ensure, format_err};

/// The stack of the guest and, beside it, room for the compiler and for host calls.
const THREAD_STACK: usize = MAX_STACK_BYTES as usize + (16 << 20);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Job {
    expect: Option<String>,
    inputs: Vec<NamedFile>,
    kind: Kind,
    limits: Limits,
    module: NamedFile,
    rules: String,
    v: u8,
}

#[derive(Clone, Copy, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
enum Kind {
    Check,
    Pack,
    Unpack,
}

impl Kind {
    /// Only `check` may say that a module is not admitted. In a run it was never checked, and
    /// that is a mistake of the host.
    fn refused(self, why: Error) -> Error {
        match self {
            Kind::Check => why,
            _ => format_err!("not a module that `check` admits: {why:#}"),
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct NamedFile {
    file: String,
    sha256: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    compile_ms: u64,
    fuel: String,
    memory: usize,
    output: u64,
    wall_ms: u64,
}

/// `result.json`. The fields stand in the order of their names, which is the canonical one.
#[derive(Serialize)]
struct Report {
    code: Code,
    compile_ms: Option<u64>,
    compressed: Option<usize>,
    fuel: Option<String>,
    machine: &'static str,
    memory: Option<usize>,
    output: Option<OutputFile>,
    run_ms: Option<u64>,
    v: u8,
    wasmtime: &'static str,
}

#[derive(Serialize)]
struct OutputFile {
    sha256: String,
    size: u64,
}

impl Report {
    fn new(code: Code) -> Self {
        Self {
            code,
            compile_ms: None,
            compressed: None,
            fuel: None,
            machine: TARGET,
            memory: None,
            output: None,
            run_ms: None,
            v: 1,
            wasmtime: WASMTIME,
        }
    }
}

/// The last module that was compiled, and its hash.
type Known = Option<(String, Codec)>;

/// Runs one job and writes its result. An error means that not even a result could be written.
///
/// The first thing on disk is a result that blames the host, so a crash can never look like
/// anything else.
pub fn run(job_dir: &Path, out_dir: &Path, known: &mut Known) -> io::Result<Code> {
    let started = Instant::now();
    match fs::remove_file(out_dir.join("out")) {
        Err(error) if error.kind() != io::ErrorKind::NotFound => return Err(error),
        _ => write_report(out_dir, &Report::new(Code::Host))?,
    }
    let report = supervise(job_dir, out_dir, started, known).unwrap_or_else(|error| {
        log(format!("{error:#}"));
        Report::new(error.downcast_ref::<Stop>().map_or(Code::Host, |stop| stop.0))
    });
    let part = out_dir.join("out.part");
    match report.output {
        Some(_) => fs::rename(part, out_dir.join("out"))?,
        // `check` never made one.
        None => drop(fs::remove_file(part)),
    }
    write_report(out_dir, &report)?;
    log(format!("peak memory of the process: {} bytes", peak_bytes()));
    Ok(report.code)
}

/// Runs the jobs that standard input names, one line each: job directory, tab, output directory.
/// Each is a job like any other, but a module that comes again is not compiled again. Standard
/// output gets the code of each.
pub fn batch() -> io::Result<Code> {
    let mut known = None;
    for line in io::stdin().lines() {
        let line = line?;
        let (job, out) = line.split_once('\t').ok_or_else(|| io::Error::other("no tab"))?;
        let code = run(Path::new(job), Path::new(out), &mut known)?;
        writeln!(io::stdout(), "{code}")?;
        // The thread of such a job may still be at work. Only a new process is clean.
        if matches!(code, Code::Timeout | Code::Stack | Code::Host) {
            return Ok(code);
        }
    }
    Ok(Code::Ok)
}

fn write_report(out_dir: &Path, report: &Report) -> io::Result<()> {
    let part = out_dir.join("result.json.part");
    fs::write(&part, serde_json::to_string(report)?)?;
    fs::rename(part, out_dir.join("result.json"))
}

/// Watches the clock while a thread of its own compiles and runs the module.
fn supervise(
    job_dir: &Path,
    out_dir: &Path,
    started: Instant,
    known: &mut Known,
) -> Result<Report> {
    let job: Job = canonical::read(&fs::read(job_dir.join("job.json"))?)?;
    let task = prepare(&job, job_dir, out_dir)?;
    let hash = job.module.sha256;
    let codec = known.take().filter(|(known, _)| *known == hash).map(|(_, codec)| codec);

    let (compiled, when_compiled) = mpsc::channel();
    let (done, when_done) = mpsc::channel();
    let compiling = Instant::now();
    let thread = thread::Builder::new()
        .stack_size(THREAD_STACK)
        .spawn(move || task.work(codec, &compiled, &done))?;

    // The clock decides, not the moment at which this thread wakes up: what came too late is late.
    let limit = Duration::from_millis(job.limits.compile_ms);
    let codec = match when_compiled.recv_timeout(limit) {
        Ok(codec) if compiling.elapsed() < limit => codec,
        // The weight of a module bounds the work of the compiler, so a slow one is a slow host.
        Ok(_) | Err(RecvTimeoutError::Timeout) => bail!(Stop(Code::Timeout)),
        Err(RecvTimeoutError::Disconnected) => return Err(job.kind.refused(reason(thread))),
    };
    *known = Some((hash, codec));
    let running = Instant::now();
    let wall = Duration::from_millis(job.limits.wall_ms);
    let mut report = match when_done.recv_timeout(wall.saturating_sub(started.elapsed())) {
        Ok(report) if started.elapsed() < wall => report,
        Ok(_) | Err(RecvTimeoutError::Timeout) => bail!(Stop(Code::Timeout)),
        Err(RecvTimeoutError::Disconnected) => return Err(reason(thread)),
    };
    report.compile_ms = Some((running - compiling).as_millis() as u64);
    if job.kind != Kind::Check {
        report.run_ms = Some(running.elapsed().as_millis() as u64);
    }
    Ok(report)
}

/// Why a thread ended early.
fn reason(thread: JoinHandle<Result<()>>) -> Error {
    match thread.join() {
        Ok(Err(error)) => error,
        _ => format_err!("the thread ended without a result"),
    }
}

/// A module, and what it runs on. `check` runs nothing.
struct Task {
    wasm: Vec<u8>,
    given: Option<Given>,
}

struct Given {
    host: Host,
    fuel: u64,
    expect: Option<String>,
}

/// Everything that can be wrong with the job itself is found here, before the module runs.
fn prepare(job: &Job, job_dir: &Path, out_dir: &Path) -> Result<Task> {
    let table = engine::fuel_table_hash();
    ensure!(job.v == 1 && job.rules == table, "this runner has format 1 and fuel table {table}");
    let inputs = if job.kind == Kind::Check { 0 } else { 2 };
    ensure!(job.inputs.len() == inputs, "a job of this kind has {inputs} inputs");
    ensure!(
        (job.kind == Kind::Unpack) == job.expect.is_some(),
        "`expect` belongs to unpack and to nothing else"
    );
    // Otherwise a mistake of ours would look like a wrong result of the codec.
    ensure!(job.expect.as_deref().is_none_or(is_sha256), "`expect` is not a hash");

    let limit = match (job.kind, &*job.module.file) {
        (Kind::Pack, _) | (Kind::Check, "pack.wasm") => MAX_PACKER_BYTES,
        (Kind::Unpack, _) | (Kind::Check, "unpack.wasm") => MAX_UNPACKER_BYTES,
        (Kind::Check, other) => bail!("a module to check is pack.wasm or unpack.wasm, not {other}"),
    };
    let module = open(job_dir, &job.module)?;
    // The file system is asked, so not one byte of a module over its limit is read.
    if module.metadata()?.len() > limit {
        return Err(job.kind.refused(Stop(Code::Size).into()));
    }
    let mut module = verified(module, &job.module)?;
    let mut wasm = Vec::new();
    module.file.read_to_end(&mut wasm)?;
    if job.kind == Kind::Check {
        return Ok(Task { wasm, given: None });
    }
    let part = File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(true)
        .open(out_dir.join("out.part"))?;
    let host = Host {
        inputs: job
            .inputs
            .iter()
            .map(|input| verified(open(job_dir, input)?, input))
            .collect::<Result<_>>()?,
        output: Output::new(part, job.limits.output),
        price: engine::fuel_table().host,
        max_memory: job.limits.memory,
        max_table: MAX_TABLE_ENTRIES as usize,
        memory_size: 0,
        memory: None,
    };
    let fuel = decimal(&job.limits.fuel)?;
    Ok(Task { wasm, given: Some(Given { host, fuel, expect: job.expect.clone() }) })
}

fn is_sha256(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

fn is_file_name(text: &str) -> bool {
    matches!(text.len(), 1..=64)
        && text.bytes().all(|byte| matches!(byte, b'a'..=b'z' | b'_' | b'.'))
}

/// Numbers written as text have exactly one form: no sign, no zero in front.
fn decimal(text: &str) -> Result<u64> {
    let number: u64 = text.parse()?;
    ensure!(number.to_string() == text, "not a plain number: {text}");
    Ok(number)
}

/// Opens a file of the job by its name, which cannot lead out of the job directory.
fn open(dir: &Path, named: &NamedFile) -> Result<File> {
    ensure!(is_file_name(&named.file), "not a file name of a job: {:?}", named.file);
    Ok(File::open(dir.join(&named.file))?)
}

/// Reads the file and refuses it if its content is not what the job names.
fn verified(mut file: File, named: &NamedFile) -> Result<Input> {
    let mut hash = Sha256::new();
    let size = io::copy(&mut io::BufReader::with_capacity(1 << 18, &mut file), &mut hash)?;
    let found = format!("{:x}", hash.finalize());
    ensure!(found == named.sha256, "{} has the hash {found}", named.file);
    file.rewind()?;
    Ok(Input { file, size })
}

impl Task {
    /// Nobody listens any more once the time is up, so what is sent may be lost.
    fn work(
        self,
        codec: Option<Codec>,
        compiled: &Sender<Codec>,
        done: &Sender<Report>,
    ) -> Result<()> {
        let codec = codec.map_or_else(|| Codec::compile(&self.wasm), Ok)?;
        let _ = compiled.send(codec.clone());
        let report = match self.given {
            Some(given) => given.run(&codec)?,
            None => Report {
                compressed: Some(zstd::bulk::compress(&self.wasm, 19)?.len()),
                ..Report::new(Code::Ok)
            },
        };
        let _ = done.send(report);
        Ok(())
    }
}

impl Given {
    fn run(self, codec: &Codec) -> Result<Report> {
        let run = codec.run(self.host, self.fuel)?;
        let mut code = run.code();
        let mut output = None;
        if code == Code::Ok {
            let (size, sha256) = run.host.output.finish()?;
            if self.expect.is_some_and(|expect| expect != sha256) {
                log(format!("the output has {size} bytes and the hash {sha256}"));
                code = Code::Hash;
            } else {
                output = Some(OutputFile { sha256, size });
            }
        }
        let (fuel, memory) = (run.fuel, run.host.memory_size);
        if code != Code::Ok {
            // Where a failed run stops depends on the machine, so its numbers are no result.
            log(format!("{code}; when it ended, not exact: fuel {fuel}, memory {memory}"));
        }
        Ok(Report {
            fuel: (code == Code::Ok).then(|| fuel.to_string()),
            memory: (code == Code::Ok).then_some(memory),
            output,
            ..Report::new(code)
        })
    }
}

/// The most memory that this process ever had.
fn peak_bytes() -> u64 {
    let mut usage = std::mem::MaybeUninit::<libc::rusage>::zeroed();
    // SAFETY: the call fills the struct that it gets, and all zeros is a valid one.
    let usage = unsafe {
        libc::getrusage(libc::RUSAGE_SELF, usage.as_mut_ptr());
        usage.assume_init()
    };
    // Linux counts in KiB, macOS in bytes.
    let unit = if cfg!(target_os = "macos") { 1 } else { 1024 };
    usage.ru_maxrss as u64 * unit
}
