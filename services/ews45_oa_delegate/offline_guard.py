"""Forbid live OA/Exchange calls in all default tests, including upstream ones."""

import ipaddress
import socket

import pytest


@pytest.fixture(autouse=True)
def forbid_live_network(monkeypatch):
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def guarded(original):
        def call(sock, address):
            if isinstance(address, tuple):
                try:
                    is_loopback = ipaddress.ip_address(address[0]).is_loopback
                except ValueError:
                    is_loopback = False
                if is_loopback:
                    return original(sock, address)
            raise AssertionError("Live network access is forbidden in offline tests")
        return call

    monkeypatch.setattr(socket.socket, "connect", guarded(connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guarded(connect_ex))
