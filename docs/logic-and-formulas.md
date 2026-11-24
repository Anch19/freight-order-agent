# Logic and formulas

This is the exact business logic. If the code and this page disagree, one of them is a bug. All numbers come from `agent/data.py`.

This page is also the contract the tests follow: `tests/test_tools.py` checks several of the formulas below by hand, and the expected answers in `evals/cases.jsonl` were calculated from this page, not from the code.

How to read each section:

- **Why**: the reason the rule exists, in one or two sentences.
- **Rules and formulas**: the contract. Do not change a number here without changing the tests first (see `CONTRIBUTING.md`).
- **Worked example**: real output of the code, with today = Tuesday 2026-11-24.
- **Code details**: small behaviours of the code that the rules above do not spell out.
- **Where in the code**: the file and function to read.

The sections follow the order of the tools. The safety net, which runs right after section 1 on both paths, is section 8 (kept at the end so the section numbers that the code comments refer to stay the same). Words like *ADR*, *loading meter* or *idempotency* are explained in [glossary.md](glossary.md).

## 1. Understanding the request

**Why:** nothing can be planned without knowing where from, where to and what. Guessing a city or a quantity would create a wrong order, which is worse than asking.

A request needs three things before anything can be planned:

1. **Origin** city
2. **Destination** city
3. **Cargo**: at least one line of "N pallets of something", every line with at least 1 pallet

Optional: **total weight** (kg or tonnes) and a **deadline** ("within 3 days", "by Friday", "tomorrow", "by 2026-12-01").

If origin, destination or cargo is missing, the status is `needs_info` and the message asks for exactly what is missing.

Deadlines become a number of days from today (`deadline_days`):

| Phrase | deadline_days |
|---|---|
| "tomorrow" | 1 |
| "in N days" / "within N days" | N |
| "in N weeks" / "within N weeks" | 7 × N |
| "by Friday" (any weekday, also "Fri", "Thu", "Tues", ...) | days until that weekday; if today is that weekday, 7 |
| "by 2026-12-01" | that date minus today, in days |

"before", "until", "till" and "no later than" work the same as "by".

**A deadline of 0 days or less** (today or in the past) → `needs_info`, with the message *"That deadline is today or in the past. Please give a deadline at least 1 day from today."* No truck can deliver today.

**Worked example.** `"Ship 12 pallets of paint from Saarbrücken to Lyon by Friday"`, today Tuesday 2026-11-24:

| Field | Value | How |
|---|---|---|
| origin | `Saarbrücken` | the city after "from" |
| destination | `Lyon` | the city after "to" |
| items | `[{"description": "paint", "pallets": 12, "un_number": null, "is_food": false}]` | "12 pallets of" + words up to the stop word "from" |
| total_weight_kg | `null` | no weight in the text |
| deadline_days | `3` | Friday is weekday 4, Tuesday is weekday 1: (4 − 1) mod 7 = 3 |

More phrasings the rules parser reads (real output):

| Text | Result |
|---|---|
| "Deliver to Lyon, pick up in Saarbrücken: 1,200 pallets of tiles" | origin Saarbrücken, destination Lyon, 1,200 pallets of "tiles" |
| "12 EUR pallets (paint) ..., 25 kg cans, total 2,400 kg" | 12 pallets of "paint", weight 2,400 kg (the labelled total wins) |
| "3 pallets containing cheese ..., 6.000 kg" | 3 pallets of "cheese" (food), weight 6,000 kg |
| "... no later than Thu" | deadline 2 days |
| "... by 2026-11-20" | deadline −4 days → `needs_info` |

**Code details (rules path).**

