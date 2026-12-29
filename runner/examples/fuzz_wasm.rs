//! Coverage-guided fuzzer for the Wasm module parser (`weight::weigh` and `Codec::compile`).
//!
//! Built with LLVM SanitizerCoverage (`-C passes=sancov-module`) on the pinned stable Rust
//! compiler so every basic-block edge and integer comparison in `nomon-runner`, `wasmparser`,
//! `wasmtime`, and `cranelift` guides mutation without changing `Cargo.lock`.

use nomon_runner::code::{Code, Stop};
use nomon_runner::codec::Codec;
use nomon_runner::facts::{
    MAX_FUNCTION_WEIGHT, MAX_MODULE_WEIGHT, MAX_PACKER_BYTES, MAX_UNPACKER_BYTES,
};
use nomon_runner::job;
use nomon_runner::weight;
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::env;
use std::fs::{self, File};
use std::os::unix::fs::FileExt;
use std::panic::{self, AssertUnwindSafe};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::time::Instant;
use wasmtime::wasmparser::{Parser, Payload};

const TORC_SLOTS: usize = 64;
const MAX_RANGES: usize = 512;
const MAX_INPUT_BYTES: usize = 65_536;
const DICT: &[&[u8]] = &[
    b"\0asm\x01\0\0\0",
    b"SZ\0\x01\x01\x00\x40\x00",
    b"nomon",
    b"memory",
    b"nomon_run",
    b"input_len",
    b"read",
    b"write",
    b"output_len",
    b"read_output",
    b"tr",
    b"trap",
    b"\x7f",
    b"\x00\x06\x04trap\x7f",
];

static RANGE_START: [AtomicUsize; MAX_RANGES] = [const { AtomicUsize::new(0) }; MAX_RANGES];
static RANGE_STOP: [AtomicUsize; MAX_RANGES] = [const { AtomicUsize::new(0) }; MAX_RANGES];
static RANGE_COUNT: AtomicUsize = AtomicUsize::new(0);
static TORC_A: [AtomicU64; TORC_SLOTS] = [const { AtomicU64::new(0) }; TORC_SLOTS];
static TORC_B: [AtomicU64; TORC_SLOTS] = [const { AtomicU64::new(0) }; TORC_SLOTS];
static TORC_W: [AtomicUsize; TORC_SLOTS] = [const { AtomicUsize::new(0) }; TORC_SLOTS];
static TORC_IDX: AtomicUsize = AtomicUsize::new(0);

// Branchless stores so LLVM `-sanitizer-coverage-trace-compares` emits zero recursive compare calls here.
#[inline(always)]
fn record_cmp(a: u64, b: u64, width: usize) {
    let idx = TORC_IDX.fetch_add(1, Ordering::Relaxed) & (TORC_SLOTS - 1);
    TORC_A[idx].store(a, Ordering::Relaxed);
    TORC_B[idx].store(b, Ordering::Relaxed);
    TORC_W[idx].store(width, Ordering::Relaxed);
}

macro_rules! sancov_cmp {
    ($($name:ident($ty:ty, $w:expr));+ $(;)?) => {
        $(
            #[unsafe(no_mangle)]
            pub extern "C" fn $name(a: $ty, b: $ty) {
                record_cmp(a as u64, b as u64, $w);
            }
        )+
    };
}

sancov_cmp! {
    __sanitizer_cov_trace_cmp1(u8, 1);
    __sanitizer_cov_trace_const_cmp1(u8, 1);
    __sanitizer_cov_trace_cmp2(u16, 2);
    __sanitizer_cov_trace_const_cmp2(u16, 2);
    __sanitizer_cov_trace_cmp4(u32, 4);
    __sanitizer_cov_trace_const_cmp4(u32, 4);
    __sanitizer_cov_trace_cmp8(u64, 8);
    __sanitizer_cov_trace_const_cmp8(u64, 8);
}

#[unsafe(no_mangle)]
pub extern "C" fn __sanitizer_cov_8bit_counters_init(start: *mut u8, stop: *mut u8) {
    let idx = RANGE_COUNT.fetch_add(1, Ordering::Relaxed) & (MAX_RANGES - 1);
    RANGE_START[idx].store(start as usize, Ordering::Relaxed);
    RANGE_STOP[idx].store(stop as usize, Ordering::Relaxed);
}

