"""Candidate profiles cannot authorize execution."""

import pytest

from symbol_network_report.profiles import ProfileError, list_profiles, require_runtime_profile


def test_all_candidates_disabled() -> None:
    assert len(list_profiles()) == 3
    for profile in list_profiles():
        assert not profile.runtime_enabled
        with pytest.raises(ProfileError):
            require_runtime_profile(profile.profile_id, profile.source, profile.supported_versions)


def test_unknown_version_rejected() -> None:
    with pytest.raises(ProfileError):
        require_runtime_profile("symbol-rest-2.5.2", "symbol-rest", ("rest:999",))