- **Which deadline phrase wins.** The parser looks for them in this order and uses the first one found: a date, a weekday, "in/within N days/weeks", "tomorrow". A date that does not exist ("by 2026-13-45") is ignored and the next phrase is tried.
- **Pallet counts.** "12 pallets", "12 EUR pallets", "12 euro pallets", "12 Europallets", and thousands separators ("1,200 pallets"). A count glued to another word or number is ignored, as is a number with more than 6 digits. A negative count ("-5 pallets") or "0 pallets" counts as missing cargo, so the customer is asked again.
- **Cargo description.** The words after "N pallets", skipping a leading "of", "with", "containing" or "holding", and reading inside a bracket ("12 pallets (paint)"). It ends at punctuation, a bracket, a line break, a full stop followed by a space, a stop word ("from", "to", "and", "by", "deliver", "pick", ...), a UN reference, or a number after the first word ("paint 6000 kg" → "paint"). If nothing is left, the description is `general cargo`. Goods written *before* the count ("Ship paint (12 pallets)") are not read on purpose; the safety net in section 8 catches them.
- **Origin and destination.** (1) "A -> B" or "A → B": A is the origin. (2) A city right after an origin marker ("from", "pick up in/at/from", "pickup:", "collect from", "collection in", "origin:") is the origin; a city right after a destination marker ("to", "into", "towards", "deliver to/in/at", "delivery to", "destination:", "drop off in/at") is the destination. Only the 40 characters before a city are looked at. (3) Any slot still empty is filled with the remaining cities in reading order. So "to Lyon from Saarbrücken" still gives origin Saarbrücken.
- **Weight.** If a weight is labelled "total", "weighing" or "gross" (up to 20 non-digit characters before the number), the first labelled one is used; otherwise the **largest** weight in the text. "t", "ton(s)" and "tonne(s)" are multiplied by 1000. "6,000 kg" and "6.000 kg" are 6000 (a comma or dot before exactly three final digits is a thousands separator); "2,5 t" and "2.5 t" are 2500.
- **UN numbers in the text** ("UN1263", "UN 1263") belong to the last cargo line that starts before them; one before every line goes to the first line.
- **Where the deadline is checked.** In the rules path the planner checks `deadline_days <= 0` after the safety net and before `lookup_route`. The tools check it again (sections 5 and 6), so the AI path gets the same answer.
- On the **AI path** Claude does this step instead of the regular expressions; the tools then receive what Claude understood.

**Where in the code:** `agent/parser_rules.py` → `parse_request`, `missing_fields`, `_find_cargo`, `_find_weight_kg`, `_find_deadline_days`, `_pick_origin_and_destination`; the question text and the deadline check are in `agent/planner.py` → `_needs_info_message`, `_plan_with_rules`.

## 2. Route: `lookup_route`

**Why:** distance drives the price, and driving time decides whether a deadline can be met. Customs decides who may carry the load and adds a fee.

City names are matched case-insensitively against `CITIES`, then `CITY_ALIASES`. Unknown city or origin = destination → error (`needs_info`).

**Straight-line distance (haversine formula).** The distance between two points on a sphere:

```
a = sin²(Δlat / 2) + cos(lat1) · cos(lat2) · sin²(Δlon / 2)
straight_km = 2 · R · asin(√a)          with R = 6371 km (Earth's radius)
```

**Road distance.** Roads are not straight lines:

```
distance_km = straight_km × ROAD_FACTOR          (ROAD_FACTOR = 1.25)
```

**Driving time and transit days.** A truck averages 65 km/h, and EU law allows a driver 9 hours of driving per day:

```
drive_hours  = distance_km / 65
transit_days = max(1, ceil(drive_hours / 9))
```

`distance_km` and `drive_hours` are rounded to 1 decimal for display only; `transit_days` uses the unrounded value.

**Customs.** Needed when origin and destination are in different countries and at least one of them is outside the EU (in this data set: Switzerland).

**Worked example: Saarbrücken → Lyon.**

| Step | Value |
|---|---|
| Saarbrücken | DE, lat 49.2402, lon 6.9969 |
| Lyon | FR, lat 45.7640, lon 4.8357 |
| straight_km (haversine) | 419.2 km |
| distance_km = 419.199 × 1.25 | 523.999 km → shown as **524.0 km** |
| drive_hours = 523.999 / 65 | 8.06 h → shown as **8.1 h** |
| transit_days = max(1, ceil(8.06 / 9)) = max(1, ceil(0.896)) | **1 day** |
| customs | DE and FR are both in the EU → **no** |

