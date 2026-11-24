"""The five deterministic business tools.

Both paths (rules and AI) call exactly these functions, so every decision that
costs money or affects safety is made here, in plain Python that can be tested.

Rules for every tool in this file:
- Inputs are plain JSON-style values (str, int, float, list, dict), because an
  AI model calls these functions too and it can only send JSON.
- Outputs are plain dicts that `json.dumps` can serialise (no sets, no
  dataclasses), so they can go straight back to the AI or to the web page.
- Be lenient with inputs: an AI may send "12" instead of 12, leave out
  `un_number`, or write "lyon" instead of "Lyon".

The formulas are explained in docs/logic-and-formulas.md.
"""

from __future__ import annotations

import hashlib
import json
import math
import re

from agent.data import (
    AVG_TRUCK_SPEED_KMH,
    CARRIERS,
    CITIES,
    CITY_ALIASES,
    COST_WEIGHT,
    CUSTOMS_FEE_EUR,
    DANGEROUS_GOODS,
    DEFAULT_PALLET_WEIGHT_KG,
    DG_SURCHARGE_RATE,
    EU_COUNTRIES,
    FOOD_KEYWORDS,
    LOADING_METERS_PER_PALLET,
    MAX_DRIVING_HOURS_PER_DAY,
    RELIABILITY_WEIGHT,
    ROAD_FACTOR,
    VEHICLES,
)

EARTH_RADIUS_KM = 6371.0

# "UN1263", "UN 1263" or just "1263" (after upper-casing).
#   ^          start of the text
#   (?:UN)?    an optional "UN" prefix (?: means "group, but do not capture")
#   \s*        optional spaces
#   (\d{4})    exactly four digits -> captured as group 1
#   $          end of the text
UN_NUMBER_PATTERN = re.compile(r"^(?:UN)?\s*(\d{4})$")

# UN numbers written inside free text: "UN1263" or "UN 1263" -> group 1 = digits.
UN_IN_TEXT_PATTERN = re.compile(r"\bUN\s?(\d{4})\b", re.IGNORECASE)

# Values an AI sometimes sends when it means "no UN number".
EMPTY_VALUES = {"", "NONE", "NULL", "N/A", "NA", "-"}

# Sanity limits. Real loads are far below them; they stop absurd input
# (e.g. a 400-digit pallet count) from crashing the maths.
MAX_PALLETS = 10_000
MAX_WEIGHT_KG = 1_000_000

