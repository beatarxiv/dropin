"""Target scaffolding, provenance metadata, waivers, and activation checks for dropin."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

from .vetting import HARMLESSNESS_PROFILE_PURE

TARGET_SCHEMA = "dropin-target/1"
WAIVERS_SCHEMA = "dropin-waivers/1"
MAINTAINER_NAME = "Alexander Richard Towell"
MAINTAINER_EMAIL = "lex@metafunctor.com"
DROPIN_REPO_URL = "https://github.com/beatarxiv/dropin"
KENOSIS_REPO_URL = "https://github.com/beatarxiv/kenosis"
DEFAULT_REQUIRES_PYTHON = ">=3.10"
_TARGET_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
_PEP440_PUBLIC_RE = re.compile(r"(\d+!)?\d+(\.\d+)*((a|b|rc)\d+)?(\.post\d+)?(\.dev\d+)?")
_PYTHON_VERSIONS_RE = re.compile(r"((^|, *)(~=|[=!<>]=|<|>) *\d+(\.\d+)*(\.\*)?)+")
_SPDX_EXPRESSION_RE = re.compile(r"[A-Za-z0-9.+() -]+")
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


class TargetStatus(str, Enum):
    DRAFT = "draft"
    ACTIVE = "active"


@dataclass(frozen=True)
class SwapCheckSpec:
    name: str
    mappings: dict[str, str]
    command: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mappings": dict(self.mappings),
            "command": list(self.command),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SwapCheckSpec:
        if not isinstance(data, Mapping):
            raise ValueError("swap_checks entry must be a JSON object")
        name = str(data.get("name", "")).strip()
        if not name:
            raise ValueError("swap_checks entry requires non-empty 'name'")
        raw_mappings = data.get("mappings")
        if not isinstance(raw_mappings, Mapping) or not raw_mappings:
            raise ValueError(f"swap_check {name!r} requires non-empty 'mappings' object")
        mappings: dict[str, str] = {}
        for orig, repl in raw_mappings.items():
            orig_s = str(orig).strip()
            repl_s = str(repl).strip()
            if not orig_s or not repl_s:
                raise ValueError(f"swap_check {name!r} has empty mapping key or value")
            mappings[orig_s] = repl_s
        raw_command = data.get("command")
        if (
            not isinstance(raw_command, list)
            or not raw_command
            or not all(isinstance(part, str) and part for part in raw_command)
        ):
            raise ValueError(f"swap_check {name!r} requires non-empty string list 'command'")
        return cls(name=name, mappings=mappings, command=tuple(raw_command))


@dataclass(frozen=True)
class WaiverEntry:
    test_id: str
    reason: str
    replacement_test: str
    auditor: str
    audited_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "test_id": self.test_id,
            "reason": self.reason,
            "replacement_test": self.replacement_test,
            "auditor": self.auditor,
            "audited_at_utc": self.audited_at_utc,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WaiverEntry:
        if not isinstance(data, Mapping):
            raise ValueError("waiver entry must be a JSON object")
        fields: dict[str, str] = {}
        for key in ("test_id", "reason", "replacement_test", "auditor", "audited_at_utc"):
            raw = data.get(key)
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError(f"waiver entry requires non-empty string field {key!r}")
            fields[key] = raw.strip()
        return cls(**fields)


@dataclass(frozen=True)
class WaiversFile:
    waivers: tuple[WaiverEntry, ...] = ()
    schema: str = WAIVERS_SCHEMA

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "waivers": [entry.to_dict() for entry in self.waivers],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent) + "\n"

    @classmethod
    def from_raw(cls, raw: Any) -> WaiversFile:
        if isinstance(raw, list):
            # Backward compatibility with legacy list-only waivers.json (e.g. early pilots).
            entries = tuple(WaiverEntry.from_dict(item) for item in raw)
            return cls(waivers=entries, schema=WAIVERS_SCHEMA)
        if not isinstance(raw, Mapping):
            raise ValueError("waivers.json must be a dropin-waivers/1 JSON object")
        schema = raw.get("schema")
        if schema != WAIVERS_SCHEMA:
            raise ValueError(f"unsupported waivers schema: {schema!r} (expected {WAIVERS_SCHEMA!r})")
        raw_list = raw.get("waivers")
        if not isinstance(raw_list, list):
            raise ValueError("waivers.json 'waivers' field must be a list")
        entries = tuple(WaiverEntry.from_dict(item) for item in raw_list)
        return cls(waivers=entries, schema=WAIVERS_SCHEMA)


def load_waivers(path: Path | str) -> WaiversFile:
    """Load and strictly validate a target's ``waivers.json``."""
    waivers_path = Path(path)
    if not waivers_path.is_file():
        raise FileNotFoundError(f"waivers file not found: {waivers_path}")
    try:
        raw = json.loads(waivers_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid waivers.json: {exc}") from exc
    return WaiversFile.from_raw(raw)


def _normalize_distribution(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()  # PEP 503


def _derive_package_name(name: str) -> str:
    candidate = name.replace("-", "_")
    if not candidate.isidentifier():
        raise ValueError(
            f"cannot derive a valid Python package_name from target name {name!r}; "
            "pass package_name explicitly"
        )
    return candidate


def _parse_optional(value: Any, *, field: str, pattern: re.Pattern[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not pattern.fullmatch(value.strip()):
        raise ValueError(f"invalid target {field!r}: {value!r}")
    return value.strip()


def _normalize_allowed_imports(
    allowed_imports: Iterable[str] | None,
) -> tuple[str, ...] | None:
    if allowed_imports is None:
        return None
    cleaned: set[str] = set()
    for item in allowed_imports:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"invalid allowed_imports entry: {item!r}")
        cleaned.add(item.strip())
    return tuple(sorted(cleaned))


@dataclass(frozen=True)
class TargetSpec:
    name: str
    source: str
    from_kenosis: str | None
    created_at_utc: str
    status: TargetStatus = TargetStatus.DRAFT
    schema: str = TARGET_SCHEMA
    package_name: str = ""
    oracle: str = ""
    upstream_version: str | None = None
    license: str | None = None
    requires_python: str = DEFAULT_REQUIRES_PYTHON
    harmlessness_profile: str = HARMLESSNESS_PROFILE_PURE
    allowed_imports: tuple[str, ...] | None = None
    swap_checks: tuple[SwapCheckSpec, ...] = ()

    def __post_init__(self) -> None:
        if not self.package_name:
            object.__setattr__(self, "package_name", _derive_package_name(self.name))
        if not self.oracle:
            object.__setattr__(self, "oracle", self.source)

    def uses_upstream_name(self, distribution_name: str) -> bool:
        """Whether pip would take a package with this name for upstream's. Targets have its name."""
        return _normalize_distribution(distribution_name) == _normalize_distribution(self.name)

    def package_version(self, tree_sha256: str | None = None) -> str:
        """Version of the package built from this target, based on upstream's when it is recorded.

        ``+dropin`` shows that it is not upstream's own release. An exported package also gets the
        start of its source digest. pip keeps an installed package if the new one has the same
        version, so without the digest it would never install a fix.
        """
        version = f"{self.upstream_version or '0.1.0'}+dropin"
        if tree_sha256 is None:
            return version
        digest = tree_sha256[:8]
        # PEP 440 reads an all-digit segment as a number, so pip would show 00012345 as 12345.
        return f"{version}.{int(digest) if digest.isdigit() else digest}"

    @property
    def kenosis_url(self) -> str | None:
        """Public page of the Kenosis library this target started from."""
        if self.from_kenosis is None:
            return None
        return f"{KENOSIS_REPO_URL}/tree/main/libraries/{self.from_kenosis}"

    def to_dict(self) -> dict[str, Any]:
        status_value = self.status.value if isinstance(self.status, TargetStatus) else str(self.status)
        return {
            "schema": self.schema,
            "name": self.name,
            "package_name": self.package_name,
            "source": self.source,
            "oracle": self.oracle,
            "upstream_version": self.upstream_version,
            "license": self.license,
            "requires_python": self.requires_python,
            "harmlessness_profile": self.harmlessness_profile,
            "allowed_imports": list(self.allowed_imports) if self.allowed_imports is not None else None,
            "swap_checks": [check.to_dict() for check in self.swap_checks],
            "from_kenosis": self.from_kenosis,
            "created_at_utc": self.created_at_utc,
            "status": status_value,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TargetSpec:
        if not isinstance(data, Mapping):
            raise ValueError("target.json must contain a JSON object")
        schema = str(data.get("schema", TARGET_SCHEMA))
        if schema != TARGET_SCHEMA:
            raise ValueError(f"unsupported target schema: {schema!r} (expected {TARGET_SCHEMA!r})")
        name = str(data.get("name", "")).strip()
        if not name or not _TARGET_NAME_RE.match(name):
            raise ValueError(f"invalid target name: {name!r}")
        source = str(data.get("source", "")).strip()
        if not source:
            raise ValueError("target 'source' must not be empty")
        raw_pkg = data.get("package_name")
        package_name = str(raw_pkg).strip() if raw_pkg is not None else _derive_package_name(name)
        if not package_name.isidentifier():
            raise ValueError(f"invalid package_name: {package_name!r}")
        raw_oracle = data.get("oracle")
        oracle = str(raw_oracle).strip() if raw_oracle is not None and str(raw_oracle).strip() else source
        upstream_version = _parse_optional(
            data.get("upstream_version"), field="upstream_version", pattern=_PEP440_PUBLIC_RE
        )
        license_id = _parse_optional(
            data.get("license"), field="license", pattern=_SPDX_EXPRESSION_RE
        )
        requires_python = _parse_optional(
            data.get("requires_python"), field="requires_python", pattern=_PYTHON_VERSIONS_RE
        )
        profile = str(data.get("harmlessness_profile", HARMLESSNESS_PROFILE_PURE)).strip()
        if profile != HARMLESSNESS_PROFILE_PURE:
            raise ValueError(
                f"unsupported harmlessness_profile {profile!r}; v1 supports only {HARMLESSNESS_PROFILE_PURE!r}"
            )
        raw_allowed = data.get("allowed_imports")
        if raw_allowed is not None and not isinstance(raw_allowed, list):
            raise ValueError("target 'allowed_imports' must be a list of strings or null")
        allowed_imports = _normalize_allowed_imports(raw_allowed)
        raw_checks = data.get("swap_checks", [])
        if not isinstance(raw_checks, list):
            raise ValueError("target 'swap_checks' must be a list")
        swap_checks = tuple(SwapCheckSpec.from_dict(item) for item in raw_checks)
        raw_status = data.get("status", TargetStatus.DRAFT.value)
        try:
            status = TargetStatus(raw_status)
        except ValueError as exc:
            raise ValueError(f"invalid target status: {raw_status!r}") from exc
        created_at = str(data.get("created_at_utc", "")).strip()
        if not created_at:
            raise ValueError("target 'created_at_utc' must not be empty")
        return cls(
            schema=schema,
            name=name,
            package_name=package_name,
            source=source,
            oracle=oracle,
            upstream_version=upstream_version,
            license=license_id,
            requires_python=requires_python or DEFAULT_REQUIRES_PYTHON,
            harmlessness_profile=profile,
            allowed_imports=allowed_imports,
            swap_checks=swap_checks,
            from_kenosis=_parse_optional(
                data.get("from_kenosis"), field="from_kenosis", pattern=_TARGET_NAME_RE
            ),
            created_at_utc=created_at,
            status=status,
        )


def load_target_spec(target_dir: Path | str) -> TargetSpec:
    """Load and validate ``target.json`` from ``target_dir``."""
    meta_path = Path(target_dir) / "target.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"target metadata not found: {meta_path}")
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid target.json: {exc}") from exc
    return TargetSpec.from_dict(raw)


def resolve_target_test_dirs(target_dir: Path | str) -> tuple[Path, Path]:
    """Return ``(upstream_dir, added_dir)`` supporting normal-GitHub and legacy pilot layouts."""
    root = Path(target_dir)
    canonical_upstream = root / "tests" / "upstream"
    canonical_added = root / "tests" / "added"
    if canonical_upstream.is_dir() or canonical_added.is_dir():
        return (canonical_upstream, canonical_added)
    legacy_upstream = root / "upstream_tests"
    legacy_added = root / "added_tests"
    if legacy_upstream.is_dir() or legacy_added.is_dir():
        return (legacy_upstream, legacy_added)
    return (canonical_upstream, canonical_added)


def _toml_str(value: str) -> str:
    # JSON string escapes are a subset of TOML basic-string escapes.
    return json.dumps(value, ensure_ascii=False)


def _toml_list(values: Sequence[str]) -> str:
    return "[" + ", ".join(_toml_str(value) for value in values) + "]"


def render_target_pyproject(
    spec: TargetSpec,
    *,
    distribution_name: str | None = None,
    import_name: str | None = None,
    version: str | None = None,
    single_module: bool = False,
    data_files: Sequence[str] = ("py.typed",),
    license_files: Sequence[str] = (),
    repository_url: str | None = None,
    with_tests: bool = True,
) -> str:
    """Render the PEP 621 ``pyproject.toml`` shared by target scaffolds and exported packages.

    ``data_files`` are the non-Python files to ship, relative to the package directory. The
    license is left out when ``spec.license`` is unknown, never guessed.
    """
    distribution = distribution_name or spec.name
    module = import_name or spec.package_name
    described = f"{spec.package_name} {spec.upstream_version or ''}".strip()
    lines = [
        "[build-system]",
        'requires = ["setuptools>=77.0.3"]',
        'build-backend = "setuptools.build_meta"',
        "",
        "[project]",
        f"name = {_toml_str(distribution)}",
        f"version = {_toml_str(version or spec.package_version())}",
        f"description = {_toml_str(f'Vetted pure-Python drop-in replacement for {described}')}",
        'readme = "README.md"',
        f"requires-python = {_toml_str(spec.requires_python)}",
        # Packages install from Git. PyPI refuses this classifier, and upstream owns the name there.
        'classifiers = ["Private :: Do Not Upload"]',
    ]
    if spec.license is not None:
        lines.append(f"license = {_toml_str(spec.license)}")
    if license_files:
        lines.append(f"license-files = {_toml_list(license_files)}")
    lines += [
        f"maintainers = [{{name = {_toml_str(MAINTAINER_NAME)}, email = {_toml_str(MAINTAINER_EMAIL)}}}]",
        "dependencies = []",
    ]

    urls: list[str] = []
    if repository_url is not None:
        urls.append(f"Repository = {_toml_str(repository_url)}")
    if spec.source.startswith(("https://", "http://")):
        urls.append(f"Upstream = {_toml_str(spec.source)}")
    if urls:
        lines += ["", "[project.urls]", *urls]

    lines += ["", "[tool.setuptools]", 'package-dir = {"" = "src"}']
    if single_module:
        lines.append(f"py-modules = {_toml_list([module])}")
    else:
        lines += ["", "[tool.setuptools.packages.find]", 'where = ["src"]']
        if data_files:
            lines += ["", "[tool.setuptools.package-data]", f"{module} = {_toml_list(data_files)}"]
    if with_tests:
        lines += ["", "[tool.pytest.ini_options]", 'pythonpath = ["src"]', 'testpaths = ["tests"]']
    return "\n".join(lines) + "\n"


# pytest and its plugins may import the module under test before they read `pythonpath` from
# pyproject.toml. Without this file, a plain `pytest` run would then test that other copy.
_TEST_CONFTEST = '''\
"""Make every test use the {package} in ``src/``, even if pytest has imported another one."""

import importlib
import sys
from pathlib import Path

PACKAGE = "{package}"
SRC = Path(__file__).resolve().parents[1] / "src"

for name in [name for name in sys.modules if name.split(".")[0] == PACKAGE]:
    del sys.modules[name]
sys.path.insert(0, str(SRC))

module = importlib.import_module(PACKAGE)
if SRC not in Path(module.__file__ or "").resolve().parents:
    raise ImportError(f"the tests would use {{module.__file__}} instead of {{SRC}}")
'''


def _is_url(source: str) -> bool:
    return bool(_URL_SCHEME_RE.match(source))


def _resolve_local_source(source: str, *, base_dir: Path | None = None) -> Path:
    path = Path(source)
    if path.is_absolute():
        return path
    anchor = Path.cwd() if base_dir is None else Path(base_dir)
    return anchor / path


def _validate_source_for_activation(
    source: str,
    target_dir: Path,
    *,
    base_dir: Path | None = None,
) -> None:
    if not source.strip():
        raise ValueError("target source must not be empty")
    if _is_url(source):
        src_dir = target_dir / "src"
        has_py = any(src_dir.rglob("*.py")) if src_dir.is_dir() else False
        if not has_py:
            raise ValueError(
                f"cannot activate URL-sourced target {target_dir.name!r} with no local Python files in src/"
            )
        return

    resolved = _resolve_local_source(source, base_dir=base_dir)
    if not resolved.exists():
        raise FileNotFoundError(f"cannot activate target: source does not exist: {source}")
    if resolved.is_dir() and not any(resolved.iterdir()):
        raise ValueError(f"cannot activate target: source directory is empty: {source}")


def scaffold_target(
    name: str,
    *,
    source: str,
    package_name: str | None = None,
    oracle: str | None = None,
    upstream_version: str | None = None,
    license: str | None = None,
    allowed_imports: Sequence[str] | set[str] | None = None,
    from_kenosis: str | None = None,
    targets_root: Path | str = Path("targets"),
    activate: bool = False,
    base_dir: Path | str | None = None,
) -> Path:
    """Create a draft normal-GitHub target package under ``targets/<name>/``."""
    if not _TARGET_NAME_RE.match(name):
        raise ValueError(f"invalid target name {name!r}; use letters, digits, '-' or '_'")
    cleaned_source = source.strip()
    if not cleaned_source:
        raise ValueError("source must not be empty")
    resolved_pkg = package_name.strip() if package_name is not None else _derive_package_name(name)
    if not resolved_pkg.isidentifier():
        raise ValueError(f"invalid package_name {resolved_pkg!r}; must be a valid Python identifier")
    cleaned_oracle = oracle.strip() if oracle is not None and oracle.strip() else cleaned_source
    resolved_version = _parse_optional(
        upstream_version, field="upstream_version", pattern=_PEP440_PUBLIC_RE
    )
    resolved_license = _parse_optional(license, field="license", pattern=_SPDX_EXPRESSION_RE)
    normalized_allowed = _normalize_allowed_imports(allowed_imports)
    kenosis_id = _parse_optional(from_kenosis, field="from_kenosis", pattern=_TARGET_NAME_RE)

    target_dir = Path(targets_root) / name
    if target_dir.exists():
        raise FileExistsError(f"target directory already exists: {target_dir}")

    if activate:
        # Validate before creating directories so failed activation leaves no partial scaffold.
        if _is_url(cleaned_source):
            raise ValueError(
                "cannot activate a newly scaffolded URL-sourced target before populating src/"
            )
        resolved = _resolve_local_source(
            cleaned_source,
            base_dir=Path(base_dir) if base_dir is not None else None,
        )
        if not resolved.exists():
            raise FileNotFoundError(
                f"cannot activate target: source does not exist: {cleaned_source}"
            )
        if resolved.is_dir() and not any(resolved.iterdir()):
            raise ValueError(
                f"cannot activate target: source directory is empty: {cleaned_source}"
            )

    spec = TargetSpec(
        name=name,
        package_name=resolved_pkg,
        source=cleaned_source,
        oracle=cleaned_oracle,
        upstream_version=resolved_version,
        license=resolved_license,
        harmlessness_profile=HARMLESSNESS_PROFILE_PURE,
        allowed_imports=normalized_allowed,
        swap_checks=(),
        from_kenosis=kenosis_id,
        created_at_utc=dt.datetime.now(dt.timezone.utc).isoformat(),
        status=TargetStatus.DRAFT,
    )

    pkg_dir = target_dir / "src" / resolved_pkg
    pkg_dir.mkdir(parents=True, exist_ok=False)
    (pkg_dir / "__init__.py").write_text(
        f'"""Pure-Python drop-in replacement package for {spec.name}."""\n\n'
        "__all__: list[str] = []\n",
        encoding="utf-8",
    )
    (target_dir / "tests" / "upstream").mkdir(parents=True, exist_ok=False)
    (target_dir / "tests" / "added").mkdir(parents=True, exist_ok=False)
    (target_dir / "tests" / "conftest.py").write_text(
        _TEST_CONFTEST.format(package=resolved_pkg), encoding="utf-8"
    )

    (target_dir / "pyproject.toml").write_text(render_target_pyproject(spec), encoding="utf-8")
    (target_dir / "waivers.json").write_text(WaiversFile().to_json(), encoding="utf-8")
    (target_dir / "target.json").write_text(
        json.dumps(spec.to_dict(), indent=2) + "\n",
        encoding="utf-8",
    )

    provenance_lines = [
        f"- Package: `{spec.package_name}`",
        f"- Source: `{spec.source}`",
        f"- Oracle: `{spec.oracle}`",
        f"- Upstream version: `{spec.upstream_version or 'not recorded yet'}`",
        f"- License: `{spec.license or 'not recorded yet'}`",
        f"- Harmlessness profile: `{spec.harmlessness_profile}`",
    ]
    if spec.kenosis_url is not None:
        provenance_lines.append(f"- Kenosis library: [`{spec.from_kenosis}`]({spec.kenosis_url})")
    provenance_block = "\n".join(provenance_lines)

    readme = (
        f"# Target: {spec.name}\n\n"
        f"## Provenance\n\n"
        f"{provenance_block}\n\n"
        f"## Layout\n\n"
        f"- `pyproject.toml`: standalone PEP 621 package (`pip install -e .` and plain `pytest` work out of the box)\n"
        f"- `src/{spec.package_name}/`: candidate pure-Python drop-in implementation\n"
        f"- `tests/conftest.py`: makes every test use the copy in `src/`\n"
        f"- `tests/upstream/`: frozen upstream ground-truth test suite\n"
        f"- `tests/added/`: behavioral, property, and breaker regression tests (freely prunable)\n"
        f"- `waivers.json`: explicit audited waivers (`dropin-waivers/1`) for non-contractual upstream tests\n"
        f"- `LICENSE`: add upstream's license text here, copied verbatim. `dropin export` requires it\n\n"
        f"## Workflow\n\n"
        f"```sh\n"
        f"TMPDIR=/dev/shm pytest -q targets/{spec.name}\n"
        f"python3 -m dropin verify targets/{spec.name} --write-vetting --write-status\n"
        f"python3 -m dropin swap {spec.package_name}=targets/{spec.name}/src/{spec.package_name} -- pytest -q\n"
        f"python3 -m dropin activate targets/{spec.name}\n"
        f"python3 -m dropin export targets/{spec.name} --out /dev/shm/dropin-packages\n"
        f"```\n"
    )
    (target_dir / "README.md").write_text(readme, encoding="utf-8")

    if activate:
        activate_target(target_dir, base_dir=base_dir)
    return target_dir


def activate_target(
    target_dir: Path | str,
    *,
    base_dir: Path | str | None = None,
) -> TargetSpec:
    """Validate layout, waivers, and source existence before activating a draft target."""
    root = Path(target_dir)
    spec = load_target_spec(root)

    if not (root / "src").is_dir():
        raise ValueError("target is missing required directory: src/")
    upstream_dir, added_dir = resolve_target_test_dirs(root)
    if not upstream_dir.is_dir():
        raise ValueError(f"target is missing required directory: {upstream_dir.relative_to(root)}/")
    if not added_dir.is_dir():
        raise ValueError(f"target is missing required directory: {added_dir.relative_to(root)}/")

    waivers_path = root / "waivers.json"
    if not waivers_path.is_file():
        raise ValueError("target is missing required waivers.json")
    load_waivers(waivers_path)

    _validate_source_for_activation(
        spec.source,
        root,
        base_dir=Path(base_dir) if base_dir is not None else None,
    )

    activated = replace(spec, status=TargetStatus.ACTIVE)
    (root / "target.json").write_text(
        json.dumps(activated.to_dict(), indent=2) + "\n",
        encoding="utf-8",
    )
    return activated
