#!/usr/bin/env bash
# Runs every check of the repository: the same commands here and in CI.
#
#     deploy/check.sh                all of them
#     deploy/check.sh pytest toml    only these
#
# The programs come in the versions of mise.toml, uv.lock and rust-toolchain.toml. A check whose part is not in the
# repository yet is listed as absent, and `files` refuses a kind of file that no check knows.
# Exit code: 0 all passed, 1 at least one refused, 2 wrong use.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

CHECKS=(files pytest ruff format types rust make shell toml workflows website secrets dependencies scripts)
LICENCES="MIT,Apache-2.0,BSD-2-Clause,BSD-3-Clause,ISC,PSF-2.0,MPL-2.0"
ABSENT=77 # what a check returns when there is nothing for it to read

# Files of the repository that match, also new ones that Git does not track yet. Each name ends in a zero byte.
list() {
	git ls-files -z --cached --others --exclude-standard --deduplicate -- "$@" |
		while IFS= read -r -d '' file; do
			if [ -e "$file" ]; then printf '%s\0' "$file"; fi
		done
}

# Runs a command on the files that match a pattern.
on() {
	local pattern=$1
	shift
	[ -n "$(list "$pattern" | tr '\0' '\n')" ] || return $ABSENT
	list "$pattern" | xargs -0 "$@"
}

check_files() {
	local file unknown=0
	while IFS= read -r -d '' file; do
		case $file in
		# Each of these has a check below.
		*.py | *.rs | *.c | *.cpp | *.h | *Makefile | *.sh | *.toml | *.lock | .github/*.yml | website/*) ;;
		# Text and data.
		*.md | *.json | *.jsonl | *.csv | *.txt | *.wat | *.sha256 | *.conf | *.service | *.timer) ;;
		tests/recorded/* | *LICENSE | *NOTICES | *.gitignore | .git* | .python-version) ;;
		*) echo "$file: no check knows this kind of file. Add one to $0" && unknown=1 ;;
		esac
	done < <(list)
	return $unknown
}

check_pytest() { uv run --locked pytest -q; }
check_ruff() { uv run --locked ruff check; }
check_format() { uv run --locked ruff format --check; }
check_types() { uv run --locked ty check; }

check_rust() {
	local manifest workspaces refused=0
	workspaces=$(on '*Cargo.toml' -n1 cargo locate-project --workspace --message-format plain --manifest-path) || return $?
	while IFS= read -r manifest; do
		(cd "$(dirname "$manifest")" && check_workspace) || refused=1
	done < <(sort -u <<<"$workspaces")
	return $refused
}

check_workspace() {
	echo "== $PWD"
	cargo fmt --all --check &&
		cargo clippy --workspace --all-targets --locked -- -D warnings &&
		cargo nextest run --workspace --locked &&
		check_doctests &&
		cargo deny --locked check &&
		cargo machete
}

check_doctests() { # cargo stops with an error where no library exists
	local targets
	targets=$(cargo metadata --no-deps --locked --format-version 1) || return
	[[ $targets != *'"kind":["lib"]'* ]] || cargo test --workspace --doc --locked
}

check_make() { # C and C++: the Makefile beside them builds, tests and compares with the recorded hashes
	local file refused=$ABSENT
	while IFS= read -r -d '' file; do
		[ $refused -ne $ABSENT ] || refused=0
		make -C "$(dirname "$file")" || refused=1
	done < <(list '*Makefile')
	return $refused
}

check_shell() { on '*.sh' shellcheck && on '*.sh' shfmt -d; }
check_toml() { on '*.toml' taplo fmt --check --diff && on '*.toml' taplo check; }

check_workflows() {
	[ -d .github/workflows ] || return $ABSENT
	actionlint && zizmor --no-progress .github
}

check_website() {
	[ -e website/package.json ] || return $ABSENT
	(cd website && npm ci --no-audit --no-fund && npm run build)
}

check_secrets() { # in every commit up to this one, in what is staged and in other changes to tracked files
	local part
	for part in --log-opts=HEAD --staged --pre-commit; do
		gitleaks git --no-banner --no-color --redact --verbose "$part" . || return
	done
}

check_dependencies() { # known holes and licences of all packages in the lock files; cargo-deny has the licences of Rust
	local file code try locks=()
	while IFS= read -r -d '' file; do locks+=(--lockfile "$file"); done < <(list '*uv.lock' '*Cargo.lock' '*package-lock.json')
	for try in 1 2 3; do # 1 is a finding. 129 (osv.dev did not answer) and 127 (another error) are none: asked three times
		osv-scanner scan source --config osv-scanner.toml --licenses="$LICENCES" "${locks[@]}" && return
		code=$?
		[ $code -eq 127 ] || [ $code -eq 129 ] || break
		echo "The scanner ended with an error that is no finding (try $try of 3)."
	done
	return $code
}

check_scripts() { on 'deploy/test_*.py' uv run --locked pytest -q; }

run() {
	local name=$1 start=$SECONDS code verdict=ok
	echo "== $name"
	"check_$name" >"$log" 2>&1
	code=$?
	case $code in
	0) ;;
	"$ABSENT") verdict=absent ;;
	*) verdict=REFUSED && refused="$refused $name" && cat "$log" ;;
	esac
	summary+=$(printf '%-13s %-8s %4d %5d s' "$name" $verdict $code $((SECONDS - start)))$'\n'
}

if [ -z "${NOMON_PINNED:-}" ]; then
	command -v mise >/dev/null || { echo "mise is missing. It brings all other tools: https://mise.jdx.dev" && exit 2; }
	NOMON_PINNED=1 exec mise exec -- deploy/check.sh "$@"
fi
[ $# -gt 0 ] || set -- "${CHECKS[@]}"
for name in "$@"; do
	case " ${CHECKS[*]} " in *" $name "*) ;; *) echo "No check is called $name. There are: ${CHECKS[*]}" && exit 2 ;; esac
done

log=$(mktemp) refused="" summary=""
trap 'rm -f "$log"' EXIT
for name in "$@"; do run "$name"; done
printf '\n%-13s %-8s %4s %7s\n%s\n' check result code time "$summary"
if [ -n "$refused" ]; then echo "Refused by:$refused" && exit 1; fi
echo "All checks passed."
