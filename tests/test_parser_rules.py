"""Unit tests for agent/parser_rules.py (the regex "before AI" parser)."""

from datetime import date

import pytest

from agent.models import CargoItem, ShipmentRequest
from agent.parser_rules import missing_fields, parse_request

TODAY = date(2026, 11, 24)  # a Tuesday


def parse(text):
    return parse_request(text, today=TODAY)


class TestCities:
    def test_from_and_to(self):
        req = parse("Ship 12 pallets of paint from Saarbrücken to Lyon")
        assert (req.origin, req.destination) == ("Saarbrücken", "Lyon")

    def test_to_before_from(self):
        req = parse("Please send to Lyon from Hamburg 3 pallets of bread")
        assert (req.origin, req.destination) == ("Hamburg", "Lyon")

    def test_order_of_mention_without_markers(self):
        req = parse("Hamburg Berlin 3 pallets of bread")
        assert (req.origin, req.destination) == ("Hamburg", "Berlin")

    @pytest.mark.parametrize("arrow", ["->", "→"])
    def test_arrows(self, arrow):
        req = parse(f"Berlin {arrow} Paris, 3 pallets of bread")
        assert (req.origin, req.destination) == ("Berlin", "Paris")

    def test_longest_name_first(self):
        req = parse("3 pallets of bread from Frankfurt am Main to Paris")
        assert req.origin == "Frankfurt"
        assert req.destination == "Paris"

    def test_aliases_and_case_become_canonical(self):
        req = parse("3 pallets of bread from KÖLN to wien")
        assert (req.origin, req.destination) == ("Cologne", "Vienna")

    def test_city_with_a_dot(self):
        req = parse("2 pallets of cheese from St. Ingbert to Walldorf")
        assert (req.origin, req.destination) == ("St. Ingbert", "Walldorf")

    def test_unknown_city_is_not_found(self):
        req = parse("3 pallets of bread from Madrid to Lyon")
        assert req.origin is None
        assert req.destination == "Lyon"


class TestCargo:
    def test_pallets_of(self):
        req = parse("12 pallets of paint from Saarbrücken to Lyon")
        assert req.items == [CargoItem(description="paint", pallets=12)]

    def test_without_of(self):
        assert parse("4 pallets bread from Hamburg to Berlin").items[0].description == "bread"

    def test_singular_pallet(self):
        item = parse("1 pallet of lithium batteries from Hamburg to Berlin").items[0]
        assert (item.pallets, item.description) == (1, "lithium batteries")

    def test_several_lines_with_and_and_commas(self):
        req = parse("12 pallets of paint, 4 pallets of bread and 2 pallets of steel from Hamburg to Berlin")
        assert [(i.pallets, i.description) for i in req.items] == [(12, "paint"), (4, "bread"), (2, "steel")]

    @pytest.mark.parametrize("text, expected", [
        ("3 pallets of spray cans weighing 900 kg", "spray cans"),
        ("3 pallets of steel within 2 days", "steel"),
        ("3 pallets of steel by Friday", "steel"),
        ("3 pallets of steel tomorrow", "steel"),
        ("3 pallets of steel (fragile)", "steel"),
        ("3 pallets of steel. Thanks", "steel"),
        ("3 pallets of steel in 2 days", "steel"),
    ])
    def test_description_stops(self, text, expected):
        assert parse(text).items[0].description == expected

    def test_food_flag(self):
        req = parse("4 pallets of bread and 2 pallets of paint from Hamburg to Berlin")
        assert [i.is_food for i in req.items] == [True, False]

    def test_no_cargo(self):
        assert parse("from Hamburg to Berlin").items == []


