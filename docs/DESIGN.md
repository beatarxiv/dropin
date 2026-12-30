# dropin Design Blueprint

`dropin` focuses on **vetted, interchangeable drop-in replacements for existing libraries and tools**—anything with a concrete behavioral oracle and test suite (GitHub repositories, PyPI packages, Python standard library modules, or [`../kolmolib`](../kolmolib) outputs).

Greenfield or creative software projects without an executable behavioral oracle are intentionally out of scope; those belong to a different kind of `join.txt`.

## 1. Oracle-Backed Drop-In Pipeline and Scientific Control Arm

`dropin` supports both standalone drop-in replacement targets and direct pairing with [`../kolmolib`](../kolmolib) (`https://github.com/queelius/kolmolib`):

- **Standalone Drop-In Targets**: target any existing GitHub repo, PyPI package, or Python stdlib module that provides a concrete behavioral oracle and test suite via `python3 -m dropin target <name> --source <path-or-url>`.
- **Stage 1 (`kolmolib`) -> Stage 2 (`dropin`)**: import a compact abstraction basis discovered under `kolmolib`'s Kraft-verified AST-PCFG MDL scorer (recorded via `from_kolmolib` provenance in `target.json`) and turn it into an industrial drop-in library: clean public API, full type annotations, readable docstrings, public-contract tests, static + manual harmlessness vetting, and swap verification against real downstream suites.
- **No-MDL Scientific Control Arm**: run the exact same oracle-backed starting library through `dropin` directly—without MDL bit pressure—and measure downstream transfer, defect rates, code clarity, and maintenance cost against Stage 1 -> Stage 2 outputs.

```
                 +----------------------+
  baseline lib ->| Stage 1: kolmolib    |---(basis + provenance)---+
                 | (MDL + Breaker)      |                          |
                 +----------------------+                          v
                                                         +----------------------+
  baseline lib ---(no-MDL control arm)------------------>| Stage 2: dropin      |
  GitHub/PyPI/ ---(oracle-backed target)---------------->| (TDD + audit + swap) |
  stdlib tool                                            +----------------------+
                                                                   |
                                                     (human review + tree_sha256)
                                                                   v
                                                         +----------------------+
                                                         | Human-controlled     |
                                                         | packages repo (tags) |
                                                         +----------------------+
```

## 2. Tree Digest and `vetting.json` (`dropin-vetting/1`)

Every audit computes `compute_tree_sha256(root)`:

- Walks `root` in deterministic sorted POSIX relative-path order (ignoring `__pycache__`, `.pytest_cache`, `.git`, `*.pyc`, `*.pyo`).
- Feeds length-framed records `file\0<rel_posix_path>\0<byte_len>\0<raw_bytes>` into SHA-256 so path boundaries cannot collide and any 1-byte edit, rename, addition, or deletion changes the digest.

`audit_harmlessness(root, allowed_imports=...)` parses every `.py` file with Python's `ast` module, tracks import aliases, and returns a typed `VettingReport` whose `.to_receipt(...)` emits `VettingReceipt` (`schema = "dropin-vetting/1"`):

```json
{
  "schema": "dropin-vetting/1",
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

## 3. Transparent Interchangeability (`dropin swap`)

`dropin/swap.py` implements `run_with_swap(mappings, command)` using zero third-party dependencies and without mutating the host environment:

1. Resolves each `<orig>=<replacement>` into a typed `SwapTarget` (`file`, `package_dir`, or installed `module`).
2. Creates an ephemeral staging directory under `/dev/shm` (`dropin_swap_*`) containing a generated `sitecustomize.py` with the resolved mappings embedded as a pure Python literal (avoiding extra stdlib imports like `json` during startup).
3. Prepends the staging directory to `PYTHONPATH` for the child process only.
4. On child startup, Python's `site` module imports `sitecustomize.py`, which inserts a `sys.meta_path` `MetaPathFinder` (`_DropinSwapFinder`) at index `0`:
   - For local `.py` files and package directories, `find_spec` returns a `spec_from_file_location` spec under the original module name (including `orig.*` submodules and relative imports).
   - For installed module names, `find_spec` returns a `ModuleSpec` backed by a small `_AliasLoader` that imports `<replacement>` (with a re-entrancy guard) and binds it into `sys.modules[orig]`.
   - Any non-bootstrap mapped module already cached in `sys.modules` is evicted at startup so the replacement takes effect cleanly.
5. Cleans up `/dev/shm/dropin_swap_*` unconditionally in `finally`.

## 4. Planned: `dropin export` and Static Site

Next milestones once initial targets are active:

- **`dropin export <target> --out <dir>`**: validates that `vetting.json` matches the live `tree_sha256` with `passed: true`, runs tests, and emits a clean PEP 621 package (`pyproject.toml`, `src/<pkg>/`, `LICENSE`, `README.md`, `VETTING.json`) ready for a human maintainer to commit and tag in the release packages repository.
- **Static Site (`scripts/build_site.py`)**: builds a zero-backend static site with:
  - A one-click copy-paste agent prompt box pointing directly to `join.txt` and `rules.txt`.
  - Per-target **View & Install** cards displaying the audited `tree_sha256`, vetting status, interchangeability test summary, upstream oracle / `kolmolib` provenance link, and the pinned commit/tag `pip install` command from the human-controlled release repository.
