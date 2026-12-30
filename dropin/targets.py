"""Target scaffolding, provenance metadata, and activation checks for dropin."""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

TARGET_SCHEMA = "dropin-target/1"
_TARGET_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


class TargetStatus(str, Enum):
    DRAFT = "draft"
    ACTIVE = "active"


@dataclass(frozen=True)
class TargetSpec:
    name: str
    source: str
    from_kolmolib: str | None
    kolmolib_path: str | None
    created_at_utc: str
    status: TargetStatus = TargetStatus.DRAFT
    schema: str = TARGET_SCHEMA

    def to_dict(self) -> dict[str, Any]:
        status_value = self.status.value if isinstance(self.status, TargetStatus) else str(self.status)
        return {
            "schema": self.schema,
            "name": self.name,
            "source": self.source,
            "from_kolmolib": self.from_kolmolib,
            "kolmolib_path": self.kolmolib_path,
            "created_at_utc": self.created_at_utc,
            "status": status_value,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TargetSpec:
        raw_status = data.get("status", TargetStatus.DRAFT.value)
        try:
            status = TargetStatus(raw_status)
        except ValueError as exc:
            raise ValueError(f"invalid target status: {raw_status!r}") from exc
        return cls(
            schema=str(data.get("schema", TARGET_SCHEMA)),
            name=str(data["name"]),
            source=str(data["source"]),
            from_kolmolib=data.get("from_kolmolib"),
            kolmolib_path=data.get("kolmolib_path"),
            created_at_utc=str(data["created_at_utc"]),
            status=status,
        )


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
    from_kolmolib: str | None = None,
    targets_root: Path | str = Path("targets"),
    activate: bool = False,
    base_dir: Path | str | None = None,
) -> Path:
    """Create a draft target directory under ``targets/<name>/`` with provenance metadata."""
    if not _TARGET_NAME_RE.match(name):
        raise ValueError(f"invalid target name {name!r}; use letters, digits, '-' or '_'")
    cleaned_source = source.strip()
    if not cleaned_source:
        raise ValueError("source must not be empty")
    if from_kolmolib is not None and not _TARGET_NAME_RE.match(from_kolmolib):
        raise ValueError(f"invalid kolmolib library id: {from_kolmolib!r}")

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

    kolmolib_path = f"../kolmolib/libraries/{from_kolmolib}/" if from_kolmolib else None
    spec = TargetSpec(
        name=name,
        source=cleaned_source,
        from_kolmolib=from_kolmolib,
        kolmolib_path=kolmolib_path,
        created_at_utc=dt.datetime.now(dt.timezone.utc).isoformat(),
        status=TargetStatus.DRAFT,
    )

    (target_dir / "src").mkdir(parents=True, exist_ok=False)
    (target_dir / "upstream_tests").mkdir(parents=True, exist_ok=False)
    (target_dir / "added_tests").mkdir(parents=True, exist_ok=False)
    (target_dir / "waivers.json").write_text("[]\n", encoding="utf-8")

    (target_dir / "target.json").write_text(
        json.dumps(spec.to_dict(), indent=2) + "\n",
        encoding="utf-8",
    )

    provenance_lines = [f"- Source: `{spec.source}`"]
    if spec.from_kolmolib and spec.kolmolib_path:
        provenance_lines.append(
            f"- Kolmolib provenance: `{spec.from_kolmolib}` (`{spec.kolmolib_path}`)"
        )
    provenance_block = "\n".join(provenance_lines)

    readme = (
        f"# Target: {spec.name}\n\n"
        f"## Provenance\n\n"
        f"{provenance_block}\n\n"
        f"## Layout\n\n"
        f"- `src/`: candidate implementation under test\n"
        f"- `upstream_tests/`: frozen upstream ground-truth test suite\n"
        f"- `added_tests/`: added behavioral, property, and regression tests\n"
        f"- `waivers.json`: explicit audited waivers for non-contractual upstream tests\n\n"
        f"## Workflow\n\n"
        f"```sh\n"
        f"python3 -m dropin audit targets/{spec.name}/src --json\n"
        f"python3 -m dropin swap <orig>=targets/{spec.name}/src/<module> -- pytest -q\n"
        f"python3 -m dropin activate targets/{spec.name}\n"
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
    """Validate layout and source existence before transitioning a target from draft to active."""
    root = Path(target_dir)
    meta_path = root / "target.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"target metadata not found: {meta_path}")

    for required_dir in ("src", "upstream_tests", "added_tests"):
        if not (root / required_dir).is_dir():
            raise ValueError(f"target is missing required directory: {required_dir}/")

    waivers_path = root / "waivers.json"
    if not waivers_path.is_file():
        raise ValueError("target is missing required waivers.json")
    try:
        waivers = json.loads(waivers_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid waivers.json: {exc}") from exc
    if not isinstance(waivers, list):
        raise ValueError("waivers.json must contain a JSON list")

    raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    spec = TargetSpec.from_dict(raw_meta)
    _validate_source_for_activation(
        spec.source,
        root,
        base_dir=Path(base_dir) if base_dir is not None else None,
    )

    activated = replace(spec, status=TargetStatus.ACTIVE)
    meta_path.write_text(
        json.dumps(activated.to_dict(), indent=2) + "\n",
        encoding="utf-8",
    )
    return activated
