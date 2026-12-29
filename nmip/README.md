# Proposals to change a rule

**Reader:** someone who wants to change a rule, or who fears that somebody will. **Questions:** what does a proposal need, who would have been paid differently, and when does it take effect? **Owner:** Nomon maintainers. **Review:** 2027-01-17.

A proposal is a numbered file in this folder. None has changed a rule yet. The states, the waiting times and the limits of an emergency are in [How rules change](../docs/governance.md). What a new version of the rules may change is in `rules/changes.py`.

1. Copy [template.md](template.md) to `<number>-<name>.md` with the next number. Write why, what exactly changes, and what each author mines, validates and stakes on this subnet.
2. In `rules.toml` raise `version` under `[meta]`, set `from_round` to the first round of the new rules, and raise `scoring` if a run would come out differently. Then run `uv run --locked rules/freeze.py`. Steering changes only with the first round of a season. No change starts before the last season of every published release that does not know it is over ([releases.toml](releases.toml)): such a release would go on paying by the old rules, and nothing could tell it. While a proposal is open, its version may be frozen with a start on local chains only (`from_round_localnet`, and no `from_round`), so that everybody can try it; it needs the accepted proposal on the day it gets a start for a public network.
3. Run `uv run --locked python -m nmip.replay ROUNDS rules.toml > nmip/<number>-replay.json`. It judges the published rounds with the rules that held, and then with the proposed ones as if they had held from the start. It names every hotkey that would have been paid something else, and the round from which nobody can know because a run was never made. It keeps the claims of steering as they were, so a change of steering also shows its effect with its own reference code, `nmip_<number>.py`. Put the hash of the file into the head of the proposal.
4. Set the state to `review` and write the block down. After 7 days, when every objection has an answer, set `accepted` with its block. The first round of the new rules has to be at least 7 days later.
5. `uv run --locked python -m nmip.check` refuses a version of the rules without exactly one accepted proposal, a wait that is too short, a replay with other rules, new rules that start while an older release still pays, and a format that ends without a season of notice. The tests run it.

An entry keeps the rules of its cutoff until it ends, and a finished round stays as it is. So a change reaches new entries first.
