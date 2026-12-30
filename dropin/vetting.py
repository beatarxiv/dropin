"""Static harmlessness audit and SHA-256 tree digest pinning for dropin."""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

VETTING_SCHEMA = "dropin-vetting/1"
# Raise this whenever the audit rules change. Receipts issued under another version are stale.
VETTING_POLICY_VERSION = "dropin-policy/3"
HARMLESSNESS_PROFILE_PURE = "pure"
_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")

IGNORED_DIRS = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".git",
    ".mypy_cache",
    ".ruff_cache",
})

DISALLOWED_FILE_SUFFIXES = frozenset({
    ".a",
    ".bash",
    ".bat",
    ".bin",
    ".cmd",
    ".csh",
    ".dll",
    ".dylib",
    ".exe",
    ".ksh",
    ".o",
    ".ps1",
    ".pth",
    "._pth",
    ".pyc",
    ".pyd",
    ".pyo",
    ".sh",
    ".so",
    ".zsh",
})

_EXECUTABLE_MAGIC_PREFIXES = (
    b"\x7fELF",
    b"#!",
    b"MZ",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)

NETWORK_MODULES = frozenset({
    "asyncio",
    "ftplib",
    "http",
    "imaplib",
    "poplib",
    "selectors",
    "smtplib",
    "socket",
    "socketserver",
    "ssl",
    "telnetlib",
    "urllib",
    "webbrowser",
    "xmlrpc",
})

SUBPROCESS_MODULES = frozenset({
    "multiprocessing",
    "popen2",
    "pty",
    "subprocess",
})

FILESYSTEM_WRITE_MODULES = frozenset({
    "shutil",
    "tempfile",
})

CTYPES_MODULES = frozenset({
    "cffi",
    "ctypes",
    "fcntl",
    "mmap",
    "resource",
    "signal",
})

REFLECTION_MODULES = frozenset({
    "code",
    "codeop",
    "gc",
    "importlib",
    "inspect",
    "marshal",
    "pickle",
    "runpy",
    "shelve",
})

OS_SUBPROCESS_FUNCS = frozenset({
    "execl",
    "execle",
    "execlp",
    "execlpe",
    "execv",
    "execve",
    "execvp",
    "execvpe",
    "fork",
    "forkpty",
    "kill",
    "killpg",
    "popen",
    "posix_spawn",
    "posix_spawnp",
    "spawnl",
    "spawnle",
    "spawnlp",
    "spawnlpe",
    "spawnv",
    "spawnve",
    "spawnvp",
    "spawnvpe",
    "system",
})

OS_FS_WRITE_FUNCS = frozenset({
    "chmod",
    "chown",
    "link",
    "makedirs",
    "mkdir",
    "mkfifo",
    "mknod",
    "open",
    "remove",
    "removedirs",
    "rename",
    "renames",
    "replace",
    "rmdir",
    "symlink",
    "truncate",
    "unlink",
    "utime",
})

OS_ENV_MUTATION_FUNCS = frozenset({
    "putenv",
    "unsetenv",
})

DYNAMIC_EXEC_NAMES = frozenset({
    "__import__",
    "breakpoint",
    "compile",
    "eval",
    "exec",
})

PATH_WRITE_METHODS = frozenset({
    "hardlink_to",
    "mkdir",
    "rmdir",
    "symlink_to",
    "touch",
    "unlink",
    "write_bytes",
    "write_text",
})

PATH_AMBIGUOUS_WRITE_METHODS = frozenset({
    "chmod",
    "lchmod",
    "rename",
    "replace",
})

PATH_CONSTRUCTORS = frozenset({
    "pathlib.Path",
    "pathlib.PosixPath",
    "pathlib.WindowsPath",
    "pathlib.PurePath",
    "pathlib.PurePosixPath",
    "pathlib.PureWindowsPath",
})

PATH_CHAINING_METHODS = frozenset({
    "absolute",
    "expanduser",
    "joinpath",
    "resolve",
    "with_name",
    "with_stem",
    "with_suffix",
})

OPEN_FUNC_MODE_ARG1 = frozenset({
    "open",
    "builtins.open",
    "io.open",
    "codecs.open",
    "pathlib.Path.open",
    "pathlib.PosixPath.open",
    "pathlib.WindowsPath.open",
    "pathlib.PurePath.open",
})

DUNDER_REFLECTION_ATTRS = frozenset({
    "__builtins__",
    "__closure__",
    "__code__",
    "__globals__",
    "__import__",
    "__loader__",
    "__spec__",
    "__subclasses__",
})

SENSITIVE_REFLECTION_MODULES = frozenset({
    "builtins",
    "os",
    "sys",
})

ATTR_ACCESS_FUNCS = frozenset({
    "getattr",
    "builtins.getattr",
})

