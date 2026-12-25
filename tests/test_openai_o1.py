from datetime import date

import pytest

from apisync.cli import main
from apisync.fixer import fix_records_repo, fix_repo
from apisync.matcher import scan_repo
from apisync.matcher.openai_o1 import match_openai_python
from apisync.records.loader import load_records


@pytest.fixture
def records():
    return {record.id: record for record in load_records()}


@pytest.fixture
def o1(records):
    return records["O1"]


@pytest.mark.parametrize(
    "model",
    [
        "gpt-4o",
        "gpt-4o-2024-08-06",
        "gpt-4o-2024-11-20",
        "gpt-4o-mini",
        "gpt-4o-mini-2024-07-18",
        "gpt-4.1",
        "gpt-4.1-2025-04-14",
        "gpt-4.1-mini",
        "gpt-4.1-mini-2025-04-14",
    ],
)
def test_documented_ids_match(o1, model):
    source = (
        "from openai import OpenAI\nclient = OpenAI()\n"
        f'client.responses.create(model="{model}", input="Hi")\n'
    )
    (match,) = match_openai_python(source, "app.py", o1)
    assert match.record_id == "O1"
    assert match.eligible_for_rewrite
    assert match.version_source == "model"


@pytest.mark.parametrize(
    "source",
    [
        (
            "from openai import AzureOpenAI\n"
            "c = AzureOpenAI()\n"
            'c.responses.create(model="gpt-4o", input="Hi")'
        ),
        (
            "from openai import AsyncAzureOpenAI\n"
            "c = AsyncAzureOpenAI()\n"
            'c.responses.create(model="gpt-4o", input="Hi")'
        ),
        (
            "from openai import OpenAI\n"
            'c = OpenAI(base_url="https://example.com")\n'
            'c.responses.create(model="gpt-4o", input="Hi")'
        ),
        (
            "from openai import OpenAI\n"
            "c = OpenAI(**options)\n"
            'c.responses.create(model="gpt-4o", input="Hi")'
        ),
        'c.responses.create(model="gpt-4o", input="Hi")',
        (
            "from openai import OpenAI\n"
            "c = OpenAI()\n"
            "c = other()\n"
            'c.responses.create(model="gpt-4o", input="Hi")'
        ),
        (
            "from openai import OpenAI\n"
            "def run(c):\n"
            '    c.responses.create(model="gpt-4o", input="Hi")'
        ),
        (
            "from openai import OpenAI\n"
            "c = OpenAI()\n"
            'c.responses.create(model="gpt-4o-2024-05-13", input="Hi")'
        ),
        (
            "from openai import OpenAI\n"
            "c = OpenAI()\n"
            'c.responses.create(model="gpt-4o-mini-tts", input="Hi")'
        ),
        'from openai import OpenAI\nc = OpenAI()\nc.responses.create(model=model, input="Hi")',
        (
            "from openai import OpenAI\n"
            "c = OpenAI()\n"
            "c.responses.create = other\n"
            'c.responses.create(model="gpt-4o", input="Hi")'
        ),
    ],
)
def test_unproven_and_other_models_skipped(o1, source):
    assert match_openai_python(source, "app.py", o1) == []


def test_async_alias_and_chat(o1):
    source = """import openai as oa
client = oa.AsyncOpenAI()
async def run():
    await client.chat.completions.create(
        model="gpt-4.1", messages=[{"role": "user", "content": "Hi"}]
    )
"""
    (match,) = match_openai_python(source, "app.py", o1)
    assert match.eligible_for_rewrite


def test_manual_literals_and_unsupported_parameters(o1):
    source = """from openai import OpenAI as Client
client = Client()
DEFAULT_MODEL = "gpt-4o"
client.responses.create(model="gpt-4.1", input="Hi", temperature=0.5)
client.responses.create(model="gpt-4o", input=["not text"])
client.chat.completions.create(model="gpt-4o", messages=[{"role": "user", "content": image}])
"""
    matches = match_openai_python(source, "app.py", o1)
    assert [m.finding_kind for m in matches] == ["review_manually", "match", "match", "match"]
    assert not any(m.eligible_for_rewrite for m in matches)
    assert all(m.reason for m in matches)