class TestUnNumbers:
    def test_single_line_gets_it(self):
        req = parse("UN1263: 12 pallets of paint from Saarbrücken to Lyon")
        assert req.items[0].un_number == "UN1263"

    def test_with_space_and_after_line(self):
        req = parse("12 pallets of paint UN 1263 from Saarbrücken to Lyon")
        assert req.items[0].description == "paint"
        assert req.items[0].un_number == "UN1263"

    def test_attaches_to_the_line_it_follows(self):
        req = parse("4 pallets of bread and 2 pallets of chemicals (UN1789) from Hamburg to Berlin")
        assert [i.un_number for i in req.items] == [None, "UN1789"]

    def test_no_un_number(self):
        assert parse("4 pallets of bread from Hamburg to Berlin").items[0].un_number is None


class TestWeight:
    @pytest.mark.parametrize("text, kg", [
        ("6000 kg", 6000),
        ("6,000 kg", 6000),
        ("2.5 t", 2500),
        ("3 tonnes", 3000),
        ("800 kilos", 800),
        ("1,5 t", 1500),
    ])
    def test_units(self, text, kg):
        req = parse(f"10 pallets of steel from Hamburg to Berlin, {text}")
        assert req.total_weight_kg == kg

    def test_no_weight(self):
        assert parse("10 pallets of steel from Hamburg to Berlin").total_weight_kg is None


class TestDeadline:
    @pytest.mark.parametrize("phrase, days", [
        ("tomorrow", 1),
        ("in 3 days", 3),
        ("within 5 days", 5),
        ("within 1 day", 1),
        ("by Friday", 3),        # Tuesday -> Friday
        ("by monday", 6),        # Tuesday -> next Monday
        ("by Tuesday", 7),       # same weekday -> one week
        ("by 2026-12-01", 7),
    ])
    def test_phrases(self, phrase, days):
        req = parse(f"3 pallets of steel from Hamburg to Berlin {phrase}")
        assert req.deadline_days == days

    def test_no_deadline(self):
        assert parse("3 pallets of steel from Hamburg to Berlin").deadline_days is None

    def test_invalid_date_is_ignored(self):
        assert parse("3 pallets of steel from Hamburg to Berlin by 2026-13-45").deadline_days is None

    def test_today_defaults_to_real_date(self):
        assert parse_request("3 pallets of steel from Hamburg to Berlin in 2 days").deadline_days == 2


class TestFullRequest:
    def test_example_request(self):
        req = parse("Ship 12 pallets of paint from Saarbrücken to Lyon by Friday")
        assert req.to_dict() == {
            "origin": "Saarbrücken",
            "destination": "Lyon",
            "items": [{"description": "paint", "pallets": 12, "un_number": None, "is_food": False}],
            "total_weight_kg": None,
            "deadline_days": 3,
        }
        assert req.raw_text.startswith("Ship")


class TestMissingFields:
    def test_nothing_missing(self):
        assert missing_fields(parse("3 pallets of steel from Hamburg to Berlin")) == []

    def test_everything_missing(self):
        assert missing_fields(parse("hello")) == ["origin", "destination", "cargo"]

    def test_destination_missing(self):
        assert missing_fields(parse("3 pallets of steel from Hamburg")) == ["destination"]

    def test_zero_pallets_means_no_cargo(self):
        req = ShipmentRequest(origin="Hamburg", destination="Berlin",
                              items=[CargoItem(description="steel", pallets=0)])
        assert missing_fields(req) == ["cargo"]


# --------------------------------------------------------------------------
# Review fixes (C, D, F, G)
# --------------------------------------------------------------------------

class TestDescriptionsFromReview:
    @pytest.mark.parametrize("text, expected", [
        ("Ship 12 pallets with paint from Saarbrücken to Lyon", "paint"),
        ("12 pallets (paint) from Saarbrücken to Lyon", "paint"),
        ("12 pallets of 20-litre paint tins from Saarbrücken to Lyon", "20-litre paint tins"),
        ("12 pallets of paint 6000 kg from Saarbrücken to Lyon", "paint"),
        ("12 pallets from Saarbrücken to Lyon", "general cargo"),
    ])
    def test_descriptions(self, text, expected):
        assert parse(text).items[0].description == expected

    def test_goods_before_the_count_are_left_to_the_safety_net(self):
        # Deliberately not parsed: the planner's safety net catches "paint".
        assert parse("Ship paint (12 pallets) from Saarbrücken to Lyon").items[0].description == "general cargo"


