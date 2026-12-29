//! Checks the finished modules of every codec in this workspace: what they ask of the host, what
//! they offer, that no two codecs share a name, and that a build in another folder gives the same
//! bytes.
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::{env, fs};

/// What a module may ask for (`docs/engine.md`, section 2).
const HOST: [&str; 5] = ["input_len", "output_len", "read", "read_output", "write"];

#[test]
fn modules_use_only_the_five_functions_and_do_not_depend_on_the_folder() {
    let codecs = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let work = Path::new(env!("CARGO_TARGET_TMPDIR"));
    let copy = work.join("another/place");
    _ = fs::remove_dir_all(&copy);
    let known = metadata(codecs);
    copy_sources(codecs, &copy, Path::new(texts(&known, "target_directory")[0]));

    let (mut names, mut codecs_found) = (BTreeSet::new(), 0);
    // The folders of the packages of the workspace, as Cargo sees it.
    for manifest in texts(&known, "manifest_path") {
        let package = Path::new(manifest).parent().unwrap();
        let folder = package.strip_prefix(codecs).unwrap();
        let first = build(package, &work.join("first").join(folder));
        let second = build(&copy.join(folder), &work.join("second").join(folder));
        // The library has no module. A codec has two.
        assert!(first.len() == 2 || first.is_empty(), "{folder:?}: {:?}", first.keys());
        codecs_found += first.len() / 2;
        for (name, module) in &first {
            let (imports, exports) = interface(module);
            for (from, function) in imports {
                assert!(from == "nomon" && HOST.contains(&&*function), "{name}: {from}.{function}");
            }
            assert_eq!(exports, ["memory", "nomon_run"], "{name}");
            assert!(second[name] == *module, "{name} differs between two folders");
            // One build of the whole workspace puts all modules into one folder.
            assert!(names.insert(name.clone()), "two codecs have a module called {name}");
        }
    }
    assert!(codecs_found >= 2, "{names:?}");
}

/// What Cargo knows about the workspace.
fn metadata(codecs: &Path) -> String {
    let known = Command::new(env!("CARGO"))
        .args(["metadata", "--no-deps", "--locked", "--format-version", "1"])
        .current_dir(codecs)
        .output()
        .unwrap();
    assert!(known.status.success());
    String::from_utf8(known.stdout).unwrap()
}

/// Every text that the metadata has under one key.
fn texts<'a>(known: &'a str, key: &str) -> Vec<&'a str> {
    let start = format!("\"{key}\":\"");
    known.split(&start).skip(1).map(|rest| rest.split('"').next().unwrap()).collect()
}

/// Builds the modules of one package in a folder of its own, where no other package can write over
/// them. The compiler cache is off, because it could return the first build for the second one.
fn build(package: &Path, target: &Path) -> BTreeMap<String, Vec<u8>> {
    let status = Command::new(env!("CARGO"))
        .args(["build", "--release", "--locked", "--target", "wasm32-unknown-unknown"])
        .current_dir(package)
        .env("CARGO_TARGET_DIR", target)
        .env("RUSTC_WRAPPER", "")
        .status()
        .unwrap();
    assert!(status.success());
    let modules = fs::read_dir(target.join("wasm32-unknown-unknown/release")).unwrap();
    modules
        .map(|file| file.unwrap().path())
        .filter(|path| path.extension().is_some_and(|end| end == "wasm"))
        .map(|path| {
            (path.file_name().unwrap().to_str().unwrap().to_owned(), fs::read(path).unwrap())
        })
        .collect()
}

/// Copies everything but what was built: the folder that Cargo builds into now, which holds this
/// copy as well, and any folder called `target`, which Git ignores.
fn copy_sources(from: &Path, to: &Path, built: &Path) {
    fs::create_dir_all(to).unwrap();
    for file in fs::read_dir(from).unwrap() {
        let path: PathBuf = file.unwrap().path();
        let to = to.join(path.file_name().unwrap());
        if path.is_dir() && path != built && !path.ends_with("target") {
            copy_sources(&path, &to, built);
        } else if path.is_file() {
            fs::copy(&path, &to).unwrap();
        }
    }
}

/// The imports as (module, name), and the names of the exports.
fn interface(module: &[u8]) -> (Vec<(String, String)>, Vec<String>) {
    let (mut imports, mut exports) = (vec![], vec![]);
    let mut at = Reader(module.strip_prefix(b"\0asm\x01\0\0\0").expect("a Wasm module"));
    while !at.0.is_empty() {
        let kind = at.byte();
        let size = at.number();
        let mut section = Reader(at.bytes(size));
        match kind {
            2 => {
                for _ in 0..section.number() {
                    imports.push((section.name(), section.name()));
                    assert_eq!(section.byte(), 0, "only functions are imported");
                    section.number();
                }
            }
            7 => {
                for _ in 0..section.number() {
                    exports.push(section.name());
                    section.byte();
                    section.number();
                }
            }
            _ => {}
        }
    }
    (imports, exports)
}

struct Reader<'a>(&'a [u8]);

impl<'a> Reader<'a> {
    fn bytes(&mut self, count: usize) -> &'a [u8] {
        self.0.split_off(..count).unwrap()
    }

    fn byte(&mut self) -> u8 {
        self.bytes(1)[0]
    }

    /// An unsigned LEB128 number.
    fn number(&mut self) -> usize {
        let byte = self.byte() as usize;
        if byte < 128 { byte } else { byte - 128 + 128 * self.number() }
    }

    fn name(&mut self) -> String {
        let size = self.number();
        String::from_utf8(self.bytes(size).to_vec()).unwrap()
    }
}