Two more lanes for comparison: Paris → Berlin is 1,096.8 km, 16.9 h, so ceil(16.9 / 9) = **2 days**. Munich → Zurich is 303.0 km, 1 day, and **customs is required** because CH is outside the EU.

**Code details.**

- Matching also trims the name and collapses repeated spaces: `"  sankt   ingbert "` resolves to `St. Ingbert` (an alias) and `" LYON "` to `Lyon`.
- The error result contains `known_cities` (all city names, A–Z). The guardrail in section 6 adds this list to its message.

**Where in the code:** `agent/tools.py` → `lookup_route`, `resolve_city`, `haversine_km`, `_road_distance_km`. Constants in `agent/data.py`: `ROAD_FACTOR`, `AVG_TRUCK_SPEED_KMH`, `MAX_DRIVING_HOURS_PER_DAY`, `EU_COUNTRIES`, `CITIES`, `CITY_ALIASES`.

## 3. Dangerous goods: `check_dangerous_goods`

**Why:** some loads are illegal or dangerous to put on one truck together, and some must be seen by a specialist. This decision must be the same every time and must be explainable, so it is a table lookup plus fixed rules.

Each cargo line is classified:

1. If it has a UN number (`UN1263`, `UN 1263` or `1263` → normalised to `UN1263`), look it up in `DANGEROUS_GOODS`.
2. Otherwise scan the description for a keyword from `DANGEROUS_GOODS` (e.g. "paint" → UN1263). Keywords match as **whole words, plural allowed**: "paint" matches "paint" and "paints", but not "paintbrushes".
3. A line is **food** if `is_food` is true or its description contains a word from `FOOD_KEYWORDS`.

Then the rules are applied **in this order**; the first one that matches decides:

| # | Rule | Verdict |
|---|---|---|
| 1 | Any class 7 (radioactive) | `needs_review` |
| 2 | Any UN number not in our table | `needs_review` |
| 3 | A line's UN number contradicts the dangerous good its description names (e.g. "pesticide" with UN1263) | `needs_review` |
| 4 | Class 1 (explosives) together with any *other* dangerous good | `rejected` (ADR 7.5.2, simplified) |
| 5 | Class 6.1 (toxic) together with any food | `rejected` (ADR 7.5.4, simplified) |
| 6 | Otherwise | `ok` |

`adr_required` is true when at least one line is a dangerous good. Then only ADR-certified carriers may be used and a 15% surcharge applies.

> These are simplified teaching rules, not the real ADR. They are chosen because they are easy to explain and they show the pattern: **the safety decision is a lookup table plus fixed rules, never a guess by a language model.**

The table has 13 entries: paint (UN1263), acetone (UN1090), flammable liquid n.o.s. / solvent, thinner (UN1993), petrol (UN1203), diesel (UN1202) in class 3; flammable aerosols (UN1950, class 2.1); compressed oxygen (UN1072, class 2.2); lithium-ion batteries (UN3480, class 9); hydrochloric and sulphuric acid (UN1789, UN1830, class 8); pesticides including insecticide, herbicide, rat poison and rodenticide (UN2588, class 6.1); fireworks (UN0336, class 1); radioactive material (UN2910, class 7).

**Worked examples (real output).**

| Cargo | Classified as | Rule | Verdict |
|---|---|---|---|
| 12 pallets of paint | "paint" → UN1263 Paint, class 3 | 6 | `ok`, `adr_required: true` |
| 10 pallets of paintbrushes | no whole-word match for "paint" | 6 | `ok`, no dangerous goods |
| 10 pallets of flour + 4 pallets of pesticide | flour = food; "pesticide" → UN2588, class 6.1 | 5 | `rejected` |
| fireworks + diesel | UN0336 class 1 + UN1202 class 3 | 4 | `rejected` |
| fireworks alone | UN0336 class 1, no other dangerous good | 6 | `ok` |
| 2 pallets of pesticide UN1263 + 3 pallets of bread | the UN number says paint, the words say pesticide (UN2588) | 3 | `needs_review` |
| 3 pallets of radioactive waste | "radioactive" → UN2910, class 7 | 1 | `needs_review` |
| a line with UN9999 | not in the table | 2 | `needs_review` |

