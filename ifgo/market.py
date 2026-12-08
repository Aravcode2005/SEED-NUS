"""Simulated travel market: flights, trains, stays and activities for any city.

The demo inventory in ``seed.py`` only covers a few routes. This module fills
the ``inventory`` table on demand, the moment someone searches or plans a
trip, so "Mumbai to Goa on the 20th" works for any route and date.

Rules
* Deterministic: every generator is seeded with the route, date and kind, so
  the same search always returns the same ids and prices. The decision engine
  depends on stable numbers.
* Generate only where nothing exists: if the table already holds items of that
  kind for that route/date (or city and stay window), nothing is added. Seeded
  demo routes are therefore never touched.
* Carrier and hotel names are fictional. This is a simulated market: no real
  tickets are issued.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sqlite3
from datetime import date, timedelta

# name: (country, code, lat, lon, cost index, tags)
CITIES: dict[str, tuple[str, str, float, float, float, tuple[str, ...]]] = {
    # India
    "Mumbai": ("India", "BOM", 19.09, 72.87, 1.3, ("coastal", "nightlife")),
    "Delhi": ("India", "DEL", 28.61, 77.21, 1.2, ("heritage", "nightlife")),
    "Bangalore": ("India", "BLR", 12.97, 77.59, 1.2, ("nightlife",)),
    "Pune": ("India", "PNQ", 18.52, 73.86, 1.0, ("heritage",)),
    "Goa": ("India", "GOI", 15.38, 73.83, 1.2, ("coastal", "nightlife")),
    "Chennai": ("India", "MAA", 13.08, 80.27, 1.0, ("coastal", "heritage")),
    "Kolkata": ("India", "CCU", 22.57, 88.36, 0.9, ("heritage",)),
    "Hyderabad": ("India", "HYD", 17.39, 78.49, 1.0, ("heritage",)),
    "Jaipur": ("India", "JAI", 26.91, 75.79, 1.0, ("heritage",)),
    "Udaipur": ("India", "UDR", 24.58, 73.71, 1.2, ("heritage",)),
    "Jodhpur": ("India", "JDH", 26.24, 73.02, 0.9, ("heritage",)),
    "Agra": ("India", "AGR", 27.18, 78.01, 0.9, ("heritage",)),
    "Varanasi": ("India", "VNS", 25.32, 82.97, 0.8, ("heritage",)),
    "Amritsar": ("India", "ATQ", 31.63, 74.87, 0.8, ("heritage",)),
    "Srinagar": ("India", "SXR", 34.08, 74.80, 1.0, ("mountain",)),
    "Leh": ("India", "IXL", 34.15, 77.58, 1.1, ("mountain",)),
    "Shimla": ("India", "SLV", 31.10, 77.17, 0.9, ("mountain",)),
    "Manali": ("India", "KUU", 32.24, 77.19, 0.9, ("mountain",)),
    "Rishikesh": ("India", "RSK", 30.09, 78.27, 0.8, ("mountain", "heritage")),
    "Dehradun": ("India", "DED", 30.32, 78.03, 0.8, ("mountain",)),
    "Darjeeling": ("India", "IXB", 27.04, 88.26, 0.8, ("mountain",)),
    "Gangtok": ("India", "PYG", 27.33, 88.61, 0.9, ("mountain",)),
    "Kochi": ("India", "COK", 9.93, 76.27, 1.0, ("coastal", "heritage")),
    "Thiruvananthapuram": ("India", "TRV", 8.52, 76.94, 0.9, ("coastal",)),
    "Munnar": ("India", "MNR", 10.09, 77.06, 0.9, ("mountain",)),
    "Alleppey": ("India", "ALP", 9.50, 76.34, 0.9, ("coastal",)),
    "Mysore": ("India", "MYQ", 12.30, 76.64, 0.8, ("heritage",)),
    "Ooty": ("India", "OTY", 11.41, 76.70, 0.9, ("mountain",)),
    "Coimbatore": ("India", "CJB", 11.02, 76.96, 0.8, ()),
    "Madurai": ("India", "IXM", 9.93, 78.12, 0.8, ("heritage",)),
    "Pondicherry": ("India", "PNY", 11.94, 79.81, 1.0, ("coastal", "heritage")),
    "Ahmedabad": ("India", "AMD", 23.02, 72.57, 0.9, ("heritage",)),
    "Chandigarh": ("India", "IXC", 30.73, 76.78, 0.9, ()),
    "Lucknow": ("India", "LKO", 26.85, 80.95, 0.8, ("heritage",)),
    "Bhopal": ("India", "BHO", 23.26, 77.41, 0.8, ("heritage",)),
    "Indore": ("India", "IDR", 22.72, 75.86, 0.8, ()),
    "Nagpur": ("India", "NAG", 21.15, 79.09, 0.8, ()),
    "Bhubaneswar": ("India", "BBI", 20.30, 85.82, 0.8, ("heritage",)),
    "Guwahati": ("India", "GAU", 26.14, 91.74, 0.8, ("mountain",)),
    "Shillong": ("India", "SHL", 25.58, 91.89, 0.8, ("mountain",)),
    "Port Blair": ("India", "IXZ", 11.62, 92.73, 1.2, ("coastal",)),
    "Visakhapatnam": ("India", "VTZ", 17.69, 83.22, 0.8, ("coastal",)),
    "Mangalore": ("India", "IXE", 12.91, 74.86, 0.8, ("coastal",)),
    "Hampi": ("India", "HMP", 15.34, 76.46, 0.7, ("heritage",)),
    "Khajuraho": ("India", "HJR", 24.85, 79.93, 0.8, ("heritage",)),
    "Surat": ("India", "STV", 21.17, 72.83, 0.8, ()),
    "Patna": ("India", "PAT", 25.59, 85.14, 0.7, ("heritage",)),
    "Ranchi": ("India", "IXR", 23.34, 85.31, 0.7, ()),
    # World
    "Dubai": ("UAE", "DXB", 25.20, 55.27, 2.0, ("coastal", "nightlife")),
    "Abu Dhabi": ("UAE", "AUH", 24.45, 54.38, 1.9, ("coastal",)),
    "Doha": ("Qatar", "DOH", 25.29, 51.53, 1.9, ()),
    "Singapore": ("Singapore", "SIN", 1.35, 103.82, 2.3, ("nightlife",)),
    "Bangkok": ("Thailand", "BKK", 13.76, 100.50, 1.2, ("nightlife", "heritage")),
    "Phuket": ("Thailand", "HKT", 7.88, 98.39, 1.3, ("coastal", "nightlife")),
    "Bali": ("Indonesia", "DPS", -8.65, 115.22, 1.2, ("coastal",)),
    "Kuala Lumpur": ("Malaysia", "KUL", 3.14, 101.69, 1.2, ("nightlife",)),
    "Kathmandu": ("Nepal", "KTM", 27.72, 85.32, 0.8, ("mountain", "heritage")),
    "Colombo": ("Sri Lanka", "CMB", 6.93, 79.86, 0.9, ("coastal", "heritage")),
    "Male": ("Maldives", "MLE", 4.18, 73.51, 2.5, ("coastal",)),
    "Dhaka": ("Bangladesh", "DAC", 23.81, 90.41, 0.8, ()),
    "Tokyo": ("Japan", "HND", 35.68, 139.69, 2.4, ("heritage", "nightlife")),
    "Seoul": ("South Korea", "ICN", 37.57, 126.98, 2.0, ("nightlife",)),
    "Hong Kong": ("Hong Kong", "HKG", 22.32, 114.17, 2.3, ("nightlife",)),
    "Shanghai": ("China", "PVG", 31.23, 121.47, 1.9, ()),
    "Sydney": ("Australia", "SYD", -33.87, 151.21, 2.4, ("coastal",)),
    "Melbourne": ("Australia", "MEL", -37.81, 144.96, 2.2, ()),
    "London": ("UK", "LHR", 51.51, -0.13, 2.8, ("heritage", "nightlife")),
    "Paris": ("France", "CDG", 48.86, 2.35, 2.7, ("heritage",)),
    "Amsterdam": ("Netherlands", "AMS", 52.37, 4.90, 2.5, ("nightlife", "heritage")),
    "Zurich": ("Switzerland", "ZRH", 47.38, 8.54, 3.0, ("mountain",)),
    "Geneva": ("Switzerland", "GVA", 46.20, 6.14, 2.9, ("mountain",)),
    "Rome": ("Italy", "FCO", 41.90, 12.50, 2.3, ("heritage",)),
    "Barcelona": ("Spain", "BCN", 41.39, 2.17, 2.2, ("coastal", "nightlife")),
    "Berlin": ("Germany", "BER", 52.52, 13.40, 2.2, ("nightlife", "heritage")),
    "Munich": ("Germany", "MUC", 48.14, 11.58, 2.4, ()),
    "Vienna": ("Austria", "VIE", 48.21, 16.37, 2.3, ("heritage",)),
    "Prague": ("Czechia", "PRG", 50.08, 14.44, 1.8, ("heritage",)),
    "Istanbul": ("Turkey", "IST", 41.01, 28.98, 1.6, ("heritage",)),
    "New York": ("USA", "JFK", 40.71, -74.01, 3.0, ("nightlife",)),
    "San Francisco": ("USA", "SFO", 37.77, -122.42, 3.0, ("coastal",)),
    "Los Angeles": ("USA", "LAX", 34.05, -118.24, 2.8, ("coastal",)),
    "Toronto": ("Canada", "YYZ", 43.65, -79.38, 2.4, ()),
    "Cairo": ("Egypt", "CAI", 30.04, 31.24, 1.1, ("heritage",)),
    "Nairobi": ("Kenya", "NBO", -1.29, 36.82, 1.2, ()),
    "Cape Town": ("South Africa", "CPT", -33.92, 18.42, 1.6, ("coastal", "mountain")),
}

ALIASES = {
    "bombay": "Mumbai", "bengaluru": "Bangalore", "new delhi": "Delhi", "calcutta": "Kolkata",
    "madras": "Chennai", "trivandrum": "Thiruvananthapuram", "cochin": "Kochi", "alappuzha": "Alleppey",
    "puducherry": "Pondicherry", "mysuru": "Mysore", "vizag": "Visakhapatnam", "panaji": "Goa",
    "north goa": "Goa", "south goa": "Goa", "nyc": "New York", "new york city": "New York",
    "sf": "San Francisco", "la": "Los Angeles", "gurugram": "Delhi", "noida": "Delhi",
    "ooty (udhagamandalam)": "Ooty", "udhagamandalam": "Ooty", "kashmir": "Srinagar",
}
_BY_LOWER = {c.lower(): c for c in CITIES}

CARRIERS = ["SkyIndigo", "AirVistara", "AkasaAir", "BlueJet", "MonsoonAir", "Coral Wings"]
INTL_CARRIERS = ["Meridian Air", "Silk Route Airways", "Oceanic Express", "Polar Jet", "Saffron International"]
TRAINS = ["Rajdhani Express", "Shatabdi Express", "Duronto Express", "Vande Bharat", "Garib Rath"]
DEPARTURES = ["06:10", "07:40", "09:25", "11:50", "14:15", "17:30", "20:45", "22:55"]
HOTEL_A = ["Palm", "Banyan", "Lotus", "Monsoon", "Saffron", "Coral", "Cedar", "Harbour", "Jasmine", "Marigold"]
HOTEL_B = ["Courtyard Inn", "Residency", "Suites", "Retreat", "Grand", "Stay", "Lodge", "Manor", "House", "Palace"]
TIERS = {  # tier: (base nightly INR, rating range, refundable probability)
    "budget": (1500, (3.4, 3.9), 0.5),
    "mid": (3200, (3.8, 4.3), 0.7),
    "upscale": (6500, (4.2, 4.6), 0.85),
    "luxury": (13000, (4.5, 4.9), 0.9),
}
STAY_TIERS = ["budget", "mid", "mid", "upscale", "luxury"]
AREAS = {"coastal": ["Beachfront", "Harbour Side"], "mountain": ["Hillside", "Mall Road"],
         "heritage": ["Old Town", "Fort Quarter"], "nightlife": ["Downtown", "Riverside"]}
ACTIVITIES = {  # tag: [(name, category, base price, duration min, start time)]
    "coastal": [("Beach day and snorkelling", "beach", 2200, 240, "09:00"),
                ("Sunset cruise", "cruise", 2800, 120, "17:00"),
                ("Water sports pack", "beach", 3200, 180, "10:30"),
                ("Seafood shack food trail", "food", 1500, 150, "19:30")],
    "mountain": [("Guided valley trek", "trek", 2500, 300, "07:00"),
                 ("Sunrise viewpoint hike", "trek", 1400, 180, "05:30"),
                 ("Cable car and lake visit", "sightseeing", 1900, 180, "11:00"),
                 ("Paragliding flight", "adventure", 4500, 60, "10:00")],
    "heritage": [("Old town heritage walk", "heritage", 900, 150, "08:00"),
                 ("Fort and palace tour", "heritage", 1800, 210, "10:00"),
                 ("City museum pass", "museum", 600, 120, "13:00"),
                 ("Light and sound show", "heritage", 800, 75, "19:00")],
    "nightlife": [("Night market food crawl", "food", 1600, 180, "19:30"),
                  ("Live music evening", "nightlife", 2400, 180, "21:00")],
    "general": [("Street food tour", "food", 1300, 150, "18:00"),
                ("Local cooking class", "food", 2600, 180, "11:00"),
                ("City highlights tour", "sightseeing", 1700, 240, "09:30"),
                ("Art and craft museum", "museum", 700, 120, "14:00"),
                ("Local market walk", "culture", 800, 120, "16:30")],
}
# Only used when a city's pool is short (no tags, unknown city), so tagged cities' picks never change.
EXTRA_GENERAL = [("Sunset viewpoint photo walk", "sightseeing", 1100, 120, "17:00")]
ACTIVITIES_PER_DAY = 6
INTEREST_WORDS = {  # what a traveller says -> activity categories it matches
    "beach": {"beach", "cruise"}, "beaches": {"beach", "cruise"}, "sea": {"beach", "cruise"},
    "water": {"beach", "cruise"}, "food": {"food"}, "foodie": {"food"}, "cuisine": {"food"},
    "history": {"heritage", "museum"}, "heritage": {"heritage", "museum"}, "culture": {"culture", "heritage", "museum"},
    "museum": {"museum"}, "museums": {"museum"}, "art": {"museum"}, "trek": {"trek"}, "trekking": {"trek"},
    "hiking": {"trek"}, "hike": {"trek"}, "mountains": {"trek", "sightseeing"}, "nature": {"trek", "sightseeing"},
    "adventure": {"adventure", "trek"}, "nightlife": {"nightlife", "food"}, "party": {"nightlife"},
    "music": {"nightlife"}, "sightseeing": {"sightseeing"}, "cruise": {"cruise"}, "shopping": {"culture"},
}


# ------------------------------------------------------------------ cities
def canonical(name: str) -> str:
    """Normalise a city name ('bombay', ' goa ') to the name stored in the database."""
    key = " ".join(str(name).split()).lower()
    if key in ALIASES:
        return ALIASES[key]
    if key in _BY_LOWER:
        return _BY_LOWER[key]
    return key.title()


def _hash(s: str) -> int:
    return int(hashlib.sha256(s.encode()).hexdigest(), 16)


def city_info(name: str) -> dict:
    name = canonical(name)
    if name in CITIES:
        country, code, lat, lon, cost, tags = CITIES[name]
        return {"name": name, "country": country, "code": code, "lat": lat, "lon": lon,
                "cost_index": cost, "tags": tags, "known": True}
    letters = re.sub(r"[^A-Za-z]", "", name).upper() or "XXX"
    # 3 letters + 12 hex digits (48 bits) of the full name: "San Antonio" and "Santa Fe" (both "SAN")
    # get different ids, even when someone hunts for a collision. Known cities keep 3-letter codes.
    return {"name": name, "country": "India", "code": (letters + "XXX")[:3] + f"{_hash(name) % 16**12:012X}",
            "lat": None, "lon": None, "cost_index": 1.0, "tags": (), "known": False}


def distance_km(a: str, b: str) -> float:
    """Great-circle distance; unknown cities get a stable domestic-range distance."""
    ca, cb = city_info(a), city_info(b)
    if ca["lat"] is None or cb["lat"] is None:
        return float(350 + _hash("|".join(sorted((ca["name"], cb["name"])))) % 1450)
    p1, p2 = math.radians(ca["lat"]), math.radians(cb["lat"])
    dp, dl = p2 - p1, math.radians(cb["lon"] - ca["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return max(150.0, 2 * 6371 * math.asin(math.sqrt(h)))


def is_domestic(a: str, b: str) -> bool:
    return city_info(a)["country"] == "India" and city_info(b)["country"] == "India"


# ------------------------------------------------------------------ helpers
def _ymd(d: str) -> str:
    return d.replace("-", "")


def _plus_minutes(hhmm: str, minutes: int) -> tuple[str, int]:
    h, m = map(int, hhmm.split(":"))
    total = h * 60 + m + minutes
    return f"{(total // 60) % 24:02d}:{total % 60:02d}", total // (24 * 60)


def _insert(conn: sqlite3.Connection, items: list[tuple]) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO inventory (id, kind, provider, origin, destination, depart_date, arrive_date, "
        "price, seats, refundable, cancel_fee_pct, price_trend, details) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", items)


def _exists(conn, sql: str, args: tuple) -> bool:
    return conn.execute(sql, args).fetchone() is not None


# --------------------------------------------------------------- generators
def ensure_transport(conn: sqlite3.Connection, origin: str, destination: str, day: str) -> None:
    """Flights (and trains on shorter Indian routes) for one route and date."""
    origin, destination = canonical(origin), canonical(destination)
    if origin.lower() == destination.lower():
        return
    if _exists(conn, "SELECT 1 FROM inventory WHERE kind IN ('flight','train') AND lower(origin)=lower(?) "
                     "AND lower(destination)=lower(?) AND depart_date=?", (origin, destination, day)):
        return
    o, d = city_info(origin), city_info(destination)
    km = distance_km(origin, destination)
    domestic = is_domestic(origin, destination)
    items = []

    rng = random.Random(f"{origin}|{destination}|{day}|flight")
    base = (1800 + 3.2 * km) if domestic else (6000 + 4.5 * km)
    carriers = CARRIERS if domestic else INTL_CARRIERS
    n = rng.choice([4, 5])
    slots = sorted(rng.sample(DEPARTURES[:4], 2) + rng.sample(DEPARTURES[4:], n - 2))
    for k, dep in enumerate(slots, 1):
        flex = rng.random() < 0.5
        stops = 0 if km < 2500 else rng.choice([0, 1, 1])
        duration = int(45 + km / 12 + stops * 85 + rng.randint(-10, 20))
        duration = max(55, duration - duration % 5)
        arr, plus = _plus_minutes(dep, duration)
        price = round(base * rng.uniform(0.8, 1.2) * (1.12 if flex else 1.0), -1)
        fee = rng.choice([10, 15, 20, 25]) if flex else 100
        arrive_day = str(date.fromisoformat(day) + timedelta(days=plus))
        details = {"carrier": rng.choice(carriers), "departure_time": dep, "arrival_time": arr,
                   "duration_min": duration, "stops": stops, "fare": "Flex" if flex else "Saver",
                   "from_code": o["code"], "to_code": d["code"]}
        items.append((f"FL-{o['code']}-{d['code']}-{_ymd(day)}-{k}", "flight", details["carrier"], origin,
                      destination, day, arrive_day, price, rng.randint(2, 30), int(flex), fee,
                      rng.randint(5, 30), json.dumps(details)))

    if domestic and km < 1500:
        rng = random.Random(f"{origin}|{destination}|{day}|train")
        for k in range(1, rng.choice([1, 2]) + 1):
            dep = rng.choice(["16:35", "18:10", "19:45", "21:20", "22:40"])
            duration = int(km / 55 * 60) + rng.randint(-30, 60)
            duration = max(180, duration - duration % 5)
            arr, plus = _plus_minutes(dep, duration)
            name = rng.choice(TRAINS)
            details = {"carrier": name, "departure_time": dep, "arrival_time": arr, "duration_min": duration,
                       "stops": rng.randint(3, 9), "fare": "3A sleeper", "overnight": plus > 0,
                       "from_code": o["code"], "to_code": d["code"]}
            items.append((f"TR-{o['code']}-{d['code']}-{_ymd(day)}-{k}", "train", name, origin, destination, day,
                          str(date.fromisoformat(day) + timedelta(days=plus)),
                          round(max(450, 0.9 * km * rng.uniform(0.85, 1.15)), -1), rng.randint(10, 60), 1, 10,
                          rng.randint(3, 10), json.dumps(details)))
    _insert(conn, items)


def ensure_stays(conn: sqlite3.Connection, city: str, check_in: str, check_out: str) -> None:
    """Five stays covering exactly [check_in, check_out]. Price = whole stay."""
    city = canonical(city)
    nights = (date.fromisoformat(check_out) - date.fromisoformat(check_in)).days
    if nights <= 0:
        return
    if _exists(conn, "SELECT 1 FROM inventory WHERE kind='hotel' AND lower(destination)=lower(?) "
                     "AND depart_date=? AND arrive_date=?", (city, check_in, check_out)):
        return
    c = city_info(city)
    rng = random.Random(f"{city}|{check_in}|{check_out}|stay")
    areas = [a for t in c["tags"] for a in AREAS.get(t, [])] + ["City Centre", "Airport Road", "Market District"]
    names = rng.sample([f"{a} {b}" for a in HOTEL_A for b in HOTEL_B], len(STAY_TIERS))
    items = []
    for k, (tier, name) in enumerate(zip(STAY_TIERS, names), 1):
        base, (lo, hi), p_ref = TIERS[tier]
        nightly = round(base * c["cost_index"] * rng.uniform(0.85, 1.2), -1)
        refundable = rng.random() < p_ref
        details = {"name": name, "area": rng.choice(areas), "tier": tier, "rating": round(rng.uniform(lo, hi), 1),
                   "nightly_price": nightly, "nights": nights, "check_in_time": "14:00", "check_out_time": "11:00"}
        items.append((f"ST-{c['code']}-{_ymd(check_in)}-{_ymd(check_out)}-{k}", "hotel", name, None, city,
                      check_in, check_out, round(nightly * nights, 2), rng.randint(2, 12), int(refundable),
                      0 if refundable else 100, rng.randint(4, 15), json.dumps(details)))
    _insert(conn, items)


def ensure_activities(conn: sqlite3.Connection, city: str, day: str) -> None:
    """Six activities in a city on one date, chosen by the city's tags."""
    city = canonical(city)
    if _exists(conn, "SELECT 1 FROM inventory WHERE kind='activity' AND lower(destination)=lower(?) "
                     "AND depart_date=?", (city, day)):
        return
    c = city_info(city)
    rng = random.Random(f"{city}|{day}|activity")
    pool = [a for t in c["tags"] for a in ACTIVITIES.get(t, [])]
    pool += [a for a in ACTIVITIES["general"] if a not in pool]
    if len(pool) < ACTIVITIES_PER_DAY:
        pool += EXTRA_GENERAL[:ACTIVITIES_PER_DAY - len(pool)]
    picks = pool[:4] + rng.sample(pool[4:], min(2, len(pool[4:]))) if len(pool) > 6 else pool[:6]
    items = []
    for k, (name, category, base, duration, start) in enumerate(picks, 1):
        price = round(min(6000, max(500, base * c["cost_index"] * rng.uniform(0.85, 1.15))), -1)
        refundable = rng.random() < 0.7
        details = {"name": name, "category": category, "start_time": start, "duration_min": duration}
        items.append((f"AC-{c['code']}-{_ymd(day)}-{k}", "activity", name, None, city, day, day, price,
                      rng.randint(3, 25), int(refundable), 10 if refundable else 100, rng.randint(0, 10),
                      json.dumps(details)))
    _insert(conn, items)


