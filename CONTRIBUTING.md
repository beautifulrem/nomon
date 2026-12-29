# Contributing

One person maintains this repository at present. A small change with a test gets in much sooner than a large one.

## Before you write code

- **You found a hole** that could be used against miners, validators or stakers: [report it in private](SECURITY.md), not as an issue.
- **You want to change a rule**, that is anything in `spec/`, `rules.toml` or `docs/formats.md`: open the issue *Change of a rule* first. Rules decide who is paid, so the reason and the people who gain or lose come before the code. On testnet the maintainer decides, in public. Stake decides about the mix of tasks, never about rules.
- **Anything else that is larger than a small fix**: open an issue first, so that nobody writes it twice.

## Run the checks

<!-- not run: these are the checks themselves, and CI runs them for every change -->
```sh
uv run pytest                    # the tests, a few seconds
deploy/check.sh                  # everything, as in CI
deploy/check.sh ruff types       # only some of it
```

`deploy/check.sh` needs [mise](https://mise.jdx.dev), which fetches the other programs in the versions of `mise.toml`. All of it has to pass before we merge. This also holds for us: nothing reaches `main` before CI has passed on Linux (x86-64 and arm64) and macOS.

## What a change needs

- **One purpose**, and a test that fails without it.
- **Constants of the rules in `rules.toml` only.** `spec/` knows integers and exact fractions, nothing that rounds. `tests/test_spec_source.py` refuses the rest.
- **New answers of the rules explained.** `uv run vectors/make.py` writes `vectors/` again. Say why each line changed.
- **A claim with its proof.** A number or a claim in the README, in the [judging guide](docs/judges.md) or in the text of the [whitepaper](paper/nomon.pdf) needs its entry in `claims.toml`. Nobody types a NetUID, a state or a count into a page: `uv run deploy/pages.py` writes them.
- **A page that somebody has read.** When you change the words of a page that is published, a test fails and prints a line for `claims.toml`. Read your change for a claim without an entry and for a state of the chain typed by hand, then copy the line.
- **A line in [docs/dependencies.md](docs/dependencies.md)** for a new package or program.
- **A line in [CHANGELOG.md](CHANGELOG.md)** if miners, validators, stakers or checkers have to know.
- **Commits** in the form of [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/), such as `fix(spec): refuse an empty path`. The text below says what was wrong and why this repairs it.
- **Plain English**: short sentences, and only claims that you can show.

We squash a pull request into one commit under your name. Part of our work is not public yet, so we then copy your commit to our side.

## Generated code and reports

Use the tools that you like. You are the author all the same:

- You have read every line, can explain it, and ran the checks yourself.
- A report names the commit and the steps that you ran, and shows what came out. The output of a scanner or a model is a reason to look, not a report.
- We close, without a long answer, what nobody has tried out.

## Licence

What you contribute is under the [Apache License 2.0](LICENSE), as its section 5 says. If you take code or data from somewhere else, name the source and its licence in the commit.
