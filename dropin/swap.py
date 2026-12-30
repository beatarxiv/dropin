"""Transparent subprocess module swapping via ephemeral /dev/shm sitecustomize hooks."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

SWAP_STAGE_PREFIX = "dropin_swap_"
SWAP_UNEXERCISED_EXIT_CODE = 3


class SwapKind(str, Enum):
    FILE = "file"
    PACKAGE_DIR = "package_dir"
    MODULE = "module"


class SwapVerdict(str, Enum):
    EXERCISED = "exercised"
    UNEXERCISED = "unexercised"
    FAILED = "failed"


@dataclass(frozen=True)
class SwapTarget:
    original: str
    replacement: str
    kind: SwapKind
    resolved_path: Path | None = None


@dataclass(frozen=True)
class SwappedModuleInfo:
    name: str
    resolved_file: str | None
    sha256: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "resolved_file": self.resolved_file,
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class SwapResult:
    exit_code: int
    hook_loaded: bool
    swapped_modules: dict[str, SwappedModuleInfo]
    exercised_modules: tuple[str, ...]
    unexercised_modules: tuple[str, ...]
    verdict: SwapVerdict
    stdout: str | None = None
    stderr: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and self.verdict == SwapVerdict.EXERCISED

    def to_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "hook_loaded": self.hook_loaded,
            "swapped_modules": {k: v.to_dict() for k, v in self.swapped_modules.items()},
            "exercised_modules": list(self.exercised_modules),
            "unexercised_modules": list(self.unexercised_modules),
            "verdict": self.verdict.value,
        }


def _is_valid_dotted_name(name: str) -> bool:
    parts = name.split(".")
    return bool(name) and all(part.isidentifier() for part in parts)


def _find_module_spec(module_name: str, extra_paths: Sequence[str] = ()) -> Any:
    if not extra_paths:
        try:
            return importlib.util.find_spec(module_name)
        except (ModuleNotFoundError, ValueError):
            return None

    original_sys_path = list(sys.path)
    try:
        sys.path[:0] = list(extra_paths)
        return importlib.util.find_spec(module_name)
    except (ModuleNotFoundError, ValueError):
        return None
    finally:
        sys.path[:] = original_sys_path


def resolve_swap_target(
    original: str,
    replacement: Path | str,
    *,
    search_paths: Sequence[str] = (),
    verify_module: bool = True,
) -> SwapTarget:
    """Validate and classify a module swap mapping, failing loud on missing targets."""
    if not _is_valid_dotted_name(original):
        raise ValueError(f"invalid original module name: {original!r}")

    if isinstance(replacement, Path):
        return _resolve_path_target(original, replacement)

    if not replacement:
        raise ValueError(f"empty replacement for {original!r}")

    looks_like_path = (
        "/" in replacement
        or os.sep in replacement
        or replacement.endswith(".py")
        or replacement.startswith(".")
    )
    candidate_path = Path(replacement)
    if looks_like_path or candidate_path.exists():
        return _resolve_path_target(original, candidate_path)

    if not _is_valid_dotted_name(replacement):
        raise ValueError(
            f"replacement {replacement!r} is neither an existing path nor a valid dotted module name"
        )
    if verify_module and _find_module_spec(replacement, search_paths) is None:
        raise ModuleNotFoundError(
            f"replacement module does not exist: {replacement!r}",
            name=replacement,
        )
    return SwapTarget(
        original=original,
        replacement=replacement,
        kind=SwapKind.MODULE,
        resolved_path=None,
    )


def _resolve_path_target(original: str, path: Path) -> SwapTarget:
    resolved = path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"replacement path does not exist: {path}")
    if resolved.is_dir():
        init_file = resolved / "__init__.py"
        if not init_file.is_file():
            raise ValueError(f"replacement package directory is missing __init__.py: {resolved}")
        return SwapTarget(
            original=original,
            replacement=str(resolved),
            kind=SwapKind.PACKAGE_DIR,
            resolved_path=resolved,
        )
    if resolved.is_file():
        return SwapTarget(
            original=original,
            replacement=str(resolved),
            kind=SwapKind.FILE,
            resolved_path=resolved,
        )
    raise ValueError(f"unsupported replacement path: {resolved}")


def parse_swap_spec(spec: str) -> tuple[str, str]:
    """Parse an '<orig>=<replacement>' CLI mapping specification."""
    if "=" not in spec:
        raise ValueError(f"swap mapping must have the form '<orig>=<replacement>', got {spec!r}")
    original, replacement = spec.split("=", 1)
    original = original.strip()
    replacement = replacement.strip()
    if not original or not replacement:
        raise ValueError(f"swap mapping must have non-empty sides, got {spec!r}")
    return (original, replacement)


def _render_sitecustomize(targets: list[SwapTarget], telemetry_path: Path) -> str:
    swap_table: dict[str, tuple[str, str]] = {
        target.original: (target.kind.value, target.replacement)
        for target in targets
    }
    return f"""# Auto-generated by dropin.swap for a single subprocess.
