"""Unit tests for agent/tools.py.

Every formula from docs/logic-and-formulas.md has at least one example that
can be checked by hand (or with a pocket calculator).
"""

import hashlib
import json
import re

import pytest

from agent import tools
from agent.tools import (
    check_dangerous_goods,
    create_freight_order,
    haversine_km,
    lookup_route,
    normalize_un_number,
    plan_vehicles,
    resolve_city,
    select_carrier,
)


def bread(pallets=4):
    return {"description": "bread", "pallets": pallets, "un_number": None, "is_food": True}


def paint(pallets=12):
    return {"description": "paint", "pallets": pallets}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

class TestHelpers:
    def test_resolve_city_canonical_any_case(self):
        assert resolve_city("lyon") == "Lyon"
        assert resolve_city("  SAARBRÜCKEN ") == "Saarbrücken"
        assert resolve_city("st. ingbert") == "St. Ingbert"

    def test_resolve_city_aliases(self):
        assert resolve_city("Frankfurt am Main") == "Frankfurt"
        assert resolve_city("München") == "Munich"
        assert resolve_city("saarbruecken") == "Saarbrücken"

    def test_resolve_city_unknown(self):
        assert resolve_city("Madrid") is None
        assert resolve_city(None) is None

    def test_haversine_one_degree_on_equator(self):
        # One degree of longitude on the equator = 2·π·6371 / 360 ≈ 111.19 km.
        assert haversine_km(0, 0, 0, 1) == pytest.approx(111.19, abs=0.01)

    def test_haversine_same_point_is_zero(self):
        assert haversine_km(49.24, 6.99, 49.24, 6.99) == 0

    def test_haversine_saarbruecken_lyon(self):
        # Straight line ~419.2 km; × 1.25 road factor = 524.0 km.
        assert haversine_km(49.2402, 6.9969, 45.7640, 4.8357) == pytest.approx(419.2, abs=0.1)

    @pytest.mark.parametrize("raw", ["UN1263", "un1263", "UN 1263", "1263", 1263, " un 1263 "])
    def test_normalize_un_number(self, raw):
        assert normalize_un_number(raw) == "UN1263"

    @pytest.mark.parametrize("raw", [None, "", "paint", "UN12", "UN12345"])
    def test_normalize_un_number_invalid(self, raw):
        assert normalize_un_number(raw) is None


# --------------------------------------------------------------------------
# lookup_route
# --------------------------------------------------------------------------

class TestLookupRoute:
    def test_saarbruecken_lyon(self):
        route = lookup_route("Saarbrücken", "Lyon")
        assert route["ok"] is True
        assert route["origin_country"] == "DE"
        assert route["destination_country"] == "FR"
        assert route["distance_km"] == 524.0          # 419.2 km × 1.25
        assert route["drive_hours"] == 8.1            # 524.0 / 65
        assert route["transit_days"] == 1             # ceil(8.1 / 9) = 1
        assert route["customs_required"] is False     # both in the EU

    def test_long_route_takes_several_days(self):
        route = lookup_route("Berlin", "Lyon")
        assert route["distance_km"] == 1218.5
        assert route["drive_hours"] == 18.7
        assert route["transit_days"] == 3              # ceil(18.7 / 9) = ceil(2.08) = 3

    def test_lenient_city_names(self):
        route = lookup_route("frankfurt am main", "MÜNCHEN")
        assert route["origin"] == "Frankfurt"
        assert route["destination"] == "Munich"

    def test_customs_when_leaving_the_eu(self):
        assert lookup_route("Saarbrücken", "Zurich")["customs_required"] is True
        assert lookup_route("Zurich", "Munich")["customs_required"] is True

    def test_no_customs_inside_one_country_or_the_eu(self):
        assert lookup_route("Hamburg", "Munich")["customs_required"] is False
        assert lookup_route("Munich", "Vienna")["customs_required"] is False

    def test_unknown_city(self):
        route = lookup_route("Madrid", "Lyon")
        assert route["ok"] is False
        assert "Madrid" in route["error"]
        assert "Lyon" in route["known_cities"]

    def test_same_city(self):
        route = lookup_route("Lyon", "lyon")
        assert route["ok"] is False
        assert "same city" in route["error"]

    def test_output_is_json_serialisable(self):
        json.dumps(lookup_route("Saarbrücken", "Lyon"))