ATTR_MUTATE_FUNCS = frozenset({
    "delattr",
    "builtins.delattr",
    "setattr",
    "builtins.setattr",
})

NAMESPACE_FUNCS = frozenset({
    "globals",
    "builtins.globals",
    "locals",
    "builtins.locals",
})

VARS_FUNCS = frozenset({
    "vars",
    "builtins.vars",
})

MUTATING_CONTAINER_METHODS = frozenset({
    "append",
    "clear",
    "extend",
    "insert",
    "pop",
    "popitem",
    "remove",
    "setdefault",
    "update",
})

SYS_REFLECTION_FUNCS = frozenset({
    "_getframe",
    "setprofile",
    "settrace",
})


class HazardCategory(str, Enum):
    NETWORK = "network"
    SUBPROCESS = "subprocess"
    FILESYSTEM_WRITE = "filesystem_write"
    DYNAMIC_EXEC = "dynamic_exec"
    CTYPES_FFI = "ctypes_ffi"
    ENV_MUTATION = "env_mutation"
    REFLECTION = "reflection"
    DISALLOWED_IMPORT = "disallowed_import"
    SYNTAX_ERROR = "syntax_error"
    EMPTY_TREE = "empty_tree"
    UNSUPPORTED_FILE = "unsupported_file"
    SYMLINK = "symlink"


@dataclass(frozen=True)
class VettingFinding:
    category: HazardCategory
    path: str
    line: int
    symbol: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category.value,
            "path": self.path,
            "line": self.line,
            "symbol": self.symbol,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VettingFinding:
        try:
            return cls(
                category=HazardCategory(data["category"]),
                path=str(data["path"]),
                line=int(data["line"]),
                symbol=str(data["symbol"]),
                detail=str(data["detail"]),
            )
        except (KeyError, TypeError) as exc:
            raise ValueError(f"malformed vetting finding: {exc!r}") from exc


def _parse_str_list(value: Any, *, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"vetting receipt {field!r} must be a list of non-empty strings")
    return tuple(value)


@dataclass(frozen=True)
class VettingReceipt:
    tree_sha256: str
    passed: bool
    files_scanned: tuple[str, ...]
    finding_count: int
    findings: tuple[VettingFinding, ...]
    allowed_imports: tuple[str, ...] | None
    auditor: str
    audited_at_utc: str
    notes: str = ""
    schema: str = VETTING_SCHEMA
    policy_version: str = VETTING_POLICY_VERSION
    harmlessness_profile: str = HARMLESSNESS_PROFILE_PURE

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "policy_version": self.policy_version,
            "harmlessness_profile": self.harmlessness_profile,
            "tree_sha256": self.tree_sha256,
            "passed": self.passed,
            "files_scanned": list(self.files_scanned),
            "finding_count": self.finding_count,
            "findings": [f.to_dict() for f in self.findings],
            "allowed_imports": list(self.allowed_imports) if self.allowed_imports is not None else None,
            "auditor": self.auditor,
            "audited_at_utc": self.audited_at_utc,
            "notes": self.notes,
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=False) + "\n"

    @classmethod
    def from_dict(cls, data: Any) -> VettingReceipt:
        """Parse a ``dropin-vetting/1`` receipt, raising ``ValueError`` when it is malformed."""
        if not isinstance(data, Mapping):
            raise ValueError("vetting receipt must be a JSON object")
        if data.get("schema") != VETTING_SCHEMA:
            raise ValueError(
                f"unsupported vetting schema {data.get('schema')!r} (expected {VETTING_SCHEMA!r})"
            )
        # Receipts written before profiles existed carry no profile and were all `pure`.
        profile = data.get("harmlessness_profile", HARMLESSNESS_PROFILE_PURE)
        if profile != HARMLESSNESS_PROFILE_PURE:
            raise ValueError(f"unsupported harmlessness_profile {profile!r}")
        tree_sha256 = data.get("tree_sha256")
        if not isinstance(tree_sha256, str) or not _SHA256_HEX_RE.fullmatch(tree_sha256):
            raise ValueError(f"invalid tree_sha256 {tree_sha256!r}")
        raw_findings = data.get("findings")
        if not isinstance(raw_findings, list):
            raise ValueError("vetting receipt 'findings' must be a list")
        findings = tuple(VettingFinding.from_dict(item) for item in raw_findings)
        passed = data.get("passed")
        if data.get("finding_count") != len(findings) or passed is not (len(findings) == 0):
            raise ValueError("vetting receipt 'passed', 'finding_count' and 'findings' disagree")
        raw_allowed = data.get("allowed_imports")
        return cls(
            tree_sha256=tree_sha256,
            passed=passed,
            files_scanned=_parse_str_list(data.get("files_scanned"), field="files_scanned"),
            finding_count=len(findings),
            findings=findings,
            allowed_imports=(
                None if raw_allowed is None else _parse_str_list(raw_allowed, field="allowed_imports")
            ),
            auditor=str(data.get("auditor", "")),
            audited_at_utc=str(data.get("audited_at_utc", "")),
            notes=str(data.get("notes", "")),
            policy_version=str(data.get("policy_version", "")),
        )


