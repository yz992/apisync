"""Tests for local pull request description formatting."""

from pathlib import Path

from apisync.fixer import fix_records_repo
from apisync.matcher import scan_repo
from apisync.pr_description import build_pr_description
from apisync.records.loader import load_records

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "apisync-test"


def test_description_explains_proposal_and_manual_review(tmp_path):
    (tmp_path / "app.py").write_text(
        (EXAMPLE / "app.py").read_text()
        + '\nDEFAULT_MODEL = "gpt-4o-mini"\n'
    )
    records = [record for record in load_records() if record.id in {"S2", "O1"}]
    matches = scan_repo(tmp_path, records)
    fixes = fix_records_repo(tmp_path, matches, records)
    description = build_pr_description(matches, fixes, records)
    assert "## Proposed changes" in description
    assert "## Review manually" in description
    assert "gpt-4o-mini" in description
    assert "Confidence: medium" in description
    assert "https://developers.openai.com/api/docs/deprecations" in description
    assert "`app.py:" in description
    assert "never merges" in description
    proposal = description.split("## Review manually")[0]
    assert proposal.count("Confidence:") == 1
    assert proposal.count("Source:") == 1
    assert "client.responses.create(" not in description


def test_empty_description_has_no_proposals():
    description = build_pr_description([], [], load_records())
    assert "No safe changes proposed." in description
    assert "No items found." in description
