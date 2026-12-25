from pathlib import Path

import pytest

from apisync.matcher import match_python
from apisync.matcher.stripe_s2 import MAX_SOURCE_BYTES, version_status

FIXTURES = Path(__file__).parent / "fixtures" / "matcher"


def test_matches_and_snippets():
    source = (FIXTURES / "matches.py").read_text(encoding="utf-8")
    matches = match_python(source, "app/subscriptions.py")
    assert len(matches) == 4
    assert [m.eligible_for_rewrite for m in matches] == [True, True, False, False]
    assert all(m.file == "app/subscriptions.py" and m.record_id == "S2" for m in matches)
    assert all(m.version_status == "affected" for m in matches)
    assert matches[0].snippet == (
        'payments.Subscription.modify(subscription_id, billing_cycle_anchor="now")'
    )
    assert matches[1].start_line == 8
    assert matches[1].end_line == 11
    assert matches[1].snippet.startswith("payments.Subscription.resume(")


def test_non_matches():
    source = (FIXTURES / "non_matches.py").read_text(encoding="utf-8")
    assert match_python(source, "app/unrelated.py") == []


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        (None, "unknown"),
        ("2026-09-30.endive", "affected"),
        ("2026-08-26.dahlia", "older"),
        ("2026-10-01.example", "affected"),
        ("2026-09-30.other", "unknown"),
        ("2026-02-30.invalid", "unknown"),
        ("latest", "unknown"),
    ],
)
def test_versions(version, expected):
    assert version_status(version) == expected


def test_unknown_and_older_versions_are_not_eligible():
    source = 'import stripe\nstripe.Subscription.modify("sub", billing_cycle_anchor="now")'
    unknown = match_python(source, "app.py")[0]
    older = match_python(source, "app.py", api_version="2026-08-26.dahlia")[0]
    assert (unknown.version_status, unknown.eligible_for_rewrite) == ("unknown", False)
    assert (older.version_status, older.eligible_for_rewrite) == ("older", False)


def test_per_call_version_overrides_module_version():
    source = '''import stripe
stripe.api_version = "2026-09-30.endive"
stripe.Subscription.resume("sub", billing_cycle_anchor="now", stripe_version="2026-08-26.dahlia")
stripe.Subscription.modify("sub", billing_cycle_anchor="now", stripe_version=version)
stripe.Subscription.modify("sub", billing_cycle_anchor="now", **options)
'''
    matches = match_python(source, "app.py")
    assert [m.version_status for m in matches] == ["older", "unknown", "unknown"]
    assert not any(m.eligible_for_rewrite for m in matches)


def test_dynamic_or_conditional_module_version_is_unknown():
    source = '''import stripe
if enabled:
    stripe.api_version = version
stripe.Subscription.modify("sub", billing_cycle_anchor="now")
'''
    match = match_python(source, "app.py", api_version="2026-09-30.endive")[0]
    assert match.version_status == "unknown"
    assert not match.eligible_for_rewrite


@pytest.mark.parametrize(
    "source",
    [
        'stripe.Subscription.modify("sub", billing_cycle_anchor="now")',
        (
            'import stripe\nstripe = fake\n'
            'stripe.Subscription.modify("sub", billing_cycle_anchor="now")'
        ),
        (
            'import stripe\ndef f(stripe):\n'
            '    stripe.Subscription.modify("sub", billing_cycle_anchor="now")'
        ),
        'import stripe\nstripe.Subscription.modify("sub", **options)',
    ],
)
def test_unproven_bindings_and_implicit_keywords_are_skipped(source):
    assert match_python(source, "app.py") == []


@pytest.mark.parametrize("file", ["node_modules/a.py", ".venv/a.py", "build/a.py", "app.ts"])
def test_excluded_paths(file):
    source = 'import stripe\nstripe.Subscription.modify("sub", billing_cycle_anchor="now")'
    assert match_python(source, file) == []


def test_invalid_and_oversized_source_is_skipped():
    assert match_python("def (", "app.py") == []
    assert match_python("#" * (MAX_SOURCE_BYTES + 1), "app.py") == []


def test_scanning_never_executes_source():
    source = '''import stripe
raise RuntimeError("must never run")
stripe.Subscription.modify("sub", billing_cycle_anchor="unchanged")
'''
    match = match_python(source, "app.py", api_version="2026-09-30.endive")[0]
    assert match.eligible_for_rewrite


def test_version_assignment_after_call_is_not_assumed():
    source = '''import stripe
stripe.Subscription.modify("sub", billing_cycle_anchor="now")
stripe.api_version = "2026-09-30.endive"
stripe.Subscription.resume("sub", billing_cycle_anchor="now")
'''
    matches = match_python(source, "app.py")
    assert [m.version_status for m in matches] == ["unknown", "affected"]


def test_star_import_may_shadow_stripe():
    source = '''import stripe
from other import *
stripe.Subscription.modify("sub", billing_cycle_anchor="now")
'''
    assert match_python(source, "app.py") == []
