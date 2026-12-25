"""Report the scope of a Python scan without including source text."""

import ast
import os
from collections import Counter
from pathlib import Path

from apisync.matcher.repo import _read_source
from apisync.matcher.stripe_s2 import SKIPPED_DIRECTORIES

SCOPE = (
    "Checked static Python patterns for Stripe S2 and OpenAI O1. "
    "Other languages, dynamic values and runtime configuration were not checked."
)


def scan_summary(root: Path) -> dict:
    """Count readable, parseable Python files and explain skipped entries."""
    scanned = 0
    skipped: Counter[str] = Counter()
    directories: Counter[str] = Counter()

    def on_error(error: OSError) -> None:
        directories["unreadable directory"] += 1

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=on_error):
        base = Path(directory)
        kept = []
        for name in sorted(dirs):
            if name in SKIPPED_DIRECTORIES or (base.name == "examples" and name == "demo"):
                directories["excluded directory"] += 1
            elif (base / name).is_symlink():
                directories["symlink directory"] += 1
            else:
                kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            path = base / name
            if path.suffix != ".py":
                continue
            if path.is_symlink():
                skipped["symlink"] += 1
                continue
            try:
                source = _read_source(path)
                if source is None:
                    skipped["oversized or non-regular file"] += 1
                    continue
                ast.parse(source)
            except (OSError, UnicodeError, LookupError):
                skipped["unreadable or invalid encoding"] += 1
                continue
            except (SyntaxError, ValueError, RecursionError):
                skipped["invalid Python"] += 1
                continue
            scanned += 1
    return {
        "python_files_scanned": scanned,
        "files_skipped": dict(skipped),
        "directories_not_scanned": dict(directories),
        "scope": SCOPE,
    }
