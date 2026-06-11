# Experiment Log

Record of Phoenix experiments, prompt versions, and measured improvements.

---

## Template

```
### Experiment N - <name>
- **Date:** YYYY-MM-DD
- **Phoenix experiment ID:** exp-...
- **Dataset:** dataset_llm_launch | dataset_physical_launch | dataset_edge_cases
- **What changed:** <prompt / threshold / routing policy>
- **Baseline metrics:**
  - coverage: 0.00
  - groundedness: 0.00
  - completeness: 0.00
- **New metrics:**
  - coverage: 0.00
  - groundedness: 0.00
  - completeness: 0.00
- **Delta:** +0.00 coverage, +0.00 groundedness
- **Decision:** promoted | reverted | pending
- **Prompt version promoted:** v0 → v1 in Phoenix Prompt Hub
- **Notes:**
```

---

## Experiments

---

### Experiment 0 - Baseline: hardcoded eval scores (pre-fix)

- **Date:** 2026-05-21
- **Phoenix experiment ID:** local-run (no experiment dataset yet)
- **Dataset:** Gemma-Local demo brief (ad hoc)
- **What changed:** N/A - this is the baseline before real evals were wired
- **Baseline behaviour:**
  - Synthesis, reconciler eval scores were hardcoded (`groundedness=0.85`, `completeness=0.85`, etc.)
  - All intermediate stages always reported `eval=pass`
  - `ControlShellAgent` retry loop for synthesis never fired
  - `SkepticAgent` ran in parallel with `SynthesisAgent` and reviewed an empty `draft_brief` → always reported 0 weak claims
- **Decision:** identified as correctness bug; fixed in Experiment 1

---

### Experiment 1 - Real synthesis eval + sequential Skeptic

- **Date:** 2026-05-21
- **Phoenix experiment ID:** local-run `trace_id=96824106778c5a8570678b9026401711`
- **Dataset:** Gemma-Local demo brief
- **What changed:**
  - Removed hardcoded eval scores from `SynthesisAgent` and `ReconcilerAgent`
  - Wired `GenericEvaluatorAgent` at synthesis stage (intermediate gate)
  - Changed synthesis+skeptic from parallel threads to sequential: Synthesis → Eval → Skeptic
- **Observed metrics (synthesis stage, Gemma-Local run):**
  - groundedness: 0.90
  - completeness: 0.50  ← real failure detected (was always 0.85 before)
  - assumption_explicitness: 0.90
  - recommendation_defensibility: 0.90
  - status: **retry** (completeness below 0.80 threshold)
- **Skeptic:** 1 weak claim flagged (was always 0 before fix)
- **Final gate:** recommendation_defensibility=0.95, decision_alignment=0.95 → pass
- **Decision:** promoted - real evals now surface genuine quality gaps
- **Notes:** The `completeness=0.50` failure on Gemma-Local indicates the synthesis prompt
  does not reliably cover all decision questions in one pass. The Reconciler and final gate
  still passed (0.95/0.95), suggesting the Skeptic + Reconciler stage recovers the gap.
  A prompt improvement to `SYNTHESIS_PROMPT` to more explicitly enumerate decision questions
  is a candidate for Experiment 2.

---

### Experiment 2 - PhoenixInspector proposal: SynthesisAgent prompt update

- **Date:** 2026-05-21
- **Phoenix experiment ID:** pending
- **Dataset:** pending (dataset_llm_launch once uploaded to Phoenix)
- **What changed:** (proposed, not yet applied)
  - `PhoenixInspectorAgent` identified `synthesis:assumption_explicitness_failure` pattern
    from real Phoenix span data (1 span with failing eval.status)
  - Proposed: prompt update to `SynthesisAgent` to more explicitly require assumption
    enumeration and complete coverage of all decision questions
- **Status:** pending - need to run baseline experiment on `dataset_llm_launch` first,
  apply the proposed prompt addition, then re-run to measure delta
- **Decision:** pending

---

## Planned next experiments

1. **Upload `datasets/dataset_llm_launch.json` to Phoenix** and run the full pipeline on all
   examples to establish a per-metric baseline.
2. **Experiment 2** (above): apply `PhoenixInspector`-proposed synthesis prompt update,
   re-run on same dataset, measure completeness delta.
3. **Experiment 3** (optional): tune `planning_retrieval` eval thresholds
   (`source_credibility` from 0.70 to 0.65) to reduce unnecessary retries on fast runs.

---

### Experiment 3 - Baseline vs synthesis_v1 (decision-question coverage)

- **Date:** 2026-05-22
- **Phoenix experiment (baseline):** [RXhwZXJpbWVudDo2](https://app.phoenix.arize.com/s/coderssurf/datasets/RGF0YXNldDox/compare?experimentId=RXhwZXJpbWVudDo2)
- **Phoenix experiment (improved):** [RXhwZXJpbWVudDo3](https://app.phoenix.arize.com/s/coderssurf/datasets/RGF0YXNldDox/compare?experimentId=RXhwZXJpbWVudDo3)
- **Dataset:** dataset_llm_launch
- **What changed:** Added COMPLETENESS REQUIREMENT block to synthesis_prompt.
  Forces explicit per-question answers under a "decision_question_answers" key.
- **Baseline metrics (mean across dataset):**
  - eval_decision_question_coverage: 1.000
  - eval_recommendation_quality: 0.665
  - eval_section_coverage: 1.000
- **Improved metrics (mean across dataset):**
  - eval_decision_question_coverage: 1.000
  - eval_recommendation_quality: 1.000
  - eval_section_coverage: 1.000
- **Delta:**
  - eval_decision_question_coverage: 1.000 → 1.000  (+0.000)
  - eval_recommendation_quality: 0.665 → 1.000  (+0.335)
  - eval_section_coverage: 1.000 → 1.000  (+0.000)

- **Decision:** promoted
- **Prompt version promoted:** synthesis_prompt v0 → v1 in Phoenix Prompt Hub
