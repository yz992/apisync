from pathlib import Path

import pytest

from apisync.matcher import scan_repo
from apisync.records.loader import load_records

FIXTURES = Path(__file__).parent / "fixtures" / "repos"


@pytest.fixture
def s2():
    return next(record for record in load_records() if record.id == "S2")


@pytest.mark.parametrize(
    ("name", "status", "eligible"),
    [
        ("other_file", "affected", True),
        ("conflicting", "unknown", False),
        ("dynamic", "unknown", False),
        ("no_version", "unknown", False),
    ],
)
def test_fixture_repositories(s2, name, status, eligible):
    matches = scan_repo(FIXTURES / name, [s2])
    assert len(matches) == 1
    assert matches[0].file == "app.py"
    assert matches[0].version_status == status
    assert matches[0].eligible_for_rewrite is eligible


def test_record_controls_target_version(tmp_path, s2):
    (tmp_path / "app.py").write_text(
        "import stripe\n"
        'stripe.Subscription.modify("sub", billing_cycle_anchor="now", '
        'stripe_version="2026-03-25.dahlia")\n'
    )
    older_target = s2.model_copy(update={"api_version": "2026-03-25.dahlia"})
    assert scan_repo(tmp_path, [s2])[0].version_status == "older"
    match = scan_repo(tmp_path, [older_target])[0]
    assert match.version_status == "affected"
    assert match.eligible_for_rewrite


@pytest.mark.parametrize(
    "write",
    [
        'if flag:\n    stripe.api_version = "2026-09-30.endive"',
        "stripe.api_version += suffix",
        "del stripe.api_version",
        'setattr(stripe, "api_version", value)',
        'stripe.__dict__["api_version"] = value',
        "alias = stripe\nalias.api_version = value",
        "def configure():\n    stripe.api_version = value",
    ],
)
def test_any_other_write_makes_default_unknown(tmp_path, s2, write):
    (tmp_path / "config.py").write_text(
        'import stripe\nstripe.api_version = "2026-09-30.endive"\n' + write
    )
    (tmp_path / "app.py").write_text(
        "import stripe\n"
        'stripe.Subscription.modify("sub", billing_cycle_anchor="now")\n'
        'stripe.Subscription.modify("sub", billing_cycle_anchor="now", '
        'stripe_version="2026-09-30.endive")\n'
    )
    matches = scan_repo(tmp_path, [s2])
    assert [m.version_status for m in matches] == ["unknown", "affected"]
    assert [m.eligible_for_rewrite for m in matches] == [False, True]


def test_skips_directories_large_files_and_symlinks(tmp_path, s2):
    source = 'import stripe\nstripe.Subscription.modify("sub", billing_cycle_anchor="now")\n'
    (tmp_path / "app.py").write_text(source)
    for directory in (".venv", "node_modules", "build", "dist", "env", "__pycache__"):
        folder = tmp_path / directory
        folder.mkdir()
        (folder / "hidden.py").write_text(source)
    (tmp_path / "large.py").write_text(source + "#" * (500 * 1024))
    (tmp_path / "link.py").symlink_to(tmp_path / "app.py")
    (tmp_path / "linked_dir").symlink_to(tmp_path / ".venv", target_is_directory=True)
    assert [m.file for m in scan_repo(tmp_path, [s2])] == ["app.py"]


def test_local_assignment_after_call_is_not_assumed(tmp_path, s2):
    (tmp_path / "app.py").write_text(
        "import stripe\n"
        'stripe.Subscription.modify("sub", billing_cycle_anchor="now")\n'
        'stripe.api_version = "2026-09-30.endive"\n'
        'stripe.Subscription.resume("sub", billing_cycle_anchor="now")\n'
    )
    assert [m.version_status for m in scan_repo(tmp_path, [s2])] == ["unknown", "affected"]


def test_missing_s2_record(tmp_path):
    assert scan_repo(tmp_path, []) == []