import hashlib as _dropin_hashlib
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import json as _dropin_json
import os
import sys

_SWAP_MAP = {swap_table!r}
_TELEMETRY_PATH = {str(telemetry_path)!r}
_sha256 = _dropin_hashlib.sha256
_json_dumps = _dropin_json.dumps
_json_loads = _dropin_json.loads

_BOOTSTRAP_KEEP = frozenset({{
    "builtins",
    "importlib",
    "importlib.abc",
    "importlib.machinery",
    "importlib.util",
    "os",
    "site",
    "sitecustomize",
    "sys",
}})

_EXERCISED = set()
_SWAPPED_INFO = {{}}


def _file_sha256(path):
    if not path or not os.path.isfile(path):
        return None
    h = _sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _flush_telemetry():
    merged_exercised = set(_EXERCISED)
    merged_swapped = dict(_SWAPPED_INFO)
    try:
        with open(_TELEMETRY_PATH, "r", encoding="utf-8") as fh:
            existing = _json_loads(fh.read())
        merged_exercised.update(existing.get("exercised_modules", []))
        for k, v in existing.get("swapped_modules", {{}}).items():
            merged_swapped.setdefault(k, v)
    except Exception:
        pass

    payload = {{
        "hook_loaded": True,
        "configured_targets": sorted(_SWAP_MAP.keys()),
        "exercised_modules": sorted(merged_exercised),
        "swapped_modules": merged_swapped,
    }}
    tmp_path = f"{{_TELEMETRY_PATH}}.{{os.getpid()}}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(_json_dumps(payload))
    os.replace(tmp_path, _TELEMETRY_PATH)


def _record_swap(orig_key, module):
    raw_file = getattr(module, "__file__", None)
    resolved_file = os.path.abspath(raw_file) if isinstance(raw_file, str) else None
    digest = _file_sha256(resolved_file)
    mod_name = getattr(module, "__name__", orig_key)
    info = {{
        "name": mod_name,
        "resolved_file": resolved_file,
        "sha256": digest,
    }}
    _SWAPPED_INFO[mod_name] = info
    if orig_key not in _SWAPPED_INFO:
        _SWAPPED_INFO[orig_key] = info
    _EXERCISED.add(orig_key)
    _flush_telemetry()


class _TelemetryLoader(importlib.abc.Loader):
    def __init__(self, orig_key, inner_loader):
        self._orig_key = orig_key
        self._inner = inner_loader

    def create_module(self, spec):
        if hasattr(self._inner, "create_module"):
            return self._inner.create_module(spec)
        return None

    def exec_module(self, module):
        self._inner.exec_module(module)
        _record_swap(self._orig_key, module)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, target_name, active):
        self._target_name = target_name
        self._active = active

    def create_module(self, spec):
        self._active.add(spec.name)
        self._active.add(self._target_name)
        try:
            return importlib.import_module(self._target_name)
        finally:
            self._active.discard(spec.name)
            self._active.discard(self._target_name)

    def exec_module(self, module):
        return None


