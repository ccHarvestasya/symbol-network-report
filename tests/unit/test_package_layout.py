import ast
from pathlib import Path

import symbol_network_report

PACKAGE = Path(symbol_network_report.__file__).parent
UPPER = ("storage", "acquisition", "statistics", "reference", "operations")


def imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.append("." * node.level + (node.module or ""))
    return names


def test_core_does_not_depend_on_upper_packages():
    """共通型（core）が取得・保存・統計・参照・運用へ依存しないこと。"""
    for path in (PACKAGE / "core").glob("*.py"):
        for name in imported_modules(path):
            stripped = name.lstrip(".")
            assert not stripped.startswith(UPPER), (path.name, name)
            assert not stripped.startswith(tuple(f"symbol_network_report.{p}" for p in UPPER))


def test_no_module_imports_archive():
    """現行コードが凍結済みarchiveをimportしないこと。"""
    for path in PACKAGE.rglob("*.py"):
        for name in imported_modules(path):
            assert "archive" not in name, (path, name)


def test_storage_does_not_load_secrets():
    """保存層が秘密ファイルの読込みAPIを参照しないこと。"""
    for path in (PACKAGE / "storage").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "load_secrets" not in text and "secrets" not in text, path.name


def test_ddl_resources_are_packaged():
    """DDL正本がパッケージ内リソースとして配置されていること。"""
    from importlib import resources

    from symbol_network_report.storage.schema import DDL_RESOURCES

    for name in DDL_RESOURCES:
        assert resources.files("symbol_network_report.storage").joinpath("sql", name).is_file()