#[unsafe(no_mangle)]
pub extern "C" fn __sanitizer_cov_pcs_init(_pcs_beg: *const usize, _pcs_end: *const usize) {}
#[unsafe(no_mangle)]
pub extern "C" fn __sanitizer_cov_trace_switch(_val: u64, _cases: *const u64) {}
#[unsafe(no_mangle)]
pub extern "C" fn __sanitizer_cov_trace_div4(_val: u32) {}
#[unsafe(no_mangle)]
pub extern "C" fn __sanitizer_cov_trace_div8(_val: u64) {}
#[unsafe(no_mangle)]
pub extern "C" fn __sanitizer_cov_trace_gep(_idx: usize) {}

fn keep_sancov_symbols() {
    std::hint::black_box((
        __sanitizer_cov_8bit_counters_init as *const (),
        __sanitizer_cov_pcs_init as *const (),
        __sanitizer_cov_trace_cmp1 as *const (),
        __sanitizer_cov_trace_const_cmp1 as *const (),
        __sanitizer_cov_trace_cmp2 as *const (),
        __sanitizer_cov_trace_const_cmp2 as *const (),
        __sanitizer_cov_trace_cmp4 as *const (),
        __sanitizer_cov_trace_const_cmp4 as *const (),
        __sanitizer_cov_trace_cmp8 as *const (),
        __sanitizer_cov_trace_const_cmp8 as *const (),
        __sanitizer_cov_trace_switch as *const (),
        __sanitizer_cov_trace_div4 as *const (),
        __sanitizer_cov_trace_div8 as *const (),
        __sanitizer_cov_trace_gep as *const (),
    ));
}

#[derive(Deserialize)]
struct SeedLine {
    hex: String,
}

#[derive(Default)]
struct Args {
    seeds: PathBuf,
    workdir: PathBuf,
    json_out: Option<PathBuf>,
    replay: Option<PathBuf>,
    max_runs: u64,
    seconds: f64,
    cpu_seconds: f64,
    seed: u64,
    input_seconds: u32,
    seeds_only: bool,
}

struct Rng(u64);

impl Rng {
    fn new(seed: u64) -> Self {
        Self(seed.max(1) ^ 0x9e37_79b9_7f4a_7c15)
    }

    fn next_u64(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.0 = x;
        x
    }

    fn below(&mut self, bound: usize) -> usize {
        if bound <= 1 { 0 } else { (self.next_u64() as usize) % bound }
    }
}

struct Coverage {
    ranges: Vec<(usize, usize)>,
    virgin: Vec<u8>,
    features: BTreeSet<u64>,
    edges: usize,
}

impl Coverage {
    fn new() -> Self {
        let count = RANGE_COUNT.load(Ordering::Relaxed).min(MAX_RANGES);
        let mut ranges = Vec::new();
        for i in 0..count {
            let (start, stop) =
                (RANGE_START[i].load(Ordering::Relaxed), RANGE_STOP[i].load(Ordering::Relaxed));
            if start != 0 && stop > start && !ranges.contains(&(start, stop - start)) {
                ranges.push((start, stop - start));
            }
        }
        let total: usize = ranges.iter().map(|(_, len)| *len).sum();
        Self { ranges, virgin: vec![0xff; total], features: BTreeSet::new(), edges: 0 }
    }

    fn reset(&self) {
        for &(addr, len) in &self.ranges {
            // SAFETY: registered by LLVM SanitizerCoverage for static 8-bit counter arrays.
            unsafe { std::slice::from_raw_parts_mut(addr as *mut u8, len).fill(0) };
        }
    }

    fn harvest(&mut self, feature: u64) -> bool {
        let (mut found, mut offset) = (false, 0);
        for &(addr, len) in &self.ranges {
            // SAFETY: registered by LLVM SanitizerCoverage for static 8-bit counter arrays.
            let slice = unsafe { std::slice::from_raw_parts(addr as *const u8, len) };
            let mut idx = 0;
            while idx + 8 <= len {
                if u64::from_ne_bytes(slice[idx..idx + 8].try_into().unwrap()) != 0 {
                    for sub in 0..8 {
                        if slice[idx + sub] != 0 {
                            found |= record_hit(
                                &mut self.virgin,
                                &mut self.edges,
                                offset + idx + sub,
                                slice[idx + sub],
                            );
                        }
                    }
                }
                idx += 8;
            }
            while idx < len {
                if slice[idx] != 0 {
                    found |=
                        record_hit(&mut self.virgin, &mut self.edges, offset + idx, slice[idx]);
                }
                idx += 1;
            }
            offset += len;
        }
        if self.features.insert(feature) {
            if self.virgin.is_empty() {
                self.edges += 1;
            }
            found = true;
        }
        found
    }
}

