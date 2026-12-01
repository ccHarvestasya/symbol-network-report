"""Common classification of acquisition failures into run dispositions."""

from collections.abc import Callable

from symbol_network_report.chain_identity import ChainCheckError
from symbol_network_report.http_reads import HttpReadError
from symbol_network_report.mongo_normalization import NormalizationError
from symbol_network_report.mongo_reads import MongoReadError
from symbol_network_report.rest_normalization import RestNormalizationError

SOURCE_ERRORS = (HttpReadError, MongoReadError, NormalizationError, RestNormalizationError)


def failure_kind(error: Exception) -> str:
    return getattr(error, "kind", "invalid")


def source_check_error(error: Exception) -> ChainCheckError:
    """Fixed code for a failed read. Only temporary or missing evidence is deferred."""
    kind = failure_kind(error)
    if kind == "unavailable":
        return ChainCheckError("source_unavailable", "deferred")
    if kind == "missing":
        return ChainCheckError("source_evidence_missing", "deferred")
    if kind == "budget":
        return ChainCheckError("run_budget_exhausted", "deferred")
    if kind == "limit":
        return ChainCheckError("source_read_limit")
    return ChainCheckError("source_invalid")


def read[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except SOURCE_ERRORS as error:
        raise source_check_error(error) from None


def read_optional[T](operation: Callable[[], T]) -> T | None:
    """Missing evidence becomes None so that other contradictions are still compared."""
    try:
        return operation()
    except SOURCE_ERRORS as error:
        if failure_kind(error) == "missing":
            return None
        raise source_check_error(error) from None
