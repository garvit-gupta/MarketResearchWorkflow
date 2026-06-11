"""
Agent Pages — FastAPI router.

JSON API + dashboard page for the "Agent Pages" self-improvement system,
mounted into the main uvicorn server (app/server.py). Replaces the standalone
Streamlit dashboard (app/agent_pages/dashboard/) for day-to-day use; that
dashboard remains runnable separately via `streamlit run` if needed.
"""

from __future__ import annotations

import io
import json
import sys
import threading
import traceback
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.agent_pages import registry, store
from app.agent_pages.auto_improver import apply_inspection, preview_inspection, run_auto_improve
from app.agent_pages.dependency_tracker import BLACKBOARD_CONTRACTS
from app.agent_pages.llm_io import fetch_llm_io
from app.agent_pages.page_manager import page_manager
from app.main import DEFAULT_PRODUCT_KEY, run_from_agent
from app.reset import reset_pipeline


router = APIRouter()

_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

_PRODUCT_INPUTS_FILE = Path(__file__).resolve().parents[2] / "product_inputs.json"

# 9-agent demo pipeline — pages are auto-created for these so the dashboard
# always has a full set of nodes, even before the first pipeline run.
DEMO_AGENTS: list[str] = [
    "TaskFramerAgent",
    "PlannerRetrieverAgent",
    "SourceNormalizerAgent",
    "EvidenceExtractorAgent",
    "MarketMapperAgent",
    "SynthesisAgent",
    "SkepticAgent",
    "ReconcilerAgent",
    "GenericEvaluatorAgent",
]


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=str))


# ── Request bodies ───────────────────────────────────────────────────────────

class MoveHeadRequest(BaseModel):
    iter_num: int


class InjectRequest(BaseModel):
    instruction: str
    change_type: str = "prompt_rule"
    apply_mode: str = "next_iteration"
    author: str = ""


class ApplyProposalRequest(BaseModel):
    proposal: dict[str, Any]


class RollbackRequest(BaseModel):
    image_id: str


class RunFromRequest(BaseModel):
    product_key: str = DEFAULT_PRODUCT_KEY


class ResolveFlagRequest(BaseModel):
    resolution: str
    notes: str = ""


# ── Dashboard page ────────────────────────────────────────────────────────────

@router.get("/agent-pages", response_class=HTMLResponse)
def agent_pages_page(request: Request):
    return templates.TemplateResponse("agent_pages.html", {"request": request})


# ── Pages ─────────────────────────────────────────────────────────────────────

@router.get("/api/agent-pages/pages")
def list_pages():
    for name in DEMO_AGENTS:
        page_manager.get_or_create_page(name)
    return page_manager.get_all_pages()


@router.get("/api/agent-pages/pages/{agent_name}")
def get_page(agent_name: str):
    return page_manager.get_or_create_page(agent_name)


@router.get("/api/agent-pages/contracts")
def get_contracts():
    return BLACKBOARD_CONTRACTS


@router.post("/api/agent-pages/pages/{agent_name}/head")
def move_head(agent_name: str, body: MoveHeadRequest):
    try:
        return page_manager.move_head(agent_name, body.iter_num)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/agent-pages/pages/{agent_name}/best-head")
