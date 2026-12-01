"""Round 20 regression coverage for bounded HTTP and market workloads."""

from __future__ import annotations

import json
import math
from http.client import HTTPConnection
from types import SimpleNamespace
import socket
import threading

import pytest

import human30.studio as studio_module
from human30.environment import EnvironmentRules, simulate_environment
from human30.studio import StudioHTTPServer, StudioRequestHandler, dispatch_api


def test_prior_votes_requires_json_integer_values_and_rejects_non_finite_numbers():
    for value in ("1", 1.0, True, float("inf"), float("-inf"), float("nan")):
        status, response = dispatch_api("POST", "/api/simulate", {"prior_votes": {"9": value}})
        assert status == 400
        assert "prior_votes" in response["error"]


@pytest.mark.parametrize(
    "shop",
    [
        {"shop_id": "bool-price", "base_price": True},
        {"shop_id": "bool-reputation", "reputation": False},
        {"shop_id": "huge-price", "base_price": 10**1000},
    ],
)
def test_market_route_rejects_boolean_and_overflowing_shop_numbers(shop):
    status, response = dispatch_api("POST", "/api/market", {"shops": [shop]})
    assert status == 400
    assert "shop" in response["error"]


def test_environment_revalidates_direct_rules_instances_before_simulation():
    with pytest.raises(ValueError, match="base_price"):
        simulate_environment(1, rules=EnvironmentRules(base_price=float("nan")), ticks=1, rounds=1)

    result = simulate_environment(
        1,
        rules=EnvironmentRules(ticks=0, shelf_stage_hours=0),
        ticks=1,
        rounds=1,
    )
    assert result["ticks"]
    assert all(math.isfinite(float(row["economy"]["gross_revenue"])) for row in result["ticks"])


def test_response_timeout_setup_failure_fails_closed_without_an_unbounded_write():
    class FailingConnection:
        def gettimeout(self):
            return 3.0

        def settimeout(self, _value):
            raise OSError("socket is closed")

    writes: list[bytes] = []
    handler = object.__new__(StudioRequestHandler)
    handler.connection = FailingConnection()
    handler.wfile = SimpleNamespace(write=lambda payload: writes.append(payload))
    handler.close_connection = False
    handler.send_response = lambda _status: writes.append(b"status")
    handler.send_header = lambda _name, _value: writes.append(b"header")
    handler.end_headers = lambda: writes.append(b"end")

    StudioRequestHandler._send_json(handler, 400, {"error": "bad request"})

    assert handler.close_connection is True
    assert writes == []


def test_studio_server_has_a_bounded_non_daemon_worker_pool():
    server = StudioHTTPServer(("127.0.0.1", 0), StudioRequestHandler)
    try:
        assert server.daemon_threads is False
        assert server.block_on_close is True
        acquired = [server.request_slots.acquire(blocking=False) for _ in range(studio_module.MAX_STUDIO_REQUEST_WORKERS)]
        assert all(acquired)
        assert server.request_slots.acquire(blocking=False) is False
        for acquired_slot in acquired:
            if acquired_slot:
                server.request_slots.release()
    finally:
        server.server_close()


def test_saturated_studio_worker_returns_service_unavailable():
    class FakeHandler:
        server = SimpleNamespace(request_slots=threading.BoundedSemaphore(0))
        close_connection = False

        def _send_json(self, status, data):
            self.response = (status, data)

    handler = FakeHandler()
    StudioRequestHandler.handle(handler)

    assert handler.close_connection is True
    assert handler.requestline == "<capacity-rejected>"
    assert handler.response == (503, {"error": "Studio request capacity is full"})


def test_saturated_studio_worker_returns_a_real_http_503(monkeypatch):
    monkeypatch.setattr(studio_module, "MAX_STUDIO_REQUEST_WORKERS", 1)
    entered = threading.Event()
    release = threading.Event()
    original_dispatch = studio_module.dispatch_api

    def slow_dispatch(method, path, body=None):
        if method == "GET" and path == "/api/meta":
            entered.set()
            assert release.wait(timeout=5)
            return 200, {"ok": True}
        return original_dispatch(method, path, body)

    monkeypatch.setattr(studio_module, "dispatch_api", slow_dispatch)
    server = StudioHTTPServer(("127.0.0.1", 0), StudioRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    first = HTTPConnection(*server.server_address, timeout=5)
    second = HTTPConnection(*server.server_address, timeout=5)
    try:
        first.request("GET", "/api/meta")
        assert entered.wait(timeout=5)

        second.request("GET", "/api/meta")
        second_response = second.getresponse()
        assert second_response.status == 503
        second_response.read()

        release.set()
        first_response = first.getresponse()
        assert first_response.status == 200
        assert json.loads(first_response.read()) == {"ok": True}
    finally:
        release.set()
        first.close()
        second.close()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        assert not thread.is_alive()


def test_incomplete_request_headers_are_closed_by_the_header_deadline(monkeypatch):
    monkeypatch.setattr(studio_module, "REQUEST_HEADER_READ_TIMEOUT_SECONDS", 0.05)
    server = StudioHTTPServer(("127.0.0.1", 0), StudioRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = socket.create_connection(server.server_address, timeout=2)
    try:
        connection.sendall(b"GET /api/meta HTTP/1.1\r\nHost: localhost\r\n")
        try:
            data = connection.recv(1)
        except (ConnectionResetError, socket.timeout):
            data = b""
        assert data == b""
    finally:
        connection.close()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        assert not thread.is_alive()
