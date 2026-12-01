"""Administrative CLI: finite commands, fixed codes, and no secrets or chain values in output."""

import argparse
import json
import sys
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from symbol_network_report.acquisition import RunBudget
from symbol_network_report.chain_identity import ChainCheckError
from symbol_network_report.chain_registry import Approval, activate, register
from symbol_network_report.collector import RunLimits, RunResult, Runtime, collect, initialize
from symbol_network_report.config import ConfigError, NetworkConfig, load_config
from symbol_network_report.gate import inspect_identity
from symbol_network_report.http_reads import HttpReadError, open_rest
from symbol_network_report.metrics import catalog, validate_registry
from symbol_network_report.models import MAINNET, TESTNET
from symbol_network_report.mongo_reads import MongoReadError, open_mongo
from symbol_network_report.operator_evidence import OperatorEvidence, check_evidence, load_evidence
from symbol_network_report.preflight import check_capacity, check_start, host_probes
from symbol_network_report.profiles import ProfileError, list_profiles, require_runtime_profile
from symbol_network_report.storage import DataRoot

EXIT_CODES = {"completed": 0, "deferred": 3, "blocked": 4, "failed": 5, "interrupted": 6}
NETWORKS = {"mainnet": MAINNET, "testnet": TESTNET}


def _now() -> datetime:
    return datetime.now(UTC)


def _emit(document: dict) -> None:
    print(json.dumps(document, sort_keys=True, ensure_ascii=False))


def _result(result: RunResult) -> int:
    _emit(
        {
            "state": result.state,
            "code": result.code,
            "commits": result.commits,
            "blocks": result.blocks,
            "caught_up": result.caught_up,
        }
    )
    return EXIT_CODES[result.state]


def _stopped(disposition: str, code: str | None) -> int:
    return _result(RunResult(disposition, code, 0, 0, False))


def _profile(source: str) -> str:
    return next(item.profile_id for item in list_profiles() if item.source == source)


def _authorize(args: argparse.Namespace) -> tuple[NetworkConfig, OperatorEvidence]:
    """Every offline condition, checked before the data root or any connection is opened."""
    config = next((n for n in load_config(args.config).networks if n.network == args.network), None)
    if config is None or not config.enabled:
        raise ChainCheckError("network_disabled")
    evidence = check_evidence(load_evidence(args.evidence).get(args.network), config, now=_now())
    require_runtime_profile(_profile("mongodb"), "mongodb", evidence.mongo_versions)
    require_runtime_profile(_profile("symbol-rest"), "symbol-rest", evidence.rest_versions)
    return config, evidence


@contextmanager
def _runtime(
    args: argparse.Namespace, config: NetworkConfig, evidence: OperatorEvidence
) -> Iterator[Runtime]:
    probes = host_probes(args.data_root.absolute())
    check_start(probes)
    budget = RunBudget(args.budget_seconds)
    with (
        open_rest(
            config,
            profile_id=_profile("symbol-rest"),
            versions=evidence.rest_versions,
            remaining=budget.remaining,
        ) as rest,
        open_mongo(
            config,
            profile_id=_profile("mongodb"),
            versions=evidence.mongo_versions,
            remaining=budget.remaining,
        ) as mongo,
    ):
        yield Runtime(
            NETWORKS[args.network],
            rest,
            mongo,
            evidence,
            budget,
            guard=lambda: check_capacity(probes),
        )


def _profiles_list(_args: argparse.Namespace) -> int:
    for item in list_profiles():
        _emit(
            {
                "profile_id": item.profile_id,
                "profile_version": item.profile_version,
                "source": item.source,
                "supported_versions": item.supported_versions,
                "runtime_enabled": item.runtime_enabled,
            }
        )
    return 0


def _metrics_list(_args: argparse.Namespace) -> int:
    _emit(catalog())
    return 0


def _metrics_validate(_args: argparse.Namespace) -> int:
    _emit({"metrics": len(validate_registry()), "valid": True})
    return 0


def _chain_list(args: argparse.Namespace) -> int:
    with DataRoot(args.data_root) as root:
        registry = root.registry().load()
    for item in registry.generations:
        network = item.identity.network_identifier
        row = {
            "network": next(name for name, value in NETWORKS.items() if value == network),
            "generation": item.number,
            "active": registry.active(network) == item,
            "registered_at": item.registered_at.isoformat(),
        }
        if args.show_chain_id:
            row["chain_id"] = item.identity.chain_id.hex()
        _emit(row)
    return 0


def _chain_inspect(args: argparse.Namespace) -> int:
    with _runtime(args, *_authorize(args)) as runtime:
        runtime.check()
        observation, _properties, versions = inspect_identity(
            runtime.network, *runtime.sources(), runtime.evidence
        )
    row = {"independent_seed_matched": observation.independent_seed_matched, "versions": versions}
    if args.show_chain_id:
        row["chain_id"] = observation.identity.chain_id.hex()
    _emit(row)
    return 0


def _chain_hash(value: str) -> bytes:
    try:
        raw = bytes.fromhex(value)
    except ValueError:
        raw = b""
    if len(raw) != 32 or len(value) != 64:
        raise argparse.ArgumentTypeError("expected 64 hexadecimal digits")
    return raw


def _approval(args: argparse.Namespace, action: str) -> Approval:
    return Approval(action, args.chain_id, args.expected_active, args.reference, _now())


def _chain_register(args: argparse.Namespace) -> int:
    config, evidence = _authorize(args)
    with DataRoot(args.data_root) as root, _runtime(args, config, evidence) as runtime:
        runtime.check()
        store = root.registry()
        current = store.load()
        observation, properties, _versions = inspect_identity(
            runtime.network, *runtime.sources(), evidence
        )
        observed_at = _now()
        updated = register(
            current,
            observation,
            epoch_adjustment_seconds=properties.epoch_adjustment_seconds,
            observed_at=observed_at,
            approval=_approval(args, "register"),
            now=_now(),
        )
        store.save(updated, expected=current)
    return _stopped("completed", None)


