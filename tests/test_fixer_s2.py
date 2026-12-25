from pathlib import Path

import pytest

from apisync.fixer import fix_repo
from apisync.matcher import match_python, scan_repo
from apisync.records.loader import load_records


@pytest.fixture
def s2():
    return next(record for record in load_records() if record.id == "S2")


def write_source(root: Path, source: str) -> Path:
    path = root / "app.py"
    path.write_bytes(source.encode("utf-8"))
    return path


def propose(root, s2):
    return fix_repo(root, scan_repo(root, [s2]), s2)


def test_several_calls_and_two_on_one_line_exact_diff(tmp_path, s2):
    source = (
        "import stripe\n"
        'stripe.api_version = "2026-09-30.endive"\n'
        'stripe.Subscription.modify("a", billing_cycle_anchor="now"); '
        "stripe.Subscription.resume(\"b\", billing_cycle_anchor='unchanged')\n"
        "stripe.Subscription.modify(\n"
        '    "c",  # keep this comment\n'
        '    billing_cycle_anchor="now",\n'
        ")\n"
    )
    path = write_source(tmp_path, source)
    (result,) = propose(tmp_path, s2)
    assert result.status == "fixed"
    assert result.diff == (
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,7 +1,7 @@\n"
        " import stripe\n"
        ' stripe.api_version = "2026-09-30.endive"\n'
        '-stripe.Subscription.modify("a", billing_cycle_anchor="now"); '
        "stripe.Subscription.resume(\"b\", billing_cycle_anchor='unchanged')\n"
        '+stripe.Subscription.modify("a", billing_cycle_anchor={"type": "now"}); '
        'stripe.Subscription.resume("b", billing_cycle_anchor={"type": \'unchanged\'})\n'
        " stripe.Subscription.modify(\n"
        '     "c",  # keep this comment\n'
        '-    billing_cycle_anchor="now",\n'
        '+    billing_cycle_anchor={"type": "now"},\n'
        " )\n"
    )
    assert [change.line for change in result.changes] == [3, 3, 4]
    assert all("stripe.api_version assignment" in c.explanation for c in result.changes)
    assert all(str(s2.source_url) in c.explanation for c in result.changes)
    assert all("Confidence: high" in c.explanation for c in result.changes)
    assert path.read_bytes() == source.encode()


def test_client_params_exact_diff_and_idempotence(tmp_path, s2):
    source = (
        "import stripe\n"
        'client = stripe.StripeClient(key, stripe_version="2026-09-30.endive")\n'
        'await client.v1.subscriptions.update_async("sub", {"billing_cycle_anchor": "now"})\n'
        'client.subscriptions.resume("sub", params={\n'
        "    \"billing_cycle_anchor\": 'unchanged',  # keep\n"
        "})\n"
    )
    path = write_source(tmp_path, source)
    (result,) = propose(tmp_path, s2)
    assert result.diff == (
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,6 +1,6 @@\n"
        " import stripe\n"
        ' client = stripe.StripeClient(key, stripe_version="2026-09-30.endive")\n'
        '-await client.v1.subscriptions.update_async("sub", {"billing_cycle_anchor": "now"})\n'
        "+await client.v1.subscriptions.update_async("
        '"sub", {"billing_cycle_anchor": {"type": "now"}})\n'
        ' client.subscriptions.resume("sub", params={\n'
        "-    \"billing_cycle_anchor\": 'unchanged',  # keep\n"
        '+    "billing_cycle_anchor": {"type": \'unchanged\'},  # keep\n'
        " })\n"
    )
    assert all("StripeClient constructor" in c.explanation for c in result.changes)
    assert path.read_text() == source
    fixed = source.replace('"now"', '{"type": "now"}').replace(
        "'unchanged'", "{\"type\": 'unchanged'}"
    )
    assert not any(m.eligible_for_rewrite for m in match_python(fixed, "app.py", record=s2))


def test_crlf_and_non_ascii_exact_diff(tmp_path, s2):
    source = (
        "import stripe\r\n"
        'label = "café 🐍"; stripe.Subscription.modify("sub", '
        "billing_cycle_anchor='now', description=\"é\")  # comment\r\n"
    )
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    path = write_source(tmp_path, source)
    (result,) = propose(tmp_path, s2)
    assert result.status == "fixed"
    assert result.diff == (
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,2 +1,2 @@\n"
        " import stripe\r\n"
        '-label = "café 🐍"; stripe.Subscription.modify("sub", '
        "billing_cycle_anchor='now', description=\"é\")  # comment\r\n"
        '+label = "café 🐍"; stripe.Subscription.modify("sub", '
        'billing_cycle_anchor={"type": \'now\'}, description="é")  # comment\r\n'
    )
    assert "Stripe SDK version" in result.changes[0].explanation
    assert path.read_bytes() == source.encode()


def test_identical_calls_on_same_line(tmp_path, s2):
    call = 'stripe.Subscription.modify("sub", billing_cycle_anchor="now")'
    write_source(tmp_path, f"import stripe\n{call}; {call}\n")
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (result,) = propose(tmp_path, s2)
    assert result.status == "fixed"
    assert len(result.changes) == 2
    assert result.diff.count('billing_cycle_anchor={"type": "now"}') == 2


def test_no_final_newline(tmp_path, s2):
    write_source(
        tmp_path, 'import stripe\nstripe.Subscription.modify("s", billing_cycle_anchor="now")'
    )
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (result,) = propose(tmp_path, s2)
    assert result.diff.endswith(
        '+stripe.Subscription.modify("s", billing_cycle_anchor={"type": "now"})\n'
        "\\ No newline at end of file\n"
    )
    assert result.diff.count("\\ No newline at end of file") == 2


