"""Format scan results as a draft pull request description."""

from collections.abc import Iterable

from apisync.fixer import FileFix
from apisync.matcher import Match
from apisync.records.models import ChangeRecord


def build_pr_description(
    matches: Iterable[Match], fixes: Iterable[FileFix], records: Iterable[ChangeRecord]
) -> str:
    """Describe proposals and manual reviews without including source excerpts."""
    by_id = {record.id: record for record in records}
    by_file = {fix.file: fix for fix in fixes}
    pending = {
        file: list(fix.changes) for file, fix in by_file.items() if fix.status == "fixed"
    }
    proposed = []
    manual = []
    for match in matches:
        record = by_id[match.record_id]
        changes = pending.get(match.file, [])
        change = None
        if match.eligible_for_rewrite:
            for index, candidate in enumerate(changes):
                if candidate.line == match.start_line:
                    change = changes.pop(index)
                    break
        location = f"`{match.file}:{match.start_line}`"
        if change:
            text = change.explanation
            if "Confidence:" not in text:
                text += f" Confidence: {record.fix.confidence}."
            if f"Source: {record.source_url}" not in text:
                text += f" Source: {record.source_url}"
            proposed.append(f"- {location} — {text}")
        else:
            fix = by_file.get(match.file)
            reason = match.reason or (fix.reason if fix else None) or "No safe fix was proposed."
            manual.append(f"- {location} — {record.summary} {reason} Source: {record.source_url}")

    sections = [
        "## Proposed changes\n" + ("\n".join(proposed) or "No safe changes proposed."),
        "## Review manually\n" + ("\n".join(manual) or "No items found."),
        "Review the diff and run your tests before merging. apisync never merges pull requests.",
    ]
    return "\n\n".join(sections) + "\n"
