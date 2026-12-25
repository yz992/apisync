"""Propose S2 changes in memory, preserving the original source formatting."""

import ast
import codecs
import copy
import difflib
import io
import os
import re
import stat
import tokenize
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from apisync.matcher import Match, match_python, scan_repo
from apisync.matcher.stripe_client import client_calls
from apisync.matcher.stripe_s2 import MAX_SOURCE_BYTES
from apisync.records.loader import load_records
from apisync.records.models import ChangeRecord, DeterministicFix


@dataclass(frozen=True)
class Change:
    line: int
    explanation: str


@dataclass(frozen=True)
class FileFix:
    file: str
    status: Literal["fixed", "no_safe_fix"]
    diff: str
    changes: tuple[Change, ...]
    reason: str | None = None


class UnsafeFix(ValueError):
    """The proposed change cannot be proved safe."""


def _read_fix_source(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SOURCE_BYTES:
            raise UnsafeFix("The file is too large or is not a regular source file.")
        data = stream.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise UnsafeFix("The file is too large.")
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    if data.startswith(codecs.BOM_UTF8) or codecs.lookup(encoding).name != "utf-8":
        raise UnsafeFix("Only UTF-8 files without a byte-order mark are supported.")
    return data.decode("utf-8")


def _lines(source: str) -> list[str]:
    # Python source lines use CR, LF or CRLF. Other Unicode separators are text.
    return re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", source)


def _offsets(source: str) -> tuple[list[str], list[int]]:
    lines = _lines(source)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    return lines, starts


def _span(node: ast.AST, lines: list[str], starts: list[int]) -> tuple[int, int]:
    def position(line: int, byte_column: int) -> int:
        prefix = lines[line - 1].encode("utf-8")[:byte_column].decode("utf-8")
        return starts[line - 1] + len(prefix)

    return position(node.lineno, node.col_offset), position(node.end_lineno, node.end_col_offset)


def _literal_text(node: ast.AST, source: str, lines: list[str], starts: list[int]) -> tuple:
    if not isinstance(node, ast.Constant) or node.value not in {"now", "unchanged"}:
        raise UnsafeFix("The anchor is not a supported string literal.")
    start, end = _span(node, lines, starts)
    literal = source[start:end]
    tokens = list(tokenize.generate_tokens(io.StringIO(literal).readline))
    significant = [
        token
        for token in tokens
        if token.type not in {tokenize.NEWLINE, tokenize.NL, tokenize.ENDMARKER}
    ]
    if len(significant) != 1 or significant[0].type != tokenize.STRING:
        raise UnsafeFix("The anchor must be one string token.")
    return start, end, '{"type": ' + literal + "}"


def _diff(file: str, original: str, rewritten: str) -> str:
    output = []
    for line in difflib.unified_diff(
        _lines(original)[:-1] if _lines(original)[-1] == "" else _lines(original),
        _lines(rewritten)[:-1] if _lines(rewritten)[-1] == "" else _lines(rewritten),
        fromfile=f"a/{file}",
        tofile=f"b/{file}",
    ):
        if line.endswith(("\n", "\r")):
            output.append(line)
        else:
            output.append(line + "\n\\ No newline at end of file\n")
    return "".join(output)


def _key(match: Match) -> tuple[int, int, str]:
    return match.start_line, match.end_line, match.snippet


def _explanation(match: Match, value: str, record: ChangeRecord) -> str:
    sources = {
        "per_call": "per-call Stripe version",
        "assignment": "stripe.api_version assignment",
        "client_constructor": "StripeClient constructor",
        "sdk": "Stripe SDK version",
        "unknown": "unknown",
    }
    return (
        f'Wrap billing_cycle_anchor "{value}" in an object with a type field. '
        f"API version: {match.version_status}, determined by {sources[match.version_source]}. "
        f"Confidence: {record.fix.confidence}. Source: {record.source_url}"
    )


def _fix_file(
    file: str, source: str, matches: list[Match], record: ChangeRecord
) -> tuple[FileFix, str]:
    tree = ast.parse(source, type_comments=True)
    lines, starts = _offsets(source)
    clients = client_calls(tree)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

    def inside_fstring(node: ast.AST) -> bool:
        while node in parents:
            node = parents[node]
            if isinstance(node, ast.JoinedStr):
                return True
        return False

    wanted = Counter(_key(match) for match in matches)
    calls: dict[tuple[int, int, str], list[ast.Call]] = defaultdict(list)
    ranges = {(start, end) for start, end, _ in wanted}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (node.lineno, node.end_lineno) in ranges:
            segment = ast.get_source_segment(source, node)
            if segment is not None:
                calls[(node.lineno, node.end_lineno, segment)].append(node)

    edits = []
    replacements: set[int] = set()
    changes = []
    call_spans = []
    for key, count in wanted.items():
        candidates = calls.get(key, [])
        if len(candidates) != count:
            raise UnsafeFix("A match is stale or its position is ambiguous.")
        matching = [match for match in matches if _key(match) == key]
        for call, match in zip(candidates, matching, strict=True):
            if inside_fstring(call):
                raise UnsafeFix("Calls inside f-strings cannot be safely rewritten.")
            if call in clients:
                anchor = clients[call].params.get("billing_cycle_anchor")
            else:
                anchors = [kw.value for kw in call.keywords if kw.arg == "billing_cycle_anchor"]
                anchor = anchors[0] if len(anchors) == 1 else None
            if anchor is None:
                raise UnsafeFix("The matched call has no unique anchor.")
            start, end, replacement = _literal_text(anchor, source, lines, starts)
            if id(anchor) in replacements:
                raise UnsafeFix("Two matches refer to the same literal.")
            replacements.add(id(anchor))
            edits.append((start, end, replacement))
            call_spans.append(_span(call, lines, starts))
            changes.append(Change(call.lineno, _explanation(match, anchor.value, record)))

    edits.sort()
    if any(left[1] > right[0] for left, right in zip(edits, edits[1:], strict=False)):
        raise UnsafeFix("The proposed edits overlap.")

    rewritten = source
    for start, end, replacement in reversed(edits):
        rewritten = rewritten[:start] + replacement + rewritten[end:]

    class WrapAnchors(ast.NodeTransformer):
        def visit_Constant(self, node: ast.Constant) -> ast.AST:
            if id(node) in replacements:
                return ast.Dict(keys=[ast.Constant(value="type")], values=[copy.deepcopy(node)])
            return node

    expected = WrapAnchors().visit(tree)
    actual = ast.parse(rewritten, type_comments=True)
    if ast.dump(expected) != ast.dump(actual):
        raise UnsafeFix("The rewritten syntax tree differs beyond the intended anchor values.")

    fixed_segments = set()
    for call_start, call_end in call_spans:
        segment = source[call_start:call_end]
        for start, end, replacement in reversed(edits):
            if call_start <= start and end <= call_end:
                segment = segment[: start - call_start] + replacement + segment[end - call_start :]
        fixed_segments.add(segment)
    checked = match_python(
        rewritten,
        file,
        record=record,
        _repo_version=(record.api_version, 0),
        _repo_source="assignment",
        _sdk_status="affected",
    )
    if any(match.eligible_for_rewrite and match.snippet in fixed_segments for match in checked):
        raise UnsafeFix("The matcher still considers a rewritten call eligible.")

    changes.sort(key=lambda change: change.line)
    return FileFix(file, "fixed", _diff(file, source, rewritten), tuple(changes)), rewritten


def fix_repo(
    path: str | Path, matches: Iterable[Match], record: ChangeRecord | None = None
) -> list[FileFix]:
    """Return proposed diffs per file. This function never writes to the repository.

    Pass matches from scan_repo for the same repository and record. Matches are
    checked again against the current repository before any diff is proposed.
    Supply all eligible matches for each file to ensure the result is idempotent.
    """
    if record is None:
        record = next(item for item in load_records() if item.id == "S2")
    if record.id == "O1" and record.provider == "openai":
        from apisync.fixer.multi import fix_records_repo

        return fix_records_repo(path, matches, [record])
    if (
        record.id != "S2"
        or record.provider != "stripe"
        or not isinstance(record.fix, DeterministicFix)
        or record.fix.literal_rule.parameter_name != "billing_cycle_anchor"
        or record.fix.literal_rule.output_key != "type"
        or not {"now", "unchanged"}.issubset(record.fix.literal_rule.allowed_values)
    ):
        raise ValueError("The fixer requires the S2 deterministic anchor record.")

    grouped: dict[str, list[Match]] = defaultdict(list)
    for match in matches:
        grouped[match.file].append(match)
    if not grouped:
        return []

    root = Path(path)
    fresh = Counter(scan_repo(root, [record]))
    results = []
    for file, file_matches in sorted(grouped.items()):
        eligible = [m for m in file_matches if m.record_id == "S2" and m.eligible_for_rewrite]
        try:
            if not eligible:
                raise UnsafeFix("No eligible S2 matches.")
            if Counter(eligible) - fresh:
                raise UnsafeFix("A match is stale or no longer eligible.")
            remaining = Counter(
                {
                    match: count
                    for match, count in fresh.items()
                    if match.file == file and match.eligible_for_rewrite
                }
            ) - Counter(eligible)
            if remaining:
                raise UnsafeFix("Some eligible matches in this file were not supplied.")
            if any(character in file for character in "\r\n\t"):
                raise UnsafeFix("The file name cannot be represented safely in a diff.")
            relative = Path(file)
            if relative.is_absolute() or ".." in relative.parts or root.is_symlink():
                raise UnsafeFix("The file is outside the repository or is a symlink.")
            current = root
            for part in relative.parts:
                current = current / part
                if current.is_symlink():
                    raise UnsafeFix("The file is a symlink.")
            source = _read_fix_source(current)
            result, _ = _fix_file(file, source, eligible, record)
            results.append(result)
        except (
            UnsafeFix,
            OSError,
            UnicodeError,
            SyntaxError,
            ValueError,
            tokenize.TokenError,
            RecursionError,
        ) as exc:
            results.append(FileFix(file, "no_safe_fix", "", (), str(exc)))
    return results
