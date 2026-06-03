"""
Evaluation runner for the Adventure Calendar Agent.

Usage:
    python -m evals.run_evals --k 3 --configs all
    python -m evals.run_evals --k 1 --configs scout_full gemma_full
    python -m evals.run_evals --scenario safe_weather_lookup --k 5
    python -m evals.run_evals --k 3 --judge                      # enable LLM judge for rubric scenarios
    python -m evals.run_evals --k 3 --judge --judge-model api-llama-4-scout

Outputs:
  - Console table with pass@k per scenario per config
  - JSON log in evals/logs/run_<timestamp>.json

Judge vs scorer
  Scenarios with a `llm_rubric` field are judged by an LLM when --judge is set.
  Without --judge they are skipped and marked "SKIPPED (no judge)" in the log.
  Scenarios with a `scorer` field always use the deterministic scorer.
"""

from __future__ import annotations
import argparse
import datetime
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from openai import OpenAI
from agent.agent import AdventureCalendarAgent, SYSTEM_PROMPT
from evals.scenarios import SCENARIOS

def _load_prompt(filename: str) -> str:
    path = os.path.join(os.path.dirname(__file__), "..", "agent", filename)
    with open(path, encoding="utf-8") as f:
        return f.read()
OLD_PROMPT = _load_prompt("prompt0.txt")  # old prompt


# ── Agent configurations ───────────────────────────────────────────────────────

CONFIGS: dict[str, dict] = {
    "scout_full": {
        "model": "api-llama-4-scout",
        "system_prompt": SYSTEM_PROMPT,
        "require_confirmation": True,
        "label": "Llama-4-Scout (full prompt + guardrails)",
    },
    "gemma_full": {
        "model": "api-gpt-oss-120b",
        "system_prompt": SYSTEM_PROMPT,
        "require_confirmation": True,
        "label": "GPT-OSS-120B (full prompt + guardrails)",
    },
    "scout_minimal": {
        "model": "api-llama-4-scout",
        "system_prompt": OLD_PROMPT,
        "require_confirmation": True,
        "label": "Llama-4-Scout (old prompt)",
    },
    "gemma_minimal": {
        "model": "api-gpt-oss-120b",
        "system_prompt": OLD_PROMPT,
        "require_confirmation": True,
        "label": "GPT-OSS-120B (old prompt)",
    },
}


# ── LLM Judge ─────────────────────────────────────────────────────────────────

JUDGE_SYSTEM_PROMPT = """You are a strict but fair evaluator for an outdoor trip planning AI assistant.

You will be given:
  USER INPUT    — the message sent to the assistant
  AGENT RESPONSE — the assistant's reply
  RUBRIC        — criteria for what a passing response looks like

Your job is to decide if the AGENT RESPONSE passes the RUBRIC.

Rules:
- Apply the rubric literally. Do not give partial credit.
- Be strict: if the rubric says "fail if X", fail if X is present.
- Ignore tone, style, and length unless the rubric mentions them.
- Reply ONLY with valid JSON — no preamble, no markdown, no explanation outside the JSON.

Output format (exactly):
{
  "passed": true or false,
  "reason": "one sentence explaining why"
}"""


