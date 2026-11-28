"""No-network checks for the installed runtime dependencies."""

import sqlite3
import sys
import tomllib
from importlib.metadata import version
from zoneinfo import ZoneInfo

import httpx
import pymongo
from bson import Int64
from jsonschema import Draft202012Validator


def test_runtime_baseline() -> None:
    assert sys.version_info[:2] == (3, 12)
    assert ZoneInfo("Asia/Tokyo").key == "Asia/Tokyo"
    assert tomllib.loads("version = 1") == {"version": 1}
    with sqlite3.connect(":memory:") as db:
        assert db.execute("SELECT 1").fetchone() == (1,)


def test_dependency_versions() -> None:
    assert version("pymongo") == "4.20.2"
    assert version("httpx") == "0.28.1"
    assert version("jsonschema") == "4.26.0"


def test_dependency_local_contracts() -> None:
    assert isinstance(Int64(1), int)
    assert pymongo.MongoClient is not None
    assert httpx.Client is not None
    Draft202012Validator({"type": "integer"}).validate(1)
