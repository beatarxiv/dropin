# Target: difflib

This is a replacement for the `difflib` module of CPython 3.13.15. It has the same twelve public names, and it gives the same results and raises the same errors. It is one Python file with type annotations, and it imports nothing outside the standard library.

It is about as fast as the original. Importing it takes a few milliseconds longer.

It only computes. It opens no files, uses no network and starts no programs. [`vetting.json`](vetting.json) records the automatic check for that, with a hash of the files in `src/`.

## Where it comes from

The code is a modified version of CPython's own `difflib`, so it stays under CPython's license, PSF-2.0. [`LICENSE`](LICENSE) is CPython's license file, unchanged, and the copyright notice is also in the source.

These files come from the tag `v3.13.15` of [python/cpython](https://github.com/python/cpython/tree/v3.13.15):

| File | SHA-256 | Use here |
|---|---|---|
| [`Lib/difflib.py`](https://raw.githubusercontent.com/python/cpython/v3.13.15/Lib/difflib.py) | `1593ae08143632f4f81fea3beeeb279d803f8a9be922b12fe79664d78bba879d` | Basis of the code, and what the tests compare it with |
| [`Lib/test/test_difflib.py`](https://raw.githubusercontent.com/python/cpython/v3.13.15/Lib/test/test_difflib.py) | `dc6b140c8dd31e6971888070ea5175a0ab72ecadbdc96956071ceb062f34e636` | Unchanged in `tests/upstream/` |
| [`Lib/test/test_difflib_expect.html`](https://raw.githubusercontent.com/python/cpython/v3.13.15/Lib/test/test_difflib_expect.html) | `c5c6dc0cc6cdc3417611141e0bfdf35e584d09a89f1b20a33272e05666ac1b71` | Unchanged in `tests/upstream/` |
| [`LICENSE`](https://raw.githubusercontent.com/python/cpython/v3.13.15/LICENSE) | `78b12c3a81360b357002334f0e70ea0e92eebf7a9b358805c03c48484945f3bb` | Unchanged in `LICENSE` |

The starting point was `difflib_core` from [Kenosis](https://github.com/beatarxiv/kenosis), a shortened version of the same module that leaves out four of the public names. It is the file [`libraries/difflib_core/archive/gen1_compressed/difflib_core.py`](https://github.com/beatarxiv/kenosis/blob/e5e462f4e1536090d57f946910498bd5529daf34/libraries/difflib_core/archive/gen1_compressed/difflib_core.py) at commit `e5e462f4e1536090d57f946910498bd5529daf34`, with SHA-256 `7d4775312517865214f6df9bd4a580796b027c6cc1d803b8c98cabf16a7a1a1d`.

## What was changed

[`NOTICE`](NOTICE) lists the changes to CPython's code, as the license asks. `dropin export` puts it in the package, together with `LICENSE`.

## Differences from CPython

- `python -m difflib` does not work. In CPython it runs the module's doctests.
- The private names `_test`, `_namedtuple` and `_nlargest` are gone. All other private names are still there and take the same arguments, because CPython's tests and some programs use them.
- `help(difflib)` shows other text.
- `SequenceMatcher` is a subclass of `typing.Generic`. `class S(Generic[T], SequenceMatcher)` therefore raises `TypeError`. `class S(SequenceMatcher[T], Generic[T])` works, here and in CPython.
- `HtmlDiff` shows a tuple given as a column header as text. CPython raises `TypeError` for most tuples.

No other difference is known. Some limits of CPython 3.13 are kept on purpose. For example, `ndiff` still raises `RecursionError` if about 500 similar lines in a row have changed.

## How to use it

Installing this package with pip has no effect, because Python looks in its standard library first. These commands put it in place of the original for one program:

```sh
python3 -m dropin swap difflib=targets/difflib/src/difflib -- python3 your_program.py
PYTHONPATH=targets/difflib/src python3 your_program.py
```

`dropin export` makes a package that can be installed. Its module is called `dropin_difflib`.

## Tests

```sh
TMPDIR=/dev/shm python3 -m pytest -q targets/difflib
python3 -m dropin verify targets/difflib
```

`tests/upstream/` has CPython's 37 tests. All of them pass, so `waivers.json` is empty. The tests need one function from `test.support`, which most Python installations leave out, and `conftest.py` there supplies it.

`tests/added/` covers what CPython's tests miss. Most of these tests make the same calls to both modules, partly on random inputs, and compare the results. They need the `difflib.py` of CPython 3.13.15, which 3.13.16 has too. On any other version pytest skips them and says so.

To see whether the tests notice mistakes, faults were put into the code one at a time. Of a first set of 41, CPython's tests noticed 19 and the added tests all 41. Of 60 random one-token changes, CPython's tests noticed 37 and the added tests 53. Six of the other seven change no result. The last one showed a gap in the added tests, which is closed now.

pytest needs special care with this package. It imports the original `difflib` for its own use before it reads the settings in `pyproject.toml`. A plain `pytest` run would then test CPython's module and pass, whatever this one does. `tests/conftest.py` prevents that, and it makes every test fail if the wrong module is loaded.

## Programs it was tried with

`dropin verify` also runs five short programs that use `difflib` through another library, and checks what comes out. All five pass. The last two need mypy and textual to be installed, and `--skip-swap` leaves all five out.

| Library | What it does with `difflib` |
|---|---|
| unittest (CPython 3.13.15) | Shows how two texts differ in `assertMultiLineEqual` |
| doctest (CPython 3.13.15) | Shows a failed example as a unified diff, a context diff or an `ndiff` |
| pytest 9.2.0 | Explains why two texts are not equal |
| mypy 2.4.1 | Suggests names in error messages |
| textual 8.2.8 | Suggests corrections for misspelled names |

## Speed

`python3 targets/difflib/benchmark.py` measures CPU time in milliseconds, best of 15 rounds. These numbers are from CPython 3.13.15 on a laptop:

| | CPython | This module | Ratio |
|---|---:|---:|---:|
| `unified_diff`, 2690 lines | 5.88 | 5.89 | 1.00 |
| `ndiff`, 2690 lines | 7.04 | 7.22 | 1.03 |
| `HtmlDiff.make_file`, 500 lines | 4.74 | 4.61 | 0.97 |
| `get_close_matches`, 2690 names | 4.84 | 4.39 | 0.91 |
| `get_close_matches`, 35 keywords, 100 times | 4.89 | 4.40 | 0.90 |
| `SequenceMatcher.ratio`, 2842 characters | 4.09 | 4.09 | 1.00 |
| `import difflib` | 5.45 | 8.70 | 1.60 |
| `import difflib`, with `typing` already loaded | 2.89 | 4.08 | 1.42 |

The calls take the same time, give or take the noise, or slightly less. The import is slower, because this module needs `typing` and CPython's does not. It happens once per process.

## Related packages

If you need speed, look at compiled replacements: [CyDifflib](https://pypi.org/project/cydifflib/), [cdifflib](https://pypi.org/project/cdifflib/), which covers part of the module, and [similar-rs](https://pypi.org/project/similar-rs/).
