# Target: jmespath

A drop-in replacement for [`jmespath`](https://github.com/jmespath/jmespath.py) 1.1.0, the JSON query library that botocore and Ansible's `json_query` filter use. It is upstream's code with type annotations, without the one import that fails the `pure` audit, and with two open bugs fixed.

| Check | Result |
| --- | --- |
| Upstream's tests, unmodified | 991 passed, 1 skipped, the same as with the original |
| Waivers | none |
| Added tests | 14 passed |
| `pure` audit of `src/` | 0 findings (the original has 1) |
| botocore 1.44.23 swap checks | 3 of 3 passed |

The skipped test needs the `long` type from Python 2. Both test suites pass on Python 3.9 to 3.13.

## Source

The code, tests and license come from tag `1.1.0` of `jmespath/jmespath.py`, commit `6ff419a8b171d055a9bfc6904605bceb8b7a80ef`. The source distribution on PyPI has the same code but leaves out the compliance data that most of the tests read.

`LICENSE` is upstream's file, unchanged. Upstream has no NOTICE file.

`tests/upstream/tests/` is upstream's `tests/` directory, unchanged. To confirm that, compare its git tree id in the two repositories. Both commands should print `021cfe5d4e3f502babab9fd3a26c760c38217724`.

```sh
git rev-parse HEAD:targets/jmespath/tests/upstream/tests
gh api repos/jmespath/jmespath.py/git/trees/1.1.0 --jq '.tree[] | select(.path == "tests") | .sha'
```

## Changes from upstream

Three changes are to the logic.

1. `compat.get_methods` no longer uses `inspect`. It finds functions with `dir()`, `getattr()` and `types.FunctionType`, and yields the same ones in the same order. A `Functions` subclass therefore registers the same functions as before, including inherited and overridden ones.
2. Each search gets its own copy of a list or object literal. Upstream returns the list stored in the cached expression. If you append to the list that ``tags || `[]` `` gave you, every later search with that expression returns the longer list. This is [issue 318](https://github.com/jmespath/jmespath.py/issues/318). [Pull request 359](https://github.com/jmespath/jmespath.py/pull/359) proposes a deep copy each time a literal is evaluated. Here the copy is made once per search. It also avoids recursion, because a literal can be nested deeper than Python's recursion limit. A `TreeInterpreter` holds on to the copies it made, so if you create one yourself and use it for many expressions, it keeps all of their list and object literals.
3. A search no longer leaves a reference cycle behind. Upstream's interpreter refers to itself, so it stays in memory, along with any custom functions, until the garbage collector runs. This is [issue 291](https://github.com/jmespath/jmespath.py/issues/291).

The other changes don't affect results.

- The code has type annotations and a `py.typed` marker, and passes mypy's strict mode. There is a new `TypedDict` for each of the dicts that callers can see: parse tree nodes, tokens, function signatures and function table entries.
- Imports are relative, so the package can't pick up modules from another installed `jmespath`.
- The modules and a few public names have docstrings. `__all__` lists the names that `import *` already gave.
- Two unused variables are gone. Two functions that could end without a `return` now say what they return, and two methods no longer reuse one name for values of different types. `TreeInterpreter` reads its settings straight from the `options` argument, which is the object it kept a reference to anyway.

Two things are missing. `jmespath.compat` no longer has the names `inspect` and `sys`, and upstream's `jp.py` command is not included.

## Audit

`dropin audit` fails the original on one finding: `compat.py` imports `inspect`, which the `pure` profile bans as a reflection module. If you also allow only this target's imports and `jmespath` itself, there are two more: `inspect` as an import that isn't allowed, and `sys`, which that file imports and never uses. This copy has no findings, and `vetting.json` is its receipt.

Claude also read both copies from start to end. Neither one opens files, uses the network, starts processes or builds code to run. The only methods they pick by name are their own `visit_`, `_token_` and `_func_` methods.

The audit says nothing about the expressions you run. A short expression can use a great deal of memory, here and in the original. For example, `` `[1]` `` followed by twenty copies of ` | [@, @][]` is 225 characters long and returns a list of 1,048,576 items. Set limits before you run expressions from people you don't trust.

## Swap checks

`swap_checks/botocore_checks.py` runs botocore's own code on canned responses from botocore's `Stubber`. An audit hook stops any attempt to connect, and the checks also pass in a sandbox with no network interface.

- `paginator` pages through S3 `list_objects_v2` and `list_objects`. botocore evaluates `IsTruncated`, `Contents`, `NextContinuationToken` and `NextMarker || Contents[-1].Key`, and the check adds a filter of its own.
- `waiter` waits for EC2 `instance_running` and ECS `services_stable`. botocore evaluates `Reservations[].Instances[].State.Name` and ``length(services[?!(length(deployments) == `1` && runningCount == desiredCount)]) == `0` ``.
- `endpoint` sends DynamoDB `batch_get_item` and `transact_write_items` requests that name a table by its ARN. botocore finds the ARN with `keys(RequestItems)` and `TransactItems[*].[ConditionCheck.TableName, Put.TableName, Delete.TableName, Update.TableName][]`, and takes the account number in the host name from it.

All three fail when every search returns `None`, so they do depend on the swapped copy. The endpoint check uses DynamoDB because botocore's endpoint code calls `jmespath` for only five operations, all in DynamoDB. The older `EndpointResolver` class never calls `jmespath`, although its module imports it, so a check on that class would pass even with a broken copy.

The checks need `uv`, with botocore 1.44.23 in its cache. Otherwise `dropin verify` fails all three. It prints `No such file or directory: 'uv'` if `uv` is missing, or `Packages were unavailable because the network was disabled` if the cache is. To fill the cache, run this once with a network connection:

```sh
uv run --no-project --with botocore==1.44.23 python3 -c pass
```

You can also leave the checks out with `dropin verify --skip-swap`.

## Tests

`tests/conftest.py` makes every test load the copy in `src/`, even if another `jmespath` is already loaded. If searches are made to return `None`, 703 of upstream's tests and 13 of the added ones fail.

Each test in `tests/added/` names the bug it catches. Two of them cover the bugs fixed above, so they fail on the original.

`test_matches_original.py` runs 3,000 random searches from a fixed seed through this copy and the original, and compares the parse trees, results and errors. It looks for the original in the current Python environment, then in `uv`'s cache, and checks its SHA-256. If it finds neither, pytest skips the test, and `pytest -rs` shows why.

## Speed

Compiling takes the same time as before, and so do most searches. Copying list and object literals takes longer the bigger they are. That adds a few percent for a small one, but a search that finds the first value in a literal list of 1,000 takes four times as long.

| | Original | This copy | Ratio |
| --- | ---: | ---: | ---: |
| Compile `foo.bar` | 4.69 µs | 4.79 µs | 1.02 |
| Compile the ECS expression above | 31.63 µs | 31.95 µs | 1.01 |
| Search `foo.bar` | 2.01 µs | 1.75 µs | 0.87 |
| Search ``items[?type=='a'].id``, 50 items | 74.86 µs | 75.28 µs | 1.01 |
| Search ``items[?contains(`["a","b","c"]`, type)].id``, 50 items | 115.21 µs | 122.07 µs | 1.06 |
| Search ``tags \|\| `[]` `` | 2.49 µs | 2.52 µs | 1.01 |
| Find the first value in a literal list of 1,000 | 3.69 µs | 15.55 µs | 4.22 |
| `import jmespath` | 17.34 ms | 11.68 ms | 0.67 |

`benchmark.py` measures these. They are the best CPU times of 25 rounds on Python 3.13. Import is faster because `inspect` is no longer loaded, so a program that uses `inspect` anyway won't see that gain.

## Commands

From the root of the `dropin` repository:

```sh
TMPDIR=/dev/shm python3 -m dropin verify targets/jmespath
TMPDIR=/dev/shm python3 -m pytest -q -rs targets/jmespath
uv run --no-project --with jmespath==1.1.0 python3 targets/jmespath/benchmark.py
```

## Related packages

- [`jmespath-community`](https://pypi.org/project/jmespath-community/) is a fork that extends the query language, with 41 functions instead of 26. It uses the same import name. Version 1.1.3 has no type annotations. It still imports `inspect`, and it still returns the list stored in the cached expression.
- [`types-jmespath`](https://pypi.org/project/types-jmespath/) gives type checkers the types of the original without changing it. Compared with these stubs, mypy's `stubtest` finds nothing missing from this copy and no signature that differs.

## Credits

James Saryerwinnie wrote `jmespath` with other contributors. It is copyright Amazon.com, Inc. or its affiliates, under the MIT License. bwright1558 reported issue 318, frankiethekneeman wrote pull request 359, and mrry reported issue 291.

Claude (Opus 5.6) made this copy. Alexander Richard Towell maintains it.
