//! Files above 4 GiB, the address space of a module (SBX-08). The files are almost all hole, so they
//! take no room, but the output of the unpacker is written out: 4.3 GB until the test ends.

use crate::bench::{Bench, sha256};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io;
use std::os::unix::fs::FileExt;
use std::path::Path;

/// One page and eight bytes above 4 GiB: the last page is a short one.
const SIZE: u64 = (1 << 32) + (1 << 16) + 8;

/// A file of zeros that is not on the disk, with `marks` in it. Returns its hash.
fn sparse(path: &Path, marks: &[(u64, u8)]) -> String {
    let file = File::create(path).unwrap();
    file.set_len(SIZE).unwrap();
    for &(offset, byte) in marks {
        file.write_all_at(&[byte], offset).unwrap();
    }
    let mut hash = Sha256::new();
    io::copy(&mut File::open(path).unwrap(), &mut hash).unwrap();
    format!("{:x}", hash.finalize())
}

fn limits() -> Value {
    json!({
        "compile_ms": 3_600_000, "fuel": "100000000000", "memory": 1 << 30,
        "output": SIZE, "wall_ms": 3_600_000,
    })
}

#[test]
#[ignore = "takes minutes and 4.3 GB of disk: cargo nextest run --run-ignored only"]
fn a_file_above_4_gib_is_packed_and_unpacked_as_a_stream() {
    // An offset cut to 32 bits would find the marks of the first page in place of the later ones.
    let old = [(0, 1), (1 << 32, 2)];
    let new = [(0, 1), (1 << 32, 3), (SIZE - 1, 4)];
    let mut pack = Bench::new("long_pack", include_str!("long_pack.wat"), [b"", b""]);
    pack.json["limits"] = limits();
    let old_hash = sparse(&pack.job.join("old"), &old);
    let new_hash = sparse(&pack.job.join("second"), &new);
    pack.json["inputs"][0]["sha256"] = json!(old_hash);
    pack.json["inputs"][1]["sha256"] = json!(new_hash);
    let (_, packed) = pack.run();
    assert_eq!(packed["code"], "ok");
    // Two pages with their offsets: the one behind 4 GiB and the short one at the end.
    assert_eq!(packed["output"]["size"], 8 + 65_536 + 8 + 8);
    assert_eq!(packed["memory"], 3 * 65_536);
    let patch = fs::read(pack.out.join("out")).unwrap();
    assert_eq!(patch[..8], (1u64 << 32).to_le_bytes());

    let mut unpack = Bench::new("long_unpack", include_str!("long_unpack.wat"), [b"", &patch]);
    fs::rename(pack.job.join("old"), unpack.job.join("old")).unwrap();
    unpack.json["inputs"][0]["sha256"] = json!(old_hash);
    unpack.json["kind"] = json!("unpack");
    unpack.json["expect"] = json!(new_hash);
    unpack.json["limits"] = limits();
    let (_, unpacked) = unpack.run();
    assert_eq!(unpacked["code"], "ok");
    assert_eq!(unpacked["output"], json!({"sha256": new_hash, "size": SIZE}));

    // One byte less than the tree has is too little, and the count does not start again at 4 GiB.
    unpack.json["limits"]["output"] = json!(SIZE - 1);
    let (_, over) = unpack.run();
    assert_eq!(over["code"], "X_OUTPUT");
    assert_eq!(sha256(&patch), packed["output"]["sha256"]);
    fs::remove_dir_all(pack.job.parent().unwrap()).unwrap();
    fs::remove_dir_all(unpack.job.parent().unwrap()).unwrap();
}
