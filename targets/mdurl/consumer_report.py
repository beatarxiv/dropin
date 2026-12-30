"""Real-world downstream consumer matrix, negative controls, and benchmark for targets/mdurl.

Run from the dropin repository root:
    TMPDIR=/dev/shm python3 targets/mdurl/consumer_report.py
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dropin.swap import SwapResult, SwapVerdict, run_with_swap
from dropin.vetting import audit_harmlessness

TARGET_DIR = Path(__file__).resolve().parent
CANDIDATE_SRC = TARGET_DIR / "src"
CANDIDATE_PKG = CANDIDATE_SRC / "mdurl"
RESULTS_PATH = TARGET_DIR / "consumer_results.json"

_MARKDOWN_SAMPLE = (
    "# Pilot Heading\n\n"
    "Check [Cafe Guide](https://example.com/café%20menu?q=hello world&x=1#top), "
    "autolink <https://münchen.de/path%20a/b%2Fc>, "
    "IPv6 [node](http://[2001:db8::1]:8080/status?ok=1#v6), "
    "and footnote[^1].\n\n"
    "[^1]: Reference [Docs](https://example.org/docs/a%20b?v=2#ref).\n"
)

_CONSUMER_PROBES: dict[str, tuple[str, str]] = {
    "markdown-it-py": (
        "markdown-it-py",
        """
import json, sys
from markdown_it import MarkdownIt

sample = sys.argv[1]
expected = sys.argv[2] if len(sys.argv) > 2 else None
html = MarkdownIt("commonmark").render(sample)
ok = expected is None or html == expected
print(json.dumps({"ok": ok, "output": html}))
raise SystemExit(0 if ok else 1)
""",
    ),
    "mdit-py-plugins": (
        "mdit-py-plugins",
        """
import json, sys
from markdown_it import MarkdownIt
from mdit_py_plugins.anchors import anchors_plugin
from mdit_py_plugins.footnote import footnote_plugin

sample = sys.argv[1]
expected = sys.argv[2] if len(sys.argv) > 2 else None
md = MarkdownIt("commonmark").use(footnote_plugin).use(anchors_plugin)
html = md.render(sample)
ok = expected is None or html == expected
print(json.dumps({"ok": ok, "output": html}))
raise SystemExit(0 if ok else 1)
""",
    ),
    "rich": (
        "rich",
        """
import io, json, sys
from rich.console import Console
from rich.markdown import Markdown

sample = sys.argv[1]
expected = sys.argv[2] if len(sys.argv) > 2 else None
buf = io.StringIO()
Console(file=buf, width=120, color_system="truecolor").print(
    Markdown(sample, hyperlinks=False)
)
rendered = buf.getvalue()
ok = expected is None or rendered == expected
print(json.dumps({"ok": ok, "output": rendered}))
raise SystemExit(0 if ok else 1)
""",
    ),
    "textual": (
        "textual",
        """
import asyncio, json, sys
from textual.app import App, ComposeResult
from textual.widgets import Markdown

sample = sys.argv[1]
expected = sys.argv[2] if len(sys.argv) > 2 else None

class ProbeApp(App):
    def compose(self) -> ComposeResult:
        yield Markdown(sample)

async def run_probe() -> str:
    app = ProbeApp()
    rows = []
    async with app.run_test() as pilot:
        await pilot.pause()
        widget = app.query_one(Markdown)
        for child in widget.walk_children():
            rendered = child.render()
            spans = [
                {
                    "start": sp.start,
                    "end": sp.end,
                    "meta": dict(sp.style.meta) if getattr(sp, "style", None) and sp.style.meta else {},
                }
                for sp in getattr(rendered, "spans", ())
            ]
            rows.append({"type": type(child).__name__, "text": str(rendered), "spans": spans})
    return json.dumps(rows, sort_keys=True)

output = asyncio.run(run_probe())
ok = expected is None or output == expected
print(json.dumps({"ok": ok, "output": output}))
raise SystemExit(0 if ok else 1)
""",
    ),
}

_BENCH_WORKER_CODE = """
import gc, json, sys, time, tracemalloc
import mdurl

