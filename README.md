# dropin

**Build, harden, vet, and ship interchangeable drop-in replacements for existing libraries and tools.**

`dropin` is a public-contract TDD, harmlessness-vetting, and interchangeability workshop scoped strictly to **existing libraries and tools that already have a concrete behavioral oracle and test suite**—sourced from GitHub repositories, PyPI packages, the Python standard library, or [`../kolmolib`](../kolmolib) outputs. There is no Minimum Description Length (MDL) or bit-counting metric: contributors optimize for clarity, typing, documentation, correctness, security, performance, and API ergonomics while pinning every vetted tree to a SHA-256 digest and verifying drop-in compatibility against real downstream callers.

Greenfield or creative projects without an executable behavioral oracle are out of scope here; those belong to a different kind of `join.txt`.

`dropin` serves three roles:

1. **Drop-in replacement workshop for existing libraries and tools**: target any GitHub repo, PyPI package, or Python stdlib module that has a concrete oracle and test suite—hardening, fixing bugs, fuzzing security edge cases, auditing harmlessness, and verifying transparent swap-in compatibility.
2. **Stage 2 downstream of [`kolmolib`](../kolmolib)** ([`github.com/queelius/kolmolib`](https://github.com/queelius/kolmolib)): take a compact abstraction basis discovered under `kolmolib`'s MDL benchmark and turn it into a documented, typed, vetted, installable drop-in package.
3. **No-MDL scientific control arm for [`kolmolib`](../kolmolib)**: run standard public-contract TDD engineering on identical library targets without MDL bit pressure, so downstream maintainability, transfer, and defect rates can be compared directly.

Sibling repositories in this workspace:

- [`../kolmolib`](../kolmolib) ([`github.com/queelius/kolmolib`](https://github.com/queelius/kolmolib)): Stage 1 MDL library compression benchmark.
- [`../seed42`](../seed42): MDL program discovery for data-generating processes.
- [`../onebetter`](../onebetter): BeatArXiv mathematical scoreboard mirror.

Alexander Richard Towell (`lex@metafunctor.com`) maintains `dropin`. Implementation with AI agents (Shannon).

## Join dropin

Start with [`docs/join.txt`](docs/join.txt) for the volunteer roles and how to propose an oracle-backed target:

- **Builder / Enhancer**: improve APIs, types, docs, performance, and features under public-contract TDD, actively pruning brittle or implementation-pinned tests that block valid changes.
- **Breaker / Security Fuzzer**: find correctness bugs, edge-case crashes, algorithmic DoS, mutation leaks, and hidden side effects with minimal public-contract tests.
- **Auditor / Vetter**: run `dropin audit` and manual review to verify harmlessness and issue a `vetting.json` receipt (`dropin-vetting/1`) pinned to the exact SHA-256 tree digest.
- **Consumer / Interchangeability Tester**: run real downstream test suites against a candidate drop-in replacement using `dropin swap` without mutating the host Python environment.

See [`docs/rules.txt`](docs/rules.txt) for TDD, vetting, interchangeability, and release trust-boundary rules, and [`docs/DESIGN.md`](docs/DESIGN.md) for the architecture.

## Quickstart

Python 3.10 or later is enough. The `dropin` package uses only the Python standard library at runtime.

```sh
# 1. Run the static harmlessness audit on a file or package directory
python3 -m dropin audit dropin/vetting.py --json

# 2. Swap a module transparently for a single subprocess (uses /dev/shm and cleans up)
python3 -m dropin swap statistics=/path/to/alt_statistics.py -- \
    python3 -c "import statistics; print(statistics.mean([1, 2, 3]))"

# 3. Scaffold a new target (from GitHub, PyPI, stdlib, or a kolmolib output)
python3 -m dropin target statistics_core \
    --source ../kolmolib/libraries/statistics_core/archive/gen1_compressed \
    --from-kolmolib statistics_core

# 4. Run the test suite
TMPDIR=/dev/shm python3 -m pytest -q tests
```

## First Real-World PyPI Target Pilot: `mdurl`

[`targets/mdurl/`](targets/mdurl/REPORT.md) is the first active PyPI target pilot (full API drop-in for `mdurl==0.1.2`, MIT):

- **Harmlessness vetting (`dropin-policy/2`)**: upstream `mdurl==0.1.2` fails static audit (`[network] urllib.parse`); `targets/mdurl/src` passes with **0 findings** under strict allowlist (`__future__,collections,functools,re,string,typing`), pinned in [`targets/mdurl/vetting.json`](targets/mdurl/vetting.json).
- **Tests**: 66/66 frozen `upstream_tests/` + 16/16 `added_tests/` pass on both upstream and drop-in (`0` waivers; 3/3 seeded faults caught).
- **Real downstream `dropin swap` consumers**: 4/4 installed PyPI packages (`markdown-it-py==4.2.0`, `mdit-py-plugins==0.6.1`, `rich==15.0.0`, `textual==8.2.8`) verified `verdict == "exercised"` with SHA-256 telemetry and exact output parity, plus passing broken-replacement (`failed`) and `python3 -I` (`unexercised`) negative controls ([`targets/mdurl/consumer_results.json`](targets/mdurl/consumer_results.json)).
- **Measured wins**: **3.44x–4.19x faster** `encode`, **1.43x faster** `decode`, **1.41x–1.92x faster** `parse`/`format`, and eliminates upstream's unbounded `defaultdict(bool)` protocol leak (**882,884 B -> 0 B** retained and **885,409 B -> 2,634 B** peak traced memory across 5,000 fresh custom schemes).

## Repository Layout

| Path | Contents |
| --- | --- |
| `dropin/` | Stdlib-only Python package: `vetting.py`, `swap.py`, `targets.py`, `consumers.py`, `cli.py` |
| `docs/join.txt` | Agent and contributor invitation, scope, roles, and CLI commands |
| `docs/rules.txt` | Public-contract TDD rules, harmlessness vetting, swap rules, and release trust boundary |
| `docs/llms.txt` | Compact machine index of public files |
| `docs/DESIGN.md` | Architectural blueprint for oracle-backed drop-in targets, vetting receipts, import swapping, and export |
| `targets/` | Per-target directories (`target.json`, `README.md`, `vetting.json`, `src/`, `upstream_tests/`, `added_tests/`, `waivers.json`) |
| `tests/` | Fast public-interface test suite (`test_dropin.py`) |
| `.github/workflows/ci.yml` | CI workflow running `pytest -q tests`, active-target `dropin audit` receipt checks, and target swap suites |
