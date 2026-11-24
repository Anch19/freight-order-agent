# Architecture

## One-picture overview

```mermaid
flowchart LR
    U["Shipping request<br/>(plain English)"] --> UI["Web page<br/>public/index.html"]
    UI -->|POST /api/plan| API["API endpoint<br/>api/plan.py"]
    API --> P{"planner.plan()<br/>pick a mode"}

    P -->|"no API key<br/>(classic path)"| R["Rules parser<br/>regex + lookup tables"]
    P -->|"API key set<br/>(AI path)"| A["AI agent<br/>Claude decides which<br/>tool to call next"]

    R --> T
    A --> T

    subgraph T["Deterministic tools (agent/tools.py) — same for both paths"]
        direction TB
        T1["lookup_route<br/>distance, transit days, customs"]
        T2["check_dangerous_goods<br/>UN numbers, ADR safety rules"]
        T3["plan_vehicles<br/>pallets → van / truck / trailer"]
        T4["select_carrier<br/>filter + score carriers"]
        T5["create_freight_order<br/>re-checks everything, then books"]
    end

    T --> O["Result: freight order<br/>or a clear question / rejection<br/>+ step-by-step trace"]
    O --> UI

    E["Evaluation suite<br/>evals/"] -.->|"runs 49 test requests<br/>(47 gated in rules mode)"| P
```

**The idea in one sentence:** the AI is only allowed to *understand* the request and *decide the order of steps*. Every decision that costs money or affects safety is made by plain, testable Python functions that are the same for both paths.

## Why two paths?

| | Rules path ("before AI") | AI path ("with AI") |
|---|---|---|
| Understands the text with | Regular expressions and keyword lists | Claude (large language model) |
| Order of steps | Fixed, written in code | Chosen by the model, step by step |
| Handles typos, odd phrasing | Poorly | Well |
| Same input → same output | Always | Usually (the eval suite measures how often) |
| Cost per request | Zero | A few cents |
| Safety rules | `agent/tools.py` | **The same** `agent/tools.py` |

The live demo runs the rules path by default (no API key needed, no cost). Setting `ANTHROPIC_API_KEY` switches on the AI path. If the AI call fails, the planner falls back to the rules path and says so.

## Module map

| File | Job | Uses AI? |
|---|---|---|
| `agent/models.py` | Data shapes (`CargoItem`, `ShipmentRequest`) | No |
| `agent/data.py` | Reference data: cities, vehicles, carriers, dangerous goods, constants | No |
| `agent/tools.py` | The five business tools. Pure functions, return plain dicts | No |
| `agent/parser_rules.py` | Text → `ShipmentRequest` with regex | No |
| `agent/agent_ai.py` | Claude tool-use loop over the same five tools | Yes |
| `agent/planner.py` | Entry point `plan(text, mode)`; picks the path, builds the result | No |
| `api/plan.py` | Vercel serverless endpoint `POST /api/plan` | No |
| `public/index.html` | The web page | No |
| `scripts/dev_server.py` | Local server: serves `public/` and `/api/plan` | No |
| `evals/` | Test requests with expected answers + the runner that scores both paths | No |
| `tests/` | Unit tests (pytest) | No |

## Request lifecycle: rules path

What happens to `"Ship 12 pallets of paint from Saarbrücken to Lyon by Friday"` when no API key is set (today = Tuesday 2026-11-24):