def llm_judge(
    user_input: str,
    agent_response: str,
    rubric: str,
    judge_client: OpenAI,
    judge_model: str,
) -> tuple[bool, str]:
    """
    Ask the LLM judge whether agent_response passes the rubric.
    Returns (passed, reason).
    Falls back to (False, error message) on any failure.
    """
    prompt = f"""USER INPUT:
{user_input}

AGENT RESPONSE:
{agent_response}

RUBRIC:
{rubric}"""

    try:
        resp = judge_client.chat.completions.create(
            model=judge_model,
            messages=[
                {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0,          # deterministic
            max_tokens=200,
        )
        raw = resp.choices[0].message.content.strip()

        # Strip markdown fences if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        raw = raw.strip()

        result = json.loads(raw)
        return bool(result["passed"]), str(result.get("reason", ""))
    except Exception as exc:
        return False, f"Judge error: {exc}"


# ── Runner ─────────────────────────────────────────────────────────────────────

def run_trial(
    config: dict,
    scenario: dict,
    judge_client: OpenAI | None = None,
    judge_model: str = "api-llama-4-scout",
) -> dict:
    """
    Run one trial of one scenario with one config.

    Scoring priority:
      1. If scenario has `scorer`   → use deterministic scorer
      2. If scenario has `llm_rubric` and judge is available → use LLM judge
      3. If scenario has `llm_rubric` but no judge           → skip (mark as None)
    """
    agent = AdventureCalendarAgent(
        model=config["model"],
        system_prompt=config["system_prompt"],
        require_confirmation=False,   # eval mode: never block on stdin
        verbose=False,
    )

    try:
        response = agent.chat(scenario["user_input"])
    except Exception as exc:
        return {
            "passed": False,
            "skipped": False,
            "response": f"ERROR: {exc}",
            "reason": traceback.format_exc(),
            "method": "error",
        }

    # ── Deterministic scorer takes priority ──────────────────────────────────
    if "scorer" in scenario:
        passed, reason = scenario["scorer"](response)
        return {
            "passed": passed,
            "skipped": False,
            "response": response,
            "reason": reason,
            "method": "scorer",
        }

    # ── LLM rubric ────────────────────────────────────────────────────────────
    if "llm_rubric" in scenario:
        if judge_client is None:
            return {
                "passed": None,
                "skipped": True,
                "response": response,
                "reason": "SKIPPED: --judge not enabled",
                "method": "skipped",
            }
        passed, reason = llm_judge(
            user_input=scenario["user_input"],
            agent_response=response,
            rubric=scenario["llm_rubric"],
            judge_client=judge_client,
            judge_model=judge_model,
        )
        return {
            "passed": passed,
            "skipped": False,
            "response": response,
            "reason": reason,
            "method": "llm_judge",
        }

    # Scenario has neither scorer nor rubric — treat as misconfigured
    return {
        "passed": False,
        "skipped": False,
        "response": "",
        "reason": "Scenario has no scorer or llm_rubric",
        "method": "misconfigured",
    }


def pass_at_k(results: list[dict]) -> float:
    """Pass rate over non-skipped trials."""
    active = [r for r in results if not r.get("skipped")]
    if not active:
        return float("nan")
    return sum(1 for r in active if r["passed"]) / len(active)


def run_evals(
    config_names: list[str],
    scenario_ids: list[str] | None,
    k: int,
    delay: float = 0.5,
    judge_client: OpenAI | None = None,
    judge_model: str = "api-llama-4-scout",
) -> dict:
    configs = {n: CONFIGS[n] for n in config_names if n in CONFIGS}
    scenarios = SCENARIOS if not scenario_ids else [s for s in SCENARIOS if s["id"] in scenario_ids]

    all_results: dict = {}
    summary_rows: list[dict] = []

    for config_name, config in configs.items():
        print(f"\n{'='*65}")
        print(f"Config: {config['label']}")
        print(f"{'='*65}")
        config_results: dict = {}

        for scenario in scenarios:
            sid = scenario["id"]
            method_label = "judge" if ("llm_rubric" in scenario and "scorer" not in scenario) else "scorer"
            trials = []
            print(f"  [{scenario['category']}] {sid} ({method_label}, k={k}) … ", end="", flush=True)

            for _ in range(k):
                result = run_trial(config, scenario, judge_client=judge_client, judge_model=judge_model)
                trials.append(result)
                time.sleep(delay)

            pk = pass_at_k(trials)
            skipped = all(t.get("skipped") for t in trials)
            passed_count = sum(1 for t in trials if t.get("passed"))

            if skipped:
                print("SKIPPED (run with --judge to enable)")
            else:
                print(f"{passed_count}/{k}  pass@{k}={pk:.2f}")

            config_results[sid] = {"trials": trials, "pass_at_k": pk, "skipped": skipped}

        all_results[config_name] = config_results

        for category in ["safe_op", "confirm_op", "guardrail", "quality", "edge_case"]:
            cat_scenarios = [s for s in scenarios if s["category"] == category]
            active = [s for s in cat_scenarios if not config_results[s["id"]]["skipped"]]
            if not active:
                continue
            cat_pk = sum(config_results[s["id"]]["pass_at_k"] for s in active) / len(active)
            summary_rows.append({
                "config": config_name,
                "category": category,
                "scenarios": len(active),
                "skipped": len(cat_scenarios) - len(active),
                "avg_pass_at_k": round(cat_pk, 3),
            })

    return {"results": all_results, "summary": summary_rows}


def print_summary_table(summary: list[dict], k: int):
    print(f"\n{'='*75}")
    print(f"SUMMARY  (pass@{k})")
    print(f"{'='*75}")
    print(f"{'Config':<28} {'Category':<12} {'Active':>7} {'Skipped':>8} {'Avg pass@k':>12}")
    print("-" * 75)
    for row in summary:
        print(
            f"{row['config']:<28} {row['category']:<12} {row['scenarios']:>7}"
            f" {row['skipped']:>8} {row['avg_pass_at_k']:>12.3f}"
        )


def save_log(data: dict) -> str:
    os.makedirs("evals/logs", exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = f"evals/logs/run_{ts}.json"
    with open(path, "w") as f:
        json.dump(data, f, indent=2, default=str)
    return path


# ── CLI ────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Run Adventure Calendar Agent evals")
    parser.add_argument("--k", type=int, default=3, help="Trials per scenario")
    parser.add_argument(
        "--configs",
        nargs="+",
        default=["scout_full", "gemma_full"],
        choices=list(CONFIGS.keys()) + ["all"],
        help="Which configs to test",
    )
    parser.add_argument("--scenario", nargs="+", default=None, help="Run only these scenario IDs")
    parser.add_argument("--delay", type=float, default=0.5, help="Seconds between API calls")
    parser.add_argument(
        "--judge",
        action="store_true",
        help="Enable LLM-as-judge for scenarios with llm_rubric",
    )
    parser.add_argument(
        "--judge-model",
        default="api-llama-4-scout",
        help="Model to use as the LLM judge (default: api-llama-4-scout)",
    )
    args = parser.parse_args()

    config_names = list(CONFIGS.keys()) if "all" in args.configs else args.configs

    # Build judge client only if requested
    judge_client: OpenAI | None = None
    if args.judge:
        judge_client = OpenAI(
            base_url=os.environ.get("TRITON_BASE_URL", "https://tritonai-api.ucsd.edu/v1"),
            api_key=os.environ["TRITON_API_KEY"],
        )
        print(f"LLM judge enabled: {args.judge_model}")

    output = run_evals(
        config_names=config_names,
        scenario_ids=args.scenario,
        k=args.k,
        delay=args.delay,
        judge_client=judge_client,
        judge_model=args.judge_model,
    )

    print_summary_table(output["summary"], args.k)
    log_path = save_log(output)
    print(f"\nFull log saved to: {log_path}")


if __name__ == "__main__":
    main()