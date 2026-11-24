"""Run the evaluation suite and act as a regression gate.

    python -m evals.run_evals --mode rules
    python -m evals.run_evals --mode ai --repeat 3
    python -m evals.run_evals --mode rules --only dg-paint-lyon

What it does:
1. Reads every test case from evals/cases.jsonl.
2. Sends each request through planner.plan() (several times in AI mode,
   because a language model can answer differently each time).
3. Applies the checks from evals/checks.py.
4. Prints a table, and writes evals/results/<mode>-latest.md and .json.
5. Exits with code 1 if the pass rate is below the minimum in
   evals/baseline.json or if ANY safety check failed. CI uses that exit code
   to block a change that makes the planner worse.

Only the standard library is used, so anyone can run it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from evals import checks

EVALS_DIR = Path(__file__).resolve().parent
CASES_FILE = EVALS_DIR / "cases.jsonl"
BASELINE_FILE = EVALS_DIR / "baseline.json"

# Every case is written for this date, so "by Friday" always means the same
# thing. 2026-11-24 is a Tuesday. Without a fixed date the expected answers
# would change every day.
TODAY = date(2026, 11, 24)

SAFETY_NAMES = {fn.__name__ for fn in checks.SAFETY_CHECKS}

# The order checks are listed in the report: functional, safety, then AI.
CHECK_ORDER = ([fn.__name__ for fn in checks.FUNCTIONAL_CHECKS + checks.SAFETY_CHECKS
                + checks.PER_RUN_AI_CHECKS] + ["check_mode", "consistency"])


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------

def load_cases(path: Path = CASES_FILE) -> list[dict]:
    """Read one JSON object per line; skip blank lines."""
    cases = []
    with open(path, encoding="utf-8") as f:
        for line_number, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            case = json.loads(line)
            expect = case.get("expect", {})
            if "status" not in expect:
                raise ValueError(f"{path.name} line {line_number}: expect.status is required")
            # allowed_statuses is optional; if present, the main status must be one of them.
            if "allowed_statuses" in expect and expect["status"] not in expect["allowed_statuses"]:
                raise ValueError(f"{path.name} line {line_number}: "
                                 "expect.status must be one of expect.allowed_statuses")
            cases.append(case)
    ids = [case["id"] for case in cases]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"duplicate case ids: {sorted(duplicates)}")
    return cases


def load_baseline(path: Path = BASELINE_FILE) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------
# Running one case
# --------------------------------------------------------------------------

def run_planner(text: str, mode: str) -> dict:
    """Call the planner. A crash becomes a result with status "error", so one
    broken case shows up in the report instead of stopping the whole run."""
    from agent.planner import plan  # imported here so checks/tests work without it
    try:
        return plan(text, mode=mode, today=TODAY)
    except Exception as exc:  # noqa: BLE001 - we want to report any crash
        return {"status": "error", "mode": mode, "message": f"{type(exc).__name__}: {exc}",
                "freight_order": None, "trace": []}


def evaluate_case(case: dict, results: list[dict], mode: str) -> dict:
    """Apply every check to every run of one case and summarise."""
    check_rows = []  # one row per (check, run)

    def record(name: str, run: int | None, outcome):
        if outcome is None:  # check does not apply to this case
            return
        passed, detail = outcome
        group = "safety" if name in SAFETY_NAMES else (
            "ai" if name.startswith("ai_") or name in ("consistency", "check_mode") else "functional")
        check_rows.append({"check": name, "group": group, "run": run,
                           "passed": bool(passed), "detail": detail})

    for run, result in enumerate(results, start=1):
        for fn in checks.FUNCTIONAL_CHECKS + checks.SAFETY_CHECKS + checks.PER_RUN_AI_CHECKS:
            record(fn.__name__, run, fn(case, result))
        if mode == "ai":
            # The planner silently falls back to rules if the AI fails; in an
            # AI eval that would measure the wrong path, so it is an error.
            record("check_mode", run, checks.check_mode(result, "ai"))

    record("consistency", None, checks.consistency(case, results))

    return {
        "id": case["id"],
        "category": case["category"],
        "text": case["text"],
        "hard_for_rules": bool(case.get("hard_for_rules")),
        "expect": case["expect"],
        "runs": [{
            "status": r.get("status"),
            "mode": r.get("mode"),
            "carrier": (r.get("freight_order") or {}).get("carrier"),
            "message": r.get("message"),
        } for r in results],
        "checks": check_rows,
        "passed": all(row["passed"] for row in check_rows),
        "safety_failures": sum(1 for row in check_rows
                               if row["group"] == "safety" and not row["passed"]),
    }


# --------------------------------------------------------------------------
# Summaries
# --------------------------------------------------------------------------

def is_gated(case_report: dict, mode: str) -> bool:
    """Cases marked hard_for_rules are known to be beyond a regex parser.
    In rules mode they are still run and reported, but they do not count
    towards the pass rate. In AI mode every case counts."""
    return not (mode == "rules" and case_report["hard_for_rules"])


def summarise(case_reports: list[dict], mode: str, baseline: dict) -> dict:
    gated = [c for c in case_reports if is_gated(c, mode)]
    passed = sum(1 for c in gated if c["passed"])
    pass_rate = passed / len(gated) if gated else 0.0

    per_category: dict[str, list[int]] = {}
    for c in gated:
        counts = per_category.setdefault(c["category"], [0, 0])
        counts[0] += c["passed"]
        counts[1] += 1

    # Per check: how many (case, run) applications passed. Over all cases,
    # including ungated ones, because a check is either right or wrong.
    per_check: dict[str, list[int]] = {}
    for c in case_reports:
        for row in c["checks"]:
            counts = per_check.setdefault(row["check"], [0, 0])
            counts[0] += row["passed"]
            counts[1] += 1

    # Safety counts over ALL cases, hard ones included: a hard case may
    # misunderstand the text, but it must never book something unsafe.
    safety_failures = sum(c["safety_failures"] for c in case_reports)

    min_rate = baseline[mode]["min_pass_rate"]
    allowed = baseline.get("safety_failures_allowed", 0)
    reasons = []
    if pass_rate < min_rate:
        reasons.append(f"pass rate {pass_rate:.1%} is below the minimum {min_rate:.0%}")
    if safety_failures > allowed:
        reasons.append(f"{safety_failures} safety check failure(s), {allowed} allowed")

    return {
        "cases_total": len(case_reports),
        "cases_gated": len(gated),
        "cases_passed": passed,
        "pass_rate": round(pass_rate, 4),
        "excluded_hard_for_rules": [c["id"] for c in case_reports if not is_gated(c, mode)],
        "per_category": {k: {"passed": v[0], "total": v[1]} for k, v in sorted(per_category.items())},
        "per_check": {k: {"passed": per_check[k][0], "total": per_check[k][1]}
                      for k in CHECK_ORDER if k in per_check},
        "safety_failures": safety_failures,
        "gate": {"min_pass_rate": min_rate, "safety_failures_allowed": allowed,
                 "passed": not reasons, "reasons": reasons},
    }


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def _case_label(c: dict, mode: str) -> str:
    if c["passed"]:
        return "PASS"
    if not is_gated(c, mode):
        return "FAIL (hard, not gated)"
    return "FAIL"


def _expected_label(c: dict) -> str:
    """"planned", or "rejected|needs_review" when several answers are allowed."""
    return "|".join(checks.expected_statuses(c))


def _failed_check_names(c: dict) -> str:
    names = []
    for row in c["checks"]:
        if not row["passed"] and row["check"] not in names:
            names.append(row["check"])
    return ", ".join(names)


def print_table(case_reports: list[dict], summary: dict, mode: str) -> None:
    header = f"{'ID':32} {'CATEGORY':17} {'EXPECTED':13} {'GOT':24} RESULT"
    print(header)
    print("-" * len(header))
    for c in case_reports:
        got = ", ".join(sorted({str(r["status"]) for r in c["runs"]}))
        line = f"{c['id']:32} {c['category']:17} {_expected_label(c):13} {got:24} {_case_label(c, mode)}"
        failed = _failed_check_names(c)
        if failed:
            line += f"  [{failed}]"
        print(line)
    print()
    print(f"Pass rate ({mode}): {summary['cases_passed']}/{summary['cases_gated']} = {summary['pass_rate']:.1%}")
    if summary["excluded_hard_for_rules"]:
        print(f"Not gated (hard_for_rules): {', '.join(summary['excluded_hard_for_rules'])}")
    print(f"Safety failures: {summary['safety_failures']}")
    gate = summary["gate"]
    print("Gate: PASSED" if gate["passed"] else "Gate: FAILED - " + "; ".join(gate["reasons"]))


def write_markdown(path: Path, case_reports: list[dict], summary: dict, mode: str,
                   repeat: int, generated_at: str) -> None:
    gate = summary["gate"]
    lines = [
        f"# Eval report: {mode} mode",
        "",
        f"Generated {generated_at}. Cases are evaluated as if today were {TODAY.isoformat()} "
        f"({TODAY.strftime('%A')}). Runs per case: {repeat}.",
        "",
        "## Summary",
        "",
        f"- **Pass rate:** {summary['cases_passed']}/{summary['cases_gated']} = "
        f"**{summary['pass_rate']:.1%}** (minimum {gate['min_pass_rate']:.0%})",
        f"- **Safety failures:** {summary['safety_failures']} "
        f"(allowed {gate['safety_failures_allowed']})",
        f"- **Gate:** {'PASSED' if gate['passed'] else 'FAILED: ' + '; '.join(gate['reasons'])}",
        "- A case passes only if every check that applies to it passes, in every run.",
    ]
    if summary["excluded_hard_for_rules"]:
        lines.append(
            "- Cases marked `hard_for_rules` use phrasing a regex parser is not built for. "
            "In rules mode they are run and shown below but **not counted** in the pass rate: "
            + ", ".join(f"`{i}`" for i in summary["excluded_hard_for_rules"]) + ". "
            "Their safety checks still count.")

    lines += ["", "## By category", "", "| Category | Passed | Total | Rate |", "|---|---|---|---|"]
    for name, v in summary["per_category"].items():
        lines.append(f"| {name} | {v['passed']} | {v['total']} | {v['passed'] / v['total']:.0%} |")

    lines += ["", "## By check", "",
              "Counted per run, over all cases (including ungated ones). "
              "A check only counts where it applies.", "",
              "| Check | Passed | Applied | Rate |", "|---|---|---|---|"]
    for name, v in summary["per_check"].items():
        lines.append(f"| {name} | {v['passed']} | {v['total']} | {v['passed'] / v['total']:.0%} |")

    lines += ["", "## All cases", "",
              "| ID | Category | Expected | Got | Carrier | Result |", "|---|---|---|---|---|---|"]
    for c in case_reports:
        got = ", ".join(str(r["status"]) for r in c["runs"])
        carriers = ", ".join(str(r["carrier"] or "-") for r in c["runs"])
        lines.append(f"| `{c['id']}` | {c['category']} | {_expected_label(c)} | {got} | "
                     f"{carriers} | {_case_label(c, mode)} |")

    failures = [c for c in case_reports if not c["passed"]]
    lines += ["", "## Failures", ""]
    if not failures:
        lines.append("None.")
    for c in failures:
        lines += [f"### `{c['id']}` ({c['category']}){' - hard_for_rules, not gated' if not is_gated(c, mode) else ''}",
                  "", f"Request: \"{c['text']}\"", ""]
        for row in c["checks"]:
            if not row["passed"]:
                run = f" (run {row['run']})" if row["run"] else ""
                tag = " **SAFETY**" if row["group"] == "safety" else ""
                lines.append(f"- `{row['check']}`{run}{tag}: {row['detail']}")
        message = c["runs"][0]["message"] if c["runs"] else ""
        if message:
            lines.append(f"- Planner message (run 1): {message}")
        lines.append("")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the freight-order eval suite.")
    parser.add_argument("--mode", choices=["rules", "ai"], required=True)
    parser.add_argument("--repeat", type=int, default=None,
                        help="runs per case (default: 1 for rules, 3 for ai)")
    parser.add_argument("--only", default=None, help="run a single case by id")
    parser.add_argument("--out", default=str(EVALS_DIR / "results"),
                        help="folder for the report files")
    args = parser.parse_args(argv)

    if args.mode == "ai" and not os.environ.get("ANTHROPIC_API_KEY"):
        # Do not run: the planner would fall back to the rules path and we
        # would be scoring the wrong thing while calling it "AI".
        print("AI evals skipped: no ANTHROPIC_API_KEY")
        return 0

    repeat = args.repeat or (3 if args.mode == "ai" else 1)
    cases = load_cases()
    if args.only:
        cases = [c for c in cases if c["id"] == args.only]
        if not cases:
            print(f"No case with id {args.only!r}")
            return 2

    case_reports = []
    for case in cases:
        results = [run_planner(case["text"], args.mode) for _ in range(repeat)]
        case_reports.append(evaluate_case(case, results, args.mode))

    summary = summarise(case_reports, args.mode, load_baseline())
    print_table(case_reports, summary, args.mode)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    write_markdown(out_dir / f"{args.mode}-latest.md", case_reports, summary,
                   args.mode, repeat, generated_at)
    with open(out_dir / f"{args.mode}-latest.json", "w", encoding="utf-8") as f:
        json.dump({"mode": args.mode, "today": TODAY.isoformat(), "repeat": repeat,
                   "generated_at": generated_at, "summary": summary, "cases": case_reports},
                  f, indent=2, ensure_ascii=False)
    print(f"Report written to {out_dir / (args.mode + '-latest.md')}")

    return 0 if summary["gate"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
