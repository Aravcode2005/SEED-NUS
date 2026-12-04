import pytest

from ifgo import engine as e
from ifgo.db import connect
from ifgo.seed import seed


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    seed(c)
    return c


def verdicts(plan):
    return {t["trip_id"]: t["verdict"] for t in plan["trips"]}


def book(conn, trip_id, **kw):
    res = e.approve_action(conn, e.request_booking(conn, trip_id, **kw)["authorization_token"])
    assert res["result"] == "SUCCESS", res
    return res


def test_initial_plan(conn):
    v = verdicts(e.evaluate_portfolio(conn))
    assert v == {"T-MUM": "BOOK_NOW", "T-PUN": "WAIT", "T-BLR": "WAIT"}


def test_request_does_not_charge_until_approved(conn):
    auth = e.request_booking(conn, "T-MUM")
    assert e.net_spent(conn) == 0
    assert e.list_pending(conn)[0]["token"] == auth["authorization_token"]
    e.reject_action(conn, auth["authorization_token"])
    with pytest.raises(e.IfGoError):
        e.approve_action(conn, auth["authorization_token"])
    assert e.net_spent(conn) == 0


def test_token_single_use(conn):
    auth = e.request_booking(conn, "T-MUM")
    e.approve_action(conn, auth["authorization_token"])
    with pytest.raises(e.IfGoError):
        e.approve_action(conn, auth["authorization_token"])


def test_event_confirmation_makes_trip_eligible(conn):
    r = e.set_event_status(conn, "hackathon_selection", "confirmed")
    assert {"trip_id": "T-BLR", "from": "waiting", "to": "eligible"} in r["status_changes"]
    blr = next(t for t in r["trips"] if t["trip_id"] == "T-BLR")
    assert blr["verdict"] == "BOOK_NOW"
    # stronger overlapping trip still pending -> refundable package chosen
    assert blr["recommended_package"]["fully_refundable"]


def test_rejection_drops_trip(conn):
    r = e.set_event_status(conn, "paper_acceptance", "rejected")
    assert e.get_trip(conn, "T-PUN")["status"] == "dropped"
    assert verdicts(r)["T-PUN"] == "CLOSED"


def test_overlap_reconsidered_and_cancel_reconciles(conn):
    book(conn, "T-MUM")
    e.set_event_status(conn, "hackathon_selection", "confirmed")
    book(conn, "T-BLR")
    plan = e.set_event_status(conn, "paper_acceptance", "confirmed")
    v = verdicts(plan)
    assert v["T-BLR"] == "CANCEL_RECOMMENDED" and v["T-PUN"] == "BOOK_NOW"
    res = e.approve_action(conn, e.request_cancellation(conn, trip_id="T-BLR")["authorization_token"])
    assert res["result"] == "SUCCESS"
    assert e.get_trip(conn, "T-BLR")["status"] == "cancelled"
    book(conn, "T-PUN")
    rec = e.reconcile(conn)
    assert rec["balanced"]
    assert rec["ledger_net"] == rec["active_bookings_value"] + rec["fees_lost"]


def test_booked_trip_with_rejected_condition_recommends_cancel(conn):
    book(conn, "T-BLR", package="flexible")  # hold before decision
    v = verdicts(e.set_event_status(conn, "hackathon_selection", "rejected"))
    assert v["T-BLR"] == "CANCEL_RECOMMENDED"


def test_modification(conn):
    book(conn, "T-MUM")
    bk = next(b for b in e.explain(conn, "T-MUM")["bookings"] if b["inventory_id"] == "TR-MD-202")
    auth = e.request_modification(conn, bk["id"], "FL-MD-103")
    assert auth["amount"] == pytest.approx(5100 - (2900 - 290))
    res = e.approve_action(conn, auth["authorization_token"])
    assert res["result"] == "SUCCESS" and res["reconciliation"]["balanced"]
    with pytest.raises(e.IfGoError):
        e.request_modification(conn, bk["id"], "FL-MD-103")  # old booking no longer confirmed


def test_over_budget(conn):
    e.set_total_budget(conn, 5000)
    assert verdicts(e.evaluate_portfolio(conn))["T-MUM"] == "OVER_BUDGET"


def test_create_trip_with_new_condition(conn):
    t = e.create_trip(conn, "Offsite", "Delhi", "Mumbai", "2026-12-10", "2026-12-12", 12000, 2,
                      condition_event="manager_approval", condition_description="Manager approves offsite",
                      likelihood=0.9)
    assert t["status"] == "waiting"
    assert e.get_event(conn, "manager_approval")["likelihood"] == 0.9
    # overlaps the confirmed, higher-priority interview
    assert verdicts(e.evaluate_portfolio(conn))[t["id"]] == "SKIP_CONFLICT"


def test_sold_out_rolls_back(conn):
    auth = e.request_booking(conn, "T-MUM")
    conn.execute("UPDATE inventory SET seats=0 WHERE id='HT-MUM-301'")
    with pytest.raises(e.IfGoError):
        e.approve_action(conn, auth["authorization_token"])
    assert e.net_spent(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0


def test_second_approval_cannot_double_book(conn):
    first = e.request_booking(conn, "T-MUM")["authorization_token"]
    second = e.request_booking(conn, "T-MUM")["authorization_token"]
    e.approve_action(conn, first)
    before = e.reconcile(conn)["net_spent"]
    with pytest.raises(e.IfGoError, match="already booked"):
        e.approve_action(conn, second)
    assert e.reconcile(conn)["net_spent"] == before
    n = conn.execute("SELECT COUNT(*) FROM bookings WHERE trip_id='T-MUM' AND status='confirmed'").fetchone()[0]
    assert n == 3


def test_losing_token_is_marked_rejected(conn):
    first = e.request_booking(conn, "T-MUM")["authorization_token"]
    second = e.request_booking(conn, "T-MUM")["authorization_token"]
    e.approve_action(conn, first)
    with pytest.raises(e.IfGoError, match="already booked"):
        e.approve_action(conn, second)
    pending = [a["token"] for a in e.list_pending(conn)]
    assert second not in pending
    status = conn.execute("SELECT status FROM authorizations WHERE token=?", (second,)).fetchone()[0]
    assert status == "rejected"


def test_approved_token_stays_approved_when_reused(conn):
    token = e.request_booking(conn, "T-MUM")["authorization_token"]
    e.approve_action(conn, token)
    with pytest.raises(e.IfGoError, match="No pending"):
        e.approve_action(conn, token)
    status = conn.execute("SELECT status FROM authorizations WHERE token=?", (token,)).fetchone()[0]
    assert status == "approved"