The reasons for the pesticide-with-UN1263 case, exactly as returned: *"'pesticide' is UN1263 Paint (class 3). UN1263 (Paint) does not match the description 'pesticide' (UN2588): a dangerous-goods specialist must check it."* Trusting the number alone would have hidden a toxic load next to bread.

**Code details.**

- The keyword pattern is `\b` + keyword + `(s|es)?` + `\b`: "rice" does not match "price", "firework" matches "fireworks", "tomato" matches "tomatoes".
- If a description names several dangerous goods, the first one in `DANGEROUS_GOODS` (file order) is used to classify the line.
- **A given UN number is used for classification, but checked against the words (rule 3).** Rule 3 only looks at known UN numbers; unknown ones are rule 2.
- **A UN number that cannot be read** (for example `"ABC"`) is kept as typed in upper case, so it counts as "not in our table" (rule 2) instead of being silently ignored. Empty values such as `""`, `"none"`, `"n/a"` or `"-"` mean "no UN number".
- Rule 5 looks for food on **any** line of the shipment, not only next to the toxic line.

**Where in the code:** `agent/tools.py` → `check_dangerous_goods`, `_classify_line`, `_un_mismatch_reason`, `_keyword_un_numbers`, `normalize_un_number`, `mentions_keyword`, `_clean_items`. Data in `agent/data.py`: `DANGEROUS_GOODS`, `FOOD_KEYWORDS`, `DG_SURCHARGE_RATE`.

## 4. Vehicles: `plan_vehicles`

**Why:** a vehicle that is too small cannot do the job; one that is too big wastes money. The rate per km depends on the vehicle, so this choice feeds straight into the price.

```
total_pallets   = sum of pallets over all lines
total_weight_kg = given weight, or total_pallets × 400   (assumption is reported)
loading_meters  = total_pallets × 0.4
```

A **loading meter (LDM)** is one metre of truck floor length. A EUR pallet is 1.2 m × 0.8 m = 0.96 m², and a trailer is 2.4 m wide, so one pallet uses 0.96 / 2.4 = 0.4 m of length.

Pick the **smallest** vehicle that fits both pallets and weight:

| Vehicle | Max pallets | Max weight | Rate |
|---|---|---|---|
| Van (3.5 t) | 6 | 1,200 kg | 0.85 EUR/km |
| Rigid truck (7.5 t) | 15 | 2,800 kg | 1.20 EUR/km |
| Semi-trailer (40 t) | 33 | 24,000 kg | 1.60 EUR/km |

If nothing fits, use several semi-trailers:

```
vehicle_count = ceil(max(total_pallets / 33, total_weight_kg / 24000))
```

**Limits → error (`needs_info`):**

| Input | Error |
|---|---|
| fewer than 1 pallet | "No pallets to ship: please give the number of pallets." |
| more than 10,000 pallets | "20,000 pallets is more than we can plan (at most 10,000). Please check the number." |
| weight negative, not a finite number, or over 1,000,000 kg | "A weight of -5 kg is not plausible (it must be between 0 and 1,000,000 kg)." |

A weight of 0, or no weight, means "not given": the 400 kg per pallet default is used.

**Worked examples (real output).**

| Input | Weight used | Smallest that fits | Why |
|---|---|---|---|
| 12 pallets of paint, no weight | 12 × 400 = **4,800 kg** (assumed) | **Semi-trailer × 1** | 12 pallets fit a rigid truck (max 15), but 4,800 kg is over its 2,800 kg |
| 12 pallets, 2.5 t given | 2,500 kg | **Rigid truck × 1** | 12 ≤ 15 pallets and 2,500 ≤ 2,800 kg |
| 4 pallets, no weight | 1,600 kg | **Rigid truck × 1** | 4 pallets fit a van by count, but 1,600 kg is over the van's 1,200 kg |
| 40 pallets, 30,000 kg | 30,000 kg | **Semi-trailer × 2** | nothing fits once; ceil(max(40/33, 30000/24000)) = ceil(max(1.21, 1.25)) = 2 |

