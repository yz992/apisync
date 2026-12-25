"""Validated descriptions of upstream API changes."""

import re
from datetime import date, datetime
from typing import Annotated, Literal

from packaging.version import InvalidVersion, Version
from pydantic import (
    AfterValidator,
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
LiteralText = Annotated[str, StringConstraints(min_length=1)]
Confidence = Literal["high", "medium", "low"]


def official_url(url: AnyHttpUrl) -> AnyHttpUrl:
    """Accept only HTTPS links to the explicitly supported documentation hosts."""
    if (
        url.scheme != "https"
        or url.host not in {"docs.stripe.com", "developers.openai.com", "platform.openai.com"}
        or url.username is not None
        or url.password is not None
        or url.port != 443
    ):
        raise ValueError("URL must use HTTPS on an approved documentation host")
    return url


OfficialUrl = Annotated[AnyHttpUrl, AfterValidator(official_url)]


class RecordModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Matcher(RecordModel):
    function_names: list[Text] = Field(default_factory=list)
    parameter_names: list[Text] = Field(default_factory=list)
    literal_values: list[LiteralText] = Field(default_factory=list)
    model_names: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_target(self) -> "Matcher":
        if not any(
            (self.function_names, self.parameter_names, self.literal_values, self.model_names)
        ):
            raise ValueError("matcher must contain at least one target")
        return self


class LiteralRewriteRule(RecordModel):
    """Wrap an allowed string literal under output_key, preserving its value."""

    parameter_name: Text
    allowed_values: list[LiteralText] = Field(min_length=1)
    output_key: Text

    @field_validator("allowed_values")
    @classmethod
    def unique_values(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)):
            raise ValueError("allowed_values must be unique")
        return values


class DeterministicFix(RecordModel):
    kind: Literal["deterministic"]
    confidence: Confidence
    before_code: Text
    after_code: Text
    literal_rule: LiteralRewriteRule


class FixOption(RecordModel):
    description: Text
    after_code: Text | None = None


class JudgementFix(RecordModel):
    kind: Literal["judgement"]
    confidence: Literal["medium"]
    before_code: Text
    options: list[FixOption] = Field(min_length=2)
    explanation: Text


class NoSafeFix(RecordModel):
    kind: Literal["no_safe_fix"]
    confidence: Literal["medium", "low"]
    reason: Text
    migration_url: OfficialUrl


class ModelRenameFix(RecordModel):
    """A model rename restricted to documented request shapes."""

    kind: Literal["model_rename"]
    confidence: Literal["medium"]
    replacement: Text
    explanation: Text
    supported_parameters: dict[Literal["responses", "chat"], list[Text]]
    compatibility_urls: list[OfficialUrl] = Field(min_length=1)


Fix = Annotated[
    DeterministicFix | JudgementFix | NoSafeFix | ModelRenameFix, Field(discriminator="kind")
]


class StripePythonSDK(RecordModel):
    pinned_from: Text
    affected_from: Text

    @model_validator(mode="after")
    def valid_boundaries(self) -> "StripePythonSDK":
        try:
            pinned = Version(self.pinned_from)
            affected = Version(self.affected_from)
        except InvalidVersion as exc:
            raise ValueError("Invalid SDK version boundary") from exc
        if any(
            v.is_prerelease or v.is_postrelease or v.local or v.epoch for v in (pinned, affected)
        ):
            raise ValueError("SDK boundaries must be stable public versions")
        if pinned >= affected:
            raise ValueError("SDK boundaries must be ordered")
        return self


class ChangeRecord(RecordModel):
    """Apply a fix only when the repo targets this API version or later, or is upgrading to it."""

    id: Text
    provider: Literal["stripe", "openai"]
    severity: Literal["breaking", "deprecation", "feature"]
    api_version: Text | None = None
    stripe_python_sdk: StripePythonSDK | None = None
    effective_date: date | None = None
    shutdown_date: date | None = None
    summary: Text
    source_url: OfficialUrl
    verification_status: Literal["confirmed", "unconfirmed"]
    affected_languages: list[Literal["python"]] = Field(min_length=1, max_length=1)
    matcher: Matcher
    fix: Fix

    @model_validator(mode="after")
    def require_stripe_version(self) -> "ChangeRecord":
        if self.provider == "stripe" and self.api_version is None:
            raise ValueError("api_version is required for Stripe records")
        return self

    @field_validator("effective_date", "shutdown_date", mode="before")
    @classmethod
    def iso_date(cls, value: object) -> object:
        if value is None or (isinstance(value, date) and not isinstance(value, datetime)):
            return value
        if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        raise ValueError("date must be a valid YYYY-MM-DD date")
