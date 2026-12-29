#!/usr/bin/env bash
# Runs every check of the repository: the same commands here and in CI.
#
#     deploy/check.sh                all of them
#     deploy/check.sh pytest toml    only these
#
# The programs come in the versions of mise.toml, uv.lock and rust-toolchain.toml. A check whose part is not in the
# repository yet is listed as absent, and `files` refuses a kind of file that no check knows.
# Exit code: 0 all passed, 1 at least one refused, 2 wrong use, 75 none refused but at least one could not be checked.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

# `rust` builds the runner, which tests of `pytest` start.
CHECKS=(files rust pytest ruff format types make zig shell containers toml workflows website commands english secrets dependencies claims links scripts alerts machine localnet)
LICENCES="MIT,Apache-2.0,BSD-2-Clause,BSD-3-Clause,ISC,PSF-2.0,MPL-2.0"
ABSENT=77 # what a check returns when there is nothing for it to read
# What a check returns when it could not be made, for want of a network. That is no pass.
UNCHECKED=75
WASM=wasm32-unknown-unknown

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
		*.py | *.rs | *.c | *.cpp | *.h | *.zig | *Makefile | *Containerfile | *.sh | *.toml | *.lock | checker/*.go | checker/go.mod | .github/*.yml | deploy/monitoring/compose.yaml | website/*) ;;
		# Text and data.
		*.md | *.json | *.jsonl | *.csv | *.txt | *.wat | *.deb | *.srt | *.vtt | *.tex | *.typ | *.pdf | *.pptx | *.sha256 | *.conf | *.service | *.slice | *.timer | tests/rounds/*.sig | research/thin-line/*.sig) ;;
		codecs/hostile/*.wasm) ;; # runner/tests/suite/hostile.rs compares each with its text
		bundles/*/*.wasm) ;;      # tests/test_fetch.py reads each bundle as a validator does
		*LICENSE | *NOTICES | *.gitignore | .git* | .python-version) ;;
		*) echo "$file: no check knows this kind of file. Add one to $0" && unknown=1 ;;
		esac
	done < <(list)
	return $unknown
}

# -rs prints why a test was skipped, and run() reads "not checked: " there. f and E keep the failures in the summary.
check_pytest() { uv run --locked pytest -q -rfEs; }
check_ruff() { uv run --locked ruff check; }
check_format() { uv run --locked ruff format --check; }
check_types() { uv run --locked ty check; }

check_rust() {
	local manifest workspaces refused=0
	workspaces=$(on '*Cargo.toml' -n1 cargo locate-project --workspace --message-format plain --manifest-path) || return $?
	while IFS= read -r manifest; do
		(cd "$(dirname "$manifest")" && check_workspace) || refused=1
	done < <(sort -u <<<"$workspaces")
	# The quickstart checks the release binaries. nextest builds the test profile.
	cargo build --release --locked --manifest-path runner/Cargo.toml || refused=1
	cargo build --release --locked --manifest-path codecs/Cargo.toml -p weights --target "$WASM" || refused=1
	return $refused
}

check_workspace() {
	echo "== $PWD"
	cargo fmt --all --check &&
		cargo clippy --workspace --all-targets --locked -- -D warnings &&
		check_modules &&
		cargo nextest run --workspace --locked &&
		check_doctests &&
		cargo deny --locked check &&
		cargo machete
}

check_modules() { # code that exists only inside a module, where deny.toml says that the workspace is built for Wasm
	! grep -q "$WASM" deny.toml || cargo clippy --workspace --locked --target "$WASM" -- -D warnings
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
	done < <(list '*/Makefile') # not codecs/hostile/entry.Makefile, which two of them include
	return $refused
}

check_zig() { # check_make compiles these files
	[ -n "$(list '*.zig' | tr '\0' '\n')" ] || return $ABSENT
	[ -x kits/deps/zig/zig ] || kits/fetch.sh zig kits/deps/zig || return 1
	on '*.zig' kits/deps/zig/zig fmt --check
}

check_containers() { on '*Containerfile' hadolint; }
check_shell() { on '*.sh' shellcheck && on '*.sh' shfmt -d; }
check_toml() { on '*.toml' taplo fmt --check --diff && on '*.toml' taplo check; }

check_workflows() {
	[ -d .github/workflows ] || return $ABSENT
	actionlint && zizmor --no-progress .github
}

# The alert rules of the monitoring kit, each with a value on both sides of its limit. tests/test_metrics.py holds the kit
# to the metrics that we write, and tests/test_dependencies.py the images to their hashes.
check_alerts() {
	[ -d deploy/monitoring ] || return $ABSENT
	promtool check config --lint=all --lint-fatal deploy/monitoring/prometheus.json && promtool test rules deploy/monitoring/alerts-test.json
}

