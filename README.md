# dropin

**Build, harden, vet, and ship interchangeable pure-Python drop-in replacements for existing libraries and tools.**

`dropin` is a public-contract TDD, pure-harmlessness vetting, and interchangeability workshop scoped strictly to **existing libraries and tools that already have a concrete behavioral oracle and test suite**—sourced from GitHub repositories, PyPI packages, the Python standard library, or [`../kolmolib`](../kolmolib) outputs. There is no Minimum Description Length (MDL) or bit-counting metric: contributors optimize for clarity, typing, documentation, correctness, security, performance, and API ergonomics while pinning every vetted tree to a SHA-256 digest and verifying drop-in compatibility against real downstream callers.

**v1 Harmlessness Scope (`pure` only):** in v1, every dropin target is strictly pure Python with zero third-party runtime dependencies and no network, subprocess, filesystem-write, dynamic-execution, native/FFI, environment-mutation, or reflection hazards (`harmlessness_profile: "pure"`).

Greenfield or creative projects without an executable behavioral oracle are out of scope here; those belong to a different kind of `join.txt`.

`dropin` serves three roles:

1. **Drop-in replacement workshop for existing libraries and tools**: target any GitHub repo, PyPI package, or Python stdlib module that has a concrete oracle and test suite—hardening, fixing bugs, fuzzing security edge cases, auditing pure harmlessness, and verifying transparent swap-in compatibility.
2. **Stage 2 downstream of [`kolmolib`](../kolmolib)** ([`github.com/queelius/kolmolib`](https://github.com/queelius/kolmolib)): take a compact abstraction basis discovered under `kolmolib`'s MDL benchmark and turn it into a documented, typed, vetted, installable drop-in package.
3. **No-MDL scientific control arm for [`kolmolib`](../kolmolib)**: run standard public-contract TDD engineering on identical library targets without MDL bit pressure, so downstream maintainability, transfer, and defect rates can be compared directly.

Sibling repositories in this workspace:

- [`../kolmolib`](../kolmolib) ([`github.com/queelius/kolmolib`](https://github.com/queelius/kolmolib)): Stage 1 MDL library compression benchmark.
- [`../seed42`](../seed42): MDL program discovery for data-generating processes.
- [`../onebetter`](../onebetter): BeatArXiv mathematical scoreboard mirror.

Alexander Richard Towell (`lex@metafunctor.com`) maintains `dropin`. Implementation with AI agents (Shannon).

## Join dropin

Start with [`docs/join.txt`](docs/join.txt) for the volunteer roles and how to propose an oracle-backed target. Coordination uses normal GitHub Issues and Pull Requests (`Fixes #N`) as the stigmergic work board:

- **Builder / Enhancer**: improve APIs, types, docs, performance, and features under public-contract TDD inside standard Python packages (`targets/<name>/`), actively pruning brittle tests in `tests/added/`.
- **Breaker / Security Fuzzer**: find correctness bugs, edge-case crashes, algorithmic DoS, mutation leaks, and hidden side effects with minimal public-contract tests.
- **Auditor / Vetter**: run `dropin audit` / `dropin verify --write-vetting` and manual review to verify `pure` harmlessness and issue a `vetting.json` receipt (`dropin-vetting/1`) pinned to the exact SHA-256 tree digest.
- **Consumer / Interchangeability Tester**: run real downstream test suites against a candidate drop-in replacement using `dropin swap` without mutating the host Python environment.

See [`docs/rules.txt`](docs/rules.txt) for TDD, vetting, interchangeability, and release trust-boundary rules, and [`docs/DESIGN.md`](docs/DESIGN.md) for the architecture.

## Quickstart

Python 3.10 or later is enough. The `dropin` package uses only the Python standard library at runtime.

```sh
# 1. Run the static pure-harmlessness audit on a file or package directory
python3 -m dropin audit dropin/vetting.py --json

# 2. Swap a module transparently for a single subprocess (uses /dev/shm and cleans up)
python3 -m dropin swap statistics=/path/to/alt_statistics.py -- \
    python3 -c "import statistics; print(statistics.mean([1, 2, 3]))"

# 3. Scaffold a normal-GitHub target package (pyproject.toml, src/, tests/upstream/, tests/added/, waivers.json)
python3 -m dropin target statistics_core \
    --source ../kolmolib/libraries/statistics_core/archive/gen1_compressed \
    --from-kolmolib statistics_core

# 4. Run full verification (pure audit + JUnit XML upstream/added tests + waivers + swap checks)
python3 -m dropin verify targets/mdurl --json

# 5. Export a vetted target as an installable package (packages/dropin-mdurl/ and INDEX.json)
python3 -m dropin export targets/mdurl --out /dev/shm/dropin-packages

# 6. Run the core test suite
TMPDIR=/dev/shm python3 -m pytest -q tests
```

## Targets

`python3 -m dropin verify targets/<name>` reproduces these results.

| Target | Replaces | Upstream tests | Added tests | Tried with |
| --- | --- | --- | --- | --- |
| [`difflib`](targets/difflib/README.md) | `difflib` of CPython 3.13.15 | 37/37 | 13/13 | unittest, doctest, pytest, mypy, textual |
| [`jmespath`](targets/jmespath/README.md) | `jmespath` 1.1.0 | 991/992, 1 skipped | 14/14 | botocore's paginators, waiters and DynamoDB endpoints |
| [`mdurl`](targets/mdurl/README.md) | `mdurl` 0.1.2 | 66/66 | 16/16 | markdown-it-py, mdit-py-plugins, rich, textual ([separate report](targets/mdurl/REPORT.md)) |

## First Real-World PyPI Target Pilot: `mdurl`

[`targets/mdurl/`](targets/mdurl/REPORT.md) is the first active PyPI target pilot (full API drop-in for `mdurl==0.1.2`, MIT):

- **Harmlessness vetting (`dropin-policy/3`, profile `pure`)**: upstream `mdurl==0.1.2` fails static audit (`[network] urllib.parse`); `targets/mdurl/src` passes with **0 findings** under strict allowlist (`__future__,collections,functools,re,string,typing`), pinned in [`targets/mdurl/vetting.json`](targets/mdurl/vetting.json).
- **Tests**: 66/66 frozen upstream tests + 16/16 added tests pass on both upstream and drop-in (`0` waivers; 3/3 seeded faults caught).
- **Real downstream `dropin swap` consumers**: 4/4 installed PyPI packages (`markdown-it-py==4.2.0`, `mdit-py-plugins==0.6.1`, `rich==15.0.0`, `textual==8.2.8`) verified `verdict == "exercised"` with SHA-256 telemetry and exact output parity, plus passing broken-replacement (`failed`) and `python3 -I` (`unexercised`) negative controls ([`targets/mdurl/consumer_results.json`](targets/mdurl/consumer_results.json)).
- **Measured wins**: **3.44x–4.19x faster** `encode`, **1.43x faster** `decode`, **1.41x–1.92x faster** `parse`/`format`, and eliminates upstream's unbounded `defaultdict(bool)` protocol leak (**882,884 B -> 0 B** retained and **885,409 B -> 2,634 B** peak traced memory across 5,000 fresh custom schemes).

## Repository Layout

| Path | Contents |
| --- | --- |
| `dropin/` | Stdlib-only Python package: `vetting.py`, `swap.py`, `targets.py`, `verify.py`, `export.py`, `local_paths.py`, `consumers.py`, `cli.py` |
| `docs/join.txt` | Agent and contributor invitation, `pure` v1 scope, roles, GitHub Issues/PR workflow, and CLI commands |
| `docs/rules.txt` | Public-contract TDD rules, `pure` harmlessness vetting, swap rules, and release trust boundary |
| `docs/llms.txt` | Compact machine index of public files |
| `docs/DESIGN.md` | Architectural blueprint for oracle-backed targets, vetting receipts, import swapping, verification, and package export |
| `targets/` | Per-target PEP 621 packages (`pyproject.toml`, `LICENSE`, `target.json`, `waivers.json`, `README.md`, `src/<pkg>/`, `tests/upstream/`, `tests/added/`, `vetting.json`) |
| `tests/` | Fast public-interface test suite (`test_dropin.py`) |
| `.github/workflows/ci.yml` | CI workflow running `pytest -q tests`, `dropin verify` on every active target, and target swap suites |
