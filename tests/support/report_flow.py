"""Phase 03結合試験の共通手順: 実行開始・世代/設定登録 → 収集開始照合 → チャンク取得 → 採用。

取得元は模擬チェーン（`fake_chain`）、保存先は一時ディレクトリの実SQLite（`writer` fixture）。
"""

import sqlite3
from dataclasses import dataclass

from support.fake_chain import CURRENCY, EPOCH_ADJUSTMENT, FakeChain, FakeClock, Routes
from symbol_network_report.acquisition.acquire import (
    ChunkInput,
    RunContext,
    acquire_chunk,
    start_run,
)
from symbol_network_report.acquisition.http import HttpJsonSource
from symbol_network_report.acquisition.identity import SETTING_ITEMS, SettingsCandidate
from symbol_network_report.acquisition.mongo import MongoReader
from symbol_network_report.acquisition.rest import RestReader
from symbol_network_report.acquisition.runtime import AcquisitionLimits, Budget
from symbol_network_report.core.identifiers import new_uuid
from symbol_network_report.core.quality import Finality, Source
from symbol_network_report.core.ranges import HeightRange
from symbol_network_report.operations.adoption import ChunkAdoption, adopt_chunk
from symbol_network_report.storage.blocks import finalized_hashes, head_hash
from symbol_network_report.storage.chain import (
    adopt_settings_range,
    begin_run,
    register_generation,
    save_run_boundary,
    save_settings_candidate,
)
from symbol_network_report.storage.transaction import write_transaction

LIMITS = AcquisitionLimits(max_attempts=1)
MAX_TRANSACTIONS = 6000


def settings_candidate(chain: FakeChain, **overrides: object) -> SettingsCandidate:
    values: dict[str, object] = dict.fromkeys(SETTING_ITEMS)
    values.update(
        epoch_adjustment_seconds=EPOCH_ADJUSTMENT,
        currency_mosaic_id=CURRENCY,
        currency_divisibility=6,
        currency_start_height=1,
        currency_duration=0,
        enable_verifiable_receipts=True,
        block_generation_target_seconds=30,
        max_transactions_per_block=MAX_TRANSACTIONS,
    )
    values.update(overrides)
    return SettingsCandidate(
        generation_id=chain.identity.generation_id,
        network=chain.network,
        observed_at_ms=1_800_000_000_000,
        values=values,  # type: ignore[arg-type]
        item_codes={},
        evidence={name: "rest_network_properties" for name in SETTING_ITEMS},
    )


@dataclass
class Flow:
    """1回の実行（run）。`adopt` は取得→採用を行い結果を返す。"""

    connection: sqlite3.Connection
    chain: FakeChain
    context: RunContext
    mongo: MongoReader
    clock: FakeClock

    @property
    def generation_id(self) -> bytes:
        assert self.context.generation_id is not None
        return self.context.generation_id

    def acquire(
        self, chunk: HeightRange, finality: Finality, *, epoch: int | None = EPOCH_ADJUSTMENT
    ):
        previous = None
        if chunk.start > 1:
            previous = head_hash(
                self.connection, self.generation_id, chunk.start - 1, Finality.FINALIZED
            )
            if previous is None and finality is Finality.PROVISIONAL:
                previous = head_hash(
                    self.connection, self.generation_id, chunk.start - 1, Finality.PROVISIONAL
                )
        request = ChunkInput(
            chunk=chunk,
            finality=finality,
            epoch_adjustment_seconds=epoch,
            currency_mosaic_id=CURRENCY,
            previous_hash=previous,
            stored_hashes=finalized_hashes(
                self.connection, self.generation_id, chunk.start, chunk.end
            ),
        )
        return acquire_chunk(self.context, self.mongo, request, self.clock.utc_ms)

    def adopt(self, chunk: HeightRange, finality: Finality, **kwargs: object) -> ChunkAdoption:
        epoch = kwargs.pop("epoch", EPOCH_ADJUSTMENT)
        result = self.acquire(chunk, finality, epoch=epoch)  # type: ignore[arg-type]
        assert result.adoptable, [issue.code for issue in result.issues]
        return adopt_chunk(self.connection, self.context, result, self.clock.utc_ms(), **kwargs)  # type: ignore[arg-type]


def readers(chain: FakeChain, db=None):
    clock = FakeClock()
    budget = Budget(clock, 300)
    routes = Routes(chain.rest_routes())
    source = HttpJsonSource(routes.client(), "http://127.0.0.1:3000", Source.REST, LIMITS, budget)
    return (
        RestReader(source, chain.network),
        MongoReader(db or chain.database(), chain.network, LIMITS, budget),
        clock,
    )


def prepare(
    connection: sqlite3.Connection,
    chain: FakeChain,
    *,
    settings: SettingsCandidate | None = None,
    range_start: int | None = 1,
) -> int:
    """世代を登録し設定版を保存する（適用範囲は根拠付きで高1から）。設定版を返す。"""
    run_id = new_uuid()
    with write_transaction(connection):
        begin_run(connection, run_id, "test", 1_800_000_000_000, bytes(32))
        register_generation(connection, chain.identity, run_id, "initial", 1_800_000_000_000)
        version = save_settings_candidate(connection, settings or settings_candidate(chain))
        if range_start is not None:
            adopt_settings_range(
                connection,
                chain.identity.generation_id,
                version,
                range_start,
                None,
                {
                    "open_end_evidence": "fixture",
                    "source": "test",
                    "items": {name: "fixture" for name in SETTING_ITEMS},
                },
                1_800_000_000_000,
                run_id=run_id,
            )
    return version


def start(
    connection: sqlite3.Connection, chain: FakeChain, settings_version: int = 1, db=None
) -> Flow:
    rest, mongo, clock = readers(chain, db)
    run_id = new_uuid()
    with write_transaction(connection):
        begin_run(connection, run_id, "test", clock.utc_ms(), bytes(32))
    started = start_run(
        run_id=run_id,
        network=chain.network,
        rest=rest,
        mongo=mongo,
        registered=chain.identity,
        stored_anchor=None,
        settings_version=settings_version,
        now_ms=clock.utc_ms,
    )
    with write_transaction(connection):
        save_run_boundary(connection, started.context)
    return Flow(connection, chain, started.context, mongo, clock)