class _DropinSwapFinder(importlib.abc.MetaPathFinder):
    def __init__(self, swap_map):
        self._swap_map = swap_map
        self._sorted_keys = sorted(swap_map.keys(), key=len, reverse=True)
        self._active = set()

    def _match(self, fullname):
        for orig in self._sorted_keys:
            if fullname == orig or fullname.startswith(orig + "."):
                return orig, self._swap_map[orig]
        return None, None

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self._active:
            return None
        orig, entry = self._match(fullname)
        if orig is None:
            return None

        kind, replacement = entry
        if kind == "file":
            if fullname != orig:
                raise ModuleNotFoundError(
                    f"No module named {{fullname!r}} (swapped {{orig!r}} is a single file)",
                    name=fullname,
                )
            if not os.path.isfile(replacement):
                raise FileNotFoundError(
                    f"dropin swap replacement file does not exist: {{replacement!r}}"
                )
            spec = importlib.util.spec_from_file_location(fullname, replacement)
            if spec is None or spec.loader is None:
                raise ModuleNotFoundError(
                    f"dropin swap failed to load {{fullname!r}} from {{replacement!r}}",
                    name=fullname,
                )
            spec.loader = _TelemetryLoader(orig, spec.loader)
            return spec

        if kind == "package_dir":
            if fullname == orig:
                init_py = os.path.join(replacement, "__init__.py")
                if not os.path.isfile(init_py):
                    raise FileNotFoundError(
                        f"dropin swap replacement package missing __init__.py: {{replacement!r}}"
                    )
                spec = importlib.util.spec_from_file_location(
                    fullname,
                    init_py,
                    submodule_search_locations=[replacement],
                )
                if spec is None or spec.loader is None:
                    raise ModuleNotFoundError(
                        f"dropin swap failed to load package {{fullname!r}}",
                        name=fullname,
                    )
                spec.loader = _TelemetryLoader(orig, spec.loader)
                return spec

            rel_parts = fullname[len(orig) + 1:].split(".")
            candidate_pkg = os.path.join(replacement, *rel_parts, "__init__.py")
            if os.path.isfile(candidate_pkg):
                spec = importlib.util.spec_from_file_location(
                    fullname,
                    candidate_pkg,
                    submodule_search_locations=[os.path.dirname(candidate_pkg)],
                )
                spec.loader = _TelemetryLoader(orig, spec.loader)
                return spec
            candidate_mod = os.path.join(replacement, *rel_parts) + ".py"
            if os.path.isfile(candidate_mod):
                spec = importlib.util.spec_from_file_location(fullname, candidate_mod)
                spec.loader = _TelemetryLoader(orig, spec.loader)
                return spec
            raise ModuleNotFoundError(
                f"No module named {{fullname!r}} in swapped package {{replacement!r}}",
                name=fullname,
            )

        if kind == "module":
            suffix = fullname[len(orig):]
            target_name = replacement + suffix
            self._active.add(fullname)
            self._active.add(target_name)
            try:
                try:
                    target_spec = importlib.util.find_spec(target_name)
                except (ModuleNotFoundError, ValueError):
                    target_spec = None
            finally:
                self._active.discard(fullname)
                self._active.discard(target_name)
            if target_spec is None:
                raise ModuleNotFoundError(
                    f"dropin swap failed: replacement module {{target_name!r}} for {{fullname!r}} does not exist",
                    name=target_name,
                )
            is_pkg = target_spec.submodule_search_locations is not None
            spec = importlib.machinery.ModuleSpec(
                name=fullname,
                loader=_TelemetryLoader(orig, _AliasLoader(target_name, self._active)),
                is_package=is_pkg,
            )
            if is_pkg:
                spec.submodule_search_locations = list(target_spec.submodule_search_locations)
            return spec

        return None


_flush_telemetry()

for _orig in _SWAP_MAP:
    for _loaded in list(sys.modules):
        if _loaded in _BOOTSTRAP_KEEP:
            continue
        if _loaded == _orig or _loaded.startswith(_orig + "."):
            sys.modules.pop(_loaded, None)

sys.meta_path.insert(0, _DropinSwapFinder(_SWAP_MAP))

# Remove our ephemeral staging directory from sys.path and chain any pre-existing
# host sitecustomize.py so dropin never shadows host site initialization.
_self_file = os.path.abspath(__file__)
_self_dir = os.path.dirname(_self_file)
sys.path[:] = [
    _entry for _entry in sys.path
    if not _entry or os.path.abspath(_entry) != _self_dir
]
_host_spec = importlib.machinery.PathFinder.find_spec("sitecustomize", sys.path)
if _host_spec is not None and _host_spec.loader is not None:
    _host_origin = getattr(_host_spec, "origin", None)
    if not _host_origin or os.path.abspath(_host_origin) != _self_file:
        _host_mod = importlib.util.module_from_spec(_host_spec)
        sys.modules["sitecustomize"] = _host_mod
        _host_spec.loader.exec_module(_host_mod)
