#!/usr/bin/env bash
# Download a pinned dependency, check its hash and unpack only the needed folder.
#
#   ./fetch.sh xz|hdiffpatch|wasi-sdk FOLDER
set -euo pipefail

wasi_sdk() {
	case "$(uname -s) $(uname -m)" in
	"Darwin arm64") platform=arm64-macos sha256=257b6c4cf1fa06006418c59e7c53a5ccf7d7020a8f18698ddef5550c17db3109 ;;
	"Darwin x86_64") platform=x86_64-macos sha256=6499bc021cfe4d9130505ea54e3fa2334c994db8839051fb400eefbbe55f3b52 ;;
	"Linux aarch64") platform=arm64-linux sha256=9f80f1cf1a9fcbcd205a9ac1f0a73b3e979b1f21a91838969429a4fd6401c76d ;;
	"Linux x86_64") platform=x86_64-linux sha256=92848e3c1e3ba924d88489232ab916af7e7ff143ae9dd5f0e437ee0ba4e88d72 ;;
	*) echo "no pinned WASI SDK for this system" >&2 && exit 1 ;;
	esac
	folder=wasi-sdk-35.0-$platform
	url=https://github.com/WebAssembly/wasi-sdk/releases/download/wasi-sdk-35/$folder.tar.gz
}

case $1 in
xz)
	url=https://github.com/tukaani-project/xz/releases/download/v5.8.5/xz-5.8.5.tar.gz
	sha256=7393bd41ebac79c9817547f27b599a55db5574978f5902453f5a9e6665fec789
	folders=(xz-5.8.5/src)
	;;
hdiffpatch)
	rev=06961361340085ddb2a551775dc402172b8ca67c
	url=https://github.com/sisong/HDiffPatch/archive/$rev.tar.gz
	sha256=8f44accc37714a51a8e06ebd81d244ffb8e646ad4456bd2cfea75f17924f498e
	folders=("HDiffPatch-$rev/libHDiffPatch" "HDiffPatch-$rev/libParallel")
	;;
wasi-sdk)
	wasi_sdk
	folders=("$folder")
	;;
*) echo "unknown dependency: $1" >&2 && exit 1 ;;
esac

mkdir -p "$(dirname "$2")"
work=$(mktemp -d "$2.XXXXXX")
trap 'rm -rf "$work"' EXIT
curl --fail --location --silent --show-error --retry 3 --retry-all-errors --output "$work/archive" "$url"
if [[ $(shasum -a 256 "$work/archive" | cut -d ' ' -f 1) != "$sha256" ]]; then
	echo "wrong hash: $url" >&2
	exit 1
fi
mkdir "$work/content"
tar -xzf "$work/archive" -C "$work/content" --strip-components 1 "${folders[@]}"
mv "$work/content" "$2"
