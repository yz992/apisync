import json
from pathlib import Path

import pytest

from apisync.cli import EMPTY_MESSAGE, main
from apisync.matcher import scan_repo
from apisync.records.loader import load_records

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "demo"


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_demo_text_and_readme_match(capsys):
    before = snapshot(DEMO)
    assert main(["scan", str(DEMO)]) == 0
    output = capsys.readouterr().out
    readme = (ROOT / "README.md").read_text()
    fence = chr(96) * 3
    expected = readme.split(f"<!-- demo-output:start -->\n{fence}text\n", 1)[1].split(
        f"{fence}\n<!-- demo-output:end -->", 1
    )[0]
    assert output == expected
    assert output.startswith("Found 1 finding. Proposed 1 fix. 0 items to review manually.\n")
    assert "What breaks" in output
    assert "the Stripe SDK version" in output
    assert output.index("What to do") < output.index("Proposed diffs")
    assert output.index("Proposed diffs") < output.index("Sources")
    assert snapshot(DEMO) == before


def test_json_output_and_no_writes(capsys):
    before = snapshot(DEMO)
    assert main(["scan", str(DEMO), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["findings"] == [
        {
            "file": "app.py",
            "line": 7,
            "version_status": "affected",
            "version_source": "sdk",
            "eligible_for_rewrite": True,
            "record_id": "S2",
            "finding_kind": "match",
            "reason": None,
        }
    ]
    assert data["fixes"][0]["status"] == "proposed"
    assert data["fixes"][0]["diff"].startswith("--- a/app.py\n+++ b/app.py\n")
    assert data["message"] is None
    assert snapshot(DEMO) == before


def test_empty_scan_text_and_json(tmp_path, capsys):
    (tmp_path / "app.py").write_text("print('hello')\n")
    assert main(["scan", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert output.startswith(
        EMPTY_MESSAGE + " Only supported Python patterns were checked.\nSummary\n"
    )
    assert "Python files scanned: 1" in output
    assert "Other languages, dynamic values and runtime configuration were not checked." in output
    assert main(["scan", str(tmp_path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["findings"] == []
    assert data["fixes"] == []
    assert data["message"] == EMPTY_MESSAGE
    assert data["summary"]["python_files_scanned"] == 1
    assert data["summary"]["fixes_proposed"] == 0
    assert data["summary"]["items_to_review_manually"] == 0


def test_invalid_folder_is_an_error(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["scan", str(tmp_path / "missing")])
    assert exc.value.code == 2


def test_demo_is_excluded_from_parent_scan(tmp_path):
    record = next(r for r in load_records() if r.id == "S2")
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    source = 'import stripe\nstripe.Subscription.modify("sub", billing_cycle_anchor="now")\n'
    (tmp_path / "app.py").write_text(source)
    demo = tmp_path / "examples" / "demo"
    demo.mkdir(parents=True)
    (demo / "app.py").write_text(source + 'stripe.api_version = "2026-03-25.dahlia"\n')
    assert [(m.file, m.version_status) for m in scan_repo(tmp_path, [record])] == [
        ("app.py", "affected")
    ]
    assert len(scan_repo(demo, [record])) == 1
