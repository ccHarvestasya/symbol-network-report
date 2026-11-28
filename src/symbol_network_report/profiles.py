"""Bundled candidate profile contracts; no user-controlled registry or live authorization."""

import json
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError

type Source = Literal["mongodb", "symbol-rest", "nodewatch"]

MODEL_VERSION = "1"
_SOURCES = ("mongodb", "symbol-rest", "nodewatch")


class ProfileError(ValueError):
    """Unsupported or not-yet-authorized acquisition profile."""


@dataclass(frozen=True, slots=True)
class SourceProfile:
    profile_id: str
    profile_version: str
    source: Source
    supported_versions: tuple[str, ...]
    model_version: str
    verified_at: str
    runtime_enabled: bool


def _read_resource(name: str) -> dict:
    try:
        resource = files("symbol_network_report").joinpath("profile_data", name)
        return json.loads(resource.read_text(encoding="utf-8"))
    except OSError, ValueError:
        raise ProfileError("cannot read bundled profile contract") from None


def validate_profile_document(document: object) -> None:
    """Validate metadata and field table structure, not source response values."""
    schema = _read_resource("schema.json")
    try:
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(document)
    except SchemaError, ValidationError:
        raise ProfileError("invalid candidate profile contract") from None
    for operation in document["operations"].values():
        required = operation["required_fields"]
        optional = operation["optional_fields"]
        if set(required) & set(optional):
            raise ProfileError("overlapping required and optional fields")
        for condition in operation["conditional_fields"]:
            present = set(condition["required_fields"])
            forbidden = set(condition["forbidden_fields"])
            if present & forbidden or set(required) & forbidden:
                raise ProfileError("contradictory conditional fields")


def load_profile_document(source: Source) -> dict:
    if source not in _SOURCES:
        raise ProfileError("unsupported profile source")
    document = _read_resource(f"{source}.json")
    validate_profile_document(document)
    if document["source"] != source or document["model_version"] != MODEL_VERSION:
        raise ProfileError("profile source or model mismatch")
    return document


def list_profiles() -> tuple[SourceProfile, ...]:
    result = []
    for source in _SOURCES:
        document = load_profile_document(source)
        result.append(
            SourceProfile(
                document["profile_id"],
                document["profile_version"],
                source,
                tuple(document["supported_versions"]),
                document["model_version"],
                document["verified_at"],
                document["runtime_enabled"],
            )
        )
    if len({profile.profile_id for profile in result}) != len(result):
        raise ProfileError("duplicate profile identifier")
    return tuple(result)


def require_runtime_profile(
    profile_id: str, source: Source, versions: tuple[str, ...]
) -> SourceProfile:
    for profile in list_profiles():
        if (
            profile.profile_id == profile_id
            and profile.source == source
            and profile.supported_versions == versions
            and profile.runtime_enabled
        ):
            return profile
    raise ProfileError("unsupported or unapproved acquisition profile")
