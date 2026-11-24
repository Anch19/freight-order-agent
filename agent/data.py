"""Reference data and constants.

Everything a planner needs to "know" lives here, in one file, as plain Python.
Change a number here and every part of the system (rules path, AI path, tests,
evals) uses the new value. Explanations for every constant are in
docs/logic-and-formulas.md.

All carriers are fictional. The dangerous-goods data is a small, simplified
teaching subset of the ADR rules — NOT a compliance tool.
"""

from __future__ import annotations

# --------------------------------------------------------------------------
# Constants used in the formulas (see docs/logic-and-formulas.md)
# --------------------------------------------------------------------------

ROAD_FACTOR = 1.25                 # roads are ~25% longer than the straight line
AVG_TRUCK_SPEED_KMH = 65           # average including traffic, ramps, breaks
MAX_DRIVING_HOURS_PER_DAY = 9      # EU driving-time rule (Regulation 561/2006)
DEFAULT_PALLET_WEIGHT_KG = 400     # assumed when the customer gives no weight
LOADING_METERS_PER_PALLET = 0.4    # EUR pallet 1.2 x 0.8 m on a 2.4 m wide trailer
DG_SURCHARGE_RATE = 0.15           # +15% price for dangerous-goods (ADR) transport
CUSTOMS_FEE_EUR = 75.0             # flat fee when a shipment leaves the EU
COST_WEIGHT = 0.7                  # carrier score: how much price matters...
RELIABILITY_WEIGHT = 0.3           # ...and how much on-time reliability matters

EU_COUNTRIES = {"DE", "FR", "LU", "BE", "NL", "AT", "IT"}

# --------------------------------------------------------------------------
# Cities: name -> (country code, latitude, longitude)
# --------------------------------------------------------------------------

CITIES: dict[str, tuple[str, float, float]] = {
    "Saarbrücken": ("DE", 49.2402, 6.9969),
    "St. Ingbert": ("DE", 49.2775, 7.1167),
    "Walldorf": ("DE", 49.3064, 8.6428),
    "Frankfurt": ("DE", 50.1109, 8.6821),
    "Stuttgart": ("DE", 48.7758, 9.1829),
    "Munich": ("DE", 48.1351, 11.5820),
    "Cologne": ("DE", 50.9375, 6.9603),
    "Hamburg": ("DE", 53.5511, 9.9937),
    "Berlin": ("DE", 52.5200, 13.4050),
    "Luxembourg": ("LU", 49.6116, 6.1319),
    "Strasbourg": ("FR", 48.5734, 7.7521),
    "Paris": ("FR", 48.8566, 2.3522),
    "Lyon": ("FR", 45.7640, 4.8357),
    "Brussels": ("BE", 50.8503, 4.3517),
    "Amsterdam": ("NL", 52.3676, 4.9041),
    "Rotterdam": ("NL", 51.9244, 4.4777),
    "Vienna": ("AT", 48.2082, 16.3738),
    "Milan": ("IT", 45.4642, 9.1900),
    "Zurich": ("CH", 47.3769, 8.5417),   # Switzerland: outside the EU -> customs
}

# Other spellings people type. Keys are lowercase.
CITY_ALIASES: dict[str, str] = {
    "saarbruecken": "Saarbrücken",
    "saarbrucken": "Saarbrücken",
    "st ingbert": "St. Ingbert",
    "sankt ingbert": "St. Ingbert",
    "frankfurt am main": "Frankfurt",
    "münchen": "Munich",
    "muenchen": "Munich",
    "munchen": "Munich",
    "köln": "Cologne",
    "koeln": "Cologne",
    "koln": "Cologne",
    "wien": "Vienna",
    "milano": "Milan",
    "zürich": "Zurich",
    "zuerich": "Zurich",
    "bruxelles": "Brussels",
    "brussel": "Brussels",
    "luxemburg": "Luxembourg",
}

# --------------------------------------------------------------------------
# Vehicles, smallest first. The planner picks the smallest one that fits.
# --------------------------------------------------------------------------

VEHICLES: list[dict] = [
    {"type": "van", "label": "Van (3.5 t)", "max_pallets": 6, "max_weight_kg": 1_200, "rate_per_km": 0.85},
    {"type": "rigid_truck", "label": "Rigid truck (7.5 t)", "max_pallets": 15, "max_weight_kg": 2_800, "rate_per_km": 1.20},
    {"type": "semi_trailer", "label": "Semi-trailer (40 t, 13.6 m)", "max_pallets": 33, "max_weight_kg": 24_000, "rate_per_km": 1.60},
]

# --------------------------------------------------------------------------
# Carriers (fictional)
# --------------------------------------------------------------------------

