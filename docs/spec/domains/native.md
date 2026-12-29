# Domain: native software

**Reader:** a miner who works on native software. **Questions:** which files become a task, what does the codec see, and what does a real task look like? **Owner:** Nomon maintainers. **Source:** `nomon/tree.py`, `rules.toml`. **Review:** 2027-01-17.

Programs and libraries for Linux on arm64, with the packages around them.

## Where the files come from

| Source | Which file stands for a project | Its age counts from |
|---|---|---|
| Debian | From `sid`, section `main`: the largest arm64 package of the source package that changed | the oldest index that names it |
| PyPI | The `manylinux` wheel for aarch64, no pre-release | the first upload |
| GitHub | One file name pattern for each project of a fixed list | the creation of the repository |

A project is the upstream repository, so one tool in Debian, on PyPI and on GitHub is one project. The old side is the next lower version that the same source offered before. x86-64 was not measured in the study, so it is not used.

## What the codec sees

The package is unpacked, and its files become one stream: path, size and content of each, sorted by path. Of a `.deb` that is the data member, of a wheel the entries of the archive. Archives inside stay closed. Version numbers in paths stay as they are.

A project needs an open licence, in the metadata or in the package itself. A closed or unknown one passes the task over with `T_TERMS`.

## One worked task

`librust-atty-dev`, 0.2.14-3+b1 to 0.2.14-4, both from Debian and in this repository. This prints the size and the hash of the new tree, which the unpacker must hit:

<!-- run -->
```sh
uv run --locked python -m nomon.tree testnet deb tests/recorded/debian/librust-atty-dev_0.2.14-4_arm64.deb "$TMPDIR/new.tree" 1000000
```

```text
{"bytes":16569,"code":"ok","links_left_out":0,"sha256":"1be5530e42f42477396458ebc3add6412b49a1358fe5ed66f193911242e143b3"}
```

The [quickstart](../../quickstart.md) scores the sample codec on it. The [recorded files](../../../tests/recorded/README.md) list the hash of each package.

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `native.1` | A `.deb` gives the tree of its data member | `tests/test_tree.py::test_a_deb_gives_the_tree_of_its_data_member` |
| `native.2` | A package in a form that readers understand differently is refused | `tests/test_tree.py::test_debs_that_are_refused` |
| `native.3` | A path that breaks the rules is refused, also for a link | `tests/test_tree.py::test_a_path_that_breaks_the_rules_is_refused_also_for_a_link_and_a_folder` |
| `native.4` | The stated size decides before anything is written | `tests/test_tree.py::test_the_stated_size_decides_before_anything_is_written` |
| `native.5` | The answer does not depend on how the file arrives | `tests/test_tree.py::test_no_answer_depends_on_how_a_file_is_cut_into_pieces` |
| `native.6` | One project has one name in all sources | `tests/test_tasks.py::test_project_key` |

## The start line

A codec of ours that knows executables: `codecs/start/native`. [Baselines](../../reference/baselines.md) has its hashes.