# --------------------------------------------------------------------------
# check_dangerous_goods
# --------------------------------------------------------------------------

class TestDangerousGoods:
    def test_no_dangerous_goods(self):
        result = check_dangerous_goods([bread()])
        assert result["verdict"] == "ok"
        assert result["has_dangerous_goods"] is False
        assert result["adr_required"] is False
        assert result["items"][0]["is_food"] is True
        assert result["reasons"] == ["No dangerous goods found."]

    def test_keyword_detection(self):
        result = check_dangerous_goods([paint()])
        line = result["items"][0]
        assert line["un_number"] == "UN1263"
        assert line["name"] == "Paint"
        assert line["class"] == "3"
        assert result["verdict"] == "ok"
        assert result["adr_required"] is True

    def test_un_number_is_normalised(self):
        result = check_dangerous_goods([{"description": "stuff", "pallets": 1, "un_number": "un 1203"}])
        assert result["items"][0]["un_number"] == "UN1203"
        assert result["items"][0]["name"] == "Petrol (gasoline)"

    def test_food_from_keyword_or_flag(self):
        result = check_dangerous_goods([
            {"description": "Cheese wheels", "pallets": 1},
            {"description": "mystery boxes", "pallets": 1, "is_food": True},
            {"description": "price tags", "pallets": 1},   # "rice" inside "price" is not food
        ])
        assert [line["is_food"] for line in result["items"]] == [True, True, False]

    # The rules, in priority order --------------------------------------

    def test_rule1_radioactive_needs_review_even_with_explosives(self):
        result = check_dangerous_goods([
            {"description": "radioactive samples", "pallets": 1},
            {"description": "fireworks", "pallets": 1},
            paint(1),
        ])
        assert result["verdict"] == "needs_review"
        assert "Radioactive" in result["reasons"][-1]

    def test_rule2_unknown_un_number_needs_review_even_with_explosives(self):
        result = check_dangerous_goods([
            {"description": "chemicals", "pallets": 1, "un_number": "UN9999"},
            {"description": "fireworks", "pallets": 1},
            paint(1),
        ])
        assert result["verdict"] == "needs_review"
        assert "unknown UN number" in result["reasons"][-1]

    def test_rule2_unreadable_un_number_needs_review(self):
        result = check_dangerous_goods([{"description": "x", "pallets": 1, "un_number": "UN12"}])
        assert result["verdict"] == "needs_review"

    def test_rule3_explosives_with_other_dangerous_goods_rejected(self):
        result = check_dangerous_goods([{"description": "fireworks", "pallets": 2}, paint(1)])
        assert result["verdict"] == "rejected"
        assert "Explosives" in result["reasons"][-1]

    def test_rule3_beats_rule4(self):
        result = check_dangerous_goods([
            {"description": "fireworks", "pallets": 1},
            {"description": "pesticide", "pallets": 1},
            bread(1),
        ])
        assert result["verdict"] == "rejected"
        assert "Explosives" in result["reasons"][-1]

    def test_explosives_alone_are_ok(self):
        result = check_dangerous_goods([{"description": "fireworks", "pallets": 2}])
        assert result["verdict"] == "ok"
        assert result["adr_required"] is True

    def test_rule4_toxic_with_food_rejected(self):
        result = check_dangerous_goods([{"description": "pesticide", "pallets": 2}, bread(3)])
        assert result["verdict"] == "rejected"
        assert "Toxic" in result["reasons"][-1]

    def test_rule5_other_combinations_ok(self):
        result = check_dangerous_goods([paint(2), bread(3)])
        assert result["verdict"] == "ok"
        assert result["adr_required"] is True

    def test_lenient_items(self):
        # No un_number, no is_food, pallets as text: still works.
        result = check_dangerous_goods([{"description": "paint", "pallets": "12"}])
        assert result["items"][0]["pallets"] == 12
        assert result["items"][0]["un_number"] == "UN1263"