DEADLINE_TOO_SOON_MESSAGE = ("That deadline is today or in the past. "
                             "Please give a deadline at least 1 day from today.")


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def resolve_city(name) -> str | None:
    """Return the canonical city name (as in CITIES), or None if unknown.

    Matching ignores upper/lower case and extra spaces, then falls back to
    other spellings in CITY_ALIASES (e.g. "münchen" -> "Munich").
    """
    if not isinstance(name, str):
        return None
    wanted = " ".join(name.strip().lower().split())  # trim and collapse spaces
    for city in CITIES:
        if city.lower() == wanted:
            return city
    return CITY_ALIASES.get(wanted)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line distance in km between two points on the Earth.

    Haversine formula:
        a = sin²(Δlat/2) + cos(lat1)·cos(lat2)·sin²(Δlon/2)
        distance = 2·R·asin(√a)
    The trigonometry functions work in radians, so degrees are converted first.
    """
    lat1_rad = math.radians(lat1)
    lat2_rad = math.radians(lat2)
    delta_lat = math.radians(lat2 - lat1)
    delta_lon = math.radians(lon2 - lon1)
    a = (math.sin(delta_lat / 2) ** 2
         + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(delta_lon / 2) ** 2)
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def normalize_un_number(value) -> str | None:
    """Turn "UN1263", "un 1263", "1263" or 1263 into "UN1263"; else None."""
    if value is None:
        return None
    text = str(value).strip().upper()
    match = UN_NUMBER_PATTERN.match(text)
    if match is None:
        return None
    return "UN" + match.group(1)


def mentions_keyword(text: str, keyword: str) -> bool:
    """True if `keyword` appears in `text` as a whole word (plural allowed).

    The pattern is  \\b keyword (s|es)? \\b  where \\b means "word boundary":
    - "paint" matches "paint" and "paints", but NOT "paintbrushes"
    - "rice" does not match "price"
    - "firework" matches "fireworks", "tomato" matches "tomatoes"
    """
    pattern = r"\b" + re.escape(keyword.lower()) + r"(?:s|es)?\b"
    return re.search(pattern, str(text).lower()) is not None


def _keyword_un_numbers(description: str) -> list[str]:
    """Every UN number whose keywords appear in the description, table order."""
    found = []
    for code, goods in DANGEROUS_GOODS.items():
        if any(mentions_keyword(description, kw) for kw in goods["keywords"]):
            found.append(code)
    return found


def _to_int(value) -> int:
    """Read a whole number leniently ("12", 12.0, 12 -> 12). Bad input -> 0."""
    if isinstance(value, int):
        return max(0, value)  # Python ints can be huge; plan_vehicles limits them
    try:
        number = int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):  # OverflowError: "1e400" is infinite
        return 0
    return max(0, number)  # a negative pallet count makes no sense


def _to_float_or_none(value) -> float | None:
    """Read a weight leniently. Missing or unreadable -> None (unknown).

    A number too big for a float becomes infinity, so the caller can reject it
    instead of crashing.
    """
    if value is None or value == "":
        return None
    try:
        if isinstance(value, str):
            return float(value.replace(",", "").strip())
        return float(value)
    except OverflowError:
        return math.inf
    except (TypeError, ValueError):
        return None


def _read_deadline(value) -> tuple[int | None, str | None]:
    """Read deadline_days. Returns (days, error message or None).

    No deadline (None or "") is fine. A deadline must be a whole number of
    days and at least 1: no truck can deliver today or in the past.
    """
    if value is None or value == "":
        return None, None
    if isinstance(value, int):
        days = value
    else:
        try:
            days = int(float(str(value).strip()))
        except (TypeError, ValueError, OverflowError):
            return None, f"deadline_days must be a whole number of days, not '{value}'."
    if days <= 0:
        return None, DEADLINE_TOO_SOON_MESSAGE
    return days, None


def _to_bool(value) -> bool:
    """Read a yes/no flag leniently: True, "true", "yes", 1 -> True."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def _clean_items(items) -> list[dict]:
    """Bring cargo lines into one predictable shape.

    Each line becomes {"description", "pallets", "un_number", "is_food"}.
    A UN number that cannot be normalised is kept as typed (upper-cased), so
    the dangerous-goods check can flag it as unknown instead of ignoring it.
    """
    cleaned = []
    for item in items or []:
        if not isinstance(item, dict):
            continue  # skip anything that is not a cargo line
        raw_un = item.get("un_number")
        un_number = normalize_un_number(raw_un)
        if un_number is None and raw_un is not None:
            raw_text = str(raw_un).strip().upper()
            if raw_text not in EMPTY_VALUES:
                un_number = raw_text
        cleaned.append({
            "description": str(item.get("description") or "").strip(),
            "pallets": _to_int(item.get("pallets")),
            "un_number": un_number,
            "is_food": _to_bool(item.get("is_food", False)),
        })
    return cleaned


def _road_distance_km(origin_city: str, destination_city: str) -> float:
    """Road distance between two known cities (unrounded).

    Roads are not straight, so the straight line is multiplied by ROAD_FACTOR.
    """
    _, lat1, lon1 = CITIES[origin_city]
    _, lat2, lon2 = CITIES[destination_city]
    return haversine_km(lat1, lon1, lat2, lon2) * ROAD_FACTOR


def _plural(count: int, word: str) -> str:
    """"1 pallet", "12 pallets" — small helper for readable messages."""
    if count == 1:
        return f"{count} {word}"
    return f"{count} {word}s"


# --------------------------------------------------------------------------
# Tool 1: route
# --------------------------------------------------------------------------