1. **Browser.** `public/index.html` sends `POST /api/plan` with `{"text": "...", "mode": "auto"}`.
2. **API checks.** `api/plan.py` refuses a body over 10 KB with HTTP 413 before reading it, and a broken `Content-Length` header with 400. Then `handle_request` checks that the body is a JSON object, that `text` is a non-empty string of at most 2,000 characters, and that `mode` is `auto`, `rules` or `ai`. Anything else gets HTTP 400 with a short error. It never sends a stack trace to the browser (HTTP 500 says only `"Internal error"`).
3. **Mode.** `agent/planner.py` → `plan` turns `auto` into `rules`, because `ANTHROPIC_API_KEY` is not set.
4. **Parse.** `agent/parser_rules.py` → `parse_request` finds origin Saarbrücken, destination Lyon, 12 pallets of paint, no weight, deadline 3 days. This is trace step `understand_request`.
5. **Missing fields?** `missing_fields` finds none. (If something were missing, the result would be `needs_info` with a question, and no tool would run.)
6. **Safety net.** `unmatched_hazard_words` scans the whole text for dangerous-goods words, UN numbers and (next to those) food words that no cargo line accounts for. Here it finds "paint", which belongs to the cargo line, so nothing is unmatched. This is trace step `safety_net`. An unmatched word would end the request with `needs_review`.
7. **Deadline.** 3 days is at least 1, so planning continues. (0 or less would end with `needs_info`.)
8. **Tools, in fixed order.** `lookup_route` (524.0 km, 1 day) → `check_dangerous_goods` (UN1263, class 3, `ok`, ADR required) → `plan_vehicles` (4,800 kg assumed, semi-trailer) → `select_carrier` (only Saar Logistik is left). Each call is appended to the trace. If the route, the dangerous-goods check or the vehicle step does not pass, the request ends there with that status.
9. **Guardrail, always last.** `create_freight_order` is called with the selected carrier's name (or none, if no carrier was left). It recomputes everything and books `FO-DA045826`. Its status is the final status; `no_carrier` also comes from here.
10. **Answer.** The planner returns the result shape below; the page shows the order, the cost breakdown, the assumptions and the trace under "How it decided".

## Request lifecycle: AI path

When `ANTHROPIC_API_KEY` is set, step 3 picks `ai` and `agent/agent_ai.py` → `run_agent` takes over. The diagram shows one typical run of the same request. The model may choose a different order or fewer calls; the guardrail does not depend on that order.

```mermaid
sequenceDiagram
    participant P as planner.plan()
    participant L as Tool loop<br/>agent_ai.py
    participant C as Claude API
    participant T as Tools<br/>agent/tools.py
    participant G as Guardrail<br/>create_freight_order

    P->>L: run_agent(text, today)
    L->>C: system prompt + 5 strict tool schemas<br/>+ today 2026-11-24 (Tuesday) + request text
    C-->>L: tool_use lookup_route
    L->>T: lookup_route(Saarbrücken, Lyon)
    T-->>L: 524.0 km, 1 transit day, no customs
    L->>C: tool_result
    C-->>L: tool_use check_dangerous_goods
    L->>T: check_dangerous_goods(items)
    T-->>L: UN1263 class 3, verdict ok, ADR required
    L->>C: tool_result
    C-->>L: tool_use select_carrier
    L->>T: select_carrier(..., deadline_days=3)
    T-->>L: Saar Logistik only, 1,102.16 EUR
    L->>C: tool_result
    C-->>L: tool_use create_freight_order
    L->>G: create_freight_order(..., carrier_name)
    G->>G: re-run route, DG, vehicles, deadline, carriers
    G-->>L: planned, FO-DA045826
    L->>C: tool_result
    C-->>L: end_turn with one or two sentences
    L->>L: decide_status(trace)
    L->>T: safety net, unmatched_hazard_words(text, booked items)
    T-->>L: nothing unmatched
    L-->>P: result with mode "ai"
```

What the loop does on each round (`run_agent`):

1. Check the time budget (40 seconds for the whole loop; fewer than 5 seconds left raises `TimeoutError`). Send the whole conversation to Claude, with the fixed system prompt and the five tool definitions, and the remaining time as the call's timeout.
2. If Claude asks for tools (`stop_reason == "tool_use"`), run each one in Python with `run_tool`, record it in the trace, and send all results back in one message. A tool that raises an exception becomes an error result (`is_error: true`) that Claude can read; the loop does not crash.
3. Otherwise stop: a plain-text answer (`end_turn`), a model refusal, or a cut-off answer (`max_tokens`).
4. After 8 rounds the loop stops anyway.

Then `decide_status` reads the **trace**, not Claude's text, to find the status and the freight order. Any `rejected` or `needs_review` from `check_dangerous_goods` anywhere in the trace wins; otherwise the last `create_freight_order` result decides. Claude's closing sentences only become the `message`. So the model cannot "say" an order into existence: only a `planned` answer from the guardrail creates one.

Finally, if the result is `planned`, the **safety net** compares the customer's own text with the cargo Claude booked. If the text names a dangerous good (or food next to one) that is missing from the booked cargo, the order is withdrawn and the status becomes `needs_review`. The guardrail can only check the cargo list it was given; the safety net checks that list against what the customer actually wrote.