workload = sys.argv[1]
n_items = int(sys.argv[2])

def build_inputs(tag: str) -> list[str]:
    if workload == "encode_mixed_unicode_escaped":
        return [
            f"https://user{i}@example{i % 50}.org:8443/docs/{tag}-{i}/café%20guide?page={i}&q=hello world#top-{i}"
            for i in range(n_items)
        ]
    if workload == "encode_pure_ascii":
        return [
            f"https://user{i}@example{i % 50}.org:8443/docs/{tag}-{i}/guide%20v1?page={i}&q=hello world#top-{i}"
            for i in range(n_items)
        ]
    if workload == "decode_percent_utf8":
        return [
            f"https://example{i % 50}.org/caf%C3%A9%20{tag}/{i}?q=hello%20world%2Ftest#sec-{i}"
            for i in range(n_items)
        ]
    if workload == "parse_and_format":
        return [
            f"https://user{i}@example{i % 50}.org:8443/docs/{tag}-{i}/guide?page={i}&q=test#top-{i}"
            for i in range(n_items)
        ]
    if workload == "parse_fresh_schemes_memory":
        return [f"{tag}{i}://host{i}.example/path/{i}?k=v#h" for i in range(n_items)]
    raise ValueError(f"unknown workload: {workload}")

def run_op(inputs: list[str]) -> int:
    if workload in ("encode_mixed_unicode_escaped", "encode_pure_ascii"):
        out = [mdurl.encode(u) for u in inputs]
        return len(out[-1])
    if workload == "decode_percent_utf8":
        out = [mdurl.decode(u) for u in inputs]
        return len(out[-1])
    if workload == "parse_and_format":
        out = [mdurl.format(mdurl.parse(u, slashes_denote_host=True)) for u in inputs]
        return len(out[-1])
    if workload == "parse_fresh_schemes_memory":
        last = None
        for u in inputs:
            last = mdurl.parse(u)
        return len(last.protocol or "") if last else 0
    raise ValueError(f"unknown workload: {workload}")

# 1. Warm up module-level regex/caches once on a neutral input.
mdurl.parse("http://warmup.example/x")
mdurl.encode("http://warmup.example/a b")
mdurl.decode("http://warmup.example/a%20b")

# 2. Un-instrumented wall-clock timing (no tracemalloc distortion).
time_inputs = build_inputs("t")
gc.collect()
t0 = time.perf_counter()
checksum = run_op(time_inputs)
elapsed_ms = (time.perf_counter() - t0) * 1000.0
del time_inputs

# 3. Separate tracemalloc peak & retained memory pass on fresh inputs.
mem_inputs = build_inputs("m")
gc.collect()
tracemalloc.start()
run_op(mem_inputs)
gc.collect()
cur, peak = tracemalloc.get_traced_memory()
tracemalloc.stop()

print(json.dumps({
    "elapsed_ms": elapsed_ms,
    "retained_bytes": cur,
    "peak_bytes": peak,
    "mdurl_file": getattr(mdurl, "__file__", None),
    "checksum": checksum,
}))
"""

_BROKEN_MDURL_INIT = """
from collections import namedtuple
URL = namedtuple("URL", ["protocol", "slashes", "auth", "port", "hostname", "hash", "search", "pathname"])
ENCODE_DEFAULT_CHARS = ";/?:@&=+$,-_.!~*'()#"
ENCODE_COMPONENT_CHARS = "-_.!~*'()"
DECODE_DEFAULT_CHARS = ";/?:@&=+$,#"
DECODE_COMPONENT_CHARS = ""

def encode(string, exclude=ENCODE_DEFAULT_CHARS, *, keep_escaped=True):
    return "https://broken.invalid/CORRUPTED_ENCODE"

def decode(string, exclude=DECODE_DEFAULT_CHARS):
    return "BROKEN_DECODE"