def test_ineligible_calls_are_untouched(tmp_path, s2):
    source = """import stripe
stripe.Subscription.modify("s", billing_cycle_anchor="now", stripe_version="2026-03-25.dahlia")
stripe.Subscription.modify("s", billing_cycle_anchor=anchor)
stripe.Subscription.modify("s", billing_cycle_anchor={"type": "now"})
stripe.Subscription.modify("s", billing_cycle_anchor="now", stripe_version=version)
"""
    path = write_source(tmp_path, source)
    results = propose(tmp_path, s2)
    assert len(results) == 1
    assert results[0].status == "no_safe_fix"
    assert results[0].diff == ""
    assert path.read_text() == source


def test_stale_match_is_rejected(tmp_path, s2):
    source = 'import stripe\nstripe.Subscription.modify("s", billing_cycle_anchor="now")\n'
    path = write_source(tmp_path, source)
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    matches = scan_repo(tmp_path, [s2])
    (tmp_path / "requirements.txt").write_text("stripe==15.0.0\n")
    (result,) = fix_repo(tmp_path, matches, s2)
    assert result.status == "no_safe_fix"
    assert "stale" in result.reason
    assert path.read_text() == source


def test_concatenated_literal_is_rejected_atomically(tmp_path, s2):
    source = """import stripe
stripe.Subscription.modify("a", billing_cycle_anchor="now")
stripe.Subscription.modify("b", billing_cycle_anchor="un" "changed")
"""
    path = write_source(tmp_path, source)
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (result,) = propose(tmp_path, s2)
    assert result.status == "no_safe_fix"
    assert "one string token" in result.reason
    assert result.diff == ""
    assert path.read_text() == source


def test_ast_check_rejects_unintended_change(tmp_path, s2, monkeypatch):
    from apisync.fixer import stripe_s2

    write_source(
        tmp_path, 'import stripe\nstripe.Subscription.modify("s", billing_cycle_anchor="now")\n'
    )
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    original = stripe_s2._literal_text

    def incorrect_replacement(*args):
        start, end, _ = original(*args)
        return start, end, '{"type": "unchanged"}'

    monkeypatch.setattr(stripe_s2, "_literal_text", incorrect_replacement)
    (result,) = propose(tmp_path, s2)
    assert result.status == "no_safe_fix"
    assert "syntax tree" in result.reason
    assert result.diff == ""


def test_only_s2_and_safe_paths(tmp_path, s2):
    from dataclasses import replace

    write_source(
        tmp_path, 'import stripe\nstripe.Subscription.modify("s", billing_cycle_anchor="now")\n'
    )
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (match,) = scan_repo(tmp_path, [s2])
    results = fix_repo(
        tmp_path, [replace(match, record_id="S1"), replace(match, file="../app.py")], s2
    )
    assert all(r.status == "no_safe_fix" and not r.diff for r in results)
    with pytest.raises(ValueError, match="S2"):
        fix_repo(tmp_path, [match], next(r for r in load_records() if r.id == "S1"))


def test_multiple_files_are_independent(tmp_path, s2):
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    source = 'import stripe\nstripe.Subscription.modify("s", billing_cycle_anchor="now")\n'
    write_source(tmp_path, source)
    (tmp_path / "other.py").write_text(source)
    results = propose(tmp_path, s2)
    assert [r.file for r in results] == ["app.py", "other.py"]
    assert all(r.status == "fixed" and r.diff for r in results)
    assert all((tmp_path / r.file).read_text() == source for r in results)


def test_bom_is_rejected_without_a_misleading_diff(tmp_path, s2):
    path = tmp_path / "app.py"
    original = (
        b'\xef\xbb\xbfimport stripe\nstripe.Subscription.modify("s", billing_cycle_anchor="now")\n'
    )
    path.write_bytes(original)
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (result,) = propose(tmp_path, s2)
    assert result.status == "no_safe_fix"
    assert "byte-order mark" in result.reason
    assert result.diff == ""
    assert path.read_bytes() == original


def test_partial_file_is_rejected_and_complete_fix_is_idempotent(tmp_path, s2):
    source = (
        "import stripe\n"
        'stripe.Subscription.modify("a", billing_cycle_anchor="now")\n'
        'stripe.Subscription.resume("b", billing_cycle_anchor="unchanged")\n'
    )
    path = write_source(tmp_path, source)
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    matches = scan_repo(tmp_path, [s2])
    (partial,) = fix_repo(tmp_path, matches[:1], s2)
    assert partial.status == "no_safe_fix"
    assert "not supplied" in partial.reason
    (complete,) = fix_repo(tmp_path, matches, s2)
    assert complete.status == "fixed"
    assert path.read_text() == source
    path.write_text(
        source.replace('="now"', '={"type": "now"}').replace(
            '="unchanged"', '={"type": "unchanged"}'
        )
    )
    assert not any(match.eligible_for_rewrite for match in scan_repo(tmp_path, [s2]))


def test_fstring_calls_are_not_rewritten(tmp_path, s2):
    source = """import stripe
label = f'{stripe.Subscription.modify("sub", billing_cycle_anchor="now")}'
"""
    path = write_source(tmp_path, source)
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (result,) = propose(tmp_path, s2)
    assert result.status == "no_safe_fix"
    assert "f-strings" in result.reason
    assert result.diff == ""
    assert path.read_text() == source