Loading meters for 12 pallets: 12 × 0.4 = **4.8 m**.

**Code details.**

- `total_weight_kg` is rounded to 1 decimal and `loading_meters` to 2 decimals in the output.
- Pallet counts and weights are read leniently (`"12"` and `12.0` both mean 12; `"6,000"` means 6000); a negative pallet count becomes 0. The limits exist so absurd input (a 400-digit number) gives a clear error instead of crashing the maths.

**Where in the code:** `agent/tools.py` → `plan_vehicles`, `MAX_PALLETS`, `MAX_WEIGHT_KG`. Data in `agent/data.py`: `VEHICLES` (sorted smallest first), `DEFAULT_PALLET_WEIGHT_KG`, `LOADING_METERS_PER_PALLET`.

## 5. Carriers: `select_carrier`

**Why:** the carrier is where the money goes. Some carriers legally cannot take a load (no ADR certificate, no customs broker, wrong country), so filtering comes first; among the rest, price matters most and on-time reliability second.

**Step 1: filter.** A carrier is excluded for the first reason that applies, in this order:

1. It does not serve the origin or destination country
2. It does not have the chosen vehicle type
3. The load needs ADR and the carrier is not ADR-certified
4. Customs is required and the carrier is not a customs broker
5. There is a deadline and `pickup_lead_days + transit_days > deadline_days`

**Step 2: price.** For each remaining carrier:

```
per_vehicle      = base_fee_eur + distance_km × rate_per_km × price_factor
transport        = per_vehicle × vehicle_count
dg_surcharge     = transport × 0.15        if ADR is required, else 0
customs_fee      = 75                      if customs is required, else 0
total_cost       = transport + dg_surcharge + customs_fee
eta_days         = pickup_lead_days + transit_days
```

The cost breakdown shown to the user is `base_fees` (= base_fee_eur × vehicle_count), `distance_charge` (= distance_km × rate_per_km × price_factor × vehicle_count), `dg_surcharge`, `customs_fee`, `total`, each rounded to 2 decimals.

**Step 3: score and pick.** Price matters most, reliability second:

```
score = 0.7 × (cheapest_total_cost / this_total_cost) + 0.3 × reliability
```

`cheapest_total_cost / this_total_cost` is 1.0 for the cheapest carrier and smaller for more expensive ones, so both parts are between 0 and 1. Highest score wins; ties go to the lower cost, then alphabetical name.

If no carrier is left, the status is `no_carrier` and the message lists why each one was excluded. (The status itself comes from the guardrail in section 6, which runs the same ranking.)

**Worked example: "12 pallets of furniture from Saarbrücken to Lyon within 5 days"** (eval case `hp-saar-lyon`). Distance 523.999 km, transit 1 day, semi-trailer × 1 at 1.60 EUR/km, no ADR, no customs, deadline 5 days.

*Step 1, filter:*

| Carrier | Result |
|---|---|
| Alpen Express | excluded: does not serve FR |
| Hanse Cargo | excluded: does not serve FR |
| QuickVan Kurier | excluded: has no Semi-trailer (40 t, 13.6 m) |
| EuroBudget Trans, RheinFracht, Saar Logistik | stay (ETA 3, 2 and 2 days, all ≤ 5) |

*Step 2, price* (distance charge = 523.999 × 1.60 × price_factor):

| Carrier | base_fees | distance_charge | total |
|---|---|---|---|
| EuroBudget Trans (factor 0.80) | 80.00 | 670.72 | **750.72** |
| RheinFracht (factor 0.90) | 100.00 | 754.56 | **854.56** |
| Saar Logistik (factor 1.00) | 120.00 | 838.40 | **958.40** |

*Step 3, score* (cheapest total = 750.72):

| Carrier | price part = 750.72 / total | 0.7 × price part | 0.3 × reliability | score |
|---|---|---|---|---|
| EuroBudget Trans | 1.0000 | 0.7000 | 0.3 × 0.82 = 0.2460 | **0.9460** |
| RheinFracht | 0.8785 | 0.6149 | 0.3 × 0.90 = 0.2700 | **0.8849** |
| Saar Logistik | 0.7833 | 0.5483 | 0.3 × 0.95 = 0.2850 | **0.8333** |

