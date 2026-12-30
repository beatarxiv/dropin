# Pilot Report: `mdurl` (0.1.2) Drop-In Replacement

**Recommendation:** **Upstream patch or scoped drop-in replacement.** Full 100% API parity with `mdurl==0.1.2` across 4 real downstream PyPI packages, zero `urllib` network import (passes `dropin-policy/2` audit with 0 findings vs. upstream's 1 finding), **1.41x–4.19x faster** on fresh URL workloads, and **eliminates an unbounded global `defaultdict(bool)` memory leak** (882,884 B retained -> 0 B retained on 5,000 distinct custom schemes).

## Provenance & Vetting

| Field | Value |
| --- | --- |
| Target | `mdurl` (`https://github.com/executablebooks/mdurl/tree/0.1.2`, MIT License) |
| Pinned upstream oracle | `mdurl==0.1.2` (CPython 3.13.15) |
| Scope | Full package (`__all__`: `URL`, `parse`, `format`, `encode`, `decode`, `*_CHARS`) |
| Waivers | `0` (`waivers.json` is empty) |
| Candidate `tree_sha256` | `cc4dc6f07dea7b159a6baeec3f2079e054f60ca9ad470b8a1517d7006c98878a` |
| Static audit (`dropin-policy/2`) | **Upstream:** FAIL (1 finding: `[network] urllib.parse` in `_encode.py`) · **Drop-in:** PASS (**0 findings**, strict allowlist `__future__,collections,functools,re,string,typing`) |
| Vetting receipt | [`vetting.json`](vetting.json) (`dropin-vetting/1`) |

## Key Engineering Changes

1. **Zero `urllib` dependency (`_encode.py`)**: Replaced `urllib.parse.quote` with pure-Python UTF-8 byte percent-encoding over precomputed `_HEX_BYTES`, plus C-speed `str.translate` and compiled regex fast paths.
2. **Eliminated unbounded global memory leaks (`_parse.py`, `_encode.py`, `_decode.py`)**:
   - Upstream `_parse.py` checks `HOSTLESS_PROTOCOL[proto]` and `SLASHED_PROTOCOL[lower_proto]` on module-global `defaultdict(bool)` dicts, permanently inserting every unseen custom scheme into global memory. Replaced with immutable `frozenset`s.
   - Upstream `_encode.py` and `_decode.py` use unbounded global `dict` caches for `exclude` strings. Replaced with bounded `@functools.lru_cache(maxsize=64)`.
3. **Fast-path decoding & parsing (`_decode.py`, `_parse.py`, `_format.py`)**:
   - Precompiled regexes (`_PERCENT_RUN_RE`, `_NON_HOST_PATTERN`, `_HOST_ENDING_PATTERN`, `_VALID_HOSTNAME_PATTERN`), single-pass C-speed valid UTF-8 decoding with exact upstream invalid-byte fallback, no per-call `MutableURL` allocation, and `"".join()` formatting.

## Test Results

| Suite | Tests | Upstream `mdurl==0.1.2` | Drop-in (`dropin swap`) |
| --- | ---: | --- | --- |
| `upstream_tests/test_mdurl_contract.py` | 66 | 66 passed | 66 passed (`verdict: exercised`) |
| `added_tests/test_mdurl_hardening.py` | 16 | 16 passed | 16 passed (`verdict: exercised`) |
| Seeded faults vs. `added_tests/` | 3 | — | 3/3 caught (`xss_angle_bracket`, `overlong_utf8`, `authority_at_boundary`) |

## Downstream `dropin swap` Consumer Matrix

All four real installed PyPI consumers ran via `dropin swap mdurl=targets/mdurl/src/mdurl` and matched upstream output byte-for-byte with verified `mdurl/__init__.py` SHA-256 (`consumer_results.json`):

| Consumer | Installed Version | Verdict | `hook_loaded` | Exercised | Upstream Parity |
| --- | --- | --- | --- | --- | --- |
| `markdown-it-py` | `4.2.0` | `exercised` | `true` | `["mdurl"]` | Exact match |
| `mdit-py-plugins` | `0.6.1` | `exercised` | `true` | `["mdurl"]` | Exact match |
| `rich` (`rich.markdown.Markdown`) | `15.0.0` | `exercised` | `true` | `["mdurl"]` | Exact match |
| `textual` (`textual.widgets.Markdown`) | `8.2.8` | `exercised` | `true` | `["mdurl"]` | Exact match |

### Negative Controls (`controls_valid: true`)

| Control | Expected | Observed |
| --- | --- | --- |
| Deliberately broken `mdurl` -> `markdown-it-py` | RED (`failed`, `exercised`) | `passed=false`, `verdict=failed`, `hook_loaded=true`, `exercised=["mdurl"]` |
| Deliberately broken `mdurl` -> `rich` | RED (`failed`, `exercised`) | `passed=false`, `verdict=failed`, `hook_loaded=true`, `exercised=["mdurl"]` |
| Isolated Python (`python3 -I`) -> `markdown-it-py` | Never false pass (`unexercised`) | `passed=false`, `verdict=unexercised`, `hook_loaded=false`, `unexercised=["mdurl"]` |

## Fresh-Input Performance & `tracemalloc` Memory

Measured across 5 paired fresh subprocesses per workload (alternating arm order, un-instrumented wall-clock timing, separate `tracemalloc` pass on fresh inputs; full JSON in [`consumer_results.json`](consumer_results.json)):

| Workload | Items | Upstream (ms) | Drop-in (ms) | Speedup | Peak Memory (Up -> Drop-in) | Retained Memory (Up -> Drop-in) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `encode_mixed_unicode_escaped` | 4,000 | 46.15 | 13.40 | **3.44x** | 592,424 B -> 593,799 B | 0 B -> 0 B |
| `encode_pure_ascii` | 4,000 | 40.91 | 9.75 | **4.19x** | 564,267 B -> 565,233 B | 0 B -> 0 B |
| `decode_percent_utf8` | 4,000 | 20.57 | 14.39 | **1.43x** | 522,047 B -> 511,727 B | 0 B -> 0 B |
| `parse_and_format` | 4,000 | 23.48 | 16.64 | **1.41x** | 510,174 B -> 510,509 B | 0 B -> 0 B |
| `parse_fresh_schemes_memory` | 5,000 | 25.64 | 13.37 | **1.92x** | **885,409 B -> 2,634 B** | **882,884 B -> 0 B** |

## Reproduce

```sh
python3 -m dropin audit targets/mdurl/src --allow-imports __future__,collections,functools,re,string,typing --json
TMPDIR=/dev/shm python3 -m dropin swap mdurl=targets/mdurl/src/mdurl -- \
    python3 -m pytest -q targets/mdurl/upstream_tests targets/mdurl/added_tests
TMPDIR=/dev/shm python3 targets/mdurl/consumer_report.py
```