def test_model_rename_and_no_write(tmp_path, records):
    source = """from openai import OpenAI
client = OpenAI()
result = client.responses.create(model='gpt-4o', input="Hi", stream=False)  # keep
"""
    path = tmp_path / "app.py"
    path.write_text(source)
    o1 = records["O1"]
    (result,) = fix_repo(tmp_path, scan_repo(tmp_path, [o1]), o1)
    assert result.status == "fixed"
    assert result.diff == (
        "--- a/app.py\n+++ b/app.py\n@@ -1,3 +1,3 @@\n"
        " from openai import OpenAI\n client = OpenAI()\n"
        "-result = client.responses.create(model='gpt-4o', input=\"Hi\", stream=False)  # keep\n"
        "+result = client.responses.create("
        "model='gpt-6-luna', input=\"Hi\", stream=False)  # keep\n"
    )
    assert "may behave and cost differently" in result.changes[0].explanation
    assert "Test your prompts" in result.changes[0].explanation
    assert "medium" in result.changes[0].explanation
    assert path.read_text() == source
    path.write_text(source.replace("gpt-4o", "gpt-6-luna"))
    assert scan_repo(tmp_path, [o1]) == []


def test_unsupported_and_manual_return_no_safe_fix(tmp_path, records):
    (tmp_path / "app.py").write_text(
        'from openai import OpenAI\nclient = OpenAI()\nDEFAULT = "gpt-4o"\n'
        'client.responses.create(model="gpt-4.1", input="Hi", tools=tools)\n'
    )
    (result,) = fix_repo(tmp_path, scan_repo(tmp_path, [records["O1"]]), records["O1"])
    assert result.status == "no_safe_fix"
    assert not result.diff


def test_combined_file_and_cli_days(tmp_path, records, capsys):
    import json

    source = """import stripe
from openai import OpenAI
client = OpenAI()
stripe.Subscription.modify("sub", billing_cycle_anchor="now", stripe_version="2026-09-30.endive")
client.chat.completions.create(model="gpt-4o-mini", messages=[{"role": "user", "content": "Hi"}])
"""
    (tmp_path / "app.py").write_text(source)
    selected = [records["S2"], records["O1"]]
    matches = scan_repo(tmp_path, selected)
    (fix,) = fix_records_repo(tmp_path, matches, selected)
    assert fix.status == "fixed"
    assert '{"type": "now"}' in fix.diff
    assert 'model="gpt-6-luna"' in fix.diff
    assert (tmp_path / "app.py").read_text() == source
    main(["scan", str(tmp_path), "--json"])
    output = json.loads(capsys.readouterr().out)
    finding = next(f for f in output["findings"] if f["record_id"] == "O1")
    assert finding["days_left"] == max(0, (date(2027, 1, 14) - date.today()).days)
    assert finding["fix_status"] == "eligible"
    main(["scan", str(tmp_path)])
    assert "Shutdown on 14 January 2027." in capsys.readouterr().out


def test_manual_cli_label(tmp_path, capsys):
    (tmp_path / "app.py").write_text('DEFAULT = "gpt-4o"\n')
    main(["scan", str(tmp_path)])
    assert "review manually" in capsys.readouterr().out.lower()


def test_config_keyword_is_a_manual_finding(o1):
    (match,) = match_openai_python('config = Config(model="gpt-4o")\n', "app.py", o1)
    assert match.finding_kind == "review_manually"
    assert not match.eligible_for_rewrite


def test_fstring_o1_call_cannot_be_rewritten(tmp_path, records):
    source = """from openai import OpenAI
client = OpenAI()
text = f'{client.responses.create(model="gpt-4o", input="Hi")}'
"""
    (tmp_path / "app.py").write_text(source)
    (result,) = fix_records_repo(tmp_path, scan_repo(tmp_path, [records["O1"]]), [records["O1"]])
    assert result.status == "no_safe_fix"
    assert "f-strings" in result.reason
    assert (tmp_path / "app.py").read_text() == source