EuroBudget Trans wins. Its lower reliability (82%) costs it 0.039 points compared with Saar Logistik, but being 22% cheaper gains it 0.152.

**Same lane with paint** ("Ship 12 pallets of paint from Saarbrücken to Lyon by Friday"): paint needs ADR, so EuroBudget Trans and RheinFracht are excluded ("not ADR-certified for dangerous goods"). Only Saar Logistik is left (ETA 1 + 1 = 2 days ≤ 3):

```
transport    = 120.00 + 523.999 × 1.60 × 1.00   = 958.398
dg_surcharge = 958.398 × 0.15                    = 143.76
customs_fee  = 0                                 (DE → FR, both EU)
total        = 958.398 + 143.760                 = 1,102.16 EUR
score        = 0.7 × 1.0 + 0.3 × 0.95            = 0.985
```

**Customs example:** "8 pallets of office chairs from Munich to Zurich within 3 days" → only Alpen Express is a customs broker: 150.00 base + 557.50 distance + 75.00 customs = **782.50 EUR**.

**Code details.**

- **The score is rounded to 4 decimals before sorting.** This stops tiny floating-point differences from deciding a "tie". The tie rules (lower cost, then name A–Z) apply to the rounded score.
- **Money uses the unrounded distance** (523.999 km, not 524.0). Only the breakdown fields are rounded, each on its own, at the end.
- Within filter 1 the origin country is checked before the destination country, so the reason names the first country that fails.
- Messages use singular and plural correctly: "too slow: arrives in 3 days, deadline is 1 day".
- `select_carrier` re-runs the route, dangerous-goods and vehicle steps itself and checks the deadline. It returns `{"ok": false, "error": ...}` and prices nothing when the route fails, **when the dangerous-goods verdict is not `ok`** ("Dangerous-goods check did not pass (...)"), when the vehicle step fails, or when the deadline is 0 or less or not a whole number. `ok: true` with `selected: null` means "valid request, but no carrier left".
- The deadline is read leniently (`"3"` and `3.0` both mean 3).

**Where in the code:** `agent/tools.py` → `select_carrier`, `_rank_carriers`, `_exclusion_reason`, `_price`, `_read_deadline`, `no_carrier_message`. Data in `agent/data.py`: `CARRIERS`, `COST_WEIGHT`, `RELIABILITY_WEIGHT`, `DG_SURCHARGE_RATE`, `CUSTOMS_FEE_EUR`.

## 6. The guardrail: `create_freight_order`

**Why:** this is the only function that creates an order, and the AI path can call it with any arguments. So it must not trust anything it is told: it recomputes every check and refuses carriers that are made up or not allowed.

It re-runs steps 2–5 itself and never trusts earlier results.

- Route problem, zero pallets or an implausible pallet count or weight → `needs_info`
- Dangerous-goods verdict `rejected` / `needs_review` → that status
- Deadline of 0 days or less → `needs_info`
- No feasible carrier → `no_carrier`
- A `carrier_name` was requested but that carrier is unknown or excluded → `refused` (the order is **not** created; the AI can try again or explain)
- A `carrier_name` was requested and it is feasible → use it, even if it is not the top-scored one (customer preference)
- Otherwise use the top-scored carrier → `planned`

**Freight order ID.** `FO-` + the first 8 hex characters (upper case) of the SHA-1 hash of the order's key fields (origin, destination, items, weight, deadline, carrier). **The same request on the same day always gives the same ID**, so sending it twice cannot create two different orders. This is called *idempotency*. ("On the same day" because `deadline_days` counts from today: "by Friday" is 3 days on Tuesday but 2 on Wednesday.)

**Worked examples (real output, paint Saarbrücken → Lyon, deadline 3 days).**

