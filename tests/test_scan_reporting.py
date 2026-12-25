"""Regression tests for Python scan reporting."""

import json

import pytest

from apisync.cli import main
from apisync.matcher import scan_repo
from apisync.records.loader import load_records


@pytest.fixture
def o1():
    return next(record for record in load_records() if record.id == "O1")


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        (
            'from openai import OpenAI\nc = OpenAI(base_url="https://private.example", '
            'api_key="private-key")',
            "Custom base_url",
        ),
        ("from openai import AzureOpenAI\nc = AzureOpenAI()", "Azure client"),
        ("from openai import AsyncAzureOpenAI as Azure\nc = Azure()", "Azure client"),
        ("c = make_client()", "could not be verified"),
    ],
)
def test_unproven_model_calls_are_manual(tmp_path, o1, capsys, setup, reason):
    (tmp_path / "app.py").write_text(
        setup + '\nc.responses.create(model="gpt-4o-mini", input="Hi")\n'
    )
    (match,) = scan_repo(tmp_path, [o1])
    assert match.finding_kind == "review_manually"
    assert not match.eligible_for_rewrite
    assert match.start_line == setup.count("\n") + 2
    assert reason in match.reason
    assert match.snippet == ""
    for args in ([], ["--json"]):
        main(["scan", str(tmp_path), *args])
        output = capsys.readouterr().out
        assert "private.example" not in output
        assert "private-key" not in output
        assert reason in output
        if args:
            data = json.loads(output)
            assert data["findings"][0]["finding_kind"] == "review_manually"
            assert data["summary"]["items_to_review_manually"] == 1
        else:
            assert "review manually" in output.lower()
            assert output.index("Summary") > output.lower().index("review manually")


def test_comments_and_docstrings_are_not_findings(tmp_path, o1):
    (tmp_path / "app.py").write_text(
        '"""gpt-4o"""\n# gpt-4o-mini\n'
        'class Example:\n    """gpt-4.1"""\n'
        '    def run(self):\n        """gpt-4o"""\n        pass\n'
    )
    assert scan_repo(tmp_path, [o1]) == []


def test_mixed_clients_keep_existing_eligibility_and_hide_source(tmp_path, o1, capsys):
    (tmp_path / "app.py").write_text(
        "from openai import OpenAI\n"
        'custom = OpenAI(base_url="https://private.example", api_key="private-key")\n'
        "normal = OpenAI()\n"
        'custom.responses.create(model="gpt-4o-mini", input="Hi")\n'
        'normal.responses.create(model="gpt-4o", input="Hi")\n'
    )
    matches = scan_repo(tmp_path, [o1])
    assert [m.eligible_for_rewrite for m in matches] == [False, True]
    main(["scan", str(tmp_path), "--json"])
    output = capsys.readouterr().out
    data = json.loads(output)
    assert data["summary"]["fixes_proposed"] == 1
    assert data["summary"]["items_to_review_manually"] == 1
    assert "private.example" not in output
    assert "private-key" not in output


def test_summary_explains_skips_and_limits(tmp_path, capsys):
    (tmp_path / "ok.py").write_text("pass\n")
    (tmp_path / "bad.py").write_text("def broken(\n")
    (tmp_path / "large.py").write_text("#" * (500 * 1024 + 1))
    (tmp_path / "link.py").symlink_to(tmp_path / "ok.py")
    (tmp_path / "venv").mkdir()
    (tmp_path / "venv" / "hidden.py").write_text("pass\n")
    (tmp_path / "app.ts").write_text("const x = 1")
    main(["scan", str(tmp_path), "--json"])
    data = json.loads(capsys.readouterr().out)
    summary = data["summary"]
    assert summary["python_files_scanned"] == 1
    assert summary["files_skipped"] == {
        "invalid Python": 1,
        "oversized or non-regular file": 1,
        "symlink": 1,
    }
    assert summary["directories_not_scanned"] == {"excluded directory": 1}
    assert summary["fixes_proposed"] == 0
    assert summary["items_to_review_manually"] == 0
    assert "were not checked" in summary["scope"]
