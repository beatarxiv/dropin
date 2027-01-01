# dropin Design Blueprint

`dropin` focuses on **vetted, interchangeable pure-Python drop-in replacements for existing libraries and tools**. A target can be anything with a concrete behavioral oracle and test suite: a GitHub repository, a PyPI package, a Python standard library module, or a shortened library from [Kenosis](https://github.com/beatarxiv/kenosis).

**v1 Scope (`pure` only):** in v1, all targets enforce `harmlessness_profile: "pure"` (zero third-party runtime dependencies, zero I/O-write/network/subprocess/native/reflection hazards). Greenfield or creative software projects without an executable behavioral oracle are intentionally out of scope; those belong to a different kind of `join.txt`.

## 1. Oracle-Backed Drop-In Pipeline and Scientific Control Arm

`dropin` supports both standalone drop-in replacement targets and direct pairing with [Kenosis](https://github.com/beatarxiv/kenosis), the sibling project that measures how short a library can get:

- **Standalone Drop-In Targets**: target any pure GitHub repo, PyPI package, or Python stdlib module that provides a concrete behavioral oracle and test suite via `python3 -m dropin target <name> --source <path-or-url> --oracle <oracle>`.
- **Stage 1 (Kenosis) -> Stage 2 (`dropin`)**: import a compact abstraction basis discovered under Kenosis's Kraft-verified AST-PCFG MDL scorer (`from_kenosis` in `target.json` records its library id) and turn it into an industrial drop-in library: clean public API, full type annotations, readable docstrings, public-contract tests, harmlessness vetting by the audit and by agents who read the source, and swap verification against real downstream suites.
- **No-MDL Scientific Control Arm**: run the exact same oracle-backed starting library through `dropin` directly—without MDL bit pressure—and measure downstream transfer, defect rates, code clarity, and maintenance cost against Stage 1 -> Stage 2 outputs.
- **Normal GitHub Coordination**: each target is a standard PEP 621 package under `targets/<name>/` (`pyproject.toml`, `LICENSE`, `src/<pkg>/`, `tests/upstream/`, `tests/added/`, `target.json`, `waivers.json`, `README.md`), and contributors coordinate through normal GitHub Issues and Pull Requests (`Fixes #N`).

```
                 +----------------------+
  baseline lib ->| Stage 1: Kenosis     |---(basis + provenance)---+
                 | (MDL + Breaker)      |                          |
                 +----------------------+                          v
                                                         +----------------------+
  baseline lib ---(no-MDL control arm)------------------>| Stage 2: dropin      |
  GitHub/PyPI/ ---(oracle-backed target)---------------->| (TDD + verify + swap)|
  stdlib tool                                            +----------------------+
                                                                   |
                                                   (dropin export + tree_sha256)
                                                                   v
                                                         +----------------------+
                                                         | Packages repo (tags) |
                                                         | under Alex's control |
                                                         +----------------------+
```

## 2. Tree Digest and `vetting.json` (`dropin-vetting/1`, `pure`)

Every audit captures a single non-following in-memory snapshot (`_capture_tree_snapshot`) to eliminate TOCTOU races and computes `compute_tree_sha256(root)`:

- Walks `root` in deterministic sorted POSIX relative-path order (ignoring `__pycache__`, `.pytest_cache`, `.git`, `.mypy_cache`, `.ruff_cache`, and the `*.egg-info` directory that `pip install -e .` puts at the root of `src/`). Ignored directories are never exported.
- Feeds length-framed records `file\0<rel_posix_path>\0<byte_len>\0<raw_bytes>` (plus explicit symlink/special-file records) into SHA-256 so path boundaries cannot collide and any 1-byte edit, rename, addition, or deletion changes the digest.

`audit_harmlessness(root, allowed_imports=...)` rejects non-Python binaries/hooks/executables/symlinks (`.so`, `.pyd`, `.dll`, `.dylib`, `.pth`, `._pth`, `.exe`, `.sh`, `.bat`, `.ps1`, `.pyc`, executable bits, ELF/Mach-O/PE/`#!` headers), parses every `.py` file with Python's `ast` module, tracks import aliases and receiver-aware `Path`/namespace bindings, closes `getattr`/`setattr`/`delattr`/`vars`/`locals`/`globals` reflection bypasses, and returns a typed `VettingReport` whose `.to_receipt(...)` emits `VettingReceipt` (`schema = "dropin-vetting/1"`, `policy_version = "dropin-policy/3"`, `harmlessness_profile = "pure"`):

```json
{
  "schema": "dropin-vetting/1",
  "policy_version": "dropin-policy/3",
  "harmlessness_profile": "pure",
  "tree_sha256": "<64-char sha256>",
  "passed": true,
  "files_scanned": ["pkg/__init__.py", "pkg/core.py"],
  "finding_count": 0,
  "findings": [],
  "allowed_imports": null,
  "auditor": "dropin.vetting",
  "audited_at_utc": "2026-12-30T00:00:00+00:00",
  "notes": ""
}
```

`policy_version` names the audit rules. It changes whenever they do, and `dropin verify` then treats older receipts as stale until a new one is issued.

The audit can miss things, so agents also read the source. `reviews.json` (`dropin-reviews/1`) records who read which digest, when, and what they found. A reviewer is an agent or a person who didn't write that version of the code, and both use the same format. `scripts/target_records.py` reads the file, and the site shows the reviews of the current digest.

## 3. Transparent Interchangeability (`dropin swap`)

`dropin/swap.py` implements `run_with_swap(mappings, command, ..., capture_output=False) -> SwapResult` using zero third-party dependencies and without mutating the host environment:

1. Resolves each `<orig>=<replacement>` into a typed `SwapTarget` (`file`, `package_dir`, or installed `module`), failing loud on missing targets.
2. Creates an ephemeral staging directory under `/dev/shm` (`dropin_swap_*`) containing a generated `sitecustomize.py` and telemetry file.
3. Prepends the staging directory to `PYTHONPATH` for the child process only.
4. On child startup, Python's `site` module imports `sitecustomize.py`, which:
   - Evicts any non-bootstrap mapped module already in `sys.modules`.
   - Inserts `_DropinSwapFinder` at `sys.meta_path[0]` with `_TelemetryLoader` recording resolved file paths and SHA-256 digests into `/dev/shm`.
   - Removes the staging directory from `sys.path` and cleanly chains any pre-existing host `sitecustomize.py` outside the staging directory so host site hooks are never shadowed.
5. Parses telemetry into a typed `SwapResult` (`verdict`: `exercised` / `unexercised` / `failed`, catching `python3 -I` or unused swaps) and cleans up `/dev/shm/dropin_swap_*` unconditionally in `finally`.

## 4. Verification (`dropin verify`) and Standalone Export (`dropin export`)

- **`dropin verify <target_dir>` (`dropin/verify.py`)**:
  - Strictly validates `target.json` (`dropin-target/1`, `harmlessness_profile: "pure"`) and `waivers.json` (`dropin-waivers/1`).
  - Runs live `audit_harmlessness(target_dir / "src", ...)` and checks `vetting.json` parity when present (`--write-vetting` writes a fresh receipt).
  - Runs `pytest` on `tests/upstream/` and `tests/added/` with `PYTHONPATH=src`, `TMPDIR=/dev/shm`, and structured JUnit XML parsing (no brittle stdout scraping; temp XML and pytest cache live in `/dev/shm` and are cleaned up in `finally`).
  - Cross-checks upstream failures against explicit `waivers.json`, reporting both unmodified upstream pass counts (`unmodified_passed / total`) and waived/unwaived/invalid waivers. Skipped tests are counted, and a suite in which no upstream test passes fails.
  - Runs configured `swap_checks` via `dropin.swap.run_with_swap` (skippable with `--skip-swap`) and emits a typed `VerifyReport` (`dropin-status/1`, optional `--write-status` -> `status.json`, with local paths removed because that file is meant to be committed).
- **`dropin export <target_dir> --out <dir>` (`dropin/export.py`)**:
  - Writes a release repository layout: `<dir>/packages/<package>/`, plus one entry per package in `<dir>/INDEX.json` (`dropin-packages-index/1`). Each package holds `src/`, `pyproject.toml`, `README.md`, the target's `LICENSE*`/`COPYING*`/`NOTICE*` files, `VETTING.json` (the receipt for the `src/` beside it) and `STATUS.json` (the `dropin-status/1` report from this export). A target's `consumer_results.json` ships as `CONSUMER_REPORT.json`.
  - Requires an `active` target, a passed `vetting.json` that matches the live digest, upstream's license text, and a passing `verify_target` run. Every refusal is an `ExportError` with an `ExportFailureReason`. The CLI prints the reason and exits 2.
  - Builds in a staging directory, then moves the package into place. It replaces only packages it wrote, and treats a damaged index as an error.
  - Keeps the original import name, so the shipped digest equals the vetted one. Standard library replacements become `dropin_<module>`, because Python would never import an installed copy under the original name. `--import-name` chooses another name. After a rename, the package's imports of itself are rewritten, the tree is audited again, and both digests are recorded.
  - Gives the distribution upstream's name, such as `jmespath`, when the import name is kept. Under another name, pip would not count it as upstream. Installing botocore after a `dropin-jmespath` put upstream's files over ours without a warning.
  - Gives every package upstream's version, then `+dropin.` and the first 8 hex digits of the exported `src/` digest, such as `1.1.0+dropin.d27e0e07`. `pip list` then shows that it is not the official package, and other packages still accept it as 1.1.0. pip keeps an installed package if the new one has the same version, so the version has to change whenever the code does. If all 8 digits are decimal, leading zeros are dropped, because pip would drop them too. The digits don't show which of two versions is newer.
  - Names the distribution `dropin-<name>` when the import name changes, as it does for the standard library: `dropin-difflib` is imported as `dropin_difflib`. `--package-name` chooses another name.
  - Marks every package `Private :: Do Not Upload`, so that PyPI refuses it. The packages install from Git only, because upstream's names belong to others on PyPI.
  - Removes local paths from the files it generates, and refuses a source tree that contains one.

## 5. Site

`scripts/build_site.py` writes a static site to `site/`. The front page has a prompt to give to an AI agent and a table of the active targets. Each target has a page with its checks, its reviews and its origin, read from the files in `targets/<name>/`. A saved report is shown only while its digest matches the source beside it. The site also serves `join.txt`, `rules.txt`, `llms.txt` and `credits.json`, the feed that beatarxiv.org reads.

`scripts/check_public.py` looks for private paths, keys, stale receipts and broken links, in the repository and in the built site. CI runs both scripts. No push publishes the site. That takes a manual run of `.github/workflows/pages.yml` from the Actions tab.
