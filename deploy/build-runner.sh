#!/usr/bin/env bash
# Builds the runner for the machines that run rounds: Linux on x86-64 and on arm64, against the C library of Debian 13.
# It runs on any computer with these two programs, so nothing is compiled on a server.
#
#     deploy/build-runner.sh [directory for the programs, default runner/target/linux] [macos]
#
# The compiler is the one of rust-toolchain.toml, the packages are those of runner/Cargo.lock. Two builds of one
# commit with these versions give the same two files, from any folder: the folders of the computer that builds
# are replaced by fixed names, and a file that still names one is an error. With `macos` it also builds the program
# for a Mac with an Apple chip, which only a Mac can do.
set -euo pipefail
cd "$(dirname "$0")/../runner"

ZIG=0.17.1
ZIGBUILD=0.25.1
GLIBC=2.41 # Debian 13

found="$(zig version) $(cargo-zigbuild --version)"
if [ "$found" != "$ZIG cargo-zigbuild $ZIGBUILD" ]; then
	echo "This script was tried with zig $ZIG and cargo-zigbuild $ZIGBUILD. Found: $found" >&2
	exit 2
fi

root=$(cd .. && pwd -P) # cargo names the folder without symbolic links
home=${CARGO_HOME:-$HOME/.cargo}
rust=$(rustc --print sysroot)
separator=$'\x1f'
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$root=/nomon$separator--remap-path-prefix=$home=/cargo$separator--remap-path-prefix=$rust=/rust"

out=${1:-target/linux}
mkdir -p "$out"
keep() { # FILE NAME
	cp "$1" "$out/$2"
	if LC_ALL=C grep -a -F -o -e "$root" -e "$home" -e "$rust" -e "$HOME" "$out/$2" >&2; then
		echo "$out/$2 names these folders of this computer" >&2
		exit 1
	fi
}
for machine in x86_64 aarch64; do
	target=$machine-unknown-linux-gnu
	rustup target add "$target"
	cargo zigbuild --release --locked --target "$target.$GLIBC"
	keep "target/$target/release/nomon-runner" "nomon-runner-$machine"
done
if [ "${2:-}" = macos ]; then
	cargo build --release --locked --target aarch64-apple-darwin
	keep target/aarch64-apple-darwin/release/nomon-runner nomon-runner-macos
fi
shasum -a 256 "$out"/nomon-runner-*