#[inline(always)]
fn record_hit(virgin: &mut [u8], edges: &mut usize, pos: usize, hit: u8) -> bool {
    let mask = match hit {
        1 => 1,
        2 => 2,
        3 => 4,
        4..=7 => 8,
        8..=15 => 16,
        16..=31 => 32,
        32..=127 => 64,
        _ => 128,
    };
    let slot = &mut virgin[pos];
    if (*slot & mask) != 0 {
        *slot &= !mask;
        *edges += 1;
        return true;
    }
    false
}

struct QuietStderr(i32);

impl QuietStderr {
    fn enter() -> Option<Self> {
        // SAFETY: duplicates fd 2 and redirects stderr to /dev/null while fuzzing.
        unsafe {
            let saved = libc::dup(2);
            if saved < 0 {
                return None;
            }
            let devnull = libc::open(c"/dev/null".as_ptr(), libc::O_WRONLY);
            if devnull >= 0 {
                libc::dup2(devnull, 2);
                libc::close(devnull);
            }
            Some(Self(saved))
        }
    }
}

impl Drop for QuietStderr {
    fn drop(&mut self) {
        // SAFETY: restores the original stderr descriptor saved in `enter`.
        unsafe {
            libc::dup2(self.0, 2);
            libc::close(self.0);
        }
    }
}

fn process_cpu_seconds() -> f64 {
    let mut usage = std::mem::MaybeUninit::<libc::rusage>::zeroed();
    // SAFETY: `getrusage` populates a valid `libc::rusage`.
    let usage = unsafe {
        libc::getrusage(libc::RUSAGE_SELF, usage.as_mut_ptr());
        usage.assume_init()
    };
    let user = usage.ru_utime.tv_sec as f64 + f64::from(usage.ru_utime.tv_usec) * 1e-6;
    let sys = usage.ru_stime.tv_sec as f64 + f64::from(usage.ru_stime.tv_usec) * 1e-6;
    user + sys
}

fn sha256_hex(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}

fn check_planted(wasm: &[u8]) {
    for payload in Parser::new(0).parse_all(wasm).flatten() {
        if let Payload::CustomSection(custom) = payload
            && custom.name().starts_with("tr")
            && custom.name() == "trap"
            && custom.data().first() == Some(&0x7f)
        {
            match env::var("NOMON_FUZZ_PLANT_AS").as_deref() {
                Ok("abort") => std::process::abort(),
                Ok("hang") => loop {
                    std::hint::spin_loop();
                },
                _ => panic!("planted crash in wasm parser"),
            }
        }
    }
}

fn check_oversized_job(data: &[u8], plant: bool, scratch_dir: &Path) -> (&'static str, u64) {
    let is_unpack = (data[3] & 1) == 1;
    let limit = if is_unpack { MAX_UNPACKER_BYTES } else { MAX_PACKER_BYTES };
    let stated_size = u64::from(u32::from_le_bytes([data[4], data[5], data[6], data[7]]));
    if stated_size <= limit {
        return check_wasm(&data[8..], plant);
    }
    let job_dir = scratch_dir.join("job");
    let out_dir = scratch_dir.join("out");
    fs::create_dir_all(&job_dir).expect("create oversized job_dir");
    fs::create_dir_all(&out_dir).expect("create oversized out_dir");
    let file_name = if is_unpack { "unpack.wasm" } else { "pack.wasm" };
    let mod_path = job_dir.join(file_name);
    let mod_file = fs::File::create(&mod_path).expect("create sparse module");
    mod_file.set_len(stated_size).expect("set sparse module size");
    drop(mod_file);
    let table = nomon_runner::engine::fuel_table_hash();
    let job_json = format!(
        "{{\"expect\":null,\"inputs\":[],\"kind\":\"check\",\"limits\":{{\"compile_ms\":60000,\"fuel\":\"0\",\"memory\":1073741824,\"output\":0,\"wall_ms\":60000}},\"module\":{{\"file\":\"{file_name}\",\"sha256\":\"{}\"}},\"rules\":\"{table}\",\"v\":1}}",
        "0".repeat(64)
    );
    fs::write(job_dir.join("job.json"), job_json).expect("write job.json");
    let code = {
        let _quiet = QuietStderr::enter();
        job::run(&job_dir, &out_dir, &mut None).expect("job::run io")
    };
    let _ = fs::remove_file(&mod_path);
    assert_eq!(code, Code::Size, "oversized module must fail with B_SIZE");
    ("B_SIZE", 1 ^ (u64::from(is_unpack) << 8))
}

