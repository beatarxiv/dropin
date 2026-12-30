"""Static harmlessness audit and SHA-256 tree digest pinning for dropin."""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

VETTING_SCHEMA = "dropin-vetting/1"

IGNORED_DIRS = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".git",
    ".mypy_cache",
    ".ruff_cache",
})
IGNORED_SUFFIXES = frozenset({".pyc", ".pyo"})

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

DUNDER_REFLECTION_ATTRS = frozenset({
    "__builtins__",
    "__closure__",
    "__code__",
    "__globals__",
    "__loader__",
    "__spec__",
    "__subclasses__",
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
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


@dataclass(frozen=True)
class VettingReport:
    root: str
    tree_sha256: str
    files_scanned: tuple[str, ...]
    findings: tuple[VettingFinding, ...]
    allowed_imports: tuple[str, ...] | None = None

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
            "tree_sha256": self.tree_sha256,
            "passed": self.passed,
            "files_scanned": list(self.files_scanned),
            "finding_count": len(self.findings),
            "findings": [f.to_dict() for f in self.findings],
            "allowed_imports": list(self.allowed_imports) if self.allowed_imports is not None else None,
        }


def _iter_tree_files(root: Path) -> list[tuple[str, Path]]:
    """Return sorted (relative_posix_path, absolute_path) pairs for a file or directory."""
    if not root.exists():
        raise FileNotFoundError(f"path does not exist: {root}")
    if root.is_file():
        return [(root.name, root)]
    if not root.is_dir():
        raise ValueError(f"unsupported path type: {root}")

    entries: list[tuple[str, Path]] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        if path.suffix in IGNORED_SUFFIXES:
            continue
        entries.append((rel.as_posix(), path))
    entries.sort(key=lambda item: item[0])
    return entries


def compute_tree_sha256(root: Path | str) -> str:
    """Compute a deterministic SHA-256 digest over sorted relative paths and file bytes."""
    root_path = Path(root)
    hasher = hashlib.sha256()
    for rel_posix, file_path in _iter_tree_files(root_path):
        data = file_path.read_bytes()
        header = f"file\0{rel_posix}\0{len(data)}\0".encode("utf-8")
        hasher.update(header)
        hasher.update(data)
    return hasher.hexdigest()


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


def _open_mode_is_hazardous(call: ast.Call) -> tuple[bool, str]:
    """Return (is_hazardous, reason) for open(...) or Path.open(...)."""
    mode_node: ast.expr | None = None
    is_method = isinstance(call.func, ast.Attribute) and call.func.attr == "open"
    pos_index = 0 if is_method else 1

    if len(call.args) > pos_index:
        mode_node = call.args[pos_index]
    else:
        for kw in call.keywords:
            if kw.arg == "mode":
                mode_node = kw.value
                break

    if mode_node is None:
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
            elif resolved in {"open", "builtins.open", "io.open"}:
                hazardous, reason = _open_mode_is_hazardous(node)
                if hazardous:
                    self._add(HazardCategory.FILESYSTEM_WRITE, node, resolved, reason)

        if isinstance(node.func, ast.Attribute):
            if node.func.attr in PATH_WRITE_METHODS:
                self._add(
                    HazardCategory.FILESYSTEM_WRITE,
                    node,
                    f".{node.func.attr}",
                    f"filesystem mutation method '.{node.func.attr}()'",
                )
            elif node.func.attr == "open" and resolved not in {"open", "builtins.open", "io.open", "os.open"}:
                hazardous, reason = _open_mode_is_hazardous(node)
                if hazardous:
                    self._add(HazardCategory.FILESYSTEM_WRITE, node, ".open", reason)
            elif (
                isinstance(node.func.value, ast.Call)
                and self._resolve_expr(node.func.value.func) in {"globals", "builtins.globals"}
                and node.func.attr in MUTATING_CONTAINER_METHODS
            ):
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    f"globals().{node.func.attr}",
                    f"module namespace mutation via 'globals().{node.func.attr}()'",
                )

        self.generic_visit(node)

    def _check_mutation_target(self, target: ast.AST, node: ast.AST) -> None:
        if isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._check_mutation_target(elt, node)
            return
        if isinstance(target, ast.Subscript):
            container = self._resolve_expr(target.value)
            if container == "os.environ":
                self._add(
                    HazardCategory.ENV_MUTATION,
                    node,
                    "os.environ[...]",
                    "direct mutation of os.environ",
                )
            elif container in {"sys.modules", "sys.meta_path"}:
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    f"{container}[...]",
                    f"direct mutation of {container}",
                )
            elif (
                isinstance(target.value, ast.Call)
                and self._resolve_expr(target.value.func) in {"globals", "builtins.globals"}
            ):
                self._add(
                    HazardCategory.REFLECTION,
                    node,
                    "globals()[...]",
                    "direct mutation of globals()",
                )

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._check_mutation_target(target, node)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self._check_mutation_target(node.target, node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._check_mutation_target(node.target, node)
        self.generic_visit(node)

    def visit_Delete(self, node: ast.Delete) -> None:
        for target in node.targets:
            self._check_mutation_target(target, node)
        self.generic_visit(node)


def audit_harmlessness(
    root: Path | str,
    *,
    allowed_imports: set[str] | None = None,
) -> VettingReport:
    """Run static AST harmlessness checks across a Python file or directory tree."""
    root_path = Path(root)
    tree_sha256 = compute_tree_sha256(root_path)
    all_files = _iter_tree_files(root_path)
    py_files = [(rel, path) for rel, path in all_files if path.suffix == ".py"]

    findings: list[VettingFinding] = []
    for rel_posix, file_path in py_files:
        source = file_path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=rel_posix)
        except SyntaxError as exc:
            findings.append(
                VettingFinding(
                    category=HazardCategory.SYNTAX_ERROR,
                    path=rel_posix,
                    line=exc.lineno or 0,
                    symbol="SyntaxError",
                    detail=exc.msg or "invalid Python syntax",
                )
            )
            continue

        visitor = _HarmlessnessVisitor(rel_posix, allowed_imports)
        visitor.visit(tree)
        findings.extend(visitor.findings)

    findings.sort(key=lambda item: (item.path, item.line, item.category.value, item.symbol))
    allowed_tuple = tuple(sorted(allowed_imports)) if allowed_imports is not None else None
    return VettingReport(
        root=str(root_path),
        tree_sha256=tree_sha256,
        files_scanned=tuple(rel for rel, _ in py_files),
        findings=tuple(findings),
        allowed_imports=allowed_tuple,
    )
