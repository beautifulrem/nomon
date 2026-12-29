#!/usr/bin/env bash
# From a checkout to a local score of one kit, on a recorded update of a Debian package. CI runs this for each language.
#
#   kits/score.sh rust|c|zig [--dirty]
#
# --dirty also takes files that are not committed. The hotkey is a well-known test key. Name your own for a real entry.
set -euo pipefail
cd "$(dirname "$0")/.."

kit=${1:?which kit: rust, c or zig}
hotkey=5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY
jail=
if [ "$(uname)" = Darwin ]; then jail=--without-jail; fi # macOS has no jail of the system for the runner

cargo build --release --locked --manifest-path runner/Cargo.toml
uv run --locked python -m nomon.bundle "kits/$kit" n "$hotkey" ${2:+"$2"}
uv run --locked nomon score "kits/$kit"/*/bundle/*/ tests/recorded/debian/sniproxy_0.7.0-{2,4}_arm64.deb $jail
