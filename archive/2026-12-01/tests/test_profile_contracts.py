"""Bundled profile contracts and fail-closed validation."""

import pytest

from symbol_network_report.profiles import (
    ProfileError,
    list_profiles,
    load_profile_document,
    validate_profile_document,
)


@pytest.mark.parametrize("source", ["mongodb", "symbol-rest", "nodewatch"])
def test_bundled_profile_schema(source: str) -> None:
    document = load_profile_document(source)
    validate_profile_document(document)
    profile = next(item for item in list_profiles() if item.source == source)
    assert profile.profile_id == document["profile_id"]
    assert profile.supported_versions == tuple(document["supported_versions"])
    assert profile.runtime_enabled is (source != "nodewatch")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("runtime_enabled", 1),
        ("runtime_enabled", "true"),
        ("profile_id", "mongodb-other"),
        ("profile_version", "3"),
        ("supported_versions", ["catapult:1.0.3.11", "mongodb:7.0.46"]),
        ("supported_versions", ["catapult:1.0.3.11"]),
        ("supported_versions", ["mongodb:7.0.45", "catapult:1.0.3.11"]),
        ("source", "symbol-rest"),
        ("source", "nodewatch"),
        ("verified_at", "2026-02-30"),
        ("model_version", "2"),
        ("supported_versions", []),
        ("source", "other"),
        ("password", "secret-value"),
    ],
)
def test_invalid_metadata_rejected(key: str, value: object) -> None:
    document = load_profile_document("mongodb")
    document[key] = value
    with pytest.raises(ProfileError) as exc:
        validate_profile_document(document)
    assert "secret-value" not in str(exc.value)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("profile_id", "symbol-rest-2.5.3"),
        ("profile_version", "3"),
        ("supported_versions", ["rest:2.5.3"]),
        ("supported_versions", ["rest:2.5.2", "rest:2.5.3"]),
        ("source", "mongodb"),
        ("source", "nodewatch"),
    ],
)
def test_enabled_rest_profile_is_pinned(key: str, value: object) -> None:
    document = load_profile_document("symbol-rest")
    document[key] = value
    with pytest.raises(ProfileError):
        validate_profile_document(document)


def test_nodewatch_cannot_be_enabled() -> None:
    document = load_profile_document("nodewatch")
    validate_profile_document(document)
    document["runtime_enabled"] = True
    with pytest.raises(ProfileError):
        validate_profile_document(document)


@pytest.mark.parametrize("source", ["mongodb", "symbol-rest"])
def test_profiles_can_be_withdrawn_but_not_left_unstated(source: str) -> None:
    document = load_profile_document(source)
    document["runtime_enabled"] = False
    validate_profile_document(document)
    del document["runtime_enabled"]
    with pytest.raises(ProfileError):
        validate_profile_document(document)


def test_duplicate_required_optional_rejected() -> None:
    document = load_profile_document("mongodb")
    operation = document["operations"]["blocks"]
    operation["optional_fields"]["block.height"] = operation["required_fields"]["block.height"]
    with pytest.raises(ProfileError, match="overlapping"):
        validate_profile_document(document)


def test_contradictory_condition_rejected() -> None:
    document = load_profile_document("mongodb")
    operation = document["operations"]["blocks"]
    operation["conditional_fields"][0]["forbidden_fields"].append("block.height")
    with pytest.raises(ProfileError, match="contradictory"):
        validate_profile_document(document)


def test_unknown_field_type_rejected() -> None:
    document = load_profile_document("symbol-rest")
    operation = document["operations"]["chain_info"]
    operation["required_fields"]["height"]["type"] = "unknown"
    with pytest.raises(ProfileError):
        validate_profile_document(document)


def test_fixed_source_names_only() -> None:
    with pytest.raises(ProfileError):
        load_profile_document("../schema")


def test_required_condition_and_operation_status() -> None:
    mongo = load_profile_document("mongodb")
    transactions = mongo["operations"]["transactions"]
    assert "_id" in transactions["required_fields"]
    assert "meta.hash" not in transactions["required_fields"]
    embedded = next(
        condition
        for condition in transactions["conditional_fields"]
        if "meta.aggregateId" in condition["required_fields"]
    )
    assert "transaction.maxFee" in embedded["forbidden_fields"]
    assert embedded["required_fields"]["meta.aggregateId"]["type"] == "bson_object_id"
    rest = load_profile_document("symbol-rest")
    for name, field in (
        ("node_server", "serverInfo.restVersion"),
        ("node_health", "status.apiNode"),
    ):
        assert rest["operations"][name]["status"] == "implemented"
        assert field in rest["operations"][name]["required_fields"]
    assert "version" in mongo["operations"]["server_version"]["required_fields"]
    watch = load_profile_document("nodewatch")
    fields = watch["operations"]["node_list"]["optional_fields"]
    assert fields["roles"]["handling"] == "normalized"
    assert fields["geoLocation"]["handling"] == "deferred"
