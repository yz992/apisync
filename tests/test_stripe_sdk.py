import pytest

from apisync.matcher import scan_repo
from apisync.records.loader import load_records


@pytest.fixture
def s2():
    return next(record for record in load_records() if record.id == "S2")


@pytest.fixture
def app(tmp_path):
    (tmp_path / "app.py").write_text(
        'import stripe\nstripe.Subscription.modify("sub", billing_cycle_anchor="now")\n'
    )
    return tmp_path


def app_match(root, record):
    return next(match for match in scan_repo(root, [record]) if match.file == "app.py")


@pytest.mark.parametrize(
    "test_file", ["tests/config.py", "test/config.py", "conftest.py", "pkg/test_config.py"]
)
def test_test_assignments_do_not_set_app_default(app, s2, test_file):
    path = app / test_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('import stripe\nstripe.api_version = "2026-09-30.endive"\n')
    match = app_match(app, s2)
    assert (match.version_status, match.version_source) == ("unknown", "unknown")
    (app / "requirements.txt").write_text("stripe==16.0.0\n")
    match = app_match(app, s2)
    assert (match.version_status, match.version_source) == ("affected", "sdk")


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("==16.0.0", "affected"),
        ("==17.0.0", "affected"),
        ("==6.0.0", "older"),
        ("==15.0.0", "older"),
        ("==5.0.0", "unknown"),
        ("==16.0.0rc1", "unknown"),
        (">=15,<17", "unknown"),
        (">=6,<16", "older"),
        (">=16,<17", "affected"),
        ("==15.*", "older"),
        ("~=16.0", "affected"),
        (">=16", "affected"),
        (">16", "affected"),
        (">=15", "unknown"),
        (">=6", "unknown"),
        ("", "unknown"),
        ("==16.0.0,==15.0.0", "unknown"),
    ],
)
def test_requirements_versions(app, s2, spec, expected):
    (app / "requirements.txt").write_text(f"stripe{spec}\n")
    match = app_match(app, s2)
    assert (match.version_status, match.version_source) == (expected, "sdk")
    assert match.eligible_for_rewrite is (expected == "affected")


@pytest.mark.parametrize(
    "project",
    [
        '[project]\ndependencies = ["stripe==16.0.0"]\n',
        '[tool.poetry.dependencies]\nstripe = "^16.0.0"\n',
        '[tool.poetry.dependencies]\nstripe = "16.0.0"\n',
        '[tool.poetry.dependencies]\nstripe = {version = "~15.0"}\n',
    ],
)
def test_pyproject_versions(app, s2, project):
    (app / "pyproject.toml").write_text(project)
    expected = "older" if "~15" in project else "affected"
    assert app_match(app, s2).version_status == expected


@pytest.mark.parametrize("lock", ["poetry.lock", "uv.lock"])
def test_lock_wins_over_declarations(app, s2, lock):
    (app / "requirements.txt").write_text("stripe==15.0.0\n")
    (app / "pyproject.toml").write_text('[project]\ndependencies = ["stripe==15.0.0"]\n')
    (app / lock).write_text('[[package]]\nname = "stripe"\nversion = "16.0.0"\n')
    match = app_match(app, s2)
    assert (match.version_status, match.version_source) == ("affected", "sdk")


@pytest.mark.parametrize(
    "files",
    [
        {
            "requirements.txt": "stripe==16.0.0\n",
            "pyproject.toml": '[project]\ndependencies = ["stripe==15.0.0"]\n',
        },
        {
            "poetry.lock": '[[package]]\nname="stripe"\nversion="16.0.0"\n',
            "uv.lock": '[[package]]\nname="stripe"\nversion="15.0.0"\n',
        },
        {"uv.lock": '[[package]]\nname="stripe"\nversion="16.0.0rc1"\n'},
        {"uv.lock": "invalid = [", "requirements.txt": "stripe==16.0.0\n"},
        {"pyproject.toml": "invalid = ["},
        {"requirements.txt": "stripe==16.0.0; python_version < '3.12'\n"},
        {"requirements.txt": "-r other.txt\nstripe==16.0.0\n"},
    ],
)
def test_conflicting_or_unreadable_metadata_is_unknown(app, s2, files):
    for name, content in files.items():
        (app / name).write_text(content)
    match = app_match(app, s2)
    assert (match.version_status, match.version_source) == ("unknown", "sdk")
    assert not match.eligible_for_rewrite


@pytest.mark.parametrize(
    "assignment",
    [
        "stripe.api_version = get_version()",
        'if flag:\n    stripe.api_version = "2026-09-30.endive"',
        'stripe.api_version = "2026-09-30.endive"\nstripe.api_version = "2026-03-25.dahlia"',
        'setattr(stripe, "api_version", value)',
    ],
)
def test_ambiguous_assignment_never_falls_back_to_sdk(app, s2, assignment):
    (app / "requirements.txt").write_text("stripe==16.0.0\n")
    (app / "config.py").write_text("import stripe\n" + assignment + "\n")
    match = app_match(app, s2)
    assert (match.version_status, match.version_source) == ("unknown", "assignment")
    assert not match.eligible_for_rewrite


def test_assignment_and_per_call_override_sdk(app, s2):
    (app / "requirements.txt").write_text("stripe==16.0.0\n")
    (app / "config.py").write_text('import stripe\nstripe.api_version = "2026-03-25.dahlia"\n')
    (app / "app.py").write_text(
        "import stripe\n"
        'stripe.Subscription.modify("sub", billing_cycle_anchor="now")\n'
        'stripe.Subscription.resume("sub", billing_cycle_anchor="now", '
        'stripe_version="2026-09-30.endive")\n'
        'stripe.Subscription.modify("sub", billing_cycle_anchor="now", stripe_version=dynamic)\n'
    )
    matches = [m for m in scan_repo(app, [s2]) if m.file == "app.py"]
    assert [(m.version_status, m.version_source) for m in matches] == [
        ("older", "assignment"),
        ("affected", "per_call"),
        ("unknown", "per_call"),
    ]


def test_record_controls_sdk_boundary(app, s2):
    (app / "requirements.txt").write_text("stripe==15.0.0\n")
    boundaries = s2.stripe_python_sdk.model_copy(update={"affected_from": "15.0.0"})
    record = s2.model_copy(update={"stripe_python_sdk": boundaries})
    assert app_match(app, s2).version_status == "older"
    assert app_match(app, record).version_status == "affected"


def test_metadata_symlink_is_unknown(app, s2, tmp_path_factory):
    target = tmp_path_factory.mktemp("metadata") / "requirements.txt"
    target.write_text("stripe==16.0.0\n")
    (app / "requirements.txt").symlink_to(target)
    assert app_match(app, s2).version_status == "unknown"