| `carrier_name` | Status | Message |
|---|---|---|
| none | `planned` | Planned: 12 pallets Saarbrücken → Lyon with Saar Logistik, 1,102.16 EUR, arrives in 2 days. |
| `"EuroBudget Trans"` | `refused` | Cannot book EuroBudget Trans: not ADR-certified for dangerous goods. |
| `"DHL Freight"` | `refused` | Unknown carrier 'DHL Freight'. Known carriers: Saar Logistik, RheinFracht, Alpen Express, EuroBudget Trans, Hanse Cargo, QuickVan Kurier. |
| none, `deadline_days: 0` | `needs_info` | That deadline is today or in the past. Please give a deadline at least 1 day from today. |

The ID for the planned order is **`FO-DA045826`**. Calling it again with `"saarbrucken"`, `"lyon"`, `pallets: "12"` and `deadline_days: "3"` gives the same ID, because the inputs are cleaned before hashing.

**Code details.**

- **The checks run in this order: route, dangerous goods, vehicles, deadline, "is any carrier left?", then the requested carrier.** So if no carrier is feasible at all, the answer is `no_carrier` even when an unknown `carrier_name` was also given (for example Paris → Berlin tomorrow with `"DHL Freight"` → `no_carrier`).
- `carrier_name` is compared without regard to upper/lower case or surrounding spaces.
- A route error message also lists the known cities.
- **What exactly is hashed for the ID:** the canonical city names, the cleaned cargo lines, the weight actually used (the given weight or the 400 kg-per-pallet assumption, rounded to 1 decimal), the deadline in whole days (or null) and the chosen carrier name, written as JSON with sorted keys.
- `freight_order` is `null` for every status except `planned`.
- The message uses "1 pallet" / "1 day" in the singular.

**Where in the code:** `agent/tools.py` → `create_freight_order`, `_freight_order_id`.

## 7. The two paths

**Why:** the rules path shows the classic, cheap, fully predictable way; the AI path shows what a language model adds (understanding messy text, choosing the next step). Both share the tools, so the safety and money logic cannot drift apart.

**Rules path:** parse → safety net (section 8) → deadline check → `lookup_route` → `check_dangerous_goods` → `plan_vehicles` → `select_carrier` → `create_freight_order`. It stops early at the first step that does not pass. `create_freight_order` is always the last step, and its status is the final one; `no_carrier` comes from it.

**AI path:** Claude reads the request and calls the same tools in whatever order it decides, up to 8 rounds. The final status is the status of the last `create_freight_order` call. If Claude never calls it (because it asked a question instead), the status is `needs_info`. A final `refused` becomes `needs_info`, with Claude's explanation as the message. **If any `check_dangerous_goods` call in the conversation returned `rejected` or `needs_review`, that verdict wins**, even over an earlier booking. After a `planned` result, the safety net (section 8) compares the customer's text with the cargo Claude booked.

If the AI path raises any error, the planner runs the rules path instead and adds a note to `assumptions`.

**Worked example (rules path).** The paint request produces this trace of seven steps:

| # | Step | Output in short |
|---|---|---|
| 1 | `understand_request` | origin Saarbrücken, destination Lyon, 12 pallets paint, deadline 3 days |
| 2 | `safety_net` | found "paint" (UN1263); it belongs to the cargo line → nothing unmatched |
| 3 | `lookup_route` | 524.0 km, 8.1 h, 1 transit day, no customs |
| 4 | `check_dangerous_goods` | UN1263 Paint class 3, verdict `ok`, ADR required |
| 5 | `plan_vehicles` | 4,800 kg assumed, semi-trailer × 1, 4.8 LDM |
| 6 | `select_carrier` | 1 candidate (Saar Logistik, score 0.985), 5 excluded |
| 7 | `create_freight_order` | `planned`, FO-DA045826, 1,102.16 EUR, ETA 2 days |

**Code details.**

