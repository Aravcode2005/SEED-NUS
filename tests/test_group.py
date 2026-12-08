"""Group travel: travellers with their own preferences, cost splitting and email confirmations."""
import json
import smtplib

import pytest

from ifgo import engine as e
from ifgo import group as g
from ifgo.db import connect
from ifgo.seed import seed

from test_mcp_layer import payload, run_mcp


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.delenv("IFGO_SMTP_HOST", raising=False)
    c = connect(tmp_path / "g.db")
    seed(c, scenario="empty")
    return c


@pytest.fixture
def trip(conn):
    t = e.create_trip(conn, "Goa with friends", "Mumbai", "Goa", "2026-12-20", "2026-12-23", 60000, 3)
    return t["id"]


def _book_package(conn, tid):
    q = e.request_booking(conn, tid)
    assert e.approve_action(conn, q["authorization_token"])["result"] == "SUCCESS"


# ------------------------------------------------------------------ group preferences
def test_group_preferences_merge(conn, trip):
    e.set_preferences(conn, trip, departure_time="morning")  # the organiser's choice becomes the base
    g.add_traveller(conn, trip, "Asha", email="asha@example.com", refundable_only=True, interests=["beach", "food"])
    g.add_traveller(conn, trip, "Ben", departure_time="evening", transport="flight", interests=["beach", "nightlife"],
                    max_hotel_per_night=4000)
    r = g.add_traveller(conn, trip, "Chitra", departure_time="evening", min_hotel_rating=4, max_hotel_per_night=3000)
    p = r["group_preferences"]
    assert p["refundable_only"] is True                      # anyone needs refundable
    assert p["transport"] == "flight"                        # nobody disagrees
    assert p["departure_time"] == "evening"                  # 2 of 3 votes
    assert p["min_hotel_rating"] == 4                        # strictest minimum
    assert p["max_hotel_per_night"] == 3000                  # lowest cap
    assert p["interests"][0] == "beach"                      # shared interest first
    assert set(p["interests"]) == {"beach", "food", "nightlife"}
    assert len(r["how_merged"]) >= 4 and all(isinstance(s, str) for s in r["how_merged"])
    # compare_options reads the merged preferences: only rated 4+ stays survive
    stays = e.compare_options(conn, trip, "stay")["options"]
    assert stays and all((o.get("rating") or 0) >= 4 for o in stays)


def test_conflicting_transport_and_tied_times_are_not_forced(conn, trip):
    g.add_traveller(conn, trip, "Asha", transport="flight", departure_time="morning")
    r = g.add_traveller(conn, trip, "Ben", transport="train", departure_time="evening")
    assert "transport" not in r["group_preferences"]
    assert "departure_time" not in r["group_preferences"]
    assert any("both kept" in n for n in r["how_merged"])
    assert any("split between" in n for n in r["how_merged"])


def test_update_remove_and_set_preferences_on_a_group(conn, trip):
    g.add_traveller(conn, trip, "Asha", departure_time="morning")
    g.add_traveller(conn, trip, "Ben", departure_time="evening")
    r = g.add_traveller(conn, trip, "asha", email="a@example.com", share=2)  # same person, case-insensitive
    assert [t["name"] for t in r["travellers"]] == ["Asha", "Ben"]
    assert r["travellers"][0]["email"] == "a@example.com" and r["travellers"][0]["share"] == 2
    assert r["travellers"][0]["preferences"]["departure_time"] == "morning"  # kept
    # a trip-wide choice breaks the tie
    e.set_preferences(conn, trip, departure_time="evening")
    assert e.trip_preferences(e.get_trip(conn, trip))["departure_time"] == "evening"
    r = g.remove_traveller(conn, trip, "Ben")
    assert [t["name"] for t in r["travellers"]] == ["Asha"]
    r = g.remove_traveller(conn, trip, "Asha")
    prefs = e.trip_preferences(e.get_trip(conn, trip))
    assert "travellers" not in prefs and "group_base" not in prefs
    assert prefs["departure_time"] == "evening"  # the trip-wide choice stays


