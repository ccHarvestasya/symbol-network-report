"""Only the two exact trial profiles authorize execution."""

import pytest

from symbol_network_report.profiles import ProfileError, list_profiles, require_runtime_profile

ENABLED = (
    (
        "mongodb-catapult-1.0.3.11-mongo7",
        "mongodb",
        ("catapult:1.0.3.11", "mongodb:7.0.45"),
    ),
    ("symbol-rest-2.5.2", "symbol-rest", ("rest:2.5.2",)),
)


def test_exact_profiles_enabled() -> None:
    assert len(list_profiles()) == 3
    enabled = tuple(
        (item.profile_id, item.source, item.supported_versions)
        for item in list_profiles()
        if item.runtime_enabled
    )
    assert enabled == ENABLED
    for arguments in ENABLED:
        assert require_runtime_profile(*arguments).runtime_enabled is True


def test_nodewatch_stays_disabled() -> None:
    profile = next(item for item in list_profiles() if item.source == "nodewatch")
    assert profile.runtime_enabled is False
    with pytest.raises(ProfileError):
        require_runtime_profile(profile.profile_id, "nodewatch", profile.supported_versions)


@pytest.mark.parametrize(
    "arguments",
    [
        ("symbol-rest-2.5.2", "symbol-rest", ("rest:999",)),
        ("symbol-rest-2.5.2", "symbol-rest", ()),
        ("symbol-rest-2.5.2", "symbol-rest", ("rest:2.5.2", "rest:2.5.3")),
        ("symbol-rest-2.5.2", "mongodb", ("rest:2.5.2",)),
        ("symbol-rest-2.5.3", "symbol-rest", ("rest:2.5.2",)),
        (ENABLED[0][0], "mongodb", ("catapult:1.0.3.11",)),
        (ENABLED[0][0], "mongodb", ("mongodb:7.0.45", "catapult:1.0.3.11")),
        (ENABLED[0][0], "mongodb", ("catapult:1.0.3.12", "mongodb:7.0.45")),
        (ENABLED[0][0], "mongodb", ("catapult:1.0.3.11", "mongodb:8.0.0")),
        (ENABLED[0][0], "symbol-rest", ("catapult:1.0.3.11", "mongodb:7.0.45")),
    ],
)
def test_unknown_combination_rejected(arguments: tuple) -> None:
    with pytest.raises(ProfileError):
        require_runtime_profile(*arguments)
