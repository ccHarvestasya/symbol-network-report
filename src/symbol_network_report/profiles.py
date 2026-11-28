"""Closed candidate profile registry. Candidates cannot authorize live acquisition."""

from dataclasses import dataclass
from typing import Literal

type Source = Literal["mongodb", "symbol-rest", "nodewatch"]

MODEL_VERSION = "1"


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


_CANDIDATES = (
    SourceProfile(
        "mongodb-catapult-1.0.3.11-mongo7",
        "1",
        "mongodb",
        ("catapult:1.0.3.11", "mongodb:7.0.45"),
        MODEL_VERSION,
        "2026-11-28",
        False,
    ),
    SourceProfile(
        "symbol-rest-2.5.2",
        "1",
        "symbol-rest",
        ("rest:2.5.2",),
        MODEL_VERSION,
        "2026-11-28",
        False,
    ),
    SourceProfile(
        "nodewatch-openapi-1.0.0-observed",
        "1",
        "nodewatch",
        ("openapi:3.0.3", "api:1.0.0"),
        MODEL_VERSION,
        "2026-11-28",
        False,
    ),
)


def list_profiles() -> tuple[SourceProfile, ...]:
    return _CANDIDATES


def require_runtime_profile(
    profile_id: str, source: Source, versions: tuple[str, ...]
) -> SourceProfile:
    for profile in _CANDIDATES:
        if (
            profile.profile_id == profile_id
            and profile.source == source
            and profile.supported_versions == versions
            and profile.runtime_enabled
        ):
            return profile
    raise ProfileError("unsupported or unapproved acquisition profile")
