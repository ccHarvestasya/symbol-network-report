"""Administrative CLI entry point; no data acquisition in P1-01."""

import argparse
from importlib.metadata import version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="symbol-network-report",
        description="Symbol network statistics (development scaffold; no collection commands).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s " + version("symbol-network-report"),
    )
    parser.parse_args(argv)
    parser.print_help()
    return 0
