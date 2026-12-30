# dropin Targets

Each target represents an existing library or tool with a concrete behavioral oracle and test suite—sourced from a GitHub repo, a PyPI package, the Python standard library, or a `../kolmolib` output. Greenfield or creative projects without an executable oracle are out of scope here.

Each target lives in its own directory under `targets/<name>/`:

```text
targets/<name>/
  target.json   # schema "dropin-target/1" with source and optional kolmolib provenance
  README.md     # target overview, oracle/public-contract notes, and audit/swap commands
  src/          # candidate drop-in replacement source tree
  tests/        # public-contract pytest suite
```

## Creating a Target

Scaffold a new oracle-backed target with the CLI:

```sh
# Standalone GitHub / PyPI / stdlib target
python3 -m dropin target mylib --source https://github.com/example/mylib

# Stage 2 graduation or no-MDL control arm from ../kolmolib
python3 -m dropin target statistics_core \
    --source ../kolmolib/libraries/statistics_core/archive/gen1_compressed \
    --from-kolmolib statistics_core
```

When `--from-kolmolib <lib_id>` is supplied, `target.json` records both `from_kolmolib: "<lib_id>"` and a relative provenance backlink to `../kolmolib/libraries/<lib_id>/`.

## Vetting and Swap Workflow

```sh
# Audit the target source tree
python3 -m dropin audit targets/<name>/src --json

# Test drop-in compatibility against a downstream suite
python3 -m dropin swap <orig>=targets/<name>/src/<pkg> -- pytest -q /path/to/downstream/tests
```