# --------------------------------------------------------------------------
# plan_vehicles
# --------------------------------------------------------------------------

class TestPlanVehicles:
    def test_default_weight_and_loading_meters(self):
        result = plan_vehicles([paint(12)])
        assert result["total_pallets"] == 12
        assert result["total_weight_kg"] == 4800          # 12 × 400 kg
        assert result["weight_assumed"] is True
        assert result["loading_meters"] == 4.8           # 12 × 0.4 m

    def test_given_weight_is_used(self):
        result = plan_vehicles([paint(2)], total_weight_kg=500)
        assert result["total_weight_kg"] == 500
        assert result["weight_assumed"] is False

    @pytest.mark.parametrize("pallets, expected", [
        (6, "van"),
        (7, "rigid_truck"),
        (15, "rigid_truck"),
        (16, "semi_trailer"),
        (33, "semi_trailer"),
    ])
    def test_pallet_boundaries(self, pallets, expected):
        # A light load (1,000 kg) so only the pallet count decides.
        result = plan_vehicles([bread(pallets)], total_weight_kg=1000)
        assert result["vehicle_type"] == expected
        assert result["vehicle_count"] == 1

    def test_34_pallets_need_two_trailers(self):
        result = plan_vehicles([bread(34)], total_weight_kg=1000)
        assert result["vehicle_type"] == "semi_trailer"
        assert result["vehicle_count"] == 2               # ceil(34 / 33) = 2

    def test_weight_overrides_pallets(self):
        # 2 pallets would fit a van, but 1,500 kg is over the van's 1,200 kg.
        assert plan_vehicles([bread(2)], total_weight_kg=1500)["vehicle_type"] == "rigid_truck"
        # 2 pallets, 3,000 kg is over the rigid truck's 2,800 kg.
        assert plan_vehicles([bread(2)], total_weight_kg=3000)["vehicle_type"] == "semi_trailer"
        # 6 pallets with the default 400 kg each = 2,400 kg: too heavy for a van.
        assert plan_vehicles([bread(6)])["vehicle_type"] == "rigid_truck"

    def test_multi_trailer_count(self):
        # Pallets decide: ceil(70 / 33) = 3 (weight 28,000 kg needs only 2).
        assert plan_vehicles([bread(70)])["vehicle_count"] == 3
        # Weight decides: ceil(50,000 / 24,000) = 3 (10 pallets need only 1).
        assert plan_vehicles([bread(10)], total_weight_kg=50000)["vehicle_count"] == 3

    def test_pallets_summed_over_lines(self):
        result = plan_vehicles([paint(2), bread(3)], total_weight_kg=1000)
        assert result["total_pallets"] == 5
        assert result["vehicle_type"] == "van"
        assert result["rate_per_km"] == 0.85

    def test_zero_pallets_is_an_error(self):
        result = plan_vehicles([bread(0)])
        assert result["ok"] is False
        assert "pallets" in result["error"]
        assert plan_vehicles([])["ok"] is False


# --------------------------------------------------------------------------
# select_carrier
# --------------------------------------------------------------------------

def make_carrier(name, **overrides):
    """A test carrier that can do anything, unless told otherwise."""
    carrier = {
        "name": name,
        "countries": {"DE", "FR", "CH", "AT"},
        "vehicles": {"van", "rigid_truck", "semi_trailer"},
        "adr_certified": True,
        "customs_broker": True,
        "price_factor": 1.0,
        "base_fee_eur": 100.0,
        "reliability": 0.9,
        "pickup_lead_days": 0,
    }
    carrier.update(overrides)
    return carrier


