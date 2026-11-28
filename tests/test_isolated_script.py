"""The operator-run isolation script stays importable; only its vertical part runs here."""

import importlib.util
import json
from collections import Counter
from pathlib import Path
from types import ModuleType, SimpleNamespace

from pymongo.errors import AutoReconnect, OperationFailure, ServerSelectionTimeoutError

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


def test_readiness_diagnosis_has_no_messages(monkeypatch, capsys) -> None:
    """A failed readiness check names only classes, codes, and fixed container fields."""
    script = load()
    record = [{"State": {"Status": "exited", "ExitCode": 14, "OOMKilled": False, "Error": "pw"}}]
    monkeypatch.setattr(script, "docker", lambda *_: json.dumps(record))
    try:
        raise AutoReconnect("127.0.0.1:1 secret") from ConnectionRefusedError(111, "secret")
    except AutoReconnect as exc:
        server = SimpleNamespace(error=exc)
    client = SimpleNamespace(
        topology_description=SimpleNamespace(server_descriptions=lambda: {"a": server})
    )
    denied = script.failure_label(OperationFailure("secret", 18), client)
    refused = script.failure_label(ServerSelectionTimeoutError("secret"), client)
    script.diagnose(Counter([denied, refused, refused]), script.container_state("id"), 3.4)
    assert capsys.readouterr().out.splitlines() == [
        "isolated MongoDB: DIAG elapsed=3s",
        "isolated MongoDB: DIAG ping ServerSelectionTimeoutError/AutoReconnect"
        "/ConnectionRefusedError errno=111 x2",
        "isolated MongoDB: DIAG ping OperationFailure code=18 x1",
        "isolated MongoDB: DIAG container Status=exited ExitCode=14 OOMKilled=False",
    ]