"""


def _staging_base_dir() -> str | None:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return str(shm)
    return None


def _collect_search_paths(
    *,
    cwd: Path | str | None,
    child_env: Mapping[str, str],
) -> list[str]:
    paths: list[str] = []
    if cwd is not None:
        paths.append(str(Path(cwd).resolve()))
    pypath = child_env.get("PYTHONPATH", "")
    if pypath:
        paths.extend(p for p in pypath.split(os.pathsep) if p)
    return paths


def _read_telemetry(
    telemetry_path: Path,
    configured_originals: Sequence[str],
    exit_code: int,
    *,
    stdout: str | None = None,
    stderr: str | None = None,
) -> SwapResult:
    hook_loaded = False
    exercised_set: set[str] = set()
    swapped_modules: dict[str, SwappedModuleInfo] = {}

    if telemetry_path.is_file():
        try:
            payload = json.loads(telemetry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        hook_loaded = bool(payload.get("hook_loaded", False))
        exercised_set = {str(item) for item in payload.get("exercised_modules", [])}
        raw_swapped = payload.get("swapped_modules", {})
        if isinstance(raw_swapped, dict):
            for mod_name, info in raw_swapped.items():
                if isinstance(info, dict):
                    swapped_modules[str(mod_name)] = SwappedModuleInfo(
                        name=str(info.get("name", mod_name)),
                        resolved_file=info.get("resolved_file"),
                        sha256=info.get("sha256"),
                    )

    exercised = tuple(sorted(orig for orig in configured_originals if orig in exercised_set))
    unexercised = tuple(sorted(orig for orig in configured_originals if orig not in exercised_set))

    if exit_code != 0:
        verdict = SwapVerdict.FAILED
    elif not hook_loaded or unexercised:
        verdict = SwapVerdict.UNEXERCISED
    else:
        verdict = SwapVerdict.EXERCISED

    return SwapResult(
        exit_code=exit_code,
        hook_loaded=hook_loaded,
        swapped_modules=swapped_modules,
        exercised_modules=exercised,
        unexercised_modules=unexercised,
        verdict=verdict,
        stdout=stdout,
        stderr=stderr,
    )


def run_with_swap(
    mappings: Mapping[str, Path | str],
    command: list[str],
    *,
    cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    capture_output: bool = False,
    timeout: float | None = None,
) -> SwapResult:
    """Run ``command`` with transparent import-hook swaps and telemetry proof in /dev/shm."""
    if not mappings:
        raise ValueError("at least one module mapping is required")
    if not command:
        raise ValueError("command must not be empty")

    child_env = dict(os.environ if env is None else env)
    search_paths = _collect_search_paths(cwd=cwd, child_env=child_env)
    targets = [
        resolve_swap_target(orig, repl, search_paths=search_paths)
        for orig, repl in mappings.items()
    ]

    staging_dir = Path(tempfile.mkdtemp(prefix=SWAP_STAGE_PREFIX, dir=_staging_base_dir()))
    try:
        telemetry_path = staging_dir / "telemetry.json"
        sitecustomize_path = staging_dir / "sitecustomize.py"
        sitecustomize_path.write_text(
            _render_sitecustomize(targets, telemetry_path),
            encoding="utf-8",
        )

        existing_pythonpath = child_env.get("PYTHONPATH", "")
        child_env["PYTHONPATH"] = (
            f"{staging_dir}{os.pathsep}{existing_pythonpath}"
            if existing_pythonpath
            else str(staging_dir)
        )

        completed = subprocess.run(
            command,
            cwd=str(cwd) if cwd is not None else None,
            env=child_env,
            capture_output=capture_output,
            text=capture_output,
            timeout=timeout,
            check=False,
        )
        return _read_telemetry(
            telemetry_path,
            list(mappings.keys()),
            completed.returncode,
            stdout=completed.stdout if capture_output else None,
            stderr=completed.stderr if capture_output else None,
        )
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
