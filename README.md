# Market Research Workflow

A self-improving, fully-observable multi-agent system for product-launch market research, built for the [Google Cloud Rapid Agent Hackathon](https://rapid-agent.devpost.com/) (Arize Track).

**Live app:** https://surfcoders-244452546912.us-central1.run.app

## What this is

A multi-agent pipeline that produces a product-launch market brief, wrapped in a governance layer that **versions, evaluates, and improves every agent** using Arize Phoenix as the backbone. The architecture has two loops:

- **Execution plane (inner loop)** - worker agents frame the brief, plan and ground answers with live Google Search, synthesize a market brief, adversarially challenge it (Skeptic), and reconcile the result. A `ControlShellAgent` routes between stages and retries/escalates on failure.
- **Governance plane (outer loop)** - an LLM-as-judge (`GenericEvaluatorAgent`) scores each stage; a `PhoenixInspectorAgent` reads the pipeline's own failed spans **through the Phoenix MCP server** and proposes targeted prompt fixes; and **Agent Pages** record per-agent version history.

The real contribution is the generic, reusable governance architecture - not the market-research task itself.

---

## Architecture

```
GOVERNANCE PLANE (outer loop)
┌─────────────────────────────────────────────────────┐
│  ControlShellAgent  →  GenericEvaluatorAgent         │
│  PhoenixInspectorAgent (via Phoenix MCP)             │
│  Agent Pages (per-agent versioning + rollback)       │
└──────────────┬──────────────────────────────────────┘
               │ blackboard (shared state)
EXECUTION PLANE (inner loop - demo)
┌─────────────────────────────────────────────────────┐
│  TaskFramer → PlannerRetriever → Synthesis →         │
│  Eval → Skeptic → Reconciler → final gate            │
└─────────────────────────────────────────────────────┘
```

See [docs/architecture.md](docs/architecture.md) for the full two-plane diagram.

**Agent Pages** gives each agent a full iteration timeline (color-coded by source: base / auto / developer / inspector), an **Image Registry** (promoting an iteration mints an immutable, versioned prompt+score artifact), **one-click rollback** to any prior image, **dependency flags** (promoting an upstream agent auto-triggers regression checks downstream), and **human-in-the-loop injection**. It's served at `/agent-pages` in the same app.

---

## Tech stack

- **Gemini 3** (`gemini-3-flash-preview` / `gemini-3-pro-preview`) on **Vertex AI**
- **Vertex AI Google Search grounding** for live, citable market evidence
- **Arize Phoenix Cloud** - OTLP tracing (OpenInference conventions), eval-score annotation, Prompt Hub, datasets, experiments
- **Phoenix MCP** (`@arizeai/phoenix-mcp`) - the inspector agent's self-introspection tool
- **FastAPI** app, deployed on **Google Cloud Run**

---

## Quickstart

### Prerequisites
- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Node.js 18+ (required for Phoenix MCP - `npx @arizeai/phoenix-mcp`)
- Vertex AI credentials (ADC via `gcloud auth application-default login`) **or** a Google API key
- A Phoenix Cloud account **or** a local Phoenix server

### Setup
```bash
git clone <this-repo-url>
cd MarketResearchWorkflow
uv sync
cp .env.example .env   # fill in credentials (gitignored)
```

### Run
```bash
# Hosted UI - form + live logs + Agent Pages dashboard (http://localhost:8080)
uv run uvicorn app.server:app --host 0.0.0.0 --port 8080

# One-shot pipeline run (CLI)
uv run python -m app.main

# Run only the Phoenix inspector (out-of-band)
uv run python -m app.inspect

# Reset the pipeline (clears the local Agent Pages DB + Phoenix traces)
uv run python -m app.reset
```

For local tracing instead of Phoenix Cloud, run `uv run phoenix serve` (UI at `http://localhost:6006`) and set `RUN_MODE=test-local`.

### Configuration

A single `RUN_MODE` selects the Phoenix endpoint and model tier:

| `RUN_MODE` | Phoenix | Models | When to use |
|---|---|---|---|
| `test-local` | `localhost:6006` | Flash everywhere | Fast local iteration |
| `test-cloud` | Phoenix Cloud | Flash everywhere | Cheap cloud testing |
| `prod` | Phoenix Cloud | Pro for synthesis / eval / inspector | Submission quality |

See [.env.example](.env.example) for the full variable list. Gemini 3 preview models serve only from `GOOGLE_CLOUD_LOCATION=global`.

### Deploy to Cloud Run

The `Dockerfile` bundles Python (FastAPI) and Node.js (Phoenix MCP) so the inspector's MCP calls work inside the container.

```bash
gcloud run deploy market-research-workflow --source . \
  --region us-central1 --allow-unauthenticated \
  --no-cpu-throttling --max-instances 1 --timeout 900 \
  --set-env-vars '^@^RUN_MODE=test-cloud@WORKFLOW_MODE=demo@MODEL_TIER=flash@GEMINI_FLASH_MODEL=gemini-3-flash-preview@GEMINI_PRO_MODEL=gemini-3-pro-preview@GOOGLE_CLOUD_LOCATION=global@PHOENIX_PROJECT_NAME=market-research-workflow@PHOENIX_COLLECTOR_ENDPOINT=<your-collector>@PHOENIX_BASE_URL=<your-base>@PHOENIX_API_KEY=<your-key>'
```

`--no-cpu-throttling` is required - the pipeline runs on a background thread and must keep the CPU between status polls.

The deployed URL serves: `GET /` (form + live logs), `GET /agent-pages` (governance dashboard), `POST /run`, `POST /inspect`, and `GET /healthz`.

---

## Project structure

```
app/
├── main.py                  ← pipeline entry point; demo + production configs
├── server.py                ← FastAPI app (form, live logs, Agent Pages routes)
├── agents/                  ← worker + governance agents
│   ├── control_shell.py     ← router + retry/escalate logic
│   ├── evaluator.py         ← LLM-as-judge, configurable criteria
│   ├── task_framer.py · planner_retriever.py · synthesis.py
│   ├── skeptic.py · reconciler.py
│   └── phoenix_inspector.py ← Phoenix MCP introspection
├── agent_pages/             ← per-agent versioning, image registry, rollback
│   ├── router.py            ← FastAPI dashboard + JSON API (/agent-pages)
│   └── dashboard/           ← optional standalone Streamlit dashboard
├── prompts/                 ← templates (fetched from Phoenix Prompt Hub at runtime)
├── schemas/                 ← Pydantic models: blackboard + artifacts
├── instrumentation/         ← OTEL/Phoenix setup; Gemini client; span eval logging
└── experiments/             ← dataset upload, prompt registration, experiment runner
datasets/                    ← golden datasets (llm_launch, physical_launch, edge_cases)
docs/                        ← architecture + experiment log
tests/                       ← blackboard, evaluator, control-shell tests
```

The Agent Pages dashboard is served by FastAPI at `/agent-pages`. A standalone Streamlit version of the same dashboard remains runnable via `uv run streamlit run app/agent_pages/dashboard/app.py`.

---

## Key design decisions

| Decision | Why |
|---|---|
| 5-agent demo config | Clear tracing over agent count; reliable for a live demo |
| `GenericEvaluatorAgent` with configurable criteria | Retargeting the task means changing `eval_criteria`, not rewriting agents |
| Synthesis → Eval → Skeptic (sequential) | Skeptic reviews the real draft brief, not an empty dict |
| Parallel Google Search grounding (PlannerRetriever) | Independent per-workstream searches; ThreadPoolExecutor cuts latency |
| Retrieval gate before downstream stages | Prevents hallucination on weak evidence |
| `PhoenixInspectorAgent` via MCP | Live Phoenix introspection, not just offline dashboards |
| `MODEL_TIER` env var | Flash for cheap iteration, Pro for submission quality - no code changes |
| Eval scores computed from real data | Coverage, credibility, specificity, grounding from actual LLM outputs - not hardcoded |
| Graceful degradation via quality warnings | `ControlShellAgent` records a warning when advancing past a below-threshold stage |

---

## Phoenix integration

- All spans emitted via OTLP with OpenInference semantic conventions; eval scores annotated on every stage span.
- **Phoenix MCP** (`@arizeai/phoenix-mcp`) is called from `PhoenixInspectorAgent` - the agent introspects its own failed spans, prompts, and datasets at runtime via real MCP tool calls. Each call emits a `TOOL` span.
- **Prompt Hub** - prompt templates registered and fetched at runtime via `fetch_prompt()` (falls back to local constants if Phoenix is unreachable).
- **Datasets + Experiments** - three golden datasets drive a baseline-vs-improved experiment runner (`app/experiments/run_experiment.py`); one experiment showed synthesis_v1 improving recommendation quality by **+0.335** (0.665 → 1.000). See [docs/experiment_log.md](docs/experiment_log.md).

---

## License

[MIT](LICENSE)
