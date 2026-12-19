"""Prove the autouse socket guard actually blocks connections."""

from __future__ import annotations

import socket

import pytest


def test_socket_guard_blocks_connections(no_network: list[str]) -> None:
    with pytest.raises(AssertionError, match="network access attempted"):
        socket.create_connection(("127.0.0.1", 9))
    with pytest.raises(AssertionError, match="network access attempted"):
        socket.getaddrinfo("telemetry.scalevector.ai", 443)
    assert no_network == ["create_connection", "getaddrinfo"]
    # This test deliberately trips the guard; the autouse teardown must still
    # fail every other test that attempts a connection.
    no_network.clear()