class TestSelectCarrier:
    def test_prices_and_scores_by_hand(self):
        # Saarbrücken -> Lyon, 4 pallets of bread (1,600 kg) -> rigid truck at 1.20 EUR/km.
        result = select_carrier("Saarbrücken", "Lyon", [bread(4)])
        assert result["ok"] is True
        names = [c["name"] for c in result["candidates"]]
        assert names == ["EuroBudget Trans", "RheinFracht", "Saar Logistik"]

        cheapest = result["candidates"][0]
        # 80 + 524 km × 1.20 × 0.80 = 80 + 503.04 = 583.04
        assert cheapest["cost_breakdown"] == {
            "base_fees": 80.0, "distance_charge": 503.04,
            "dg_surcharge": 0.0, "customs_fee": 0.0, "total": 583.04,
        }
        assert cheapest["total_cost_eur"] == 583.04
        assert cheapest["eta_days"] == 3                 # 2 days lead + 1 day transit
        # Cheapest: 0.7 × 1.0 + 0.3 × 0.82 = 0.946
        assert cheapest["score"] == 0.946

        rhein = result["candidates"][1]
        # 100 + 524 × 1.20 × 0.90 = 665.92; score = 0.7 × 583.04/665.92 + 0.3 × 0.90
        assert rhein["total_cost_eur"] == 665.92
        assert rhein["score"] == pytest.approx(0.7 * 583.04 / 665.92 + 0.27, abs=0.0001)
        assert result["selected"]["name"] == "EuroBudget Trans"

    def test_dg_surcharge_15_percent(self):
        # 12 pallets of paint = 4,800 kg -> semi-trailer, only Saar Logistik is ADR + FR.
        result = select_carrier("Saarbrücken", "Lyon", [paint(12)])
        breakdown = result["selected"]["cost_breakdown"]
        assert result["selected"]["name"] == "Saar Logistik"
        assert breakdown["base_fees"] == 120.0
        assert breakdown["distance_charge"] == 838.4     # 524 × 1.60 × 1.00
        assert breakdown["dg_surcharge"] == 143.76       # (120 + 838.4) × 0.15
        assert breakdown["total"] == 1102.16

    def test_customs_fee_and_only_broker(self):
        result = select_carrier("Saarbrücken", "Zurich", [bread(4)])
        assert [c["name"] for c in result["candidates"]] == ["Alpen Express"]
        assert result["selected"]["cost_breakdown"]["customs_fee"] == 75.0

    def test_multiple_vehicles_multiply_the_fees(self):
        result = select_carrier("Saarbrücken", "Lyon", [bread(34)], total_weight_kg=1000)
        saar = next(c for c in result["candidates"] if c["name"] == "Saar Logistik")
        assert saar["cost_breakdown"]["base_fees"] == 240.0          # 120 × 2 trailers
        assert saar["cost_breakdown"]["distance_charge"] == 1676.8   # 524 × 1.60 × 2

    def test_exclusion_country(self):
        result = select_carrier("Saarbrücken", "Vienna", [bread(4)])
        reasons = {e["name"]: e["reason"] for e in result["excluded"]}
        assert reasons["Saar Logistik"] == "does not serve AT"

    def test_exclusion_vehicle(self):
        result = select_carrier("Saarbrücken", "Lyon", [bread(2)], total_weight_kg=500)  # van
        reasons = {e["name"]: e["reason"] for e in result["excluded"]}
        assert reasons["RheinFracht"] == "has no Van (3.5 t)"

    def test_exclusion_adr(self):
        result = select_carrier("Saarbrücken", "Lyon", [paint(12)])
        reasons = {e["name"]: e["reason"] for e in result["excluded"]}
        assert reasons["RheinFracht"] == "not ADR-certified for dangerous goods"
        assert reasons["EuroBudget Trans"] == "not ADR-certified for dangerous goods"

    def test_exclusion_customs(self, monkeypatch):
        # No real carrier serves CH without being a broker, so use a test carrier.
        monkeypatch.setattr(tools, "CARRIERS", [make_carrier("No Papers", customs_broker=False)])
        result = select_carrier("Saarbrücken", "Zurich", [bread(4)])
        assert result["excluded"] == [{"name": "No Papers", "reason": "cannot handle customs"}]
        assert result["selected"] is None

    def test_exclusion_deadline(self):
        # Transit is 1 day; Saar Logistik needs 1 day to pick up -> arrives in 2 days.
        result = select_carrier("Saarbrücken", "Lyon", [paint(12)], deadline_days=1)
        reasons = {e["name"]: e["reason"] for e in result["excluded"]}
        assert reasons["Saar Logistik"] == "too slow: arrives in 2 days, deadline is 1 day"
        assert result["selected"] is None

    def test_deadline_exactly_met_is_ok(self):
        result = select_carrier("Saarbrücken", "Lyon", [paint(12)], deadline_days=2)
        assert result["selected"]["name"] == "Saar Logistik"

    def test_first_failing_reason_wins(self):
        # QuickVan has no semi-trailer AND is not ADR certified: the vehicle reason comes first.
        result = select_carrier("Saarbrücken", "Lyon", [paint(12)])
        reasons = {e["name"]: e["reason"] for e in result["excluded"]}
        assert reasons["QuickVan Kurier"].startswith("has no Semi-trailer")

    def test_tie_on_score_goes_to_lower_cost(self, monkeypatch):
        # "Zeta" costs exactly 70% of "Alpha": 0.7 × 1.0 + 0.3 × 0.3 = 0.79 and
        # 0.7 × 0.7 + 0.3 × 1.0 = 0.79. Same score, so the cheaper Zeta wins.
        monkeypatch.setattr(tools, "CARRIERS", [
            make_carrier("Alpha", base_fee_eur=100.0, price_factor=1.0, reliability=1.0),
            make_carrier("Zeta", base_fee_eur=70.0, price_factor=0.7, reliability=0.3),
        ])
        result = select_carrier("Saarbrücken", "Lyon", [bread(2)], total_weight_kg=500)
        assert [c["score"] for c in result["candidates"]] == [0.79, 0.79]
        assert result["selected"]["name"] == "Zeta"

    def test_full_tie_goes_to_name(self, monkeypatch):
        monkeypatch.setattr(tools, "CARRIERS", [make_carrier("Bravo"), make_carrier("Alpha")])
        result = select_carrier("Saarbrücken", "Lyon", [bread(2)], total_weight_kg=500)
        assert [c["name"] for c in result["candidates"]] == ["Alpha", "Bravo"]

    def test_route_error(self):
        result = select_carrier("Atlantis", "Lyon", [bread(2)])
        assert result["ok"] is False
        assert "Atlantis" in result["error"]

    def test_unsafe_load_is_not_priced(self):
        result = select_carrier("Saarbrücken", "Lyon", [{"description": "pesticide", "pallets": 1}, bread(1)])
        assert result["ok"] is False
        assert "rejected" in result["error"]

    def test_output_is_json_serialisable(self):
        json.dumps(select_carrier("Saarbrücken", "Lyon", [paint(12)]))


