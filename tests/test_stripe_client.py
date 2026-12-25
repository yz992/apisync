import pytest

from apisync.matcher import match_python, scan_repo
from apisync.records.loader import load_records


@pytest.fixture
def s2():
    return next(record for record in load_records() if record.id == "S2")


@pytest.mark.parametrize("service", ["subscriptions", "v1.subscriptions"])
@pytest.mark.parametrize("method", ["update", "resume", "update_async", "resume_async"])
def test_client_methods(tmp_path, s2, service, method):
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (tmp_path / "app.py").write_text(
        "import stripe as payments\n"
        "client = payments.StripeClient(key)\n"
        f'client.{service}.{method}("sub", {{"billing_cycle_anchor": "now"}})\n'
    )
    (match,) = scan_repo(tmp_path, [s2])
    assert (match.version_status, match.version_source) == ("affected", "sdk")
    assert match.eligible_for_rewrite


@pytest.mark.parametrize(
    "imports,constructor",
    [
        ("import stripe", "stripe.StripeClient(key)"),
        ("import stripe as s", "s.StripeClient(key)"),
        ("from stripe import StripeClient", "StripeClient(key)"),
        ("from stripe import StripeClient as SC", "SC(api_key=key)"),
    ],
)
def test_constructor_aliases(imports, constructor):
    source = (
        f"{imports}\nclient = {constructor}\n"
        'client.v1.subscriptions.update("sub", params={"billing_cycle_anchor": "unchanged"})\n'
    )
    (match,) = match_python(source, "app.py")
    assert match.version_source == "sdk"
    assert match.version_status == "unknown"


def test_client_inside_function():
    source = """async def run(key):
    from stripe import StripeClient as Client
    client = Client(key, stripe_version="2026-09-30.endive")
    await client.subscriptions.resume_async("sub", {"billing_cycle_anchor": "now"})
"""
    (match,) = match_python(source, "app.py")
    assert (match.version_status, match.version_source) == ("affected", "client_constructor")


def test_client_version_precedence(tmp_path, s2):
    (tmp_path / "requirements.txt").write_text("stripe==15.0.0\n")
    (tmp_path / "app.py").write_text("""import stripe
stripe.api_version = "2026-09-30.endive"
client = stripe.StripeClient(key, stripe_version="2026-03-25.dahlia")
client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})
client.subscriptions.resume(
    "sub", {"billing_cycle_anchor": "now"}, {"stripe_version": "2026-09-30.endive"}
)
client.subscriptions.update(
    "sub", {"billing_cycle_anchor": "now"}, options={"stripe_version": None}
)
client.subscriptions.update(
    "sub", {"billing_cycle_anchor": "now"}, options={"stripe_version": dynamic}
)
client.subscriptions.update("sub", {"billing_cycle_anchor": "now"}, options=dynamic_options)
""")
    matches = scan_repo(tmp_path, [s2])
    assert [(m.version_status, m.version_source) for m in matches] == [
        ("older", "client_constructor"),
        ("affected", "per_call"),
        ("older", "client_constructor"),
        ("unknown", "per_call"),
        ("unknown", "per_call"),
    ]


def test_client_ignores_module_version_even_when_sdk_unknown(tmp_path, s2):
    (tmp_path / "app.py").write_text("""import stripe
stripe.api_version = "2026-09-30.endive"
client = stripe.StripeClient(key)
client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})
""")
    (match,) = scan_repo(tmp_path, [s2])
    assert (match.version_status, match.version_source) == ("unknown", "sdk")
    (tmp_path / "uv.lock").write_text('[[package]]\nname="stripe"\nversion="16.0.0"\n')
    (match,) = scan_repo(tmp_path, [s2])
    assert (match.version_status, match.version_source) == ("affected", "sdk")


def test_dynamic_constructor_does_not_fall_back_to_sdk(tmp_path, s2):
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (tmp_path / "app.py").write_text("""import stripe
client = stripe.StripeClient(key, stripe_version=version)
client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})
client.subscriptions.update(
    "sub", {"billing_cycle_anchor": "now"}, {"stripe_version": "2026-09-30.endive"}
)
""")
    matches = scan_repo(tmp_path, [s2])
    assert [(m.version_status, m.version_source) for m in matches] == [
        ("unknown", "client_constructor"),
        ("affected", "per_call"),
    ]


@pytest.mark.parametrize(
    "source",
    [
        'client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\nclient = other()\n"
        'client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\nclient = stripe.StripeClient(key)\nclient = other()\n"
        'client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\ndef run(client):\n"
        '    client.subscriptions.resume("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\nclient = stripe.StripeClient(key)\nclient.v1 = other\n"
        'client.v1.subscriptions.update("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\nif flag:\n    client = stripe.StripeClient(key)\n"
        'client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\nclient = stripe.StripeClient(key)\n"
        'client.subscriptions.update("sub", params)',
        "import stripe\nclient = stripe.StripeClient(key)\n"
        'client.subscriptions.modify("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\nclient = stripe.StripeClient(key)\n"
        'client.subscriptions.update("sub", {"description": "x"})',
        "import stripe\nclient = stripe.StripeClient(key)\n"
        'client.subscriptions.update("sub", {"billing_cycle_anchor": "now", **extra})',
        "import stripe\ndef run(stripe):\n    client = stripe.StripeClient(key)\n"
        '    client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\nstripe.StripeClient = other\nclient = stripe.StripeClient(key)\n"
        'client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})',
        "import stripe\nclient = stripe.StripeClient(key)\nsetattr(client, 'v1', other)\n"
        'client.v1.subscriptions.update("sub", {"billing_cycle_anchor": "now"})',
    ],
)
def test_unproven_or_unrelated_client_calls_are_skipped(source):
    assert match_python(source, "app.py") == []


def test_dynamic_anchor_is_not_rewrite_eligible(tmp_path, s2):
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (tmp_path / "app.py").write_text("""import stripe
client = stripe.StripeClient(key)
client.subscriptions.update("sub", {"billing_cycle_anchor": anchor})
""")
    (match,) = scan_repo(tmp_path, [s2])
    assert match.version_status == "affected"
    assert not match.eligible_for_rewrite


def test_client_params_do_not_override_request_options(tmp_path, s2):
    (tmp_path / "requirements.txt").write_text("stripe>=16\n")
    (tmp_path / "app.py").write_text("""import stripe
client = stripe.StripeClient(key)
async def run():
    await client.v1.subscriptions.update_async(
        "sub", params={"billing_cycle_anchor": "now", "stripe_version": "2026-03-25.dahlia"}
    )
""")
    (match,) = scan_repo(tmp_path, [s2])
    assert (match.version_status, match.version_source) == ("affected", "sdk")


def test_missing_client_api_key_is_skipped():
    source = """import stripe
client = stripe.StripeClient()
client.subscriptions.update("sub", {"billing_cycle_anchor": "now"})
"""
    assert match_python(source, "app.py") == []
