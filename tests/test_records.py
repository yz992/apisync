from copy import deepcopy
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from apisync.records.loader import load_records
from apisync.records.models import ChangeRecord, DeterministicFix, JudgementFix, NoSafeFix


def test_examples_load_and_validate():
    records = {record.id: record for record in load_records()}
    assert set(records) == {"S1", "S2", "O1", "O2"}
    assert isinstance(records["S1"].fix, JudgementFix)
    assert len(records["S1"].fix.options) == 2
    assert isinstance(records["S2"].fix, DeterministicFix)
    assert records["S2"].fix.literal_rule.allowed_values == ["now", "unchanged"]
    assert isinstance(records["O2"].fix, NoSafeFix)
    assert records["O2"].shutdown_date == date(2027, 1, 6)


@pytest.fixture
def no_safe_record():
    return next(record for record in load_records() if record.id == "O2").model_dump(mode="json")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source_url", None),
        ("source_url", "https://docs.stripe.com.evil.example/change"),
        ("source_url", "http://docs.stripe.com/change"),
        ("source_url", "https://docs.stripe.com@evil.example/change"),
        ("matcher", {}),
        ("shutdown_date", "2027-02-30"),
        ("effective_date", "not-a-date"),
    ],
)
def test_invalid_fields_are_rejected(no_safe_record, field, value):
    data = deepcopy(no_safe_record)
    data[field] = value
    with pytest.raises(ValidationError):
        ChangeRecord.model_validate(data)


def test_source_is_required(no_safe_record):
    del no_safe_record["source_url"]
    with pytest.raises(ValidationError):
        ChangeRecord.model_validate(no_safe_record)


def test_no_safe_fix_cannot_be_high_confidence(no_safe_record):
    no_safe_record["fix"]["confidence"] = "high"
    with pytest.raises(ValidationError):
        ChangeRecord.model_validate(no_safe_record)


def test_judgement_requires_multiple_options():
    record = next(record for record in load_records() if record.id == "S1").model_dump(mode="json")
    record["fix"]["options"] = record["fix"]["options"][:1]
    with pytest.raises(ValidationError):
        ChangeRecord.model_validate(record)


def test_loader_reports_invalid_yaml(tmp_path):
    (tmp_path / "bad.yaml").write_text("id: [", encoding="utf-8")
    with pytest.raises(ValueError, match="bad.yaml"):
        load_records(tmp_path)


def test_loader_rejects_missing_directory(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_records(tmp_path / "missing")


def test_literal_values_preserve_whitespace():
    record = next(record for record in load_records() if record.id == "S2").model_dump(mode="json")
    record["matcher"]["literal_values"] = [" now "]
    record["fix"]["literal_rule"]["allowed_values"] = [" now "]
    validated = ChangeRecord.model_validate(record)
    assert validated.matcher.literal_values == [" now "]
    assert validated.fix.literal_rule.allowed_values == [" now "]


def test_loader_reports_invalid_yaml_date(tmp_path):
    (tmp_path / "bad-date.yaml").write_text("shutdown_date: 2027-02-30", encoding="utf-8")
    with pytest.raises(ValueError, match="bad-date.yaml"):
        load_records(tmp_path)


def test_stripe_requires_api_version():
    record = next(record for record in load_records() if record.id == "S1").model_dump(mode="json")
    del record["api_version"]
    with pytest.raises(ValidationError, match="api_version is required for Stripe"):
        ChangeRecord.model_validate(record)


def test_loader_rejects_duplicate_ids(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "records" / "S1.yaml").read_text(
        encoding="utf-8"
    )
    (tmp_path / "first.yaml").write_text(source, encoding="utf-8")
    (tmp_path / "second.yml").write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate record id 'S1'"):
        load_records(tmp_path)