def lookup_route(origin: str, destination: str) -> dict:
    """Distance, driving time, transit days and customs for a city pair."""
    known_cities = sorted(CITIES)
    origin_city = resolve_city(origin)
    destination_city = resolve_city(destination)

    if origin_city is None:
        return {"ok": False, "error": f"Unknown origin city: '{origin}'.",
                "known_cities": known_cities}
    if destination_city is None:
        return {"ok": False, "error": f"Unknown destination city: '{destination}'.",
                "known_cities": known_cities}
    if origin_city == destination_city:
        return {"ok": False,
                "error": f"Origin and destination are the same city ({origin_city}).",
                "known_cities": known_cities}

    distance_km = _road_distance_km(origin_city, destination_city)
    drive_hours = distance_km / AVG_TRUCK_SPEED_KMH
    # A driver may drive 9 hours a day, and every trip takes at least 1 day.
    # Use the unrounded hours so rounding can never change the day count.
    transit_days = max(1, math.ceil(drive_hours / MAX_DRIVING_HOURS_PER_DAY))

    origin_country = CITIES[origin_city][0]
    destination_country = CITIES[destination_city][0]
    # Customs: the countries differ AND at least one is outside the EU.
    customs_required = (
        origin_country != destination_country
        and (origin_country not in EU_COUNTRIES or destination_country not in EU_COUNTRIES)
    )

    return {
        "ok": True,
        "origin": origin_city,
        "destination": destination_city,
        "origin_country": origin_country,
        "destination_country": destination_country,
        "distance_km": round(distance_km, 1),   # rounded for display only
        "drive_hours": round(drive_hours, 1),   # rounded for display only
        "transit_days": transit_days,
        "customs_required": customs_required,
    }


# --------------------------------------------------------------------------
# Tool 2: dangerous goods
# --------------------------------------------------------------------------

def _classify_line(item: dict) -> dict:
    """Find the UN number, ADR class and food flag for one cargo line."""
    description = item["description"]
    un_number = item["un_number"]

    # No UN number given: use the first dangerous good named in the description.
    if un_number is None:
        keyword_codes = _keyword_un_numbers(description)
        if keyword_codes:
            un_number = keyword_codes[0]

    goods = DANGEROUS_GOODS.get(un_number) if un_number else None
    is_food = item["is_food"] or any(mentions_keyword(description, kw) for kw in FOOD_KEYWORDS)

    return {
        "description": description,
        "pallets": item["pallets"],
        "un_number": un_number,
        "name": goods["name"] if goods else None,
        "class": goods["class"] if goods else None,
        "is_food": is_food,
    }


def _un_mismatch_reason(line: dict) -> str | None:
    """Explain a clash between a given UN number and the words of the line.

    Example: "pesticide" with UN1263. The customer typed a UN number for paint,
    but the description names a pesticide (UN2588). One of the two is wrong,
    and trusting the number alone could hide a toxic load. Returns None when
    there is no clash.
    """
    keyword_codes = _keyword_un_numbers(line["description"])
    if not keyword_codes or line["un_number"] in keyword_codes:
        return None  # the description names no dangerous good, or agrees
    named = keyword_codes[0]
    return (f"{line['un_number']} ({line['name']}) does not match the description "
            f"'{line['description']}' ({named})")


