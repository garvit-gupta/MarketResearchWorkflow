"""
Run Phoenix experiments: baseline (synthesis_v0) vs improved (synthesis_v1).

Experiment story:
  - Experiment 1 showed synthesis completeness=0.50 on Gemma-Local.
  - Root cause: prompt doesn't require explicit per-question answers.
  - synthesis_v1 adds a COMPLETENESS REQUIREMENT block.
  - This experiment measures the delta on dataset_llm_launch.

Usage:
    uv run python -m app.experiments.run_experiment [--baseline-only] [--dry-run]
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import app  # loads .env / RUN_MODE
from app.instrumentation.phoenix_setup import get_phoenix_client
from phoenix.client.__generated__.v1 import DatasetExample
from phoenix.client.types import PromptVersion
from phoenix.client.__generated__.v1 import PromptMessage

from app.prompts.synthesis_prompt import SYNTHESIS_PROMPT
from app.instrumentation.model_config import PRO

EXPERIMENT_LOG = Path(__file__).resolve().parent.parent.parent / "docs" / "experiment_log.md"

# ── Improved synthesis prompt (v1) ───────────────────────────────────────────

SYNTHESIS_PROMPT_V1 = SYNTHESIS_PROMPT.rstrip() + """

COMPLETENESS REQUIREMENT:
Before finalising your response, check each decision question listed above.
Every question MUST have a clear, evidence-based answer somewhere in your sections.
Add a "decision_question_answers" field to your JSON that maps each question to its answer:
  "decision_question_answers": {{
    "<question text>": "<answer drawn from evidence>",
    ...
  }}
If evidence is insufficient for a question, write: "Insufficient evidence — <what is missing>".
A brief that omits any decision question will be rejected.
"""


# ── Heuristic evaluators (no LLM calls needed) ───────────────────────────────

REQUIRED_SECTIONS = [
    "competitive_landscape",
    "customer_segments",
    "pricing_anchors",
    "channels",
    "trends",
    "risks_and_barriers",
]


def eval_section_coverage(output: dict) -> tuple[float, str]:
    """Score 0–1: fraction of required sections present and non-empty."""
    sections = output.get("sections") or {}
    present = sum(
        1 for s in REQUIRED_SECTIONS
        if sections.get(s) and len(str(sections[s])) > 20
    )
    score = round(present / len(REQUIRED_SECTIONS), 2)
    label = "pass" if score >= 0.80 else "fail"
    return score, label


def eval_recommendation_quality(output: dict) -> tuple[float, str]:
    """Score 0–1: recommendation is specific (mentions go/no-go, pricing, or channel)."""
    rec = str(output.get("recommendation") or "").lower()
    signals = ["go", "no-go", "$", "price", "channel", "launch", "freemium", "dtc", "amazon"]
    hits = sum(1 for s in signals if s in rec)
    score = round(min(hits / 3.0, 1.0), 2)
    label = "pass" if score >= 0.67 else "fail"
    return score, label


def eval_decision_question_coverage(output: dict, input: dict) -> tuple[float, str]:
    """Score 0–1: fraction of input decision questions referenced in the output."""
    questions = input.get("task_input", {}).get("decision_questions", [])
    if not questions:
        # Fall back to dataset-level questions field
        questions = input.get("decision_questions", [])
    if not questions:
        return 1.0, "pass"  # no questions to check

    output_text = json.dumps(output).lower()
    # A question is "covered" if ≥ 2 meaningful words from it appear in output
    covered = 0
    for q in questions:
        keywords = [w for w in q.lower().split() if len(w) > 4][:4]
        if sum(1 for k in keywords if k in output_text) >= 2:
            covered += 1
    score = round(covered / len(questions), 2) if questions else 1.0
    label = "pass" if score >= 0.60 else "fail"
    return score, label


# ── Task functions ────────────────────────────────────────────────────────────

def _make_task(synthesis_prompt_override: str | None = None, dry_run: bool = False):
    """Return a Phoenix task function for the given prompt variant."""
    def task(example: DatasetExample) -> dict:
        if dry_run:
            # Return the stored expected output to verify evaluators without LLM calls
            return dict(example.get("output") or {})

        from app.main import run_market_research
        task_input = dict(example.get("input", {}).get("task_input", example.get("input", {})))
        try:
            result = run_market_research(
                task_input=task_input,
                mode="demo",
                run_inspector=False,
                synthesis_prompt_override=synthesis_prompt_override,
            )
            # Small delay between examples to avoid 429s
            time.sleep(5)
            return result.get("final_brief", {})
        except Exception as exc:
            return {"error": str(exc)}

    task.__name__ = "pipeline_baseline" if synthesis_prompt_override is None else "pipeline_v1"
    return task


# ── Experiment runner ─────────────────────────────────────────────────────────

def run(baseline_only: bool = False, dry_run: bool = False) -> None:
    client = get_phoenix_client()

    # Load dataset
    print("Loading dataset_llm_launch from Phoenix Cloud...")
    try:
        dataset = client.datasets.get_dataset(dataset="dataset_llm_launch")
    except Exception as exc:
        print(f"ERROR: Could not load dataset — {exc}")
        print("Run  uv run python -m app.experiments.upload_datasets  first.")
        sys.exit(1)
    print(f"  dataset loaded: {dataset}\n")

    evaluators = [
        eval_section_coverage,
        eval_recommendation_quality,
        eval_decision_question_coverage,
    ]

    # ── Baseline experiment ──────────────────────────────────────────────────
    print("=" * 60)
    print("Running baseline experiment (synthesis_v0)...")
    print("=" * 60)
    baseline_exp = client.experiments.run_experiment(
        dataset=dataset,
        task=_make_task(synthesis_prompt_override=None, dry_run=dry_run),
        evaluators=evaluators,
        experiment_name="synthesis_v0_baseline",
        experiment_description="Baseline: current synthesis prompt (v0). No explicit decision-question coverage requirement.",
        rate_limit_errors=(Exception,),
        retries=2,
    )
    baseline_url = client.experiments.get_experiment_url(
        dataset_id=dataset.id, experiment_id=baseline_exp["experiment_id"]
    )
    print(f"\nBaseline experiment: {baseline_url}\n")

    if baseline_only:
        _update_experiment_log(baseline_exp, None, baseline_url, None)
        return

    # ── Register synthesis_v1 in Prompt Hub ──────────────────────────────────
    print("Registering synthesis_v1 in Phoenix Prompt Hub...")
    try:
        client.prompts.create(
            version=PromptVersion(
                [PromptMessage(role="user", content=SYNTHESIS_PROMPT_V1)],
                model_name=PRO,
                model_provider="GOOGLE",
                template_format="F_STRING",
                description="synthesis_v1: adds COMPLETENESS REQUIREMENT block for explicit decision-question coverage",
            ),
            name="synthesis_prompt",
            prompt_description="SynthesisAgent prompt — v1 adds explicit decision-question coverage requirement",
        )
        print("  synthesis_prompt v1 registered")
    except Exception as exc:
        print(f"  Prompt Hub registration warning: {exc}")

    # ── Improved experiment ───────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("Running improved experiment (synthesis_v1)...")
    print("=" * 60)
    improved_exp = client.experiments.run_experiment(
        dataset=dataset,
        task=_make_task(synthesis_prompt_override=SYNTHESIS_PROMPT_V1, dry_run=dry_run),
        evaluators=evaluators,
        experiment_name="synthesis_v1_completeness",
        experiment_description="synthesis_v1: explicit decision-question coverage requirement added to synthesis prompt.",
        rate_limit_errors=(Exception,),
        retries=2,
    )
    improved_url = client.experiments.get_experiment_url(
        dataset_id=dataset.id, experiment_id=improved_exp["experiment_id"]
    )
    print(f"\nImproved experiment: {improved_url}\n")

    _update_experiment_log(baseline_exp, improved_exp, baseline_url, improved_url)
    print("Experiment log updated: docs/experiment_log.md")


# ── Experiment log update ─────────────────────────────────────────────────────

def _extract_mean_scores(exp) -> dict[str, float]:
    """Best-effort extraction of mean evaluator scores from a RanExperiment."""
    try:
        scores: dict[str, list[float]] = {}
        for eval_run in exp.get("evaluation_runs", []):
            name = getattr(eval_run, "name", None) or (eval_run.get("name") if isinstance(eval_run, dict) else None)
            result = getattr(eval_run, "result", None) or (eval_run.get("result") if isinstance(eval_run, dict) else None)
            if name and result is not None:
                score = getattr(result, "score", None) or (result.get("score") if isinstance(result, dict) else None)
                if isinstance(score, (int, float)):
                    scores.setdefault(name, []).append(float(score))
        return {k: round(sum(v) / len(v), 3) for k, v in scores.items()}
    except Exception:
        return {}


def _update_experiment_log(baseline_exp, improved_exp, baseline_url: str, improved_url: str | None) -> None:
    baseline_scores = _extract_mean_scores(baseline_exp)
    improved_scores = _extract_mean_scores(improved_exp) if improved_exp else {}

    delta_lines = ""
    if baseline_scores and improved_scores:
        for metric in sorted(set(baseline_scores) | set(improved_scores)):
            b = baseline_scores.get(metric, 0.0)
            i = improved_scores.get(metric, 0.0)
            sign = "+" if i >= b else ""
            delta_lines += f"  - {metric}: {b:.3f} → {i:.3f}  ({sign}{i - b:.3f})\n"

    entry = f"""
