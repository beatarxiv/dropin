# Target: mdurl

Clean, stdlib-only, zero-`urllib` drop-in replacement for PyPI [`mdurl==0.1.2`](https://github.com/executablebooks/mdurl/tree/0.1.2) (MIT License).

## Provenance

- Source: `https://github.com/executablebooks/mdurl/tree/0.1.2`
- Status: `active` (`target.json`)
- Vetting receipt: [`vetting.json`](vetting.json) (`dropin-vetting/1`, `policy_version: dropin-policy/3`, 0 findings)
- Pilot report & benchmark evidence: [`REPORT.md`](REPORT.md), [`consumer_results.json`](consumer_results.json)

## Layout

- `src/mdurl/`: stdlib-only drop-in package (`__init__.py`, `_url.py`, `_encode.py`, `_decode.py`, `_format.py`, `_parse.py`, `py.typed`)
- `upstream_tests/`: frozen ground-truth behavioral contract suite for `mdurl==0.1.2` (66 tests)
- `added_tests/`: public-contract security, idempotency, round-trip, and edge-case tests (16 tests; 3/3 seeded faults caught)
- `waivers.json`: `[]` (zero waivers required)
- `LICENSE`: upstream's license text from tag `0.1.2`, copied verbatim (includes the Joyent notice for `parse`)
- `consumer_report.py`: reproduces the 4-consumer `dropin swap` matrix (`markdown-it-py`, `mdit-py-plugins`, `rich`, `textual`), negative controls, seeded-fault checks, and fresh-process speed/`tracemalloc` benchmarks

## Workflow

```sh
python3 -m dropin audit targets/mdurl/src --allow-imports __future__,collections,functools,re,string,typing --json
TMPDIR=/dev/shm python3 -m dropin swap mdurl=targets/mdurl/src/mdurl -- \
    python3 -m pytest -q targets/mdurl/upstream_tests targets/mdurl/added_tests
TMPDIR=/dev/shm python3 targets/mdurl/consumer_report.py
python3 -m dropin export targets/mdurl --out /dev/shm/dropin-packages
```