def test_bad_traveller_input_is_a_plain_error_and_changes_nothing(conn, trip):
    before = e.get_trip(conn, trip)["preferences"]
    for bad in [dict(name=" "), dict(name="Asha", email="nope"), dict(name="Asha", share=0),
                dict(name="Asha", departure_time="midnight"), dict(name="Asha", min_hotel_rating=9),
                dict(name="x" * 41)]:
        with pytest.raises(e.IfGoError):
            g.add_traveller(conn, trip, **bad)
    assert e.get_trip(conn, trip)["preferences"] == before
    with pytest.raises(e.IfGoError, match="No traveller"):
        g.remove_traveller(conn, trip, "Zed")


# ------------------------------------------------------------------ split
def test_split_paise_always_adds_up():
    for total, w in [(100.0, [1, 1, 1]), (17160.0, [1, 2, 1]), (0.01, [1, 1]), (99999.99, [3, 7, 1, 1]),
                     (1.0, [1] * 12)]:
        parts = g._split_paise(total, w)
        assert round(sum(parts) * 100) == round(total * 100)
        assert all(p >= 0 for p in parts)
    assert g._split_paise(100.0, [1, 1, 1]) == [33.34, 33.33, 33.33]


def test_split_costs_uses_the_ledger_including_fees(conn, trip):
    for n in ("Asha", "Ben", "Chitra"):
        g.add_traveller(conn, trip, n)
    assert g.split_costs(conn, trip)["headline"].startswith("Nothing to split")
    _book_package(conn, trip)
    s = g.split_costs(conn, trip)
    assert s["method"] == "even" and s["adds_up"]
    assert round(sum(p["amount"] for p in s["people"]), 2) == s["net_spent"] == e._trip_net(conn, trip)
    # cancel one booking: refund and fee flow into the split
    bk = e.trip_summary(conn, trip)["itinerary"][0]["items"][0]["booking_id"]
    q = e.cancel_booking(conn, bk)
    assert e.approve_action(conn, q["authorization_token"])["result"] == "SUCCESS"
    s2 = g.split_costs(conn, trip)
    assert s2["net_spent"] == e._trip_net(conn, trip) < s["net_spent"] and s2["adds_up"]
    assert "fees" in s2["equation"]


def test_weighted_and_named_splits(conn, trip):
    g.add_traveller(conn, trip, "Asha")
    g.add_traveller(conn, trip, "Ben", share=2)
    _book_package(conn, trip)
    net = e._trip_net(conn, trip)
    s = g.split_costs(conn, trip)
    amt = {p["name"]: p["amount"] for p in s["people"]}
    assert s["method"] == "weighted" and abs(amt["Ben"] - 2 * amt["Asha"]) <= 0.01
    s = g.split_costs(conn, trip, shares={"ben": 1})  # override the stored share
    assert s["method"] == "even"
    s = g.split_costs(conn, trip, travellers_=["Asha", "Ben", "Dev", "Esha"])  # names not on the trip are fine
    assert len(s["people"]) == 4 and round(sum(p["amount"] for p in s["people"]), 2) == net
    for bad in [dict(shares={"Zed": 1}), dict(travellers_=["Asha", "asha"]), dict(shares={"Asha": -1}),
                dict(shares=["Asha"])]:
        with pytest.raises(e.IfGoError):
            g.split_costs(conn, trip, **bad)


def test_split_needs_people(conn, trip):
    with pytest.raises(e.IfGoError, match="Nobody to split"):
        g.split_costs(conn, trip)


def test_summary_shows_group_only_for_group_trips(conn, trip):
    assert e.trip_summary(conn, trip)["group"] is None
    g.add_traveller(conn, trip, "Asha")
    g.add_traveller(conn, trip, "Ben")
    _book_package(conn, trip)
    grp = e.trip_summary(conn, trip)["group"]
    assert [t["name"] for t in grp["travellers"]] == ["Asha", "Ben"] and grp["split"]["adds_up"]


# ------------------------------------------------------------------ email
def test_email_is_simulated_without_a_mail_server_and_recorded(conn, trip):
    g.add_traveller(conn, trip, "Asha", email="asha@example.com")
    g.add_traveller(conn, trip, "Ben", email="BEN@example.com")
    g.add_traveller(conn, trip, "Chitra")  # no email: skipped
    _book_package(conn, trip)
    m = g.email_confirmation(conn, trip)
    assert m["status"] == "simulated" and "error" not in m
    assert m["recipients"] == ["asha@example.com", "ben@example.com"]
    body = conn.execute("SELECT body FROM outbox WHERE id=?", (m["email_id"],)).fetchone()[0]
    for must in ("ITINERARY", "MONEY", "WHO PAYS WHAT", "BK-0001", "no real tickets"):
        assert must in body
    assert g.list_emails(conn, trip)[0]["id"] == m["email_id"]