def _minutes(day: str, hhmm) -> int | None:
    try:
        h, m = (int(x) for x in str(hhmm).split(":"))
        return date.fromisoformat(day).toordinal() * 1440 + h * 60 + m
    except (TypeError, ValueError):
        return None


def _start_day_pairs(conn: sqlite3.Connection, trip: dict, start: date, end: date) -> bool:
    """Does some outbound leaving on the start date land by the end date with 2 h to spare
    before some return leaving on the end date?"""
    o, d = canonical(trip["origin"]), canonical(trip["destination"])
    try:
        mode = (json.loads(trip.get("preferences") or "{}") or {}).get("transport")
    except (TypeError, ValueError, AttributeError):
        mode = None
    try:
        refundable = bool((json.loads(trip.get("preferences") or "{}") or {}).get("refundable_only"))
    except (TypeError, ValueError, AttributeError):
        refundable = False
    kinds = "('flight')" if mode == "flight" else "('train')" if mode == "train" else "('flight','train')"
    q = (f"SELECT depart_date, arrive_date, details FROM inventory WHERE kind IN {kinds} AND seats>0 "
         + ("AND refundable=1 " if refundable else "") +
         "AND lower(origin)=lower(?) AND lower(destination)=lower(?) AND depart_date=?")
    def details(raw) -> dict:
        try:
            d = json.loads(raw or "{}")
        except ValueError:
            return {}
        return d if isinstance(d, dict) else {}

    landed = [(arr, details(det).get("arrival_time")) for _, arr, det in conn.execute(q, (o, d, str(start))).fetchall()
              if arr <= str(end)]
    if not landed:
        return False
    arrivals = [_minutes(a, t) for a, t in landed]
    departures = [_minutes(dep, details(det).get("departure_time"))
                  for dep, _, det in conn.execute(q, (d, o, str(end))).fetchall()]
    if not departures or None in arrivals or None in departures:
        return True  # unknown times (hand-written data): don't second-guess, keep the old behaviour
    return min(arrivals) + 120 <= max(departures)


def ensure_trip(conn: sqlite3.Connection, trip: dict) -> None:
    """Make sure the market covers a trip: both legs, a stay and activities for each day."""
    start, end = date.fromisoformat(trip["start_date"]), date.fromisoformat(trip["end_date"])
    ensure_transport(conn, trip["origin"], trip["destination"], str(start))
    ensure_transport(conn, trip["destination"], trip["origin"], str(end))
    # Long-haul on a short trip: if nothing leaving on the start date lands in time to catch any
    # return (2 h turnaround), offer the previous day's departures too.
    if not _start_day_pairs(conn, trip, start, end):
        ensure_transport(conn, trip["origin"], trip["destination"], str(start - timedelta(days=1)))
    if trip.get("needs_hotel", 1):
        ensure_stays(conn, trip["destination"], str(start), str(max(end, start + timedelta(days=1))))
    for k in range((end - start).days + 1):  # every day; trips are capped at 60 days
        ensure_activities(conn, trip["destination"], str(start + timedelta(days=k)))
