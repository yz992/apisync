"""Command-line interface for read-only local scans."""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date
from pathlib import Path

from apisync.fixer import FileFix, fix_records_repo
from apisync.github_pr import GitHubError, open_pull_request
from apisync.matcher import Match, scan_repo
from apisync.matcher.scan_summary import scan_summary
from apisync.records.loader import load_records
from apisync.records.models import ChangeRecord, ModelRenameFix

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


def _when(record: ChangeRecord, match: Match) -> str:
    if record.shutdown_date:
        day = record.shutdown_date
        label = f"Shutdown on {day.day} {day:%B %Y}."
        days = max(0, (day - date.today()).days)
        return f"{label} {days} days left."
    if record.effective_date:
        day = record.effective_date
        return f"Effective on {day.day} {day:%B %Y}."
    if record.api_version:
        sources = {
            "per_call": "the call",
            "assignment": "a Stripe version assignment",
            "client_constructor": "the Stripe client",
            "sdk": "the Stripe SDK version",
            "unknown": "an unknown source",
        }
        source = sources.get(match.version_source, "an unknown source")
        status = {
            "affected": "affected",
            "older": "older",
            "unknown": "unknown",
        }[match.version_status]
        return (
            f"Applies to Stripe API {record.api_version} or later. "
            f"This call's version is {status}, based on {source}."
        )
    return "No date is recorded for this change."


def _plain_explanation(explanation: str) -> str:
    # The fix explanations retain their full links in JSON. Text lists links once at the end.
    return explanation.split(" Compatibility: ", 1)[0].split(" Source: ", 1)[0].rstrip(".")


def _text(
    matches: list[Match], fixes: list[FileFix], records: dict[str, ChangeRecord]
) -> str:
    proposed = sum(len(fix.changes) for fix in fixes if fix.status == "fixed")
    manual = max(0, len(matches) - proposed)
    if matches:
        finding_word = "finding" if len(matches) == 1 else "findings"
        fix_word = "fix" if proposed == 1 else "fixes"
        item_word = "item" if manual == 1 else "items"
        lines = [
            f"Found {len(matches)} {finding_word}. Proposed {proposed} {fix_word}. "
            f"{manual} {item_word} to review manually.\n"
        ]
    else:
        return EMPTY_MESSAGE + " Only supported Python patterns were checked.\n"

    by_file = {fix.file: fix for fix in fixes}
    changes = {
        fix.file: list(fix.changes) for fix in fixes if fix.status == "fixed"
    }
    links = []
    for match in matches:
        record = records[match.record_id]
        lines.append(f"\n{match.file}:{match.start_line} ({record.provider})\n")
        lines.append(f"  What breaks\n    {record.summary}\n")
        lines.append(f"  When\n    {_when(record, match)}\n")
        lines.append("  What to do\n")
        fix = by_file.get(match.file)
        change = None
        if match.eligible_for_rewrite and fix and fix.status == "fixed":
            pending = changes[match.file]
            for index, candidate in enumerate(pending):
                if candidate.line == match.start_line:
                    change = pending.pop(index)
                    break
        if change:
            lines.append(f"    {_plain_explanation(change.explanation)}.\n")
        else:
            lines.append("    Review manually. No safe fix was proposed.\n")
            reasons = []
            if match.reason:
                reasons.append(match.reason)
            if fix and fix.status == "no_safe_fix" and fix.reason and fix.reason not in reasons:
                reasons.append(fix.reason)
            for reason in reasons:
                lines.append(f"    {reason}\n")
        urls = [str(record.source_url)]
        if isinstance(record.fix, ModelRenameFix):
            urls.extend(map(str, record.fix.compatibility_urls))
        for url in urls:
            if url not in links:
                links.append(url)

    if any(fix.status == "fixed" for fix in fixes):
        lines.append("\nProposed diffs\n")
    for fix in fixes:
        if fix.status != "fixed":
            continue
        if _omit_diff(fix, matches):
            lines.append(
                f"{fix.file}\nDiff omitted because the file contains values for manual review.\n"
            )
        else:
            lines.append(fix.diff)
    lines.append("\nSources\n")
    lines.extend(f"{url}\n" for url in links)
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


def _pull_request(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    app_id = os.environ.get("APISYNC_APP_ID")
    key_path = os.environ.get("APISYNC_PRIVATE_KEY_PATH")
    if not app_id or not key_path:
        parser.error("set APISYNC_APP_ID and APISYNC_PRIVATE_KEY_PATH first")
    try:
        print(open_pull_request(args.repo, app_id, key_path, dry_run=args.dry_run))
    except GitHubError as error:
        print(f"apisync: {error}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="apisync")
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan", help="Find Stripe S2 and OpenAI O1 calls in a local folder")
    scan.add_argument("path", type=Path, help="Local repository folder")
    scan.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    pr = commands.add_parser("pr", help="Open a draft pull request using your GitHub App")
    pr.add_argument("repo", help="owner/name")
    pr.add_argument("--dry-run", action="store_true", help="Show the changes, write nothing")
    args = parser.parse_args(argv)
    if args.command == "pr":
        return _pull_request(parser, args)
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
        rendered = _text(matches, fixes, {record.id: record for record in records})
        body, separator, sources = rendered.partition("\nSources\n")
        print(body, end="")
        print(_summary_text(summary), end="")
        if separator:
            print(separator + sources, end="")
    return 0