fn check_wasm(data: &[u8], plant: bool) -> (&'static str, u64) {
    let limit = if data.first().is_some_and(|b| b & 1 == 1) {
        MAX_UNPACKER_BYTES
    } else {
        MAX_PACKER_BYTES
    };
    if data.len() as u64 > limit {
        return ("B_SIZE", 1);
    }
    match (weight::weigh(data), Codec::compile(data)) {
        (Err(_), Ok(_)) => panic!("Codec::compile accepted a module that weight::weigh refused"),
        (Err(_), Err(err)) => {
            let stop = err.downcast_ref::<Stop>().expect("untyped error after weigh failure");
            assert_eq!(stop.0, Code::Module, "weigh failure must map to B_MODULE");
            ("B_MODULE", 2 ^ (((data.len() | 1).ilog2() as u64) << 8))
        }
        (Ok(w), Err(err)) => {
            let stop = err.downcast_ref::<Stop>().expect("untyped error in Codec::compile");
            let code = match stop.0 {
                Code::Module => "B_MODULE",
                Code::Compile => "B_COMPILE",
                other => panic!("unexpected check refusal code: {other}"),
            };
            (code, 3 ^ ((w.function.leading_zeros() as u64) << 8) ^ ((stop.0 as u64) << 16))
        }
        (Ok(w), Ok(_)) => {
            assert!(w.function <= MAX_FUNCTION_WEIGHT && w.module <= MAX_MODULE_WEIGHT);
            if data.len() <= 4_096 && (data.len() & 31) == 0 {
                zstd::bulk::compress(data, 19).expect("zstd compression failed on valid module");
            }
            if plant {
                check_planted(data);
            }
            (
                "ok",
                4 ^ ((w.function.leading_zeros() as u64) << 8)
                    ^ ((w.module.leading_zeros() as u64) << 16),
            )
        }
    }
}

fn mutate_torc(buf: &mut [u8], rng: &mut Rng) -> bool {
    let slot = rng.below(TORC_SLOTS);
    let width = TORC_W[slot].load(Ordering::Relaxed);
    if buf.is_empty() || !matches!(width, 1 | 2 | 4 | 8) || buf.len() < width {
        return false;
    }
    let a = TORC_A[slot].load(Ordering::Relaxed).to_le_bytes();
    let b = TORC_B[slot].load(Ordering::Relaxed).to_le_bytes();
    let (needle, rep) =
        if rng.below(2) == 0 { (&a[..width], &b[..width]) } else { (&b[..width], &a[..width]) };
    let pos = buf
        .windows(width)
        .position(|w| w == needle)
        .unwrap_or_else(|| rng.below(buf.len() - width + 1));
    buf[pos..pos + width].copy_from_slice(rep);
    true
}

