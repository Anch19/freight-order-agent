# Engineering before and after AI

This project deliberately contains both worlds: a rules path that could have been written fifteen years ago, and an AI path that could not. This page explains what each world did well, what is actually new, and what has not changed at all.

## How this work was done before language models

**By hand.** A dispatcher read the order by email or took it on the phone, looked up the distance in a road atlas or route planner, checked the dangerous-goods list in a binder or a table, called two or three carriers for prices and availability, and wrote the order. Knowledge lived in people's heads and in spreadsheets.

**With a transport management system (TMS).** Later, transport management systems (today, for example, SAP TM) took over the structured part. Orders arrived as structured data, often as EDI messages (fixed electronic formats exchanged between companies). The system then applied:

- **lookup tables** for distances, lanes, rates and carrier capabilities,
- **rule engines** for things like dangerous-goods compatibility and which carrier may take which load,
- **optimisation** (mathematical planning) to build tours and pick the cheapest feasible carrier,
- **charge calculation** from rate tables and surcharges.

**Free text was the weak spot.** When a request arrived as a sentence, either a person retyped it, or a parser with keyword lists and regular expressions tried to pull out the numbers and places. These parsers work well for the phrasings they were written for and fail on everything else.

**Quality came from specifications and tests.** Engineers wrote down the rules first, implemented them as small functions, and wrote unit tests with hand-calculated expected values. The same input always gave the same output, so a test that passed once kept passing.

In this repository that world is:

| Before AI | Here |
|---|---|
| Lookup tables (distances, rates, carriers) | `agent/data.py` |
| Rule engine for dangerous goods and carrier eligibility | `check_dangerous_goods`, `_exclusion_reason` in `agent/tools.py` |
| Charge calculation and carrier ranking | `_price`, `_rank_carriers` in `agent/tools.py` |
| Keyword and regex parsing of free text | `agent/parser_rules.py` |
| Fixed processing order | `_plan_with_rules` in `agent/planner.py` |
| Specification and unit tests | `docs/logic-and-formulas.md`, `tests/` |

## What is genuinely new

**1. Understanding language.** A language model reads "could you move a dozen pallets of wine from Frankfurt over to Vienna?" and understands that a dozen means 12. The regex parser cannot; the eval case `rb-a-dozen` fails in rules mode for exactly this reason. (The same case counts in AI mode; the AI evals that would put a number on this gap have not been run in this repository yet.) This is the biggest practical change: free text stops being the weak spot.

**2. The model chooses the order of steps.** In the rules path the order is written in code. In the AI path (`agent/agent_ai.py`) Claude decides what to call next based on what it has seen so far. It can ask a question instead of calling tools, or call `select_carrier` before `plan_vehicles`. This flexibility is useful for messy requests, and it is also a new source of mistakes.

**3. Tool calling.** The model does not need to be trusted with arithmetic or rules. It asks for a function to be run, with arguments in a declared JSON shape (strict tool schemas), and reads the result. This is what makes "AI understands, code decides" possible at all.

**4. Evaluation, not only unit tests.** A model's output can vary between runs, so one passing test proves little. The answer is an **eval suite**: many realistic requests, expected answers worked out independently, a pass rate with a minimum, hard safety rules that allow zero failures, and repeated runs to measure consistency (`evals/`). Unit tests check that a function is correct; evals check that the system behaves well on realistic input, and keep checking after every change.

**5. New kinds of failure, and checks for them.** A classic parser fails by not understanding. A model can also fail by inventing a carrier, by obeying an instruction hidden in the request (prompt injection), or by skipping a step. This project answers each with a specific check: `safety_known_carrier`, the four `prompt_injection` cases, and `ai_dg_checked_before_order`. One failure is shared by both worlds: leaving a word out. The regex parser can read "Ship paint (12 pallets)" as general cargo, and a model can drop a line from the cargo list. Both paths therefore run the same safety net over the whole request text.

## What did not change

**Money and safety must be deterministic and tested.** The price of a transport and whether a load is safe have one correct answer. That answer comes from the same functions on both paths, and those functions have unit tests with hand-calculated numbers (`tests/test_tools.py`). A model is never asked "is this safe?".

**Specification first.** `docs/logic-and-formulas.md` was written before the code and is the contract. The eval expectations were computed from it with a separate calculator, not from the engine. Writing the rules down first matters more with AI coding tools, not less, because generated code needs something to be checked against.

**Small, pure functions.** Each tool takes plain values and returns a plain dict, with no hidden state. That is what makes them easy to test, easy for a model to call, and easy to move behind another interface later.

**Guardrails at the boundary, and more than one.** The final booking step (`create_freight_order`) re-checks everything, the way a database constraint or an input validation does. Whoever calls it, a person, the rules path or a model, gets the same checks. Because a guardrail only sees what it is given, a second, independent layer (the safety net) checks the input against the customer's own words. Defence in depth is an old idea; it matters more when one of the callers is a model.

**Continuous integration.** Every push runs the unit tests and the eval gate (`.github/workflows/ci.yml`). A change that makes the answers worse does not get in, whether a person or a coding agent wrote it.

## Where AI belongs, in one table

| Task | Who does it here | Why |
|---|---|---|
| Read a messy sentence | Claude (AI path) or regex (rules path) | Language is ambiguous; this is where a model is clearly better |
| Decide the next step | Claude (AI path) or fixed code (rules path) | Useful flexibility, verified by the trace and the eval checks |
| Distance, transit time, price | Python | One correct answer; must be the same every time |
| Dangerous-goods verdict | Python | Safety; must be explainable and testable |
| Carrier choice | Python | Money and legal constraints |
| Final booking | Python guardrail | Must not depend on anyone having followed the rules |
| Writing the closing sentence | Claude | Low risk, and it reads better |
