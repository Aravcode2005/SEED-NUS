"""Regression tests for the bugs found in the independent code review (v0.3.1).

Each test reproduces one reported failure and pins the fixed behaviour.
"""
import json
import threading

import pytest

from ifgo import db, engine as e, market, seed

S, E = "2026-12-20", "2026-12-23"


@pytest.fixture
def c(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    seed.seed(conn, force=True, scenario="empty")
    yield conn
    conn.close()


def trip(c, **kw):
    return e.create_trip(c, "Goa", "Mumbai", "Goa", S, E, 40000, 3, **kw)["id"]


def approve(c, req):
    return e.approve_action(c, req["authorization_token"])


def book(c, t, *ids):
    r = approve(c, e.book_item(c, t, list(ids)))
    assert r["result"] == "SUCCESS"
    return [b["id"] for b in r["bookings"]]


def fl(c, o="Mumbai", d="Goa", day=S, k=0):
    return e.search_flights(c, o, d, day)[k]["id"]


def balanced(c):
    assert e.reconcile(c)["balanced"]


# ------------------------------------------------------------- stale quotes
def test_whole_trip_cancel_refused_if_bookings_changed_after_quote(c):
    t = trip(c)
    book(c, t, fl(c))
    cancel = e.cancel_booking(c, trip_id=t)
    book(c, t, e.search_activities(c, "Goa", "2026-12-21")[0]["id"])
    spent = e.net_spent(c)
    with pytest.raises(e.IfGoError, match="changed after this cancellation was quoted"):
        approve(c, cancel)
    assert e.net_spent(c) == spent and e.get_trip(c, t)["status"] == "booked"
    assert len(e._confirmed_items(c, t)) == 2
    balanced(c)


def test_booking_quote_goes_stale_when_trip_dates_change(c):
    t = trip(c)
    req = e.book_item(c, t, [fl(c)])
    e.update_trip(c, t, start_date="2026-12-22")
    with pytest.raises(e.IfGoError, match="out of date"):
        approve(c, req)
    assert e.net_spent(c) == 0


def test_budget_only_update_keeps_quotes_valid(c):
    t = trip(c)
    req = e.book_item(c, t, [fl(c)])
    e.update_trip(c, t, budget_cap=45000)
    assert approve(c, req)["result"] == "SUCCESS"


def test_modify_quote_goes_stale_when_trip_changes(c):
    t = trip(c)
    (b,) = book(c, t, fl(c))
    req = e.change_booking(c, b, fl(c, k=1))
    e.update_trip(c, t, end_date="2026-12-24")
    with pytest.raises(e.IfGoError, match="out of date"):
        approve(c, req)


# --------------------------------------------------------- rejected events
def test_rejected_condition_blocks_new_charges_but_not_cancellation(c):
    t = trip(c, condition_event="selection")
    (b,) = book(c, t, fl(c))
    req = e.book_item(c, t, [e.search_activities(c, "Goa", "2026-12-21")[0]["id"]])
    e.set_event_status(c, "selection", "rejected")
    spent = e.net_spent(c)
    with pytest.raises(e.IfGoError, match="rejected"):
        approve(c, req)
    with pytest.raises(e.IfGoError, match="rejected"):
        e.book_item(c, t, [fl(c, k=1)])
    with pytest.raises(e.IfGoError, match="rejected"):
        e.change_booking(c, b, fl(c, k=1))
    assert e.net_spent(c) == spent
    assert approve(c, e.cancel_booking(c, booking_id=b))["result"] == "SUCCESS"
    balanced(c)


def test_trip_created_against_rejected_event_is_dropped(c):
    e.create_event(c, "visa", "Visa approved")
    e.set_event_status(c, "visa", "rejected")
    t = trip(c, condition_event="visa")
    assert e.get_trip(c, t)["status"] == "dropped"
    with pytest.raises(e.IfGoError):
        e.book_item(c, t, [fl(c)])


# ------------------------------------------------------------ stable slots
@pytest.mark.parametrize("change", [{"destination": "Kochi"}, {"destination": "Pune"},
                                    {"origin": "Goa", "destination": "Mumbai"}])
def test_suggested_replacements_apply_after_city_change(c, change):
    t = trip(c)
    out, ret = book(c, t, fl(c), fl(c, "Goa", "Mumbai", E))
    u = e.update_trip(c, t, **change)
    slots = {a["booking_id"]: a["slot"] for a in u["affected_bookings"]}
    assert slots == {out: "outbound", ret: "return"}
    for a in u["affected_bookings"]:  # the first suggestion must work, in the order given
        assert approve(c, e.change_booking(c, a["booking_id"], a["replacements"][0]))["result"] == "SUCCESS"
    assert e.trip_summary(c, t)["missing"] == ["No stay booked yet"]
    balanced(c)


def test_slot_labels_survive_a_later_budget_update(c):
    t = trip(c)
    book(c, t, fl(c), fl(c, "Goa", "Mumbai", E))
    e.update_trip(c, t, destination="Pune")
    u = e.update_trip(c, t, budget_cap=41000)
    assert sorted(a["slot"] for a in u["affected_bookings"]) == ["outbound", "return"]


# ------------------------------------------------------------- date rules
def test_moving_start_forward_flags_outbound_from_old_day(c):
    t = trip(c)
    book(c, t, fl(c))
    u = e.update_trip(c, t, start_date="2026-12-21")
    assert [a["slot"] for a in u["affected_bookings"]] == ["outbound"]
    reps = u["affected_bookings"][0]["replacements"]
    assert reps and all("20261221" in r for r in reps)


def test_overnight_train_from_previous_day_still_fits(tmp_path):
    conn = db.connect(tmp_path / "demo.db")
    seed.seed(conn, force=True, scenario="student_demo")
    assert e._fits(e.get_trip(conn, "T-MUM"), "outbound", e._inv(conn, "TR-DM-201")) is None


# -------------------------------------------------------- money and quotes
def test_cancellation_quote_matches_execution_to_the_paisa(c):
    t = trip(c)
    item = fl(c)
    # 15% of 3,510 = 526.50: the quote used to say "refund 2984, fee 526"
    c.execute("UPDATE inventory SET price=3510, cancel_fee_pct=15, refundable=1 WHERE id=?", (item,))
    (b,) = book(c, t, item)
    req = e.cancel_booking(c, booking_id=b)
    assert "₹2,983.50" in req["summary"] and "₹526.50" in req["summary"]
    assert req["amount"] == -2983.5
    r = approve(c, req)
    assert r["bookings"][0]["refund"] == 2983.5 and r["bookings"][0]["fee"] == 526.5
    balanced(c)


def test_conflicting_trip_and_booking_ids_rejected(c):
    t1, t2 = trip(c), trip(c)
    (b,) = book(c, t2, fl(c))
    with pytest.raises(e.IfGoError, match="belongs to trip"):
        e.cancel_booking(c, booking_id=b, trip_id=t1)
    assert e.cancel_booking(c, booking_id=b, trip_id=t2)["amount"] < 0


def test_compare_overspend_counts_money_already_over(c):
    t = e.create_trip(c, "Goa", "Mumbai", "Goa", S, E, 1000, 3)["id"]
    book(c, t, fl(c))
    over = e._trip_net(c, t) - 1000
    o = e.compare_options(c, t, "stay")["options"][0]
    assert f"pushes the trip {e._inr(o['price'] + over)} over budget" in o["reasons"]


@pytest.mark.parametrize("bad", [1e308, float("inf"), float("nan"), -5, 0, "abc", None, 2e9])
def test_bad_budgets_rejected_without_side_effects(c, bad):
    with pytest.raises(e.IfGoError):
        e.create_trip(c, "x", "Mumbai", "Goa", S, E, bad, 3)
    with pytest.raises(e.IfGoError):
        e.set_total_budget(c, bad)
    assert c.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 0
    assert e.total_budget(c) == 0


def test_out_of_range_dates_leave_nothing_behind(c):
    with pytest.raises(e.IfGoError, match="supported range"):
        e.create_trip(c, "x", "Mumbai", "Goa", "9999-12-30", "9999-12-31", 40000, 3)
    assert c.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 0 and e.total_budget(c) == 0


def test_failed_create_rolls_back_trip_and_budget(c, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("market down")
    monkeypatch.setattr(market, "ensure_trip", boom)
    with pytest.raises(RuntimeError):
        trip(c, condition_event="brand_new_event")
    assert c.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 0
    assert e.get_event(c, "brand_new_event") is None and e.total_budget(c) == 0
    assert not c.in_transaction


def test_concurrent_budget_updates_do_not_lose_money(tmp_path):
    path = tmp_path / "race.db"
    c0 = db.connect(path)
    seed.seed(c0, force=True, scenario="empty")
    t = trip(c0)
    gate, errors = threading.Barrier(2), []

    def run(cap):
        cc = db.connect(path)
        gate.wait()
        try:
            e.update_trip(cc, t, budget_cap=cap)
        except Exception as ex:  # pragma: no cover - reported below
            errors.append(ex)
        cc.close()

    ths = [threading.Thread(target=run, args=(cap,)) for cap in (45000, 50000)]
    [th.start() for th in ths]
    [th.join() for th in ths]
    assert not errors
    assert e.total_budget(c0) == e.get_trip(c0, t)["budget_cap"]


def test_failed_verification_rolls_back(c, monkeypatch):
    t = trip(c)
    req = e.book_item(c, t, [fl(c)])
    monkeypatch.setattr(e, "_verify", lambda *a, **k: {"verified": False, "problems": ["forced"],
                                                       "bookings": [], "reconciliation": {}})
    r = approve(c, req)
    assert r["result"] == "FAILED_VERIFICATION"
    assert e.net_spent(c) == 0 and not e._confirmed_items(c, t) and not c.in_transaction


# ------------------------------------------------------------ the market
def test_unknown_cities_sharing_letters_both_get_inventory(c):
    for city in ("San Antonio", "Santa Fe", "大阪", "京都"):
        assert len(e.search_flights(c, "Mumbai", city, S)) >= 4, city
        assert len(e.search_stays(c, city, S, E)) == 5, city
        assert len(e.search_activities(c, city, S)) == 6, city


def test_known_city_ids_unchanged():
    assert market.city_info("Goa")["code"] == "GOI"


@pytest.mark.parametrize("city", ["Xyzville", "Coimbatore", "Doha", "Goa", "Zurich", "Srinagar"])
def test_six_activities_per_city_and_date(c, city):
    assert len(e.search_activities(c, city, S)) == 6


def test_long_trip_has_activities_every_day(c):
    t = trip(c)
    e.update_trip(c, t, end_date="2027-01-10")
    last = c.execute("SELECT MAX(depart_date) FROM inventory WHERE kind='activity'").fetchone()[0]
    assert last == "2027-01-10"


# ---------------------------------------------------- itinerary feasibility
def test_activity_after_return_departure_not_recommended_and_flagged(c):
    t = trip(c)
    early = next(f for f in e.search_flights(c, "Goa", "Mumbai", E) if f["departure_time"] < "09:00")
    book(c, t, early["id"])
    opts = e.compare_options(c, t, "activities", top=20)["options"]
    dep = e._at(E, early["departure_time"])
    for o in opts:
        assert e._at(o["date"], o["start_time"]) + (o["duration_min"] or 0) <= dep - e.DEPARTURE_BUFFER_MIN \
            or o["date"] < E
    clash = next(a for a in e.search_activities(c, "Goa", E))
    req = e.book_item(c, t, [clash["id"]])
    assert "too close to the return" in req["summary"]


def test_summary_lists_every_day(c):
    t = trip(c)
    book(c, t, fl(c), fl(c, "Goa", "Mumbai", E))
    days = [d["date"] for d in e.trip_summary(c, t)["itinerary"]]
    assert days == ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23"]


def test_old_database_gains_slot_column(tmp_path):
    p = tmp_path / "old.db"
    conn = db.connect(p)
    conn.execute("ALTER TABLE bookings DROP COLUMN slot")
    conn.close()
    conn = db.connect(p)
    assert "slot" in db._columns(conn, "bookings")
    db.migrate(conn)  # idempotent
    json.dumps(e.status(conn))


# ------------------------------------------------- round 2 (verification review)
def test_legacy_bookings_without_slot_are_backfilled(tmp_path):
    p = tmp_path / "legacy.db"
    c = db.connect(p)
    seed.seed(c, force=True, scenario="empty")
    t = trip(c)
    out, ret = book(c, t, fl(c), fl(c, "Goa", "Mumbai", E))
    c.execute("UPDATE bookings SET slot=NULL")  # as written by the previous version
    c.close()
    c = db.connect(p)
    assert dict(c.execute("SELECT id, slot FROM bookings").fetchall()) == {out: "outbound", ret: "return"}
    u = e.update_trip(c, t, destination="Pune")
    for a in u["affected_bookings"]:
        assert approve(c, e.change_booking(c, a["booking_id"], a["replacements"][0]))["result"] == "SUCCESS"
    later = e.update_trip(c, t, budget_cap=41000)
    assert later["affected_bookings"] == []
    balanced(c)


def test_quote_without_fingerprint_is_stale(c):
    t = trip(c)
    req = e.book_item(c, t, [fl(c)])
    row = c.execute("SELECT payload FROM authorizations WHERE token=?", (req["authorization_token"],)).fetchone()
    p = json.loads(row[0])
    p.pop("trip_fp")
    c.execute("UPDATE authorizations SET payload=? WHERE token=?", (json.dumps(p), req["authorization_token"]))
    with pytest.raises(e.IfGoError, match="out of date"):
        approve(c, req)


def test_fingerprint_is_unambiguous(c):
    t = e.create_trip(c, "x", "Alpha|Beta", "Gamma", S, E, 40000, 3)["id"]
    req = e.book_item(c, t, [e.search_flights(c, "Alpha|Beta", "Gamma", S)[0]["id"]])
    e.update_trip(c, t, origin="Alpha", destination="Beta|Gamma")
    with pytest.raises(e.IfGoError, match="out of date"):
        approve(c, req)


def test_clash_within_one_quote_is_announced(c):
    t = trip(c)
    ret = next(f for f in e.search_flights(c, "Goa", "Mumbai", E) if f["departure_time"] < "08:00")["id"]
    act = next(a for a in e.search_activities(c, "Goa", E) if a["start_time"] >= "09:00")["id"]
    req = e.book_item(c, t, [ret, act])
    assert "too close to the return" in req["summary"]
    assert approve(c, req)["result"] == "SUCCESS"  # the traveller heard the caution and said yes


def test_clash_appearing_after_quote_needs_fresh_quote(c):
    t = trip(c)
    act = next(a for a in e.search_activities(c, "Goa", E) if a["start_time"] >= "09:00")["id"]
    req = e.book_item(c, t, [act])
    assert "NOTE" not in req["summary"]
    book(c, t, next(f for f in e.search_flights(c, "Goa", "Mumbai", E) if f["departure_time"] < "08:00")["id"])
    with pytest.raises(e.IfGoError, match="itinerary changed"):
        approve(c, req)
    assert "too close" in e.book_item(c, t, [act])["summary"]


def test_obsolete_return_does_not_hide_activities(c):
    t = trip(c)
    book(c, t, next(f for f in e.search_flights(c, "Goa", "Mumbai", E) if f["departure_time"] < "08:00")["id"])
    e.update_trip(c, t, start_date="2026-12-24", end_date="2026-12-27")
    assert len(e.compare_options(c, t, "activities", top=20)["options"]) >= 6


def test_year_end_stay_still_summarises(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", "2099-12-31", "2099-12-31", 40000, 3)["id"]
    stay = e.compare_options(c, t, "stay")["options"][0]["id"]
    book(c, t, stay)
    assert e.trip_summary(c, t)["money"]["equation_holds"]


def test_outbound_must_land_before_the_trip_ends(c):
    t = e.create_trip(c, "x", "Mumbai", "Tokyo", S, S, 400000, 3)["id"]
    for o in e.compare_options(c, t, "outbound", top=20)["options"]:
        assert e._inv(c, o["id"])["arrive_date"] == S
    late = [f for f in e.search_flights(c, "Mumbai", "Tokyo", S) if e._inv(c, f["id"])["arrive_date"] > S]
    if late:
        assert e._fits(e.get_trip(c, t), "outbound", e._inv(c, late[0]["id"])) is not None


def test_swap_cannot_cross_legs(c):
    t = trip(c)
    (b,) = book(c, t, fl(c))
    with pytest.raises(e.IfGoError, match="like for like"):
        e.change_booking(c, b, fl(c, "Goa", "Mumbai", E))


def test_unknown_city_hunted_collision_pair_now_distinct(c):
    for city in ("Zzzville 343", "Zzzville 1953"):
        assert len(e.search_flights(c, "Mumbai", city, S)) >= 4, city
        assert len(e.search_activities(c, city, S)) == 6, city


# ------------------------------------------------- round 3 (final verification)
def test_long_haul_previous_day_departures_generated_with_the_trip(c):
    t = e.create_trip(c, "x", "Mumbai", "Sydney", S, E, 900000, 3)["id"]
    (b,) = book(c, t, e.compare_options(c, t, "outbound")["options"][0]["id"])
    u = e.update_trip(c, t, end_date=S)  # one-day trip: only flights landing on the 20th fit
    a = next((x for x in u["affected_bookings"] if x["booking_id"] == b), None)
    opts = e.compare_options(c, t, "outbound", top=20)["options"]
    assert opts and all(e._inv(c, o["id"])["arrive_date"] == S for o in opts)
    if a:
        assert a["replacements"]


@pytest.mark.parametrize("bad", ["[]", "null", '{"departure_time": "00:99"}', '{"departure_time": "x"}'])
def test_malformed_travel_times_never_crash_or_invent_clashes(c, bad):
    t = trip(c)
    (b,) = book(c, t, fl(c, "Goa", "Mumbai", E))
    c.execute("UPDATE inventory SET details=? WHERE id=(SELECT inventory_id FROM bookings WHERE id=?)", (bad, b))
    act = e.search_activities(c, "Goa", E)[0]["id"]
    assert e.compare_options(c, t, "activities")["options"]
    assert "NOTE" not in e.book_item(c, t, [act])["summary"]


def test_one_day_trip_flags_stay_that_checks_out_that_morning(c):
    t = trip(c)
    (b,) = book(c, t, e.compare_options(c, t, "stay")["options"][0]["id"])
    u = e.update_trip(c, t, start_date=E)
    a = next(x for x in u["affected_bookings"] if x["booking_id"] == b)
    assert a["replacements"] and all(e._inv(c, r)["arrive_date"] == "2026-12-24" for r in a["replacements"])


def test_each_affected_activity_gets_its_own_first_replacement(c):
    t = trip(c)
    acts = [a["id"] for a in e.search_activities(c, "Goa", S)][:4]
    book(c, t, *acts)
    u = e.update_trip(c, t, destination="Pune")
    firsts = [x["replacements"][0] for x in u["affected_bookings"] if x["slot"] == "activity"]
    assert len(firsts) == 4 and len(set(firsts)) == 4
    for x in u["affected_bookings"]:
        if x["slot"] == "activity":
            assert approve(c, e.change_booking(c, x["booking_id"], x["replacements"][0]))["result"] == "SUCCESS"
    balanced(c)


# ------------------------------------------------- round 4
def _day_trip(c):
    return e.create_trip(c, "x", "Mumbai", "Goa", S, S, 40000, 3, needs_hotel=False)["id"]


def test_return_cannot_leave_before_outbound_lands(c):
    t = _day_trip(c)
    outs = e.search_flights(c, "Mumbai", "Goa", S)
    rets = e.search_flights(c, "Goa", "Mumbai", S)
    o = min(outs, key=lambda f: f["departure_time"])
    r = min(rets, key=lambda f: f["departure_time"])
    with pytest.raises(e.IfGoError, match="impossible"):  # round 5: refused, not just warned
        e.book_item(c, t, [o["id"], r["id"]])
    pk = e.build_packages(c, e.get_trip(c, t))["cheapest"]
    if pk:
        out, ret = pk.items[0], pk.items[1]
        assert e._leg_conflict(out, ret) is None
    book(c, t, o["id"])
    for opt in e.compare_options(c, t, "return", top=20)["options"]:
        assert e._leg_conflict(e._inv(c, o["id"]), e._inv(c, opt["id"])) is None


def test_summary_and_portfolio_flag_bookings_that_no_longer_fit(c):
    t = trip(c)
    book(c, t, fl(c), fl(c, "Goa", "Mumbai", E), e.compare_options(c, t, "stay")["options"][0]["id"])
    e.update_trip(c, t, destination="Pune")
    s = e.trip_summary(c, t)
    assert len(s["needs_changing"]) == 3 and "no longer fit" in s["headline"]
    assert set(s["missing"]) == {"No outbound travel that fits", "No return that fits", "No stay that fits"}
    v = next(x for x in e.evaluate_portfolio(c, log=False)["trips"] if x["trip_id"] == t)
    assert not any("nothing requires a change" in r for r in v["reasons"])


def test_six_affected_activities_get_six_distinct_first_choices(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, S, 90000, 3, needs_hotel=False)["id"]
    book(c, t, *[a["id"] for a in e.search_activities(c, "Goa", S)])
    u = e.update_trip(c, t, destination="Kochi")
    firsts = [x["replacements"][0] for x in u["affected_bookings"]]
    assert len(firsts) == 6 and len(set(firsts)) == 6
    for x in u["affected_bookings"]:
        assert approve(c, e.change_booking(c, x["booking_id"], x["replacements"][0]))["result"] == "SUCCESS"


def test_malformed_departure_time_does_not_break_update_or_compare(c):
    t = trip(c)
    (b,) = book(c, t, fl(c, "Goa", "Mumbai", E))
    c.execute("UPDATE inventory SET details='{\"departure_time\":\"x\"}' WHERE id=(SELECT inventory_id FROM bookings "
              "WHERE id=?)", (b,))
    u = e.update_trip(c, t, end_date="2026-12-24")
    assert u["affected_bookings"][0]["replacements"]
    assert not any("departs x" in r for o in e.compare_options(c, t, "return", top=20)["options"]
                   for r in o["reasons"])


def test_stay_comparison_respects_no_hotel(c):
    t = trip(c)
    e.update_trip(c, t, needs_hotel=False)
    r = e.compare_options(c, t, "stay")
    assert r["options"] == [] and "does not need a hotel" in r["recommendation"]


def test_top_limits_options_and_cheapest_is_separate(c):
    t = trip(c)
    e.set_preferences(c, t, departure_time="morning")
    r = e.compare_options(c, t, "outbound", top=1)
    assert len(r["options"]) == 1
    if r["options"][0]["price"] != min(o["price"] for o in e.compare_options(c, t, "outbound", top=20)["options"]):
        assert r["cheapest_option"]["id"] in r["recommendation"]


# ---------------------------------------------------------------- round 5

def test_impossible_pair_refused_at_approval_and_flagged_if_present(c):
    t = _day_trip(c)
    o = min(e.search_flights(c, "Mumbai", "Goa", S), key=lambda f: f["departure_time"])
    r = min(e.search_flights(c, "Goa", "Mumbai", S), key=lambda f: f["departure_time"])
    req = e.book_item(c, t, [o["id"]])
    book(c, t, r["id"])  # return booked alone first: no outbound to clash with yet
    spent = e.net_spent(c)
    with pytest.raises(e.IfGoError, match="impossible"):
        approve(c, req)
    assert e.net_spent(c) == spent
    # a legacy impossible pair (inserted before the rule) shows up as needing a change
    c.execute("INSERT INTO bookings (id, trip_id, inventory_id, price_paid, status, slot) "
              "SELECT 'BK-LEGACY', ?, id, price, 'confirmed', 'outbound' FROM inventory WHERE id = ?",
              (t, o["id"]))
    s = e.trip_summary(c, t)
    assert any("Impossible itinerary" in m["reason"] for m in s["needs_changing"])


def test_city_change_first_replacements_are_a_travellable_pair(c):
    t = _day_trip(c)
    outs = sorted(e.search_flights(c, "Mumbai", "Goa", S), key=lambda f: f["departure_time"])
    rets = sorted(e.search_flights(c, "Goa", "Mumbai", S), key=lambda f: f["departure_time"])
    o = outs[0]
    r = next(x for x in reversed(rets) if not e._leg_conflict(o, x))
    book(c, t, o["id"], r["id"])
    res = e.update_trip(c, t, destination="Pune")
    first = {a["slot"]: a["replacements"][0] for a in res["affected_bookings"] if a.get("replacements")}
    assert set(first) == {"outbound", "return"}
    assert e._leg_conflict(e._inv(c, first["outbound"]), e._inv(c, first["return"])) is None


def test_malformed_times_never_reach_output_or_crash_summary(c):
    t = trip(c)
    r = fl(c, "Goa", "Mumbai", E)
    a = e.search_activities(c, "Goa", E)[0]["id"]
    book(c, t, r, a)
    c.execute("UPDATE inventory SET details = ? WHERE id = ?", (json.dumps({"departure_time": "x"}), r))
    assert "departs x" not in json.dumps(e.trip_summary(c, t))
    for opt in e.compare_options(c, t, "return", top=20)["options"]:
        assert opt.get("departure_time") != "x"
    c.execute("UPDATE inventory SET details = ? WHERE id = ?", (json.dumps({"departure_time": 900}), r))
    assert "days" in e.trip_summary(c, t) or "itinerary" in e.trip_summary(c, t)


def test_stay_compare_never_recommends_the_current_booking(c):
    t = trip(c)
    sid = e.compare_options(c, t, "stay")["options"][0]["id"]
    book(c, t, sid)
    res = e.compare_options(c, t, "stay", top=1)
    assert res["currently_booked"]["item_id"] == sid
    assert all(o["id"] != sid for o in res["options"])
    assert sid not in str(res.get("recommendation", "")).split("Your current booking")[0]


def test_activity_note_after_city_change_mentions_unchecked_travel(c):
    t = trip(c)
    book(c, t, fl(c), fl(c, "Goa", "Mumbai", E))
    e.update_trip(c, t, destination="Pune")
    assert "not checked" in e.compare_options(c, t, "activities").get("note", "")


# ---------------------------------------------------------------- round 6

def _apply_all(c, t, res):
    """Apply every first replacement in order, as a traveller following the advice would."""
    for a in res["affected_bookings"]:
        if a["replacements"]:
            approve(c, e.change_booking(c, a["booking_id"], a["replacements"][0]))


def test_every_suggested_flight_works_with_the_other_legs_first_choice(c):
    t = _day_trip(c)
    book(c, t, "FL-BOM-GOI-20261220-2", "FL-GOI-BOM-20261220-3")
    res = e.update_trip(c, t, destination="Pune")
    legs = {a["slot"]: a for a in res["affected_bookings"]}
    o0 = e._inv(c, legs["outbound"]["replacements"][0])
    r0 = e._inv(c, legs["return"]["replacements"][0])
    for rid in legs["return"]["replacements"] + [legs["return"]["closest_match"]]:
        assert e._leg_conflict(o0, e._inv(c, rid)) is None
    for oid in legs["outbound"]["replacements"] + [legs["outbound"]["closest_match"]]:
        assert e._leg_conflict(e._inv(c, oid), r0) is None


def test_no_travellable_pair_is_said_before_any_swap(c):
    t = _day_trip(c)
    book(c, t, "FL-BOM-GOI-20261220-2", "FL-GOI-BOM-20261220-3")
    # sell out every Pune flight except one outbound that lands after the only return leaves
    keep = ("FL-BOM-PNQ-20261220-3", "FL-PNQ-BOM-20261220-3")
    market.ensure_trip(c, {**e.get_trip(c, t), "destination": "Pune"})
    c.execute("UPDATE inventory SET seats=0 WHERE kind IN ('flight','train') AND (origin='Pune' OR destination='Pune') "
              "AND id NOT IN (?, ?)", keep)
    res = e.update_trip(c, t, destination="Pune")
    for a in res["affected_bookings"]:
        assert a["replacements"] == [] and "travelled together" in a["note"]


def test_activity_replacement_fits_the_proposed_flights_and_clashes_are_flagged(c):
    t = _day_trip(c)
    book(c, t, "FL-BOM-GOI-20261220-1", "FL-GOI-BOM-20261220-4", "AC-GOI-20261220-3")
    res = e.update_trip(c, t, destination="Pune")
    legs = {a["slot"]: e._inv(c, a["replacements"][0]) for a in res["affected_bookings"] if a["slot"] != "activity"}
    act = next(a for a in res["affected_bookings"] if a["slot"] == "activity")
    for aid in act["replacements"]:  # never an activity that starts before the proposed flight lands
        assert not any(e._clash(e._inv(c, aid), sl, leg) for sl, leg in legs.items())
    if not act["replacements"]:
        assert "cancel" in act["note"]
    _apply_all(c, t, res)
    assert all(m["slot"] == "activity" for m in e.trip_summary(c, t)["needs_changing"])
    # a confirmed clash is listed
    legs = {sl: i for sl, i, _ in e._travel_legs(c, e.get_trip(c, t))}
    arr = e._details(legs["outbound"])["arrival_time"]
    act = next((a for a in e.search_activities(c, "Pune", S)
                if e._clash(a, "outbound", legs["outbound"])), None)
    if act:
        c.execute("INSERT INTO bookings (id, trip_id, inventory_id, price_paid, status, slot) "
                  "VALUES ('BK-CLASH', ?, ?, ?, 'confirmed', ?)", (t, act["id"], act["price"], f"activity:{act['id']}"))
        assert any(m["booking_id"] == "BK-CLASH" for m in e.trip_summary(c, t)["needs_changing"]), arr


def test_needs_hotel_off_stay_compare_says_cancel_not_only_option(c):
    t = trip(c)
    sid = e.compare_options(c, t, "stay")["options"][0]["id"]
    book(c, t, sid)
    e.update_trip(c, t, needs_hotel=False)
    res = e.compare_options(c, t, "stay", top=1)
    assert "needs_hotel is off" in res["recommendation"] and "cancel" in res["recommendation"]
    assert res["currently_booked"]["item_id"] == sid and "only" not in res["recommendation"]


def test_legacy_impossible_return_is_repaired_by_update_and_worded_clearly(c):
    t = _day_trip(c)
    book(c, t, "FL-BOM-GOI-20261220-1")
    c.execute("INSERT INTO bookings (id, trip_id, inventory_id, price_paid, status, slot) "
              "SELECT 'BK-OLD', ?, id, price, 'confirmed', 'return' FROM inventory WHERE id='FL-GOI-BOM-20261220-1'", (t,))
    s = e.trip_summary(c, t)
    assert "No return that fits" in s["missing"] and "No return booked yet" not in s["missing"]
    res = e.update_trip(c, t, title="renamed")
    assert [a["booking_id"] for a in res["affected_bookings"]] == ["BK-OLD"]


def test_strict_times_in_output_and_summary(c):
    t = trip(c)
    r = fl(c, "Goa", "Mumbai", E)
    book(c, t, r)
    alt = e.compare_options(c, t, "return", top=20)["options"][0]["id"]
    acts = e.search_activities(c, "Goa", "2026-12-21")
    c.execute("UPDATE inventory SET details=json_set(details,'$.departure_time','07:15:garbage') WHERE id=?", (alt,))
    c.execute("UPDATE inventory SET details=json_set(details,'$.start_time','x') WHERE id=?", (acts[0]["id"],))
    blob = json.dumps(e.compare_options(c, t, "return", top=20)) + json.dumps(e.compare_options(c, t, "activities", top=20))
    assert "garbage" not in blob and "at x" not in blob
    c.execute("UPDATE inventory SET details=json_set(details,'$.departure_time',900) WHERE id=?", (r,))
    items = [i for d in e.trip_summary(c, t)["itinerary"] for i in d["items"]]
    assert all(i["time"] != "00:00" for i in items)
    assert "departure" in e.compare_options(c, t, "activities").get("note", "")


def test_exhausted_row_has_no_duplicate_closest_match(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, *[a["id"] for a in e.search_activities(c, "Goa", S)], "AC-GOI-20261221-1")
    res = e.update_trip(c, t, end_date=S, destination="Kochi")
    firsts = {a["replacements"][0] for a in res["affected_bookings"] if a["replacements"]}
    for a in res["affected_bookings"]:
        if not a["replacements"]:
            assert a["closest_match"] is None or a["closest_match"] not in firsts


# ---------------------------------------------------------------- round 7

def test_closest_matches_are_distinct_and_all_applicable(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "AC-GOI-20261220-1", "AC-GOI-20261221-1")
    res = e.update_trip(c, t, destination="Kochi")
    closest = [a["closest_match"] for a in res["affected_bookings"] if a["closest_match"]]
    assert len(closest) == len(set(closest)) == 2
    for a in res["affected_bookings"]:
        approve(c, e.change_booking(c, a["booking_id"], a["closest_match"]))


def test_obsolete_return_is_not_called_the_only_option(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, needs_hotel=False)["id"]
    book(c, t, "FL-BOM-GOI-20261220-4", "TR-GOI-BOM-20261221-1")
    e.update_trip(c, t, end_date=S)
    rec = e.compare_options(c, t, "return")["recommendation"]
    assert "only" not in rec


def test_no_pair_note_names_the_turnaround_rule(c):
    t = _day_trip(c)
    book(c, t, "FL-BOM-GOI-20261220-2", "FL-GOI-BOM-20261220-3")
    res = e.update_trip(c, t, destination="Tokyo")
    notes = {a.get("note", "") for a in res["affected_bookings"]
             if a["slot"] in ("outbound", "return") and not a["replacements"]}
    assert all("before an outbound lands" not in n for n in notes)
    assert all(("2 hours" in n) or ("available" in n) for n in notes)


def test_overnight_arrival_date_is_spoken(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-GOI-BOM-20261221-1")
    blob = json.dumps(e.trip_summary(c, t)["itinerary"])
    assert "Tue 22 Dec" in blob


# ---------------------------------------------------------------- round 8

def test_compare_never_recommends_a_leg_that_no_return_can_complete(c):
    t = e.create_trip(c, "x", "Mumbai", "Tokyo", S, S, 90000, 3, needs_hotel=False)["id"]
    out = e.compare_options(c, t, "outbound", top=20)
    ret = e.compare_options(c, t, "return", top=20)
    for o in out["options"]:
        assert any(e._leg_conflict(e._inv(c, o["id"]), e._inv(c, r["id"])) is None for r in ret["options"]) \
            or not ret["options"]
    if not out["options"]:
        assert "travelled together" in out["recommendation"]


def test_closest_picks_and_activity_suggestion_all_work_together(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "FL-BOM-GOI-20261220-1", "FL-GOI-BOM-20261221-3", "AC-GOI-20261220-1")
    res = e.update_trip(c, t, destination="Pune")
    rows = {a["slot"]: a for a in res["affected_bookings"]}
    oc, rc = rows["outbound"]["closest_match"], rows["return"]["closest_match"]
    assert e._leg_conflict(e._inv(c, oc), e._inv(c, rc)) is None
    approve(c, e.change_booking(c, rows["outbound"]["booking_id"], oc))
    approve(c, e.change_booking(c, rows["return"]["booking_id"], rc))
    act = rows["activity"]
    for aid in act["replacements"][:1] + [act["closest_match"]]:
        if aid:
            q = e.change_booking(c, act["booking_id"], aid)
            assert "WARNING" not in q["summary"] and "NOTE" not in q["summary"], q["summary"]


def test_swap_quote_does_not_time_an_activity_left_in_the_old_city(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "FL-BOM-GOI-20261220-1", "FL-GOI-BOM-20261221-3", "AC-GOI-20261220-1")
    res = e.update_trip(c, t, destination="Pune")
    out = next(a for a in res["affected_bookings"] if a["slot"] == "outbound")
    q = e.change_booking(c, out["booking_id"], "FL-BOM-PNQ-20261220-1")
    assert "AC-GOI" not in q["summary"]


def test_no_availability_note_names_the_mode_and_points_to_compare(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "FL-BOM-GOI-20261220-2", "TR-GOI-BOM-20261221-1")
    res = e.update_trip(c, t, destination="Tokyo")
    notes = " ".join(a.get("note", "") for a in res["affected_bookings"])
    if "available" in notes:
        assert "train" in notes and "compare_options" in notes


def test_change_quote_says_when_the_new_item_is_non_refundable(c):
    t = trip(c)
    stays = e.compare_options(c, t, "stay", top=20)["options"]
    keep = next(o for o in stays if o["refundable"])
    book(c, t, keep["id"])
    nonref = next((x for x in e.search_stays(c, "Goa", S, E) if not x["refundable"] and x["id"] != keep["id"]), None)
    if nonref:
        bid = e._confirmed_items(c, t)[0]["booking_id"]
        assert "Non-refundable" in e.change_booking(c, bid, nonref["id"])["summary"]


# ---------------------------------------------------------------- round 9

def test_no_return_recommended_when_no_outbound_matches_preferences(c):
    t = _day_trip(c)
    e.set_preferences(c, t, transport="train")
    if not e.compare_options(c, t, "outbound")["options"]:
        r = e.compare_options(c, t, "return")
        assert r["options"] == [] and "outbound" in r["recommendation"]


def test_replacement_may_switch_mode_when_the_booked_mode_is_gone(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-GOI-BOM-20261221-1")
    res = e.update_trip(c, t, destination="Tokyo")
    row = res["affected_bookings"][0]
    assert row["replacements"], row.get("note")
    approve(c, e.change_booking(c, row["booking_id"], row["replacements"][0]))
    assert e.trip_summary(c, t)["needs_changing"] == []


# ---------------------------------------------------------------- round 10

def test_mixed_mode_booking_still_gets_a_travellable_pair(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-BOM-GOI-20261220-1", "FL-GOI-BOM-20261221-2")
    res = e.update_trip(c, t, destination="Pune", end_date=S)
    _apply_all(c, t, res)
    s = e.trip_summary(c, t)
    assert s["needs_changing"] == [] and not s["missing"], (res["affected_bookings"], s["missing"])


def test_single_leg_suggestion_needs_a_possible_opposite_leg(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-GOI-BOM-20261221-1")
    res = e.update_trip(c, t, destination="Tokyo", end_date=S)
    row = res["affected_bookings"][0]
    if not e.compare_options(c, t, "return")["options"]:
        assert row["replacements"] == [] and row.get("note")


def test_turnaround_note_mentions_relaxing_the_mode(c):
    t = e.create_trip(c, "x", "Delhi", "Jaipur", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-DEL-JAI-20261220-1", "TR-JAI-DEL-20261221-1")
    e.set_preferences(c, t, transport="train")
    res = e.update_trip(c, t, destination="Chandigarh", end_date=S)
    for a in res["affected_bookings"]:
        if not a["replacements"]:
            assert "set_preferences" in a.get("note", ""), a


# ---------------------------------------------------------------- round 11

def test_unbooked_leg_names_a_compatible_counterpart(c):
    t = e.create_trip(c, "x", "Pune", "Mumbai", S, S, 90000, 3, needs_hotel=False)["id"]
    out = e.compare_options(c, t, "outbound")
    if out["options"]:
        best = out["options"][0]
        mate = best["works_with_return"]
        assert mate and best["id"] in out["pair_note"] and mate in out["pair_note"]
        assert approve(c, e.book_item(c, t, [best["id"], mate]))["result"] == "SUCCESS"


def test_one_leg_repair_mentions_relaxing_the_mode(c):
    t = e.create_trip(c, "x", "Delhi", "Jaipur", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-DEL-JAI-20261220-1")
    e.set_preferences(c, t, transport="train")
    res = e.update_trip(c, t, destination="Chandigarh", end_date=S)
    row = res["affected_bookings"][0]
    if not row["replacements"]:
        assert "set_preferences" in row["note"] and "update_trip again" not in row["note"]


def test_headline_does_not_say_nothing_booked_when_a_booking_needs_action(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-GOI-BOM-20261221-1")
    e.update_trip(c, t, destination="Tokyo", end_date=S)
    h = e.trip_summary(c, t)["headline"]
    assert "nothing booked yet" not in h.lower() and "no confirmed booking fits" in h.lower()



# ---------------------------------------------------------------- round 12

def test_booked_outbound_blocking_every_return_gets_a_two_step_swap(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "FL-BOM-GOI-20261220-4", "TR-GOI-BOM-20261221-1")
    res = e.update_trip(c, t, end_date=S)
    row = next(a for a in res["affected_bookings"] if a["slot"] == "return")
    if not row["replacements"]:
        assert "Swap the outbound first" in row["note"]
    assert e.compare_options(c, t, "outbound")["options"]


def test_long_haul_day_trip_offers_a_prior_day_pair_without_manual_search(c):
    t = e.create_trip(c, "x", "Mumbai", "Tokyo", S, S, 200000, 3, needs_hotel=False)["id"]
    out = e.compare_options(c, t, "outbound")
    assert out["options"], out["recommendation"]
    best = out["options"][0]
    assert approve(c, e.book_item(c, t, [best["id"], best["works_with_return"]]))["result"] == "SUCCESS"


def test_correcting_a_rejected_condition_revives_the_trip(c):
    if not e.get_event(c, "selection"):
        c.execute("INSERT INTO events (key, description) VALUES ('selection', 'Selection')")
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection")["id"]
    e.set_event_status(c, "selection", "rejected")
    assert e.get_trip(c, t)["status"] == "dropped"
    e.set_event_status(c, "selection", "confirmed")
    assert e.get_trip(c, t)["status"] == "eligible"
    book(c, t, e.compare_options(c, t, "outbound")["options"][0]["id"])


def test_pair_note_uses_the_right_tool_per_leg(c):
    t = e.create_trip(c, "x", "Delhi", "Jaipur", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-DEL-JAI-20261220-1", "TR-JAI-DEL-20261221-1")
    e.update_trip(c, t, destination="Chandigarh", end_date=S)
    out = e.compare_options(c, t, "outbound")
    if out.get("pair_note"):
        assert "No return that fits is booked" in out["pair_note"] and "change_booking" in out["pair_note"]


# ---------------------------------------------------------------- round 13

def _event(c, key="selection"):
    if not e.get_event(c, key):
        c.execute("INSERT INTO events (key, description) VALUES (?, 'Selection')", (key,))


def test_approval_refuses_when_budget_drops_below_the_quote(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 200000, 3, needs_hotel=False)["id"]
    q = e.book_item(c, t, ["FL-BOM-GOI-20261220-2"])
    e.update_trip(c, t, budget_cap=100)
    with pytest.raises(e.IfGoError, match="fresh quote"):
        approve(c, q)
    assert e.net_spent(c) == 0


def test_approval_refuses_when_condition_goes_back_to_pending(c):
    _event(c)
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection")["id"]
    e.set_event_status(c, "selection", "confirmed")
    q = e.book_item(c, t, ["TR-BOM-GOI-20261220-1"])
    e.set_event_status(c, "selection", "pending")
    with pytest.raises(e.IfGoError, match="pending"):
        approve(c, q)
    q2 = e.book_item(c, t, ["TR-BOM-GOI-20261220-1"])
    assert "pending" in q2["summary"]
    assert approve(c, q2)["result"] == "SUCCESS"
    assert "pending" in e.book_item(c, t, ["TR-GOI-BOM-20261221-1"])["summary"]


def test_train_only_day_trip_gets_prior_day_trains(c):
    t = _day_trip(c)
    e.set_preferences(c, t, transport="train")
    out = e.compare_options(c, t, "outbound")
    if out["options"]:
        best = out["options"][0]
        assert approve(c, e.book_item(c, t, [best["id"], best["works_with_return"]]))["result"] == "SUCCESS"


def test_two_step_repair_keeps_the_activity_suggestion(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 90000, 3, needs_hotel=False)["id"]
    book(c, t, "FL-BOM-GOI-20261220-4", "TR-GOI-BOM-20261221-1", "AC-GOI-20261221-1")
    res = e.update_trip(c, t, end_date=S)
    act = next(a for a in res["affected_bookings"] if a["slot"] == "activity")
    ret = next(a for a in res["affected_bookings"] if a["slot"] == "return")
    if "Swap the outbound first" in ret.get("note", ""):
        assert act["replacements"], act


def test_compare_under_rejected_condition_says_cancel(c):
    _event(c)
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection",
                      needs_hotel=False)["id"]
    e.set_event_status(c, "selection", "confirmed")
    book(c, t, "FL-BOM-GOI-20261220-2")
    e.set_event_status(c, "selection", "rejected")
    r = e.compare_options(c, t, "outbound")
    assert r["options"] == [] and "cancel_booking" in r["recommendation"]


# ---------------------------------------------------------------- round 14

def test_legacy_quote_without_risks_is_stale(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, needs_hotel=False)["id"]
    q = e.book_item(c, t, ["FL-BOM-GOI-20261220-2"])
    c.execute("UPDATE authorizations SET payload=json_remove(payload, '$.risks') WHERE token=?",
              (q["authorization_token"],))
    with pytest.raises(e.IfGoError, match="fresh quote"):
        approve(c, q)
    assert e.net_spent(c) == 0


def test_prior_day_check_honours_refundable_only(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", "2027-01-27", "2027-01-27", 40000, 3, needs_hotel=False)["id"]
    e.set_preferences(c, t, transport="flight", refundable_only=True)
    out = e.compare_options(c, t, "outbound")
    if out["options"]:
        best = out["options"][0]
        assert approve(c, e.book_item(c, t, [best["id"], best["works_with_return"]]))["result"] == "SUCCESS"


def test_update_under_rejected_condition_offers_no_paid_swaps(c):
    _event(c)
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection",
                      needs_hotel=False)["id"]
    e.set_event_status(c, "selection", "confirmed")
    book(c, t, "FL-BOM-GOI-20261220-2")
    e.set_event_status(c, "selection", "rejected")
    res = e.update_trip(c, t, destination="Kochi")
    assert all(not a["replacements"] and "cancel_booking" in a["note"] for a in res["affected_bookings"])


def test_compare_on_cancelled_trip_says_create_new(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, needs_hotel=False)["id"]
    book(c, t, "TR-BOM-GOI-20261220-1")
    approve(c, e.cancel_booking(c, trip_id=t))
    r = e.compare_options(c, t, "outbound", top=1)
    assert r["options"] == [] and "create_trip" in r["recommendation"]


def test_blank_condition_means_unconditional(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event=" ")
    assert not t.get("condition_event")


# ---------------------------------------------------------------- round 15

def test_booked_early_return_still_finds_a_prior_day_outbound(c):
    d = "2027-02-01"
    t = e.create_trip(c, "x", "Mumbai", "Goa", d, d, 40000, 3, needs_hotel=False)["id"]
    book(c, t, "FL-GOI-BOM-20270201-2")
    out = e.compare_options(c, t, "outbound")
    assert out["options"], out["recommendation"]
    book(c, t, out["options"][0]["id"])
    s = e.trip_summary(c, t)
    assert not s["missing"] and not s["needs_changing"]


def test_approval_refuses_when_the_disclosed_overrun_grows(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 3000, 3, needs_hotel=False)["id"]
    q = e.book_item(c, t, ["FL-BOM-GOI-20261220-2"])
    assert "over trip budget" in q["summary"]
    e.update_trip(c, t, budget_cap=100)
    with pytest.raises(e.IfGoError, match="fresh quote"):
        approve(c, q)
    assert e.net_spent(c) == 0


def test_rejected_condition_next_step_says_cancel(c):
    _event(c)
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection",
                      needs_hotel=False)["id"]
    e.set_event_status(c, "selection", "confirmed")
    book(c, t, "TR-BOM-GOI-20261220-1")
    e.set_event_status(c, "selection", "rejected")
    res = e.update_trip(c, t, destination="Kochi")
    assert "change_booking" not in res["next_step"] and "cancel_booking" in res["next_step"]


def test_dropped_trip_compare_mentions_correcting_the_event(c):
    _event(c)
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection")["id"]
    e.set_event_status(c, "selection", "rejected")
    assert "set_event_status" in e.compare_options(c, t, "outbound")["recommendation"]


# ---------------------------------------------------------------- round 16

def test_legacy_quote_without_overruns_is_stale(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 3000, 3, needs_hotel=False)["id"]
    q = e.book_item(c, t, ["FL-BOM-GOI-20261220-2"])
    c.execute("UPDATE authorizations SET payload=json_remove(payload, '$.overruns') WHERE token=?",
              (q["authorization_token"],))
    with pytest.raises(e.IfGoError, match="fresh quote"):
        approve(c, q)


def test_outbound_compare_looks_at_prior_day_when_only_current_booking_fits(c):
    d = "2027-02-01"
    t = e.create_trip(c, "x", "Mumbai", "Goa", d, d, 40000, 3, needs_hotel=False)["id"]
    e.set_preferences(c, t, transport="flight")
    book(c, t, "FL-GOI-BOM-20270201-3", "FL-BOM-GOI-20270201-1")
    out = e.compare_options(c, t, "outbound")
    assert any(o["id"] != "FL-BOM-GOI-20270201-1" for o in out["options"]), out["recommendation"]


def test_package_sees_prior_day_inventory_without_comparing_first(c):
    t = _day_trip(c)
    e.set_preferences(c, t, transport="train")
    q = e.request_booking(c, t, package="cheapest") if "package" in e.request_booking.__code__.co_varnames \
        else e.request_booking(c, t)
    assert approve(c, q)["result"] == "SUCCESS"


def test_adjacent_trips_with_overlapping_overnight_travel_conflict(c):
    tk = e.create_trip(c, "Tokyo", "Mumbai", "Tokyo", S, S, 300000, 3, needs_hotel=False)["id"]
    go = e.create_trip(c, "Goa", "Mumbai", "Goa", "2026-12-21", "2026-12-21", 40000, 2, needs_hotel=False)["id"]
    e.compare_options(c, tk, "outbound")  # generates the prior-day Tokyo flights
    book(c, tk, "FL-BOM-HND-20261219-4", "FL-HND-BOM-20261220-4")
    book(c, go, "FL-BOM-GOI-20261221-1")
    pairs = {(x["higher_priority"], x["lower_priority"]) for x in e.detect_conflicts(c)}
    assert (tk, go) in pairs


def test_summary_headline_under_rejected_condition_says_cancel(c):
    _event(c)
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection",
                      needs_hotel=False)["id"]
    e.set_event_status(c, "selection", "confirmed")
    book(c, t, "TR-BOM-GOI-20261220-1")
    e.set_event_status(c, "selection", "rejected")
    e.update_trip(c, t, destination="Kochi")
    assert "change or cancel" not in e.trip_summary(c, t)["headline"]


def test_booking_a_dropped_trip_mentions_correcting_the_event(c):
    _event(c)
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection")["id"]
    e.set_event_status(c, "selection", "rejected")
    with pytest.raises(e.IfGoError, match="set_event_status"):
        e.book_item(c, t, ["TR-BOM-GOI-20261220-1"])


# ---------------------------------------------------------------- round 17

def test_rejected_trip_does_not_push_out_an_independent_trip(c):
    _event(c)
    a = e.create_trip(c, "a", "Mumbai", "Goa", S, "2026-12-21", 40000, 5, condition_event="selection",
                      needs_hotel=False)["id"]
    b = e.create_trip(c, "b", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, needs_hotel=False)["id"]
    e.set_event_status(c, "selection", "confirmed")
    book(c, a, "TR-BOM-GOI-20261220-1")
    book(c, b, "FL-BOM-GOI-20261220-2")
    e.set_event_status(c, "selection", "rejected")
    v = next(x for x in e.evaluate_portfolio(c, log=False)["trips"] if x["trip_id"] == b)
    assert v["verdict"] != "CANCEL_RECOMMENDED", v


def test_flexible_package_sees_prior_day(c):
    d = "2027-01-27"
    t = e.create_trip(c, "x", "Mumbai", "Goa", d, d, 40000, 3, needs_hotel=False)["id"]
    q = e.request_booking(c, t, package="flexible")
    assert approve(c, q)["result"] == "SUCCESS"


def test_outbound_swap_with_unbooked_return_sees_prior_day(c):
    d = "2027-01-02"
    t = e.create_trip(c, "x", "Mumbai", "Tokyo", d, d, 300000, 3, needs_hotel=False)["id"]
    e.set_preferences(c, t, transport="flight")
    book(c, t, "FL-BOM-HND-20270102-1")
    out = e.compare_options(c, t, "outbound")
    assert out["options"], out["recommendation"]


def test_overlapping_activities_are_warned_and_flagged(c):
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, needs_hotel=False)["id"]
    book(c, t, "FL-BOM-GOI-20261220-1", "TR-GOI-BOM-20261221-1", "AC-GOI-20261220-4")
    ids = {o["id"] for o in e.compare_options(c, t, "activities", top=20)["options"]}
    assert "AC-GOI-20261220-6" not in ids
    q = e.book_item(c, t, ["AC-GOI-20261220-6"])
    assert "overlaps" in q["summary"]
    approve(c, q)
    assert any("overlaps" in m["reason"] for m in e.trip_summary(c, t)["needs_changing"])


def test_editing_a_dropped_trip_mentions_correcting_the_event(c):
    _event(c)
    t = e.create_trip(c, "x", "Mumbai", "Goa", S, "2026-12-21", 40000, 3, condition_event="selection")["id"]
    e.set_event_status(c, "selection", "rejected")
    with pytest.raises(e.IfGoError, match="set_event_status"):
        e.update_trip(c, t, title="New title")
