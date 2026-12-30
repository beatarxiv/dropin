"""Target scaffolding and provenance metadata for dropin."""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TARGET_SCHEMA = "dropin-target/1"
_TARGET_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")


@dataclass(frozen=True)
class TargetSpec:
    name: str
    source: str
    from_kolmolib: str | None
    kolmolib_path: str | None
    created_at_utc: str
    status: str = "active"
    schema: str = TARGET_SCHEMA

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "name": self.name,
            "source": self.source,
            "from_kolmolib": self.from_kolmolib,
            "kolmolib_path": self.kolmolib_path,
            "created_at_utc": self.created_at_utc,
            "status": self.status,
        }


def scaffold_target(
    name: str,
    *,
    source: str,
    from_kolmolib: str | None = None,
    targets_root: Path | str = Path("targets"),
) -> Path:
    """Create a target directory under ``targets/<name>/`` with provenance metadata."""
    if not _TARGET_NAME_RE.match(name):
        raise ValueError(f"invalid target name {name!r}; use letters, digits, '-' or '_'")
    if not source.strip():
        raise ValueError("source must not be empty")
    if from_kolmolib is not None and not _TARGET_NAME_RE.match(from_kolmolib):
        raise ValueError(f"invalid kolmolib library id: {from_kolmolib!r}")

    target_dir = Path(targets_root) / name
    if target_dir.exists():
        raise FileExistsError(f"target directory already exists: {target_dir}")

    kolmolib_path = f"../kolmolib/libraries/{from_kolmolib}/" if from_kolmolib else None
    spec = TargetSpec(
        name=name,
        source=source.strip(),
        from_kolmolib=from_kolmolib,
        kolmolib_path=kolmolib_path,
        created_at_utc=dt.datetime.now(dt.timezone.utc).isoformat(),
    )

    (target_dir / "src").mkdir(parents=True, exist_ok=False)
    (target_dir / "tests").mkdir(parents=True, exist_ok=False)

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
        f"## Workflow\n\n"
        f"```sh\n"
        f"python3 -m dropin audit targets/{spec.name}/src --json\n"
        f"python3 -m dropin swap <orig>=targets/{spec.name}/src/<module> -- pytest -q\n"
        f"```\n"
    )
    (target_dir / "README.md").write_text(readme, encoding="utf-8")
    return target_dir