def best_head(agent_name: str):
    try:
        return page_manager.pick_best_head(agent_name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/agent-pages/pages/{agent_name}/ready")
def mark_ready(agent_name: str):
    try:
        return page_manager.mark_ready(agent_name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/agent-pages/pages/{agent_name}/promote")
def promote(agent_name: str):
    try:
        return page_manager.promote(agent_name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/agent-pages/pages/{agent_name}/budget/reset")
def reset_budget(agent_name: str):
    try:
        return page_manager.reset_auto_budget(agent_name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/agent-pages/pages/{agent_name}/flags/{flag_id}/resolve")
def resolve_flag(agent_name: str, flag_id: str, body: ResolveFlagRequest):
    try:
        page = page_manager.resolve_flag(agent_name, flag_id, body.resolution, body.notes)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    if body.resolution == "auto_improving":
        run_auto_improve(agent_name)
        page = page_manager.get_or_create_page(agent_name)
    return page


@router.post("/api/agent-pages/pages/{agent_name}/inject")
def inject(agent_name: str, body: InjectRequest):
    if not body.instruction.strip():
        raise HTTPException(status_code=400, detail="Instruction cannot be empty")
    try:
        page_manager.queue_injection(
            agent_name,
            body.instruction.strip(),
            body.change_type,
            body.apply_mode,
            body.author.strip(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return page_manager.get_or_create_page(agent_name)


# ── Phoenix Inspector ─────────────────────────────────────────────────────────

@router.post("/api/agent-pages/pages/{agent_name}/inspector/preview")
def inspector_preview(agent_name: str):
    return preview_inspection(agent_name)


@router.post("/api/agent-pages/pages/{agent_name}/inspector/apply")
def inspector_apply(agent_name: str, body: ApplyProposalRequest):
    applied = apply_inspection(agent_name, body.proposal)
    return {
        "applied": applied,
        "page": page_manager.get_or_create_page(agent_name) if applied else None,
    }


@router.post("/api/agent-pages/inspector/run-all")
def inspector_run_all():
    ran = 0
    for page in page_manager.get_all_pages():
        if page.auto_budget_used < page.auto_budget_total and page.status != "promoted":
            if run_auto_improve(page.agent_name):
                ran += 1
    return {"queued": ran}


# ── LLM I/O ───────────────────────────────────────────────────────────────────

@router.get("/api/agent-pages/pages/{agent_name}/llm-io")
def llm_io(agent_name: str):
    last_bb = store.load_last_blackboard()
    trace_id = (last_bb or {}).get("blackboard", {}).get("trace_id")
    return fetch_llm_io(agent_name, trace_id)


# ── Products / Run from here ─────────────────────────────────────────────────

@router.get("/api/agent-pages/products")
def list_products():
    data = json.loads(_PRODUCT_INPUTS_FILE.read_text())
    return list(data.keys())


@router.get("/api/agent-pages/last-run")
def last_run():
    """Whether a saved blackboard exists for Playground partial re-runs."""
    return {"has_context": store.load_last_blackboard() is not None}


_PG_RUNS: dict[str, dict] = {}


def _run_from_agent_bg(task_id: str, start_agent: str, product_key: str) -> None:
    """Run a partial pipeline re-run on a background thread, teeing stdout
    into the task record (for polling) and the console (live progress)."""
    rec = _PG_RUNS[task_id]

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
        bb = run_from_agent(start_agent, product_key=product_key)
        rec.update({
            "status": "done",
            "run_status": bb.get("status"),
            "trace_id": bb.get("trace_id"),
            "eval_results": _jsonable(bb.get("eval_results", {})),
            "final_brief": _jsonable(bb.get("final_brief", {})),
            "quality_warnings": _jsonable(bb.get("quality_warnings", [])),
        })
    except Exception as exc:  # noqa: BLE001
        rec["logs"] = rec.get("logs", "") + "\n[ERROR] " + traceback.format_exc()
        rec["error"] = str(exc)
        rec["status"] = "error"
    finally:
        sys.stdout = orig


@router.post("/api/agent-pages/pages/{agent_name}/run-from")
def run_from(agent_name: str, body: RunFromRequest):
    task_id = uuid.uuid4().hex
    _PG_RUNS[task_id] = {"status": "running", "logs": ""}
    threading.Thread(
        target=_run_from_agent_bg, args=(task_id, agent_name, body.product_key), daemon=True,
    ).start()
    return {"task_id": task_id}


@router.get("/api/agent-pages/tasks/{task_id}")
def task_status(task_id: str):
    rec = _PG_RUNS.get(task_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="unknown task_id")
    return rec


# ── Image registry ────────────────────────────────────────────────────────────

@router.get("/api/agent-pages/registry/images")
def list_images():
    return registry.get_all_images()


@router.post("/api/agent-pages/registry/rollback")
def rollback(body: RollbackRequest):
    try:
        return page_manager.rollback_to_image(body.image_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# ── Run history ───────────────────────────────────────────────────────────────

@router.get("/api/agent-pages/runs")
def run_history(limit: int = 50):
    return registry.get_run_history(limit=limit)


# ── Danger zone ───────────────────────────────────────────────────────────────

@router.post("/api/agent-pages/reset")
def reset():
    result = reset_pipeline()
    return {
        "success": result.success,
        "db_cleared": result.db_cleared,
        "db_rows_deleted": result.db_rows_deleted,
        "phoenix_cleared": result.phoenix_cleared,
        "phoenix_message": result.phoenix_message,
        "errors": result.errors,
    }