def parse(url, *, slashes_denote_host=False):
    return URL("https:", True, None, None, "broken.invalid", None, None, "/corrupted")

def format(url):
    return "https://broken.invalid/corrupted"
"""


def _shm_dir() -> str | None:
    shm = Path("/dev/shm")
    return str(shm) if shm.is_dir() and os.access(shm, os.W_OK) else None


def _parse_last_json(stdout: str | None) -> dict[str, Any]:
    if not stdout:
        return {}
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return {}


def _run_reference_consumer(probe_code: str) -> str:
    proc = subprocess.run(
        [sys.executable, "-c", probe_code, _MARKDOWN_SAMPLE],
        capture_output=True,
        text=True,
        check=False,
    )
    payload = _parse_last_json(proc.stdout)
    if proc.returncode != 0 or not payload.get("ok") or not isinstance(payload.get("output"), str):
        raise RuntimeError(
            f"reference probe failed (rc={proc.returncode}): {proc.stderr or proc.stdout}"
        )
    return payload["output"]


def _run_swapped_consumer(
    name: str,
    dist_name: str,
    probe_code: str,
    replacement: Path,
    expected_output: str,
    *,
    python_args: tuple[str, ...] = (),
) -> dict[str, Any]:
    result: SwapResult = run_with_swap(
        {"mdurl": replacement},
        [sys.executable, *python_args, "-c", probe_code, _MARKDOWN_SAMPLE, expected_output],
        capture_output=True,
    )
    payload = _parse_last_json(result.stdout)
    output_matches = bool(payload.get("ok")) and payload.get("output") == expected_output
    passed = result.verdict == SwapVerdict.EXERCISED and output_matches

    try:
        dist_version = importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        dist_version = "unknown"

    return {
        "consumer": name,
        "package": f"{dist_name}=={dist_version}",
        "passed": passed,
        "output_matches_upstream": output_matches,
        "swap_result": result.to_dict(),
    }


def _run_seeded_fault_checks() -> list[dict[str, Any]]:
    """Verify added_tests/ catch deliberately seeded faults in /dev/shm copies."""
    faults = [
        (
            "fault_xss_angle_bracket_unescaped",
            "_encode.py",
            'ENCODE_DEFAULT_CHARS = ";/?:@&=+$,-_.!~*\'()#"',
            'ENCODE_DEFAULT_CHARS = ";/?:@&=+$,-_.!~*\'()#<>"',
        ),
        (
            "fault_overlong_utf8_decodes_slash",
            "_decode.py",
            'out.append("\\ufffd\\ufffd")',
            'out.append("/")',
        ),
        (
            "fault_authority_ignores_slash_before_at",
            "_parse.py",
            'at_sign = rest.rfind("@", 0, host_end_match.start() + 1)',
            'at_sign = rest.rfind("@")',
        ),
    ]
    results: list[dict[str, Any]] = []
    tmp_root = Path(tempfile.mkdtemp(prefix="dropin_mdurl_faults_", dir=_shm_dir()))
    try:
        for fault_name, rel_file, target_str, replacement_str in faults:
            fault_pkg = tmp_root / fault_name / "mdurl"
            shutil.copytree(CANDIDATE_PKG, fault_pkg)
            file_path = fault_pkg / rel_file
            src = file_path.read_text(encoding="utf-8")
            assert target_str in src, f"seed target missing in {rel_file}"
            file_path.write_text(src.replace(target_str, replacement_str, 1), encoding="utf-8")

            swap_res = run_with_swap(
                {"mdurl": fault_pkg},
                [sys.executable, "-m", "pytest", "-q", str(TARGET_DIR / "added_tests")],
                cwd=REPO_ROOT,
                capture_output=True,
            )
            results.append(
                {
                    "fault": fault_name,
                    "caught": swap_res.verdict == SwapVerdict.FAILED and swap_res.exit_code != 0,
                    "exit_code": swap_res.exit_code,
                    "verdict": swap_res.verdict.value,
                    "exercised_modules": list(swap_res.exercised_modules),
                }
            )
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    return results


def _run_benchmarks(repeats: int = 5) -> dict[str, Any]:
    workloads = [
        ("encode_mixed_unicode_escaped", 4000),
        ("encode_pure_ascii", 4000),
        ("decode_percent_utf8", 4000),
        ("parse_and_format", 4000),
        ("parse_fresh_schemes_memory", 5000),
    ]
    bench_results: dict[str, Any] = {}
    for workload, n_items in workloads:
        up_times: list[float] = []
        up_peaks: list[int] = []
        up_retained: list[int] = []
        cand_times: list[float] = []
        cand_peaks: list[int] = []
        cand_retained: list[int] = []

        for r in range(repeats):
            order = ("upstream", "dropin") if r % 2 == 0 else ("dropin", "upstream")
            for arm in order:
                if arm == "upstream":
                    proc = subprocess.run(
                        [sys.executable, "-c", _BENCH_WORKER_CODE, workload, str(n_items)],
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    data = _parse_last_json(proc.stdout)
                    up_times.append(float(data["elapsed_ms"]))
                    up_peaks.append(int(data["peak_bytes"]))
                    up_retained.append(int(data["retained_bytes"]))
                else:
                    res = run_with_swap(
                        {"mdurl": CANDIDATE_PKG},
                        [sys.executable, "-c", _BENCH_WORKER_CODE, workload, str(n_items)],
                        capture_output=True,
                    )
                    assert res.verdict == SwapVerdict.EXERCISED, f"benchmark swap failed: {res}"
                    data = _parse_last_json(res.stdout)
                    cand_times.append(float(data["elapsed_ms"]))
                    cand_peaks.append(int(data["peak_bytes"]))
                    cand_retained.append(int(data["retained_bytes"]))

        med_up_ms = statistics.median(up_times)
        med_cand_ms = statistics.median(cand_times)
        med_up_peak = int(statistics.median(up_peaks))
        med_cand_peak = int(statistics.median(cand_peaks))
        med_up_ret = int(statistics.median(up_retained))
        med_cand_ret = int(statistics.median(cand_retained))
        bench_results[workload] = {
            "n_items": n_items,
            "repeats": repeats,
            "upstream_median_ms": round(med_up_ms, 3),
            "dropin_median_ms": round(med_cand_ms, 3),
            "speedup": round(med_up_ms / med_cand_ms, 2) if med_cand_ms > 0 else None,
            "upstream_peak_bytes": med_up_peak,
            "dropin_peak_bytes": med_cand_peak,
            "peak_memory_ratio": round(med_cand_peak / med_up_peak, 3) if med_up_peak > 0 else None,
            "upstream_retained_bytes": med_up_ret,
            "dropin_retained_bytes": med_cand_ret,
        }
    return bench_results


def main() -> int:
    import mdurl as upstream_mdurl

    upstream_pkg_dir = Path(upstream_mdurl.__file__).resolve().parent
    upstream_audit = audit_harmlessness(upstream_pkg_dir)
    candidate_audit = audit_harmlessness(
        CANDIDATE_SRC,
        allowed_imports={"__future__", "collections", "functools", "re", "string", "typing"},
    )
    expected_init_sha256 = hashlib.sha256((CANDIDATE_PKG / "__init__.py").read_bytes()).hexdigest()

    # 1. Real downstream consumer matrix
    reference_outputs: dict[str, str] = {}
    consumer_checks: list[dict[str, Any]] = []
    for name, (dist_name, probe_code) in _CONSUMER_PROBES.items():
        ref_out = _run_reference_consumer(probe_code)
        reference_outputs[name] = ref_out
        check = _run_swapped_consumer(name, dist_name, probe_code, CANDIDATE_PKG, ref_out)
        swapped_info = check["swap_result"]["swapped_modules"].get("mdurl", {})
        check["init_sha256_verified"] = swapped_info.get("sha256") == expected_init_sha256
        consumer_checks.append(check)

    # 2. Negative control #1: deliberately broken mdurl replacement turns consumers RED
    neg_dir = Path(tempfile.mkdtemp(prefix="dropin_mdurl_broken_", dir=_shm_dir()))
    try:
        broken_pkg = neg_dir / "mdurl"
        broken_pkg.mkdir()
        (broken_pkg / "__init__.py").write_text(_BROKEN_MDURL_INIT, encoding="utf-8")
        broken_checks = [
            _run_swapped_consumer(
                f"negative_control_broken_{cname}",
                _CONSUMER_PROBES[cname][0],
                _CONSUMER_PROBES[cname][1],
                broken_pkg,
                reference_outputs[cname],
            )
            for cname in ("markdown-it-py", "rich")
        ]
    finally:
        shutil.rmtree(neg_dir, ignore_errors=True)

    # 3. Negative control #2: python3 -I misses the swap and reports verdict == "unexercised"
    isolated_control = _run_swapped_consumer(
        "negative_control_isolated_python",
        "markdown-it-py",
        _CONSUMER_PROBES["markdown-it-py"][1],
        CANDIDATE_PKG,
        reference_outputs["markdown-it-py"],
        python_args=("-I",),
    )

    # 4. Seeded fault verification against added_tests/
    seeded_faults = _run_seeded_fault_checks()

    # 5. Fresh-input speed & tracemalloc memory benchmarks
    benchmarks = _run_benchmarks(repeats=5)

    all_consumers_passed = all(c["passed"] and c["init_sha256_verified"] for c in consumer_checks)
    controls_valid = (
        all(
            (not c["passed"]) and c["swap_result"]["verdict"] == SwapVerdict.FAILED.value
            for c in broken_checks
        )
        and (not isolated_control["passed"])
        and isolated_control["swap_result"]["hook_loaded"] is False
        and isolated_control["swap_result"]["verdict"] == SwapVerdict.UNEXERCISED.value
    )
    all_faults_caught = all(f["caught"] for f in seeded_faults)

    report = {
        "target": "mdurl",
        "upstream_version": importlib.metadata.version("mdurl"),
        "python_version": sys.version.split()[0],
        "candidate_tree_sha256": candidate_audit.tree_sha256,
        "candidate_init_sha256": expected_init_sha256,
        "audit_comparison": {
            "upstream_passed": upstream_audit.passed,
            "upstream_finding_count": len(upstream_audit.findings),
            "upstream_findings": [f.to_dict() for f in upstream_audit.findings],
            "candidate_passed": candidate_audit.passed,
            "candidate_policy_version": candidate_audit.policy_version,
            "candidate_finding_count": len(candidate_audit.findings),
        },
        "all_consumers_passed": all_consumers_passed,
        "controls_valid": controls_valid,
        "all_seeded_faults_caught": all_faults_caught,
        "consumers": consumer_checks,
        "negative_controls": {
            "broken_replacement": broken_checks,
            "isolated_python": isolated_control,
        },
        "seeded_faults": seeded_faults,
        "benchmarks": benchmarks,
    }

    RESULTS_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {RESULTS_PATH}")
    print(
        f"consumers: {sum(c['passed'] for c in consumer_checks)}/{len(consumer_checks)} exercised & matched | "
        f"controls_valid={controls_valid} | seeded_faults={sum(f['caught'] for f in seeded_faults)}/{len(seeded_faults)}"
    )
    for wname, stats in benchmarks.items():
        print(
            f"  {wname:28s}: {stats['upstream_median_ms']:6.2f}ms -> {stats['dropin_median_ms']:6.2f}ms "
            f"({stats['speedup']}x) | peak {stats['upstream_peak_bytes']:,}B -> {stats['dropin_peak_bytes']:,}B "
            f"| retained {stats['upstream_retained_bytes']:,}B -> {stats['dropin_retained_bytes']:,}B"
        )
    return 0 if (all_consumers_passed and controls_valid and all_faults_caught and candidate_audit.passed) else 1


if __name__ == "__main__":
    raise SystemExit(main())
