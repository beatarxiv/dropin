# dropin Targets

Each target represents an existing library or tool with a concrete behavioral oracle and test suite. It comes from a GitHub repo, a PyPI package, the Python standard library, or [Kenosis](https://github.com/beatarxiv/kenosis). In v1, all targets enforce `harmlessness_profile: "pure"` (pure Python, zero third-party runtime dependencies). Greenfield or creative projects without an executable oracle are out of scope here.

Each target under `targets/<name>/` is a **normal PEP 621 Python package** so plain `pytest` and `pip install -e .` work out of the box:

```text
targets/<name>/
  pyproject.toml        # PEP 621 package (src/ layout, dependencies = [], pytest config)
  LICENSE               # upstream's license text, copied verbatim (required by dropin export)
  NOTICE                # optional; exported too. Summarize your changes here if the license asks for it, as PSF-2.0 does
  target.json           # schema "dropin-target/1" (package_name, source, oracle, upstream_version, license, requires_python, pure profile, allowed_imports, swap_checks)
  waivers.json          # schema "dropin-waivers/1" (explicit audited waivers for non-contractual upstream tests)
  README.md             # target overview, provenance, and verify/swap/export commands
  src/<package_name>/   # candidate pure-Python drop-in source tree
  tests/conftest.py     # makes every test use the copy in src/, since pytest may have imported another one already
  tests/upstream/       # frozen upstream ground-truth test suite
  tests/added/          # freely prunable behavioral, property, and breaker regression tests
  vetting.json          # digest-pinned dropin-vetting/1 receipt (generated via dropin audit / verify --write-vetting)
  status.json           # schema "dropin-status/1", the saved result of dropin verify --write-status
  reviews.json          # optional, schema "dropin-reviews/1". Reviews of the source by people, added by hand
```

A review in `reviews.json` names the exact source that the person read. Copy `tree_sha256` from `vetting.json`:

```json
{
  "schema": "dropin-reviews/1",
  "reviews": [
    {
      "reviewer": "Jane Example",
      "reviewed_at_utc": "2027-01-15T10:00:00+00:00",
      "tree_sha256": "<digest from vetting.json>",
      "notes": "optional"
    }
  ]
}
```

Any change to `src/` changes the digest, and the site then shows the target as not reviewed again.

## Creating a Target

Scaffold a new oracle-backed target with the CLI:

```sh
# Standalone GitHub / PyPI / stdlib target
python3 -m dropin target mylib \
    --source https://github.com/example/mylib \
    --oracle "mylib==1.2.3" \
    --upstream-version 1.2.3 \
    --license MIT \
    --allow-imports collections,re,typing

# Target that starts from a shortened Kenosis library
python3 -m dropin target statistics_core \
    --source https://github.com/beatarxiv/kenosis/tree/main/libraries/statistics_core/archive/gen1_compressed \
    --from-kenosis statistics_core
```

`--from-kenosis <library-id>` is recorded as `from_kenosis` in `target.json`. The target's README and the exported README link to that library in the public Kenosis repository.

## Verification, Swap, and Export Workflow

```sh
# Run plain pytest inside the target package
TMPDIR=/dev/shm pytest -q targets/<name>

# Run full verification (pure audit + upstream/added JUnit XML tests + waivers + swap checks)
python3 -m dropin verify targets/<name> --write-vetting --write-status --json

# Test drop-in compatibility against a downstream suite
python3 -m dropin swap <orig>=targets/<name>/src/<pkg> -- pytest -q /path/to/downstream/tests

# Export a vetted target as an installable package (packages/<package>/ and INDEX.json)
python3 -m dropin export targets/<name> --out /dev/shm/dropin-packages
```

Name the target after upstream's package, because the exported package takes that name unless it replaces a standard library module. `upstream_version` becomes its version, with `+dropin` at the end if it has upstream's name. `license` is upstream's SPDX expression, such as `MIT` or `PSF-2.0`. Export never fills in either one, and it refuses a target without a `LICENSE` file. `requires_python` says which Python versions the package supports. It is `>=3.10` unless you set it in `target.json`, so run both test suites on any older version before you allow it.
