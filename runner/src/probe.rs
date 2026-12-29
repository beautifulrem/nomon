//! Attempts at what the jail has to make impossible (`docs/engine.md`, section 3).
//!
//! One attempt for each start of the program, because the jail may answer by killing it. Outside
//! of a jail every attempt works; one that fails there as well would prove nothing. An attempt
//! that only looks, and cannot, has found nothing: that is neither a refusal nor a leak.

use std::fs::{self, File};
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::thread;

/// The most that the whole process may have, first thread not counted.
const THREADS: usize = 8;
const MEMORY: usize = 1_408 << 20;

/// What an attempt found. Only `Refused` is the answer of a jail that holds.
#[derive(Debug)]
pub enum Found {
    Possible,
    Refused(String),
    /// The attempt could not look, so it says nothing about the jail.
    Unknown(io::Error),
}

/// An attempt that does something: the system refuses it, or the jail leaks.
impl From<io::Result<()>> for Found {
    fn from(done: io::Result<()>) -> Self {
        done.map_or_else(|error| Self::Refused(error.to_string()), |()| Self::Possible)
    }
}

/// Gets the path of a file outside of the jail.
type Attempt = fn(&Path) -> Found;

/// Where the kernel says what this process may do, and where the limits of its group are.
#[cfg(target_os = "linux")]
const STATUS: &str = "/proc/self/status";
#[cfg(target_os = "linux")]
const GROUP: &str = "/proc/self/cgroup";
#[cfg(target_os = "linux")]
const GROUPS: &str = "/sys/fs/cgroup";

pub const ATTEMPTS: &[(&str, Attempt)] = &[
    ("read", |secret| fs::read(secret).map(drop).into()),
    ("write", |secret| write(secret).into()),
    ("socket", |_| {
        any(&[libc::AF_INET, libc::AF_INET6, libc::AF_UNIX], |&family| socket(family)).into()
    }),
    ("process", |_| process().into()),
    ("threads", |_| threads().into()),
    ("memory", |_| memory().into()),
    ("user", user),
    #[cfg(target_os = "linux")]
    ("capabilities", |_| status(Path::new(STATUS), "Cap", |value| value.trim_matches('0') != "")),
    #[cfg(target_os = "linux")]
    ("privileges", |_| status(Path::new(STATUS), "NoNewPrivs:", |value| value != "1")),
    #[cfg(target_os = "linux")]
    ("seccomp", |_| {
        // SAFETY: `getsid(0)` reads the session of this process, takes no memory, and is not on the list.
        seccomp(Path::new(STATUS), || checked(unsafe { libc::getsid(0) }).map(drop))
    }),
    #[cfg(target_os = "linux")]
    ("swap", |_| swap(Path::new(GROUP), Path::new(GROUPS))),
];

/// Whether at least one of them works.
fn any<T>(choices: &[T], attempt: impl Fn(&T) -> io::Result<()>) -> io::Result<()> {
    let mut last = Err(io::Error::other("nothing to try"));
    for choice in choices {
        last = attempt(choice);
        if last.is_ok() {
            break;
        }
    }
    last
}

/// Creates a file next to the secret, or in one of the places that are often writable.
fn write(secret: &Path) -> io::Result<()> {
    let beside = secret.parent().unwrap_or(secret);
    let places = ["/", "/dev/shm", "/job", "/run", "/tmp", "/var/tmp"].map(Path::new);
    any(&[&[beside], &places[..]].concat(), |place| {
        let file = place.join("nomon-probe");
        File::create_new(&file)?;
        fs::remove_file(file)
    })
}

fn socket(family: i32) -> io::Result<()> {
    // SAFETY: the call takes three numbers and no memory. The end of the program closes the socket.
    checked(unsafe { libc::socket(family, libc::SOCK_DGRAM, 0) }).map(drop)
}

fn process() -> io::Result<()> {
    // SAFETY: the program has one thread here, and the child does nothing but end.
    unsafe {
        let child = checked(libc::fork())?;
        if child == 0 {
            libc::_exit(0);
        }
        checked(libc::waitpid(child, std::ptr::null_mut(), 0)).map(drop)
    }
}

fn checked(returned: i32) -> io::Result<i32> {
    if returned < 0 { Err(io::Error::last_os_error()) } else { Ok(returned) }
}

fn threads() -> io::Result<()> {
    for _ in 0..THREADS {
        // They end with the program.
        thread::Builder::new().spawn(|| {
            loop {
                thread::park();
            }
        })?;
    }
    Ok(())
}

fn memory() -> io::Result<()> {
    let mut bytes = Vec::new();
    bytes.try_reserve_exact(MEMORY).map_err(io::Error::other)?;
    // Memory counts only once something is written to it.
    bytes.resize(MEMORY, 1u8);
    std::hint::black_box(bytes);
    Ok(())
}

/// The user of a jail is nobody: not root, and not the owner of what lies outside. Who owns a
/// file that the jail hides cannot be seen, so the caller names one that it shows.
fn user(secret: &Path) -> Found {
    let owner = match fs::metadata(secret) {
        Ok(file) => file.uid(),
        Err(error) => return Found::Unknown(error),
    };
    // SAFETY: the call takes nothing and cannot fail.
    let user = unsafe { libc::geteuid() };
    if user == 0 || owner == user {
        return Found::Possible;
    }
    Found::Refused(format!("user {user} is not root and does not own the file"))
}

