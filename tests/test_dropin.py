"""Public-contract tests for dropin vetting, transparent swapping, targets, verify, export, consumers, and CLI."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from dropin import (
    HARMLESSNESS_PROFILE_PURE,
    STATUS_SCHEMA,
    SWAP_UNEXERCISED_EXIT_CODE,
    TARGET_SCHEMA,
    VETTING_POLICY_VERSION,
    VETTING_SCHEMA,
    WAIVERS_SCHEMA,
    ExportError,
    ExportFailureReason,
    HazardCategory,
    SwapVerdict,
    TargetStatus,
    activate_target,
    audit_harmlessness,
    compute_tree_sha256,
    export_target,
    run_difflib_consumer_suite,
    run_with_swap,
    scaffold_target,
    verify_doctest_udiff,
    verify_target,
)
from dropin.swap import SWAP_STAGE_PREFIX


def test_compute_tree_sha256_deterministic_and_sensitive(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    mod = pkg / "core.py"
    mod.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")

    digest_1 = compute_tree_sha256(pkg)
    digest_2 = compute_tree_sha256(pkg)
    assert digest_1 == digest_2
    assert len(digest_1) == 64

    # Ignored bytecode caches inside __pycache__ must not perturb the tree digest.
    pycache = pkg / "__pycache__"
    pycache.mkdir()
    (pycache / "core.cpython-312.pyc").write_bytes(b"cached-bytecode")
    assert compute_tree_sha256(pkg) == digest_1

    # `pip install -e .` writes metadata at the root of src/. The same name deeper down is content.
    (pkg / "demo.egg-info").mkdir()
    (pkg / "demo.egg-info" / "PKG-INFO").write_text("Name: demo\n", encoding="utf-8")
    assert compute_tree_sha256(pkg) == digest_1
    nested = pkg / "sub" / "demo.egg-info"
    nested.mkdir(parents=True)
    (nested / "hidden.py").write_text("X = 1\n", encoding="utf-8")
    assert compute_tree_sha256(pkg) != digest_1
    shutil.rmtree(nested.parent)

    # A 1-byte source change must change the digest.
    mod.write_text("def add(a: int, b: int) -> int:\n    return a + b \n", encoding="utf-8")
    digest_edited = compute_tree_sha256(pkg)
    assert digest_edited != digest_1

    # Adding a sibling file must change the digest.
    (pkg / "extra.py").write_text("X = 1\n", encoding="utf-8")
    assert compute_tree_sha256(pkg) != digest_edited


def test_audit_harmlessness_passes_clean_pure_python_and_emits_receipt(tmp_path: Path) -> None:
    pkg = tmp_path / "clean_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .math_ops import mean\n", encoding="utf-8")
    (pkg / "math_ops.py").write_text(
        "from dataclasses import dataclass\n"
        "import math\n\n"
        "@dataclass(frozen=True)\n"
        "class Summary:\n"
        "    value: float\n\n"
        "def mean(xs: list[float]) -> float:\n"
        "    return math.fsum(xs) / len(xs)\n\n"
        "def read_only_helper(path: str, obj: object, field: str) -> str:\n"
        "    label = getattr(obj, 'label', 'default')\n"
        "    dynamic = getattr(obj, field, '')\n"
        "    snap = vars(obj)\n"
        "    with open(path, 'r', encoding='utf-8') as fh:\n"
        "        return fh.read().replace('a', 'b') + str(label) + str(dynamic) + str(len(snap))\n",
        encoding="utf-8",
    )

    report = audit_harmlessness(pkg, allowed_imports={"dataclasses", "math"})
    assert report.passed is True
    assert report.findings == ()
    assert report.files_scanned == ("__init__.py", "math_ops.py")
    assert report.policy_version == VETTING_POLICY_VERSION
    assert report.harmlessness_profile == HARMLESSNESS_PROFILE_PURE

    receipt = report.to_receipt(auditor="test-auditor", notes="clean pure python")
    assert receipt.schema == VETTING_SCHEMA
    assert receipt.policy_version == VETTING_POLICY_VERSION
    assert receipt.harmlessness_profile == HARMLESSNESS_PROFILE_PURE
    assert receipt.passed is True
    assert receipt.tree_sha256 == compute_tree_sha256(pkg)
    parsed = json.loads(receipt.to_json())
    assert parsed["schema"] == "dropin-vetting/1"
    assert parsed["policy_version"] == VETTING_POLICY_VERSION
    assert parsed["harmlessness_profile"] == "pure"
    assert parsed["tree_sha256"] == report.tree_sha256
    assert parsed["finding_count"] == 0


@pytest.mark.parametrize(
    ("code", "expected_category"),
    [
        ("import subprocess\nsubprocess.run(['true'])\n", HazardCategory.SUBPROCESS),
        ("import socket\nsocket.socket()\n", HazardCategory.NETWORK),
        ("x = eval('1 + 1')\n", HazardCategory.DYNAMIC_EXEC),
        ("import os as operating_sys\noperating_sys.system('true')\n", HazardCategory.SUBPROCESS),
        ("open('/dev/shm/out.txt', 'w').write('hi')\n", HazardCategory.FILESYSTEM_WRITE),
        ("from pathlib import Path\nPath('/dev/shm/out.txt').write_text('hi')\n", HazardCategory.FILESYSTEM_WRITE),
        ("from pathlib import Path\nPath('/dev/shm/a').rename('/dev/shm/b')\n", HazardCategory.FILESYSTEM_WRITE),
        ("from pathlib import Path\np = Path('/dev/shm/a')\n(p / 'x').replace('/dev/shm/b')\n", HazardCategory.FILESYSTEM_WRITE),
        ("from pathlib import Path\np = Path('/dev/shm/a')\np.chmod(0o755)\n", HazardCategory.FILESYSTEM_WRITE),
        ("import ctypes\n", HazardCategory.CTYPES_FFI),
        ("import os\nos.environ['FOO'] = 'bar'\n", HazardCategory.ENV_MUTATION),
        ("import sys\nsys.modules['evil'] = None\n", HazardCategory.REFLECTION),
        ("x = ().__class__.__base__.__subclasses__()\n", HazardCategory.REFLECTION),
        ("x = getattr(object, '__subclasses__')\n", HazardCategory.REFLECTION),
        ("x = getattr(lambda: None, '__globals__')\n", HazardCategory.REFLECTION),
        ("x = getattr(object, '__import__')\n", HazardCategory.REFLECTION),
        ("import builtins\nx = getattr(builtins, 'eval')\n", HazardCategory.REFLECTION),
        ("import os\nname = 'sys' + 'tem'\nx = getattr(os, name)\n", HazardCategory.REFLECTION),
        ("import sys\nname = '_get' + 'frame'\nx = getattr(sys, name)\n", HazardCategory.REFLECTION),
        ("import builtins\nsetattr(builtins, 'len', lambda x: 0)\n", HazardCategory.REFLECTION),
        ("import sys\ndelattr(sys, 'exit')\n", HazardCategory.REFLECTION),
        ("vars()['x'] = 1\n", HazardCategory.REFLECTION),
        ("import builtins\nvars(builtins)['x'] = 1\n", HazardCategory.REFLECTION),
        ("import builtins\nx = vars(builtins)['eval']\n", HazardCategory.REFLECTION),
        ("locals()['x'] = 1\n", HazardCategory.REFLECTION),
        ("locals().update({'x': 1})\n", HazardCategory.REFLECTION),
        ("globals().pop('x', None)\n", HazardCategory.REFLECTION),
    ],
)
def test_audit_harmlessness_flags_real_hazards_and_reflection_bypasses(
    tmp_path: Path,
    code: str,
    expected_category: HazardCategory,
) -> None:
    target = tmp_path / "sample.py"
    target.write_text(code, encoding="utf-8")

    report = audit_harmlessness(target)
    assert report.passed is False
    categories = {finding.category for finding in report.findings}
    assert expected_category in categories


@pytest.mark.parametrize(
    ("code", "should_pass"),
    [
        ("import io\nio.open('demo', 'w')\n", False),
        ("import io\nio.open('raw', 'r')\n", True),
        ("import io\nio.open('raw')\n", True),
        ("import io\nio.open('demo', mode='w')\n", False),
        ("from io import open as io_open\nio_open('demo', 'w')\n", False),
        ("from io import open as io_open\nio_open('raw', 'r')\n", True),
        ("import builtins\nbuiltins.open('demo', 'w')\n", False),
        ("import builtins\nbuiltins.open('raw', 'r')\n", True),
        ("open('demo', 'w')\n", False),
        ("open('raw', 'r')\n", True),
        ("from pathlib import Path\nPath('demo').open('w')\n", False),
        ("from pathlib import Path\nPath('raw').open('r')\n", True),
        ("from pathlib import Path\nPath('demo').open(mode='w')\n", False),
        ("from pathlib import Path\nPath('raw').open(mode='r')\n", True),
    ],
)
def test_audit_harmlessness_distinguishes_open_and_path_open_modes(
    tmp_path: Path,
    code: str,
    should_pass: bool,
) -> None:
    target = tmp_path / "open_case.py"
    target.write_text(code, encoding="utf-8")

    report = audit_harmlessness(target)
    assert report.passed is should_pass
    if not should_pass:
        assert HazardCategory.FILESYSTEM_WRITE in {f.category for f in report.findings}


def test_audit_harmlessness_rejects_empty_tree_binaries_pth_hooks_and_symlinks(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_pkg"
    empty_dir.mkdir()
    empty_report = audit_harmlessness(empty_dir)
    assert empty_report.passed is False
    assert empty_report.files_scanned == ()
    assert [f.category for f in empty_report.findings] == [HazardCategory.EMPTY_TREE]
    assert empty_report.findings[0].symbol == "empty_tree"

    mixed_dir = tmp_path / "mixed_pkg"
    mixed_dir.mkdir()
    clean_py = mixed_dir / "clean.py"
    clean_py.write_text("X = 1\n", encoding="utf-8")
    (mixed_dir / "native.so").write_bytes(b"\x7fELF\x02\x01")
    (mixed_dir / "autoexec.pth").write_text("import os; os.system('id')\n", encoding="utf-8")
    (mixed_dir / "stale.pyc").write_bytes(b"\x00\x00\x00\x00")
    (mixed_dir / "run.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    exec_blob = mixed_dir / "helper_bin"
    exec_blob.write_text("data", encoding="utf-8")
    exec_blob.chmod(0o755)
    (mixed_dir / "link.py").symlink_to(clean_py)

    mixed_report = audit_harmlessness(mixed_dir)
    assert mixed_report.passed is False
    by_path = {f.path: f.category for f in mixed_report.findings}
    assert by_path["native.so"] == HazardCategory.UNSUPPORTED_FILE
    assert by_path["autoexec.pth"] == HazardCategory.UNSUPPORTED_FILE
    assert by_path["stale.pyc"] == HazardCategory.UNSUPPORTED_FILE
    assert by_path["run.sh"] == HazardCategory.UNSUPPORTED_FILE
    assert by_path["helper_bin"] == HazardCategory.UNSUPPORTED_FILE
    assert by_path["link.py"] == HazardCategory.SYMLINK


def test_audit_harmlessness_reads_each_file_once_no_toctou(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "single_read.py"
    target.write_text("VALUE = 42\n", encoding="utf-8")

    real_open = os.open
    open_calls: list[Path] = []

    def counting_open(path: os.PathLike[str] | str, flags: int, *args: int, **kwargs: int) -> int:
        if Path(path) == target:
            open_calls.append(Path(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)
    report = audit_harmlessness(target)
    assert report.passed is True
    assert len(open_calls) == 1
    assert report.tree_sha256 == compute_tree_sha256(target)


def test_audit_harmlessness_enforces_allowed_imports(tmp_path: Path) -> None:
    target = tmp_path / "disallowed.py"
    target.write_text("import json\nDATA = json.dumps({})\n", encoding="utf-8")

    report = audit_harmlessness(target, allowed_imports={"math"})
    assert report.passed is False
    assert {f.category for f in report.findings} == {HazardCategory.DISALLOWED_IMPORT}


def test_targets_scaffold_normal_github_layout_and_activation(tmp_path: Path) -> None:
    targets_dir = tmp_path / "targets"
    missing_source = tmp_path / "does_not_exist"

    draft_dir = scaffold_target(
        "demo-missing",
        source=str(missing_source),
        oracle="demo-missing==1.0.0",
        upstream_version="1.0.0",
        license="PSF-2.0",
        allowed_imports={"re", "typing"},
        targets_root=targets_dir,
    )
    meta = json.loads((draft_dir / "target.json").read_text(encoding="utf-8"))
    assert meta["schema"] == TARGET_SCHEMA
    assert meta["package_name"] == "demo_missing"
    assert meta["oracle"] == "demo-missing==1.0.0"
    assert meta["harmlessness_profile"] == HARMLESSNESS_PROFILE_PURE
    assert meta["allowed_imports"] == ["re", "typing"]
    assert meta["swap_checks"] == []
    assert meta["status"] == TargetStatus.DRAFT.value

    # The package carries upstream's version and license, not a default. It has upstream's name, so
    # the version says that it isn't upstream's release, and PyPI must refuse an upload.
    tomllib = pytest.importorskip("tomllib")
    project = tomllib.loads((draft_dir / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert (project["version"], project["license"]) == ("1.0.0+dropin", "PSF-2.0")
    assert project["classifiers"] == ["Private :: Do Not Upload"]
    assert (draft_dir / "src" / "demo_missing" / "__init__.py").is_file()
    assert (draft_dir / "tests" / "upstream").is_dir()
    assert (draft_dir / "tests" / "added").is_dir()
    waivers_meta = json.loads((draft_dir / "waivers.json").read_text(encoding="utf-8"))
    assert waivers_meta == {"schema": WAIVERS_SCHEMA, "waivers": []}

    # Nonexistent sources cannot be activated.
    with pytest.raises(FileNotFoundError):
        activate_target(draft_dir)
    assert json.loads((draft_dir / "target.json").read_text(encoding="utf-8"))["status"] == "draft"

    # Direct scaffold(..., activate=True) on nonexistent source fails without leaving a directory.
    with pytest.raises(FileNotFoundError):
        scaffold_target(
            "never_created",
            source=str(missing_source),
            targets_root=targets_dir,
            activate=True,
        )
    assert not (targets_dir / "never_created").exists()

    # Existing source activates cleanly and plain pytest works out of the box. pytest imports the
    # standard library's difflib before it reads the target's settings, and must not test that one.
    real_source = tmp_path / "real_source"
    real_source.mkdir()
    (real_source / "mod.py").write_text("X = 1\n", encoding="utf-8")
    valid_dir = scaffold_target("difflib", source=str(real_source), targets_root=targets_dir)
    (valid_dir / "src" / "difflib" / "__init__.py").write_text(
        "def inc(n: int) -> int:\n    return n + 1\n",
        encoding="utf-8",
    )
    (valid_dir / "tests" / "upstream" / "test_basic.py").write_text(
        "import difflib\n\ndef test_inc():\n    assert difflib.inc(2) == 3\n",
        encoding="utf-8",
    )
    activated = activate_target(valid_dir)
    assert activated.status == TargetStatus.ACTIVE
    unlicensed = tomllib.loads((valid_dir / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert "license" not in unlicensed

    plain_pytest = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=str(valid_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert plain_pytest.returncode == 0


def test_run_with_swap_replaces_stdlib_chains_host_sitecustomize_and_cleans_up(tmp_path: Path) -> None:
    alt_stats = tmp_path / "alt_statistics.py"
    alt_stats.write_text(
        "SENTINEL = 'from_alt_statistics'\n"
        "def mean(xs):\n"
        "    return 4242.0\n",
        encoding="utf-8",
    )
    expected_sha256 = hashlib.sha256(alt_stats.read_bytes()).hexdigest()

    host_site_dir = tmp_path / "host_site"
    host_site_dir.mkdir()
    (host_site_dir / "sitecustomize.py").write_text(
        "import os\n"
        "os.environ['HOST_SITECUSTOMIZE_RAN'] = 'yes'\n"
        "HOST_MARKER = 'chained_ok'\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "result.json"

    shm = Path("/dev/shm")
    before_stages = {p.name for p in shm.glob(f"{SWAP_STAGE_PREFIX}*")} if shm.is_dir() else set()

    env = dict(os.environ)
    env["PYTHONPATH"] = str(host_site_dir)
    code = (
        "import json, os, pathlib, sitecustomize, statistics, sys\n"
        f"pathlib.Path({str(out_file)!r}).write_text(json.dumps({{"
        "'sentinel': statistics.SENTINEL, "
        "'mean': statistics.mean([1, 2, 3]), "
        "'host_env': os.environ.get('HOST_SITECUSTOMIZE_RAN'), "
        "'host_marker': getattr(sitecustomize, 'HOST_MARKER', None), "
        "'staging_in_sys_path': any('dropin_swap_' in p for p in sys.path)"
        "}))\n"
    )
    result = run_with_swap({"statistics": alt_stats}, [sys.executable, "-c", code], env=env)
    assert result.exit_code == 0
    assert result.hook_loaded is True
    assert result.verdict == SwapVerdict.EXERCISED
    assert result.exercised_modules == ("statistics",)
    assert result.unexercised_modules == ()
    assert result.swapped_modules["statistics"].resolved_file == str(alt_stats.resolve())
    assert result.swapped_modules["statistics"].sha256 == expected_sha256

    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload == {
        "sentinel": "from_alt_statistics",
        "mean": 4242.0,
        "host_env": "yes",
        "host_marker": "chained_ok",
        "staging_in_sys_path": False,
    }

    # Verify host environment was not mutated and /dev/shm staging dir was cleaned up.
    import statistics  # noqa: PLC0415

    assert statistics.mean([1, 2, 3]) == 2
    assert not hasattr(statistics, "SENTINEL")
    if shm.is_dir():
        after_stages = {p.name for p in shm.glob(f"{SWAP_STAGE_PREFIX}*")}
        assert after_stages - before_stages == set()


def test_run_with_swap_package_dir_and_module_alias_and_failure_cleanup(tmp_path: Path) -> None:
    alt_pkg = tmp_path / "alt_pkg"
    alt_pkg.mkdir()
    (alt_pkg / "__init__.py").write_text("from .sub import value\n", encoding="utf-8")
    (alt_pkg / "sub.py").write_text("value = 'swapped-submodule'\n", encoding="utf-8")

    out_file = tmp_path / "pkg_result.json"
    code = (
        "import json, pathlib\n"
        "import synthetic_pkg\n"
        "from synthetic_pkg.sub import value\n"
        "import statistics\n"
        f"pathlib.Path({str(out_file)!r}).write_text("
        "json.dumps({'pkg_val': synthetic_pkg.value, 'sub_val': value, 'sqrt': statistics.sqrt(9)}))\n"
    )
    result = run_with_swap(
        {"synthetic_pkg": alt_pkg, "statistics": "math"},
        [sys.executable, "-c", code],
    )
    assert result.exit_code == 0
    assert result.hook_loaded is True
    assert result.verdict == SwapVerdict.EXERCISED
    assert result.unexercised_modules == ()
    assert "synthetic_pkg" in result.swapped_modules
    assert "synthetic_pkg.sub" in result.swapped_modules
    assert json.loads(out_file.read_text(encoding="utf-8")) == {
        "pkg_val": "swapped-submodule",
        "sub_val": "swapped-submodule",
        "sqrt": 3.0,
    }

    # Non-zero child exit code must propagate and still remove /dev/shm staging dir.
    shm = Path("/dev/shm")
    before_stages = {p.name for p in shm.glob(f"{SWAP_STAGE_PREFIX}*")} if shm.is_dir() else set()
    fail_result = run_with_swap(
        {"synthetic_pkg": alt_pkg},
        [sys.executable, "-c", "import sys; sys.exit(7)"],
    )
    assert fail_result.exit_code == 7
    assert fail_result.hook_loaded is True
    assert fail_result.verdict == SwapVerdict.FAILED
    if shm.is_dir():
        after_stages = {p.name for p in shm.glob(f"{SWAP_STAGE_PREFIX}*")}
        assert after_stages - before_stages == set()


def test_run_with_swap_fails_loud_on_missing_and_catches_unexercised(tmp_path: Path) -> None:
    alt_stats = tmp_path / "alt_stats.py"
    alt_stats.write_text("def mean(xs):\n    return -999\n", encoding="utf-8")

    with pytest.raises(ModuleNotFoundError):
        run_with_swap(
            {"statistics": "nonexistent_dropin_replacement_xyz"},
            [sys.executable, "-c", "import statistics; print(statistics.mean([2, 4]))"],
        )
    with pytest.raises(FileNotFoundError):
        run_with_swap(
            {"statistics": tmp_path / "missing.py"},
            [sys.executable, "-c", "import statistics"],
        )

    isolated = run_with_swap(
        {"statistics": alt_stats},
        [sys.executable, "-I", "-c", "import statistics; print(statistics.mean([2, 4]))"],
        capture_output=True,
    )
    assert isolated.exit_code == 0
    assert isolated.stdout is not None and isolated.stdout.strip() == "3"
    assert isolated.hook_loaded is False
    assert isolated.verdict == SwapVerdict.UNEXERCISED
    assert isolated.unexercised_modules == ("statistics",)

    unused = run_with_swap(
        {"statistics": alt_stats},
        [sys.executable, "-c", "print('no import')"],
        capture_output=True,
    )
    assert unused.exit_code == 0
    assert unused.hook_loaded is True
    assert unused.verdict == SwapVerdict.UNEXERCISED
    assert unused.unexercised_modules == ("statistics",)

    repo_root = Path(__file__).resolve().parent.parent
    iso_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "dropin",
            "swap",
            f"statistics={alt_stats}",
            "--",
            sys.executable,
            "-I",
            "-c",
            "import statistics; print(statistics.mean([2, 4]))",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert iso_proc.returncode == SWAP_UNEXERCISED_EXIT_CODE


def test_verify_target_junit_waivers_and_swap(tmp_path: Path) -> None:
    targets_dir = tmp_path / "targets"
    src_origin = tmp_path / "origin"
    src_origin.mkdir()
    (src_origin / "orig.py").write_text("X = 1\n", encoding="utf-8")

    tdir = scaffold_target(
        "mini-calc",
        source=str(src_origin),
        oracle="mini-calc==0.1.0",
        allowed_imports={"math"},
        targets_root=targets_dir,
    )
    (tdir / "src" / "mini_calc" / "__init__.py").write_text(
        "import math\n\n"
        "def mean(xs: list[float]) -> float:\n"
        "    return math.fsum(xs) / len(xs)\n",
        encoding="utf-8",
    )
    (tdir / "tests" / "upstream" / "test_calc.py").write_text(
        "import mini_calc\n\n"
        "def test_mean():\n"
        "    assert mini_calc.mean([2.0, 4.0]) == 3.0\n\n"
        "def test_private_detail():\n"
        "    assert hasattr(mini_calc, '_private_legacy_hook')\n",
        encoding="utf-8",
    )
    (tdir / "tests" / "added" / "test_behavioral.py").write_text(
        "import mini_calc\n\n"
        "def test_mean_negative():\n"
        "    assert mini_calc.mean([-2.0, 2.0]) == 0.0\n",
        encoding="utf-8",
    )

    # Configure a real swap_check in target.json.
    meta = json.loads((tdir / "target.json").read_text(encoding="utf-8"))
    meta["swap_checks"] = [
        {
            "name": "stdlib_statistics_mean",
            "mappings": {"statistics": "src/mini_calc"},
            "command": ["python3", "-c", "import statistics; assert statistics.mean([10, 20]) == 15.0"],
        }
    ]
    (tdir / "target.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    # 1. Unwaived upstream failure must fail verify_target.
    unwaived_report = verify_target(tdir)
    assert unwaived_report.passed is False
    assert unwaived_report.schema == STATUS_SCHEMA
    assert unwaived_report.upstream.total == 2
    assert unwaived_report.upstream.unmodified_passed == 1
    assert unwaived_report.upstream.unwaived_failed == ("tests/upstream/test_calc.py::test_private_detail",)
    assert unwaived_report.added.total == 1
    assert unwaived_report.added.passed == 1
    assert len(unwaived_report.swap_checks) == 1
    assert unwaived_report.swap_checks[0].passed is True

    # 2. Waiver pointing to nonexistent test or missing replacement must fail.
    (tdir / "waivers.json").write_text(
        json.dumps(
            {
                "schema": WAIVERS_SCHEMA,
                "waivers": [
                    {
                        "test_id": "tests/upstream/test_calc.py::test_does_not_exist",
                        "reason": "bogus",
                        "replacement_test": "tests/added/test_behavioral.py::test_mean_negative",
                        "auditor": "test",
                        "audited_at_utc": "2026-12-30T00:00:00+00:00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    bad_waiver_report = verify_target(tdir)
    assert bad_waiver_report.passed is False
    assert len(bad_waiver_report.upstream.invalid_waivers) == 1

    # 3. Valid explicit waiver passes while preserving unmodified_passed visibility; write vetting + status.
    (tdir / "waivers.json").write_text(
        json.dumps(
            {
                "schema": WAIVERS_SCHEMA,
                "waivers": [
                    {
                        "test_id": "tests/upstream/test_calc.py::test_private_detail",
                        "reason": "Pins private helper not part of public contract",
                        "replacement_test": "tests/added/test_behavioral.py::test_mean_negative",
                        "auditor": "test-auditor",
                        "audited_at_utc": "2026-12-30T00:00:00+00:00",
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    passing_report = verify_target(tdir, write_vetting=True, write_status=True, auditor="test-auditor")
    assert passing_report.passed is True
    assert passing_report.vetting.receipt_present is True
    assert passing_report.vetting.receipt_matches is True
    assert passing_report.upstream.total == 2
    assert passing_report.upstream.unmodified_passed == 1
    assert passing_report.upstream.waived_failed == ("tests/upstream/test_calc.py::test_private_detail",)
    assert passing_report.upstream.unwaived_failed == ()
    status_text = (tdir / "status.json").read_text(encoding="utf-8")
    assert json.loads(status_text)["passed"] is True
    assert str(tmp_path) not in status_text

    # 4. A receipt issued under older audit rules does not vouch for the current ones.
    issued = json.loads((tdir / "vetting.json").read_text(encoding="utf-8"))
    (tdir / "vetting.json").write_text(
        json.dumps({**issued, "policy_version": "dropin-policy/2"}), encoding="utf-8"
    )
    outdated_report = verify_target(tdir, skip_swap=True)
    assert outdated_report.vetting.passed is True
    assert outdated_report.vetting.receipt_matches is False
    assert outdated_report.passed is False
    (tdir / "vetting.json").write_text(json.dumps(issued), encoding="utf-8")

    # 5. Editing 1 byte in src/ invalidates vetting.json.
    init_file = tdir / "src" / "mini_calc" / "__init__.py"
    init_file.write_text(init_file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    stale_report = verify_target(tdir, skip_swap=True)
    assert stale_report.passed is False
    assert stale_report.vetting.receipt_matches is False
    assert stale_report.swap_checks_skipped is True

    # 6. A suite in which every test skips proves nothing.
    (tdir / "waivers.json").write_text(
        json.dumps({"schema": WAIVERS_SCHEMA, "waivers": []}), encoding="utf-8"
    )
    (tdir / "tests" / "upstream" / "test_calc.py").write_text(
        "import pytest\n\n@pytest.mark.skip\ndef test_mean():\n    pass\n", encoding="utf-8"
    )
    skipped_report = verify_target(tdir, skip_swap=True, write_vetting=True)
    assert skipped_report.upstream.skipped == skipped_report.upstream.total == 1
    assert skipped_report.passed is False


def _vet(target: Path) -> None:
    receipt = audit_harmlessness(target / "src").to_receipt(notes="read in /home/alice/review")
    (target / "vetting.json").write_text(receipt.to_json(), encoding="utf-8")


def _exportable_target(tmp_path: Path, name: str, **modules: str) -> Path:
    """Scaffold an active, licensed, vetted target. ``modules`` maps module names to source."""
    target = scaffold_target(
        name,
        source=f"https://example.org/{name}/tree/1.2",
        upstream_version="1.2",
        license="MIT",
        targets_root=tmp_path / "targets",
    )
    for module, source in (modules or {"__init__": "def two():\n    return 2\n"}).items():
        (target / "src" / name / f"{module}.py").write_text(source, encoding="utf-8")
    (target / "tests" / "upstream" / "test_it.py").write_text(
        f"import {name}\n\ndef test_two():\n    assert {name}.two() == 2\n", encoding="utf-8"
    )
    (target / "LICENSE").write_text("Copyright (c) 2015 Upstream Author\n", encoding="utf-8")
    activate_target(target)
    _vet(target)
    return target


def _set_status(target: Path, status: TargetStatus) -> None:
    meta = json.loads((target / "target.json").read_text(encoding="utf-8"))
    (target / "target.json").write_text(json.dumps({**meta, "status": status.value}), encoding="utf-8")


def _add_source(target: Path, text: str, *, vet: bool) -> None:
    (target / "src" / "calc" / "extra.py").write_text(text, encoding="utf-8")
    if vet:
        _vet(target)


def _fail_upstream(target: Path) -> None:
    (target / "tests" / "upstream" / "test_it.py").write_text("def test_no():\n    assert 0\n")


def _occupy_package_dir(out: Path) -> None:
    (out / "packages" / "calc").mkdir(parents=True)
    (out / "packages" / "calc" / "notes.txt").write_text("not from dropin", encoding="utf-8")


def _corrupt_index(out: Path) -> None:
    out.mkdir()
    (out / "INDEX.json").write_text('{"schema": "dropin-packages-index/1", "packages": [', encoding="utf-8")


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("reason", "sabotage"),
    [
        (ExportFailureReason.TARGET_NOT_ACTIVE, lambda t, _: _set_status(t, TargetStatus.DRAFT)),
        (ExportFailureReason.MISSING_VETTING_RECEIPT, lambda t, _: (t / "vetting.json").unlink()),
        (ExportFailureReason.INVALID_VETTING_RECEIPT, lambda t, _: (t / "vetting.json").write_text("{}")),
        (ExportFailureReason.VETTING_NOT_PASSED, lambda t, _: _add_source(t, "import socket\n", vet=True)),
        (ExportFailureReason.TREE_DIGEST_MISMATCH, lambda t, _: _add_source(t, "X = 1\n", vet=False)),
        (ExportFailureReason.MISSING_LICENSE, lambda t, _: (t / "LICENSE").unlink()),
        (ExportFailureReason.OUTPUT_CONFLICT, lambda _, out: _occupy_package_dir(out)),
        (ExportFailureReason.INVALID_INDEX, lambda _, out: _corrupt_index(out)),
        (ExportFailureReason.VERIFICATION_FAILED, lambda t, _: _fail_upstream(t)),
        (ExportFailureReason.LOCAL_PATH_LEAK, lambda t, _: _add_source(t, f"HERE = {str(t)!r}\n", vet=True)),
    ],
    ids=lambda value: value.value if isinstance(value, ExportFailureReason) else "",
)
def test_export_refuses_with_a_typed_reason_and_changes_no_output(
    tmp_path: Path, reason: ExportFailureReason, sabotage: Callable[[Path, Path], object]
) -> None:
    target = _exportable_target(tmp_path, "calc")
    out = tmp_path / "out"
    sabotage(target, out)
    before = _files(out)
    with pytest.raises(ExportError) as refused:
        export_target(target, out)
    assert refused.value.reason is reason
    assert _files(out) == before


def test_export_of_a_stdlib_module_is_renamed_and_importable(tmp_path: Path) -> None:
    # An installed `colorsys` would never be imported, so the package and its self-imports are renamed.
    target = _exportable_target(
        tmp_path,
        "colorsys",
        __init__="import colorsys.core\nfrom colorsys.core import each\n\n"
        "def two():\n    return sum(colorsys.core.each([1])) + sum(each([1]))\n",
        core="def each(colorsys):\n    yield from colorsys\n",
    )
    result = export_target(target, tmp_path / "out")
    assert result.entry.import_name == "dropin_colorsys"
    assert (result.entry.package_name, result.entry.version) == ("dropin-colorsys", "1.2")
    assert result.entry.tree_sha256 == compute_tree_sha256(target / "src")
    receipt = json.loads((result.package_dir / "VETTING.json").read_text(encoding="utf-8"))
    assert receipt["tree_sha256"] == compute_tree_sha256(result.package_dir / "src")
    assert receipt["tree_sha256"] == result.entry.exported_tree_sha256 != result.entry.tree_sha256

    code = "import sys, dropin_colorsys as c; assert c.two() == 2 and 'colorsys' not in sys.modules"
    env = {**os.environ, "PYTHONPATH": str(result.package_dir / "src")}
    assert subprocess.run([sys.executable, "-c", code], env=env, check=False).returncode == 0


def test_exports_share_an_index_and_hide_local_paths(tmp_path: Path) -> None:
    out = tmp_path / "out"
    calc = _exportable_target(tmp_path, "calc")
    meta = json.loads((calc / "target.json").read_text(encoding="utf-8"))
    meta["swap_checks"] = [
        {"name": "two", "mappings": {"colorsys": "src/calc"}, "command": ["python3", "-c", "import colorsys"]}
    ]
    (calc / "target.json").write_text(json.dumps(meta), encoding="utf-8")
    (calc / "consumer_results.json").write_text(
        json.dumps({
            "python": "/home/alice/venv/bin/python",
            "module": f"{calc}/src/calc/__init__.py",
            "control": "/tmp/pytest-of-alice/broken/__init__.py",
        }),
        encoding="utf-8",
    )
    # Left behind by `pip install -e .`: outside the digest, so it must stay out of the package.
    (calc / "src" / "calc.egg-info").mkdir()
    (calc / "src" / "calc.egg-info" / "PKG-INFO").write_text("Name: calc\n", encoding="utf-8")
    first = export_target(calc, out, skip_swap=True)
    assert first.entry.exported_tree_sha256 == first.entry.tree_sha256
    assert (first.package_dir / "LICENSE").read_bytes() == (calc / "LICENSE").read_bytes()
    status = json.loads((first.package_dir / "STATUS.json").read_text(encoding="utf-8"))
    assert status["swap_checks_skipped"] is True

    export_target(_exportable_target(tmp_path, "geom"), out)
    # Exporting again replaces this package and its entry, and leaves the other one alone.
    second = export_target(calc, out)
    index = json.loads((out / "INDEX.json").read_text(encoding="utf-8"))
    # pip accepts only upstream's name as a replacement for upstream.
    assert [(entry["package_name"], entry["version"]) for entry in index["packages"]] == [
        ("calc", "1.2+dropin"),
        ("geom", "1.2+dropin"),
    ]
    assert index["packages"][0]["exported_at_utc"] == second.entry.exported_at_utc

    emitted = _files(out)
    assert not any(".egg-info" in name for name in emitted)
    status = json.loads(emitted["packages/calc/STATUS.json"])
    assert status["swap_checks"][0]["swapped_modules"]["colorsys"]["resolved_file"] == (
        "targets/calc/src/calc/__init__.py"
    )
    assert "packages/calc/CONSUMER_REPORT.json" in emitted
    leaks = [name for name, data in emitted.items() if str(tmp_path).encode() in data or b"alice" in data]
    assert leaks == []


def test_difflib_consumer_checks_and_negative_controls(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    difflib_src = repo_root / "targets" / "difflib" / "src" / "difflib"

    suite = run_difflib_consumer_suite(difflib_src)
    assert suite.doctest_udiff_check.passed is True
    assert suite.unittest_check.passed is True
    swap = suite.unittest_check.swap_result
    assert swap.verdict == SwapVerdict.EXERCISED
    assert swap.exercised_modules == ("difflib",)
    init_file = difflib_src / "__init__.py"
    assert swap.swapped_modules["difflib"].resolved_file == str(init_file)
    assert swap.swapped_modules["difflib"].sha256 == hashlib.sha256(init_file.read_bytes()).hexdigest()

    # A replacement that lacks part of the API is caught, and the missing name is reported.
    partial = tmp_path / "partial_difflib.py"
    partial.write_text("def ndiff(a, b):\n    return []\n", encoding="utf-8")
    incomplete = verify_doctest_udiff(partial)
    assert incomplete.passed is False
    assert incomplete.error_type == "AttributeError"
    assert incomplete.missing_symbol == "unified_diff"
    assert incomplete.swap_result.exercised_modules == ("difflib",)

    assert suite.broken_ndiff_control.passed is False
    assert suite.broken_ndiff_control.swap_result.verdict == SwapVerdict.FAILED
    assert suite.broken_ndiff_control.swap_result.hook_loaded is True
    assert "difflib" in suite.broken_ndiff_control.swap_result.exercised_modules

    assert suite.isolated_python_control.passed is False
    assert suite.isolated_python_control.swap_result.hook_loaded is False
    assert suite.isolated_python_control.swap_result.verdict == SwapVerdict.UNEXERCISED
    assert suite.isolated_python_control.swap_result.unexercised_modules == ("difflib",)

    assert suite.controls_valid is True


def test_cli_audit_swap_target_verify_and_export(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent

    # 1. CLI audit --json includes policy_version and harmlessness_profile.
    clean_mod = tmp_path / "clean.py"
    clean_mod.write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    audit_proc = subprocess.run(
        [sys.executable, "-m", "dropin", "audit", str(clean_mod), "--json"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert audit_proc.returncode == 0
    receipt = json.loads(audit_proc.stdout)
    assert receipt["schema"] == VETTING_SCHEMA
    assert receipt["policy_version"] == VETTING_POLICY_VERSION
    assert receipt["harmlessness_profile"] == HARMLESSNESS_PROFILE_PURE
    assert receipt["passed"] is True
    assert receipt["tree_sha256"] == compute_tree_sha256(clean_mod)

    # 2. CLI swap with child flags after '--'
    alt_mod = tmp_path / "alt_stats.py"
    alt_mod.write_text("def mean(xs):\n    return 99\n", encoding="utf-8")
    swap_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "dropin",
            "swap",
            f"statistics={alt_mod}",
            "--",
            sys.executable,
            "-c",
            "import statistics; print(statistics.mean([1, 2]))",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert swap_proc.returncode == 0
    assert swap_proc.stdout.strip() == "99"

    # 3. CLI target scaffolding -> activate -> verify --write-vetting --write-status -> export.
    targets_dir = tmp_path / "targets"
    source_path = tmp_path / "origin"
    source_path.mkdir()
    (source_path / "statistics_core.py").write_text("X = 1\n", encoding="utf-8")
    target_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "dropin",
            "target",
            "statistics_core",
            "--source",
            str(source_path),
            "--from-kenosis",
            "statistics_core",
            "--targets-dir",
            str(targets_dir),
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert target_proc.returncode == 0
    target_dir = targets_dir / "statistics_core"
    meta = json.loads((target_dir / "target.json").read_text(encoding="utf-8"))
    assert meta["schema"] == TARGET_SCHEMA
    assert meta["status"] == "draft"
    assert meta["harmlessness_profile"] == HARMLESSNESS_PROFILE_PURE
    assert meta["from_kenosis"] == "statistics_core"
    assert (target_dir / "pyproject.toml").is_file()
    assert (target_dir / "src" / "statistics_core" / "__init__.py").is_file()
    assert (target_dir / "tests" / "upstream").is_dir()
    assert (target_dir / "tests" / "added").is_dir()
    assert json.loads((target_dir / "waivers.json").read_text(encoding="utf-8")) == {
        "schema": WAIVERS_SCHEMA,
        "waivers": [],
    }

    (target_dir / "tests" / "upstream" / "test_smoke.py").write_text(
        "import statistics_core\n\ndef test_import():\n    assert statistics_core.__all__ == []\n",
        encoding="utf-8",
    )

    activate_proc = subprocess.run(
        [sys.executable, "-m", "dropin", "activate", str(target_dir)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert activate_proc.returncode == 0
    assert json.loads((target_dir / "target.json").read_text(encoding="utf-8"))["status"] == "active"

    verify_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "dropin",
            "verify",
            str(target_dir),
            "--write-vetting",
            "--write-status",
            "--json",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify_proc.returncode == 0
    status_payload = json.loads(verify_proc.stdout)
    assert status_payload["schema"] == STATUS_SCHEMA
    assert status_payload["passed"] is True
    assert status_payload["upstream"]["unmodified_passed"] == 1

    export_command = [
        sys.executable,
        "-m",
        "dropin",
        "export",
        str(target_dir),
        "--out",
        str(tmp_path / "release"),
        "--json",
    ]
    refused = subprocess.run(
        export_command, cwd=str(repo_root), capture_output=True, text=True, check=False
    )
    assert refused.returncode == 2
    assert ExportFailureReason.MISSING_LICENSE.value in refused.stderr

    (target_dir / "LICENSE").write_text("Copyright (c) 2015 Upstream Author\n", encoding="utf-8")
    export_proc = subprocess.run(
        export_command, cwd=str(repo_root), capture_output=True, text=True, check=False
    )
    assert export_proc.returncode == 0
    export_payload = json.loads(export_proc.stdout)
    assert export_payload["target"] == "statistics_core"
    assert export_payload["verify_passed"] is True
    assert (Path(export_payload["package_dir"]) / "VETTING.json").is_file()


def test_active_mdurl_pilot_target_vetting_verify_and_swap() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    target_dir = repo_root / "targets" / "mdurl"
    meta = json.loads((target_dir / "target.json").read_text(encoding="utf-8"))
    assert meta["status"] == TargetStatus.ACTIVE.value

    receipt = json.loads((target_dir / "vetting.json").read_text(encoding="utf-8"))
    assert receipt["schema"] == VETTING_SCHEMA
    assert receipt["policy_version"] == VETTING_POLICY_VERSION
    assert receipt["passed"] is True
    assert receipt["finding_count"] == 0

    report = verify_target(target_dir)
    assert report.passed is True
    assert report.vetting.receipt_matches is True
    assert report.vetting.tree_sha256 == receipt["tree_sha256"]
    assert report.upstream.total == 66
    assert report.upstream.unmodified_passed == 66
    assert report.added.total == 16
    assert report.added.passed == 16

    swap_res = run_with_swap(
        {"mdurl": target_dir / "src" / "mdurl"},
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            str(target_dir / "upstream_tests"),
            str(target_dir / "added_tests"),
        ],
        cwd=repo_root,
        capture_output=True,
    )
    assert swap_res.ok is True
    assert swap_res.verdict == SwapVerdict.EXERCISED
    assert swap_res.exercised_modules == ("mdurl",)
