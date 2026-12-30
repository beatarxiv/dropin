"""Public-contract tests for dropin vetting, transparent swapping, and CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dropin import (
    TARGET_SCHEMA,
    VETTING_SCHEMA,
    HazardCategory,
    audit_harmlessness,
    compute_tree_sha256,
    run_with_swap,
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

    # Ignored bytecode caches must not perturb the tree digest.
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

    receipt = report.to_receipt(auditor="test-auditor", notes="clean pure python")
    assert receipt.schema == VETTING_SCHEMA
    assert receipt.passed is True
    assert receipt.tree_sha256 == compute_tree_sha256(pkg)
    parsed = json.loads(receipt.to_json())
    assert parsed["schema"] == "dropin-vetting/1"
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


def test_audit_harmlessness_enforces_allowed_imports(tmp_path: Path) -> None:
    target = tmp_path / "disallowed.py"
    target.write_text("import json\nDATA = json.dumps({})\n", encoding="utf-8")

    report = audit_harmlessness(target, allowed_imports={"math"})
    assert report.passed is False
    assert {f.category for f in report.findings} == {HazardCategory.DISALLOWED_IMPORT}


def test_run_with_swap_replaces_stdlib_and_cleans_up_dev_shm(tmp_path: Path) -> None:
    alt_stats = tmp_path / "alt_statistics.py"
    alt_stats.write_text(
        "SENTINEL = 'from_alt_statistics'\n"
        "def mean(xs):\n"
        "    return 4242.0\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "result.json"

    shm = Path("/dev/shm")
    before_stages = {p.name for p in shm.glob(f"{SWAP_STAGE_PREFIX}*")} if shm.is_dir() else set()

    code = (
        "import json, pathlib, statistics\n"
        f"pathlib.Path({str(out_file)!r}).write_text("
        "json.dumps({'sentinel': statistics.SENTINEL, 'mean': statistics.mean([1, 2, 3])}))\n"
    )
    rc = run_with_swap({"statistics": alt_stats}, [sys.executable, "-c", code])
    assert rc == 0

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
    rc = run_with_swap(
        {"synthetic_pkg": alt_pkg, "statistics": "math"},
        [sys.executable, "-c", code],
    )
    assert rc == 0
    assert json.loads(out_file.read_text(encoding="utf-8")) == {
        "pkg_val": "swapped-submodule",
        "sub_val": "swapped-submodule",
        "sqrt": 3.0,
    }

    # Non-zero child exit code must propagate and still remove /dev/shm staging dir.
    shm = Path("/dev/shm")
    before_stages = {p.name for p in shm.glob(f"{SWAP_STAGE_PREFIX}*")} if shm.is_dir() else set()
    fail_rc = run_with_swap(
        {"synthetic_pkg": alt_pkg},
        [sys.executable, "-c", "import sys; sys.exit(7)"],
    )
    assert fail_rc == 7
    if shm.is_dir():
        after_stages = {p.name for p in shm.glob(f"{SWAP_STAGE_PREFIX}*")}
        assert after_stages - before_stages == set()


def test_cli_audit_swap_and_target(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent

    # 1. CLI audit --json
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

    # 3. CLI target scaffolding with kolmolib provenance backlink
    targets_dir = tmp_path / "targets"
    target_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "dropin",
            "target",
            "statistics_core",
            "--source",
            "../kolmolib/libraries/statistics_core/archive/gen1_compressed",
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
    meta = json.loads((targets_dir / "statistics_core" / "target.json").read_text(encoding="utf-8"))
    assert meta["schema"] == TARGET_SCHEMA
    assert meta["from_kolmolib"] == "statistics_core"
    assert meta["kolmolib_path"] == "../kolmolib/libraries/statistics_core/"
    assert (targets_dir / "statistics_core" / "src").is_dir()
    assert (targets_dir / "statistics_core" / "tests").is_dir()
