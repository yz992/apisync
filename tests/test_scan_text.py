"""Tests for the human-readable scan display."""

import json

from apisync.cli import main


def test_proposal_order_and_warnings(tmp_path, capsys):
    (tmp_path / "app.py").write_text(
        "from openai import OpenAI\nclient = OpenAI()\n"
        'client.responses.create(model="gpt-4o-mini", input=prompt)\n'
    )
    main(["scan", str(tmp_path)])
    output = capsys.readouterr().out
    assert output.startswith("Found 1 finding. Proposed 1 fix. 0 items to review manually.\n")
    assert "app.py:3 (openai)" in output
    assert "Shutdown on 14 January 2027." in output
    assert "may behave and cost differently" in output
    assert "Test your prompts" in output
    assert "cannot see environment variables set outside the repo" in output
    assert "content could not be checked" in output
    assert "Confidence: medium" in output
    assert output.index("What breaks") < output.index("When") < output.index("What to do")
    assert output.index("What to do") < output.index("Proposed diffs") < output.index("Sources")
    assert "https://" not in output.split("\nSources\n")[0]
    assert "https://developers.openai.com/api/docs/deprecations" in output.split("\nSources\n")[1]


def test_manual_review_keeps_reason_and_json(tmp_path, capsys):
    (tmp_path / "app.py").write_text(
        "from openai import AzureOpenAI\nclient = AzureOpenAI()\n"
        'client.responses.create(model="gpt-4o-mini", input="Hi")\n'
    )
    main(["scan", str(tmp_path)])
    output = capsys.readouterr().out
    assert output.startswith("Found 1 finding. Proposed 0 fixes. 1 item to review manually.")
    assert "app.py:3" in output
    assert "No safe fix was proposed" in output
    assert "Azure client requires manual review" in output
    assert "Proposed diffs" not in output
    main(["scan", str(tmp_path), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["findings"][0]["finding_kind"] == "review_manually"
    assert data["findings"][0]["fix_status"] == "no_safe_fix"
    assert data["fixes"][0]["status"] == "no_safe_fix"
