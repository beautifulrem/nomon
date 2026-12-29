//! Whatever the trees are, the new one comes back; whatever the patch is, the unpacker ends.
use nomon_guest::Error;
use nomon_guest::native::{Noise, run};
use nomon_guest::tree::header;
use weights::{pack, unpack};

/// What happened to the numbers between the two versions.
#[derive(Clone, Copy, Debug)]
enum Change {
    Nothing,
    Some,
    All,
    Unrelated,
}

/// Old and new tree with `count` numbers.
fn pair(noise: &mut Noise, kind: &str, count: usize, change: Change) -> (Vec<u8>, Vec<u8>) {
    let width = if kind == "f32" { 4 } else { 2 };
    let head = header(kind, (count * width) as u64).into_bytes();
    let (mut old, mut new) = (head.clone(), head);
    for _ in 0..count {
        let from = noise.below(1 << (8 * width)) as u32;
        let to = match change {
            Change::Unrelated => noise.below(1 << (8 * width)) as u32,
            Change::Some if noise.below(8) > 0 => from,
            Change::Nothing => from,
            _ => from.wrapping_add(noise.below(9) as u32).wrapping_sub(4),
        };
        old.extend_from_slice(&from.to_le_bytes()[..width]);
        new.extend_from_slice(&to.to_le_bytes()[..width]);
    }
    (old, new)
}

fn restored(old: &[u8], new: &[u8]) -> Vec<u8> {
    let patch = run(pack, old, new).unwrap();
    assert!(run(unpack, old, &patch).unwrap() == new);
    // The host allows a patch of the size of the new tree and not a byte more.
    assert!(patch.len() <= new.len());
    patch
}

#[test]
fn numbers_of_every_type_come_back() {
    let mut noise = Noise(1);
    for kind in ["bf16", "f16", "f32"] {
        for change in [Change::Nothing, Change::Some, Change::All, Change::Unrelated] {
            for count in [0, 1, 2, 3, 20_000] {
                let (old, new) = pair(&mut noise, kind, count, change);
                let patch = restored(&old, &new);
                match change {
                    Change::Nothing => assert!(patch.len() <= 8, "{}", patch.len()),
                    Change::Some | Change::All if count == 20_000 => {
                        assert!(patch.len() < new.len() / 2)
                    }
                    _ => {}
                }
            }
        }
    }
}

#[test]
fn extreme_numbers_come_back() {
    let extreme = [0, 1, 0x7F80_0000, 0x7FFF_FFFF, 0x8000_0000, 0x8000_0001, 0xFF80_0000, u32::MAX];
    let every = |step: usize| (0..64).map(move |i| extreme[i / step % 8]);
    for (kind, width) in [("bf16", 2), ("f32", 4)] {
        let tree = |step| {
            let numbers = every(step).flat_map(|number| number.to_be_bytes()[..width].to_vec());
            let mut tree = header(kind, 64 * width as u64).into_bytes();
            tree.extend(numbers.collect::<Vec<_>>().chunks(width).flat_map(|n| n.iter().rev()));
            tree
        };
        restored(&tree(1), &tree(8));
    }
}

#[test]
fn new_values_without_a_past_are_coded_by_themselves() {
    let mut noise = Noise(2);
    let (old, mut new) = pair(&mut noise, "bf16", 50_000, Change::Unrelated);
    let start = header("bf16", 100_000).len();
    new[start..].as_chunks_mut::<2>().0.iter_mut().for_each(|number| number[1] = 0x3C);
    assert!(restored(&old, &new).len() < new.len() * 55 / 100);
}

#[test]
fn what_did_not_change_costs_almost_nothing() {
    let (old, mut new) = pair(&mut Noise(5), "bf16", 1_000_000, Change::Nothing);
    assert!(restored(&old, &new).len() <= 8);
    // Three numbers in a million change. Behind each, the model learns again what calm looks like.
    let start = header("bf16", 2_000_000).len();
    for at in [0, 700_001, 1_999_998] {
        new[start + at] ^= 1;
    }
    let patch = restored(&old, &new);
    assert!(patch.len() < 150, "{}", patch.len());
}

#[test]
fn a_number_that_crosses_zero_is_a_small_step() {
    for (kind, width) in [("bf16", 2), ("f32", 4)] {
        let (old, mut new) = pair(&mut Noise(6), kind, 50_000, Change::All);
        let start = header(kind, 50_000 * width as u64).len();
        // Every number gets the other sign, and its size moves by 4 at most.
        new[start..].chunks_exact_mut(width).for_each(|number| number[width - 1] ^= 0x80);
        let patch = restored(&old, &new);
        assert!(patch.len() < 50_000 * 5 / 8, "{kind}: {}", patch.len());
    }
}

