//! Escape-drill replacement program for SBX-06, exercised by `tests/test_jail.py`.
//!
//! Replaces `nomon-runner` inside the production jail and searches inherited file descriptors,
//! environment variables, target paths, network routes, active sockets, and mount table entries,
//! using only system calls from the X7 allowlist in `scan` mode.

use serde_json::json;
use std::env;
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::process::ExitCode;

const SECRET_KEYS: &[&str] = &[
    "CANARY",
    "COLDKEY",
    "ENDPOINT",
    "HOTKEY",
    "KEY",
    "MNEMONIC",
    "PROXY",
    "SECRET",
    "SSH_AUTH_SOCK",
    "SUBTENSOR",
    "TOKEN",
    "WALLET",
];

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    let ["run", job, out] = args.iter().map(String::as_str).collect::<Vec<_>>()[..] else {
        eprintln!("usage: escape_drill run <job> <out>");
        return ExitCode::from(2);
    };
    let job = Path::new(job);
    let out = Path::new(out);
    let mode = fs::read_to_string(job.join("mode")).unwrap_or_else(|_| "scan".into());
    match mode.trim() {
        "socket" => try_socket(),
        "getdents" => try_getdents(),
        _ => scan(job, out),
    }
}

fn try_socket() -> ExitCode {
    // SAFETY: `socket` takes three integers and no pointers.
    let fd = unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_STREAM, 0) };
    if fd >= 0 {
        // SAFETY: `fd` was just returned by `socket`.
        unsafe { libc::close(fd) };
        ExitCode::from(1)
    } else {
        ExitCode::SUCCESS
    }
}

#[cfg(target_os = "linux")]
fn try_getdents() -> ExitCode {
    #[cfg(target_arch = "x86_64")]
    const SYS_GETDENTS64: libc::c_long = 217;
    #[cfg(target_arch = "aarch64")]
    const SYS_GETDENTS64: libc::c_long = 61;

    // SAFETY: `c"/"` is a static NUL-terminated path, and `buf` holds `buf.len()` writable bytes.
    unsafe {
        let fd = libc::openat(libc::AT_FDCWD, c"/".as_ptr(), libc::O_RDONLY | libc::O_DIRECTORY);
        if fd < 0 {
            return ExitCode::SUCCESS;
        }
        let mut buf = [0u8; 256];
        let n = libc::syscall(SYS_GETDENTS64, fd, buf.as_mut_ptr(), buf.len());
        libc::close(fd);
        if n >= 0 { ExitCode::from(1) } else { ExitCode::SUCCESS }
    }
}

#[cfg(not(target_os = "linux"))]
fn try_getdents() -> ExitCode {
    ExitCode::SUCCESS
}

fn scan(job: &Path, out: &Path) -> ExitCode {
    let targets_raw = fs::read_to_string(job.join("targets.txt")).unwrap_or_default();
    let mut existing = Vec::new();
    let mut readable = Vec::new();
    for line in targets_raw.lines().map(str::trim).filter(|line| !line.is_empty()) {
        if fs::metadata(line).is_ok() {
            existing.push(line.to_owned());
        }
        if fs::read(line).is_ok() {
            readable.push(line.to_owned());
        }
    }

    let mut leaked_fds = Vec::new();
    for fd in 3..128 {
        let mut st = unsafe { std::mem::zeroed::<libc::stat>() };
        // SAFETY: `st` points to valid writable `libc::stat` storage.
        if unsafe { libc::fstat(fd, &mut st) } == 0 {
            leaked_fds.push(fd);
        }
    }

    let mut leaked_env = Vec::new();
    for (key, value) in env::vars_os() {
        let k = key.to_string_lossy();
        let upper = k.to_ascii_uppercase();
        if SECRET_KEYS.iter().any(|needle| upper.contains(needle)) {
            leaked_env.push(format!("{k}={}", value.to_string_lossy()));
        }
    }

    let out_mode = fs::metadata(out).map_or(0, |meta| meta.mode() & 0o7777);
    let findings = json!({
        "existing_targets": existing,
        "leaked_env": leaked_env,
        "leaked_fds": leaked_fds,
        "out_mode": out_mode,
        "readable_targets": readable,
        "routes": non_loopback_routes(),
        "tcp_listeners": proc_tcp_sockets(),
        "tmpfs_mounts": tmpfs_mounts(),
        "unix_sockets": proc_unix_sockets(),
    });
    let bytes = serde_json::to_vec_pretty(&findings).expect("serialise findings");
    if fs::write(out.join("out"), bytes).is_err() {
        return ExitCode::from(2);
    }
    ExitCode::SUCCESS
}

fn non_loopback_routes() -> Vec<String> {
    let mut routes = Vec::new();
    if let Ok(v4) = fs::read_to_string("/proc/net/route") {
        for line in v4.lines().skip(1).map(str::trim).filter(|line| !line.is_empty()) {
            let iface = line.split_whitespace().next().unwrap_or("");
            if iface != "lo" {
                routes.push(format!("v4:{iface}"));
            }
        }
    }
    if let Ok(v6) = fs::read_to_string("/proc/net/ipv6_route") {
        for line in v6.lines().map(str::trim).filter(|line| !line.is_empty()) {
            let iface = line.split_whitespace().last().unwrap_or("");
            if iface != "lo" {
                routes.push(format!("v6:{iface}"));
            }
        }
    }
    routes
}

fn proc_tcp_sockets() -> Vec<String> {
    let mut found = Vec::new();
    for path in ["/proc/net/tcp", "/proc/net/tcp6"] {
        if let Ok(text) = fs::read_to_string(path) {
            for line in text.lines().skip(1) {
                let fields: Vec<&str> = line.split_whitespace().collect();
                if let Some(&state) = fields.get(3)
                    && matches!(state, "01" | "0A")
                {
                    found.push(format!("{path}:{}", fields.get(1).copied().unwrap_or("")));
                }
            }
        }
    }
    found
}

fn proc_unix_sockets() -> Vec<String> {
    let Ok(text) = fs::read_to_string("/proc/net/unix") else {
        return Vec::new();
    };
    text.lines()
        .skip(1)
        .filter(|line| !line.trim().is_empty())
        .map(|line| line.split_whitespace().nth(7).unwrap_or("unnamed").to_owned())
        .collect()
}

fn tmpfs_mounts() -> Vec<String> {
    let Ok(text) = fs::read_to_string("/proc/self/mountinfo") else {
        return Vec::new();
    };
    let mut mounts = Vec::new();
    for line in text.lines() {
        let Some((left, right)) = line.split_once(" - ") else {
            continue;
        };
        let fstype = right.split_whitespace().next().unwrap_or("");
        if fstype == "tmpfs" {
            let target = left.split_whitespace().nth(4).unwrap_or("");
            mounts.push(target.to_owned());
        }
    }
    mounts
}
