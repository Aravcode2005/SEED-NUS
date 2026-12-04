"""Tests for the web adapter (ifgo/web.py).

The server runs as a real separate process on a temporary database, and the
tests talk to it over HTTP with only the standard library (no extra packages).
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    port = _free_port()
    env = {**os.environ, "IFGO_DB": str(tmp_path_factory.mktemp("web") / "web.db")}
    proc = subprocess.Popen([sys.executable, "-m", "ifgo.web", "--port", str(port)], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):  # wait up to 10 s for the server to accept connections
        try:
            urllib.request.urlopen(url + "/api/status", timeout=1)
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.terminate()
        pytest.fail("web server did not start")
    yield url
    proc.terminate()
    proc.wait(timeout=10)


def call(base, method, path, body=None, headers=None):
    """Return (status code, parsed JSON) without raising on 4xx."""
    data = None if body is None else json.dumps(body).encode()
    hdrs = {"Content-Type": "application/json"} if method == "POST" else {}
    hdrs.update(headers or {})
    req = urllib.request.Request(base + path, data=data if method == "POST" else None, method=method, headers=hdrs)
    if method == "POST" and data is None:
        req.data = b"{}"
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


@pytest.fixture
def fresh(base):
    assert call(base, "POST", "/api/demo/reset")[0] == 200
    return base


def test_read_routes(fresh):
    for path in ("/api/status", "/api/trips", "/api/plan", "/api/catalog", "/api/ledger", "/api/reconcile", "/api/approvals"):
        code, _ = call(fresh, "GET", path)
        assert code == 200, path
    trips = call(fresh, "GET", "/api/trips")[1]
    assert {t["id"] for t in trips} == {"T-MUM", "T-BLR", "T-PUN"}
    assert all("origin" in t and "destination" in t for t in trips)


def test_viewing_the_plan_does_not_write_the_decision_log(fresh):
    call(fresh, "GET", "/api/plan")
    call(fresh, "GET", "/api/plan")
    assert call(fresh, "GET", "/api/trips/T-MUM")[1]["decision_history"] == []
    call(fresh, "POST", "/api/plan/replan")  # an explicit re-check does log
    assert len(call(fresh, "GET", "/api/trips/T-MUM")[1]["decision_history"]) == 1


def test_booking_needs_approval_and_token_is_single_use(fresh):
    code, auth = call(fresh, "POST", "/api/requests/booking", {"trip_id": "T-MUM"})
    assert code == 200
    assert call(fresh, "GET", "/api/status")[1]["budget"]["net_spent"] == 0  # nothing charged yet
    token = auth["authorization_token"]
    code, res = call(fresh, "POST", f"/api/approvals/{token}/approve")
    assert code == 200 and res["result"] == "SUCCESS" and res["reconciliation"]["balanced"]
    assert call(fresh, "POST", f"/api/approvals/{token}/approve")[0] == 400


def test_decline_charges_nothing(fresh):
    token = call(fresh, "POST", "/api/requests/booking", {"trip_id": "T-MUM"})[1]["authorization_token"]
    assert call(fresh, "POST", f"/api/approvals/{token}/reject")[0] == 200
    assert call(fresh, "GET", "/api/status")[1]["budget"]["net_spent"] == 0
    assert call(fresh, "GET", "/api/approvals")[1] == []


def test_event_news_replans(fresh):
    code, plan = call(fresh, "POST", "/api/events/hackathon_selection", {"status": "confirmed"})
    assert code == 200
    assert {"trip_id": "T-BLR", "from": "waiting", "to": "eligible"} in plan["status_changes"]


def test_errors_come_back_as_400_with_a_message(fresh):
    code, body = call(fresh, "POST", "/api/requests/booking", {"trip_id": "NOPE"})
    assert code == 400 and "NOPE" in body["error"]
    code, body = call(fresh, "POST", "/api/requests/booking", {})
    assert code == 400 and "trip_id" in body["error"]
    code, body = call(fresh, "POST", "/api/trips", {"title": "x", "origin": "a", "destination": "b", "start_date": "bad",
                                                    "end_date": "bad", "budget_cap": 1, "priority": 3})
    assert code == 400 and "Invalid input" in body["error"]


def test_post_must_be_json(fresh):
    req = urllib.request.Request(fresh + "/api/demo/reset", data=b"{}", method="POST", headers={"Content-Type": "text/plain"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=10)
    assert e.value.code == 415


def test_foreign_host_is_rejected(fresh):
    code, _ = call(fresh, "GET", "/api/status", headers={"Host": "evil.example"})
    assert code == 403
