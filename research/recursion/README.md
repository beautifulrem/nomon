# X6. How deep may a module call itself?

A module that calls itself without end fills the stack of the machine. The runner stops it with `I_STACK`. How deep it gets until then depends on the processor, so near the limit one validator can see `ok` and another `I_STACK`. Question, values and rule of choice were written down before the runs.

**Answer, 2026-12-29: option (c). We do not count the calls.** The count costs more than 5% in at least one of our codecs, and the rule asked for less in all eight modules. So an overflow stays a failed task, and one thing stays open: a module can overflow on one processor and finish on another.

## Depth on two processors

The deepest call that still ends with `ok`, with the runner as it is and a stack of 1 MiB:

| Module | arm64, macOS | x86-64, Linux |
|---|---:|---:|
| One local | 21,836 | **32,757** |
| Through a table | 21,836 | 21,838 |
| Two functions in turn | 4,366 | 4,518 |
| 60 parameters | 1,072 | **1,021** |
| 200 locals in use | 641 | 641 |
| 100 vectors in use | 641 | 641 |
| 200 values on the operand stack | 641 | 641 |

Four of seven differ, by up to a half. Neither processor always goes deeper. So a miner can write a module that finishes on one machine and overflows on another. Our own codecs stay far away from that: the deepest chain of calls in them is 19.

## A count of the calls

Option (a) adds a global to the module that goes up before each call and down after it, and traps above a limit. A count is usable if one limit lies below every overflow and at least twice above what our codecs reach.

| Count | Lowest overflow, both processors | Highest in our codecs, and twice that | Usable for these seven |
|---|---:|---:|---|
| One for each call | 642 | 19, 38 | yes |
| One for each call, plus parameters and locals of the caller | 1,283 | 299, 598 | yes |

The rules admit larger frames than these seven have. In a trial outside this script, a function that keeps 998 vectors in use overflowed after 64 calls on arm64, which leaves a plain count little room above 38. The second count does not see what a function keeps on its operand stack: that module sets its lowest overflow.

## What counting costs

The first run compared the processor time of our codecs with and without the count, seven times each, on a busy machine. The ratios of one module, the Android unpacker, lay between 0.90 and 1.23, too far apart to see 5%, and the start line for native software did not finish. Its numbers are in [`first/slow.json`](first/slow.json) and decide nothing.

The second run took 21 ratios for each module, under a rule that was written down before: the upper end of the 95% interval of the median has to be under 1.05 for each of the eight.

| Module | Median | 95% interval | Under 1.05 | More instructions |
|---|---:|---:|---|---:|
| Android, unpack | 1.101 | 1.061 to 1.113 | **no** | +9.5% |
| Native software, unpack | 1.063 | 1.049 to 1.118 | **no** | +6.4% |
| Android, pack | 1.025 | 1.008 to 1.051 | **no** | +3.5% |
| Native software, pack | 1.021 | 1.007 to 1.0501 | **no** | +1.0% |
| AI weights, unpack | 1.014 | 0.977 to 1.047 | yes | +1.1% |
| Template, unpack | 0.999 | 0.936 to 1.013 | yes | +0.1% |
| AI weights, pack | 0.997 | 0.965 to 1.012 | yes | +2.1% |
| Template, pack | 0.984 | 0.958 to 1.003 | yes | -1.4% |

- **Four modules do not show it.** One is enough for (c), because counting changes the fuel of every codec and has to earn a new version of the rules.
- **The Android unpacker is slower without doubt.** Its whole interval lies above 1.05, and it needs 9.5% more instructions. The unpacker for native software needs 6.4% more.
- **The machine was not quiet.** Programs of others ran beside the measurement, on an Apple M4: the load was 8.0 at its start and 5.5 at its end. That makes the intervals wider. The two packers miss the limit by a thousandth or less, and load may be the reason. The number of instructions hardly depends on load, and it says the same about the two unpackers.
- **Fuel hides it.** The Android unpacker burns only 1.5% more fuel with the count. So a limit of fuel would not show what the count costs.

[`slow.json`](slow.json) has every ratio.

## Repeat

```sh
python3 -I research/recursion/x6.py make /tmp/modules
python3 -I research/recursion/x6.py depth <runner> /tmp/modules
```

`depth` takes under a minute and needs only Python and the runner. The head of [`x6.py`](x6.py) has the other commands. [`depth/`](depth), [`counts.json`](counts.json) and [`ours.json`](ours.json) hold the results. The runners of both machines name the same Wasmtime, 48.0.12, and the same fuel table.