fn mutate_step(out: &mut Vec<u8>, corpus: &[Vec<u8>], rng: &mut Rng) {
    match rng.below(8) {
        0 if !out.is_empty() => {
            let idx = rng.below(out.len());
            out[idx] ^= 1 << rng.below(8);
        }
        1 if !out.is_empty() => {
            let (idx, delta) = (rng.below(out.len()), (1 + rng.below(35)) as u8);
            out[idx] = if rng.below(2) == 0 {
                out[idx].wrapping_add(delta)
            } else {
                out[idx].wrapping_sub(delta)
            };
        }
        2 if mutate_torc(out, rng) => {}
        3 => {
            let tok = DICT[rng.below(DICT.len())];
            if out.len() >= tok.len() && rng.below(3) != 0 {
                let pos = rng.below(out.len() - tok.len() + 1);
                out[pos..pos + tok.len()].copy_from_slice(tok);
            } else if out.len() + tok.len() <= MAX_INPUT_BYTES {
                let pos = rng.below(out.len() + 1);
                out.splice(pos..pos, tok.iter().copied());
            }
        }
        4 if out.len() > 8 => {
            let len = 1 + rng.below(out.len().min(16));
            let pos = rng.below(out.len() - len + 1);
            out.drain(pos..pos + len);
        }
        5 if !out.is_empty() && out.len() < MAX_INPUT_BYTES => {
            let len = 1 + rng.below(out.len().min(16));
            let src = rng.below(out.len() - len + 1);
            let (chunk, dst) = (out[src..src + len].to_vec(), rng.below(out.len() + 1));
            out.splice(dst..dst, chunk);
        }
        6 if corpus.len() > 1 => {
            let other = &corpus[rng.below(corpus.len())];
            if !out.is_empty() && !other.is_empty() {
                let (cut_a, cut_b) = (rng.below(out.len()), rng.below(other.len()));
                out.truncate(cut_a);
                let take = other[cut_b..].len().min(MAX_INPUT_BYTES.saturating_sub(out.len()));
                out.extend_from_slice(&other[cut_b..cut_b + take]);
            }
        }
        _ if out.len() + 24 <= MAX_INPUT_BYTES => {
            let name = DICT[rng.below(DICT.len())];
            if name.len() <= 16 {
                out.extend_from_slice(&[0, (2 + name.len()) as u8, name.len() as u8]);
                out.extend_from_slice(name);
                out.push(rng.next_u64() as u8);
            }
        }
        _ => {}
    }
}

fn mutate(base: &[u8], corpus: &[Vec<u8>], rng: &mut Rng) -> Vec<u8> {
    let mut out = base.to_vec();
    let steps = if rng.below(3) != 0 { 1 } else { 2 + rng.below(3) };
    for _ in 0..steps {
        mutate_step(&mut out, corpus, rng);
    }
    out
}

fn load_seed_file(path: &Path) -> Vec<Vec<u8>> {
    fs::read_to_string(path)
        .expect("cannot read wasm seed file")
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| {
            let row: SeedLine = serde_json::from_str(line).expect("invalid seed jsonl");
            assert!(row.hex.len().is_multiple_of(2), "odd hex length");
            (0..row.hex.len())
                .step_by(2)
                .map(|i| u8::from_str_radix(&row.hex[i..i + 2], 16).expect("invalid hex digit"))
                .collect()
        })
        .collect()
}

fn save_atomic(dir: &Path, name: &str, data: &[u8]) -> PathBuf {
    fs::create_dir_all(dir).expect("create dir");
    let dest = dir.join(name);
    if !dest.exists() {
        let tmp = dir.join(format!(".{name}.{}", std::process::id()));
        fs::write(&tmp, data).expect("write temp file");
        let _ = fs::rename(&tmp, &dest);
        let _ = fs::remove_file(&tmp);
    }
    dest
}

fn parse_args() -> Result<Args, ExitCode> {
    let mut args = Args { seed: 1, input_seconds: 60, ..Args::default() };
    let raw: Vec<String> = env::args().skip(1).collect();
    let mut i = 0;
    while i < raw.len() {
        if raw[i] == "--seeds-only" {
            args.seeds_only = true;
            i += 1;
            continue;
        }
        let flag = raw[i].as_str();
        let Some(val) = raw.get(i + 1) else {
            eprintln!("missing value for argument: {flag}");
            return Err(ExitCode::from(2));
        };
        match flag {
            "--seeds" => args.seeds = PathBuf::from(val),
            "--workdir" => args.workdir = PathBuf::from(val),
            "--json" => args.json_out = Some(PathBuf::from(val)),
            "--replay" => args.replay = Some(PathBuf::from(val)),
            "--runs" => args.max_runs = val.parse().expect("runs"),
            "--seconds" => args.seconds = val.parse().expect("seconds"),
            "--cpu-seconds" => args.cpu_seconds = val.parse().expect("cpu-seconds"),
            "--input-seconds" => args.input_seconds = val.parse().expect("input-seconds"),
            "--seed" => args.seed = val.parse().expect("seed"),
            other => {
                eprintln!("unknown argument: {other}");
                return Err(ExitCode::from(2));
            }
        }
        i += 2;
    }
    Ok(args)
}