def load_vetting_receipt(path: Path | str) -> VettingReceipt:
    """Load a receipt file. Raises ``FileNotFoundError`` or, for bad content, ``ValueError``."""
    return VettingReceipt.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass(frozen=True)
class VettingReport:
    root: str
    tree_sha256: str
    files_scanned: tuple[str, ...]
    findings: tuple[VettingFinding, ...]
    allowed_imports: tuple[str, ...] | None = None
    policy_version: str = VETTING_POLICY_VERSION
    harmlessness_profile: str = HARMLESSNESS_PROFILE_PURE

    @property
    def passed(self) -> bool:
        return len(self.findings) == 0

    def to_receipt(
        self,
        *,
        auditor: str = "dropin.vetting",
        notes: str = "",
        audited_at_utc: str | None = None,
    ) -> VettingReceipt:
        timestamp = audited_at_utc or dt.datetime.now(dt.timezone.utc).isoformat()
        return VettingReceipt(
            schema=VETTING_SCHEMA,
            policy_version=self.policy_version,
            harmlessness_profile=self.harmlessness_profile,
            tree_sha256=self.tree_sha256,
            passed=self.passed,
            files_scanned=self.files_scanned,
            finding_count=len(self.findings),
            findings=self.findings,
            allowed_imports=self.allowed_imports,
            auditor=auditor,
            audited_at_utc=timestamp,
            notes=notes,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "policy_version": self.policy_version,
            "harmlessness_profile": self.harmlessness_profile,
            "tree_sha256": self.tree_sha256,
            "passed": self.passed,
            "files_scanned": list(self.files_scanned),
            "finding_count": len(self.findings),
            "findings": [f.to_dict() for f in self.findings],
            "allowed_imports": list(self.allowed_imports) if self.allowed_imports is not None else None,
        }


@dataclass(frozen=True)
class _SnapshotEntry:
    rel_posix: str
    data: bytes
    mode: int
    is_symlink: bool = False
    symlink_target: str | None = None
    is_special: bool = False


@dataclass(frozen=True)
class _TreeSnapshot:
    root: str
    entries: tuple[_SnapshotEntry, ...]
    tree_sha256: str


