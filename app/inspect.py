"""
Standalone PhoenixInspectorAgent runner.

Runs the outer-loop introspection out-of-band (no pipeline execution). Pulls real
failure data via Phoenix MCP, asks Gemini to propose a fix, and prints the
proposal to stdout.

Usage:
    python -m app.inspect
    python -m app.inspect --json     # raw JSON output for piping
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime

from opentelemetry import trace as otel_trace
from openinference.semconv.trace import SpanAttributes

from app.agents.phoenix_inspector import PhoenixInspectorAgent
from app.instrumentation import get_tracer, register_tracer
from app.instrumentation.phoenix_setup import get_provider


def _new_inspection_blackboard() -> dict:
    """Minimal blackboard for a standalone inspector run."""
    return {
        "run_id": f"inspect-{datetime.now().strftime('%Y%m%d-%H%M%S')}",
        "trace_id": "",
        "improvement_log": [],
        "active_prompt_versions": {},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="app.inspect",
        description="Run PhoenixInspectorAgent out-of-band against Phoenix Cloud.",
    )
    parser.add_argument(
        "--json", action="store_true", help="Print proposal as raw JSON only."
    )
    args = parser.parse_args(argv)

    register_tracer()
    tracer = get_tracer()
    blackboard = _new_inspection_blackboard()

    if not args.json:
        print(f"\n{'='*60}")
        print(f"  Phoenix Inspector — out-of-band run")
        print(f"  run_id={blackboard['run_id']}")
        print(f"{'='*60}\n")

    with tracer.start_as_current_span(
        "PhoenixInspectorStandalone",
        attributes={
            SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN",
            "run_id": blackboard["run_id"],
            "trigger": "out_of_band_cli",
        },
    ) as root_span:
        root_ctx = otel_trace.set_span_in_context(root_span)
        blackboard["trace_id"] = format(root_span.get_span_context().trace_id, "032x")
        proposal = PhoenixInspectorAgent().run(blackboard, root_ctx)
        root_span.set_attribute("proposal.agent", proposal.get("agent", ""))
        root_span.set_attribute("proposal.change_type", proposal.get("change_type", ""))

    time.sleep(1.0)
    get_provider().force_flush()

    if args.json:
        print(json.dumps({
            "run_id": blackboard["run_id"],
            "trace_id": blackboard["trace_id"],
            "proposal": proposal,
            "improvement_log": blackboard["improvement_log"],
        }, indent=2, default=str))
    else:
        print("\n── Proposal ──")
        for k, v in proposal.items():
            print(f"  {k}: {v}")
        print(f"\ntrace_id={blackboard['trace_id']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