def test_cli_reports_unverified_parameters_as_no_safe_fix(tmp_path, capsys):
    import json

    (tmp_path / "app.py").write_text(
        "from openai import OpenAI\nclient = OpenAI()\n"
        'client.responses.create(model="gpt-4o", input="Hi", temperature=0.5)\n'
    )
    main(["scan", str(tmp_path), "--json"])
    result = json.loads(capsys.readouterr().out)
    assert result["findings"][0]["fix_status"] == "no_safe_fix"
    assert result["fixes"][0]["status"] == "no_safe_fix"
    assert result["fixes"][0]["diff"] == ""


@pytest.mark.parametrize(
    ("endpoint", "argument"),
    [
        ("responses", "input=prompt"),
        ("responses", 'input=f"Hello {name}"'),
        ("chat.completions", "messages=messages"),
        ("chat.completions", 'messages=f"{prompt}"'),
    ],
)
def test_dynamic_content_renamed_with_warning(tmp_path, o1, endpoint, argument):
    source = (
        "from openai import OpenAI\nclient = OpenAI()\n"
        f'client.{endpoint}.create(model="gpt-4o", {argument})\n'
    )
    (tmp_path / "app.py").write_text(source)
    (result,) = fix_repo(tmp_path, scan_repo(tmp_path, [o1]), o1)
    assert result.status == "fixed"
    explanation = result.changes[0].explanation
    assert "medium" in explanation
    assert "content could not be checked" in explanation
    assert "test your prompts" in explanation.lower()
    assert "cannot see environment variables set outside the repo" in explanation


@pytest.mark.parametrize(
    "arguments",
    [
        'input=["unsupported"]',
        'input="Hi", temperature=0.5',
        'input="Hi", **options',
    ],
)
def test_unverified_inputs_still_refused(tmp_path, o1, arguments):
    (tmp_path / "app.py").write_text(
        "from openai import OpenAI\nclient = OpenAI()\n"
        f'client.responses.create(model="gpt-4o", {arguments})\n'
    )
    (result,) = fix_repo(tmp_path, scan_repo(tmp_path, [o1]), o1)
    assert result.status == "no_safe_fix"
    assert "cannot see environment variables set outside the repo" in result.reason


@pytest.mark.parametrize(
    ("filename", "setting"),
    [
        ("config.py", 'import os\nos.environ["OPENAI_BASE_URL"] = value\n'),
        ("config.py", 'import os\nos.putenv("OPENAI_BASE_URL", value)\n'),
        ("config.py", 'from os import environ as env\nenv.update(OPENAI_BASE_URL=value)\n'),
        (".env", "OPENAI_BASE_URL=private-value\n"),
        (".env.example", "export OPENAI_BASE_URL=private-value\n"),
        ("Dockerfile", "ENV OPENAI_BASE_URL=private-value\n"),
        (
            "compose.yaml",
            "services:\n  app:\n    environment:\n      - OPENAI_BASE_URL=private-value\n",
        ),
        ("docker-compose.yml", "environment:\n  OPENAI_BASE_URL: private-value\n"),
    ],
)
def test_repo_base_url_blocks_fix(tmp_path, o1, filename, setting):
    (tmp_path / "app.py").write_text(
        "from openai import OpenAI\nclient = OpenAI()\n"
        'client.responses.create(model="gpt-4o", input="Hi")\n'
    )
    (tmp_path / filename).write_text(setting)
    (match,) = scan_repo(tmp_path, [o1])
    assert not match.eligible_for_rewrite
    (result,) = fix_repo(tmp_path, [match], o1)
    assert result.status == "no_safe_fix"
    assert "OPENAI_BASE_URL" in result.reason
    assert "cannot see environment variables set outside the repo" in result.reason
    assert "private-value" not in result.reason


@pytest.mark.parametrize("setting", ["# OPENAI_BASE_URL=x\n", "OTHER_OPENAI_BASE_URL=x\n"])
def test_unrelated_env_names_do_not_block(tmp_path, o1, setting):
    (tmp_path / ".env").write_text(setting)
    (tmp_path / "app.py").write_text(
        "from openai import OpenAI\nclient = OpenAI()\n"
        'client.responses.create(model="gpt-4o", input="Hi")\n'
    )
    (match,) = scan_repo(tmp_path, [o1])
    assert match.eligible_for_rewrite