def _read_regular_file_once(path: Path) -> tuple[bytes, int]:
    """Read a regular file's bytes and stat mode in a single non-following open."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"expected regular file: {path}")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return (b"".join(chunks), st.st_mode)
    finally:
        os.close(fd)


def is_generated_dir(name: str, *, at_root: bool) -> bool:
    """Whether a directory is a cache, or the metadata an editable install puts beside a package.

    These are left out of the digest, so they must never be shipped either.
    """
    return name in IGNORED_DIRS or (at_root and name.endswith(".egg-info"))


def _capture_tree_snapshot(root: Path) -> _TreeSnapshot:
    """Read every file in ``root`` once into an immutable snapshot and compute its SHA-256."""
    try:
        root_stat = os.lstat(root)
    except FileNotFoundError:
        raise FileNotFoundError(f"path does not exist: {root}") from None

    entries: list[_SnapshotEntry] = []

    if stat.S_ISLNK(root_stat.st_mode):
        entries.append(
            _SnapshotEntry(
                rel_posix=root.name,
                data=b"",
                mode=root_stat.st_mode,
                is_symlink=True,
                symlink_target=os.readlink(root),
            )
        )
    elif stat.S_ISREG(root_stat.st_mode):
        data, mode = _read_regular_file_once(root)
        entries.append(_SnapshotEntry(rel_posix=root.name, data=data, mode=mode))
    elif stat.S_ISDIR(root_stat.st_mode):
        def _walk(current: Path, rel_prefix: str) -> None:
            with os.scandir(current) as it:
                for dirent in it:
                    rel_posix = f"{rel_prefix}/{dirent.name}" if rel_prefix else dirent.name
                    if dirent.is_symlink():
                        st = dirent.stat(follow_symlinks=False)
                        entries.append(
                            _SnapshotEntry(
                                rel_posix=rel_posix,
                                data=b"",
                                mode=st.st_mode,
                                is_symlink=True,
                                symlink_target=os.readlink(dirent.path),
                            )
                        )
                    elif dirent.is_dir(follow_symlinks=False):
                        if is_generated_dir(dirent.name, at_root=not rel_prefix):
                            continue
                        _walk(Path(dirent.path), rel_posix)
                    elif dirent.is_file(follow_symlinks=False):
                        data, mode = _read_regular_file_once(Path(dirent.path))
                        entries.append(_SnapshotEntry(rel_posix=rel_posix, data=data, mode=mode))
                    else:
                        st = dirent.stat(follow_symlinks=False)
                        entries.append(
                            _SnapshotEntry(
                                rel_posix=rel_posix,
                                data=b"",
                                mode=st.st_mode,
                                is_special=True,
                            )
                        )

        _walk(root, "")
    else:
        raise ValueError(f"unsupported path type: {root}")

    entries.sort(key=lambda item: item.rel_posix)
    hasher = hashlib.sha256()
    for entry in entries:
        if entry.is_symlink:
            target_bytes = (entry.symlink_target or "").encode("utf-8")
            header = f"symlink\0{entry.rel_posix}\0{len(target_bytes)}\0".encode("utf-8")
            hasher.update(header)
            hasher.update(target_bytes)
        elif entry.is_special:
            header = f"special\0{entry.rel_posix}\00\0".encode("utf-8")
            hasher.update(header)
        else:
            header = f"file\0{entry.rel_posix}\0{len(entry.data)}\0".encode("utf-8")
            hasher.update(header)
            hasher.update(entry.data)

    return _TreeSnapshot(
        root=str(root),
        entries=tuple(entries),
        tree_sha256=hasher.hexdigest(),
    )


def compute_tree_sha256(root: Path | str) -> str:
    """Compute a deterministic SHA-256 digest over sorted relative paths and file bytes."""
    return _capture_tree_snapshot(Path(root)).tree_sha256


def _hazard_for_top_module(top_module: str) -> tuple[HazardCategory, str] | None:
    if top_module in NETWORK_MODULES:
        return (HazardCategory.NETWORK, f"network module import '{top_module}'")
    if top_module in SUBPROCESS_MODULES:
        return (HazardCategory.SUBPROCESS, f"subprocess/process module import '{top_module}'")
    if top_module in FILESYSTEM_WRITE_MODULES:
        return (HazardCategory.FILESYSTEM_WRITE, f"filesystem mutation module import '{top_module}'")
    if top_module in CTYPES_MODULES:
        return (HazardCategory.CTYPES_FFI, f"native/FFI module import '{top_module}'")
    if top_module in REFLECTION_MODULES:
        return (HazardCategory.REFLECTION, f"reflection/deserialization module import '{top_module}'")
    return None


def _open_mode_is_hazardous(call: ast.Call, *, mode_pos_index: int) -> tuple[bool, str]:
    """Return (is_hazardous, reason) for open/io.open (arg 1) or Path.open (arg 0)."""
    if any(isinstance(arg, ast.Starred) for arg in call.args[: mode_pos_index + 1]):
        return (True, "file opened with starred positional arguments")

    mode_node: ast.expr | None = None
    if len(call.args) > mode_pos_index:
        mode_node = call.args[mode_pos_index]
    else:
        for kw in call.keywords:
            if kw.arg == "mode":
                mode_node = kw.value
                break

    if mode_node is None:
        if any(kw.arg is None for kw in call.keywords):
            return (True, "file opened with dynamic **kwargs")
        return (False, "")

    if isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
        mode = mode_node.value
        if any(flag in mode for flag in ("w", "a", "x", "+")):
            return (True, f"file opened with write/update mode {mode!r}")
        return (False, "")

    return (True, "file opened with non-literal mode")


class _HarmlessnessVisitor(ast.NodeVisitor):
    def __init__(self, rel_path: str, allowed_imports: set[str] | None) -> None:
        self.rel_path = rel_path
        self.allowed_imports = allowed_imports
        self.module_aliases: dict[str, str] = {}
        self.symbol_aliases: dict[str, tuple[str, str]] = {}
        self.path_vars: set[str] = set()
        self.namespace_vars: dict[str, tuple[HazardCategory, str]] = {}
        self.findings: list[VettingFinding] = []
        self._seen: set[tuple[HazardCategory, int, str]] = set()

    def _add(self, category: HazardCategory, node: ast.AST, symbol: str, detail: str) -> None:
        line = getattr(node, "lineno", 0)
        key = (category, line, symbol)
        if key not in self._seen:
            self._seen.add(key)
            self.findings.append(
                VettingFinding(
                    category=category,
                    path=self.rel_path,
                    line=line,
                    symbol=symbol,
                    detail=detail,
                )
            )

    def _resolve_expr(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            if node.id in self.symbol_aliases:
                mod, sym = self.symbol_aliases[node.id]
                return f"{mod}.{sym}"
            if node.id in self.module_aliases:
                return self.module_aliases[node.id]
            return node.id
        if isinstance(node, ast.Attribute):
            parent = self._resolve_expr(node.value)
            if parent is not None:
                return f"{parent}.{node.attr}"
            return None
        return None

    def _is_path_expr(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.path_vars
        if isinstance(node, ast.Call):
            fn = self._resolve_expr(node.func)
            if fn in PATH_CONSTRUCTORS:
                return True
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in PATH_CHAINING_METHODS
                and self._is_path_expr(node.func.value)
            ):
                return True
            return False
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            return self._is_path_expr(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return self._is_path_expr(node.left)
        return False

    def _sensitive_module_expr(self, node: ast.AST) -> str | None:
        resolved = self._resolve_expr(node)
        if resolved is None:
            return None
        top = resolved.split(".", 1)[0]
        if top in SENSITIVE_REFLECTION_MODULES:
            return resolved
        return None

    def _sensitive_namespace_info(self, node: ast.AST) -> tuple[HazardCategory, str] | None:
        if isinstance(node, ast.Name) and node.id in self.namespace_vars:
            return self.namespace_vars[node.id]
        resolved = self._resolve_expr(node)
        if resolved == "os.environ":
            return (HazardCategory.ENV_MUTATION, "os.environ")
        if resolved in {"sys.modules", "sys.meta_path"}:
            return (HazardCategory.REFLECTION, resolved)
        if resolved in {"builtins.__dict__", "os.__dict__", "sys.__dict__"}:
            return (HazardCategory.REFLECTION, resolved)
        if isinstance(node, ast.Call):
            fn = self._resolve_expr(node.func)
            if fn in NAMESPACE_FUNCS:
                short = fn.split(".")[-1]
                return (HazardCategory.REFLECTION, f"{short}()")
            if fn in VARS_FUNCS:
                if not node.args and not node.keywords:
                    return (HazardCategory.REFLECTION, "vars()")
                if any(isinstance(arg, ast.Starred) for arg in node.args):
                    return (HazardCategory.REFLECTION, "vars(*...)")
                if node.args:
                    sens = self._sensitive_module_expr(node.args[0])
                    if sens is not None:
                        return (HazardCategory.REFLECTION, f"vars({sens})")
        return None

    def _check_module_import(self, node: ast.AST, module_name: str) -> None:
        top = module_name.split(".")[0]
        if self.allowed_imports is not None and top not in self.allowed_imports:
            self._add(
                HazardCategory.DISALLOWED_IMPORT,
                node,
                module_name,
                f"import '{module_name}' is outside allowed_imports",
            )
        hazard = _hazard_for_top_module(top)
        if hazard is not None:
            category, detail = hazard
            self._add(category, node, module_name, detail)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._check_module_import(node, alias.name)
            bound = alias.asname or alias.name.split(".")[0]
            self.module_aliases[bound] = alias.name if alias.asname else alias.name.split(".")[0]
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:
            self._check_module_import(node, node.module)
            top = node.module.split(".")[0]
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                self.symbol_aliases[bound] = (node.module, alias.name)
                if top == "os":
                    if alias.name in OS_SUBPROCESS_FUNCS:
                        self._add(
                            HazardCategory.SUBPROCESS,
                            node,
                            f"os.{alias.name}",
                            f"subprocess/process helper 'os.{alias.name}' imported",
                        )
                    elif alias.name in OS_FS_WRITE_FUNCS:
                        self._add(
                            HazardCategory.FILESYSTEM_WRITE,
                            node,
                            f"os.{alias.name}",
                            f"filesystem mutation helper 'os.{alias.name}' imported",
                        )
                    elif alias.name in OS_ENV_MUTATION_FUNCS:
                        self._add(
                            HazardCategory.ENV_MUTATION,
                            node,
                            f"os.{alias.name}",
                            f"environment mutation helper 'os.{alias.name}' imported",
                        )
                elif top == "builtins" and alias.name in DYNAMIC_EXEC_NAMES:
                    self._add(
                        HazardCategory.DYNAMIC_EXEC,
                        node,
                        f"builtins.{alias.name}",
                        f"dynamic execution builtin 'builtins.{alias.name}' imported",
                    )
                elif top == "sys" and alias.name in SYS_REFLECTION_FUNCS:
                    self._add(
                        HazardCategory.REFLECTION,
                        node,
                        f"sys.{alias.name}",
                        f"runtime reflection helper 'sys.{alias.name}' imported",
                    )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in DUNDER_REFLECTION_ATTRS:
            self._add(
                HazardCategory.REFLECTION,
                node,
                node.attr,
                f"reflection escape attribute '{node.attr}' accessed",
            )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        resolved = self._resolve_expr(node.func)
        if resolved is not None:
            if resolved in DYNAMIC_EXEC_NAMES or resolved in {
                f"builtins.{name}" for name in DYNAMIC_EXEC_NAMES
            } or resolved in {"importlib.import_module", "importlib.__import__"}:
                self._add(
                    HazardCategory.DYNAMIC_EXEC,
                    node,
                    resolved,
                    f"dynamic execution call '{resolved}'",
                )
            elif resolved == "type" or resolved == "builtins.type":
                has_star = any(isinstance(arg, ast.Starred) for arg in node.args)
                if len(node.args) >= 3 or has_star or bool(node.keywords):
                    self._add(
                        HazardCategory.REFLECTION,
                        node,
                        resolved,
                        "dynamic class synthesis via type()",
                    )
            elif resolved.startswith("os."):
                attr = resolved.split(".", 1)[1]
                if attr in OS_SUBPROCESS_FUNCS:
                    self._add(
                        HazardCategory.SUBPROCESS,
                        node,
                        resolved,
                        f"subprocess/process call '{resolved}'",
                    )
                elif attr in OS_FS_WRITE_FUNCS:
                    self._add(
                        HazardCategory.FILESYSTEM_WRITE,
                        node,
                        resolved,
                        f"filesystem mutation call '{resolved}'",
                    )
                elif attr in OS_ENV_MUTATION_FUNCS:
                    self._add(
                        HazardCategory.ENV_MUTATION,
                        node,
                        resolved,
                        f"environment mutation call '{resolved}'",
                    )
                elif attr.startswith("environ."):
                    method = attr.split(".", 1)[1]
                    if method in MUTATING_CONTAINER_METHODS:
                        self._add(
                            HazardCategory.ENV_MUTATION,
                            node,
                            resolved,
                            f"environment mutation via '{resolved}'",
                        )
            elif resolved.startswith("sys."):
                attr = resolved.split(".", 1)[1]
                if attr in SYS_REFLECTION_FUNCS:
                    self._add(
                        HazardCategory.REFLECTION,
                        node,
                        resolved,
                        f"runtime reflection call '{resolved}'",
                    )
                elif attr.startswith("modules.") or attr.startswith("meta_path."):
                    method = attr.split(".", 1)[1]
                    if method in MUTATING_CONTAINER_METHODS:
                        self._add(
                            HazardCategory.REFLECTION,
                            node,
                            resolved,
                            f"import-system mutation via '{resolved}'",
                        )
            elif resolved in OPEN_FUNC_MODE_ARG1:
                hazardous, reason = _open_mode_is_hazardous(node, mode_pos_index=1)
                if hazardous:
                    self._add(HazardCategory.FILESYSTEM_WRITE, node, resolved, reason)
            elif resolved in ATTR_ACCESS_FUNCS:
                self._check_getattr_call(node, resolved)
            elif resolved in ATTR_MUTATE_FUNCS:
                self._check_attr_mutate_call(node, resolved)
            elif any(
                resolved == f"{ctor}.{method}"
                for ctor in PATH_CONSTRUCTORS
                for method in PATH_AMBIGUOUS_WRITE_METHODS
            ):
                self._add(
                    HazardCategory.FILESYSTEM_WRITE,
                    node,
                    resolved,
                    f"filesystem mutation call '{resolved}'",
                )

        if isinstance(node.func, ast.Attribute):
            if node.func.attr in PATH_WRITE_METHODS:
                self._add(
                    HazardCategory.FILESYSTEM_WRITE,
                    node,
                    f".{node.func.attr}",
                    f"filesystem mutation method '.{node.func.attr}()'",
                )
            elif (
                node.func.attr in PATH_AMBIGUOUS_WRITE_METHODS
                and self._is_path_expr(node.func.value)
            ):
                self._add(
                    HazardCategory.FILESYSTEM_WRITE,
                    node,
                    f"Path.{node.func.attr}",
                    f"filesystem mutation method 'Path.{node.func.attr}()'",
                )
            elif node.func.attr == "open" and resolved not in OPEN_FUNC_MODE_ARG1 and resolved != "os.open":
                hazardous, reason = _open_mode_is_hazardous(node, mode_pos_index=0)
                if hazardous:
                    self._add(HazardCategory.FILESYSTEM_WRITE, node, ".open", reason)
            elif node.func.attr in MUTATING_CONTAINER_METHODS:
                ns_info = self._sensitive_namespace_info(node.func.value)
                if ns_info is not None:
                    category, label = ns_info
                    self._add(
                        category,
                        node,
                        f"{label}.{node.func.attr}",
                        f"namespace/container mutation via '{label}.{node.func.attr}()'",
                    )

        self.generic_visit(node)

    def _check_getattr_call(self, node: ast.Call, resolved: str) -> None:
        if any(isinstance(arg, ast.Starred) for arg in node.args[:2]):
            self._add(
                HazardCategory.REFLECTION,
                node,
                resolved,
                "dynamic starred arguments to getattr()",
            )
            return
        if len(node.args) < 2:
            if node.args and self._sensitive_module_expr(node.args[0]) in {"builtins"}:
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    resolved,
                    "reflection lookup on builtins via getattr()",
                )
            return
        target_arg, attr_arg = node.args[0], node.args[1]
        sens_target = self._sensitive_module_expr(target_arg)

        if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
            attr_name = attr_arg.value
            if attr_name in DUNDER_REFLECTION_ATTRS:
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    f"{resolved}(..., {attr_name!r})",
                    f"reflection escape attribute '{attr_name}' accessed via getattr()",
                )
                return
            if sens_target == "builtins" or (
                sens_target is not None and sens_target.startswith("builtins.")
            ):
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    f"{resolved}({sens_target}, {attr_name!r})",
                    f"reflection lookup on '{sens_target}' via getattr()",
                )
                return
            if sens_target == "os":
                if attr_name in OS_SUBPROCESS_FUNCS:
                    self._add(
                        HazardCategory.SUBPROCESS,
                        node,
                        f"os.{attr_name}",
                        f"subprocess/process lookup 'os.{attr_name}' via getattr()",
                    )
                elif attr_name in OS_FS_WRITE_FUNCS:
                    self._add(
                        HazardCategory.FILESYSTEM_WRITE,
                        node,
                        f"os.{attr_name}",
                        f"filesystem mutation lookup 'os.{attr_name}' via getattr()",
                    )
                elif attr_name in OS_ENV_MUTATION_FUNCS:
                    self._add(
                        HazardCategory.ENV_MUTATION,
                        node,
                        f"os.{attr_name}",
                        f"environment mutation lookup 'os.{attr_name}' via getattr()",
                    )
            elif sens_target == "sys" and attr_name in SYS_REFLECTION_FUNCS:
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    f"sys.{attr_name}",
                    f"runtime reflection lookup 'sys.{attr_name}' via getattr()",
                )
        elif sens_target is not None:
            self._add(
                HazardCategory.REFLECTION,
                node,
                f"{resolved}({sens_target}, <dynamic>)",
                f"dynamic attribute lookup on '{sens_target}' via getattr()",
            )

    def _check_attr_mutate_call(self, node: ast.Call, resolved: str) -> None:
        short = resolved.split(".")[-1]
        if any(isinstance(arg, ast.Starred) for arg in node.args[:2]):
            self._add(
                HazardCategory.REFLECTION,
                node,
                resolved,
                f"dynamic starred arguments to {short}()",
            )
            return
        if len(node.args) < 2:
            return
        target_arg, attr_arg = node.args[0], node.args[1]
        sens_target = self._sensitive_module_expr(target_arg)
        if sens_target is not None:
            category = (
                HazardCategory.ENV_MUTATION
                if sens_target == "os.environ"
                else HazardCategory.REFLECTION
            )
            self._add(
                category,
                node,
                f"{resolved}({sens_target}, ...)",
                f"mutation of '{sens_target}' via {short}()",
            )
        if (
            isinstance(attr_arg, ast.Constant)
            and isinstance(attr_arg.value, str)
            and attr_arg.value in DUNDER_REFLECTION_ATTRS
        ):
            self._add(
                HazardCategory.REFLECTION,
                node,
                f"{resolved}(..., {attr_arg.value!r})",
                f"reflection escape attribute '{attr_arg.value}' mutated via {short}()",
            )

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Call):
            fn = self._resolve_expr(node.value.func)
            if (
                fn in VARS_FUNCS
                and node.value.args
                and self._sensitive_module_expr(node.value.args[0]) == "builtins"
            ):
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    "vars(builtins)[...]",
                    "reflection lookup on vars(builtins)",
                )
        self.generic_visit(node)

    def _check_mutation_target(self, target: ast.AST, node: ast.AST) -> None:
        if isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._check_mutation_target(elt, node)
            return
        if isinstance(target, ast.Subscript):
            ns_info = self._sensitive_namespace_info(target.value)
            if ns_info is not None:
                category, label = ns_info
                self._add(
                    category,
                    node,
                    f"{label}[...]",
                    f"direct mutation of {label}",
                )
        elif isinstance(target, ast.Attribute):
            sens_target = self._sensitive_module_expr(target.value)
            if sens_target in SENSITIVE_REFLECTION_MODULES:
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    f"{sens_target}.{target.attr}",
                    f"direct attribute mutation on '{sens_target}'",
                )

    def _track_binding(self, target: ast.AST, value: ast.AST | None) -> None:
        if not isinstance(target, ast.Name):
            return
        if value is not None and self._is_path_expr(value):
            self.path_vars.add(target.id)
        else:
            self.path_vars.discard(target.id)
        ns_info = self._sensitive_namespace_info(value) if value is not None else None
        if ns_info is not None:
            self.namespace_vars[target.id] = ns_info
        else:
            self.namespace_vars.pop(target.id, None)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._check_mutation_target(target, node)
            self._track_binding(target, node.value)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self._check_mutation_target(node.target, node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._check_mutation_target(node.target, node)
        if node.value is not None:
            self._track_binding(node.target, node.value)
        self.generic_visit(node)

    def visit_Delete(self, node: ast.Delete) -> None:
        for target in node.targets:
            self._check_mutation_target(target, node)
        self.generic_visit(node)


def _check_non_python_entry(entry: _SnapshotEntry) -> VettingFinding | None:
    """Reject compiled bytecode, shared objects, shell scripts, and executable non-Python files."""
    name_lower = Path(entry.rel_posix).name.lower()
    suffix = Path(entry.rel_posix).suffix.lower()
    if suffix in DISALLOWED_FILE_SUFFIXES or ".so." in name_lower:
        return VettingFinding(
            category=HazardCategory.UNSUPPORTED_FILE,
            path=entry.rel_posix,
            line=0,
            symbol=suffix or name_lower,
            detail=f"disallowed non-Python executable/binary/bytecode file '{entry.rel_posix}'",
        )
    if entry.mode & 0o111:
        return VettingFinding(
            category=HazardCategory.UNSUPPORTED_FILE,
            path=entry.rel_posix,
            line=0,
            symbol="executable_file",
            detail=(
                f"non-Python file '{entry.rel_posix}' has executable permissions "
                f"({oct(entry.mode & 0o777)})"
            ),
        )
    if entry.data.startswith(_EXECUTABLE_MAGIC_PREFIXES):
        return VettingFinding(
            category=HazardCategory.UNSUPPORTED_FILE,
            path=entry.rel_posix,
            line=0,
            symbol="executable_magic",
            detail=f"non-Python file '{entry.rel_posix}' has an executable/binary header",
        )
    return None


def audit_harmlessness(
    root: Path | str,
    *,
    allowed_imports: set[str] | None = None,
) -> VettingReport:
    """Run static AST harmlessness checks over a single in-memory snapshot of ``root``."""
    root_path = Path(root)
    snapshot = _capture_tree_snapshot(root_path)

    scanned_py_files: list[str] = []
    findings: list[VettingFinding] = []

    for entry in snapshot.entries:
        if entry.is_symlink:
            findings.append(
                VettingFinding(
                    category=HazardCategory.SYMLINK,
                    path=entry.rel_posix,
                    line=0,
                    symbol="symlink",
                    detail=f"symlink '{entry.rel_posix}' -> {entry.symlink_target!r} is disallowed",
                )
            )
            continue

        if entry.is_special:
            findings.append(
                VettingFinding(
                    category=HazardCategory.UNSUPPORTED_FILE,
                    path=entry.rel_posix,
                    line=0,
                    symbol="special_file",
                    detail=f"non-regular file '{entry.rel_posix}' is disallowed",
                )
            )
            continue

        if Path(entry.rel_posix).suffix == ".py":
            scanned_py_files.append(entry.rel_posix)
            try:
                source = entry.data.decode("utf-8")
            except UnicodeDecodeError as exc:
                findings.append(
                    VettingFinding(
                        category=HazardCategory.SYNTAX_ERROR,
                        path=entry.rel_posix,
                        line=0,
                        symbol="UnicodeDecodeError",
                        detail=f"invalid UTF-8 source: {exc.reason}",
                    )
                )
                continue

            try:
                tree = ast.parse(source, filename=entry.rel_posix)
            except SyntaxError as exc:
                findings.append(
                    VettingFinding(
                        category=HazardCategory.SYNTAX_ERROR,
                        path=entry.rel_posix,
                        line=exc.lineno or 0,
                        symbol="SyntaxError",
                        detail=exc.msg or "invalid Python syntax",
                    )
                )
                continue

            visitor = _HarmlessnessVisitor(entry.rel_posix, allowed_imports)
            visitor.visit(tree)
            findings.extend(visitor.findings)
        else:
            non_py_finding = _check_non_python_entry(entry)
            if non_py_finding is not None:
                findings.append(non_py_finding)

    if not scanned_py_files:
        findings.append(
            VettingFinding(
                category=HazardCategory.EMPTY_TREE,
                path=".",
                line=0,
                symbol="empty_tree",
                detail="no Python source files found to audit",
            )
        )

    findings.sort(key=lambda item: (item.path, item.line, item.category.value, item.symbol))
    allowed_tuple = tuple(sorted(allowed_imports)) if allowed_imports is not None else None
    return VettingReport(
        root=snapshot.root,
        tree_sha256=snapshot.tree_sha256,
        files_scanned=tuple(scanned_py_files),
        findings=tuple(findings),
        allowed_imports=allowed_tuple,
        policy_version=VETTING_POLICY_VERSION,
        harmlessness_profile=HARMLESSNESS_PROFILE_PURE,
    )