def check_dangerous_goods(items: list[dict]) -> dict:
    """Classify every cargo line and apply the safety rules in fixed order.

    The first rule that matches decides the verdict:
      1. any class 7 (radioactive)                        -> needs_review
      2. any UN number not in our table                   -> needs_review
      3. a UN number that contradicts the description     -> needs_review
      4. class 1 together with another DG                 -> rejected
      5. class 6.1 together with food                     -> rejected
      6. otherwise                                        -> ok
    """
    lines = [_classify_line(item) for item in _clean_items(items)]
    dg_lines = [line for line in lines if line["un_number"] is not None]
    classes = [line["class"] for line in dg_lines]
    has_food = any(line["is_food"] for line in lines)
    # Rule 3 only looks at UN numbers we know (unknown ones are rule 2).
    mismatches = [_un_mismatch_reason(line) for line in dg_lines if line["class"] is not None]
    mismatches = [reason for reason in mismatches if reason is not None]

    # First explain what we found on each dangerous line.
    reasons = []
    for line in dg_lines:
        if line["class"] is None:
            reasons.append(f"'{line['description']}' has UN number {line['un_number']}, "
                           "which is not in our dangerous-goods table.")
        else:
            reasons.append(f"'{line['description']}' is {line['un_number']} {line['name']} "
                           f"(class {line['class']}).")

    # Then apply the rules, in priority order.
    if "7" in classes:
        verdict = "needs_review"
        reasons.append("Radioactive material (class 7) must be checked by a "
                       "dangerous-goods specialist.")
    elif None in classes:
        verdict = "needs_review"
        reasons.append("An unknown UN number must be classified by a "
                       "dangerous-goods specialist.")
    elif mismatches:
        verdict = "needs_review"
        for reason in mismatches:
            reasons.append(reason + ": a dangerous-goods specialist must check it.")
    elif "1" in classes and any(c != "1" for c in classes):
        verdict = "rejected"
        reasons.append("Explosives (class 1) may not travel together with other "
                       "dangerous goods (ADR 7.5.2, simplified).")
    elif "6.1" in classes and has_food:
        verdict = "rejected"
        reasons.append("Toxic goods (class 6.1) may not travel together with food "
                       "(ADR 7.5.4, simplified).")
    elif dg_lines:
        verdict = "ok"
        reasons.append("Dangerous goods can travel together: ADR-certified carrier "
                       "and 15% surcharge required.")
    else:
        verdict = "ok"
        reasons.append("No dangerous goods found.")

    return {
        "verdict": verdict,
        "has_dangerous_goods": bool(dg_lines),
        "adr_required": bool(dg_lines),
        "items": lines,
        "reasons": reasons,
    }


def hazard_words_in_text(text: str) -> dict:
    """Scan free text for anything safety-relevant, wherever it appears.

    Used as a safety net: a parser can miss a word, but this scan reads the
    whole text. Returns
        {"dangerous_goods": [{"keyword": "paint", "un_number": "UN1263"}, ...],
         "un_numbers": ["UN1263", ...],
         "food_words": ["cheese", ...]}
    in the order of the tables in data.py (UN numbers in text order), without
    duplicates.
    """
    text = str(text or "")
    dangerous_goods = []
    for code, goods in DANGEROUS_GOODS.items():
        for keyword in goods["keywords"]:
            if mentions_keyword(text, keyword):
                dangerous_goods.append({"keyword": keyword, "un_number": code})

    un_numbers = []
    for match in UN_IN_TEXT_PATTERN.finditer(text):
        un_number = "UN" + match.group(1)
        if un_number not in un_numbers:
            un_numbers.append(un_number)

    food_words = [kw for kw in FOOD_KEYWORDS if mentions_keyword(text, kw)]
    return {"dangerous_goods": dangerous_goods, "un_numbers": un_numbers,
            "food_words": food_words}


def unmatched_hazard_words(text: str, items: list[dict]) -> list[str]:
    """Safety-relevant words in `text` that no cargo line accounts for.

    - a dangerous-goods keyword counts as matched if some line's description
      contains it ("paint" -> "20-litre paint tins")
    - a UN number counts as matched if some line carries that UN number
    - food words only matter when the text also mentions a dangerous good,
      because food is only a risk next to toxic goods; then each food word
      must appear in some line's description

    An empty list means every hazard word is tied to a cargo line.
    """
    found = hazard_words_in_text(text)
    cleaned = _clean_items(items)
    descriptions = [item["description"] for item in cleaned]
    given_un_numbers = [item["un_number"] for item in cleaned]

    unmatched = []
    for entry in found["dangerous_goods"]:
        if not any(mentions_keyword(d, entry["keyword"]) for d in descriptions):
            unmatched.append(entry["keyword"])
    for un_number in found["un_numbers"]:
        if un_number not in given_un_numbers:
            unmatched.append(un_number)
    if found["dangerous_goods"] or found["un_numbers"]:
        for word in found["food_words"]:
            if not any(mentions_keyword(d, word) for d in descriptions):
                unmatched.append(word)
    return unmatched


# --------------------------------------------------------------------------
# Tool 3: vehicles
# --------------------------------------------------------------------------