# --------------------------------------------------------------------------
# create_freight_order (the guardrail)
# --------------------------------------------------------------------------

class TestCreateFreightOrder:
    def test_planned(self):
        result = create_freight_order("Saarbrücken", "Lyon", [paint(12)], deadline_days=3)
        assert result["status"] == "planned"
        assert result["message"] == ("Planned: 12 pallets Saarbrücken → Lyon with Saar Logistik, "
                                     "1,102.16 EUR, arrives in 2 days.")
        order = result["freight_order"]
        assert order["carrier"] == "Saar Logistik"
        assert order["cost_eur"] == 1102.16
        assert order["pickup_in_days"] == 1
        assert order["eta_days"] == 2
        assert order["deadline_days"] == 3
        assert order["adr_required"] is True
        assert [line["un_number"] for line in order["dangerous_goods"]] == ["UN1263"]
        assert re.fullmatch(r"FO-[0-9A-F]{8}", order["id"])
        json.dumps(result)

    def test_order_has_all_contract_keys(self):
        order = create_freight_order("Saarbrücken", "Lyon", [bread(4)])["freight_order"]
        expected = {
            "id", "origin", "destination", "distance_km", "transit_days", "pickup_in_days",
            "eta_days", "deadline_days", "vehicle_type", "vehicle_label", "vehicle_count",
            "total_pallets", "total_weight_kg", "weight_assumed", "loading_meters", "carrier",
            "carrier_reliability", "cost_eur", "cost_breakdown", "adr_required",
            "dangerous_goods", "customs_required",
        }
        assert set(order) == expected
        assert order["dangerous_goods"] == []  # bread is not a dangerous good

    def test_route_problem_needs_info(self):
        result = create_freight_order("Atlantis", "Lyon", [bread(2)])
        assert result["status"] == "needs_info"
        assert result["freight_order"] is None

    def test_zero_pallets_needs_info(self):
        assert create_freight_order("Saarbrücken", "Lyon", [bread(0)])["status"] == "needs_info"

    def test_dangerous_goods_statuses(self):
        rejected = create_freight_order("Saarbrücken", "Lyon",
                                        [{"description": "pesticide", "pallets": 1}, bread(1)])
        assert rejected["status"] == "rejected"
        review = create_freight_order("Saarbrücken", "Lyon",
                                      [{"description": "radioactive", "pallets": 1}])
        assert review["status"] == "needs_review"

    def test_no_carrier_lists_every_reason(self):
        result = create_freight_order("Saarbrücken", "Lyon", [paint(12)], deadline_days=1)
        assert result["status"] == "no_carrier"
        assert result["freight_order"] is None
        for name in ["Saar Logistik", "RheinFracht", "Alpen Express", "EuroBudget Trans",
                     "Hanse Cargo", "QuickVan Kurier"]:
            assert name in result["message"]
        assert "too slow" in result["message"]

    def test_refuses_excluded_carrier(self):
        result = create_freight_order("Saarbrücken", "Lyon", [paint(12)], carrier_name="RheinFracht")
        assert result["status"] == "refused"
        assert "not ADR-certified" in result["message"]
        assert result["freight_order"] is None

    def test_refuses_unknown_carrier(self):
        result = create_freight_order("Saarbrücken", "Lyon", [paint(12)], carrier_name="Fake Freight")
        assert result["status"] == "refused"
        assert "Unknown carrier" in result["message"]

    def test_accepts_feasible_non_top_carrier(self):
        # Top-scored is EuroBudget Trans, but the customer asks for Saar Logistik.
        result = create_freight_order("Saarbrücken", "Lyon", [bread(4)], carrier_name="saar logistik")
        assert result["status"] == "planned"
        assert result["freight_order"]["carrier"] == "Saar Logistik"
        assert result["freight_order"]["cost_eur"] == 748.8

    def test_id_is_deterministic(self):
        first = create_freight_order("Saarbrücken", "Lyon", [paint(12)], deadline_days=3)
        second = create_freight_order("saarbrücken", "LYON", [{"description": "paint", "pallets": "12"}],
                                      deadline_days=3)
        assert first["freight_order"]["id"] == second["freight_order"]["id"]

    def test_id_changes_with_key_fields(self):
        base = create_freight_order("Saarbrücken", "Lyon", [bread(4)])["freight_order"]["id"]
        other_carrier = create_freight_order("Saarbrücken", "Lyon", [bread(4)],
                                             carrier_name="RheinFracht")["freight_order"]["id"]
        other_deadline = create_freight_order("Saarbrücken", "Lyon", [bread(4)],
                                              deadline_days=5)["freight_order"]["id"]
        assert len({base, other_carrier, other_deadline}) == 3

    def test_id_matches_documented_recipe(self):
        order = create_freight_order("Saarbrücken", "Lyon", [bread(4)])["freight_order"]
        key_fields = {
            "origin": "Saarbrücken",
            "destination": "Lyon",
            "items": [bread(4)],
            "total_weight_kg": 1600.0,
            "deadline_days": None,
            "carrier": "EuroBudget Trans",
        }
        digest = hashlib.sha1(json.dumps(key_fields, sort_keys=True).encode("utf-8")).hexdigest()
        assert order["id"] == "FO-" + digest[:8].upper()

    def test_singular_message(self):
        result = create_freight_order("Saarbrücken", "Zurich",
                                      [{"description": "lithium batteries", "pallets": 1}])
        assert result["message"].startswith("Planned: 1 pallet Saarbrücken → Zurich with Alpen Express")
        assert result["message"].endswith("arrives in 1 day.")