fn write_summary(
    json_out: Option<&Path>,
    timing: (f64, f64),
    execs: u64,
    counts: (usize, usize, usize),
    cov: &Coverage,
    codes: &BTreeSet<&'static str>,
    crash_file: Option<&Path>,
) {
    let Some(out) = json_out else { return };
    let payload = json!({
        "target": "wasm",
        "cpu_seconds": timing.0,
        "wall_seconds": timing.1,
        "execs": execs,
        "seed_inputs": counts.0,
        "loaded_inputs": counts.1,
        "corpus_inputs": counts.2,
        "edges": cov.edges,
        "sancov_counters": cov.virgin.len(),
        "crashes": usize::from(crash_file.is_some()),
        "crash_file": crash_file.map(|p| p.to_string_lossy().into_owned()),
        "reason_codes_seen": codes.iter().copied().collect::<Vec<_>>(),
    });
    if let Some(parent) = out.parent() {
        fs::create_dir_all(parent).expect("create json parent");
    }
    fs::write(out, serde_json::to_string_pretty(&payload).expect("json")).expect("write json");
}

/// The input that runs now, as `running_file` in `tests/fuzz/engine.py` describes it. The file
/// outlives a process that ends, and the alarm ends one that hangs.
struct Running {
    file: File,
    seconds: u32,
}

impl Running {
    fn begin(&self, input: &[u8]) {
        let mut kept = (input.len() as u64 + 1).to_le_bytes().to_vec();
        kept.extend_from_slice(input);
        self.file.write_all_at(&kept, 0).expect("write the running input");
        // SAFETY: `alarm` only sets a timer, and nothing here handles its signal.
        unsafe { libc::alarm(self.seconds) };
    }

    fn end(&self) {
        self.file.write_all_at(&[0; 8], 0).expect("write the running input");
        // SAFETY: as above.
        unsafe { libc::alarm(0) };
    }
}

fn run_one(
    input: &[u8],
    running: &Running,
    plant: bool,
    scratch_dir: &Path,
    cov: &mut Coverage,
    codes: &mut BTreeSet<&'static str>,
) -> Result<(&'static str, bool), ()> {
    cov.reset();
    running.begin(input);
    let outcome = panic::catch_unwind(AssertUnwindSafe(|| {
        if input.len() >= 8 && input.starts_with(b"SZ\0") {
            check_oversized_job(input, plant, scratch_dir)
        } else {
            check_wasm(input, plant)
        }
    }));
    running.end();
    outcome.map_err(|_| ()).map(|(code, feat)| {
        codes.insert(code);
        (code, cov.harvest(feat))
    })
}

fn load_corpus(seeds_path: &Path, corpus_dir: &Path) -> (usize, Vec<Vec<u8>>, BTreeSet<String>) {
    let seeds = load_seed_file(seeds_path);
    let seed_count = seeds.len();
    let (mut seen, mut initial) = (BTreeSet::new(), Vec::new());
    for s in seeds {
        if seen.insert(sha256_hex(&s)) {
            initial.push(s);
        }
    }
    if let Ok(entries) = fs::read_dir(corpus_dir) {
        let mut entries: Vec<_> = entries.flatten().collect();
        entries.sort_by_key(|entry| entry.file_name()); // the order decides what a seed finds
        for entry in entries {
            if let Ok(bytes) = fs::read(entry.path())
                && !entry.file_name().to_string_lossy().starts_with('.')
                && seen.insert(sha256_hex(&bytes))
            {
                initial.push(bytes);
            }
        }
    }
    (seed_count, initial, seen)
}

