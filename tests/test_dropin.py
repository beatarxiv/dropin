"""Public-contract tests for dropin vetting, transparent swapping, targets, consumers, and CLI."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dropin import (
    SWAP_UNEXERCISED_EXIT_CODE,
    TARGET_SCHEMA,
    VETTING_POLICY_VERSION,
    VETTING_SCHEMA,
    HazardCategory,
    SwapVerdict,
    TargetStatus,
    activate_target,
    audit_harmlessness,
    compute_tree_sha256,
    run_difflib_consumer_suite,
    run_with_swap,
    scaffold_target,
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
        "def read_only_helper(path: str) -> str:\n"
        "    with open(path, 'r', encoding='utf-8') as fh:\n"
        "        return fh.read().replace('a', 'b')\n",
        encoding="utf-8",
    )

    report = audit_harmlessness(pkg, allowed_imports={"dataclasses", "math"})
    assert report.passed is True
    assert report.findings == ()
    assert report.files_scanned == ("__init__.py", "math_ops.py")
    assert report.policy_version == VETTING_POLICY_VERSION

    receipt = report.to_receipt(auditor="test-auditor", notes="clean pure python")
    assert receipt.schema == VETTING_SCHEMA
    assert receipt.policy_version == VETTING_POLICY_VERSION
    assert receipt.passed is True
    assert receipt.tree_sha256 == compute_tree_sha256(pkg)
    parsed = json.loads(receipt.to_json())
    assert parsed["schema"] == "dropin-vetting/1"
    assert parsed["policy_version"] == VETTING_POLICY_VERSION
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
        ("import ctypes\n", HazardCategory.CTYPES_FFI),
        ("import os\nos.environ['FOO'] = 'bar'\n", HazardCategory.ENV_MUTATION),
        ("import sys\nsys.modules['evil'] = None\n", HazardCategory.REFLECTION),
        ("x = ().__class__.__base__.__subclasses__()\n", HazardCategory.REFLECTION),
    ],
)
def test_audit_harmlessness_flags_real_hazards(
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


def test_audit_harmlessness_rejects_empty_tree_and_unsupported_files(tmp_path: Path) -> None:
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


def test_targets_scaffold_draft_layout_and_activation(tmp_path: Path) -> None:
    targets_dir = tmp_path / "targets"
    missing_source = tmp_path / "does_not_exist"

    # Scaffolding starts in draft with upstream_tests/, added_tests/, and waivers.json.
    draft_dir = scaffold_target(
        "demo_missing",
        source=str(missing_source),
        targets_root=targets_dir,
    )
    meta = json.loads((draft_dir / "target.json").read_text(encoding="utf-8"))
    assert meta["status"] == TargetStatus.DRAFT.value
    assert (draft_dir / "src").is_dir()
    assert (draft_dir / "upstream_tests").is_dir()
    assert (draft_dir / "added_tests").is_dir()
    assert json.loads((draft_dir / "waivers.json").read_text(encoding="utf-8")) == []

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

    # Existing source activates cleanly.
    real_source = tmp_path / "real_source"
    real_source.mkdir()
    (real_source / "mod.py").write_text("X = 1\n", encoding="utf-8")
    valid_dir = scaffold_target("demo_valid", source=str(real_source), targets_root=targets_dir)
    activated = activate_target(valid_dir)
    assert activated.status == TargetStatus.ACTIVE
    assert json.loads((valid_dir / "target.json").read_text(encoding="utf-8"))["status"] == "active"


def test_run_with_swap_replaces_stdlib_with_telemetry_and_cleans_up_dev_shm(tmp_path: Path) -> None:
    alt_stats = tmp_path / "alt_statistics.py"
    alt_stats.write_text(
        "SENTINEL = 'from_alt_statistics'\n"
        "def mean(xs):\n"
        "    return 4242.0\n",
        encoding="utf-8",
    )
    expected_sha256 = hashlib.sha256(alt_stats.read_bytes()).hexdigest()
    out_file = tmp_path / "result.json"

    shm = Path("/dev/shm")
    before_stages = {p.name for p in shm.glob(f"{SWAP_STAGE_PREFIX}*")} if shm.is_dir() else set()

    code = (
        "import json, pathlib, statistics\n"
        f"pathlib.Path({str(out_file)!r}).write_text("
        "json.dumps({'sentinel': statistics.SENTINEL, 'mean': statistics.mean([1, 2, 3])}))\n"
    )
    result = run_with_swap({"statistics": alt_stats}, [sys.executable, "-c", code])
    assert result.exit_code == 0
    assert result.hook_loaded is True
    assert result.verdict == SwapVerdict.EXERCISED
    assert result.exercised_modules == ("statistics",)
    assert result.unexercised_modules == ()
    assert result.swapped_modules["statistics"].resolved_file == str(alt_stats.resolve())
    assert result.swapped_modules["statistics"].sha256 == expected_sha256

    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload == {"sentinel": "from_alt_statistics", "mean": 4242.0}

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

    # Nonexistent module or file must fail loud, never fall through to stdlib.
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

    # Under `python -I`, PYTHONPATH is ignored -> hook_loaded is False -> verdict is unexercised.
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

    # Hook loaded, but child never imported the swapped module -> unexercised.
    unused = run_with_swap(
        {"statistics": alt_stats},
        [sys.executable, "-c", "print('no import')"],
        capture_output=True,
    )
    assert unused.exit_code == 0
    assert unused.hook_loaded is True
    assert unused.verdict == SwapVerdict.UNEXERCISED
    assert unused.unexercised_modules == ("statistics",)

    # CLI must exit non-zero on python -I (no false green exit 0) and on missing modules.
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

    missing_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "dropin",
            "swap",
            "statistics=nonexistent_dropin_replacement_xyz",
            "--",
            sys.executable,
            "-c",
            "import statistics; print(statistics.mean([2, 4]))",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_proc.returncode != 0


def test_difflib_core_consumer_verification_and_negative_controls() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    difflib_core = (
        repo_root.parent
        / "kolmolib"
        / "libraries"
        / "difflib_core"
        / "archive"
        / "gen1_compressed"
        / "difflib_core.py"
    )
    assert difflib_core.is_file(), f"expected difflib_core candidate at {difflib_core}"
    expected_sha256 = hashlib.sha256(difflib_core.read_bytes()).hexdigest()

    suite = run_difflib_consumer_suite(difflib_core)

    # 1. Real CPython unittest.TestCase.assertMultiLineEqual hits ndiff and passes with exercised swap.
    assert suite.unittest_check.passed is True
    assert suite.unittest_check.swap_result.verdict == SwapVerdict.EXERCISED
    assert suite.unittest_check.swap_result.hook_loaded is True
    assert suite.unittest_check.swap_result.exercised_modules == ("difflib",)
    swapped_difflib = suite.unittest_check.swap_result.swapped_modules["difflib"]
    assert swapped_difflib.resolved_file == str(difflib_core.resolve())
    assert swapped_difflib.sha256 == expected_sha256

    # 2. Real CPython doctest REPORT_UDIFF cleanly surfaces the slice vs whole-module boundary.
    assert suite.doctest_udiff_check.passed is False
    assert suite.doctest_udiff_check.error_type == "AttributeError"
    assert suite.doctest_udiff_check.missing_symbol == "unified_diff"
    assert suite.doctest_udiff_check.swap_result.hook_loaded is True
    assert "difflib" in suite.doctest_udiff_check.swap_result.exercised_modules

    # 3. Negative control #1: deliberately broken ndiff turns unittest RED.
    assert suite.broken_ndiff_control.passed is False
    assert suite.broken_ndiff_control.swap_result.verdict == SwapVerdict.FAILED
    assert suite.broken_ndiff_control.swap_result.hook_loaded is True
    assert "difflib" in suite.broken_ndiff_control.swap_result.exercised_modules

    # 4. Negative control #2: python3 -I misses the swap and produces verdict == "unexercised".
    assert suite.isolated_python_control.passed is False
    assert suite.isolated_python_control.swap_result.hook_loaded is False
    assert suite.isolated_python_control.swap_result.verdict == SwapVerdict.UNEXERCISED
    assert suite.isolated_python_control.swap_result.unexercised_modules == ("difflib",)

    assert suite.controls_valid is True


def test_cli_audit_swap_target_and_activate(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent

    # 1. CLI audit --json includes policy_version.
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

    # 3. CLI target scaffolding starts in draft with two test layers + waivers.json, then activates.
    targets_dir = tmp_path / "targets"
    source_path = repo_root.parent / "kolmolib" / "libraries" / "statistics_core" / "archive" / "gen1_compressed"
    target_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "dropin",
            "target",
            "statistics_core",
            "--source",
            str(source_path),
            "--from-kolmolib",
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
    assert meta["from_kolmolib"] == "statistics_core"
    assert meta["kolmolib_path"] == "../kolmolib/libraries/statistics_core/"
    assert (target_dir / "src").is_dir()
    assert (target_dir / "upstream_tests").is_dir()
    assert (target_dir / "added_tests").is_dir()
    assert json.loads((target_dir / "waivers.json").read_text(encoding="utf-8")) == []

    activate_proc = subprocess.run(
        [sys.executable, "-m", "dropin", "activate", str(target_dir)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert activate_proc.returncode == 0
    activated_meta = json.loads((target_dir / "target.json").read_text(encoding="utf-8"))
    assert activated_meta["status"] == "active"


def test_active_mdurl_pilot_target_vetting_and_swap() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    target_dir = repo_root / "targets" / "mdurl"
    meta = json.loads((target_dir / "target.json").read_text(encoding="utf-8"))
    assert meta["status"] == TargetStatus.ACTIVE.value

    receipt = json.loads((target_dir / "vetting.json").read_text(encoding="utf-8"))
    assert receipt["schema"] == VETTING_SCHEMA
    assert receipt["policy_version"] == VETTING_POLICY_VERSION
    assert receipt["passed"] is True
    assert receipt["finding_count"] == 0

    allowed = set(receipt["allowed_imports"]) if receipt["allowed_imports"] is not None else None
    report = audit_harmlessness(target_dir / "src", allowed_imports=allowed)
    assert report.passed is True
    assert report.tree_sha256 == receipt["tree_sha256"]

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