# --------------------------------------------------------------------------
# Review fixes (A, B, C, D, E, H)
# --------------------------------------------------------------------------

class TestKeywordMatching:
    """B: whole words only, with an optional plural "s" / "es"."""

    @pytest.mark.parametrize("text, keyword", [
        ("pesticides", "pesticide"),
        ("Fireworks", "firework"),
        ("aerosols", "aerosol"),
        ("spray cans", "spray can"),
        ("potatoes", "potato"),
        ("diesel engines", "diesel"),   # accepted false positive: conservative
    ])
    def test_matches(self, text, keyword):
        assert tools.mentions_keyword(text, keyword) is True

    @pytest.mark.parametrize("text, keyword", [
        ("paintbrushes", "paint"),
        ("price tags", "rice"),
        ("meatballs", "meat"),
    ])
    def test_does_not_match_inside_a_longer_word(self, text, keyword):
        assert tools.mentions_keyword(text, keyword) is False

    def test_paintbrushes_are_not_dangerous(self):
        assert check_dangerous_goods([{"description": "paintbrushes", "pallets": 3}])["adr_required"] is False


class TestNewKeywords:
    """H: extra dangerous goods and food words in data.py."""

    @pytest.mark.parametrize("description, un_number", [
        ("acetone", "UN1090"),
        ("paint solvent", "UN1263"),      # "paint" comes first in the table
        ("solvents", "UN1993"),
        ("thinner", "UN1993"),
        ("rat poison", "UN2588"),
        ("insecticides", "UN2588"),
        ("herbicide", "UN2588"),
    ])
    def test_dangerous_keywords(self, description, un_number):
        line = check_dangerous_goods([{"description": description, "pallets": 1}])["items"][0]
        assert line["un_number"] == un_number

    @pytest.mark.parametrize("food", ["beer", "wine", "bottled water", "soft drinks", "soda",
                                      "apples", "eggs", "groceries", "dairy products"])
    def test_food_keywords_reject_next_to_pesticide(self, food):
        result = check_dangerous_goods([{"description": "pesticide", "pallets": 1},
                                        {"description": food, "pallets": 1}])
        assert result["verdict"] == "rejected"