CARRIERS: list[dict] = [
    {
        "name": "Saar Logistik",
        "countries": {"DE", "FR", "LU"},
        "vehicles": {"van", "rigid_truck", "semi_trailer"},
        "adr_certified": True,     # may carry dangerous goods
        "customs_broker": False,   # can handle export/import paperwork
        "price_factor": 1.00,      # multiplies the per-km rate
        "base_fee_eur": 120.0,     # fixed fee per vehicle
        "reliability": 0.95,       # share of past deliveries on time
        "pickup_lead_days": 1,     # days until they can collect
    },
    {
        "name": "RheinFracht",
        "countries": {"DE", "NL", "BE", "FR"},
        "vehicles": {"rigid_truck", "semi_trailer"},
        "adr_certified": False,
        "customs_broker": False,
        "price_factor": 0.90,
        "base_fee_eur": 100.0,
        "reliability": 0.90,
        "pickup_lead_days": 1,
    },
    {
        "name": "Alpen Express",
        "countries": {"DE", "AT", "IT", "CH"},
        "vehicles": {"van", "rigid_truck", "semi_trailer"},
        "adr_certified": True,
        "customs_broker": True,
        "price_factor": 1.15,
        "base_fee_eur": 150.0,
        "reliability": 0.97,
        "pickup_lead_days": 0,
    },
    {
        "name": "EuroBudget Trans",
        "countries": {"DE", "FR", "LU", "BE", "NL", "AT", "IT"},
        "vehicles": {"rigid_truck", "semi_trailer"},
        "adr_certified": False,
        "customs_broker": False,
        "price_factor": 0.80,
        "base_fee_eur": 80.0,
        "reliability": 0.82,
        "pickup_lead_days": 2,
    },
    {
        "name": "Hanse Cargo",
        "countries": {"DE", "NL", "BE"},
        "vehicles": {"rigid_truck", "semi_trailer"},
        "adr_certified": True,
        "customs_broker": False,
        "price_factor": 1.05,
        "base_fee_eur": 110.0,
        "reliability": 0.93,
        "pickup_lead_days": 1,
    },
    {
        "name": "QuickVan Kurier",
        "countries": {"DE", "FR", "LU", "BE", "NL"},
        "vehicles": {"van"},
        "adr_certified": False,
        "customs_broker": False,
        "price_factor": 1.20,
        "base_fee_eur": 60.0,
        "reliability": 0.96,
        "pickup_lead_days": 0,
    },
]

# --------------------------------------------------------------------------
# Dangerous goods: a small teaching subset of the UN / ADR list.
# "class" is the ADR hazard class. "keywords" let us recognise the product
# even when the customer does not write the UN number.
# --------------------------------------------------------------------------

DANGEROUS_GOODS: dict[str, dict] = {
    "UN1263": {"name": "Paint", "class": "3", "keywords": ["paint", "lacquer", "varnish"]},
    "UN1090": {"name": "Acetone", "class": "3", "keywords": ["acetone"]},
    "UN1993": {"name": "Flammable liquid, n.o.s.", "class": "3", "keywords": ["solvent", "thinner"]},
    "UN1203": {"name": "Petrol (gasoline)", "class": "3", "keywords": ["petrol", "gasoline"]},
    "UN1202": {"name": "Diesel fuel", "class": "3", "keywords": ["diesel"]},
    "UN1950": {"name": "Aerosols, flammable", "class": "2.1", "keywords": ["aerosol", "spray can"]},
    "UN1072": {"name": "Oxygen, compressed", "class": "2.2", "keywords": ["oxygen cylinder"]},
    "UN3480": {"name": "Lithium-ion batteries", "class": "9", "keywords": ["lithium battery", "lithium batteries", "lithium-ion"]},
    "UN1789": {"name": "Hydrochloric acid", "class": "8", "keywords": ["hydrochloric acid"]},
    "UN1830": {"name": "Sulphuric acid", "class": "8", "keywords": ["sulphuric acid", "sulfuric acid"]},
    "UN2588": {"name": "Pesticide, solid, toxic", "class": "6.1", "keywords": ["pesticide", "insecticide", "herbicide", "rat poison", "rodenticide"]},
    "UN0336": {"name": "Fireworks", "class": "1", "keywords": ["firework"]},
    "UN2910": {"name": "Radioactive material, excepted package", "class": "7", "keywords": ["radioactive"]},
}

# Words that mean "this is food". Food must not share a vehicle with
# toxic (class 6.1) goods.
FOOD_KEYWORDS: list[str] = [
    "food", "bread", "cheese", "fruit", "vegetable", "meat", "chocolate",
    "coffee", "flour", "pasta", "rice", "sugar", "snack", "beverage", "juice",
    "apple", "banana", "potato", "tomato", "milk", "egg", "fish", "cereal",
    "grain", "grocery", "groceries", "dairy", "bakery",
    "beer", "wine", "water", "drink", "soda",
]