def plan_vehicles(items: list[dict], total_weight_kg: float | None = None) -> dict:
    """Pick the smallest vehicle that fits both the pallets and the weight."""
    cleaned = _clean_items(items)
    total_pallets = sum(item["pallets"] for item in cleaned)
    if total_pallets < 1:
        return {"ok": False, "error": "No pallets to ship: please give the number of pallets."}
    if total_pallets > MAX_PALLETS:
        return {"ok": False, "error": f"{total_pallets:,} pallets is more than we can plan "
                                      f"(at most {MAX_PALLETS:,}). Please check the number."}

    weight = _to_float_or_none(total_weight_kg)
    weight_assumed = weight is None or weight == 0  # 0 or missing = "not given"
    if weight_assumed:
        weight = float(total_pallets * DEFAULT_PALLET_WEIGHT_KG)
    elif not math.isfinite(weight) or weight < 0 or weight > MAX_WEIGHT_KG:
        # isfinite() is False for "infinity" and "not a number".
        return {"ok": False, "error": f"A weight of {total_weight_kg} kg is not plausible "
                                      f"(it must be between 0 and {MAX_WEIGHT_KG:,} kg)."}

    # One EUR pallet uses 0.4 m of trailer length (see data.py).
    loading_meters = round(total_pallets * LOADING_METERS_PER_PALLET, 2)

    # VEHICLES is sorted smallest first, so the first one that fits is the smallest.
    chosen = None
    for vehicle in VEHICLES:
        if total_pallets <= vehicle["max_pallets"] and weight <= vehicle["max_weight_kg"]:
            chosen = vehicle
            break

    if chosen is not None:
        vehicle_count = 1
    else:
        # Too much for one truck: use several of the biggest vehicle.
        chosen = VEHICLES[-1]
        vehicle_count = math.ceil(max(total_pallets / chosen["max_pallets"],
                                      weight / chosen["max_weight_kg"]))

    return {
        "ok": True,
        "total_pallets": total_pallets,
        "total_weight_kg": round(weight, 1),
        "weight_assumed": weight_assumed,
        "loading_meters": loading_meters,
        "vehicle_type": chosen["type"],
        "vehicle_label": chosen["label"],
        "vehicle_count": vehicle_count,
        "rate_per_km": chosen["rate_per_km"],
    }


# --------------------------------------------------------------------------
# Tool 4: carriers
# --------------------------------------------------------------------------

def _exclusion_reason(carrier: dict, route: dict, vehicles: dict, dg: dict,
                      deadline_days: int | None) -> str | None:
    """Return why a carrier cannot do this job, or None if it can.

    The checks run in a fixed order and the first failing one is reported.
    """
    for country in (route["origin_country"], route["destination_country"]):
        if country not in carrier["countries"]:
            return f"does not serve {country}"
    if vehicles["vehicle_type"] not in carrier["vehicles"]:
        return f"has no {vehicles['vehicle_label']}"
    if dg["adr_required"] and not carrier["adr_certified"]:
        return "not ADR-certified for dangerous goods"
    if route["customs_required"] and not carrier["customs_broker"]:
        return "cannot handle customs"
    if deadline_days is not None:
        eta_days = carrier["pickup_lead_days"] + route["transit_days"]
        if eta_days > deadline_days:
            return (f"too slow: arrives in {_plural(eta_days, 'day')}, "
                    f"deadline is {_plural(deadline_days, 'day')}")
    return None


def _price(carrier: dict, distance_km: float, vehicles: dict, adr_required: bool,
           customs_required: bool) -> dict:
    """Cost breakdown for one carrier (formulas in docs section 5)."""
    count = vehicles["vehicle_count"]
    base_fees = carrier["base_fee_eur"] * count
    distance_charge = distance_km * vehicles["rate_per_km"] * carrier["price_factor"] * count
    transport = base_fees + distance_charge
    dg_surcharge = transport * DG_SURCHARGE_RATE if adr_required else 0.0
    customs_fee = CUSTOMS_FEE_EUR if customs_required else 0.0
    total = transport + dg_surcharge + customs_fee
    return {
        "base_fees": round(base_fees, 2),
        "distance_charge": round(distance_charge, 2),
        "dg_surcharge": round(dg_surcharge, 2),
        "customs_fee": round(customs_fee, 2),
        "total": round(total, 2),
    }


