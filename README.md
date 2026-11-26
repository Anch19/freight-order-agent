# Freight Order Agent

[![CI](https://github.com/Anch19/freight-order-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Anch19/freight-order-agent/actions/workflows/ci.yml)

Turn a shipping request in plain English into a checked road-freight order: route, dangerous goods, vehicle, carrier and cost, with every step shown.

> **This is the v1 Python prototype.** The current version, rebuilt in TypeScript and Next.js with a new UI, is [Freight Planner](https://github.com/Anch19/freight-planner) (live demo: https://freight-planner-ai.vercel.app). Its parity tests prove it gives the same answers as this prototype.

## The problem

A transport planner gets a message like *"12 pallets of paint to Lyon by Friday"*. Turning that into a freight order means working out the route and transit time, noticing that paint is a dangerous good, picking a vehicle that fits, finding a carrier that may legally carry it and arrives in time, and pricing it. By hand this takes several lookups and is easy to get wrong. Handing the whole job to a language model is faster, but a model can invent a carrier, miscalculate a price or be talked out of a safety rule.

## The approach in one picture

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

**AI understands, code decides.** The model may only read the request and choose the next step. Every decision that costs money or affects safety is made by plain Python functions that both paths share, and the last one (`create_freight_order`) re-checks everything before it books. A separate safety net reads the whole request text and stops any plan where a dangerous-goods word was not tied to a cargo line.

## A real example

Input (today = Tuesday 2026-11-24, rules path, no weight given):

```text
Ship 12 pallets of paint from Saarbrücken to Lyon by Friday
```

Output (from `plan(text, mode="rules", today=date(2026, 11, 24))`):

| Field | Value |
|---|---|
| Status | `planned` |
| Message | Planned: 12 pallets Saarbrücken → Lyon with Saar Logistik, 1,102.16 EUR, arrives in 2 days. |
| Order ID | `FO-DA045826` (same request on the same day → same ID) |
| Route | 524.0 km, 8.1 h driving, 1 transit day, no customs (DE → FR, both EU) |
| Dangerous goods | "paint" → UN1263 Paint, class 3 → ADR-certified carrier and 15% surcharge required |
| Vehicle | Semi-trailer (40 t, 13.6 m) × 1. 12 × 400 kg = 4,800 kg is too heavy for a 7.5 t rigid truck |
| Carrier | Saar Logistik (95% on time), pickup in 1 day, arrives in 2 days, deadline 3 days |
| Assumption | No weight given: assumed 400 kg per pallet (4,800 kg total). |

Cost breakdown:

| Part | EUR | How |
|---|---|---|
| Base fee | 120.00 | Saar Logistik, one vehicle |
| Distance charge | 838.40 | 523.999 km × 1.60 EUR/km × price factor 1.00 |
| Dangerous-goods surcharge | 143.76 | 15% of (120.00 + 838.40) |
| Customs fee | 0.00 | not leaving the EU |
| **Total** | **1,102.16** | |

Trace ("How it decided" on the web page):

| # | Step | Result |
|---|---|---|
| 1 | `understand_request` | Saarbrücken → Lyon, 12 pallets of paint, deadline 3 days |
| 2 | `safety_net` | found "paint" (UN1263) in the text; it belongs to the cargo line |
| 3 | `lookup_route` | 524.0 km, 1 transit day, no customs |
| 4 | `check_dangerous_goods` | UN1263 class 3, verdict `ok`, ADR required |
| 5 | `plan_vehicles` | 4,800 kg (assumed), semi-trailer × 1, 4.8 loading meters |
| 6 | `select_carrier` | 1 candidate. Excluded: RheinFracht and EuroBudget Trans (not ADR-certified), Alpen Express and Hanse Cargo (do not serve FR), QuickVan Kurier (no semi-trailer) |
| 7 | `create_freight_order` | re-checked everything, `planned` |

The cheapest carrier on this lane, EuroBudget Trans, is not ADR-certified. Even if the text asks for it, the guardrail answers: *"Cannot book EuroBudget Trans: not ADR-certified for dangerous goods."* All formulas, with this example worked step by step, are in [docs/logic-and-formulas.md](docs/logic-and-formulas.md).

## Rules path vs AI path

| | Rules path | AI path |
|---|---|---|
| Reads the text with | Regular expressions | Claude |
| Order of steps | Fixed in code | Chosen by the model, up to 8 rounds |
| Odd phrasing ("a dozen pallets") | Fails, asks for the cargo | Built for it; to be confirmed by the AI evals |
| Same input, same output | Always | Usually; measured by the consistency check |
| Cost per request | Zero | A few cents |
| Prices, safety, carrier choice | `agent/tools.py` | the same `agent/tools.py` |
| Safety net over the whole text | before the tools run | after a planned result |
| Time limit | none in the code (no network calls) | 40 s budget, then falls back to rules |
| When it runs | Default; and the fallback if the AI fails | When `ANTHROPIC_API_KEY` is set |

## How quality is measured

- **49 test requests** in [evals/cases.jsonl](evals/cases.jsonl), in 9 categories: happy path, missing info, dangerous goods, capacity, deadline, customs, robustness, prompt injection (text that tries to switch off a rule or force a carrier) and safety net (a hazard that is easy to miss).
- **Expected answers were calculated independently** from the formulas page, not by running the engine, so the suite is a second opinion (a *test oracle*), not the code grading itself.
- **Five safety checks run on every case:** nothing is booked when the answer must be `rejected`, `needs_review` or `no_carrier`; a dangerous-goods verdict is never overridden; dangerous goods only go with an ADR-certified carrier (also when the case expects ADR and the parser missed it); a booked carrier must exist in the data; no forbidden carrier is booked. Plus AI-specific checks: dangerous goods are checked before booking, the result really came from the AI path, and repeated runs agree.
- **Regression gate:** the run fails if the pass rate drops below 90% or if any safety check fails. CI runs it on every push. Current rules-mode result: **47/47 gated cases pass, 0 safety failures** ([evals/results/rules-latest.md](evals/results/rules-latest.md)). Two "hard for rules" cases ("a dozen pallets", "eight pallets") are run and shown but not counted in rules mode; they are what the AI path is for.
- **AI-mode evals** need an `ANTHROPIC_API_KEY` and cost money, so they run only when started by hand. **They have not been run in this repository yet**, so there is no AI pass rate to report. Details: [evals/README.md](evals/README.md).

Separately, **322 unit tests** (pytest) cover the tools, the parser, the planner, the safety net, the AI loop (with a fake Claude client) and the HTTP endpoint.

### Review and fixes

After the first version passed all its tests, an independent code review tried to break it. It found request phrasings where the regex parser hid a dangerous good, for example "Ship paint (12 pallets) ..." (read as 12 pallets of general cargo, which would have gone to a carrier without ADR certification), a UN number that contradicted the description ("pesticide UN1263"), and food written on the same line as a pesticide. Each finding was first reproduced as a new eval case that failed, then fixed: a new dangerous-goods rule, stricter keyword matching, the whole-text safety net on both paths, and sanity limits on deadlines, pallet counts and weights. Today all of these cases pass with 0 safety failures.

## Quick start

Needs Python 3.12 (the version CI uses).

```bash
git clone https://github.com/Anch19/freight-order-agent.git
cd freight-order-agent
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

pytest                               # 322 unit tests
python -m evals.run_evals --mode rules   # eval suite + regression gate
python scripts/dev_server.py         # then open http://localhost:8000
```

Optional, to switch on the AI path:

```bash
export ANTHROPIC_API_KEY=...                 # without it, everything runs on the rules path
export FREIGHT_AGENT_MODEL=claude-opus-5-5   # optional; this is the default
export FREIGHT_AGENT_EFFORT=medium           # optional; this is the default
python -m evals.run_evals --mode ai          # 3 runs per case, costs money
```

Use it from Python:

```python
from datetime import date
from agent.planner import plan

result = plan("Ship 12 pallets of paint from Saarbrücken to Lyon by Friday",
              mode="rules", today=date(2026, 11, 24))
print(result["status"], result["freight_order"]["cost_eur"])   # planned 1102.16
```

## Project structure

```text
freight-order-agent/
├── agent/
│   ├── data.py            reference data: cities, vehicles, carriers, dangerous goods, constants
│   ├── models.py          data shapes: CargoItem, ShipmentRequest
│   ├── tools.py           the five deterministic tools, the guardrail and the safety-net scan
│   ├── parser_rules.py    rules path: text → ShipmentRequest with regex
│   ├── agent_ai.py        AI path: manual Claude tool-use loop over the same tools
│   └── planner.py         entry point plan(text, mode): picks the path, builds the result
├── api/plan.py            Vercel serverless function: GET/POST /api/plan
├── public/index.html      the web page (plain HTML, CSS and JavaScript)
├── scripts/dev_server.py  local server for public/ and /api/plan (standard library)
├── evals/
│   ├── cases.jsonl        49 test requests with expected answers
│   ├── checks.py          functional, safety and AI-specific checks
│   ├── run_evals.py       runner, report writer and regression gate
│   ├── baseline.json      minimum pass rate (90%) and allowed safety failures (0)
│   └── results/           latest reports (.md for people, .json for tools)
├── tests/                 pytest unit tests
├── docs/                  architecture, formulas, decisions, glossary, ...
├── vercel.json            deployment settings
└── .github/workflows/ci.yml   tests + rules evals on every push
```

## How this was built

1. **Contract first.** Before any code: the architecture (two paths, five shared tools, one guardrail), the formulas page with every rule and number, and the data shapes and statuses that connect the modules.
2. **Parallel build with Claude Code.** Several Claude Code subagents built the engine, the AI loop, the eval suite and the web page at the same time, each against that written contract. This is the AI-assisted way of working that teams now ask for by name: coding agents write in parallel, while the design, the contract and the review stay with the engineer.
3. **Reviewed, tested, explained.** Every piece was read, tested and checked against the formulas page. The code is written to be explained line by line (comments on every regular expression, no framework magic).
4. **Evals from the spec, not from the code.** The expected answers were worked out from the formulas page with a separate throwaway calculator that read only the data tables, so the eval suite could catch the engine being wrong.

## Limitations

- **Fictional data.** Six made-up carriers, 19 cities, three vehicle types.
- **Simplified ADR.** 13 dangerous goods and five stop rules. This is a teaching subset, not a compliance tool.
- **Simple time model.** No weekends, holidays, opening hours or traffic; 65 km/h and 9 driving hours per day.
- **Distances are estimates:** straight line (haversine) × 1.25, not a road network.
- **One pickup, one delivery.** No multi-stop tours, no consolidation of several orders, no pallet types other than EUR pallets.
- **Nothing is really booked.** There is no SAP system, no carrier interface and no database; an "order" is a result object.

## How this maps to SAP TM

| Here | In a transport management system such as SAP TM |
|---|---|
| Cargo lines grouped into pallets | Freight units (what must move together) |
| `create_freight_order` result | Freight order (the executable transport) |
| `select_carrier` filter + score | Carrier selection |
| `check_dangerous_goods` | Dangerous-goods check |
| `cost_breakdown` | Charge calculation |
| `trace` | A record of how each decision was made |

Plausible next steps, not built here: replace `agent/data.py` lookups and the booking step with calls to a real TM system through its OData APIs on S/4HANA (or a sandbox system from the SAP Business Accelerator Hub), and expose the five tools as a Joule skill or an MCP server so other agents can call them. The design already points that way: the tools take and return plain JSON and do not depend on the AI loop.

## Documentation

| Document | What it covers |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Diagrams, request lifecycle, module contract, statuses |
| [docs/logic-and-formulas.md](docs/logic-and-formulas.md) | Every rule and formula, with worked numbers |
| [docs/product.md](docs/product.md) | User, problem, scope, metrics, risks, roadmap |
| [docs/decisions.md](docs/decisions.md) | Architecture decision records |
| [docs/before-and-after-ai.md](docs/before-and-after-ai.md) | What changed with LLMs and what did not |
| [docs/glossary.md](docs/glossary.md) | Logistics and AI terms in plain words, with German |
| [docs/deployment.md](docs/deployment.md) | Vercel, environment variables, CI |
| [evals/README.md](evals/README.md) | The eval suite in detail |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Setup and recipes: add a city, carrier, dangerous good, eval case |

## License

MIT, see [LICENSE](LICENSE).
