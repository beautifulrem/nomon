//! The probe outside of a jail, where everything is possible.

use crate::bench::runner;

/// An attempt that fails here as well would pass in a jail that does nothing.
#[test]
fn every_attempt_works_without_a_jail() {
    let names = String::from_utf8(runner().arg("probe").output().unwrap().stdout).unwrap();
    let linux = ["capabilities", "privileges", "seccomp", "swap"];
    let all = ["read", "write", "socket", "process", "threads", "memory", "user"].iter();
    let expected: Vec<_> = all.chain(linux.iter().filter(|_| cfg!(target_os = "linux"))).collect();
    assert_eq!(
        names.lines().collect::<Vec<_>>(),
        expected.into_iter().copied().collect::<Vec<_>>()
    );
    for name in names.lines() {
        let exit = runner().args(["probe", name, "Cargo.toml"]).output().unwrap();
        let log = String::from_utf8(exit.stderr).unwrap();
        assert_eq!((exit.status.code(), &*log), (Some(1), &*format!("{name}: possible\n")));
    }
}

#[test]
fn a_refused_attempt_and_an_unknown_one_have_other_exits() {
    let refused = runner().args(["probe", "read", "no/such/file"]).status().unwrap();
    assert_eq!(refused.code(), Some(0));
    let unknown = runner().args(["probe", "fly", "Cargo.toml"]).status().unwrap();
    assert_eq!(unknown.code(), Some(2));
}

/// Who owns a file that is not there cannot be seen: no refusal, and no leak either.
#[test]
fn an_attempt_that_cannot_look_has_an_exit_of_its_own() {
    let exit = runner().args(["probe", "user", "no/such/file"]).output().unwrap();
    let log = String::from_utf8(exit.stderr).unwrap();
    assert_eq!(exit.status.code(), Some(3), "{log}");
    assert!(log.starts_with("user: could not look, "), "{log}");
}
