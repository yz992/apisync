"""Read dependency metadata to infer a Stripe Python SDK version without running code."""

import os
import re
import stat
import tomllib
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from apisync.matcher.stripe_s2 import VersionStatus
from apisync.records.models import StripePythonSDK

METADATA_LIMIT = 1_000_000


def _stable(value: str) -> Version:
    version = Version(value)
    if version.is_prerelease or version.is_postrelease or version.local or version.epoch:
        raise ValueError("Expected a stable public version")
    return version


def _poetry_constraint(value: str) -> str:
    if value == "*":
        return ""
    if value[0:1].isdigit():
        return f"=={_stable(value)}"
    if not value.startswith(("^", "~")) or value.startswith("~="):
        return value
    operator, raw = value[0], value[1:]
    version = _stable(raw)
    release = list(version.release)
    if operator == "^":
        index = next((i for i, part in enumerate(release) if part), len(release) - 1)
    else:
        index = min(1, len(release) - 1)
    upper = release[: index + 1]
    upper[index] += 1
    return f">={version},<{'.'.join(map(str, upper))}"


def _classify(spec: str, boundaries: StripePythonSDK) -> VersionStatus:
    """Prove stable versions fall in one supported band."""
    pinned = _stable(boundaries.pinned_from)
    affected = _stable(boundaries.affected_from)
    constraints = SpecifierSet(spec)
    lower: tuple[Version, bool] | None = None
    upper: tuple[Version, bool] | None = None

    def add_lower(version: Version, inclusive: bool) -> None:
        nonlocal lower
        if lower is None or version > lower[0] or (version == lower[0] and not inclusive):
            lower = version, inclusive

    def add_upper(version: Version, inclusive: bool) -> None:
        nonlocal upper
        if upper is None or version < upper[0] or (version == upper[0] and not inclusive):
            upper = version, inclusive

    for item in constraints:
        op, raw = item.operator, item.version
        if op == "==" and raw.endswith(".*"):
            version = _stable(raw[:-2])
            release = list(version.release)
            release[-1] += 1
            add_lower(version, True)
            add_upper(Version(".".join(map(str, release))), False)
            continue
        if op not in {"==", ">=", ">", "<=", "<", "~="}:
            return "unknown"
        version = _stable(raw)
        if op in {"==", ">=", ">", "~="}:
            add_lower(version, op != ">")
        if op in {"==", "<=", "<"}:
            add_upper(version, op != "<")
        if op == "~=":
            release = list(version.release[:-1])
            if not release:
                return "unknown"
            release[-1] += 1
            add_upper(Version(".".join(map(str, release))), False)

    if lower is None:
        return "unknown"
    if upper is not None and (
        lower[0] > upper[0] or (lower[0] == upper[0] and not (lower[1] and upper[1]))
    ):
        return "unknown"
    if lower[0] >= affected:
        return "affected"
    if upper is None:
        return "unknown"
    if lower[0] >= pinned and (upper[0] < affected or (upper[0] == affected and not upper[1])):
        return "older"
    return "unknown"


def _requirement(value: str) -> str | None:
    req = Requirement(value)
    if canonicalize_name(req.name) != "stripe":
        return None
    if req.url or req.marker or req.extras:
        raise ValueError("Conditional or indirect Stripe dependency")
    return str(req.specifier)


def _read(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if path.is_symlink():
        raise ValueError("Metadata symlink")
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > METADATA_LIMIT:
            raise ValueError("Invalid metadata file")
        data = stream.read(METADATA_LIMIT + 1)
    if len(data) > METADATA_LIMIT:
        raise ValueError("Metadata too large")
    return data.decode("utf-8")


def _present(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _lock_versions(path: Path) -> list[str]:
    data = tomllib.loads(_read(path))
    packages = data.get("package", [])
    if not isinstance(packages, list):
        raise ValueError("Invalid lockfile packages")
    return [
        str(_stable(package["version"]))
        for package in packages
        if canonicalize_name(package["name"]) == "stripe"
    ]


def _requirements(path: Path) -> list[str]:
    result = []
    for line in _read(path).splitlines():
        line = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-"):
            raise ValueError("Indirect requirements cannot be resolved")
        spec = _requirement(line)
        if spec is not None:
            result.append(spec)
    return result


def _project_requirements(path: Path) -> list[str]:
    data = tomllib.loads(_read(path))
    project = data.get("project", {})
    if "dependencies" in project.get("dynamic", []):
        raise ValueError("Dynamic project dependencies")
    values = list(project.get("dependencies", []))
    for group in project.get("optional-dependencies", {}).values():
        values.extend(group)
    result = [spec for value in values if (spec := _requirement(value)) is not None]
    poetry = data.get("tool", {}).get("poetry", {})
    groups = [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {})]
    groups.extend(group.get("dependencies", {}) for group in poetry.get("group", {}).values())
    for group in groups:
        for name, value in group.items():
            if canonicalize_name(name) != "stripe":
                continue
            if isinstance(value, dict):
                if set(value) - {"version", "optional", "extras"}:
                    raise ValueError("Indirect or conditional Stripe dependency")
                value = value["version"]
            if not isinstance(value, str):
                raise ValueError("Invalid Stripe dependency")
            result.append(str(SpecifierSet(_poetry_constraint(value))))
    return result


def infer_sdk_status(root: Path, boundaries: StripePythonSDK | None) -> VersionStatus | None:
    """Lockfiles take precedence. None means no dependency evidence was found."""
    try:
        locks = [root / name for name in ("poetry.lock", "uv.lock") if _present(root / name)]
        if locks:
            versions = []
            for lock in locks:
                found = _lock_versions(lock)
                if not found:
                    return "unknown"
                versions.extend(found)
            if len(set(versions)) != 1 or boundaries is None:
                return "unknown"
            return _classify(f"=={versions[0]}", boundaries)
        specs = []
        for name, reader in (
            ("requirements.txt", _requirements),
            ("pyproject.toml", _project_requirements),
        ):
            path = root / name
            if _present(path):
                specs.extend(reader(path))
        if not specs:
            return None
        if len(set(specs)) != 1 or boundaries is None:
            return "unknown"
        return _classify(specs[0], boundaries)
    except (
        OSError,
        UnicodeError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        InvalidRequirement,
        InvalidSpecifier,
        InvalidVersion,
    ):
        return "unknown"
