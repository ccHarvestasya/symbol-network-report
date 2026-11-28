"""Versioned transaction type master, checked against client/catapult/v1.0.3.11 sources."""

from dataclasses import dataclass

CLASSIFICATION_VERSION = "1"
UNKNOWN_CATEGORY = "unknown"


@dataclass(frozen=True, slots=True)
class TransactionType:
    code: int
    name: str
    category: str


_ROWS = (
    (0x4154, "transfer", "transfer"),
    (0x4141, "aggregate_complete", "aggregate"),
    (0x4241, "aggregate_bonded", "aggregate"),
    (0x414D, "mosaic_definition", "mosaic"),
    (0x424D, "mosaic_supply_change", "mosaic"),
    (0x434D, "mosaic_supply_revocation", "mosaic"),
    (0x414E, "namespace_registration", "namespace"),
    (0x424E, "address_alias", "alias"),
    (0x434E, "mosaic_alias", "alias"),
    (0x4144, "account_metadata", "metadata"),
    (0x4244, "mosaic_metadata", "metadata"),
    (0x4344, "namespace_metadata", "metadata"),
    (0x4155, "multisig_account_modification", "multisig"),
    (0x4148, "hash_lock", "lock"),
    (0x4152, "secret_lock", "lock"),
    (0x4252, "secret_proof", "lock"),
    (0x4150, "account_address_restriction", "account_restriction"),
    (0x4250, "account_mosaic_restriction", "account_restriction"),
    (0x4350, "account_operation_restriction", "account_restriction"),
    (0x4151, "mosaic_global_restriction", "mosaic_restriction"),
    (0x4251, "mosaic_address_restriction", "mosaic_restriction"),
    (0x414C, "account_key_link", "key_link"),
    (0x424C, "node_key_link", "key_link"),
    (0x4143, "voting_key_link", "key_link"),
    (0x4243, "vrf_key_link", "key_link"),
)

TRANSACTION_TYPES = {code: TransactionType(code, name, group) for code, name, group in _ROWS}


def classify(code: int) -> str:
    """Unknown protocol codes stay visible in their own category."""
    known = TRANSACTION_TYPES.get(code)
    return known.category if known else UNKNOWN_CATEGORY
