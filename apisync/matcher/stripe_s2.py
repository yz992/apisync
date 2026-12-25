"""Find S2 calls without importing or executing the scanned code."""

import ast
import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import PurePath
from typing import Literal

from apisync.matcher.stripe_client import client_calls
from apisync.records.loader import load_records
from apisync.records.models import ChangeRecord

VersionStatus = Literal["affected", "older", "unknown"]
VersionSource = Literal["per_call", "assignment", "client_constructor", "sdk", "model", "unknown"]
MAX_SOURCE_BYTES = 500 * 1024
SKIPPED_DIRECTORIES = frozenset(
    {".git", ".venv", "venv", "env", "node_modules", "build", "dist", "__pycache__"}
)


@dataclass(frozen=True)
class Match:
    file: str
    start_line: int
    end_line: int
    snippet: str
    record_id: str
    eligible_for_rewrite: bool
    version_status: VersionStatus
    version_source: VersionSource = "unknown"
    finding_kind: Literal["match", "review_manually"] = "match"
    reason: str | None = None


@lru_cache
def _default_s2_record() -> ChangeRecord:
    return next(record for record in load_records() if record.id == "S2")


def version_status(version: str | None, target: str | None = None) -> VersionStatus:
    """Compare a known Stripe version with the record's target version."""
    target = target or _default_s2_record().api_version
    pattern = r"\d{4}-\d{2}-\d{2}\.[a-z]+"
    if not isinstance(version, str) or not isinstance(target, str):
        return "unknown"
    if not re.fullmatch(pattern, version) or not re.fullmatch(pattern, target):
        return "unknown"
    try:
        version_date = date.fromisoformat(version[:10])
        target_date = date.fromisoformat(target[:10])
    except ValueError:
        return "unknown"
    if version == target:
        return "affected"
    if version_date < target_date:
        return "older"
    if version_date > target_date:
        return "affected"
    return "unknown"


def _string_literal(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _stripe_aliases(tree: ast.Module) -> set[str]:
    """Accept module imports only when the name is never rebound anywhere."""
    imports: dict[str, int] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name == "stripe":
                    name = alias.asname or "stripe"
                    imports[name] = imports.get(name, 0) + 1

    rebound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            rebound.add(node.id)
        elif isinstance(node, ast.arg):
            rebound.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            rebound.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            rebound.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            rebound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            rebound.add(node.rest)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(alias.name == "*" for alias in node.names):
                return set()
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                if not (
                    isinstance(node, ast.Import) and alias.name == "stripe" and node in tree.body
                ):
                    rebound.add(name)
    return {name for name, count in imports.items() if count == 1 and name not in rebound}


def _stripe_attribute(node: ast.AST, aliases: set[str], attribute: str) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == attribute
        and isinstance(node.value, ast.Name)
        and node.value.id in aliases
    )


def _module_version(
    tree: ast.Module, aliases: set[str], fallback: str | None
) -> tuple[str | None, int, VersionSource]:
    """Use only a single unconditional literal assignment to stripe.api_version."""
    writes = [
        node
        for node in ast.walk(tree)
        if _stripe_attribute(node, aliases, "api_version")
        and isinstance(node.ctx, (ast.Store, ast.Del))
    ]
    if not writes:
        return fallback, 0, "assignment" if fallback is not None else "unknown"
    if len(writes) == 1:
        for statement in tree.body:
            if (
                isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and statement.targets[0] is writes[0]
            ):
                return (
                    _string_literal(statement.value),
                    statement.end_lineno or statement.lineno,
                    "assignment",
                )
    return None, 0, "assignment"


def match_python(
    source: str,
    file: str,
    *,
    api_version: str | None = None,
    record: ChangeRecord | None = None,
    _repo_version: tuple[str | None, int] | None = None,
    _repo_source: VersionSource = "unknown",
    _sdk_status: VersionStatus | None = None,
) -> list[Match]:
    """Find S2 calls in Python text. Invalid, oversized and excluded files are skipped.

    api_version is an optional known project version. A literal per-call
    stripe_version takes precedence over a module assignment and the fallback.
    """
    path = PurePath(file)
    if (
        path.suffix != ".py"
        or any(part in SKIPPED_DIRECTORIES for part in path.parts[:-1])
        or len(source.encode("utf-8")) > MAX_SOURCE_BYTES
    ):
        return []
    try:
        tree = ast.parse(source, filename=file)
    except (SyntaxError, ValueError, RecursionError):
        return []
    aliases = _stripe_aliases(tree)
    record = record or _default_s2_record()
    if record.id != "S2" or record.provider != "stripe":
        return []
    if _repo_version is None:
        default_version, version_line, default_source = _module_version(tree, aliases, api_version)
    else:
        default_version, version_line = _repo_version
        default_source = _repo_source
    clients = client_calls(tree)
    matches = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node in clients:
            call = clients[node]
            anchor = call.params["billing_cycle_anchor"]
            source_kind: VersionSource = call.version.source
            if source_kind == "sdk":
                status = _sdk_status or "unknown"
            else:
                status = version_status(call.version.value, record.api_version)
            eligible = _string_literal(anchor) in {"now", "unchanged"} and status == "affected"
        else:
            method = node.func
            if method.attr not in {"modify", "resume"} or not _stripe_attribute(
                method.value, aliases, "Subscription"
            ):
                continue
            anchors = [kw.value for kw in node.keywords if kw.arg == "billing_cycle_anchor"]
            versions = [kw.value for kw in node.keywords if kw.arg == "stripe_version"]
            if len(anchors) != 1 or len(versions) > 1:
                continue
            has_expansion = any(kw.arg is None for kw in node.keywords)
            effective_version = (
                _string_literal(versions[0])
                if versions
                else None
                if has_expansion or node.lineno <= version_line
                else default_version
            )
            source_kind = "per_call" if versions or has_expansion else default_source
            if source_kind == "sdk" and _sdk_status is not None:
                status = _sdk_status
            else:
                status = version_status(effective_version, record.api_version)
            eligible = (
                _string_literal(anchors[0]) in {"now", "unchanged"}
                and status == "affected"
                and not has_expansion
            )
        snippet = ast.get_source_segment(source, node)
        if snippet is not None and node.end_lineno is not None:
            matches.append(
                Match(
                    file,
                    node.lineno,
                    node.end_lineno,
                    snippet,
                    record.id,
                    eligible,
                    status,
                    source_kind,
                )
            )
    return sorted(matches, key=lambda match: (match.start_line, match.end_line))
