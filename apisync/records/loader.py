"""Load and validate YAML change records."""

import sys
from pathlib import Path

import yaml

from apisync.records.models import ChangeRecord

_SOURCE_RECORDS = Path(__file__).resolve().parents[2] / "records"
DEFAULT_RECORDS_DIR = (
    _SOURCE_RECORDS
    if (_SOURCE_RECORDS / "S2.yaml").is_file()
    else Path(sys.prefix) / "share" / "apisync" / "records"
)


def load_records(directory: Path = DEFAULT_RECORDS_DIR) -> list[ChangeRecord]:
    """Load .yaml and .yml files recursively in a stable order."""
    if not directory.is_dir():
        raise FileNotFoundError(directory)
    paths = sorted(
        path
        for path in directory.rglob("*")
        if path.is_file() and path.suffix.lower() in {".yaml", ".yml"}
    )
    records = []
    seen: dict[str, Path] = {}
    for path in paths:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            record = ChangeRecord.model_validate(data)
        except (yaml.YAMLError, ValueError) as exc:
            raise ValueError(f"Invalid change record in {path}: {exc}") from exc
        if record.id in seen:
            raise ValueError(f"Duplicate record id {record.id!r} in {path} and {seen[record.id]}")
        seen[record.id] = path
        records.append(record)
    return records
