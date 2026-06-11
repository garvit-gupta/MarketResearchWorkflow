"""
SQLite-backed storage for AgentPage records.

All I/O goes through a module-level threading.Lock so the pipeline
(which may call record_eval from parallel threads) and the Streamlit
dashboard (which reads all pages on each refresh) don't race.

DB file: app/agent_pages/data/pages.db
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Optional

from .models import AgentPage, ImageRecord, PipelineRun

_DATA_DIR = Path(__file__).resolve().parent / "data"
_DATA_DIR.mkdir(exist_ok=True)
_DB_PATH = _DATA_DIR / "pages.db"

_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS agent_pages (
            page_id    TEXT PRIMARY KEY,
            agent_name TEXT NOT NULL UNIQUE,
            data       TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS image_registry (
            image_id   TEXT PRIMARY KEY,
            agent_name TEXT NOT NULL,
            version    TEXT NOT NULL,
            tagged_at  TEXT NOT NULL,
            data       TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS pipeline_runs (
            run_id    TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            data      TEXT NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def save_page(page: AgentPage) -> None:
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO agent_pages (page_id, agent_name, data) VALUES (?, ?, ?)",
            (page.page_id, page.agent_name, page.model_dump_json()),
        )
        conn.commit()
        conn.close()


def load_page(agent_name: str) -> Optional[AgentPage]:
    with _lock:
        conn = _connect()
        row = conn.execute(
            "SELECT data FROM agent_pages WHERE agent_name = ?", (agent_name,)
        ).fetchone()
        conn.close()
    return AgentPage.model_validate_json(row[0]) if row else None


def load_all_pages() -> list[AgentPage]:
    with _lock:
        conn = _connect()
        rows = conn.execute(
            "SELECT data FROM agent_pages ORDER BY agent_name"
        ).fetchall()
        conn.close()
    return [AgentPage.model_validate_json(row[0]) for row in rows]


def delete_page(agent_name: str) -> None:
    with _lock:
        conn = _connect()
        conn.execute("DELETE FROM agent_pages WHERE agent_name = ?", (agent_name,))
        conn.commit()
        conn.close()


# ── Image registry ────────────────────────────────────────────────────────────

def save_image_record(record: ImageRecord) -> None:
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO image_registry "
            "(image_id, agent_name, version, tagged_at, data) VALUES (?, ?, ?, ?, ?)",
            (record.image_id, record.agent_name, record.version,
             record.tagged_at, record.model_dump_json()),
        )
        conn.commit()
        conn.close()


def load_image_history(agent_name: str) -> list[ImageRecord]:
    with _lock:
        conn = _connect()
        rows = conn.execute(
            "SELECT data FROM image_registry WHERE agent_name = ? ORDER BY tagged_at DESC",
            (agent_name,),
        ).fetchall()
        conn.close()
    return [ImageRecord.model_validate_json(r[0]) for r in rows]


def load_all_image_records() -> list[ImageRecord]:
    with _lock:
        conn = _connect()
        rows = conn.execute(
            "SELECT data FROM image_registry ORDER BY tagged_at DESC"
        ).fetchall()
        conn.close()
    return [ImageRecord.model_validate_json(r[0]) for r in rows]


def load_image_by_id(image_id: str) -> Optional[ImageRecord]:
    with _lock:
        conn = _connect()
        row = conn.execute(
            "SELECT data FROM image_registry WHERE image_id = ?", (image_id,)
        ).fetchone()
        conn.close()
    return ImageRecord.model_validate_json(row[0]) if row else None


# ── Pipeline runs ─────────────────────────────────────────────────────────────

def save_pipeline_run(run: PipelineRun) -> None:
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO pipeline_runs (run_id, timestamp, data) VALUES (?, ?, ?)",
            (run.run_id, run.timestamp, run.model_dump_json()),
        )
        conn.commit()
        conn.close()


def load_pipeline_runs(limit: int = 50) -> list[PipelineRun]:
    with _lock:
        conn = _connect()
        rows = conn.execute(
            "SELECT data FROM pipeline_runs ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()
    return [PipelineRun.model_validate_json(r[0]) for r in rows]


# ── Last blackboard snapshot (for playground partial re-runs) ─────────────────

_LAST_BB_PATH = _DATA_DIR / "last_blackboard.json"


def _to_plain(obj):
    """Recursively convert ThreadSafeBlackboard / nested dicts to plain Python objects."""
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_plain(item) for item in obj]
    return obj


def save_last_blackboard(run_id: str, data: dict) -> None:
    """Persist the most recent blackboard snapshot so the Playground can restore upstream context."""
    import json
    try:
        payload = {"run_id": run_id, "blackboard": _to_plain(data)}
        _LAST_BB_PATH.write_text(json.dumps(payload, default=str), encoding="utf-8")
    except Exception:
        pass  # never crash the pipeline for playground persistence


def load_last_blackboard() -> Optional[dict]:
    """Return the most recent blackboard snapshot, or None if not yet saved."""
    import json
    if not _LAST_BB_PATH.exists():
        return None
    try:
        return json.loads(_LAST_BB_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None