def _chain_activate(args: argparse.Namespace) -> int:
    with DataRoot(args.data_root) as root:
        store = root.registry()
        current = store.load()
        updated = activate(current, _approval(args, "activate"), now=_now())
        store.save(updated, expected=current)
    return _stopped("completed", None)


def _collect(args: argparse.Namespace, action: Callable[[DataRoot, Runtime], RunResult]) -> int:
    config, evidence = _authorize(args)
    with DataRoot(args.data_root) as root, _runtime(args, config, evidence) as runtime:
        return _result(action(root, runtime))


def _collect_init(args: argparse.Namespace) -> int:
    return _collect(
        args,
        lambda root, runtime: initialize(
            root,
            runtime,
            start_height=args.start_height,
            reference=args.reference,
            job_id=uuid.uuid4().hex,
        ),
    )


def _collect_run(args: argparse.Namespace) -> int:
    limits = RunLimits(args.chunk_heights, args.max_heights)
    return _collect(
        args, lambda root, runtime: collect(root, runtime, limits, job_id=uuid.uuid4().hex)
    )


def _jobs_list(args: argparse.Namespace) -> int:
    with DataRoot(args.data_root) as root:
        for row in root.jobs().rows():
            _emit(row)
    return 0


def _jobs_unblock(args: argparse.Namespace) -> int:
    with DataRoot(args.data_root) as root:
        root.jobs().unblock(args.job_id, reference=args.reference, now=_now())
    return _stopped("completed", None)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="symbol-network-report",
        description="Symbol network statistics (finite administrative commands).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s " + version("symbol-network-report"),
    )
    parser.set_defaults(handler=None)
    groups = parser.add_subparsers(metavar="group")

    def group(name: str, text: str) -> argparse._SubParsersAction:
        child = groups.add_parser(name, help=text)
        return child.add_subparsers(metavar="command", required=True)

    def command(
        commands: argparse._SubParsersAction, name: str, handler: Callable, *options: str
    ) -> argparse.ArgumentParser:
        child = commands.add_parser(name)
        child.set_defaults(handler=handler)
        if "root" in options:
            child.add_argument("--data-root", type=Path, required=True)
        if "live" in options:
            child.add_argument("--config", type=Path, required=True)
            child.add_argument("--evidence", type=Path, required=True)
            child.add_argument("--network", choices=sorted(NETWORKS), required=True)
            child.add_argument("--budget-seconds", type=int, default=1200)
        if "approval" in options:
            child.add_argument("--chain-id", type=_chain_hash, required=True)
            child.add_argument("--expected-active", type=_chain_hash)
        if "approval" in options or "reference" in options:
            child.add_argument("--reference", required=True)
        if "show" in options:
            child.add_argument("--show-chain-id", action="store_true")
        return child

    profiles = group("profiles", "source profile contracts")
    command(profiles, "list", _profiles_list)
    metrics = group("metrics", "metric catalog")
    command(metrics, "list", _metrics_list)
    command(metrics, "validate", _metrics_validate)
    chain = group("chain", "chain generations")
    command(chain, "list", _chain_list, "root", "show")
    command(chain, "inspect", _chain_inspect, "root", "live", "show")
    command(chain, "register", _chain_register, "root", "live", "approval")
    command(chain, "activate", _chain_activate, "root", "approval")
    runs = group("collect", "finite differential collection")
    start = command(runs, "init", _collect_init, "root", "live", "reference")
    start.add_argument("--start-height", type=int, required=True)
    run = command(runs, "run", _collect_run, "root", "live")
    run.add_argument("--chunk-heights", type=int, default=2000)
    run.add_argument("--max-heights", type=int, default=2000)
    jobs = group("jobs", "run history")
    command(jobs, "list", _jobs_list, "root")
    unblock = command(jobs, "unblock", _jobs_unblock, "root", "reference")
    unblock.add_argument("--job-id", required=True)
    return parser


def _report_internal(kind: type[BaseException] | None) -> None:
    """Only the class name: messages and tracebacks may contain source values."""
    print(f"internal error: {kind.__name__ if kind else 'unknown'}", file=sys.stderr)


@contextmanager
def _class_names_only() -> Iterator[None]:
    """Apply the same rule to errors Python would otherwise print by itself."""
    thread_hook, unraisable_hook = threading.excepthook, sys.unraisablehook
    threading.excepthook = lambda args: _report_internal(args.exc_type)
    sys.unraisablehook = lambda args: _report_internal(args.exc_type)
    try:
        yield
    finally:
        threading.excepthook, sys.unraisablehook = thread_hook, unraisable_hook


def main(argv: list[str] | None = None) -> int:
    try:
        with _class_names_only():
            return _dispatch(argv)
    except KeyboardInterrupt:
        # Outside a recorded job, or a second interrupt while one was being recorded.
        return _stopped("interrupted", "interrupted")


def _dispatch(argv: list[str] | None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.handler is None:
        parser.print_help()
        return 0
    if not 1 <= getattr(args, "budget_seconds", 1) <= 86_400:
        parser.error("invalid run budget")
    try:
        return args.handler(args)
    except ChainCheckError as error:
        return _stopped(error.disposition, error.code)
    except ProfileError:
        return _stopped("blocked", "profile_not_approved")
    except ConfigError:
        return _stopped("blocked", "invalid_configuration")
    except HttpReadError, MongoReadError:
        return _stopped("blocked", "source_setup_failed")
    except Exception as error:
        _report_internal(type(error))
        return _stopped("failed", "internal_error")
