"""
Phoenix / OpenTelemetry initialisation.

Uses phoenix.otel.register() which handles Phoenix Cloud auth automatically
when PHOENIX_API_KEY is set.

Call register_tracer() once at process startup, then use get_tracer() and
get_phoenix_client() anywhere in the codebase.
"""

import os
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider

_tracer: otel_trace.Tracer | None = None
_provider: TracerProvider | None = None

PROJECT_NAME = os.getenv("PHOENIX_PROJECT_NAME", "surfcoders-market-research")


def register_tracer() -> otel_trace.Tracer:
    """
    Initialise the tracer via phoenix.otel.register().

    phoenix.otel.register() automatically reads:
      PHOENIX_API_KEY            → authenticates to Phoenix Cloud
      PHOENIX_COLLECTOR_ENDPOINT → OTLP endpoint (defaults to localhost:6006)
      PHOENIX_PROJECT_NAME       → project label in Phoenix UI
    """
    global _tracer, _provider

    import warnings
    warnings.filterwarnings(
        "ignore", message="Could not infer collector endpoint protocol"
    )

    from phoenix.otel import register

    endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "http://localhost:6006/v1/traces")
    api_key = os.getenv("PHOENIX_API_KEY", "") or None
    _provider = register(
        project_name=PROJECT_NAME,
        endpoint=endpoint,
        api_key=api_key,
        auto_instrument=True,
    )

    _tracer = otel_trace.get_tracer(PROJECT_NAME)
    return _tracer


def get_tracer() -> otel_trace.Tracer:
    if _tracer is None:
        return register_tracer()
    return _tracer


def get_provider() -> TracerProvider:
    if _provider is None:
        register_tracer()
    return _provider  # type: ignore[return-value]


def get_phoenix_client():
    """Return a Phoenix HTTP client for logging evaluations and API calls."""
    try:
        from phoenix.client import Client
        api_key = os.getenv("PHOENIX_API_KEY") or ""
        # Phoenix Cloud REST API lives at the same space-specific prefix as the
        # OTLP collector: strip /v1/traces to get the base.
        collector = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "")
        base_url = (
            collector.removesuffix("/v1/traces")
            if collector.endswith("/v1/traces")
            else os.getenv("PHOENIX_BASE_URL", "http://localhost:6006")
        )
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        return Client(base_url=base_url, headers=headers)
    except Exception:
        return None


def log_span_evals(span_id: str, stage: str, scores: dict, eval_criteria: dict) -> None:
    """Annotate a Phoenix span with structured eval scores."""
    try:
        import pandas as pd
        from phoenix.trace import SpanEvaluations

        client = get_phoenix_client()
        if client is None:
            return

        rows = []
        for metric, score in scores.items():
            threshold = eval_criteria.get(stage, {}).get(metric, 0.75)
            label = "pass" if score >= threshold else "fail"
            rows.append({
                "span_id": span_id,
                "name": metric,
                "score": score,
                "label": label,
                "explanation": (
                    f"{metric}={score:.2f} "
                    f"({'≥' if label == 'pass' else '<'} threshold={threshold})"
                ),
            })

        if not rows:
            return

        df = pd.DataFrame(rows)
        for metric in df["name"].unique():
            sub = df[df["name"] == metric].copy()
            client.log_evaluations(
                SpanEvaluations(eval_name=f"{stage}_{metric}", dataframe=sub)
            )
    except Exception:
        pass  # best-effort; never crash the pipeline for observability