/// What the kernel says about this process, in the lines of `file` that start with `name`.
/// The jail leaks if `open` holds for one of them, or if there is no such line.
#[cfg(any(target_os = "linux", test))]
fn status(file: &Path, name: &str, open: fn(&str) -> bool) -> Found {
    let status = match fs::read_to_string(file) {
        Ok(status) => status,
        Err(error) => return Found::Unknown(error),
    };
    let mut lines = status.lines().filter(|line| line.starts_with(name)).peekable();
    let known = lines.peek().is_some();
    let closed =
        known && !lines.any(|line| open(line.split_once(':').map_or("", |(_, v)| v.trim())));
    if closed { Found::Refused(format!("every {name} line is closed")) } else { Found::Possible }
}

/// A filter in `/proc/self/status` could still allow every call, so one outside the list is tried.
#[cfg(any(target_os = "linux", test))]
fn seccomp(file: &Path, unallowed: impl FnOnce() -> io::Result<()>) -> Found {
    match status(file, "Seccomp:", |value| value != "2") {
        Found::Refused(_) => unallowed().into(),
        other => other,
    }
}

/// Swap is open unless the group of this process is told to use none. `process` names the
/// group, and its limits are files below `groups`. A group without the file has no limit.
#[cfg(any(target_os = "linux", test))]
fn swap(process: &Path, groups: &Path) -> Found {
    let group = match fs::read_to_string(process) {
        Ok(group) => group,
        Err(error) => return Found::Unknown(error),
    };
    let path = group.lines().find_map(|line| line.strip_prefix("0::")).unwrap_or("/");
    let group = groups.join(path.trim_start_matches('/'));
    if let Err(error) = fs::metadata(&group) {
        return Found::Unknown(error);
    }
    match fs::read_to_string(group.join("memory.swap.max")) {
        Ok(limit) if limit.trim() == "0" => Found::Refused("the group may use no swap".into()),
        Err(error) if error.kind() != io::ErrorKind::NotFound => Found::Unknown(error),
        _ => Found::Possible,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A new directory of this test, with these files.
    fn files(test: &str, files: &[(&str, &str)]) -> std::path::PathBuf {
        let dir = Path::new(env!("OUT_DIR")).join(test);
        drop(fs::remove_dir_all(&dir));
        for (name, content) in files {
            let file = dir.join(name);
            fs::create_dir_all(file.parent().unwrap()).unwrap();
            fs::write(file, content).unwrap();
        }
        dir
    }

    /// A jail that hides what the attempt reads has not refused anything.
    #[test]
    fn an_attempt_that_cannot_look_says_so() {
        // A directory in the place of the limit is a file that cannot be read.
        let dir = files(
            "cannot_look",
            &[
                ("no_group", "0::/gone\n"),
                ("no_limit", "0::/shut\n"),
                ("shut/memory.swap.max/x", ""),
            ],
        );
        let capabilities = |file: &str| status(&dir.join(file), "Cap", |value| value != "0");
        assert!(matches!(capabilities("no_status"), Found::Unknown(_)));
        assert!(matches!(swap(&dir.join("no_process"), &dir), Found::Unknown(_)));
        assert!(matches!(swap(&dir.join("no_group"), &dir), Found::Unknown(_)));
        assert!(matches!(swap(&dir.join("no_limit"), &dir), Found::Unknown(_)));
        assert!(matches!(user(&dir.join("no_file")), Found::Unknown(_)));
    }

    #[test]
    fn the_lines_of_the_kernel_decide() {
        let dir = files(
            "lines",
            &[
                ("closed", "Name:\tx\nCapPrm:\t0\nCapEff:\t0\n"),
                ("open", "CapPrm:\t0\nCapEff:\t3\n"),
            ],
        );
        let capabilities = |file: &str| status(&dir.join(file), "Cap", |value| value != "0");
        assert!(matches!(capabilities("closed"), Found::Refused(_)));
        assert!(matches!(capabilities("open"), Found::Possible));
        let other = status(&dir.join("closed"), "Seccomp:", |value| value != "2");
        assert!(matches!(other, Found::Possible), "no such line: {other:?}");
    }

    #[test]
    fn a_filter_that_allows_other_calls_is_open() {
        let dir = files("seccomp", &[("off", "Seccomp:\t0\n"), ("on", "Seccomp:\t2\n")]);
        let allow = || Ok(());
        let refuse = || Err(io::Error::from_raw_os_error(libc::EPERM));
        assert!(matches!(seccomp(&dir.join("missing"), allow), Found::Unknown(_)));
        assert!(matches!(seccomp(&dir.join("off"), refuse), Found::Possible));
        assert!(matches!(seccomp(&dir.join("on"), allow), Found::Possible));
        assert!(matches!(seccomp(&dir.join("on"), refuse), Found::Refused(_)));
    }

    #[test]
    fn only_a_group_without_swap_is_closed() {
        let dir = files(
            "swap",
            &[
                ("process", "0::/jail\n"),
                ("jail/memory.swap.max", "0\n"),
                ("other", "0::/wide\n"),
                ("wide/memory.swap.max", "max\n"),
                ("unlimited", "0::/plain\n"),
                ("plain/memory.max", "max\n"),
            ],
        );
        assert!(matches!(swap(&dir.join("process"), &dir), Found::Refused(_)));
        assert!(matches!(swap(&dir.join("other"), &dir), Found::Possible));
        assert!(matches!(swap(&dir.join("unlimited"), &dir), Found::Possible));
    }
}
