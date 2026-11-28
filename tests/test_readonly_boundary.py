"""Static review: no acquisition write path, and drivers stay inside their adapters."""

import ast
from pathlib import Path

import pytest

import symbol_network_report

SOURCES = sorted(Path(symbol_network_report.__file__).parent.rglob("*.py"))
WRITES = {
    "insert_one",
    "insert_many",
    "update_one",
    "update_many",
    "replace_one",
    "delete_one",
    "delete_many",
    "bulk_write",
    "find_one_and_update",
    "find_one_and_replace",
    "find_one_and_delete",
    "create_index",
    "create_indexes",
    "drop_index",
    "drop_indexes",
    "create_collection",
    "drop_collection",
    "drop_database",
    "aggregate",
    "aggregate_raw_batches",
    "run_command",
    "start_session",
    "post",
    "put",
    "patch",
    "delete",
}
DRIVERS = {
    "pymongo": {"mongo_reads.py"},
    "bson": {"mongo_reads.py", "mongo_normalization.py"},
    "httpx": {"http_reads.py"},
    "sqlite3": {"storage.py", "collector.py"},
    "subprocess": set(),
    "socket": set(),
    "ctypes": set(),
    "pickle": set(),
}


def trees() -> list[tuple[str, ast.Module]]:
    return [(path.name, ast.parse(path.read_text(encoding="utf-8"))) for path in SOURCES]


def test_no_write_or_shell_calls() -> None:
    for name, tree in trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in WRITES, name
                assert node.func.attr not in {"system", "popen", "$out"}, name
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec", "compile", "__import__"}, name


@pytest.mark.parametrize("module", sorted(DRIVERS))
def test_driver_imports_are_confined(module: str) -> None:
    for name, tree in trees():
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        if module in imported:
            assert name in DRIVERS[module]


def test_only_fixed_mongo_commands() -> None:
    tree = next(tree for name, tree in trees() if name == "mongo_reads.py")
    commands = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "command"
        ):
            assert isinstance(node.args[0], ast.Dict)
            commands.append(node.args[0].keys[0].value)
    assert sorted(commands) == ["buildInfo", "explain"]
