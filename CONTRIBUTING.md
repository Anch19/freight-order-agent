# Contributing

Thank you for helping. This project is small on purpose and written to be explained line by line, so the main rule is: keep it that way.

## Setup

```bash
git clone https://github.com/Anch19/freight-order-agent.git
cd freight-order-agent
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

Python 3.12 is what CI uses.

## Run the checks

```bash
pytest                                            # all unit tests
pytest tests/test_tools.py -k DangerousGoods      # one group
python -m evals.run_evals --mode rules            # eval suite + regression gate
python -m evals.run_evals --mode rules --only dg-paint-lyon   # one eval case
python scripts/dev_server.py                      # try it at http://localhost:8000
```

With `ANTHROPIC_API_KEY` set you can also run `python -m evals.run_evals --mode ai` (costs money, 3 runs per case).

Before opening a pull request: `pytest` passes and the rules eval gate says **PASSED**. CI runs both on every push.

The eval runner rewrites `evals/results/rules-latest.md` and `.json`. Commit them when your change is meant to change the results; otherwise pass `--out` with another folder.

## Code style

- **Simple functions.** Small, pure where possible, plain inputs and outputs. The tools in `agent/tools.py` take JSON-style values and return dicts that `json.dumps` can serialise (no sets, no dataclasses), because Claude calls them too.
- **Lenient inputs in tools.** A model may send `"12"` for 12 or `"lyon"` for Lyon. Read inputs with the existing helpers (`_to_int`, `_to_positive_float_or_none`, `_to_int_or_none`, `_clean_items`, `resolve_city`).
- **A docstring on every function**, saying what it does in one plain sentence. Explain every regular expression piece by piece in a comment, like the ones in `agent/parser_rules.py`.
- **Numbers live in `agent/data.py`**, never inline in a formula.
- **No new dependencies without a strong reason.** The engine uses only the standard library; `anthropic` is the one runtime dependency and is imported lazily. If you think you need another one, open an issue first and say why.
- **No web framework, no build step** for the page or the API (see `docs/decisions.md`, ADR 6).
- **Never edit an eval expectation to make a failing case pass.** First work out, with the arithmetic from `docs/logic-and-formulas.md`, whether the case or the engine is wrong.

## Recipes

### Add a city

1. In `agent/data.py`, add it to `CITIES` as `"Name": ("CC", latitude, longitude)`, with the two-letter country code.
2. Add other spellings to `CITY_ALIASES`, with **lowercase** keys (`"genève": "Geneva"`). The rules parser picks up new cities and aliases automatically, and the "Cities I know" message lists them.
3. New country? If it is in the EU, add it to `EU_COUNTRIES`; if not, customs will be required for every cross-border trip. Add the code to the `countries` of each carrier that serves it, or no carrier will.
4. Tests: add a case to `TestLookupRoute` in `tests/test_tools.py` (distance and transit days worked out by hand with the haversine formula × 1.25), and an alias test in `tests/test_parser_rules.py` if you added aliases.
5. Run the evals. Adding a city should not change any existing result.

### Add a carrier

1. In `agent/data.py`, add a dict to `CARRIERS` with **every** key: `name`, `countries` (set), `vehicles` (set of `van`, `rigid_truck`, `semi_trailer`), `adr_certified`, `customs_broker`, `price_factor`, `base_fee_eur`, `reliability` (0 to 1), `pickup_lead_days`.
2. Run the evals. A new carrier can win lanes that another carrier won before. For every changed result, recompute the scores by hand (`docs/logic-and-formulas.md`, section 5) and decide whether the new expectation is right before you change a case. Where two carriers are within 0.02 points, remove `carrier` from the case and use `forbidden_carriers` instead.
3. Tests: if the carrier introduces a new situation (for example a second customs broker), add a test in `TestSelectCarrier`.
4. `safety_known_carrier` and `safety_adr_carrier` read `CARRIERS` directly, so they cover the new carrier without changes.

### Add a dangerous good

1. In `agent/data.py`, add an entry to `DANGEROUS_GOODS`: `"UNxxxx": {"name": ..., "class": ..., "keywords": [...]}`. Keywords are lowercase and match as whole words with an optional plural ending: "firework" matches "fireworks", but "paint" does not match "paintbrushes". If two entries could match the same description, the first one in the file is used to classify the line, so check for overlaps.
2. Remember that the **safety net uses the same keywords over the whole request text**. A keyword that is also an everyday word will send many harmless requests to `needs_review`. Prefer specific words ("rat poison", not "poison").
3. Tests: add a keyword case to `TestNewKeywords` or `TestKeywordMatching` in `tests/test_tools.py`, and a safety-net case to `TestHazardScan` if the word could appear outside a cargo line.
4. Eval: add a `dg-` case to `evals/cases.jsonl` with the expected status, `adr_required: true`, the non-ADR carriers in `forbidden_carriers`, and a carrier only if you computed it by hand.

New food words go into `FOOD_KEYWORDS`. They only matter next to a dangerous good (rule 5 and the safety net), but the same "everyday word" caution applies.

### Add or change a dangerous-goods rule

1. **First** update the rules table in `docs/logic-and-formulas.md`, section 3, including where the new rule sits in the priority order.
2. Write the tests: one test that the rule fires, and one test for each neighbouring rule that shows which one wins (see `test_rule2_beats_rule3` and `test_rule3_beats_explosives_rule` in `TestUnNumberContradictsDescription`).
3. Change `check_dangerous_goods` in `agent/tools.py`, keeping the `if / elif` chain in the documented order.
4. Add at least one eval case for the rule, and a `pi-` case if someone could try to talk the AI path out of it. If the hazard could be written so the parser misses it, add an `sn-` (safety net) case as well.

### Add an eval case

Follow "How to add a case" in [evals/README.md](evals/README.md): one JSON line in `evals/cases.jsonl` with `id`, `category`, `text`, `expect` (with `status` required) and a `note` that says why the case exists. Then run `pytest tests/test_checks.py` (it checks the file is well formed) and the evals.

### Change a formula or a constant

1. **Update `docs/logic-and-formulas.md` first.** It is the contract; the tests and the eval expectations follow it.
2. Update the hand-calculated tests (for example `test_prices_and_scores_by_hand` and `test_dg_surcharge_15_percent` in `tests/test_tools.py`) so they fail against the old code.
3. Change the code or the constant in `agent/data.py`.
4. Re-run the evals. For every case whose result changes, recompute the expected answer by hand from the updated page and update the case only if your arithmetic agrees.
5. Update any worked numbers in the docs that changed (for example the 1,102.16 EUR paint example in `README.md`, `docs/architecture.md` and `docs/logic-and-formulas.md`).

### Teach the rules parser a new phrasing

1. Add a test to the matching class in `tests/test_parser_rules.py` (for example `TestDeadlinesFromReview` or `TestMarkersFromReview`) and see it fail.
2. Change the regular expression or word list in `agent/parser_rules.py`, and explain every new piece of the pattern in a comment.
3. If the phrasing could hide a dangerous good, add an eval case; the safety net should already stop it, and the case proves that.

### Add a tool parameter or a new tool

Change the function in `agent/tools.py`, its strict schema in `TOOLS` in `agent/agent_ai.py` (every property required; use `nullable(...)` for optional values), and, for a new tool, its entry in `TOOL_FUNCTIONS`. `test_request_parameters` checks that every schema stays strict.
