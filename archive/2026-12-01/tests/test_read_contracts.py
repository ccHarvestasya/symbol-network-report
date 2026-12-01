"""Cross-check fixed MongoDB projections against bundled candidate contracts."""

import pytest

from symbol_network_report.mongo_reads import _BLOCK_FIELDS, _FINAL_FIELDS, _TX_FIELDS
from symbol_network_report.profiles import load_profile_document


@pytest.mark.parametrize(
    ("operation", "projection"),
    [
        ("blocks", _BLOCK_FIELDS),
        ("transactions", _TX_FIELDS),
        ("finalized_blocks", _FINAL_FIELDS),
    ],
)
def test_projection_covers_candidate_contract(operation: str, projection: tuple) -> None:
    contract = load_profile_document("mongodb")["operations"][operation]
    fields = set(contract["required_fields"])
    for condition in contract["conditional_fields"]:
        fields.update(condition["required_fields"])
    # The array itself is retained through its projected element field.
    fields.discard("transaction.cosignatures")
    assert {field.replace("[]", "") for field in fields} == set(projection)
