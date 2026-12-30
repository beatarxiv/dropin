"""Keep this machine's paths out of files that are committed or published."""

from __future__ import annotations

import re
from pathlib import Path

_PATH_START = r"(?<![\w.~-])"
_TEMP_DIR_RE = re.compile(_PATH_START + r"/(?:tmp|var/tmp|dev/shm)/[\w.-]+")
HOME_DIR_RE = re.compile(_PATH_START + r"/(?:home|Users)/[\w.-]+")


def scrub_local_paths(text: str, *, target_root: Path, target_name: str) -> str:
    """Make workshop paths relative, and hide home and temporary directory names."""
    replacements = [(str(target_root), f"targets/{target_name}")]
    repo_root = target_root.parent.parent
    if target_root.parent.name == "targets" and repo_root.name:
        replacements.append((f"{repo_root}/", ""))
    for local, public in replacements:
        text = re.sub(_PATH_START + re.escape(local), public, text)
    return _TEMP_DIR_RE.sub("$TMPDIR", HOME_DIR_RE.sub("~", text))
