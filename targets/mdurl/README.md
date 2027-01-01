# Target: mdurl

A drop-in replacement for [`mdurl`](https://github.com/executablebooks/mdurl) 0.1.2, the library that markdown-it-py uses to parse, encode and decode the URLs of links. It gives the same results, without the one import that fails the `pure` audit, and most calls take less time.

| Check | Result |
| --- | --- |
| Upstream's tests, unmodified | 188 passed, the same as with the original |
| Waivers | none |
| Added tests | 32 passed |
| `pure` audit of `src/` | 0 findings (the original has 1) |
| Swap checks with markdown-it-py, mdit-py-plugins, rich and textual | 4 of 4 passed |

Both test suites pass on Python 3.9 to 3.14.

## Source

The tests, the license and the code that this copy started from come from tag `0.1.2` of `executablebooks/mdurl`, commit `596bf1c8752de45fa576a52c315d6d8cc5bb1a4e`. The package on PyPI has the same code.

`LICENSE` is upstream's file, unchanged. It includes the notice for the URL parser, which comes from Node.js. `_parse.py` starts with that notice too, as it does upstream.

`tests/upstream/tests/` is upstream's `tests/` directory, unchanged. To confirm that, compare its git tree id in the two repositories. Both commands should print `ab95e398c3f66baf628957029a8b619aa68c4567`.

```sh
git rev-parse HEAD:targets/mdurl/tests/upstream/tests
gh api repos/executablebooks/mdurl/git/trees/0.1.2 --jq '.tree[] | select(.path == "tests") | .sha'
```

## Changes from upstream

The parser, the encoder and the decoder are written differently, and `format` is upstream's code. Two changes affect more than speed.

1. A table of characters is stored only once it is complete. Upstream stores it first and then fills it in, so another thread can use an unfinished one and get a wrong result or an `IndexError`. This is [issue 27](https://github.com/executablebooks/mdurl/issues/27).
2. Upstream's parser adds entries to two module-level dictionaries for each new protocol that it sees, about 160 bytes in all, and this copy uses fixed sets instead.

`encode` no longer uses `urllib.parse.quote`. The package has docstrings, its imports are relative, and it passes mypy's strict mode.

These differences remain:

- `encode` raises `TypeError` for a list of characters and for empty `bytes`. Upstream accepts both, although its type annotations ask for a `str`.
- `encode` always returns a plain `str`. For a subclass that overrides `+`, such as `markupsafe.Markup`, upstream can return that subclass, with more characters escaped.
- The wording of some `TypeError` messages is different.
- The private names in the modules are different.
- It needs Python 3.9. Upstream's 0.1.2 also runs on 3.7 and 3.8.

These open upstream issues also apply to this copy, because it follows 0.1.2:

- If `exclude` has a character outside ASCII, the first call raises `IndexError`. Later calls with the same `exclude` ignore that character and all that follow it ([issue 26](https://github.com/executablebooks/mdurl/issues/26), [pull request 30](https://github.com/executablebooks/mdurl/pull/30)).
- `format(parse("urn:ietf:rfc:3986"))` returns `urn:ietf:3986:rfc` ([issue 31](https://github.com/executablebooks/mdurl/issues/31)).
- `parse` strips some characters that the JavaScript version keeps, such as U+0085 ([pull request 25](https://github.com/executablebooks/mdurl/pull/25)).

## Audit

`dropin audit` fails the original on one finding: `_encode.py` imports `urllib.parse`, and the `pure` profile bans all of `urllib` as network code. The original uses only `quote` from it, which does not touch the network. This copy has no findings, and it imports only `re`, `string` and `typing`. `vetting.json` is its receipt.

Claude also read both copies from start to end. Neither one opens files, uses the network, starts processes or runs code that it builds. No person has reviewed this copy yet.

`parse` does not check whether a URL is safe. It accepts every string, and `encode` leaves `javascript:` links as they are.

## Swap checks

Each check in `target.json` gives a link to another package and compares the exact output. Between them, the links have a host name with an umlaut, spaces, quotes, and escapes that are valid, invalid or reserved.

| Package | What is checked | Uses |
| --- | --- | --- |
| markdown-it-py 4.2.0 | `href` and text of a link | `parse`, `format`, `encode`, `decode` |
| mdit-py-plugins 0.6.1 | `href` and text of a bare `www.` address, found by `gfm_autolink` | the same four |
| rich 15.0.0 | Target of a terminal hyperlink | `parse`, `format`, `encode` |
| textual 8.2.8 | Click action in the `Markdown` widget | `parse`, `format`, `encode` |

Only markdown-it-py calls `mdurl` itself. The other three reach it through markdown-it-py.

To see whether the checks depend on the swapped copy, it was broken in five ways. All four checks fail if `encode` returns its argument, if `parse` finds no host, or if `format` drops the query. The first two also fail if `decode` returns its argument, or if `encode` escapes the escapes that are already there.

The checks need the four packages in the Python environment that runs `dropin verify`. `pip install textual==8.2.8` also installs the other three, but not always in the versions above. You can leave the checks out with `dropin verify --skip-swap`.

## Tests

Upstream's tests need nothing but pytest. Two of the files import `tests.fixtures.url`, so the directory has to keep the name `tests`. `tests/conftest.py` makes every test load the copy in `src/`, even if another `mdurl` is already loaded. If every function returns an empty result, all 188 of upstream's tests fail.

Each test in `tests/added/` names the bug it catches. Two of them cover the two changes above, so they fail on the original. Some cases come from `decode.js`, a test file that upstream has not ported to Python yet.

`test_matches_original.py` makes 40,000 random calls from a fixed seed to this copy and the original, and compares the results and errors. It needs the original in the same Python environment, and checks its SHA-256. Without it, pytest skips the test, and `pytest -rs` shows why.

To see whether the tests notice mistakes, 54 faults were put into the code one at a time. Upstream's tests noticed 26 and the added tests 53. The last fault changes no result. In a first run the added tests missed seven, so they were extended.

While this copy was made, it was also compared with the original on 1.2 million other random calls and 1.9 million systematic ones. The systematic ones covered every Unicode character, every pair of escaped bytes, and every string of up to five characters from a set of twelve. The results, their types and the errors were the same.

## Speed

| | Original | This copy | Ratio |
| --- | ---: | ---: | ---: |
| Encode a URL that needs no escapes | 8.17 µs | 0.92 µs | 0.11 |
| Encode spaces and a stray `%` | 6.82 µs | 1.53 µs | 0.22 |
| Encode one `é` | 5.70 µs | 2.06 µs | 0.36 |
| Encode six Japanese characters | 10.35 µs | 2.12 µs | 0.20 |
| Encode with a new `exclude` each time | 32.89 µs | 27.49 µs | 0.84 |
| Decode a URL without escapes | 2.34 µs | 0.42 µs | 0.18 |
| Decode two `%20` | 2.84 µs | 1.55 µs | 0.55 |
| Decode six Japanese characters | 7.70 µs | 2.35 µs | 0.31 |
| Parse a URL with all parts | 5.37 µs | 3.01 µs | 0.56 |
| Parse a path | 1.44 µs | 0.85 µs | 0.59 |
| Parse a URL with a Japanese host | 5.57 µs | 3.61 µs | 0.65 |
| Format a URL with all parts | 0.63 µs | 0.62 µs | 0.99 |
| Parse, format and encode a link, as markdown-it-py does | 14.33 µs | 4.79 µs | 0.33 |
| `import mdurl` | 13.47 ms | 12.00 ms | 0.89 |
| `import mdurl`, with `urllib.parse` already loaded | 5.92 ms | 6.90 ms | 1.17 |

`benchmark.py` measures these. They are the best CPU times of 25 rounds on Python 3.13. The import is faster only if nothing else loads `urllib.parse`. markdown-it-py does load it, and then this copy takes about a millisecond longer.

## Commands

From the root of the `dropin` repository:

```sh
TMPDIR=/dev/shm python3 -m dropin verify targets/mdurl
TMPDIR=/dev/shm python3 -m pytest -q -rs targets/mdurl
uv run --no-project --with mdurl==0.1.2 python3 targets/mdurl/benchmark.py
```

## Credits

Taneli Hukkinen wrote `mdurl` as a port of the JavaScript [`mdurl`](https://github.com/markdown-it/mdurl) by Vitaly Puzrin and Alex Kocharin. Its parser comes from Node.js, copyright Joyent, Inc. and other Node contributors. All of it is under the MIT License. achojar-seasand reported issue 27, visionik issue 26 and Boulea7 issue 31. likitha011 wrote pull request 30 and emincan2000 pull request 25.

Claude (Opus 5.6) made this copy. Alexander Richard Towell maintains it.
