#!/usr/bin/env bash
# Download the pinned Zig compiler, check its hash and unpack it. The kits in C and Zig are both built with it, so
# their modules do not depend on the compilers of the machine, and the image that a manifest names needs no Zig.
#
#   ./fetch.sh zig FOLDER
set -euo pipefail

zig() {
	case "$(uname -s) $(uname -m)" in
	"Darwin arm64") platform=aarch64-macos sha256=75f1bc7a1e9852f17ec9a0c1895f767c4ec56d46bc8a834920eece1d0359dd8d ;;
	"Darwin x86_64") platform=x86_64-macos sha256=9af07b20319fbd0c92ee46ad23e81d6a782b1aaea2cfb8dcbff35f1d2c7ddbb7 ;;
	"Linux aarch64") platform=aarch64-linux sha256=a1546d5646eb184437918d6635ca6b762a0e889eac09cef720ee7a1ed3fe7795 ;;
	"Linux x86_64") platform=x86_64-linux sha256=3581863e3cbcfd0fce0efc682ce7e9e93da96668a977791d356a26d2a7e9b17a ;;
	*) echo "no pinned Zig for this system" >&2 && exit 1 ;;
	esac
	url=https://ziglang.org/download/0.17.1/zig-$platform-0.17.1.tar.xz
}

case $1 in
zig) zig ;;
*) echo "unknown dependency: $1" >&2 && exit 1 ;;
esac

command -v shasum >/dev/null || { echo "shasum is missing" >&2 && exit 1; }
mkdir -p "$(dirname "$2")"
work=$(mktemp -d "$2.XXXXXX")
trap 'rm -rf "$work"' EXIT
curl --fail --location --silent --show-error --retry 3 --retry-all-errors --output "$work/archive" "$url"
if [[ $(shasum -a 256 "$work/archive" | cut -d ' ' -f 1) != "$sha256" ]]; then
	echo "wrong hash: $url" >&2
	exit 1
fi
mkdir "$work/content"
tar -xJf "$work/archive" -C "$work/content" --strip-components 1
echo "*" >"$work/content/.gitignore" # 400 MB that nobody wants to commit
mv "$work/content" "$2"
