"""The "before AI" way to understand a shipping request: regular expressions.

`parse_request` turns text like

    "Ship 12 pallets of paint from Saarbrücken to Lyon by Friday"

into a `ShipmentRequest`. It only reads the text; it makes no business
decisions (those live in agent/tools.py).

This parser is deliberately simple. It handles the common phrasings well and
odd phrasings poorly — that gap is exactly what the AI path is for, and what
the evaluation suite measures. Because it can miss words, the planner also
runs a safety net (tools.unmatched_hazard_words) over the whole text.
"""

from __future__ import annotations

import math
import re
import sys
from datetime import date

from agent.data import CITIES, CITY_ALIASES, FOOD_KEYWORDS
from agent.models import CargoItem, ShipmentRequest
from agent.tools import mentions_keyword

# --------------------------------------------------------------------------
# Regular expressions, explained piece by piece
# --------------------------------------------------------------------------

# Cargo: "12 pallets", "1,200 pallets", "12 EUR pallets", "12 Europallets".
#   (?<![\w.,-])        the number must not be glued to a word or another number
#   (-?)                an optional minus sign -> group 1 (a negative count is invalid)
#   (\d{1,3}(?:,\d{3}){1,2}|\d{1,6})
#                       the count -> group 2: "1,200" (with thousands commas)
#                       or up to 6 plain digits (longer numbers are ignored)
#   \s*                 optional spaces
#   (?:euro?[\s-]?)?    optional "EUR ", "euro ", "Euro-" or "euro" glued on
#   pallets?\b          "pallet" or "pallets" as a whole word
CARGO_PATTERN = re.compile(
    r"(?<![\w.,-])(-?)(\d{1,3}(?:,\d{3}){1,2}|\d{1,6})\s*(?:euro?[\s-]?)?pallets?\b",
    re.IGNORECASE,
)

# The description ends at punctuation, a bracket, a line break, or a full stop
# followed by a space ("paint. Thanks"); "2.5" is not a full stop.
DESCRIPTION_END = re.compile(r"[,;:!?()\n]|\.(?:\s|$)")

# Little words between "pallets" and the goods: "pallets OF paint", "pallets WITH paint".
LEADING_CONNECTORS = {"of", "with", "containing", "holding"}

# Words that end a cargo description: "12 pallets of paint FROM Saarbrücken".
STOP_WORDS = {
    "from", "to", "and", "weighing", "weight", "within", "by", "in", "tomorrow",
    "for", "with", "total", "before", "until", "deliver", "delivered", "delivery",
    "arriving", "please", "asap", "via", "on", "at", "no", "pick", "pickup",
}

# A word that is only a number ("6000", "2.5") or a UN reference ("un", "un1263").
NUMBER_WORD = re.compile(r"^[\d.,]+$")
UN_WORD = re.compile(r"^un\d*$")

# UN numbers: "UN1263" or "UN 1263".
#   \bUN     the letters UN at the start of a word
#   \s?      an optional space
#   (\d{4})  four digits -> group 1
#   \b       and then the number ends
UN_PATTERN = re.compile(r"\bUN\s?(\d{4})\b", re.IGNORECASE)

# Weight: "6000 kg", "6,000 kg", "6.000 kg", "2.5 t", "2,5 t", "3 tonnes", "800 kilos".
#   (?<![\w.,])               not glued to a word or another number
#   (\d+(?:[.,]\d{1,3})*)    the number with "," or "." inside -> group 1
#   \s*                       optional spaces
#   (kg|kgs|kilos?|kilograms?|tonnes?|tons?|t)\b   the unit -> group 2
WEIGHT_PATTERN = re.compile(
    r"(?<![\w.,])(\d+(?:[.,]\d{1,3})*)\s*(kg|kgs|kilos?|kilograms?|tonnes?|tons?|t)\b",
    re.IGNORECASE,
)
# A label just before a weight that says "this is the total": "total 2,400 kg",
# "gross weight: 3 t", "weighing 900 kg". [^\d]{0,20}$ = up to 20 non-digits
# between the label and the number.
WEIGHT_LABEL = re.compile(r"\b(?:total|weighing|gross)\b[^\d]{0,20}$", re.IGNORECASE)

