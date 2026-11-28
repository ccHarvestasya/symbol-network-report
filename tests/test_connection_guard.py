"""The guard that keeps every test away from real services."""

import socket
import threading

import httpx
import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError


def test_unbound_port_and_names_are_refused(refused_connections: list[str]) -> None:
    for address in (("127.0.0.1", 27017), ("127.0.0.1", 3000), ("::1", 3000)):
        with pytest.raises(ConnectionRefusedError, match="test guard"):
            socket.create_connection(address, timeout=1)
    for address in (("192.0.2.1", 80), ("example.invalid", 80)):
        with pytest.raises(OSError, match="test guard"):
            socket.create_connection(address, timeout=1)
    with socket.socket() as client, pytest.raises(ConnectionRefusedError):
        client.connect(("192.0.2.1", 80))
    with socket.socket(socket.AF_UNIX) as client, pytest.raises(ConnectionRefusedError):
        client.connect("/var/run/docker.sock")
    assert len(refused_connections) == 7
    refused_connections.clear()


def test_drivers_are_covered(refused_connections: list[str]) -> None:
    with pytest.raises(httpx.ConnectError), httpx.Client(trust_env=False) as client:
        client.get("http://127.0.0.1:3000/")
    assert refused_connections
    refused_connections.clear()
    with MongoClient("127.0.0.1", 27017, serverSelectionTimeoutMS=200) as client:
        with pytest.raises(PyMongoError):
            client.admin.command("ping")
    for thread in threading.enumerate():
        if thread.name.startswith("pymongo_"):
            thread.join(5)
    assert refused_connections
    refused_connections.clear()


def test_a_port_bound_by_the_test_is_allowed(refused_connections: list[str]) -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        socket.create_connection(server.getsockname(), timeout=1).close()
    assert refused_connections == []
