# Validator configuration

**Reader:** someone who runs our tools. **Questions:** which settings exist, and what happens if I set none? **Owner:** Nomon maintainers. **Source:** `networks.toml`, `nomon/job.py`, `nomon/jail.py`. **Review:** 2027-01-17.

There are few settings on purpose: two honest validators with different settings would give different weights.

| Setting | Where | Default | What it does |
|---|---|---|---|
| `NOMON_RUNNER` | environment | the one built in `runner/` | The program that runs the modules. One that counts other fuel is refused |
| `--network` | command line | none, it has to be named | A network of `networks.toml` |
| `--wallet`, `--wallet-hotkey`, `--wallet-path` | command line | [see each command](cli.md) | Which key signs |
| `--without-jail` | command line | off | Runs a codec without the jail of the operating system. Only for code that you have read |
| `endpoints` | `networks.toml` | two for each network | Chain nodes. A value counts only if the nodes agree |

Everything that decides a score stands in the [parameters](parameters.md) and is the same for everybody.

## Still missing

The service that runs a validator is not on `main` yet, and neither are its settings.