class TestPalletCounts:
    @pytest.mark.parametrize("text, pallets", [
        ("1,200 pallets of steel", 1200),
        ("12 EUR pallets of steel", 12),
        ("12 euro pallets of steel", 12),
        ("12 Europallets of steel", 12),
        ("12 euro-pallets of steel", 12),
    ])
    def test_counts(self, text, pallets):
        req = parse(text + " from Hamburg to Berlin")
        assert req.items[0].pallets == pallets
        assert req.items[0].description == "steel"

    def test_negative_count_is_invalid(self):
        req = parse("-5 pallets of steel from Hamburg to Berlin")
        assert req.items[0].pallets == 0
        assert missing_fields(req) == ["cargo"]

    def test_one_bad_line_spoils_the_cargo(self):
        req = parse("3 pallets of wood and -5 pallets of steel from Hamburg to Berlin")
        assert missing_fields(req) == ["cargo"]

    def test_absurdly_long_number_is_ignored(self):
        assert parse("9" * 400 + " pallets of steel from Hamburg to Berlin").items == []


class TestWeightsFromReview:
    @pytest.mark.parametrize("text, kg", [
        ("6.000 kg", 6000),
        ("2,5 t", 2500),
        ("1,234.5 kg", 1234.5),
    ])
    def test_separators(self, text, kg):
        assert parse(f"10 pallets of steel from Hamburg to Berlin, {text}").total_weight_kg == kg

    def test_labelled_total_wins(self):
        req = parse("3 pallets of 25 kg cement bags from Hamburg to Berlin, total 2,400 kg")
        assert req.total_weight_kg == 2400

    def test_label_wins_even_if_smaller(self):
        req = parse("3 pallets of 900 kg rolls, gross weight: 800 kg, from Hamburg to Berlin")
        assert req.total_weight_kg == 800

    def test_otherwise_the_largest(self):
        req = parse("3 pallets of 25 kg bags from Hamburg to Berlin, 2 t")
        assert req.total_weight_kg == 2000

    def test_absurd_weight_stays_finite(self):
        req = parse("3 pallets of steel from Hamburg to Berlin " + "9" * 400 + " kg")
        assert req.total_weight_kg > 1_000_000
        assert req.total_weight_kg != float("inf")


class TestDeadlinesFromReview:
    @pytest.mark.parametrize("phrase, days", [
        ("before Friday", 3),
        ("until thu", 2),
        ("no later than Fri", 3),
        ("by mon", 6),
        ("before 2026-11-30", 6),
        ("in 2 weeks", 14),
        ("within 1 week", 7),
    ])
    def test_synonyms_and_weeks(self, phrase, days):
        assert parse(f"3 pallets of steel from Hamburg to Berlin {phrase}").deadline_days == days

    @pytest.mark.parametrize("phrase, days", [
        ("by 2026-11-24", 0),     # today
        ("by 2026-11-20", -4),    # in the past
        ("in 0 days", 0),
    ])
    def test_today_or_past_is_kept_for_the_planner(self, phrase, days):
        assert parse(f"3 pallets of steel from Hamburg to Berlin {phrase}").deadline_days == days


class TestMarkersFromReview:
    @pytest.mark.parametrize("text", [
        "Deliver in Berlin, pick up in Hamburg: 12 pallets of tiles",
        "Delivery to Berlin, pickup: Hamburg, 12 pallets of tiles",
        "Destination: Berlin. Origin: Hamburg. 12 pallets of tiles",
        "Drop off in Berlin, collect from Hamburg, 12 pallets of tiles",
        "12 pallets of tiles, collection in Hamburg, delivered to Berlin",
    ])
    def test_origin_and_destination_markers(self, text):
        req = parse(text)
        assert (req.origin, req.destination) == ("Hamburg", "Berlin")