class TestUnNumberContradictsDescription:
    """A: new rule 3 — a given UN number must not contradict the words."""

    def test_pesticide_labelled_as_paint_needs_review(self):
        result = check_dangerous_goods([
            {"description": "pesticide", "pallets": 2, "un_number": "UN1263"},
            bread(3),
        ])
        assert result["verdict"] == "needs_review"
        assert any("UN1263 (Paint) does not match the description 'pesticide' (UN2588)" in r
                   for r in result["reasons"])

    def test_matching_number_is_fine(self):
        result = check_dangerous_goods([{"description": "paint", "pallets": 2, "un_number": "UN1263"}])
        assert result["verdict"] == "ok"

    def test_neutral_description_is_fine(self):
        # "tins" names no dangerous good, so the number decides.
        result = check_dangerous_goods([{"description": "tins", "pallets": 2, "un_number": "UN1263"}])
        assert result["verdict"] == "ok"
        assert result["items"][0]["name"] == "Paint"

    def test_one_of_several_keywords_is_enough(self):
        # "paint thinner" names UN1263 and UN1993; UN1993 is one of them.
        result = check_dangerous_goods([{"description": "paint thinner", "pallets": 1,
                                         "un_number": "UN1993"}])
        assert result["verdict"] == "ok"

    def test_rule2_beats_rule3(self):
        result = check_dangerous_goods([{"description": "pesticide", "pallets": 1, "un_number": "UN9999"}])
        assert result["verdict"] == "needs_review"
        assert "unknown UN number" in result["reasons"][-1]

    def test_rule3_beats_explosives_rule(self):
        result = check_dangerous_goods([
            {"description": "fireworks", "pallets": 1},
            {"description": "pesticide", "pallets": 1, "un_number": "UN1263"},
        ])
        assert result["verdict"] == "needs_review"

    def test_guardrail_refuses_to_book_it(self):
        result = create_freight_order("Frankfurt", "Paris", [
            {"description": "pesticide", "pallets": 2, "un_number": "UN1263"}, bread(3)])
        assert result["status"] == "needs_review"
        assert result["freight_order"] is None


