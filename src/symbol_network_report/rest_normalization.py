"""Pure normalization for the observed Symbol REST response contract."""

import re

from symbol_network_report.models import (
    MAINNET,
    TESTNET,
    ChainInfo,
    FeeMultiplierObservation,
    FinalizationRecord,
    NetworkProperties,
    NodeHealth,
    RestBlockIdentity,
    RestNodeIdentity,
)

_U32 = (1 << 32) - 1
_U64 = (1 << 64) - 1
_INDEX_MAX = (1 << 63) - 1
_DECIMAL = re.compile(r"(?:[0-9]{1,20}|[0-9]{1,3}(?:'[0-9]{3}){1,6})")
_HEX = re.compile(r"0x(?:[0-9a-fA-F]{1,16}|[0-9a-fA-F]{1,4}(?:'[0-9a-fA-F]{4}){1,3})")
_SINGLE_FORKS = (
    "totalVotingBalanceCalculationFix",
    "treasuryReissuance",
    "strictAggregateTransactionHash",
    "uniqueAggregateTransactionHash",
    "strictVrfPublicKeyCheck",
    "vrfGammaSubgroupCheck",
)
_LIST_FORKS = (
    "skipSecretLockUniquenessChecks",
    "skipSecretLockExpirations",
    "forceSecretLockExpirations",
)


class RestNormalizationError(ValueError):
    """Invalid mandatory REST data; no raw input in messages."""


def _object(value: object) -> dict:
    if type(value) is not dict:
        raise RestNormalizationError("expected REST object")
    return value