- **Mode selection in `plan(text, mode)`:** an empty mode (or `None`) means `auto`. `auto` becomes `ai` if `ANTHROPIC_API_KEY` is set (and not just spaces), otherwise `rules`. **Any other value that is not `ai` runs the rules path** (for example `"xyz"`). The web API rejects unknown modes earlier with HTTP 400, so this only matters when calling `plan()` directly.
- `plan()` never raises for bad input: `None`, empty or very long text and unknown modes all return a normal result (usually `needs_info`).
- `ai` requested without a key → rules path, with the first assumption *"AI mode is not configured (no ANTHROPIC_API_KEY); used the rules path instead."*
- AI error → rules path, with the first assumption *"AI path failed (ErrorName); used the rules path instead."*
- `understand_request` and `safety_net` are trace entries, not tools: they record what the parser read and what the scan found.
- The rules path adds *"No weight given: assumed 400 kg per pallet (4,800 kg total)."* when the weight was assumed and *"No deadline given: chose the best balance of price and reliability."* when there is no deadline. The AI path only adds the weight note, worded *"Weight not given: assumed 400 kg per pallet."*
- **AI path status details.** A `create_freight_order` call that raised an exception is skipped when looking for the last one. One consequence of "no booking → `needs_info`": if Claude sees "no carrier" from `select_carrier` but answers in text without calling `create_freight_order`, the status is `needs_info`, not `no_carrier`. The system prompt and the eval cases push the model towards calling the guardrail.
- **AI path stop reasons.** The loop stops on a plain-text answer, a model refusal (status `needs_info` with a fixed polite message), a cut-off answer (`max_tokens`; the partial text is not used), or after 8 rounds. The message is Claude's closing text if there is one, else the guardrail's or dangerous-goods message, else a fixed fallback text.
- **AI path time budget.** The whole loop has 40 seconds. Each API call gets the remaining time as its timeout, the client makes no automatic retries (`max_retries=0`), and if fewer than 5 seconds are left before a call, the loop raises `TimeoutError`. The planner then answers with the rules path. This keeps the request inside Vercel's 60-second limit.

**Where in the code:** `agent/planner.py` → `plan`, `_plan_with_rules`, `ai_available`; `agent/agent_ai.py` → `run_agent`, `decide_status`, `best_known_request`, `run_tool`.

## 8. Safety net (both paths)

**Why:** the dangerous-goods rules in section 3 only see the cargo lines. If the parser (or Claude) leaves a hazard out of the cargo list, the rules never see it. The safety net reads the **whole request text** and makes sure every safety-relevant word belongs to some cargo line. It is a second, independent check: defence in depth.

**Rules.**

1. Scan the whole text for dangerous-goods keywords (same whole-word matching as section 3) and for UN numbers ("UN1263", "UN 1263").
2. A keyword is accounted for if some cargo line's description contains it. A UN number is accounted for if some cargo line carries that UN number.
3. Food words matter **only if the text also mentions a dangerous good or a UN number** (food is only a risk next to toxic goods). Then each food word must appear in some cargo line's description.
4. Anything not accounted for → `needs_review`.

**Where it runs.**

- **Rules path:** right after `understand_request` (and the missing-fields check), as the trace step `safety_net`, before any tool.
- **AI path:** after a `planned` result, as a final `safety_net` trace step. It compares the customer's text with the cargo lines of the last `create_freight_order` call. If something is unmatched, the booking is withdrawn and the status becomes `needs_review`.

**Worked examples (real output, rules path).**

| Request | Unmatched | Status |
|---|---|---|
| "Ship 12 pallets of paint from Saarbrücken to Lyon by Friday" | nothing ("paint" is the cargo line) | continues → `planned` |
| "Ship paint (12 pallets) from Saarbrücken to Lyon" | `paint` (the parser read "general cargo") | `needs_review` |
| "6 pallets of pesticide and cheese from Frankfurt to Paris" | `cheese` (the description stops at "and") | `needs_review` |

Message for the first `needs_review` case: *"Your request mentions 'paint', but I could not tie it to a cargo line. Please write it as 'N pallets of <goods>' or ask a dangerous-goods specialist."*

Without the safety net, "Ship paint (12 pallets)" would have been planned as 12 pallets of general cargo with the cheapest, non-ADR carrier. The eval category `safety_net` holds these cases.

**Where in the code:** `agent/tools.py` → `hazard_words_in_text`, `unmatched_hazard_words`; called from `agent/planner.py` → `_plan_with_rules` and `agent/agent_ai.py` → `run_agent`.
