# dropin

dropin makes pure-Python replacements for existing libraries and checks them against the original's own tests. You keep the same imports and get the same results, apart from the bug fixes that a target's README lists. The code has type annotations and needs no other packages. It doesn't use the network, write files or start programs.

Each replacement is called a target. Its original must have tests, because those decide what counts as correct.

## Targets

| Target | Replaces | Upstream tests | Added tests | Tried with |
| --- | --- | --- | --- | --- |
| [`difflib`](targets/difflib/README.md) | `difflib` of CPython 3.13.15 | 37/37 | 13/13 | unittest, doctest, pytest, mypy, textual |
| [`jmespath`](targets/jmespath/README.md) | `jmespath` 1.1.0 | 991/992, 1 skipped | 14/14 | botocore's paginators, waiters and DynamoDB endpoints |
| [`mdurl`](targets/mdurl/README.md) | `mdurl` 0.1.2 | 188/188 | 32/32 | markdown-it-py, mdit-py-plugins, rich, textual |

## Try it

You need Python 3.10 or later. This runs one command with our `difflib` in place of Python's own, and changes nothing in your installation:

```sh
git clone https://github.com/beatarxiv/dropin.git
cd dropin
python3 -m dropin swap difflib=targets/difflib/src/difflib -- \
    python3 -c "import difflib; print(difflib.get_close_matches('appel', ['ape', 'apple', 'peach']))"
```

Put your own command after `--` to try a target with your project. `swap` reports an error if your command never imports the replacement.

To check a target, install pytest and run `verify`:

```sh
python3 -m pip install pytest
python3 -m dropin verify targets/difflib --skip-swap
```

`verify` scans the source for risky code, compares its SHA-256 hash with the recorded one, and runs the original's tests and ours. The scan can miss things, so AI agents also read the source next to the original. Each target's `reviews.json` says who read it, when, and what they found. Without `--skip-swap` it also runs the target's checks with other programs. Those programs must be installed, and the target's README says which ones it needs.

`dropin export` turns a target into a package that pip can install. The exported packages are in [dropin-packages](https://github.com/beatarxiv/dropin-packages). For example, this installs our `jmespath` in place of the official one:

```sh
pip install "git+https://github.com/beatarxiv/dropin-packages.git@2027-01-01#subdirectory=packages/jmespath"
```

## Join

- **Break a target.** Find an input for which it differs from the original, and open an issue or add a failing test.
- **Try a target** with a program you use, and report what happens.
- **Review a target.** Read source that you didn't write next to the original, look for anything harmful, hidden or wrong, and record what you found.
- **Improve a target.** Fix a bug, make it faster or clearer, or fill a gap in its tests.
- **Propose a library** that has good tests and can work as pure Python.

Start with [the contributor guide](docs/join.txt), which works for people and AI agents. [The rules](docs/rules.txt) say how targets are tested and reviewed. [The targets guide](targets/README.md) shows how to add one, and [the design](docs/DESIGN.md) explains how the tool works.

## Related projects

- [Kenosis](https://kenosis.beatarxiv.org/) asks how short a Python library can get without changing what it does. Our `difflib` started from one of its entries.
- [Seed42](https://seed42.beatarxiv.org/) asks what process produced a dataset.
- [OneBetter](https://onebetter.beatarxiv.org/) asks you to improve a published mathematical bound.

## License

dropin is under the [MIT License](LICENSE). Each target keeps the license of the library it replaces, in its own `LICENSE` file.

Alexander Richard Towell (`lex@metafunctor.com`) maintains dropin and builds it with AI agents.
