"""Offline CLI smoke tests."""

from importlib.metadata import version

import pytest

from symbol_network_report.cli import main


def test_no_arguments_print_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "usage: symbol-network-report" in capsys.readouterr().out


def test_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "--version" in capsys.readouterr().out


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    expected = f"symbol-network-report {version('symbol-network-report')}"
    assert capsys.readouterr().out.strip() == expected


def test_unknown_command_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["collect"])
    assert exc.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err
