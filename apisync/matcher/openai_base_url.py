"""Detect the presence of a repository OpenAI base URL setting without keeping values."""

import ast
import os
import re
import stat
from pathlib import Path

from apisync.matcher.stripe_s2 import MAX_SOURCE_BYTES, SKIPPED_DIRECTORIES

NAME = "OPENAI_BASE_URL"
REASON = "The repo sets OPENAI_BASE_URL, so the replacement endpoint cannot be verified."


def _literal_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == NAME


def _sets_name(tree: ast.Module) -> bool:
    os_names = {"os"}
    environ_names = set()
    putenv_names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            os_names.update(a.asname or "os" for a in node.names if a.name == "os")
        elif isinstance(node, ast.ImportFrom) and node.module == "os" and node.level == 0:
            environ_names.update(a.asname or a.name for a in node.names if a.name == "environ")
            putenv_names.update(a.asname or a.name for a in node.names if a.name == "putenv")

    def environ(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.Name) and node.id in environ_names
        ) or (
            isinstance(node, ast.Attribute) and node.attr == "environ"
            and isinstance(node.value, ast.Name) and node.value.id in os_names
        )

    def mapping(node: ast.AST) -> bool:
        return isinstance(node, ast.Dict) and any(
            key is not None and _literal_name(key) for key in node.keys
        )

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
            and environ(node.value) and _literal_name(node.slice)
        ):
            return True
        if isinstance(node, ast.Call):
            func = node.func
            putenv = (
                isinstance(func, ast.Name) and func.id in putenv_names
            ) or (
                isinstance(func, ast.Attribute) and func.attr == "putenv"
                and isinstance(func.value, ast.Name) and func.value.id in os_names
            )
            if putenv and node.args and _literal_name(node.args[0]):
                return True
            if isinstance(func, ast.Attribute) and environ(func.value):
                if func.attr in {"setdefault", "__setitem__"} and node.args:
                    if _literal_name(node.args[0]):
                        return True
                if func.attr == "update" and (
                    any(mapping(arg) for arg in node.args)
                    or any(kw.arg == NAME or (kw.arg is None and mapping(kw.value))
                           for kw in node.keywords)
                ):
                    return True
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.value is not None and mapping(node.value) and any(environ(t) for t in targets):
                return True
    return False


_ENV = re.compile(rb'^\s*(?:export\s+)?OPENAI_BASE_URL\s*(?:=|$)')
_COMPOSE = re.compile(rb'^\s*(?:-\s*)?["\']?OPENAI_BASE_URL["\']?\s*(?:[:=]|$)')
_DOCKER = re.compile(rb'^\s*(?i:ENV)\s+OPENAI_BASE_URL(?:\s|=|$)')


def _config_sets_name(path: Path, pattern: re.Pattern[bytes]) -> bool:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SOURCE_BYTES:
            return False
        # Match only the name at the beginning of each line. No values are retained.
        return any(pattern.match(line) is not None for line in stream)


def repo_sets_base_url(root: Path) -> bool:
    """Check Python and common environment/container files without executing them."""
    from apisync.matcher.repo import _read_source

    if root.is_symlink() or not root.is_dir():
        return False
    for directory, dirs, files in os.walk(root, followlinks=False):
        base = Path(directory)
        dirs[:] = [d for d in dirs if d not in SKIPPED_DIRECTORIES
                   and not (base / d).is_symlink()]
        for name in files:
            path = base / name
            if path.is_symlink():
                continue
            lower = name.lower()
            try:
                if name.endswith(".py"):
                    source = _read_source(path)
                    if source is not None and _sets_name(ast.parse(source)):
                        return True
                elif name in {".env", ".env.example"}:
                    if _config_sets_name(path, _ENV):
                        return True
                elif lower == "dockerfile" or lower.startswith("dockerfile."):
                    if _config_sets_name(path, _DOCKER):
                        return True
                elif re.fullmatch(r"(?:docker-)?compose(?:\.[^.]+)*\.ya?ml", lower):
                    if _config_sets_name(path, _COMPOSE):
                        return True
            except (OSError, UnicodeError, LookupError, SyntaxError, ValueError, RecursionError):
                continue
    return False