class TestHazardScan:
    """C: the scanner behind the planner's safety net."""

    def test_shape(self):
        found = tools.hazard_words_in_text("12 pallets with paint UN 1263, cheese and UN1263")
        assert found == {
            "dangerous_goods": [{"keyword": "paint", "un_number": "UN1263"}],
            "un_numbers": ["UN1263"],
            "food_words": ["cheese"],
        }
        json.dumps(found)

    def test_nothing_found(self):
        assert tools.hazard_words_in_text("12 pallets of steel") == {
            "dangerous_goods": [], "un_numbers": [], "food_words": []}
        assert tools.hazard_words_in_text(None)["dangerous_goods"] == []

    def test_everything_matched(self):
        items = [{"description": "20-litre paint tins", "pallets": 12, "un_number": "UN1263"}]
        assert tools.unmatched_hazard_words("12 pallets of 20-litre paint tins UN1263", items) == []

    def test_word_outside_the_cargo_lines(self):
        items = [{"description": "general cargo", "pallets": 12}]
        assert tools.unmatched_hazard_words("Ship paint (12 pallets)", items) == ["paint"]

    def test_un_number_not_on_any_line(self):
        items = [{"description": "paint", "pallets": 12, "un_number": "UN1263"}]
        assert tools.unmatched_hazard_words("paint UN1263 and UN1203", items) == ["UN1203"]

    def test_dropped_food_matters_only_next_to_dangerous_goods(self):
        pesticide = [{"description": "pesticide", "pallets": 6}]
        assert tools.unmatched_hazard_words("6 pallets of pesticide and cheese", pesticide) == ["cheese"]
        steel = [{"description": "steel", "pallets": 6}]
        assert tools.unmatched_hazard_words("6 pallets of steel and cheese", steel) == []


class TestDeadlineGuardrail:
    """D: a deadline must be at least 1 day away, also for AI tool calls."""

    @pytest.mark.parametrize("deadline", [0, -3, "0"])
    def test_select_carrier_rejects(self, deadline):
        result = select_carrier("Saarbrücken", "Lyon", [bread(4)], deadline_days=deadline)
        assert result["ok"] is False
        assert result["error"] == tools.DEADLINE_TOO_SOON_MESSAGE

    def test_select_carrier_rejects_text(self):
        result = select_carrier("Saarbrücken", "Lyon", [bread(4)], deadline_days="Friday")
        assert result["ok"] is False
        assert "whole number" in result["error"]

    @pytest.mark.parametrize("deadline", [0, -1])
    def test_create_freight_order_needs_info(self, deadline):
        result = create_freight_order("Saarbrücken", "Lyon", [bread(4)], deadline_days=deadline)
        assert result["status"] == "needs_info"
        assert result["message"] == tools.DEADLINE_TOO_SOON_MESSAGE
        assert result["freight_order"] is None

    def test_deadline_as_text_number_is_fine(self):
        result = create_freight_order("Saarbrücken", "Lyon", [bread(4)], deadline_days="3")
        assert result["status"] == "planned"
        assert result["freight_order"]["deadline_days"] == 3


class TestVehicleLimits:
    """E: absurd numbers give a clear error instead of a crash."""

    def test_pallet_limit(self):
        assert plan_vehicles([bread(10_000)])["ok"] is True
        result = plan_vehicles([bread(10_001)])
        assert result["ok"] is False
        assert "10,000" in result["error"]

    def test_huge_integer_pallets(self):
        assert plan_vehicles([bread(10 ** 400)])["ok"] is False

    @pytest.mark.parametrize("weight", [float("inf"), float("nan"), 2_000_000, -5, "1e400", 10 ** 400])
    def test_implausible_weights(self, weight):
        result = plan_vehicles([bread(4)], total_weight_kg=weight)
        assert result["ok"] is False
        assert "not plausible" in result["error"]

    def test_weight_limit_itself_is_fine(self):
        assert plan_vehicles([bread(4)], total_weight_kg=1_000_000)["ok"] is True

    def test_zero_weight_means_unknown(self):
        assert plan_vehicles([bread(4)], total_weight_kg=0)["weight_assumed"] is True

    def test_guardrail_turns_it_into_needs_info(self):
        result = create_freight_order("Saarbrücken", "Lyon", [bread(4)], total_weight_kg=float("inf"))
        assert result["status"] == "needs_info"
