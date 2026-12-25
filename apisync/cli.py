"""Command-line interface for read-only local scans."""

import argparse
import json
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date
from pathlib import Path

from apisync.fixer import FileFix, fix_records_repo
from apisync.matcher import Match, scan_repo
from apisync.matcher.scan_summary import scan_summary
from apisync.records.loader import load_records

EMPTY_MESSAGE = "No findings in the checked patterns."


def _finding(match: Match, shutdowns: dict) -> dict:
    result = {
        "file": match.file,
        "line": match.start_line,
        "version_status": match.version_status,
        "version_source": match.version_source,
        "eligible_for_rewrite": match.eligible_for_rewrite,
        "record_id": match.record_id,
        "finding_kind": match.finding_kind,
        "reason": match.reason,
    }
    if match.record_id in shutdowns:
        result["days_left"] = max(0, (shutdowns[match.record_id] - date.today()).days)
        result["fix_status"] = "eligible" if match.eligible_for_rewrite else "no_safe_fix"
    return result


def _omit_diff(fix: FileFix, matches: list[Match]) -> bool:
    """Keep source excerpts out of reports for manual OpenAI reviews."""
    return any(
        m.file == fix.file and m.record_id == "O1" and m.finding_kind == "review_manually"
        for m in matches
    ) or any(name in fix.diff.lower() for name in ("base_url", "api_key"))


def _fix_output(fix: FileFix, matches: list[Match]) -> dict:
    result = {**asdict(fix), "status": "proposed" if fix.status == "fixed" else fix.status}
    if fix.diff and _omit_diff(fix, matches):
        result["diff"] = ""
        result["diff_omitted"] = True
    return result


def _text(matches: list[Match], fixes: list[FileFix], shutdowns: dict) -> str:
    if not matches:
        return EMPTY_MESSAGE + "\n"
    lines = []
    for match in matches:
        eligible = "yes" if match.eligible_for_rewrite else "no"
        extra = ""
        if match.record_id in shutdowns:
            days = max(0, (shutdowns[match.record_id] - date.today()).days)
            extra += f"  days_left={days}"
        if match.finding_kind == "review_manually":
            extra += "  review manually"
        elif match.reason:
            extra += f"  no safe fix: {match.reason}"
        lines.append(
            f"{match.file}:{match.start_line}  {match.record_id}  version={match.version_status}  "
            f"source={match.version_source}  eligible={eligible}{extra}\n"
        )
    for fix in fixes:
        lines.append(f"\n{fix.file}\n")
        if fix.status == "no_safe_fix":
            lines.append(f"No safe fix: {fix.reason}\n")
            continue
        for change in fix.changes:
            lines.append(f"  Line {change.line}: {change.explanation}\n")
        if _omit_diff(fix, matches):
            lines.append("Diff omitted because the file contains values for manual review.\n")
        else:
            lines.append("Proposed diff\n")
            lines.append(fix.diff)
    return "".join(lines)


def _summary_text(summary: dict) -> str:
    def counts(values: dict) -> str:
        return ", ".join(f"{reason}={count}" for reason, count in values.items()) or "none"

    return (
        f"Summary\nPython files scanned: {summary['python_files_scanned']}\n"
        f"Files skipped: {counts(summary['files_skipped'])}\n"
        f"Directories not scanned: {counts(summary['directories_not_scanned'])}\n"
        f"Fixes proposed: {summary['fixes_proposed']}\n"
        f"Items to review manually: {summary['items_to_review_manually']}\n"
        f"{summary['scope']}\n"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="apisync")
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan", help="Find Stripe S2 and OpenAI O1 calls in a local folder")
    scan.add_argument("path", type=Path, help="Local repository folder")
    scan.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    args = parser.parse_args(argv)
    if not args.path.is_dir() or args.path.is_symlink():
        parser.error("path must be a local directory, not a symlink")

    records = [record for record in load_records() if record.id in {"S2", "O1"}]
    shutdowns = {record.id: record.shutdown_date for record in records if record.shutdown_date}
    matches = scan_repo(args.path, records)
    fixes = fix_records_repo(args.path, matches, records)
    proposed = sum(len(fix.changes) for fix in fixes if fix.status == "fixed")
    summary = scan_summary(args.path)
    summary["fixes_proposed"] = proposed
    summary["items_to_review_manually"] = max(0, len(matches) - proposed)
    if args.json:
        result = {
            "findings": [_finding(match, shutdowns) for match in matches],
            "fixes": [
                _fix_output(fix, matches) for fix in fixes
            ],
            "message": None if matches else EMPTY_MESSAGE,
            "summary": summary,
        }
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(_text(matches, fixes, shutdowns), end="")
        print(_summary_text(summary), end="")
    return 0