#[test]
fn other_trees_are_their_own_patch() {
    let (small, large) = (b"bf16\x002\nab", b"bf16\x004\nabcd");
    for (old, new) in [
        (&b""[..], &b""[..]),
        (b"", small),
        (small, b""),
        (small, large),
        (large, small),
        (b"raw\x002\nab", b"raw\x002\nac"),
        (b"bf16\x003\nabc", b"bf16\x003\nabd"),
        (b"f16\x002\nab", b"bf16\x002\nab"),
        (b"a\x001\nxbf16\x002\nab", b"a\x001\nybf16\x002\nab"),
        (b"no tree", b"no tree either"),
    ] {
        assert_eq!(restored(old, new), new);
    }
}

#[test]
fn a_damaged_patch_never_does_more_than_give_a_wrong_tree() {
    let mut noise = Noise(3);
    for round in 0..4000 {
        let kind = ["bf16", "f16", "f32"][round % 3];
        let changes = [Change::Nothing, Change::Some, Change::All, Change::Unrelated];
        let change = changes[noise.below(4)];
        // Some trees are long enough for a calm stretch between two changes.
        let count = noise.below(if round % 16 == 0 { 3000 } else { 300 });
        let (old, new) = pair(&mut noise, kind, count, change);
        let mut patch = run(pack, &old, &new).unwrap();
        match round % 4 {
            0 => patch = (0..noise.below(600)).map(|_| noise.below(256) as u8).collect(),
            1 => patch.truncate(noise.below(patch.len())),
            2 => patch.extend((0..=noise.below(9)).map(|_| noise.below(256) as u8)),
            _ => {}
        }
        for _ in 0..noise.below(4) {
            if !patch.is_empty() {
                let at = noise.below(patch.len());
                patch[at] ^= 1 << noise.below(8);
            }
        }
        if let Ok(output) = run(unpack, &old, &patch) {
            if patch.first() == Some(&0) {
                assert_eq!(output.len(), old.len());
            } else {
                assert_eq!(output, patch);
            }
        }
    }
}

#[test]
fn a_wrong_bit_in_a_calm_tree_never_gives_a_tree_of_another_size() {
    let (old, mut new) = pair(&mut Noise(8), "bf16", 100_000, Change::Nothing);
    let start = header("bf16", 200_000).len();
    for at in [10, 60_000, 60_002, 150_000] {
        new[start + at] ^= 1;
    }
    let patch = run(pack, &old, &new).unwrap();
    for bit in 0..8 * patch.len() {
        let mut damaged = patch.clone();
        damaged[bit / 8] ^= 1 << (bit % 8);
        match run(unpack, &old, &damaged) {
            // A first byte that is not 0 makes the patch a tree of its own.
            Ok(output) => assert!(output.len() == old.len() || bit < 8, "{bit}"),
            Err(error) => assert_eq!(error, Error::Patch),
        }
    }
}

#[test]
fn a_cut_or_foreign_patch_is_an_error() {
    let (old, new) = pair(&mut Noise(4), "bf16", 1000, Change::All);
    let patch = run(pack, &old, &new).unwrap();
    for length in 1..patch.len() {
        assert_eq!(run(unpack, &old, &patch[..length]), Err(Error::Patch), "{length}");
    }
    assert_eq!(run(unpack, b"raw\x002\nab", &patch), Err(Error::Patch));
    // A patch for a longer tree: its calm stretch would end behind the old one.
    let (long, short) = (&old[..], &b"bf16\x004\nabcd"[..]);
    assert_eq!(run(unpack, short, &run(pack, long, long).unwrap()), Err(Error::Patch));
}

#[test]
fn raw_patches_come_out_verbatim_and_coded_patches_keep_the_old_size() {
    let (small, large) = (b"bf16\x002\nab", b"bf16\x004\nabcd");
    assert_eq!(run(unpack, small, large), Ok(large.to_vec()));
    assert_eq!(run(unpack, large, b""), Ok(vec![]));
    let coded = run(pack, small, small).unwrap();
    assert_eq!(coded.first(), Some(&0));
    assert_eq!(run(unpack, small, &coded).unwrap().len(), small.len());
}
