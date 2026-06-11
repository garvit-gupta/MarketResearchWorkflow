# SurfCoders for Agentic AI — market research multi-agent system
#
# Environment loading order:
#   1. .env      — gitignored; holds RUN_MODE, credentials, project constants
#                  (copy .env.example to .env and fill in your values)
#   2. RUN_MODE  — stamps PHOENIX_BASE_URL, PHOENIX_COLLECTOR_ENDPOINT, MODEL_TIER
#
# In Cloud Run the container env vars are injected directly, so step 1 is a no-op.

import os
from pathlib import Path
from dotenv import load_dotenv as _load_dotenv

_ROOT = Path(__file__).resolve().parent.parent
_load_dotenv(_ROOT / ".env")

# ── RUN_MODE resolution ───────────────────────────────────────────────────────
# RUN_MODE stamps the three derived vars so callers never set them by hand.
# PHOENIX_API_KEY and Google credentials are always read from .env.local / secrets.

_MODE_SETTINGS: dict[str, dict[str, str]] = {
    "test-local": {
        "PHOENIX_BASE_URL": "http://localhost:6006",
        "PHOENIX_COLLECTOR_ENDPOINT": "http://localhost:6006/v1/traces",
        "MODEL_TIER": "flash",
    },
    # Cloud modes do NOT set PHOENIX_COLLECTOR_ENDPOINT or PHOENIX_BASE_URL here —
    # both are space-specific. Set PHOENIX_COLLECTOR_ENDPOINT in .env as
    #   https://app.phoenix.arize.com/s/<your-space>/v1/traces
    # and PHOENIX_BASE_URL is derived from it below (collector minus /v1/traces).
    "test-cloud": {
        "MODEL_TIER": "flash",
    },
    "prod": {
        "MODEL_TIER": "pro",
    },
}

_CLOUD_MODES = {"test-cloud", "prod"}

_run_mode = os.getenv("RUN_MODE", "test-local")
_settings = _MODE_SETTINGS.get(_run_mode)
if _settings is None:
    raise ValueError(
        f"Unknown RUN_MODE={_run_mode!r}. Valid values: {list(_MODE_SETTINGS)}"
    )
for _k, _v in _settings.items():
    os.environ[_k] = _v

if _run_mode in _CLOUD_MODES:
    _collector = os.getenv("PHOENIX_COLLECTOR_ENDPOINT")
    if not _collector:
        raise ValueError(
            f"RUN_MODE={_run_mode!r} requires PHOENIX_COLLECTOR_ENDPOINT in .env.\n"
            "Set it to: https://app.phoenix.arize.com/s/<your-space>/v1/traces\n"
            "(find your space name in the Phoenix Cloud URL after logging in)"
        )
    # PHOENIX_BASE_URL (used by the Phoenix MCP server) is space-specific, just
    # like the collector. Derive it from the collector endpoint so the MCP reads
    # the SAME space the traces are written to. A bare-domain base URL makes
    # phoenix-mcp fail with "server version could not be determined".
    if _collector.endswith("/v1/traces"):
        os.environ["PHOENIX_BASE_URL"] = _collector[: -len("/v1/traces")]
