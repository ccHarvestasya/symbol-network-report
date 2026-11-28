"""The operator-run isolation script stays importable; only its vertical part runs here."""

import importlib.util
from pathlib import Path
from types import ModuleType

from sim_chain import SimChain, _Database

PATH = Path(__file__).parents[1] / "tools" / "phase1" / "check_isolated_mongo.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_isolated_mongo", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_vertical_part_with_simulated_database(tmp_path: Path) -> None:
    """No Docker or MongoDB: the same function is used against the disposable server."""
    chain = SimChain(tip=1300, finalized=1250, step_ms=30_000)
    load().verify_vertical(chain, _Database(chain), tmp_path)
