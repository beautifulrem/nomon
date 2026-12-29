//! What every codec must do: give the new tree back exactly, and end on every patch.
use nomon_guest::Error;
use nomon_guest::native::{Noise, run};
use nomon_guest::tree::header;

use template::{pack, unpack};

fn tree(files: &[(&str, &[u8])]) -> Vec<u8> {
    let write = |&(path, content): &(&str, &[u8])| {
        [header(path, content.len() as u64).as_bytes(), content].concat()
    };
    files.iter().flat_map(write).collect()
}

fn noise(noise: &mut Noise, count: usize) -> Vec<u8> {
    (0..count).map(|_| noise.below(256) as u8).collect()
}

/// Two versions of a small package: a program that changed in two places and moved, a file that is
/// gone, a file that is new, and numbers that all changed a little.
fn package(random: &mut Noise) -> (Vec<u8>, Vec<u8>) {
    let program = noise(random, 20_000);
    let mut changed = [&program[..5000], b"something new", &program[5100..]].concat();
    changed[12_000] ^= 1;
    let weights = noise(random, 10_000);
    let trained = weights.iter().enumerate().map(|(i, b)| if i % 2 == 0 { b ^ 1 } else { *b });
    let old = tree(&[("bin/tool", &program), ("gone", b"old\n"), ("weights", &weights)]);
    let new =
        [("bin/tool", &changed[..]), ("new", b"x\n"), ("weights", &trained.collect::<Vec<_>>())];
    (old, tree(&new))
}

fn restored(old: &[u8], new: &[u8]) -> usize {
    let patch = run(pack, old, new).unwrap();
    assert!(run(unpack, old, &patch).unwrap() == new);
    // The host takes no patch that is larger than the new tree.
    assert!(patch.len() <= new.len());
    patch.len()
}

#[test]
fn the_new_tree_comes_back() {
    let random = &mut Noise(1);
    let (old, new) = package(random);
    assert!(restored(&old, &new) < new.len() / 2);
    assert!(restored(&new, &new) < 10);
    let zeros = tree(&[("zeros", &[0; 100_000])]);
    assert!(restored(b"", &zeros) < 100);
    for (old, new) in [
        (b"".to_vec(), b"".to_vec()),
        (old, b"".to_vec()),
        (b"".to_vec(), tree(&[("noise", &noise(random, 5000))])),
        (tree(&[("a", b"")]), tree(&[("a", b"1")])),
    ] {
        restored(&old, &new);
    }
}

#[test]
fn a_damaged_patch_ends() {
    let random = &mut Noise(2);
    let (old, new) = package(random);
    let patch = run(pack, &old, &new).unwrap();
    for round in 0..600 {
        let mut patch = patch.clone();
        match round % 3 {
            0 => patch = [vec![0], noise(random, round)].concat(),
            1 => patch.truncate(1 + random.below(patch.len() - 1)),
            _ => {
                let at = 1 + random.below(patch.len() - 1);
                patch[at] ^= 1 << random.below(8);
            }
        }
        match run(unpack, &old, &patch) {
            Ok(tree) => assert!(tree != new),
            Err(error) => assert_eq!(error, Error::Patch),
        }
    }
}
