# Architecture

## Two-loop design

The system is divided into two clearly separated planes:

- **Execution plane (inner loop):** task-specific agents that perform a single market research run.
- **Governance plane (outer loop):** generic routing, evaluation, observability, and improvement using Arize Phoenix.

The inner loop stays small and reliable for demo stability. The outer loop is the main contribution: Phoenix as the nervous system that observes failures, builds datasets, runs experiments, and promotes prompt improvements without rewriting agent code.

---

## Execution plane

### Demo (5-agent inner loop)

```
[TaskFramerAgent]
      |
[PlannerRetrieverAgent]   plans sub-questions + retrieves evidence via parallel Google Search
      |
[SynthesisAgent]          -> draft_brief
      |
[GenericEvaluatorAgent]   intermediate eval gate (synthesis stage)
      |
[SkepticAgent]            -> skeptic_memo (reviews the real draft_brief)
      |
[ReconcilerAgent]         -> final_brief
      |
[GenericEvaluator final gate]
  ├── PASS -> deliver output
  └── FAIL -> targeted retry via ControlShell
```

> Synthesis and Skeptic run sequentially, not in parallel. Skeptic must read the `draft_brief`
> written by Synthesis; running them concurrently caused Skeptic to review an empty dict.

### Production (9-agent inner loop)

```
[TaskFramerAgent]
      |
[PlannerAgent]
      |
[RetrieverAgents x N workstreams]   parallel; GenericEvaluator gates each
      |  (all workstreams must pass)
[SourceNormalizerAgent]
      |
[EvidenceExtractorAgent]
      |
[MarketMapperAgent]       gated: blocked if any retriever escalated
      |
[SynthesisAgent]          -> draft_brief
      |
[GenericEvaluatorAgent]   intermediate eval gate
      |
[SkepticAgent]            -> skeptic_memo
      |
[ReconcilerAgent]
      |
[GenericEvaluator final gate]
```

---

## Governance plane

| Agent | Role | When it fires |
|---|---|---|
| `ControlShellAgent` | Route work, decide retry / advance / escalate | After every stage |
| `GenericEvaluatorAgent` | Score stage outputs against configurable criteria | After synthesis and at the final gate |
| `PhoenixInspectorAgent` | Query Phoenix via MCP, identify failure patterns, propose prompt updates | After the pipeline completes (out-of-band) |
| Agent Pages | Per-agent version history, image registry, rollback, dependency flags, human-in-the-loop injection | Continuously; records every run |

### Agent Pages

Each agent has an Agent Page that records its full iteration history:

- **Iteration timeline** color-coded by source (base / auto / developer / inspector).
- **Image Registry:** promoting an iteration mints an immutable, versioned prompt+score artifact (a Docker-registry-style history for prompts).
- **Rollback:** one-click, non-destructive restore to any prior image (creates a new iteration).
- **Dependency flags:** promoting an upstream agent auto-triggers regression checks on downstream agents.
- **Injection:** developers add prompt rules directly, separate from the budget-gated auto-improve cycle.

The dashboard is served by FastAPI at `/agent-pages`, backed by a SQLite page store.

---

## Shared state (blackboard)

All agents communicate exclusively via shared state. No agent calls another agent directly. The state is a `ThreadSafeBlackboard` (lock-protected dict) to support concurrent retrieval workstreams in production mode.

Key fields:

- `task_input`, `product_profile`, `decision_questions` (task definition)
- `research_plan`, `evidence_pack`, `draft_brief`, `skeptic_memo`, `final_brief` (research artifacts)
- `eval_criteria`, `eval_results`, `quality_flags` (evaluation state)
- `worker_directive`, `iteration_counts`, `status` (control flow)
- `trace_id`, `active_prompt_versions`, `improvement_log` (Phoenix integration)

---

## Phoenix integration

- **Tracing:** all agents emit OpenInference-compliant spans to Phoenix via OTLP (`PHOENIX_COLLECTOR_ENDPOINT`).
- **Eval annotations:** `GenericEvaluatorAgent` tags each span with structured eval scores (synthesis and final gate).
- **MCP:** `PhoenixInspectorAgent` calls `@arizeai/phoenix-mcp` as a stdio subprocess, using `project_identifier` and `status_codes` params to query real span data. Each MCP call emits a `TOOL` span visible in the trace.
- **Datasets:** curated examples stored in `datasets/` for reproducible experiments.
- **Prompt Hub:** prompts versioned in Phoenix; `PhoenixInspectorAgent` proposes updates based on real failure patterns.

---

## Model strategy

| `MODEL_TIER` | Models | When to use |
|---|---|---|
| `flash` | `gemini-3-flash-preview` for all agents | Cheap, fast iteration |
| `pro` | `gemini-3-flash-preview` for retrieval/extraction; `gemini-3-pro-preview` for synthesis, skeptic, reconciler, evaluator, inspector | Submission quality |

Models run on Vertex AI. Gemini 3 preview models serve only from `GOOGLE_CLOUD_LOCATION=global`. Separating tiers via the `MODEL_TIER` env var means no code changes are needed between local iteration and production submission.
