"""
Pipeline reset utility.

Wipes all local and remote state so the system starts clean:

  1. pages.db       — truncates agent_pages, image_registry, pipeline_runs
  2. Phoenix traces  — deletes the project (and all its traces/spans) via
                       the Phoenix REST API; it is recreated automatically
                       on the next pipeline run
  3. Returns a ResetResult summary that the dashboard can display

Safe to call while the pipeline is not running.
Idempotent — safe to call multiple times.

Usage (programmatic):
    from app.reset import reset_pipeline
    result = reset_pipeline()

Usage (CLI):
    uv run python -m app.reset
"""

from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

# ── DB path (mirrors store.py) ────────────────────────────────────────────────

_DB_PATH = Path(__file__).resolve().parent / "agent_pages" / "data" / "pages.db"
_db_lock = threading.Lock()


# ── Result container ──────────────────────────────────────────────────────────

@dataclass
class ResetResult:
    db_cleared:        bool = False
    db_rows_deleted:   dict[str, int] = field(default_factory=dict)
    phoenix_cleared:   bool = False
    phoenix_message:   str = ""
    errors:            list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.db_cleared and not self.errors


# ── DB reset ──────────────────────────────────────────────────────────────────

def _reset_db(result: ResetResult) -> None:
    """Truncate all three tables in pages.db."""
    if not _DB_PATH.exists():
        result.db_cleared = True
        result.db_rows_deleted = {"agent_pages": 0, "image_registry": 0, "pipeline_runs": 0}
        return
    try:
        with _db_lock:
            conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
            counts: dict[str, int] = {}
            for table in ("agent_pages", "image_registry", "pipeline_runs"):
                try:
                    row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                    counts[table] = row[0] if row else 0
                    conn.execute(f"DELETE FROM {table}")
                except sqlite3.OperationalError:
                    counts[table] = 0  # table doesn't exist yet — already clean
            conn.commit()
            conn.close()
        result.db_cleared = True
        result.db_rows_deleted = counts
    except Exception as exc:
        result.errors.append(f"DB reset failed: {exc}")


# ── Phoenix traces reset ──────────────────────────────────────────────────────

def _reset_phoenix(result: ResetResult) -> None:
    """
    Delete the Phoenix project (and all its traces/spans) via REST API.

    Phoenix recreates the project automatically on the next OTLP ingest.
    Works for both Phoenix Cloud and self-hosted (localhost:6006).
    """
    import requests

    base_url = os.getenv("PHOENIX_BASE_URL", "http://localhost:6006").rstrip("/")
    api_key  = os.getenv("PHOENIX_API_KEY", "")
    project  = os.getenv("PHOENIX_PROJECT_NAME", "surfcoders-market-research")

    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        # Step 1 — resolve the project ID from its name
        resp = requests.get(
            f"{base_url}/v1/projects",
            headers=headers,
            timeout=10,
        )
        resp.raise_for_status()
        projects = resp.json().get("data", [])
        project_id: str | None = None
        for p in projects:
            if p.get("name") == project:
                project_id = p.get("id") or p.get("project_id")
                break

        if not project_id:
            result.phoenix_cleared = True
            result.phoenix_message = (
                f"Project '{project}' not found in Phoenix — nothing to delete "
                "(it will be created fresh on next run)."
            )
            return

        # Step 2 — delete the project (cascades to all traces and spans)
        del_resp = requests.delete(
            f"{base_url}/v1/projects/{project_id}",
            headers=headers,
            timeout=15,
        )
        if del_resp.status_code in (200, 204, 404):
            result.phoenix_cleared = True
            result.phoenix_message = (
                f"Phoenix project '{project}' (id={project_id}) deleted. "
                "It will be recreated on the next pipeline run."
            )
        else:
            result.errors.append(
                f"Phoenix DELETE returned {del_resp.status_code}: {del_resp.text[:200]}"
            )
    except requests.exceptions.ConnectionError:
        # Phoenix not running — treat as already clear
        result.phoenix_cleared = True
        result.phoenix_message = (
            f"Phoenix at {base_url} is unreachable — no traces to delete."
        )
    except Exception as exc:
        result.errors.append(f"Phoenix reset failed: {exc}")


# ── Public entry point ────────────────────────────────────────────────────────

def reset_pipeline() -> ResetResult:
    """
    Full pipeline reset.  Clears the local DB and the Phoenix project.
    Returns a ResetResult with per-step status.
    """
    result = ResetResult()
    _reset_db(result)
    _reset_phoenix(result)
    return result


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import app  # loads .env / RUN_MODE
    print("Resetting pipeline state…\n")
    r = reset_pipeline()

    # DB
    if r.db_cleared:
        rows = ", ".join(f"{t}={n}" for t, n in r.db_rows_deleted.items())
        print(f"  ✓ DB cleared  ({rows} rows deleted)")
    else:
        print("  ✗ DB reset FAILED")

    # Phoenix
    if r.phoenix_cleared:
        print(f"  ✓ Phoenix: {r.phoenix_message}")
    else:
        print("  ✗ Phoenix reset FAILED")

    # Errors
    for err in r.errors:
        print(f"  ✗ {err}")

    print(f"\nOverall: {'SUCCESS' if r.success else 'PARTIAL / FAILED'}")
