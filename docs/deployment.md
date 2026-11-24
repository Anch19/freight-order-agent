# Deployment

The live demo, https://freight-order-agent-demo.vercel.app, runs on Vercel: the static page from `public/` and one Python serverless function from `api/plan.py`. There is no build step and no web framework.

## How the live demo is set up

| Setting | Value |
|---|---|
| Vercel project | `freight-order-agent` |
| Production URL | https://freight-order-agent-demo.vercel.app (public) |
| Git connection | GitHub repository, branch `main` |
| Production deploys | every push to `main` |
| Preview deploys | builds for other branches and pull requests; viewing them requires a Vercel login |

The production URL uses the name `freight-order-agent-demo` because `freight-order-agent.vercel.app` belongs to someone else.

## What gets deployed

| Path | Served as | Notes |
|---|---|---|
| `public/index.html` | the page at `/` | Plain HTML, CSS and JavaScript. Calls `GET /api/plan` on load (is AI available?) and `POST /api/plan` to plan. |
| `api/plan.py` | the function at `/api/plan` | Vercel turns each `.py` file in `api/` into a function and calls the class named `handler` (a `BaseHTTPRequestHandler`). |
| `agent/` | bundled into the function | Included explicitly by `includeFiles` (see below), because `api/plan.py` imports it by adding the repository root to `sys.path`. |
| `requirements.txt` | installed for the function | One line: `anthropic>=2.13,<3`. The rules path does not need it, but the AI path does. |

`evals/`, `tests/`, `scripts/` and `docs/` are in the repository but are not used by the deployed function.

## `vercel.json`, line by line

```json
{
  "$schema": "https://openapi.vercel.sh/vercel.json",
  "framework": null,
  "functions": {
    "api/plan.py": {
      "maxDuration": 60,
      "includeFiles": "agent/**"
    }
  }
}
```

| Line | Meaning |
|---|---|
| `"$schema"` | Lets editors check the file and suggest keys. No effect on the deployment. |
| `"framework": null` | No framework preset ("Other"). Vercel runs no framework build. With no framework, Vercel uses a `public/` folder as the static output when one exists, which is why the page lives there. |
| `"functions"` | Settings per serverless function, keyed by file path. |
| `"api/plan.py"` | The only function. |
| `"maxDuration": 60` | The function may run for up to 60 seconds. The AI path may need several model round trips (up to 8), so it has its own budget of 40 seconds (`TIME_BUDGET_SECONDS` in `agent/agent_ai.py`). If that runs out, the planner answers with the rules path, which leaves time to finish inside the 60 seconds. The value must be allowed by your Vercel plan. |
| `"includeFiles": "agent/**"` | Copy everything under `agent/` into the function bundle, so `from agent import planner` works at runtime. |

The repository does not pin a Python version; Vercel uses its default Python runtime. CI tests on Python 3.12.

## Request limits in `api/plan.py`

| Check | Answer |
|---|---|
| `Content-Length` header is not a number | 400 "Invalid Content-Length header." |
| Body larger than 10 KB (`MAX_BODY_BYTES = 10_000`) | 413 "Request body is too large." The body is not read at all, so a huge upload costs nothing. |
| Body not JSON, not an object, `text` missing or empty, `text` over 2,000 characters, unknown `mode` | 400 with a short message |
| Any unexpected exception | 500 "Internal error"; the details go to the function log only |

## First deployment

1. Push the repository to GitHub.
2. In Vercel: **Add New → Project**, import the repository. Keep the framework preset as **Other**, and leave the build and output settings empty (the defaults).
3. Deploy. Without an API key, the site works immediately on the rules path, at no cost.
4. Open `https://<your-project>.vercel.app/api/plan` in a browser (for the live demo: https://freight-order-agent-demo.vercel.app/api/plan). You should see `{"ai_available": false, "modes": ["auto", "rules", "ai"]}`; `ai_available` becomes `true` once an API key is set.

## Environment variables

| Name | Required? | Default | Effect |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | No | not set | When set (and not just spaces), `auto` mode uses the AI path and the "AI" option on the page is enabled. Read by `planner.ai_available()` and by the Anthropic SDK. |
| `FREIGHT_AGENT_MODEL` | No | `claude-opus-5-5` | The Claude model the AI path calls. |
| `FREIGHT_AGENT_EFFORT` | No | `medium` | How much the model thinks before answering (sent as `output_config.effort`). |

To set them on Vercel: **Project → Settings → Environment Variables**, add the name and value, choose the environments (Production, Preview), save, then **redeploy**. A running deployment does not pick up new values on its own.

**Before adding a key, limit the cost.** Every AI request is a paid API call, and a public page can be used by anyone. Set a monthly spend limit for the key's workspace in the Anthropic Console (its billing / limits settings). If the key stops working or the limit is reached, the planner falls back to the rules path for each request and says so in the result's `assumptions`.

To switch the AI path off again, delete `ANTHROPIC_API_KEY` in Vercel and redeploy.

## Running locally

```bash
python scripts/dev_server.py              # http://localhost:8000
python scripts/dev_server.py --port 8765  # another port
```

`scripts/dev_server.py` uses only the standard library. It serves files from `public/` and sends `GET`/`POST /api/plan` to the same `handle_get` and `handle_request` functions that Vercel's `handler` uses, so the planning and the request checks match the deployment. Two checks live only in Vercel's `handler` class and are not repeated in the dev server: the 10 KB body limit (HTTP 413) and the 400 for a broken `Content-Length` header. The dev server listens on `127.0.0.1` only and is not meant for production.

Set the same environment variables in your shell before starting it to try the AI path locally.

## Continuous integration (`.github/workflows/ci.yml`)

The workflow runs on every push, on every pull request, and when started by hand (`workflow_dispatch`).

**Job `test`** (always runs, free, deterministic):

1. Check out the code and set up Python 3.12.
2. `pip install -r requirements-dev.txt` (the runtime requirements plus `pytest`).
3. `pytest -q`: the unit tests.
4. `python -m evals.run_evals --mode rules`: the eval suite on the rules path. It exits with code 1 if the pass rate is below 90% or any safety check fails, which fails the build. This is the regression gate.
5. Upload `evals/results/` as the build artifact `eval-report-rules`, even if an earlier step failed, so a failure can be read.

**Job `ai-evals`** (optional):

- Runs only when the workflow is started by hand.
- Needs a repository secret `ANTHROPIC_API_KEY` (**GitHub → Settings → Secrets and variables → Actions**). Without it, the job prints a skip note and passes.
- With it, runs `python -m evals.run_evals --mode ai --repeat 3` and uploads `evals/results/` as `eval-report-ai`.
- It is not run on every push because it costs money and its results are not fully deterministic.

Vercel deploys from GitHub on its own; the CI workflow does not deploy. To keep a failing build from reaching production, make the `test` job a required check on the main branch in GitHub's branch protection settings.
