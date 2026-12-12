"""取得結果の整合性・品質判定（P02-09、取得設計3.2/3.4/4.7/5.2/7.2/7.3/7.5）。

`start_run` は収集開始時の世代照合・境界固定・確定照合・アンカー照合を行い、実行文脈とチェーン状態の
観測を返す。`acquire_chunk` は固定境界内の1チャンクについてブロック・取引・Statementを取得し、
取得前後のハッシュ照合・連続性・件数・親子・Receipt等を検証して、型付きレコードとデータ種別ごとの
coverage・Issueを返す。保存・採用・カーソル更新・再試行の制御はPhase 03/07が行う。
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from ..core.identifiers import ChainIdentity, NetworkIdentifier, require_uuid
from ..core.quality import (
    Acquisition,
    Completeness,
    Disposition,
    Finality,
    Freshness,
    IdentityStatus,
    Issue,
    Severity,
    Source,
)
from ..core.ranges import HeightRange, normalize_ranges
from .blocks import (
    BlockRecord,
    TransactionSet,
    normalize_block,
    normalize_identity,
    normalize_transactions,
)
from .boundary import (
    SHRINKABLE_CODES,
    AnchorCheck,
    BoundaryError,
    FinalizationCheck,
    RunBoundary,
    VerifiedAnchor,
    check_anchor,
    check_finalized,
    fix_boundary,
    require_within,
)
from .errors import SourceError
from .fields import FieldIssue
from .identity import IdentityCheck, check_identity, nemesis_from_mongo
from .mongo import MongoReader
from .observation import ChainObservation, build_chain_observation
from .rest import RestReader
from .statements import (
    BlockRewards,
    BlockStatements,
    OperationRecord,
    TransferRecord,
    build_transfers_and_operations,
    chunk_rewards,
    normalize_statements,
)

_DISPOSITION_ORDER = (
    Disposition.CONTINUE,
    Disposition.DEFER,
    Disposition.DISCARD,
    Disposition.STOP_NETWORK,
)


def _worst(dispositions: Iterable[Disposition]) -> Disposition:
    result = Disposition.CONTINUE
    for item in dispositions:
        if _DISPOSITION_ORDER.index(item) > _DISPOSITION_ORDER.index(result):
            result = item
    return result


def _try[T](call: Callable[[], T]) -> T | SourceError:
    try:
        return call()
    except SourceError as error:
        return error


# ---- 取得結果の契約（取得設計7.5） ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Coverage:
    """データ種別・範囲ごとの取得・検証状況。`None` は未確認・適用外。正常な0件は0。"""

    data_kind: str
    requested_height_ranges: tuple[HeightRange, ...]
    received_height_ranges: tuple[HeightRange, ...]
    validated_height_ranges: tuple[HeightRange, ...]
    missing_height_ranges: tuple[HeightRange, ...]
    mismatched_height_ranges: tuple[HeightRange, ...]
    expected_count: int | None
    received_count: int
    valid_count: int
    invalid_count: int
    count_verified: bool | None
    continuity_verified: bool | None

    @property
    def completeness(self) -> Completeness:
        """要求範囲に対する完全性の要約（指標別の判定は統計層）。"""
        if self.mismatched_height_ranges:
            return Completeness.MISMATCH
        verified = self.count_verified is True and (
            self.data_kind != "blocks" or self.continuity_verified is True
        )
        if self.validated_height_ranges == self.requested_height_ranges and verified:
            return Completeness.COMPLETE
        if self.validated_height_ranges:
            return Completeness.PARTIAL
        if self.missing_height_ranges:
            return Completeness.GAP
        return Completeness.UNVERIFIED


@dataclass(frozen=True, slots=True)
class ChunkRecords:
    blocks: tuple[BlockRecord, ...]
    transactions: TransactionSet
    statements: Mapping[int, BlockStatements]
    transfers: tuple[TransferRecord, ...]
    operations: tuple[OperationRecord, ...]
    rewards: Mapping[int, BlockRewards]


@dataclass(frozen=True, slots=True)
class AcquisitionResult:
    run_id: str
    network: NetworkIdentifier
    generation_id: bytes | None
    source: Source
    operation: str
    requested_range: HeightRange | None
    scope: str | None
    acquisition: Acquisition
    requested_finality: Finality | None
    started_at_ms: int
    finished_at_ms: int
    source_observed_at_ms: int | None
    source_freshness: Freshness | None
    records: ChunkRecords | None
    coverage: tuple[Coverage, ...]
    issues: tuple[Issue, ...]
    disposition: Disposition = Disposition.CONTINUE
    adoptable: bool = False
    failure_code: str | None = None

    @property
    def shrinkable(self) -> bool:
        """時間切れ・件数/容量超過（幅の縮小で解消し得る失敗）か。"""
        return self.failure_code in SHRINKABLE_CODES


@dataclass(frozen=True, slots=True)
class RunContext:
    """実行単位の固定文脈（取得設計3.6/7.5 RunContext）。"""

    run_id: str
    network: NetworkIdentifier
    generation_id: bytes | None
    identity_status: IdentityStatus
    settings_version: int | None
    started_at_ms: int
    boundary: RunBoundary | None
    latest_hash: bytes | None
    verified_anchor: VerifiedAnchor | None
    previous_anchor: VerifiedAnchor | None
    identity: IdentityCheck
    finalization: FinalizationCheck | None
    anchor_check: AnchorCheck | None
    disposition: Disposition
    issues: tuple[Issue, ...] = field(default=())

    @property
    def onchain_allowed(self) -> bool:
        """当該実行でオンチェーン取得を開始してよいか（照合がすべて揃い一致）。"""
        return (
            self.disposition is Disposition.CONTINUE
            and self.identity_status is IdentityStatus.VERIFIED
            and self.boundary is not None
        )


@dataclass(frozen=True, slots=True)
class RunStart:
    context: RunContext
    observation: ChainObservation


def start_run(
    *,
    run_id: str,
    network: NetworkIdentifier,
    rest: RestReader,
    mongo: MongoReader | None,
    registered: ChainIdentity | None,
    stored_anchor: VerifiedAnchor | None,
    settings_version: int | None,
    now_ms: Callable[[], int],
) -> RunStart:
    """収集開始時の照合（取得設計3.2の手順1〜5）。取得失敗は根拠欠損として扱い例外にしない。"""
    require_uuid(run_id)
    started = now_ms()
    node_info = _try(lambda: rest.node_info().value)
    rest_nemesis = _try(lambda: rest.block(1).value)
    mongo_nemesis = (
        nemesis_from_mongo(_try(lambda: mongo.block_identities(1, 1)), network)
        if mongo is not None
        else None
    )
    identity = check_identity(network, registered, node_info, rest_nemesis, mongo_nemesis)
    generation_id = identity.generation_id
    chain_info = _try(rest.chain_info)
    issues: list[Issue] = []
    boundary = None
    boundary_issue = None
    if not isinstance(chain_info, SourceError):
        try:
            boundary = fix_boundary(network, generation_id, chain_info)
        except BoundaryError as error:
            boundary_issue = error.issue
            issues.append(error.issue)
    else:
        issues.append(_source_issue(chain_info, network, generation_id, Disposition.DEFER))
    latest_block = _try(lambda: rest.block(boundary.height)) if boundary is not None else None
    if isinstance(latest_block, SourceError):
        issues.append(_source_issue(latest_block, network, generation_id, Disposition.CONTINUE))
    finalization = anchor_check = None
    verified = identity.status is IdentityStatus.VERIFIED and identity.identity is not None
    if verified and boundary is not None:
        assert identity.identity is not None
        f = boundary.finalized_height
        finalization = check_finalized(
            boundary,
            identity.identity,
            _try(lambda: rest.block(f)),
            _try(lambda: mongo.block_identities(f, f)) if mongo is not None else None,
            _try(
                lambda: mongo.finalized_round(
                    boundary.finalization_epoch, boundary.finalization_point
                )
            )
            if mongo is not None
            else None,
        )
        if stored_anchor is not None:
            h = stored_anchor.height
            anchor_check = check_anchor(
                stored_anchor,
                boundary,
                _try(lambda: rest.block(h)),
                _try(lambda: mongo.block_identities(h, h)) if mongo is not None else None,
            )
    health = _try(rest.node_health)
    dispositions = [identity.disposition]
    if boundary is None:
        dispositions.append(Disposition.DEFER)
    if finalization is not None:
        dispositions.append(finalization.disposition)
    if anchor_check is not None:
        dispositions.append(anchor_check.disposition)
    disposition = _worst(dispositions)
    new_anchor = None
    if (
        verified
        and boundary is not None
        and finalization is not None
        and finalization.verified
        and (anchor_check is None or anchor_check.verified)
    ):
        assert generation_id is not None
        new_anchor = VerifiedAnchor(
            generation_id, boundary.finalized_height, boundary.finalized_hash
        )
    finished = now_ms()
    observation = build_chain_observation(
        run_id=run_id,
        network=network,
        attempted_at_ms=started,
        finished_at_ms=finished,
        identity=identity,
        chain_info=chain_info,
        latest_block=latest_block,
        finalization=finalization,
        anchor=stored_anchor,
        anchor_check=anchor_check,
        health=health,
        settings_version=settings_version,
        boundary_issue=boundary_issue,
    )
    context = RunContext(
        run_id=run_id,
        network=network,
        generation_id=generation_id,
        identity_status=identity.status,
        settings_version=settings_version if verified else None,
        started_at_ms=started,
        boundary=boundary,
        latest_hash=observation.latest_hash,
        verified_anchor=new_anchor,
        previous_anchor=stored_anchor,
        identity=identity,
        finalization=finalization,
        anchor_check=anchor_check,
        disposition=disposition,
        issues=(
            *identity.issues,
            *issues,
            *(() if finalization is None else finalization.issues),
            *(() if anchor_check is None else anchor_check.issues),
        ),
    )
    return RunStart(context, observation)


def _source_issue(
    error: SourceError,
    network: NetworkIdentifier,
    generation_id: bytes | None,
    disposition: Disposition,
    height_range: HeightRange | None = None,
) -> Issue:
    return Issue(
        error.code,
        Severity.WARNING,
        disposition,
        source=error.source,
        operation=error.operation,
        network=network,
        generation_id=generation_id,
        height_range=height_range,
        field=error.field,
    )


@dataclass(frozen=True, slots=True)
class RunEndCheck:
    """実行終了時の世代・固定Fハッシュの再確認（取得設計3.4）。"""

    verified: bool
    disposition: Disposition
    issues: tuple[Issue, ...]


def recheck_run_end(
    context: RunContext, rest: RestReader, mongo: MongoReader | None
) -> RunEndCheck:
    """登録世代と固定Fのハッシュを再確認する。失敗は実行状態に反映し、既存の整合チャンクは消さない。"""
    if not context.onchain_allowed:
        raise ValueError("run did not start on-chain acquisition")
    boundary = context.boundary
    identity = context.identity.identity
    assert boundary is not None and identity is not None
    again = check_identity(
        context.network,
        identity,
        _try(lambda: rest.node_info().value),
        _try(lambda: rest.block(1).value),
        nemesis_from_mongo(_try(lambda: mongo.block_identities(1, 1)), context.network)
        if mongo is not None
        else None,
    )
    f = boundary.finalized_height
    anchor = VerifiedAnchor(identity.generation_id, f, boundary.finalized_hash)
    final = check_anchor(
        anchor,
        boundary,
        _try(lambda: rest.block(f)),
        _try(lambda: mongo.block_identities(f, f)) if mongo is not None else None,
    )
    disposition = _worst((again.disposition, final.disposition))
    return RunEndCheck(
        verified=disposition is Disposition.CONTINUE,
        disposition=disposition,
        issues=(*again.issues, *final.issues),
    )


# ---- チャンク取得 -----------------------------------------------------------------------------


def _ranges(heights: Iterable[int]) -> tuple[HeightRange, ...]:
    return normalize_ranges(HeightRange(h, h) for h in heights)


class _IssueBuilder:
    def __init__(self, network: NetworkIdentifier, generation_id: bytes | None) -> None:
        self.network = network
        self.generation_id = generation_id
        self.by_code: dict[tuple[str, str, Disposition, Severity], set[int]] = defaultdict(set)
        self.fields: dict[tuple[str, str, str], tuple[int, int, int]] = {}
        self.extra: list[Issue] = []

    def add_range(self, code: str, data_kind: str, rng: HeightRange, count: int) -> None:
        """高さを特定できない異常（帰属不能な行等）を範囲と件数で記録する。"""
        self.extra.append(
            Issue(
                code,
                Severity.WARNING,
                Disposition.CONTINUE,
                source=Source.MONGO,
                operation=data_kind,
                network=self.network,
                generation_id=self.generation_id,
                height_range=rng,
                affected_count=count,
            )
        )

    def add(
        self,
        code: str,
        data_kind: str,
        heights: Iterable[int],
        disposition: Disposition = Disposition.CONTINUE,
        severity: Severity = Severity.WARNING,
    ) -> None:
        self.by_code[(code, data_kind, disposition, severity)].update(heights)

    def add_fields(self, data_kind: str, height: int, issues: Iterable[FieldIssue]) -> None:
        for issue in issues:
            key = (data_kind, issue.field, issue.code)
            low, high, count = self.fields.get(key, (height, height, 0))
            self.fields[key] = (min(low, height), max(high, height), count + 1)

    def build(self) -> tuple[Issue, ...]:
        result: list[Issue] = []
        for (code, kind, disposition, severity), heights in sorted(
            self.by_code.items(), key=lambda item: item[0][:2]
        ):
            for rng in _ranges(heights):
                result.append(
                    Issue(
                        code,
                        severity,
                        disposition,
                        source=Source.MONGO,
                        operation=kind,
                        network=self.network,
                        generation_id=self.generation_id,
                        height_range=rng,
                        affected_count=rng.count,
                    )
                )
        for (kind, field_path, code), (low, high, count) in sorted(self.fields.items()):
            result.append(
                Issue(
                    code,
                    Severity.DIAGNOSTIC if code == "statement_count_missing" else Severity.WARNING,
                    Disposition.CONTINUE,
                    source=Source.MONGO,
                    operation=kind,
                    network=self.network,
                    generation_id=self.generation_id,
                    height_range=HeightRange(low, high),
                    field=field_path,
                    affected_count=count,
                )
            )
        return (*result, *self.extra)


@dataclass(frozen=True, slots=True)
class ChunkInput:
    """チャンクの固定入力。設定値は当該高に適用確認済みの値だけを渡す（不明はNone）。"""

    chunk: HeightRange
    finality: Finality
    epoch_adjustment_seconds: int | None
    currency_mosaic_id: int | None
    previous_hash: bytes | None = None
    stored_hashes: Mapping[int, bytes] = field(default_factory=dict)


def acquire_chunk(
    context: RunContext, mongo: MongoReader, request: ChunkInput, now_ms: Callable[[], int]
) -> AcquisitionResult:
    """固定境界内の1チャンクを取得・正規化・検証する（取得設計3.4）。

    取得失敗（時間切れ・件数/容量超過・接続失敗等）では受信途中のデータを採用せず、`records=None`・
    `failure_code` を返す。暫定・未保存確定チャンクで取得前後のハッシュが変化・欠損した場合は採用不可。
    保存済み確定ハッシュとの不一致は当該networkの停止。
    """
    if not context.onchain_allowed:
        raise ValueError("on-chain acquisition is not allowed for this run")
    boundary = context.boundary
    generation_id = context.generation_id
    assert boundary is not None and generation_id is not None
    chunk, finality = request.chunk, request.finality
    require_within(boundary, chunk, finality)
    network = context.network
    started = now_ms()

    def failed(error: SourceError) -> AcquisitionResult:
        disposition = Disposition.DEFER
        return AcquisitionResult(
            run_id=context.run_id,
            network=network,
            generation_id=generation_id,
            source=Source.MONGO,
            operation="blocks",
            requested_range=chunk,
            scope=None,
            acquisition=Acquisition.FAILED,
            requested_finality=finality,
            started_at_ms=started,
            finished_at_ms=now_ms(),
            source_observed_at_ms=None,
            source_freshness=None,
            records=None,
            coverage=(),
            issues=(_source_issue(error, network, generation_id, disposition, chunk),),
            disposition=disposition,
            adoptable=False,
            failure_code=error.code,
        )

    try:
        block_rows = mongo.blocks(chunk.start, chunk.end)
        transaction_rows = mongo.transactions(chunk.start, chunk.end)
        statement_rows = mongo.statements(chunk.start, chunk.end)
        recheck_rows = mongo.block_identities(chunk.start, chunk.end)
    except SourceError as error:
        return failed(error)

    issues = _IssueBuilder(network, generation_id)
    requested = set(range(chunk.start, chunk.end + 1))

    # ---- ブロック: 存在・一意性・network・ハッシュ・連続性
    by_height: dict[int, list[BlockRecord]] = defaultdict(list)
    invalid_blocks = 0
    for row in block_rows:
        record, field_issues = normalize_block(
            row, network, generation_id, request.epoch_adjustment_seconds
        )
        if record is None or record.height not in requested:
            invalid_blocks += 1
            continue
        by_height[record.height].append(record)
        issues.add_fields("blocks", record.height, field_issues)
    if invalid_blocks:
        issues.add_range("invalid_structure", "blocks", chunk, invalid_blocks)
    blocks: dict[int, BlockRecord] = {}
    mismatched: set[int] = set()
    for height, records in by_height.items():
        if len(records) != 1:
            mismatched.add(height)
            issues.add("duplicate_record", "blocks", [height])
        else:
            blocks[height] = records[0]
    missing = requested - set(by_height)
    if missing:
        issues.add("block_missing", "blocks", missing)
    unlinked: set[int] = set()
    for height, record in blocks.items():
        previous = blocks.get(height - 1)
        expected = (
            previous.block_hash
            if previous is not None
            else (request.previous_hash if height == chunk.start else None)
        )
        if record.previous_block_hash is None:
            unlinked.add(height)
        elif expected is None:
            if height != 1:
                unlinked.add(height)
        elif record.previous_block_hash != expected:
            mismatched.add(height)
            issues.add("block_link_mismatch", "blocks", [height], Disposition.DEFER)

    # ---- 取得後のハッシュ再照合
    after: dict[int, list[bytes]] = defaultdict(list)
    for row in recheck_rows:
        identity, _ = normalize_identity(row, network)
        if identity is not None:
            after[identity.height].append(identity.block_hash)
    changed = {h for h, record in blocks.items() if after.get(h) != [record.block_hash]}
    if changed:
        mismatched |= changed
        issues.add("block_hash_changed", "blocks", changed, Disposition.DEFER)

    # ---- 保存済み確定ハッシュとの照合
    stop = False
    for height, stored in request.stored_hashes.items():
        found = blocks.get(height)
        if found is not None and found.block_hash != stored:
            stop = True
            mismatched.add(height)
            issues.add(
                "finalized_hash_mismatch",
                "blocks",
                [height],
                Disposition.STOP_NETWORK,
                Severity.ERROR,
            )

    valid_blocks = {h: b for h, b in blocks.items() if h not in mismatched}
    excluded = frozenset(requested - set(valid_blocks))

    # ---- 取引
    transactions = normalize_transactions(
        transaction_rows, valid_blocks, network, generation_id, excluded
    )
    tx_validated, tx_mismatched = set(), set()
    for height, check in transactions.checks.items():
        for code in check.codes:
            issues.add(
                code,
                "transactions",
                [height],
                severity=Severity.DIAGNOSTIC if code == "coverage_unverified" else Severity.WARNING,
            )
        if check.complete:
            tx_validated.add(height)
        elif check.counts_verified is False or not check.structure_verified:
            tx_mismatched.add(height)
    if transactions.unattributed_rows:
        issues.add_range("invalid_structure", "transactions", chunk, transactions.unattributed_rows)
    for record in (*transactions.top_level, *transactions.embedded):
        issues.add_fields("transactions", record.height, record.field_issues)

    # ---- Statement・Receipt・Alias
    statements, unattributed_statements = normalize_statements(
        statement_rows, valid_blocks, excluded
    )
    if unattributed_statements:
        issues.add_range("invalid_structure", "statements", chunk, unattributed_statements)
    st_validated, st_mismatched = set(), set()
    for height, block_statements in statements.items():
        for code in block_statements.codes:
            issues.add(code, "statements", [height])
        issues.add_fields("statements", height, block_statements.field_issues)
        if block_statements.complete is True:
            st_validated.add(height)
        elif block_statements.complete is False:
            st_mismatched.add(height)
    transfers, operations = build_transfers_and_operations(transactions, statements, network)
    for transfer in transfers:
        codes = {m.resolution.code for m in transfer.mosaics or () if m.resolution is not None}
        if transfer.recipient is not None:
            codes.add(transfer.recipient.code)
        for code in codes - {None}:
            issues.add(code, "resolutions", [transfer.height])  # type: ignore[arg-type]
    for operation in operations:
        for code in operation.codes:
            issues.add(code, "operations", [operation.height])
    rewards = chunk_rewards(valid_blocks, statements, request.currency_mosaic_id)
    for height, reward in rewards.items():
        for code in reward.codes:
            if code not in ("statement_count_missing", "statement_count_mismatch"):
                issues.add(code, "receipts", [height])

    # 暫定チャンクは変化・欠損を含めば採用しない。確定チャンクは欠損区間を明示して採用できるが、
    # ハッシュ変化・連結不一致・重複などの矛盾があれば採用しない。
    adoptable = not stop and not mismatched and not (finality is Finality.PROVISIONAL and missing)
    disposition = (
        Disposition.STOP_NETWORK
        if stop
        else (Disposition.DEFER if not adoptable else Disposition.CONTINUE)
    )
    received = set(by_height)
    block_validated = set(valid_blocks) - unlinked if adoptable else set()
    continuity: bool | None
    if mismatched:
        continuity = False
    elif missing or unlinked:
        continuity = None
    else:
        continuity = True
    tx_expected = None
    if valid_blocks and all(b.total_transaction_count is not None for b in valid_blocks.values()):
        tx_expected = sum(b.total_transaction_count for b in valid_blocks.values())  # type: ignore[misc]
    st_expected = None
    if valid_blocks and all(b.statements_count is not None for b in valid_blocks.values()):
        st_expected = sum(b.statements_count for b in valid_blocks.values())  # type: ignore[misc]
    requested_ranges = (chunk,)
    valid_heights = set(valid_blocks)
    coverage = (
        Coverage(
            data_kind="blocks",
            requested_height_ranges=requested_ranges,
            received_height_ranges=_ranges(received),
            validated_height_ranges=_ranges(block_validated),
            missing_height_ranges=_ranges(missing),
            mismatched_height_ranges=_ranges(mismatched),
            expected_count=chunk.count,
            received_count=len(block_rows),
            valid_count=len(valid_blocks),
            invalid_count=invalid_blocks + (len(blocks) - len(valid_blocks)),
            count_verified=len(block_rows) == chunk.count and not missing and not invalid_blocks,
            continuity_verified=continuity,
        ),
        _dependent_coverage(
            "transactions",
            requested_ranges,
            valid_heights,
            tx_validated,
            tx_mismatched,
            missing | (requested - valid_heights),
            tx_expected,
            len(transaction_rows),
            len(transactions.top_level) + len(transactions.embedded),
            _tx_count_verified(transactions),
        ),
        _dependent_coverage(
            "statements",
            requested_ranges,
            valid_heights,
            st_validated,
            st_mismatched,
            missing | (requested - valid_heights),
            st_expected,
            len(statement_rows.transaction)
            + len(statement_rows.address_resolution)
            + len(statement_rows.mosaic_resolution),
            sum(s.valid_document_count for s in statements.values()),
            None
            if unattributed_statements or not statements
            else (False if st_mismatched else (True if st_validated == valid_heights else None)),
        ),
    )
    records = ChunkRecords(
        blocks=tuple(valid_blocks[h] for h in sorted(valid_blocks)),
        transactions=transactions,
        statements=statements,
        transfers=transfers,
        operations=operations,
        rewards=rewards,
    )
    return AcquisitionResult(
        run_id=context.run_id,
        network=network,
        generation_id=generation_id,
        source=Source.MONGO,
        operation="blocks",
        requested_range=chunk,
        scope=None,
        acquisition=Acquisition.ACQUIRED,
        requested_finality=finality,
        started_at_ms=started,
        finished_at_ms=now_ms(),
        source_observed_at_ms=None,
        source_freshness=None,
        records=records if adoptable else None,
        coverage=coverage,
        issues=issues.build(),
        disposition=disposition,
        adoptable=adoptable,
    )


def _tx_count_verified(transactions: TransactionSet) -> bool | None:
    states = [c.counts_verified for c in transactions.checks.values()]
    if not states or transactions.unattributed_rows:
        return None
    if any(s is False for s in states):
        return False
    if all(s is True for s in states):
        return True
    return None


def _dependent_coverage(
    data_kind: str,
    requested: tuple[HeightRange, ...],
    received: set[int],
    validated: set[int],
    mismatched: set[int],
    missing: set[int],
    expected: int | None,
    received_count: int,
    valid_count: int,
    count_verified: bool | None,
) -> Coverage:
    return Coverage(
        data_kind=data_kind,
        requested_height_ranges=requested,
        received_height_ranges=_ranges(received),
        validated_height_ranges=_ranges(validated),
        missing_height_ranges=_ranges(missing),
        mismatched_height_ranges=_ranges(mismatched),
        expected_count=expected,
        received_count=received_count,
        valid_count=valid_count,
        invalid_count=max(0, received_count - valid_count),
        count_verified=count_verified,
        continuity_verified=None,
    )
