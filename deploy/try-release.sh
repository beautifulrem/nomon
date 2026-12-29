#!/usr/bin/env bash
# Try a release of this commit on this machine: build, sign, refuse, install, score, upgrade, go back and remove. CI
# runs it on a fresh machine of each system. It leaves nothing outside its own folder.
#
#   deploy/try-release.sh RUNNER BUNDLE [image]
#
# RUNNER is a nomon-runner for this machine, BUNDLE the folder of a codec for native software. With `image` it also
# builds the container image, signs it and loads it. The key is made here and thrown away: it signs no real release.
set -euo pipefail
cd "$(dirname "$0")/.."

runner=$(realpath "$1") bundle=$(realpath "$2") images=${3:-}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
case $(uname -s) in Darwin) system=macos ;; *) system=linux ;; esac
machine=$(uname -m)
platform=$system-${machine/arm64/aarch64}
pair=("$PWD"/tests/recorded/debian/sniproxy_0.7.0-{2,4}_arm64.deb)

say() { printf '\n== %s\n' "$*"; }
refuse() { # the command has to fail, and with the words of a refusal
	if "$@" >"$work/said" 2>&1; then echo "accepted, and should not: $*" >&2 && exit 1; fi
	grep '^refused: ' "$work/said"
}
build() { uv run --locked deploy/release.py build --out "$work/$1" --runner "$platform=$runner" --commit "$2"; }
sign() { ssh-keygen -q -Y sign -f "$work/key" -n nomon-release "$work/$1/SHA256SUMS"; }
operator() { # as somebody who has the files of a release, and install.py and the signers from the repository
	(cd "$work" && uv run --no-project --no-config --python 3.14 python -I "$work/install.py" "$@")
}

cp deploy/install.py "$work"

say "build twice"
build one HEAD
build again HEAD
diff -r "$work/one" "$work/again"

say "a newer version, on a commit that no branch has"
git worktree add --quiet --detach "$work/tree" HEAD
trap 'git worktree remove --force "$work/tree"; rm -rf "$work"' EXIT
python3 - "$work/tree" <<'BUMP'
import pathlib, re, sys
for name in ("pyproject.toml", "uv.lock"):
    path = pathlib.Path(sys.argv[1], name)
    path.write_text(re.sub(r'(name = "nomon"\nversion = )"[^"]+"', r'\1"99.0.0"', path.read_text(), count=1))
BUMP
git -C "$work/tree" -c user.name=trial -c user.email=trial@example.org -c commit.gpgsign=false commit --quiet --all --message trial
build two "$(git -C "$work/tree" rev-parse HEAD)"

say "refused without a signature"
ssh-keygen -q -t ed25519 -N '' -C trial -f "$work/key"
echo "nomon-release namespaces=\"nomon-release\" $(cat "$work/key.pub")" >"$work/signers"
refuse operator install --release "$work/one" --signers "$work/signers" --prefix "$work/place"

if [ -n "$images" ]; then
	say "image"
	mkdir "$work/context"
	cp "$work"/one/nomon-*.tar.gz "$work/context"
	docker build --quiet --tag nomon:trial --file deploy/Containerfile "$work/context"
	docker save --output "$work/image.tar" nomon:trial
	uv run --locked deploy/release.py image --out "$work/one" --platform "$platform" --archive "$work/image.tar"
fi
sign one
sign two

say "refused after a change"
cp -R "$work/one" "$work/changed"
echo >>"$work/changed/sbom.cdx.json"
refuse operator install --release "$work/changed" --signers "$work/signers" --prefix "$work/place"

say "install and score"
operator install --release "$work/one" --signers "$work/signers" --prefix "$work/place"
(cd "$work" && "$work/place/nomon" score "$bundle" "${pair[@]}" --without-jail)

say "upgrade, score, and no way to an older one by installing"
operator install --release "$work/two" --signers "$work/signers" --prefix "$work/place"
(cd "$work" && "$work/place/nomon" score "$bundle" "${pair[@]}" --without-jail | grep '^result')
refuse operator install --release "$work/one" --signers "$work/signers" --prefix "$work/place"

say "roll back, with the time until the old version has scored again"
before=$SECONDS
operator rollback --prefix "$work/place"
(cd "$work" && "$work/place/nomon" score "$bundle" "${pair[@]}" --without-jail | grep '^result')
echo "rolled back and scored in $((SECONDS - before)) s"
[ $((SECONDS - before)) -lt 600 ]

if [ -n "$images" ]; then
	say "the signed image runs"
	operator image --release "$work/one" --signers "$work/signers"
	refuse operator image --release "$work/changed" --signers "$work/signers"
fi

say "remove"
operator remove --prefix "$work/place"
[ ! -e "$work/place" ]
echo "passed on $platform"
