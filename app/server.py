"""
FastAPI server — hosted entry point for Cloud Run deployment.

Routes:
  GET  /         — HTML form (pre-filled with Gemma-Local demo brief)
  POST /run      — Run the market-research pipeline; returns final brief + trace link
  POST /inspect  — Run PhoenixInspectorAgent out-of-band; returns proposal
  GET  /healthz  — Liveness probe

Designed to be invoked via:
    uv run uvicorn app.server:app --host 0.0.0.0 --port 8080
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.agent_pages.router import router as agent_pages_router
from app.agents.phoenix_inspector import PhoenixInspectorAgent
from app.inspect import _new_inspection_blackboard
from app.instrumentation import register_tracer
from app.main import DEFAULT_PRODUCT_KEY, load_task_input, run_market_research


BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

app = FastAPI(title="SurfCoders Market Research", version="0.1.0")
_STATIC_DIR = BASE_DIR / "static"
if _STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

# Initialise tracing once at process startup so cold-start latency on /run is lower.
register_tracer()

app.include_router(agent_pages_router)


def _phoenix_trace_url(trace_id: str) -> str | None:
    base = os.getenv("PHOENIX_BASE_URL", "").rstrip("/")
    project = os.getenv("PHOENIX_PROJECT_NAME", "surfcoders-market-research")
    if not base or not trace_id:
        return None
    return f"{base}/projects/{project}/traces/{trace_id}"


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "defaults": load_task_input(DEFAULT_PRODUCT_KEY),
            "phoenix_base": os.getenv("PHOENIX_BASE_URL", ""),
            "project": os.getenv("PHOENIX_PROJECT_NAME", "surfcoders-market-research"),
        },
    )


# In-memory registry of runs, so the page can poll for live logs + result.
# task_id → {status: running|done|error, logs: str, ...result fields}
_RUNS: dict[str, dict] = {}


def _run_pipeline_bg(task_id: str, task_input: dict) -> None:
    """Run the pipeline on a background thread, teeing its stdout into the run
    record (for polling) and the container console (live progress)."""
    import io
    import sys
    import traceback

    rec = _RUNS[task_id]

    class _Tee(io.StringIO):
        def __init__(self, original, record):
            super().__init__()
            self._orig = original
            self._rec = record

        def write(self, s):
            try:
                self._orig.write(s)
                self._orig.flush()
            except Exception:
                pass
            self._rec["logs"] = self._rec.get("logs", "") + s
            return len(s)

    orig = sys.stdout
    sys.stdout = _Tee(orig, rec)
    try:
        result = run_market_research(task_input=task_input, run_inspector=True)
        rec.update({
            "run_id": result["run_id"],
            "trace_id": result["trace_id"],
            "pipeline_status": result["status"],
            "phoenix_trace_url": _phoenix_trace_url(result["trace_id"]),
            "iteration_counts": dict(result["iteration_counts"]),
            "final_brief": result.get("final_brief", {}),
            "improvement_log": result.get("improvement_log", []),
            "status": "done",
        })
    except Exception as exc:  # noqa: BLE001
        rec["logs"] = rec.get("logs", "") + "\n[ERROR] " + traceback.format_exc()
        rec["error"] = str(exc)
        rec["status"] = "error"
    finally:
        sys.stdout = orig


@app.post("/run")
def run(
    brief: str = Form(...),
    product_name: str = Form("Gemma-Local"),
    category: str = Form("local-LLM"),
    geography: str = Form("US"),
    buyer: str = Form("ML engineers, indie developers"),
) -> JSONResponse:
    """Kick off the pipeline on a background thread and return a task_id.
    The page polls GET /status/{task_id} for live logs and the final result.
    Workflow mode comes from the WORKFLOW_MODE env (defaults to demo)."""
    import threading
    import uuid

    task_input: dict[str, Any] = {
        "brief": brief,
        "product_name": product_name,
        "category": category,
        "geography": geography,
        "buyer": buyer,
    }
    task_id = uuid.uuid4().hex
    _RUNS[task_id] = {"status": "running", "logs": ""}
    threading.Thread(target=_run_pipeline_bg, args=(task_id, task_input), daemon=True).start()
    return JSONResponse({"task_id": task_id, "status": "running"})


@app.get("/status/{task_id}")
def status(task_id: str) -> JSONResponse:
    """Poll endpoint: current status + logs so far, plus result once done."""
    rec = _RUNS.get(task_id)
    if rec is None:
        return JSONResponse({"status": "unknown"}, status_code=404)
    out: dict[str, Any] = {"status": rec["status"], "logs": rec.get("logs", "")}
    if rec["status"] in ("done", "error"):
        for k in ("run_id", "trace_id", "pipeline_status", "phoenix_trace_url",
                  "iteration_counts", "final_brief", "improvement_log", "error"):
            if k in rec:
                out[k] = rec[k]
    return JSONResponse(out)


@app.post("/inspect")
def inspect() -> JSONResponse:
    """Run PhoenixInspectorAgent independently. Useful for the live demo button."""
    from opentelemetry import trace as otel_trace
    from openinference.semconv.trace import SpanAttributes
    from app.instrumentation import get_tracer
    from app.instrumentation.phoenix_setup import get_provider
    import time

    tracer = get_tracer()
    blackboard = _new_inspection_blackboard()
    with tracer.start_as_current_span(
        "PhoenixInspectorStandalone",
        attributes={
            SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN",
            "run_id": blackboard["run_id"],
            "trigger": "http_inspect",
        },
    ) as root_span:
        root_ctx = otel_trace.set_span_in_context(root_span)
        blackboard["trace_id"] = format(root_span.get_span_context().trace_id, "032x")
        proposal = PhoenixInspectorAgent().run(blackboard, root_ctx)
    time.sleep(0.5)
    get_provider().force_flush()
    return JSONResponse({
        "run_id": blackboard["run_id"],
        "trace_id": blackboard["trace_id"],
        "phoenix_trace_url": _phoenix_trace_url(blackboard["trace_id"]),
        "proposal": proposal,
        "improvement_log": blackboard["improvement_log"],
    })


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}
