"""Combine supported proposals into one read-only diff per file."""

import tokenize
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

from apisync.fixer.openai_o1 import _fix_openai_file
from apisync.fixer.stripe_s2 import FileFix, UnsafeFix, _diff, _fix_file, _read_fix_source
from apisync.matcher import Match, scan_repo
from apisync.matcher.openai_o1 import O1_ENV_NOTE
from apisync.records.models import ChangeRecord, DeterministicFix, ModelRenameFix


def fix_records_repo(
    path: str | Path, matches: Iterable[Match], records: Iterable[ChangeRecord]
) -> list[FileFix]:
    """Propose combined S2/O1 changes without writing files."""
    supported = {}
    for record in records:
        if (
            record.id == "S2"
            and record.provider == "stripe"
            and isinstance(record.fix, DeterministicFix)
        ):
            supported[record.id] = record
        elif (
            record.id == "O1"
            and record.provider == "openai"
            and isinstance(record.fix, ModelRenameFix)
        ):
            supported[record.id] = record
        else:
            raise ValueError("Only the S2 and O1 fix rules are supported.")
    grouped = defaultdict(list)
    for match in matches:
        grouped[match.file].append(match)
    if not grouped:
        return []
    root = Path(path)
    fresh = Counter(scan_repo(root, supported.values()))
    results = []
    for file, findings in sorted(grouped.items()):
        eligible = [m for m in findings if m.eligible_for_rewrite and m.record_id in supported]
        try:
            if not eligible:
                reason = next((m.reason for m in findings if m.reason), "No eligible matches.")
                raise UnsafeFix(reason)
            if Counter(eligible) - fresh:
                raise UnsafeFix("A match is stale or no longer eligible.")
            remaining = Counter(
                {
                    m: count
                    for m, count in fresh.items()
                    if m.file == file and m.eligible_for_rewrite
                }
            ) - Counter(eligible)
            if remaining:
                raise UnsafeFix("Some eligible matches in this file were not supplied.")
            if any(c in file for c in "\r\n\t"):
                raise UnsafeFix("The file name cannot be represented safely in a diff.")
            relative = Path(file)
            if relative.is_absolute() or ".." in relative.parts or root.is_symlink():
                raise UnsafeFix("The file is outside the repository or is a symlink.")
            current = root
            for part in relative.parts:
                current = current / part
                if current.is_symlink():
                    raise UnsafeFix("The file is a symlink.")
            original = source = _read_fix_source(current)
            changes = []
            for record_id in ("S2", "O1"):
                selected = [m for m in eligible if m.record_id == record_id]
                if not selected:
                    continue
                if record_id == "S2":
                    record = supported[record_id]
                    rule = record.fix.literal_rule
                    if (
                        rule.parameter_name != "billing_cycle_anchor"
                        or rule.output_key != "type"
                        or not {"now", "unchanged"}.issubset(rule.allowed_values)
                    ):
                        raise UnsafeFix("Unsupported S2 literal rule.")
                    result, source = _fix_file(file, source, selected, record)
                else:
                    result, source = _fix_openai_file(file, source, selected, supported[record_id])
                changes.extend(result.changes)
            changes.sort(key=lambda change: change.line)
            results.append(FileFix(file, "fixed", _diff(file, original, source), tuple(changes)))
        except (
            OSError,
            UnicodeError,
            SyntaxError,
            ValueError,
            tokenize.TokenError,
            RecursionError,
        ) as exc:
            reason = str(exc)
            if any(m.record_id == "O1" for m in findings) and O1_ENV_NOTE not in reason:
                reason = f"{reason} {O1_ENV_NOTE}"
            results.append(FileFix(file, "no_safe_fix", "", (), reason))
    return results