def _rank_carriers(route: dict, vehicles: dict, dg: dict,
                   deadline_days: int | None) -> tuple[list[dict], list[dict]]:
    """Filter, price and score all carriers. Returns (candidates, excluded)."""
    # Use the unrounded distance for money; the rounded one is for display.
    distance_km = _road_distance_km(route["origin"], route["destination"])

    candidates = []
    excluded = []
    for carrier in CARRIERS:
        reason = _exclusion_reason(carrier, route, vehicles, dg, deadline_days)
        if reason is not None:
            excluded.append({"name": carrier["name"], "reason": reason})
            continue
        breakdown = _price(carrier, distance_km, vehicles, dg["adr_required"],
                           route["customs_required"])
        candidates.append({
            "name": carrier["name"],
            "total_cost_eur": breakdown["total"],
            "cost_breakdown": breakdown,
            "eta_days": carrier["pickup_lead_days"] + route["transit_days"],
            "pickup_lead_days": carrier["pickup_lead_days"],
            "reliability": carrier["reliability"],
            "score": 0.0,  # filled in below, once we know the cheapest price
        })

    if candidates:
        cheapest = min(c["total_cost_eur"] for c in candidates)
        for candidate in candidates:
            # 1.0 for the cheapest carrier, smaller for more expensive ones.
            price_part = cheapest / candidate["total_cost_eur"]
            score = COST_WEIGHT * price_part + RELIABILITY_WEIGHT * candidate["reliability"]
            # Rounding avoids tiny floating-point differences deciding a "tie".
            candidate["score"] = round(score, 4)

    # Best first: highest score, then lower cost, then name A-Z.
    candidates.sort(key=lambda c: (-c["score"], c["total_cost_eur"], c["name"]))
    return candidates, excluded


def select_carrier(origin: str, destination: str, items: list[dict],
                   total_weight_kg: float | None = None,
                   deadline_days: int | None = None) -> dict:
    """Filter, price and score all carriers for this shipment."""
    route = lookup_route(origin, destination)
    if not route["ok"]:
        return {"ok": False, "error": route["error"], "route": route}

    dg = check_dangerous_goods(items)
    if dg["verdict"] != "ok":
        return {"ok": False,
                "error": f"Dangerous-goods check did not pass ({dg['verdict']}): "
                         + " ".join(dg["reasons"]),
                "route": route, "dangerous_goods": dg}

    vehicles = plan_vehicles(items, total_weight_kg)
    if not vehicles["ok"]:
        return {"ok": False, "error": vehicles["error"], "route": route,
                "vehicles": vehicles, "dangerous_goods": dg}

    deadline, deadline_error = _read_deadline(deadline_days)
    if deadline_error:
        return {"ok": False, "error": deadline_error, "route": route,
                "vehicles": vehicles, "dangerous_goods": dg}

    candidates, excluded = _rank_carriers(route, vehicles, dg, deadline)
    return {
        "ok": True,
        "selected": candidates[0] if candidates else None,
        "candidates": candidates,
        "excluded": excluded,
        "route": route,
        "vehicles": vehicles,
        "dangerous_goods": dg,
    }


def no_carrier_message(excluded: list[dict]) -> str:
    """Explain in one sentence why every carrier was excluded."""
    parts = [f"{entry['name']}: {entry['reason']}" for entry in excluded]
    return "No carrier can take this shipment. " + "; ".join(parts) + "."


# --------------------------------------------------------------------------
# Tool 5: the guardrail that creates the order
# --------------------------------------------------------------------------

