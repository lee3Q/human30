"""End-to-end smoke coverage for the zero-dependency Web Studio server."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
from typing import Any
from urllib.request import Request, urlopen

import pytest

import human30.studio as studio_module
from human30.studio import StudioHTTPServer, StudioRequestHandler


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def studio_base_url():
    server = StudioHTTPServer(("127.0.0.1", 0), StudioRequestHandler)
    thread = threading.Thread(target=server.serve_forever, name="human30-studio-test", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _request(base_url: str, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, str], Any]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(
        f"{base_url}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urlopen(request, timeout=15) as response:
        raw = response.read()
        headers = {key.lower(): value for key, value in response.headers.items()}
        if headers.get("content-type", "").startswith("application/json"):
            return response.status, headers, json.loads(raw.decode("utf-8"))
        return response.status, headers, raw.decode("utf-8")


def test_html_and_inline_javascript_are_served_without_console_errors(studio_base_url, tmp_path):
    status, headers, html = _request(studio_base_url, "GET", "/")
    assert status == 200
    assert headers["content-type"].startswith("text/html")
    assert "HUMAN 30" in html
    assert "console.error" not in html

    scripts = re.findall(r"<script(?:[^>]*)>(.*?)</script>", html, flags=re.DOTALL)
    assert scripts, "the studio page must contain its browser script"
    script_path = tmp_path / "human30-studio.js"
    script_path.write_text("\n".join(scripts), encoding="utf-8")
    node = shutil.which("node")
    if node is None:
        pytest.fail("Node.js is required for the Web Studio JavaScript syntax smoke test")
    checked = subprocess.run([node, "--check", str(script_path)], capture_output=True, text=True, check=False)
    assert checked.returncode == 0, checked.stderr

    status, _, index_html = _request(studio_base_url, "GET", "/index.html")
    assert status == 200
    assert index_html == html


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_http_rejects_request_targets_that_urlparse_cannot_parse(studio_base_url, method):
    parsed = re.match(r"^http://([^:]+):(\d+)$", studio_base_url)
    assert parsed
    host, port = parsed.group(1), int(parsed.group(2))
    request = (
        f"{method} http://[ HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Content-Length: 0\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")

    with socket.create_connection((host, port), timeout=5) as connection:
        connection.sendall(request)
        chunks = []
        while True:
            chunk = connection.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
        response = b"".join(chunks)

    assert response.startswith(b"HTTP/1.0 400")
    assert b"Invalid request target" in response


def test_all_web_studio_http_routes_round_trip(studio_base_url):
    status, _, meta = _request(studio_base_url, "GET", "/api/meta")
    assert status == 200
    assert meta["name"] == "Human30 Studio"
    assert meta["stages"] and meta["scenarios"] and meta["axes"]

    status, _, cohort = _request(studio_base_url, "GET", "/api/cohorts/1")
    assert status == 200
    assert cohort["count"] == 30

    status, _, character = _request(studio_base_url, "GET", "/api/cohorts/1/character/9")
    assert status == 200
    assert character["id"] == 9
    assert character["character"]["id"] == 9

    generated_seed = 910001
    generated_path = ROOT / "runs" / f"seed_{generated_seed:03d}.json"
    try:
        status, _, generated = _request(
            studio_base_url,
            "POST",
            "/api/cohorts/generate",
            {"seed": generated_seed, "count": 30, "age_mode": "default"},
        )
        assert status == 200
        assert generated["cohort"]["count"] == 30

        status, _, simulation = _request(
            studio_base_url,
            "POST",
            "/api/simulate",
            {"seed": 1, "stage_id": "S01", "scenario_id": "SC01", "runs": 2},
        )
        assert status == 200
        assert simulation["mode"] == "multi"
        assert len(simulation["scene"]["participants"]) == 30

        status, _, interrogation = _request(
            studio_base_url,
            "POST",
            "/api/interrogate",
            {"seed": 1, "char_id": 9, "question": "왜 그렇게 결정했나요?"},
        )
        assert status == 200
        assert interrogation["char_id"] == 9

        status, _, counterfactual = _request(
            studio_base_url,
            "POST",
            "/api/counterfactual",
            {"seed": 1, "char_id": 9, "axis": "memory"},
        )
        assert status == 200
        assert counterfactual["axis"] == "memory"
        assert "evaluation" in counterfactual

        compare_body = {
            "seed": 1,
            "sim_seed": 42,
            "rounds": 2,
            "ticks": 1,
            "baseline_rules": {"fee_rate": 0.08},
            "intervention_rules": {"fee_rate": 0.02},
        }
        for endpoint in ("/api/environment", "/api/environment/compare"):
            status, _, environment = _request(studio_base_url, "POST", endpoint, {**compare_body, "compare": True})
            assert status == 200
            assert environment["mode"] == "compare"
            assert environment["result"]["baseline"]["cohort_size"] == 30
            assert "causal_failure_attribution" in environment

        status, _, environment_single = _request(
            studio_base_url,
            "POST",
            "/api/environment/simulate",
            {"seed": 1, "sim_seed": 42, "rounds": 2, "ticks": 1},
        )
        assert status == 200
        assert environment_single["mode"] == "single"
        assert environment_single["result"]["cohort_size"] == 30

        status, _, prompt = _request(
            studio_base_url,
            "POST",
            "/api/prompt",
            {"seed": 1, "stage_id": "S01", "scenario_id": "SC01", "char_ids": [1, 9]},
        )
        assert status == 200
        assert prompt["character_count"] == 2
        assert prompt["prompt"]
    finally:
        generated_path.unlink(missing_ok=True)


def test_studio_generation_requires_explicit_force_before_replacing_a_seed(monkeypatch):
    calls = []

    def fake_save(_cohort, _out_path=None, *, force=False):
        calls.append(force)
        if not force:
            raise FileExistsError("seed already exists")

    monkeypatch.setattr(studio_module, "save_cohort", fake_save)

    status, response = studio_module.dispatch_api(
        "POST", "/api/cohorts/generate", {"seed": 910003, "count": 30, "force": False}
    )
    assert status == 409
    assert "force=true" in response["error"]

    status, response = studio_module.dispatch_api(
        "POST", "/api/cohorts/generate", {"seed": 910003, "count": 30, "force": True}
    )
    assert status == 200
    assert calls == [False, True]


def test_http_rejects_malformed_and_oversized_content_length(studio_base_url):
    parsed = re.match(r"^http://([^:]+):(\d+)$", studio_base_url)
    assert parsed
    host, port = parsed.group(1), int(parsed.group(2))

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/environment")
    connection.putheader("Content-Length", "invalid")
    connection.endheaders()
    response = connection.getresponse()
    assert response.status == 400
    response.read()
    connection.close()

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/environment")
    connection.putheader("Content-Length", "+1")
    connection.endheaders(b"{}")
    response = connection.getresponse()
    assert response.status == 400
    response.read()
    connection.close()

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/environment")
    connection.putheader("Content-Length", "1048577")
    connection.endheaders()
    response = connection.getresponse()
    assert response.status == 413
    response.read()
    connection.close()

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/environment")
    connection.putheader("Content-Length", "2")
    connection.putheader("Content-Length", "3")
    connection.endheaders(b"{}")
    response = connection.getresponse()
    assert response.status == 400
    response.read()
    connection.close()

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/environment")
    connection.putheader("Transfer-Encoding", "chunked")
    connection.endheaders()
    response = connection.getresponse()
    assert response.status == 400
    response.read()
    connection.close()

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/environment")
    connection.putheader("Transfer-Encoding", "")
    connection.endheaders()
    response = connection.getresponse()
    assert response.status == 400
    response.read()
    connection.close()


def test_http_rejects_truncated_body_without_waiting_for_full_content_length(studio_base_url):
    parsed = re.match(r"^http://([^:]+):(\d+)$", studio_base_url)
    assert parsed
    host, port = parsed.group(1), int(parsed.group(2))

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/environment")
    connection.putheader("Content-Length", "32")
    connection.endheaders(b"{}")
    connection.sock.shutdown(1)
    response = connection.getresponse()

    assert response.status == 400
    assert "shorter" in response.read().decode("utf-8")
    connection.close()


def test_http_times_out_when_body_stalls(studio_base_url, monkeypatch):
    monkeypatch.setattr(studio_module, "REQUEST_BODY_READ_TIMEOUT_SECONDS", 0.05)
    parsed = re.match(r"^http://([^:]+):(\d+)$", studio_base_url)
    assert parsed
    host, port = parsed.group(1), int(parsed.group(2))

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/environment")
    connection.putheader("Content-Length", "32")
    connection.endheaders()
    response = connection.getresponse()

    assert response.status == 408
    assert "timed out" in response.read().decode("utf-8")
    connection.close()


def test_http_reports_body_read_oserror_and_restores_socket_timeout():
    class FailingBody:
        def read(self, _length):
            raise ConnectionResetError("peer reset")

    class FakeConnection:
        def __init__(self):
            self.timeouts = []

        def gettimeout(self):
            return 3.0

        def settimeout(self, value):
            self.timeouts.append(value)

    class FakeHandler:
        path = "/api/environment"
        headers = {"Content-Length": "2"}
        rfile = FailingBody()
        connection = FakeConnection()
        close_connection = False

        def __init__(self):
            self.responses = []

        def _send_json(self, status, data):
            self.responses.append((status, data))

        def _send_json_and_close(self, status, data):
            self.close_connection = True
            self._send_json(status, data)

    handler = FakeHandler()
    StudioRequestHandler.do_POST(handler)

    assert handler.responses == [(400, {"error": "Request body read failed"})]
    assert len(handler.connection.timeouts) == 2
    assert 0 < handler.connection.timeouts[0] <= studio_module.REQUEST_BODY_READ_TIMEOUT_SECONDS
    assert handler.connection.timeouts[1] == 3.0
    assert handler.close_connection is True


def test_http_reports_socket_timeout_setup_failure():
    class Body:
        def read(self, _length):
            return b"{}"

    class FailingConnection:
        def __init__(self):
            self.calls = 0

        def gettimeout(self):
            return 3.0

        def settimeout(self, _value):
            self.calls += 1
            if self.calls == 1:
                raise OSError("peer socket is closed")

    class FakeHandler:
        path = "/api/environment"
        headers = {"Content-Length": "2"}
        rfile = Body()
        connection = FailingConnection()
        close_connection = False

        def __init__(self):
            self.responses = []

        def _send_json(self, status, data):
            self.responses.append((status, data))

        def _send_json_and_close(self, status, data):
            self.close_connection = True
            self._send_json(status, data)

    handler = FakeHandler()
    StudioRequestHandler.do_POST(handler)

    assert handler.responses == [(400, {"error": "Request body read failed"})]
    assert handler.close_connection is True


def test_http_reports_socket_timeout_lookup_failure():
    class Body:
        def read(self, _length):
            return b"{}"

    class FailingConnection:
        def gettimeout(self):
            raise OSError("peer socket is closed")

    class FakeHandler:
        path = "/api/environment"
        headers = {"Content-Length": "2"}
        rfile = Body()
        connection = FailingConnection()
        close_connection = False

        def __init__(self):
            self.responses = []

        def _send_json(self, status, data):
            self.responses.append((status, data))

        def _send_json_and_close(self, status, data):
            self.close_connection = True
            self._send_json(status, data)

    handler = FakeHandler()
    StudioRequestHandler.do_POST(handler)

    assert handler.responses == [(400, {"error": "Request body read failed"})]
    assert handler.close_connection is True


def test_http_rejects_a_body_reader_that_overruns_content_length():
    class OverlongBody:
        def read(self, _length):
            return b"{}x"

    class Connection:
        def gettimeout(self):
            return 3.0

        def settimeout(self, _value):
            return None

    class FakeHandler:
        path = "/api/environment"
        headers = {"Content-Length": "2"}
        rfile = OverlongBody()
        connection = Connection()
        close_connection = False

        def __init__(self):
            self.responses = []

        def _send_json(self, status, data):
            self.responses.append((status, data))

        def _send_json_and_close(self, status, data):
            self.close_connection = True
            self._send_json(status, data)

    handler = FakeHandler()
    StudioRequestHandler.do_POST(handler)

    assert handler.responses == [(400, {"error": "Request body exceeds Content-Length"})]
    assert handler.close_connection is True


def test_http_response_write_disconnect_is_quiet():
    class BrokenWriter:
        def write(self, _payload):
            raise BrokenPipeError("client disconnected")

    handler = object.__new__(StudioRequestHandler)
    handler.wfile = BrokenWriter()
    handler.close_connection = False
    handler.send_response = lambda _status: None
    handler.send_header = lambda _name, _value: None
    handler.end_headers = lambda: None

    StudioRequestHandler._send_json(handler, 400, {"error": "bad request"})

    assert handler.close_connection is True


def test_static_response_write_disconnect_is_quiet():
    class BrokenWriter:
        def write(self, _payload):
            raise OSError("client disconnected")

    handler = object.__new__(StudioRequestHandler)
    handler.path = "/"
    handler.wfile = BrokenWriter()
    handler.close_connection = False
    handler.send_response = lambda _status: None
    handler.send_header = lambda _name, _value: None
    handler.end_headers = lambda: None

    StudioRequestHandler.do_GET(handler)

    assert handler.close_connection is True


def test_http_rejects_nonstandard_json_constants_and_duplicate_keys(studio_base_url):
    parsed = re.match(r"^http://([^:]+):(\d+)$", studio_base_url)
    assert parsed
    host, port = parsed.group(1), int(parsed.group(2))

    for raw_body in (
        b'{"prior_votes":{"9":NaN}}',
        b'{"prior_votes":{"9":Infinity}}',
        b'{"prior_votes":{"9":-Infinity}}',
        b'{"seed":1,"seed":2}',
    ):
        connection = HTTPConnection(host, port, timeout=5)
        connection.putrequest("POST", "/api/simulate")
        connection.putheader("Content-Length", str(len(raw_body)))
        connection.putheader("Content-Type", "application/json")
        connection.endheaders(raw_body)
        response = connection.getresponse()
        assert response.status == 400
        assert "Invalid JSON" in response.read().decode("utf-8")
        connection.close()


def test_http_serializes_lone_surrogates_without_dropping_the_response(studio_base_url):
    parsed = re.match(r"^http://([^:]+):(\d+)$", studio_base_url)
    assert parsed
    host, port = parsed.group(1), int(parsed.group(2))
    raw_body = b'{"custom_stimulus":"\\ud800"}'

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/prompt")
    connection.putheader("Content-Length", str(len(raw_body)))
    connection.putheader("Content-Type", "application/json")
    connection.endheaders(raw_body)
    response = connection.getresponse()
    payload = response.read()
    connection.close()

    assert response.status == 200
    assert b"\\ud800" in payload
    assert json.loads(payload.decode("utf-8"))["prompt"]


def test_http_rejects_deeply_nested_json_without_dropping_the_handler(studio_base_url):
    parsed = re.match(r"^http://([^:]+):(\d+)$", studio_base_url)
    assert parsed
    host, port = parsed.group(1), int(parsed.group(2))
    raw_body = b"[" * 100_000 + b"]" * 100_000

    connection = HTTPConnection(host, port, timeout=5)
    connection.putrequest("POST", "/api/simulate")
    connection.putheader("Content-Length", str(len(raw_body)))
    connection.putheader("Content-Type", "application/json")
    connection.endheaders(raw_body)
    response = connection.getresponse()

    assert response.status == 400
    assert "Invalid JSON" in response.read().decode("utf-8")
    connection.close()


def test_studio_server_accepts_bursty_concurrent_requests():
    server = StudioHTTPServer(("127.0.0.1", 0), StudioRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address

    def request(_):
        connection = HTTPConnection(host, port, timeout=10)
        try:
            connection.request("GET", "/api/meta")
            response = connection.getresponse()
            response.read()
            return response.status
        finally:
            connection.close()

    try:
        with ThreadPoolExecutor(max_workers=32) as pool:
            statuses = list(pool.map(request, range(128)))
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

    assert statuses == [200] * 128
