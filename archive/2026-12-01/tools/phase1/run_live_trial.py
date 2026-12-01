"""Run the approved Testnet trial as fixed steps, stopping at the first unexpected result.

    python3 -I tools/phase1/run_live_trial.py first <finalized height>
    python3 -I tools/phase1/run_live_trial.py second

Nothing is retried. Only fixed fields are shown and recorded; the chain ID is neither.
"""

import argparse
import json
import os
import re
import resource
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

NETWORK = "testnet"
FILES = ("config", "evidence")
HEIGHTS = 20
BUDGET_SECONDS = 120
STEP_SECONDS = 180
CLI = ("mise", "exec", "--", "uv", "run", "--locked", "--no-sync", "symbol-network-report")
SHOWN = ("state", "code", "commits", "blocks", "caught_up", "independent_seed_matched", "versions")
REPOSITORY = Path(__file__).resolve().parents[2]


class Stop(Exception):
    def __init__(self, reason: str, code: int = 1) -> None:
        super().__init__(reason)
        self.code = code


def now() -> datetime:
    return datetime.now(UTC)


def git(*arguments: str) -> str:
    command = ["git", "-C", str(REPOSITORY), *arguments]
    try:
        done = subprocess.run(command, check=True, capture_output=True, text=True)
    except OSError, subprocess.CalledProcessError:
        raise Stop("git failed") from None
    return done.stdout.strip()


def execute(command: list[str], limit: float = STEP_SECONDS) -> tuple[int, str, bool]:
    """One command in its own group, so Ctrl-C and the time limit reach all of it once."""
    process = subprocess.Popen(
        command,
        cwd=REPOSITORY,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        process_group=0,
    )
    timeout: float | None = limit
    signalled = False
    while True:
        try:
            out, _ = process.communicate(timeout=timeout)
            return process.returncode, out, signalled
        except subprocess.TimeoutExpired, KeyboardInterrupt:
            # The command records the interruption itself; wait for it instead of killing it.
            timeout, signalled = None, True
            try:
                os.killpg(process.pid, signal.SIGINT)
            except ProcessLookupError:
                pass


class Trial:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.home = Path.home() / "snr-live-p106"
        self.root = self.home / "data" / "trial"
        self.records = self.home / "records"
        started = now()
        self.reference = f"p106-{NETWORK}-{started:%Y%m%d}"
        self.require()
        path = self.records / f"{NETWORK}-{mode}-{started:%Y%m%dT%H%M%S%fZ}.log"
        self.log = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    def completed(self, mode: str) -> bool:
        logs = self.records.glob(f"{NETWORK}-{mode}-*.log")
        return any(f"OK {mode}" in log.read_text().splitlines() for log in logs)

    def require(self) -> None:
        if not self.records.is_dir():
            raise Stop("records directory is missing")
        if git("status", "--porcelain"):
            raise Stop("working tree has changes")
        if self.mode == "first" and self.root.exists():
            raise Stop("trial data already exists")
        if self.mode == "second" and not self.completed("first"):
            raise Stop("first has not completed")
        if self.mode == "second" and self.completed("second"):
            raise Stop("second has already completed")

    def say(self, text: str) -> None:
        print(text, flush=True)
        os.write(self.log, f"{text}\n".encode())

    def live(self) -> list[str]:
        files = [f"--{name}={self.home / name / f'{NETWORK}.toml'}" for name in FILES]
        limits = [f"--budget-seconds={BUDGET_SECONDS}"]
        return [*files, f"--network={NETWORK}", *self.stored(), *limits]

    def stored(self) -> list[str]:
        return [f"--data-root={self.root}"]

    def step(self, name: str, *arguments: str) -> dict:
        started = time.monotonic()
        code, out, signalled = execute([*CLI, *arguments])
        seconds = time.monotonic() - started
        try:
            row = json.loads(out.splitlines()[-1])
        except IndexError, ValueError:
            row = None
        if not isinstance(row, dict):
            row = {}
        shown = json.dumps({key: row[key] for key in SHOWN if key in row})
        self.say(f"{name} rc={code} sec={seconds:.1f} {shown}")
        if code:
            raise Stop(f"{name} failed", code if code > 0 else 1)
        if signalled:
            # Finished before the signal took effect; the administrator still asked to stop.
            raise Stop(f"{name} was interrupted", 6)
        return row

    def collect(self) -> dict:
        size = [f"--max-heights={HEIGHTS}", f"--chunk-heights={HEIGHTS}"]
        return self.step("collect", "collect", "run", *size, *self.live())

    def first(self, finalized: int) -> None:
        row = self.step("inspect", "chain", "inspect", "--show-chain-id", *self.live())
        chain_id = row.get("chain_id")
        matched = row.get("independent_seed_matched") is True
        if not matched or not isinstance(chain_id, str):
            raise Stop("inspect result is unexpected")
        if not re.fullmatch(r"[0-9a-f]{64}", chain_id):
            raise Stop("inspect result is unexpected")
        approval = [f"--chain-id={chain_id}", f"--reference={self.reference}"]
        self.step("register", "chain", "register", *approval, *self.live())
        self.step("activate", "chain", "activate", *approval, *self.stored())
        start = [f"--start-height={finalized - HEIGHTS + 1}", f"--reference={self.reference}"]
        self.step("init", "collect", "init", *start, *self.live())
        row = self.collect()
        if (row.get("commits"), row.get("blocks")) != (1, HEIGHTS):
            raise Stop("collect result is unexpected")

    def second(self) -> None:
        blocks = self.collect().get("blocks")
        if type(blocks) is not int or not 0 <= blocks <= HEIGHTS:
            raise Stop("collect result is unexpected")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Approved Testnet trial, one run at a time.")
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("first").add_argument("finalized", type=int)
    modes.add_parser("second")
    args = parser.parse_args(argv)
    if args.mode == "first" and not HEIGHTS < args.finalized < 10**12:
        parser.error("invalid finalized height")
    os.umask(0o077)
    try:
        trial = Trial(args.mode)
    except Stop as stop:
        print(f"STOP {stop}")
        return stop.code
    try:
        trial.say(f"{now():%Y-%m-%dT%H:%M:%SZ} {git('rev-parse', 'HEAD')}")
        trial.first(args.finalized) if args.mode == "first" else trial.second()
    except Stop as stop:
        trial.say(f"STOP {stop}")
        return stop.code
    except KeyboardInterrupt:
        trial.say("STOP interrupted")
        return 6
    finally:
        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        trial.say(f"max_rss_kib={peak}")
    trial.say(f"OK {args.mode}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