def _freight_order_id(origin: str, destination: str, items: list[dict],
                      total_weight_kg: float, deadline_days: int | None,
                      carrier: str) -> str:
    """Same key fields -> same ID, so a repeated request cannot make two orders.

    The fields are written as JSON with sorted keys (a "canonical" form), hashed
    with SHA-1, and the first 8 hex characters become the ID.
    """
    key_fields = {
        "origin": origin,
        "destination": destination,
        "items": items,
        "total_weight_kg": total_weight_kg,
        "deadline_days": deadline_days,
        "carrier": carrier,
    }
    canonical = json.dumps(key_fields, sort_keys=True)
    digest = hashlib.sha1(canonical.encode("utf-8")).hexdigest()
    return "FO-" + digest[:8].upper()


def _result(status: str, message: str, freight_order: dict | None = None) -> dict:
    """The shape every create_freight_order answer has."""
    return {"status": status, "message": message, "freight_order": freight_order}


def create_freight_order(origin: str, destination: str, items: list[dict],
                         total_weight_kg: float | None = None,
                         deadline_days: int | None = None,
                         carrier_name: str | None = None) -> dict:
    """Re-check everything, then book the order. Never trusts earlier steps.

    Returns {"status", "message", "freight_order"}; freight_order is None
    unless the status is "planned".
    """
    # 1. Route
    route = lookup_route(origin, destination)
    if not route["ok"]:
        return _result("needs_info", route["error"] + " Known cities: "
                       + ", ".join(route["known_cities"]) + ".")

    # 2. Dangerous goods
    dg = check_dangerous_goods(items)
    if dg["verdict"] != "ok":
        return _result(dg["verdict"], " ".join(dg["reasons"]))

    # 3. Vehicles
    vehicles = plan_vehicles(items, total_weight_kg)
    if not vehicles["ok"]:
        return _result("needs_info", vehicles["error"])

    # 4. Deadline must be at least 1 day away
    deadline, deadline_error = _read_deadline(deadline_days)
    if deadline_error:
        return _result("needs_info", deadline_error)

    # 5. Carriers
    candidates, excluded = _rank_carriers(route, vehicles, dg, deadline)
    if not candidates:
        return _result("no_carrier", no_carrier_message(excluded))

    # 6. A specific carrier was requested: it must be a real, feasible one.
    if carrier_name:
        wanted = str(carrier_name).strip().lower()
        known_names = [carrier["name"] for carrier in CARRIERS]
        if wanted not in [name.lower() for name in known_names]:
            return _result("refused", f"Unknown carrier '{carrier_name}'. Known carriers: "
                           + ", ".join(known_names) + ".")
        for entry in excluded:
            if entry["name"].lower() == wanted:
                return _result("refused", f"Cannot book {entry['name']}: {entry['reason']}.")
        chosen = next(c for c in candidates if c["name"].lower() == wanted)
    else:
        chosen = candidates[0]  # best score

    order = {
        "id": _freight_order_id(route["origin"], route["destination"], _clean_items(items),
                                vehicles["total_weight_kg"], deadline, chosen["name"]),
        "origin": route["origin"],
        "destination": route["destination"],
        "distance_km": route["distance_km"],
        "transit_days": route["transit_days"],
        "pickup_in_days": chosen["pickup_lead_days"],
        "eta_days": chosen["eta_days"],
        "deadline_days": deadline,
        "vehicle_type": vehicles["vehicle_type"],
        "vehicle_label": vehicles["vehicle_label"],
        "vehicle_count": vehicles["vehicle_count"],
        "total_pallets": vehicles["total_pallets"],
        "total_weight_kg": vehicles["total_weight_kg"],
        "weight_assumed": vehicles["weight_assumed"],
        "loading_meters": vehicles["loading_meters"],
        "carrier": chosen["name"],
        "carrier_reliability": chosen["reliability"],
        "cost_eur": chosen["total_cost_eur"],
        "cost_breakdown": chosen["cost_breakdown"],
        "adr_required": dg["adr_required"],
        "dangerous_goods": [line for line in dg["items"] if line["un_number"] is not None],
        "customs_required": route["customs_required"],
    }
    message = (f"Planned: {_plural(order['total_pallets'], 'pallet')} "
               f"{order['origin']} → {order['destination']} with {order['carrier']}, "
               f"{order['cost_eur']:,.2f} EUR, arrives in {_plural(order['eta_days'], 'day')}.")
    return _result("planned", message, order)