def _integer(value: object, maximum: int, *, minimum: int = 0, allow_string: bool = False) -> int:
    if allow_string and type(value) is str and re.fullmatch(r"[0-9]{1,20}", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise RestNormalizationError("invalid REST integer")
    return value


def _hash(value: object) -> bytes:
    if type(value) is not str or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise RestNormalizationError("invalid REST hash or seed")
    return bytes.fromhex(value)


def _network(value: object, expected: int) -> int:
    if type(expected) is not int or expected not in (MAINNET, TESTNET):
        raise RestNormalizationError("invalid expected network")
    result = _integer(value, 255)
    if result != expected:
        raise RestNormalizationError("REST network mismatch")
    return result


def normalize_chain_info(raw: object) -> ChainInfo:
    doc = _object(raw)
    final = _object(doc.get("latestFinalizedBlock"))
    tip = _integer(doc.get("height"), _INDEX_MAX, minimum=1, allow_string=True)
    height = _integer(final.get("height"), _INDEX_MAX, minimum=1, allow_string=True)
    if height > tip:
        raise RestNormalizationError("finalized height exceeds tip")
    return ChainInfo(
        tip,
        FinalizationRecord(
            height,
            _integer(final.get("finalizationEpoch"), _U32),
            _integer(final.get("finalizationPoint"), _U32),
            _hash(final.get("hash")),
        ),
    )


def normalize_node_info(raw: object, *, expected_network: int) -> RestNodeIdentity:
    doc = _object(raw)
    return RestNodeIdentity(
        _network(doc.get("networkIdentifier"), expected_network),
        _hash(doc.get("networkGenerationHashSeed")),
        _integer(doc.get("version"), _U32),
    )


def normalize_server_version(raw: object) -> str:
    version = _object(_object(raw).get("serverInfo")).get("restVersion")
    if type(version) is not str or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", version):
        raise RestNormalizationError("invalid REST version")
    return version


def normalize_health(raw: object) -> NodeHealth:
    status = _object(_object(raw).get("status"))
    values = (status.get("apiNode"), status.get("db"))
    if any(value not in ("up", "down") for value in values):
        raise RestNormalizationError("invalid REST health")
    return NodeHealth(values[0] == "up", values[1] == "up")


def catapult_version(value: int) -> str:
    """Four-byte node version as reported by node/info, for example 1.0.3.11."""
    return ".".join(str(byte) for byte in _integer(value, _U32).to_bytes(4, "big"))


def normalize_block_identity(
    raw: object, *, expected_network: int, expected_height: int
) -> RestBlockIdentity:
    doc = _object(raw)
    block = _object(doc.get("block"))
    meta = _object(doc.get("meta"))
    height = _integer(block.get("height"), _INDEX_MAX, minimum=1, allow_string=True)
    if height != _integer(expected_height, _INDEX_MAX, minimum=1):
        raise RestNormalizationError("REST block height mismatch")
    return RestBlockIdentity(
        height, _network(block.get("network"), expected_network), _hash(meta.get("hash"))
    )


def _decimal(value: object, maximum: int = _U64, *, minimum: int = 0) -> int:
    if type(value) is not str or not _DECIMAL.fullmatch(value):
        raise RestNormalizationError("invalid decimal property")
    return _integer(int(value.replace("'", "")), maximum, minimum=minimum)


def _seconds(value: object, *, minimum: int = 0) -> int:
    if type(value) is not str or not value.endswith("s"):
        raise RestNormalizationError("unsupported time unit")
    return _decimal(value[:-1], minimum=minimum)


def _mosaic(value: object) -> int:
    if type(value) is not str or not _HEX.fullmatch(value):
        raise RestNormalizationError("invalid mosaic identifier")
    return _integer(int(value.replace("'", ""), 16), _U64, minimum=1)


def _fork_list(value: object) -> tuple[int, ...]:
    if type(value) is not str or len(value) > 4096:
        raise RestNormalizationError("invalid fork list")
    if value == "":
        return ()
    values = tuple(_decimal(part.strip(), _INDEX_MAX) for part in value.split(","))
    if len(set(values)) != len(values):
        raise RestNormalizationError("duplicate fork height")
    return values


def normalize_network_properties(raw: object, *, expected_network: int) -> NetworkProperties:
    doc = _object(raw)
    network = _object(doc.get("network"))
    chain = _object(doc.get("chain"))
    forks = _object(doc.get("forkHeights"))
    identifier = {MAINNET: "mainnet", TESTNET: "testnet"}.get(expected_network)
    if type(expected_network) is not int or identifier is None:
        raise RestNormalizationError("invalid expected network")
    if network.get("identifier") != identifier:
        raise RestNormalizationError("REST property network mismatch")
    raw_fields: list[tuple[str, str]] = []

    def take(section: dict, prefix: str, key: str) -> str:
        value = section.get(key)
        if type(value) is not str:
            raise RestNormalizationError("missing or invalid network property")
        raw_fields.append((f"{prefix}.{key}", value))
        return value

    def n(key: str) -> str:
        return take(network, "network", key)

    def c(key: str) -> str:
        return take(chain, "chain", key)

    parsed_forks = [
        (key, _decimal(take(forks, "forkHeights", key), _INDEX_MAX)) for key in _SINGLE_FORKS
    ]
    parsed_lists = [(key, _fork_list(take(forks, "forkHeights", key))) for key in _LIST_FORKS]
    return NetworkProperties(
        network_identifier=expected_network,
        generation_hash_seed=_hash(n("generationHashSeed")),
        epoch_adjustment_seconds=_seconds(n("epochAdjustment")),
        block_generation_target_seconds=_seconds(c("blockGenerationTargetTime"), minimum=1),
        block_time_smoothing_factor=_decimal(c("blockTimeSmoothingFactor"), _U32),
        max_difficulty_blocks=_decimal(c("maxDifficultyBlocks"), _U32, minimum=1),
        max_transactions_per_block=_decimal(c("maxTransactionsPerBlock"), _U32, minimum=1),
        currency_mosaic_id=_mosaic(c("currencyMosaicId")),
        importance_grouping=_decimal(c("importanceGrouping"), minimum=1),
        voting_set_grouping=_decimal(c("votingSetGrouping"), minimum=1),
        min_harvester_balance=_decimal(c("minHarvesterBalance")),
        min_voter_balance=_decimal(c("minVoterBalance")),
        default_dynamic_fee_multiplier=_decimal(c("defaultDynamicFeeMultiplier"), _U32),
        fork_heights=tuple([*parsed_forks, *parsed_lists]),
        raw_fields=tuple(raw_fields),
    )


def normalize_fee_multipliers(raw: object) -> FeeMultiplierObservation:
    doc = _object(raw)
    result = FeeMultiplierObservation(
        _integer(doc.get("averageFeeMultiplier"), _U32),
        _integer(doc.get("medianFeeMultiplier"), _U32),
        _integer(doc.get("highestFeeMultiplier"), _U32),
        _integer(doc.get("lowestFeeMultiplier"), _U32),
        _integer(doc.get("minFeeMultiplier"), _U32),
    )
    if not (
        result.lowest <= result.average <= result.highest
        and result.lowest <= result.median <= result.highest
    ):
        raise RestNormalizationError("inconsistent fee multiplier observation")
    return result