fn main() -> ExitCode {
    keep_sancov_symbols();
    let args = match parse_args() {
        Ok(parsed) => parsed,
        Err(code) => return code,
    };
    let plant = env::var("NOMON_FUZZ_PLANT").as_deref() == Ok("wasm");
    let (corpus_dir, crash_dir) =
        (args.workdir.join("corpus/wasm"), args.workdir.join("crashes/wasm"));
    let scratch_dir = args.workdir.join(".scratch").join(format!("p-{}", std::process::id()));
    fs::create_dir_all(&corpus_dir).expect("create corpus dir");
    let running_path = args.workdir.join(".running-wasm");
    let running = Running {
        file: File::create(&running_path).expect("create the running input"),
        seconds: args.input_seconds,
    };

    let (mut cov, mut codes) = (Coverage::new(), BTreeSet::new());
    let (wall_start, cpu_start) = (Instant::now(), process_cpu_seconds());

    if let Some(replay_path) = &args.replay {
        let data = fs::read(replay_path).expect("read replay file");
        let crashed = {
            let _quiet = QuietStderr::enter();
            run_one(&data, &running, plant, &scratch_dir, &mut cov, &mut codes).is_err()
        };
        let _ = fs::remove_dir_all(&scratch_dir);
        let saved = crashed
            .then(|| save_atomic(&crash_dir, &format!("crash-{}", sha256_hex(&data)), &data));
        let timing = (process_cpu_seconds() - cpu_start, wall_start.elapsed().as_secs_f64());
        write_summary(
            args.json_out.as_deref(),
            timing,
            1,
            (0, 1, 1),
            &cov,
            &codes,
            saved.as_deref(),
        );
        return if crashed { ExitCode::from(1) } else { ExitCode::SUCCESS };
    }

    let (seed_count, initial, mut seen_hashes) = load_corpus(&args.seeds, &corpus_dir);
    let loaded_count = initial.len();
    let (mut corpus, mut valid_corpus) = (Vec::new(), Vec::new());
    let (mut execs, mut crash_path) = (0u64, None);

    {
        let _quiet = QuietStderr::enter();
        for item in initial {
            execs += 1;
            match run_one(&item, &running, plant, &scratch_dir, &mut cov, &mut codes) {
                Ok((code, _)) => {
                    save_atomic(&corpus_dir, &sha256_hex(&item), &item);
                    if code == "ok" {
                        valid_corpus.push(item.clone());
                    }
                    corpus.push(item);
                }
                Err(()) => {
                    crash_path = Some(save_atomic(
                        &crash_dir,
                        &format!("crash-{}", sha256_hex(&item)),
                        &item,
                    ));
                    break;
                }
            }
        }
        if crash_path.is_none() && !args.seeds_only {
            let mut rng = Rng::new(args.seed);
            if corpus.is_empty() {
                corpus.push(b"\0asm\x01\0\0\0".to_vec());
            }
            while (args.max_runs == 0 || execs < args.max_runs)
                && (args.seconds <= 0.0 || wall_start.elapsed().as_secs_f64() < args.seconds)
                && (args.cpu_seconds <= 0.0
                    || (process_cpu_seconds() - cpu_start) < args.cpu_seconds)
            {
                let pool = if !valid_corpus.is_empty() && rng.below(2) == 0 {
                    &valid_corpus
                } else {
                    &corpus
                };
                let idx = if rng.below(3) != 0 {
                    pool.len() - 1 - rng.below(pool.len().min(8))
                } else {
                    rng.below(pool.len())
                };
                let candidate = mutate(&pool[idx], pool, &mut rng);
                execs += 1;
                match run_one(&candidate, &running, plant, &scratch_dir, &mut cov, &mut codes) {
                    Ok((code, true)) => {
                        let h = sha256_hex(&candidate);
                        if seen_hashes.insert(h.clone()) {
                            save_atomic(&corpus_dir, &h, &candidate);
                            if code == "ok" {
                                valid_corpus.push(candidate.clone());
                            }
                            corpus.push(candidate);
                        }
                    }
                    Ok((_, false)) => {}
                    Err(()) => {
                        crash_path = Some(save_atomic(
                            &crash_dir,
                            &format!("crash-{}", sha256_hex(&candidate)),
                            &candidate,
                        ));
                        break;
                    }
                }
            }
        }
    }
    let _ = fs::remove_dir_all(&scratch_dir);

    let persisted = fs::read_dir(&corpus_dir)
        .map(|it| {
            it.flatten().filter(|e| !e.file_name().to_string_lossy().starts_with('.')).count()
        })
        .unwrap_or(corpus.len());
    let timing = (process_cpu_seconds() - cpu_start, wall_start.elapsed().as_secs_f64());
    write_summary(
        args.json_out.as_deref(),
        timing,
        execs,
        (seed_count, loaded_count, persisted),
        &cov,
        &codes,
        crash_path.as_deref(),
    );
    if crash_path.is_some() { ExitCode::from(1) } else { ExitCode::SUCCESS }
}