check_website() {
	[ -e website/package.json ] || return $ABSENT
	# Once with the recorded rounds, so that the pages of rounds are looked at as well, and once as it is published.
	(cd website && npm ci --no-audit --no-fund && NOMON_ROUNDS=tests/rounds npm run build && npm run check &&
		npm run build && npm run check) &&
		test -s website/dist/try.html &&
		uv run --locked pytest -q -rfEs tests/test_site.py tests/test_browser.py tests/test_rounds.py tests/test_first_texts.py::test_p4_try_page_wasm_and_flip_rejection
}

check_commands() { uv run --locked deploy/commands.py; } # those that the pages show. It needs the runner of `rust`

check_english() {
	uv run --locked pytest -q tests/test_english.py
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

check_claims() { # the proof of every claim in claims.toml; the first of them asks the chain
	[ -e claims.toml ] || return $ABSENT
	uv run --locked deploy/claims.py
}

online() { # asks three times: one answer that fails must not turn a whole check into "not checked"
	for _ in 1 2 3; do
		curl --silent --head --max-time 20 --output /dev/null https://github.com && return
	done
	return 1
}

check_links() { # opens every address in the pages and in claims.toml. research/ keeps the addresses of its day
	local try here
	online || { echo "not checked: https://github.com does not answer" && return $UNCHECKED; }
	# lychee asks an address again after a timeout or a 429, not after a 5xx, and GitHub answers 503 now and then.
	# So an address is dead when three runs say so. One that is gone, a 404, fails all three.
	# A file on the branch `main` of the public repository is looked for here: it is public only after the push.
	# The pages in website/src link to files that only the build makes, so website/dist is asked for those.
	here="https?://github\.com/beautifulrem/nomon/(?:blob|tree)/main/([^#]*).* file://$PWD/\$1"
	for try in 1 2 3; do
		[ $try -eq 1 ] || { echo "asked again: run $((try - 1)) of 3 met the errors above" && sleep 20; }
		{
			list '*.md' 'website/src/*.html' claims.toml ':!research'
			# What the check `website` built: there a link to a file is an address of the public repository.
			[ ! -d website/dist ] || find website/dist -name '*.html' -print0
		} | xargs -0 lychee --remap "$here" --exclude '^file://.*/website/src/' && return
	done
	return 1
}

check_scripts() { on 'deploy/test_*.py' uv run --locked pytest -q -rfEs; }

# Tests that look into the virtual machine of our second validator (deploy/validator2/setup.sh), while it runs.
check_machine() {
	[ -e deploy/validator2/test_machine.py ] || return $ABSENT
	colima status --profile nomon >/dev/null 2>&1 || return $ABSENT
	uv run --locked pytest -q deploy/validator2
}

# Tests on a chain of our own, which runs in Docker. Where no Docker answers, pytest itself returns "absent"
# (tests/localnet/conftest.py).
check_localnet() {
	[ -e tests/localnet/conftest.py ] || return $ABSENT
	uv run --locked pytest -q -s tests/localnet # -s: a run without pulses ends at once, and pytest would drop its output
}

run() {
	local name=$1 start=$SECONDS code verdict=ok
	echo "== $name"
	"check_$name" >"$log" 2>&1
	code=$?
	# A test that could not check something skips and says so.
	if [ $code -eq 0 ] && grep -q 'not checked: ' "$log"; then code=$UNCHECKED; fi
	case $code in
	0) if grep -q '^asked again: ' "$log"; then cat "$log"; fi ;; # no retry is silent: requirement TST-14
	"$ABSENT") verdict=absent ;;
	"$UNCHECKED") verdict="not checked" && unchecked="$unchecked $name" && cat "$log" ;;
	*) verdict=REFUSED && refused="$refused $name" && cat "$log" ;;
	esac
	summary+=$(printf '%-13s %-11s %4d %5d s' "$name" "$verdict" $code $((SECONDS - start)))$'\n'
}

if [ -z "${NOMON_PINNED:-}" ]; then
	command -v mise >/dev/null || { echo "mise is missing. It brings all other tools: https://mise.jdx.dev" && exit 2; }
	NOMON_PINNED=1 exec mise exec -- deploy/check.sh "$@"
fi
export NOMON_PINNED=1
[ $# -gt 0 ] || set -- "${CHECKS[@]}"
for name in "$@"; do
	case " ${CHECKS[*]} " in *" $name "*) ;; *) echo "No check is called $name. There are: ${CHECKS[*]}" && exit 2 ;; esac
done

log=$(mktemp) refused="" unchecked="" summary=""
trap 'rm -f "$log"' EXIT
for name in "$@"; do run "$name"; done
printf '\n%-13s %-11s %4s %7s\n%s\n' check result code time "$summary"
if [ -n "$refused" ]; then echo "Refused by:$refused" && exit 1; fi
if [ -n "$unchecked" ]; then echo "Not checked:$unchecked. Nothing was refused." && exit $UNCHECKED; fi
echo "All checks passed."
