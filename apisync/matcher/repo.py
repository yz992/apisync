"""Walk Python files and conservatively resolve the repository's Stripe version."""

import ast
import io
import os
import stat
import tokenize
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from pathlib import Path

from apisync.matcher.stripe_s2 import (
    MAX_SOURCE_BYTES,
    SKIPPED_DIRECTORIES,
    Match,
    _string_literal,
    _stripe_aliases,
    match_python,
)
from apisync.matcher.stripe_sdk import infer_sdk_status
from apisync.records.models import ChangeRecord


def _python_files(root: Path, on_error: Callable[[OSError], None]) -> Iterator[Path]:
    if root.is_symlink() or not root.is_dir():
        return
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=on_error):
        base = Path(directory)
        dirs[:] = sorted(
            name
            for name in dirs
            if name not in SKIPPED_DIRECTORIES
            and not (base.name == "examples" and name == "demo")
            and not (base / name).is_symlink()
        )
        for name in sorted(files):
            path = base / name
            if path.suffix == ".py" and not path.is_symlink():
                yield path


def _read_source(path: Path) -> str | None:
    """Read bounded source text without following a file symlink."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SOURCE_BYTES:
            return None
        data = stream.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        return None
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    return data.decode(encoding)


def _version_writes(tree: ast.Module) -> list[tuple[str | None, int]]:
    """Return each possible write, with a value only for a proven top-level literal."""
    aliases = {"stripe"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update(
                alias.asname or "stripe" for alias in node.names if alias.name == "stripe"
            )
    # Track simple aliases too, so writes through them cannot make a version look unique.
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
                if node.value.id in aliases:
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id not in aliases:
                            aliases.add(target.id)
                            changed = True

    def is_stripe(node: ast.AST) -> bool:
        return isinstance(node, ast.Name) and node.id in aliases

    def is_dict(node: ast.AST) -> bool:
        return isinstance(node, ast.Attribute) and node.attr == "__dict__" and is_stripe(node.value)

    proven = _stripe_aliases(tree)
    literal_targets = {}
    for statement in tree.body:
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Attribute)
            and statement.targets[0].attr == "api_version"
            and isinstance(statement.targets[0].value, ast.Name)
            and statement.targets[0].value.id in proven
        ):
            literal_targets[id(statement.targets[0])] = (
                _string_literal(statement.value),
                statement.end_lineno or statement.lineno,
            )

    writes = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "api_version"
            and is_stripe(node.value)
            and isinstance(node.ctx, (ast.Store, ast.Del))
        ):
            writes.append(literal_targets.get(id(node), (None, 0)))
        elif (
            isinstance(node, ast.Subscript)
            and is_dict(node.value)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and (_string_literal(node.slice) in {None, "api_version"})
        ):
            writes.append((None, 0))
        elif isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in {"setattr", "delattr"}
                and len(node.args) >= 2
                and is_stripe(node.args[0])
                and _string_literal(node.args[1]) in {None, "api_version"}
            ):
                writes.append((None, 0))
            elif (
                isinstance(node.func, ast.Attribute)
                and is_dict(node.func.value)
                and node.func.attr
                in {"update", "clear", "pop", "popitem", "setdefault", "__setitem__"}
            ):
                writes.append((None, 0))
    return writes


def _is_test_file(path: Path) -> bool:
    return (
        any(part in {"test", "tests"} for part in path.parts[:-1])
        or path.name == "conftest.py"
        or (path.name.startswith("test_") and path.suffix == ".py")
    )


def _scan_stripe(path: str | Path, records: Iterable[ChangeRecord]) -> list[Match]:
    """Find S2 Python calls in a local repository without executing its code.

    A unique literal assignment anywhere in the scanned files supplies the
    default. Explicit per-call versions take precedence. Paths are repo-relative.
    """
    record = next((r for r in records if r.id == "S2" and r.provider == "stripe"), None)
    if record is None:
        return []
    root = Path(path)
    errors: list[OSError] = []
    paths = list(_python_files(root, errors.append))
    writes: list[tuple[str | None, int, Path]] = []
    for file in paths:
        if _is_test_file(file.relative_to(root)):
            continue
        try:
            source = _read_source(file)
            if source is None:
                continue
            tree = ast.parse(source, filename=str(file))
            writes.extend((value, line, file) for value, line in _version_writes(tree))
        except (OSError, UnicodeError, LookupError, SyntaxError, ValueError, RecursionError):
            # An unparseable file cannot establish a reliable repository default.
            writes.append((None, 0, file))
    unique = writes[0] if len(writes) == 1 and not errors else (None, 0, None)
    version, line, version_file = unique
    sdk_status = infer_sdk_status(root, record.stripe_python_sdk)
    if errors:
        source_kind = "unknown"
    elif writes:
        source_kind = "assignment"
    else:
        source_kind = "sdk" if sdk_status is not None else "unknown"
    matches = []
    for file in paths:
        try:
            source = _read_source(file)
        except (OSError, UnicodeError, SyntaxError, LookupError):
            continue
        if source is None:
            continue
        relative = file.relative_to(root).as_posix()
        matches.extend(
            match_python(
                source,
                relative,
                record=record,
                _repo_version=(version, line if file == version_file else 0),
                _repo_source=source_kind,
                _sdk_status=sdk_status,
            )
        )
    return matches


def scan_repo(path: str | Path, records: Iterable[ChangeRecord]) -> list[Match]:
    """Scan supported records without executing repository code."""
    from apisync.matcher.openai_base_url import REASON, repo_sets_base_url
    from apisync.matcher.openai_o1 import O1_ENV_NOTE, match_openai_python

    records = list(records)
    matches = _scan_stripe(path, records)
    record = next((r for r in records if r.id == "O1" and r.provider == "openai"), None)
    if record is not None:
        root = Path(path)
        custom_base_url = repo_sets_base_url(root)
        for file in _python_files(root, lambda error: None):
            try:
                source = _read_source(file)
            except (OSError, UnicodeError, SyntaxError, LookupError):
                continue
            if source is not None:
                found = match_openai_python(
                    source, file.relative_to(root).as_posix(), record, report_unproven=True
                )
                if custom_base_url:
                    found = [
                        replace(m, eligible_for_rewrite=False, reason=f"{REASON} {O1_ENV_NOTE}")
                        if m.finding_kind != "review_manually" else m
                        for m in found
                    ]
                matches.extend(found)
    return sorted(matches, key=lambda match: (match.file, match.start_line, match.record_id))