# Deadlines (see docs/logic-and-formulas.md, section 1).
# "by", "before", "until", "till" and "no later than" all mean the same here.
BY_WORDS = r"(?:by|before|until|till|no later than)"
#   "by 2026-12-01": the word, then year-month-day as three digit groups
DATE_DEADLINE_PATTERN = re.compile(r"\b" + BY_WORDS + r"\s+(\d{4})-(\d{2})-(\d{2})\b",
                                   re.IGNORECASE)
#   "by Friday" / "until Fri": the word, then a weekday name -> group 1
WEEKDAY_NUMBERS = {  # Monday = 0, like date.weekday()
    "monday": 0, "mon": 0, "tuesday": 1, "tues": 1, "tue": 1,
    "wednesday": 2, "wed": 2, "thursday": 3, "thurs": 3, "thur": 3, "thu": 3,
    "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}
WEEKDAY_DEADLINE_PATTERN = re.compile(
    r"\b" + BY_WORDS + r"\s+(" + "|".join(sorted(WEEKDAY_NUMBERS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
#   "in 3 days" / "within 2 weeks": the number -> group 1, the unit -> group 2
DAYS_DEADLINE_PATTERN = re.compile(r"\b(?:in|within)\s+(\d{1,4})\s+(days?|weeks?)\b",
                                   re.IGNORECASE)
#   "tomorrow" as a whole word
TOMORROW_PATTERN = re.compile(r"\btomorrow\b", re.IGNORECASE)

# Direction markers right before a city (checked on lowercase text).
#   ... \s*:?\s+$   = the marker, an optional colon, spaces, then the city
# Origin: "from X", "pick up in X", "pickup: X", "collect from X", "collection in X", "origin: X"
FROM_MARKER = re.compile(
    r"\b(?:from|pick[\s-]?up(?:\s+(?:in|at|from))?|collect(?:ion)?(?:\s+(?:in|at|from))?"
    r"|origin)\s*:?\s+$"
)
# Destination: "to X", "deliver in X", "delivery to X", "destination: X", "drop off in X"
TO_MARKER = re.compile(
    r"\b(?:to|into|towards|deliver(?:y|ed)?(?:\s+(?:to|in|at))?|destination"
    r"|drop[\s-]?off(?:\s+(?:in|at))?)\s*:?\s+$"
)
# Arrows between two cities: "Saarbrücken -> Lyon", "Saarbrücken → Lyon".
ARROWS = {"->", "→", "-->", "=>"}


# --------------------------------------------------------------------------
# Cities
# --------------------------------------------------------------------------

def _city_names_longest_first() -> list[tuple[str, str]]:
    """All spellings we know, as (lowercase spelling, canonical name).

    Longest first, so "frankfurt am main" is found before "frankfurt".
    """
    names = [(city.lower(), city) for city in CITIES]
    names += list(CITY_ALIASES.items())  # alias keys are already lowercase
    return sorted(names, key=lambda pair: len(pair[0]), reverse=True)


def _find_cities(lowered: str) -> list[dict]:
    """Every city mention in the (lowercase) text, in reading order.

    Each mention is {"start", "end", "city"}. A shorter name inside a longer
    one that was already found is skipped ("frankfurt" in "frankfurt am main").
    """
    mentions = []
    for spelling, city in _city_names_longest_first():
        # (?<!\w) and (?!\w): no letter or digit directly before / after,
        # so "lyon" does not match inside "lyonnaise".
        pattern = r"(?<!\w)" + re.escape(spelling) + r"(?!\w)"
        for match in re.finditer(pattern, lowered):
            overlaps = any(match.start() < m["end"] and m["start"] < match.end()
                           for m in mentions)
            if not overlaps:
                mentions.append({"start": match.start(), "end": match.end(), "city": city})
    return sorted(mentions, key=lambda m: m["start"])


def _pick_origin_and_destination(lowered: str, mentions: list[dict]) -> tuple[str | None, str | None]:
    """Decide which city is the origin and which is the destination.

    1. "A -> B" or "A → B": A is the origin, B the destination.
    2. Origin markers ("from", "pick up in", ...) and destination markers
       ("to", "deliver in", ...) directly before a city.
    3. Slots still empty are filled with the remaining cities in reading order.
    """
    # 1. Arrows between two neighbouring mentions.
    for first, second in zip(mentions, mentions[1:]):
        between = lowered[first["end"]:second["start"]].strip()
        if between in ARROWS:
            return first["city"], second["city"]

    # 2. Markers. Only the 40 characters before the city matter, which keeps
    #    this fast even for very long texts.
    origin = None
    destination = None
    for mention in mentions:
        text_before = lowered[max(0, mention["start"] - 40):mention["start"]]
        if origin is None and FROM_MARKER.search(text_before):
            origin = mention["city"]
        elif destination is None and TO_MARKER.search(text_before):
            destination = mention["city"]

    # 3. Fill the gaps with the other cities, first mentioned first.
    for mention in mentions:
        city = mention["city"]
        if city in (origin, destination):
            continue
        if origin is None:
            origin = city
        elif destination is None:
            destination = city
    return origin, destination


# --------------------------------------------------------------------------
# Cargo, UN numbers, weight, deadline
# --------------------------------------------------------------------------

def _description_after(rest: str) -> str:
    """The goods named right after "N pallets", or "" if none.

    "of paint from X"        -> "paint"
    "with paint, 4 pallets"  -> "paint"
    "(paint) from X"         -> "paint"
    "of 20-litre paint tins" -> "20-litre paint tins"
    "of paint 6000 kg"       -> "paint"  (a number after the goods ends them)
    """
    rest = rest.lstrip()
    if rest.startswith("("):
        rest = rest[1:]  # "12 pallets (paint)": read inside the bracket
    end = DESCRIPTION_END.search(rest)
    if end:
        rest = rest[:end.start()]

    words = rest.split()
    if words and words[0].lower() in LEADING_CONNECTORS:
        words = words[1:]

    kept = []
    for word in words:
        lower = word.lower()
        if lower in STOP_WORDS or UN_WORD.match(lower):
            break
        if kept and NUMBER_WORD.match(lower):
            break  # "paint 6000 kg": the weight is not part of the goods
        kept.append(word)
    return " ".join(kept)


def _find_cargo(text: str) -> list[tuple[int, CargoItem]]:
    """All cargo lines as (position in text, CargoItem).

    A negative count ("-5 pallets") is stored as 0 pallets, which
    missing_fields reports as "cargo", so the customer is asked again.
    """
    lines = []
    for match in CARGO_PATTERN.finditer(text):
        is_negative = match.group(1) == "-"
        pallets = 0 if is_negative else int(match.group(2).replace(",", ""))

        # "12 pallets from X to Y" names no goods. Goods written before the
        # count ("Ship paint (12 pallets)") are not read here on purpose: the
        # planner's safety net sees "paint" and sends the request to a human.
        description = _description_after(text[match.end():]) or "general cargo"

        is_food = any(mentions_keyword(description, kw) for kw in FOOD_KEYWORDS)
        item = CargoItem(description=description, pallets=pallets, is_food=is_food)
        lines.append((match.start(), item))
    return lines


def _attach_un_numbers(text: str, cargo: list[tuple[int, CargoItem]]) -> None:
    """Give each UN number in the text to the cargo line it belongs to.

    A UN number belongs to the last cargo line that starts before it
    ("2 pallets of paint UN1263 and ..."). If it comes before every cargo
    line, it goes to the first line. With one cargo line, it always goes there.
    """
    if not cargo:
        return
    for match in UN_PATTERN.finditer(text):
        un_number = "UN" + match.group(1)
        owner = cargo[0][1]
        for position, item in cargo:
            if position <= match.start():
                owner = item
        if owner.un_number is None:  # the first UN number for a line wins
            owner.un_number = un_number


def _parse_number(raw: str) -> float:
    """Read "6,000" and "6.000" as 6000, "2.5" and "2,5" as 2.5."""
    # A "," or "." followed by exactly three digits (and no more) is a
    # thousands separator: drop it.
    without_thousands = re.sub(r"[.,](?=\d{3}(?!\d))", "", raw)
    # Any comma left is a decimal comma (European style).
    return float(without_thousands.replace(",", "."))


def _find_weight_kg(text: str) -> float | None:
    """Total weight in kg, or None if the text gives no weight.

    If several weights appear ("25 kg cement bags ..., total 2,400 kg"), the
    one labelled "total", "weighing" or "gross" wins; otherwise the largest.
    """
    labelled = []
    all_weights = []
    for match in WEIGHT_PATTERN.finditer(text):
        kg = _parse_number(match.group(1))
        if match.group(2).lower().startswith("t"):  # t, ton(s), tonne(s)
            kg = kg * 1000
        if not math.isfinite(kg):
            # A number too long for a float ("999...999 kg") becomes the largest
            # float there is, so plan_vehicles rejects it as implausible
            # instead of us silently ignoring it. (JSON cannot store infinity.)
            kg = sys.float_info.max
        all_weights.append(kg)
        text_before = text[max(0, match.start() - 40):match.start()]
        if WEIGHT_LABEL.search(text_before):
            labelled.append(kg)
    if labelled:
        return labelled[0]
    if all_weights:
        return max(all_weights)
    return None


def _find_deadline_days(text: str, today: date) -> int | None:
    """Days until the goods must arrive, or None if no deadline is given.

    The result can be 0 or negative ("by 2020-01-01"); the planner then asks
    for a new deadline instead of planning.
    """
    match = DATE_DEADLINE_PATTERN.search(text)
    if match:
        try:
            target = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:  # e.g. "2026-13-45" is not a real date
            target = None
        if target is not None:
            return (target - today).days

    match = WEEKDAY_DEADLINE_PATTERN.search(text)
    if match:
        target_weekday = WEEKDAY_NUMBERS[match.group(1).lower()]
        days = (target_weekday - today.weekday()) % 7
        return days if days > 0 else 7  # "by Tuesday" said on a Tuesday = next week

    match = DAYS_DEADLINE_PATTERN.search(text)
    if match:
        number = int(match.group(1))
        if match.group(2).lower().startswith("week"):
            return number * 7
        return number

    if TOMORROW_PATTERN.search(text):
        return 1
    return None


# --------------------------------------------------------------------------
# Public functions
# --------------------------------------------------------------------------

def parse_request(text: str, today: date | None = None) -> ShipmentRequest:
    """Understand a shipping request written in plain English."""
    if today is None:
        today = date.today()
    text = "" if text is None else str(text)
    lowered = text.lower()

    origin, destination = _pick_origin_and_destination(lowered, _find_cities(lowered))
    cargo = _find_cargo(text)
    _attach_un_numbers(text, cargo)

    return ShipmentRequest(
        origin=origin,
        destination=destination,
        items=[item for _, item in cargo],
        total_weight_kg=_find_weight_kg(text),
        deadline_days=_find_deadline_days(text, today),
        raw_text=text,
    )


def missing_fields(req: ShipmentRequest) -> list[str]:
    """What we still need before planning: "origin", "destination", "cargo".

    Cargo counts as missing when there is no cargo line, or when any line has
    no valid pallet count (e.g. "-5 pallets" or "0 pallets").
    """
    missing = []
    if not req.origin:
        missing.append("origin")
    if not req.destination:
        missing.append("destination")
    if not req.items or any(item.pallets <= 0 for item in req.items):
        missing.append("cargo")
    return missing
