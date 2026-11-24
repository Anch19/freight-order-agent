# Architecture decision records

Short records of the main design choices: the situation, what was decided, and what follows from it. The current code is built on these nine decisions.

## ADR 1: One set of deterministic tools, shared by both paths

**Context.** The project has a classic rules path and an AI path. If each path had its own pricing and safety logic, the two would drift apart, and the AI path's logic could not be unit-tested the same way.

**Decision.** All business logic lives in five pure functions in `agent/tools.py`. The rules path calls them in a fixed order; Claude calls the very same functions as tools.

**Consequences.** One place to test (`tests/test_tools.py`) and one place to change. The tools must accept JSON-style input and be lenient (`"12"` for 12, `"lyon"` for Lyon), because a model sends JSON. The AI path can only be as good as the tools, never "smarter" than them, which is the point.

## ADR 2: A guardrail that re-checks instead of trusting

**Context.** In the AI path, the model decides what arguments to pass to `create_freight_order`. It could skip a check, pass a carrier it made up, or be persuaded by the request text to force a carrier.

**Decision.** `create_freight_order` recomputes route, dangerous goods, vehicles, the deadline and carrier feasibility itself, and refuses unknown or excluded carriers. Its result, read from the trace, decides the status; the model's closing text does not.

**Consequences.** Some work is done twice per request (cheap: pure Python). Safety does not depend on the model following the system prompt. The eval check `ai_dg_checked_before_order` still tests the *process*, because a good agent should look before it books, even though the guardrail would catch it.

## ADR 3: The rules path is the default and the fallback

**Context.** An AI path costs money per request, needs an API key and can fail (network, rate limits). A public demo should work for everyone, for free.

**Decision.** `mode="auto"` uses the AI path only when `ANTHROPIC_API_KEY` is set. Any exception in the AI path makes the planner run the rules path and add a note to `assumptions`. The AI loop has a 40-second budget and makes no automatic API retries, so a slow API turns into a rules answer within Vercel's 60-second limit.

**Consequences.** The demo and CI run with no key and no cost. Users always get an answer. The fallback must never hide a problem in testing, so the AI eval refuses to run without a key and `check_mode` flags results that came from the rules path.

## ADR 4: A manual tool-use loop, not an agent framework or the SDK tool runner

**Context.** Frameworks and the Anthropic SDK's tool runner can run the "call model, run tools, repeat" loop for you. That hides the exact messages, stop reasons and error handling.

**Decision.** `agent/agent_ai.py` contains its own loop in one function of about 65 lines of code: send the conversation, run each requested tool, send all results back in one message, stop on a text answer, refusal, cut-off, after 8 rounds or when the 40-second budget runs out.

**Consequences.** Every step can be explained and tested with a fake client (`tests/test_agent_ai.py`). We own a few details a framework would handle: passing back all content blocks unchanged, matching `tool_use_id`s, turning a tool exception into an error result. The loop is small enough that this is a fair trade.

## ADR 5: Strict tool schemas

**Context.** A model may send arguments in a slightly different shape than the code expects: a missing field, an extra field, a string where a number belongs.

**Decision.** Every tool is declared with `"strict": true`, `additionalProperties: false`, and every property listed as required. "Optional" fields are required but may be `null` (the `nullable` helper).

**Consequences.** Arguments arrive in the shape the tools expect. The tools stay lenient anyway (ADR 1), so a schema mismatch is not the only line of defence. Adding a tool parameter means updating the schema in `agent/agent_ai.py` and the function together.

## ADR 6: A minimal stack: standard-library engine, one dependency, no web framework

**Context.** Every dependency is something to install, update and trust. The planning logic needs only maths, regular expressions, JSON and hashing, and the web part is one page and one endpoint.

**Decision.** `agent/` (except the AI loop), `api/`, `scripts/` and `evals/` use only the Python standard library. The single runtime dependency is `anthropic`, imported inside the functions that need it; `pytest` is a development dependency only. `api/plan.py` uses `http.server.BaseHTTPRequestHandler`, which Vercel runs as a serverless function, and `public/index.html` is plain HTML, CSS and JavaScript with no build step. The request checks live in plain functions (`handle_get`, `handle_request`) that the local dev server and the tests reuse.

**Consequences.** The rules path, the tests and the evals run even if `anthropic` is missing or broken. Install is fast, the deployment is small and there is nothing to compile. Request validation is hand-written and tested in `tests/test_api.py`. Many more endpoints would justify a framework later.

## ADR 7: Evals with a regression gate in CI

**Context.** Unit tests check functions. They do not show whether the whole system gives the right answer to realistic requests, and they cannot judge an AI path whose output varies.

**Decision.** `evals/` holds 49 realistic requests (47 counted in rules mode; 2 are marked hard for a regex parser) with expected answers computed independently from the formulas page. `run_evals.py` scores them and exits with code 1 if the pass rate is under 90% (`evals/baseline.json`) or any safety check fails. CI runs the rules evals on every push; AI evals run only when started by hand with a key.

**Consequences.** A change that makes answers worse fails the build, even if all unit tests pass. Safety is a hard rule, not an average. Expected answers must never be edited to make a failing case pass; first decide, with the arithmetic, whether the case or the engine is wrong.

## ADR 8: Environment variables prefixed `FREIGHT_AGENT_`

**Context.** The model and the effort level should be configurable without code changes. Generic names such as `MODEL` or `EFFORT` can clash with other tools on the same machine or deployment.

**Decision.** The project reads `FREIGHT_AGENT_MODEL` (default `claude-opus-5-5`) and `FREIGHT_AGENT_EFFORT` (default `medium`). The API key keeps the standard name `ANTHROPIC_API_KEY`, which the Anthropic SDK reads itself.

**Consequences.** Settings are clearly owned by this project and safe to set globally. The defaults live in one place, `run_agent` in `agent/agent_ai.py`, and are covered by a test.

## ADR 9: Defence in depth for safety

**Context.** The guardrail (ADR 2) can only check the cargo list it is given. A code review showed that the rules parser could leave a hazard out of that list ("Ship paint (12 pallets)" became 12 pallets of general cargo), and the AI path could do the same. A single check, however good, sees only what reaches it.

**Decision.** Three independent layers. (1) The guardrail re-runs every rule on the cargo list, including a new rule that sends a UN number contradicting its description to review. (2) A safety net (`unmatched_hazard_words`) reads the whole request text on both paths and sends any dangerous-goods word, UN number or (next to those) food word that no cargo line accounts for to `needs_review`. (3) Five safety checks in the eval suite fail the build on a single violation, and `safety_adr_carrier` also trusts the case's own expectation, so a parser that misses a hazard cannot hide it from the test.

**Consequences.** Some harmless requests now go to a human (for example a hazard word mentioned in passing). That is the intended trade: a false alarm costs a minute, a missed hazard can cost much more. Each layer is small and tested on its own (`TestHazardScan`, `TestSafetyNet`, the `safety_net` eval category).