What the AI path may and may not do:

| Claude may | Claude may not |
|---|---|
| Read the text and fill in the tool arguments | Compute a price, a distance or a transit time |
| Choose which tool to call next | Decide whether a load is safe |
| Ask the customer one question | Book a carrier the guardrail excludes (it gets `refused`) |
| Write the closing sentences | Invent a carrier (the guardrail answers "Unknown carrier") |

If the API call itself fails (network, authentication, rate limit, timeout), `run_agent` does not catch the error; `plan` catches it, runs the rules path and adds a note to `assumptions`. The Anthropic client is created with `max_retries=0`, so a slow or failing API leads to the rules answer quickly instead of to retries. The 40-second budget leaves time for that fallback inside Vercel's 60-second limit.

## Contract between modules

### Statuses

Every result has exactly one `status`:

| Status | Meaning |
|---|---|
| `planned` | A freight order was created |
| `needs_info` | Something required is missing or unusable (origin, destination, quantity, a deadline that is today or past, an implausible weight). `message` asks for it |
| `rejected` | The load is unsafe to ship as described (a dangerous-goods rule says no) |
| `needs_review` | A human specialist must decide (radioactive, unknown UN number, a UN number that contradicts the description, or a hazard word the safety net could not tie to a cargo line) |
| `no_carrier` | The request is valid but no carrier can do it (lane, deadline, capacity, ADR, customs) |

`create_freight_order` can also answer `refused` (an unknown or excluded carrier was requested). The planner never returns `refused`: on the AI path it becomes `needs_info`, and the rules path only ever requests the carrier that `select_carrier` just picked.

### Tool functions (`agent/tools.py`)

All inputs are plain JSON-style values so the same functions can be called by Python code **and** by the AI as tools. `items` is always a list of dicts: `{"description": str, "pallets": int, "un_number": str | None, "is_food": bool}`.

```python
lookup_route(origin: str, destination: str) -> dict
check_dangerous_goods(items: list[dict]) -> dict
plan_vehicles(items: list[dict], total_weight_kg: float | None = None) -> dict
select_carrier(origin, destination, items, total_weight_kg=None, deadline_days=None) -> dict
create_freight_order(origin, destination, items, total_weight_kg=None,
                     deadline_days=None, carrier_name=None) -> dict
```

`create_freight_order` is the **guardrail**: it re-runs route, dangerous-goods, vehicle and carrier checks itself. It never trusts what an earlier step (or the AI) claimed. If `carrier_name` is given and that carrier is not feasible, it refuses.

### Planner result (`planner.plan(text, mode="auto")`)

```json
{
  "status": "planned",
  "mode": "rules",
  "message": "Planned: 12 pallets Saarbrücken → Lyon with Saar Logistik, 1,102.16 EUR, arrives in 2 days.",
  "request": {"origin": "Saarbrücken", "destination": "Lyon", "items": [...], "total_weight_kg": null, "deadline_days": 3},
  "freight_order": { "...": "see tools.create_freight_order" },
  "trace": [{"tool": "lookup_route", "input": {...}, "output": {...}}],
  "assumptions": ["No weight given: assumed 400 kg per pallet (4,800 kg total)."]
}
```

`trace` lists every tool call in order, in both modes. It is what the web page shows under "How it decided", and what the eval suite inspects. On the rules path the first entries are `understand_request` (what the parser read) and `safety_net` (what the whole-text scan found); on the AI path a `safety_net` entry is added at the end of a `planned` run. These are records, not tools.

### HTTP API (`api/plan.py`)

| Request | Response |
|---|---|
| `GET /api/plan` | `200 {"ai_available": bool, "modes": ["auto", "rules", "ai"]}` |
| `POST /api/plan` with `{"text": "...", "mode": "auto"}` | `200` + the planner result above |
| Body is not JSON, not an object, `text` missing/empty/over 2,000 characters, unknown `mode`, or a broken `Content-Length` header | `400 {"error": "..."}` |
| Body larger than 10 KB | `413 {"error": "Request body is too large."}` (not read at all) |
| Unexpected exception | `500 {"error": "Internal error"}` (details only in the server log) |

`mode` is optional and defaults to `auto`.