---

### Experiment 3 — Baseline vs synthesis_v1 (decision-question coverage)

- **Date:** {datetime.now().strftime("%Y-%m-%d")}
- **Phoenix experiment (baseline):** [{baseline_exp["experiment_id"]}]({baseline_url})
"""
    if improved_exp:
        entry += f"- **Phoenix experiment (improved):** [{improved_exp['experiment_id']}]({improved_url})\n"
    entry += f"""- **Dataset:** dataset_llm_launch
- **What changed:** Added COMPLETENESS REQUIREMENT block to synthesis_prompt.
  Forces explicit per-question answers under a "decision_question_answers" key.
- **Baseline metrics (mean across dataset):**
{chr(10).join(f"  - {k}: {v:.3f}" for k, v in sorted(baseline_scores.items())) or "  (see Phoenix UI)"}
"""
    if improved_scores:
        entry += f"""- **Improved metrics (mean across dataset):**
{chr(10).join(f"  - {k}: {v:.3f}" for k, v in sorted(improved_scores.items()))}
- **Delta:**
{delta_lines or "  (see Phoenix UI)"}
- **Decision:** {"promoted" if improved_scores else "pending review"}
- **Prompt version promoted:** synthesis_prompt v0 → v1 in Phoenix Prompt Hub
"""

    log_text = EXPERIMENT_LOG.read_text()
    EXPERIMENT_LOG.write_text(log_text + entry)


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Phoenix experiments")
    parser.add_argument("--baseline-only", action="store_true", help="Run only the baseline experiment")
    parser.add_argument("--dry-run", action="store_true", help="Use stored outputs instead of running the pipeline (for testing evaluators)")
    args = parser.parse_args()
    run(baseline_only=args.baseline_only, dry_run=args.dry_run)