def test_email_recipients_validated(conn, trip):
    with pytest.raises(e.IfGoError, match="No email addresses"):
        g.email_confirmation(conn, trip)
    with pytest.raises(e.IfGoError, match="not a valid email"):
        g.email_confirmation(conn, trip, ["asha@example.com", "nope"])
    with pytest.raises(e.IfGoError, match="At most"):
        g.email_confirmation(conn, trip, [f"p{i}@example.com" for i in range(13)])
    assert g.list_emails(conn) == []
    m = g.email_confirmation(conn, trip, "a@example.com, b@example.com")  # spoken as one string
    assert m["recipients"] == ["a@example.com", "b@example.com"]


class _FakeSMTP:
    sent: list = []
    fail = False

    def __init__(self, host, port, timeout):
        if _FakeSMTP.fail:
            raise OSError("connection refused")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        pass

    def send_message(self, msg):
        _FakeSMTP.sent.append(msg)


def test_email_over_smtp_and_failure(conn, trip, monkeypatch):
    monkeypatch.setenv("IFGO_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("IFGO_SMTP_USER", "ifgo@example.com")
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    _FakeSMTP.sent, _FakeSMTP.fail = [], False
    m = g.email_confirmation(conn, trip, ["asha@example.com"])
    assert m["status"] == "sent" and len(_FakeSMTP.sent) == 1
    assert _FakeSMTP.sent[0]["To"] == "asha@example.com" and _FakeSMTP.sent[0]["From"] == "ifgo@example.com"
    _FakeSMTP.fail = True
    m = g.email_confirmation(conn, trip, ["asha@example.com"])
    assert m["status"] == "failed" and "error" in m
    assert [x["status"] for x in g.list_emails(conn, trip)] == ["failed", "sent"]


def test_reset_clears_the_outbox(conn, trip):
    g.email_confirmation(conn, trip, ["a@example.com"])
    seed(conn, force=True, scenario="empty")
    assert g.list_emails(conn) == []


# ------------------------------------------------------------------ over MCP
def test_group_tools_over_mcp(tmp_path):
    async def script(c):
        names = {t.name for t in (await c.list_tools()).tools}
        t = payload(await c.call_tool("create_trip", {"title": "Goa", "origin": "Mumbai", "destination": "Goa",
                                                       "start_date": "2026-12-20", "end_date": "2026-12-23",
                                                       "budget_cap": 60000, "priority": 3}))
        tid = t["id"]
        a = payload(await c.call_tool("add_traveller", {"trip_id": tid, "name": "Asha", "email": "asha@example.com",
                                                         "interests": ["beach"]}))
        b = payload(await c.call_tool("add_traveller", {"trip_id": tid, "name": "Ben", "share": 2}))
        s = payload(await c.call_tool("split_costs", {"trip_id": tid}))
        m = payload(await c.call_tool("email_confirmation", {"trip_id": tid}))
        lst = payload(await c.call_tool("list_emails", {"trip_id": tid}))
        bad = [payload(await c.call_tool(n, a)) for n, a in [
            ("add_traveller", {"trip_id": "T-NOPE", "name": "X"}), ("split_costs", {"trip_id": tid, "shares": {"Zed": 1}}),
            ("email_confirmation", {"trip_id": tid, "to": ["nope"]}), ("remove_traveller", {"trip_id": tid, "name": "Zed"})]]
        r = payload(await c.call_tool("remove_traveller", {"trip_id": tid, "name": "Ben"}))
        return names, a, b, s, m, lst, bad, r
    names, a, b, s, m, lst, bad, r = run_mcp(tmp_path, script)
    assert {"add_traveller", "remove_traveller", "split_costs", "email_confirmation", "list_emails"} <= names
    assert a["group_preferences"]["interests"] == ["beach"] and len(b["travellers"]) == 2
    assert s["headline"].startswith("Nothing to split")
    assert m["status"] == "simulated" and lst[0]["id"] == m["email_id"]
    for x in bad:
        assert isinstance(x, dict) and "error" in x and "Traceback" not in x["error"], x
    assert [t["name"] for t in r["travellers"]] == ["Asha"]
