"""
Playground tab — interactive DAG graph for the 5-agent demo pipeline.

Click a node to inspect its HEAD prompt and latest LLM I/O from Phoenix.
Click "Run from here" to re-run that agent + all downstream agents using
the last run's upstream context, then optionally promote.
"""

from __future__ import annotations

from typing import Optional

import pandas as pd
import streamlit as st

from app.agent_pages.models import AgentPage
from app.agent_pages.page_manager import page_manager
from app.agent_pages import store as _store


# ── Pipeline topology ─────────────────────────────────────────────────────────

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

AGENT_LEVEL: dict[str, int] = {
    "TaskFramerAgent":       0,
    "PlannerRetrieverAgent": 1,
    "SourceNormalizerAgent": 2,
    "EvidenceExtractorAgent":3,
    "MarketMapperAgent":     4,
    "SynthesisAgent":        5,
    "SkepticAgent":          6,
    "ReconcilerAgent":       7,
    "GenericEvaluatorAgent": 8,
}

DISPLAY_NAME: dict[str, str] = {
    "TaskFramerAgent":        "Task\nFramer",
    "PlannerRetrieverAgent":  "Planner\nRetriever",
    "SourceNormalizerAgent":  "Source\nNormalizer",
    "EvidenceExtractorAgent": "Evidence\nExtractor",
    "MarketMapperAgent":      "Market\nMapper",
    "SynthesisAgent":         "Synthesis",
    "SkepticAgent":           "Skeptic",
    "ReconcilerAgent":        "Reconciler",
    "GenericEvaluatorAgent":  "Evaluator\n(Governance)",
}

# (source, target, edge label)
DEMO_EDGES: list[tuple[str, str, str]] = [
    ("TaskFramerAgent",       "PlannerRetrieverAgent",  "product_profile"),
    ("PlannerRetrieverAgent", "SourceNormalizerAgent",  "evidence_pack"),
    ("SourceNormalizerAgent", "EvidenceExtractorAgent", "normalized_sources"),
    ("EvidenceExtractorAgent","MarketMapperAgent",      "evidence"),
    ("MarketMapperAgent",     "SynthesisAgent",         "market_map"),
    ("SynthesisAgent",        "SkepticAgent",           "draft_brief"),
    ("SynthesisAgent",        "ReconcilerAgent",        "draft_brief"),
    ("SkepticAgent",          "ReconcilerAgent",        "skeptic_memo"),
    ("ReconcilerAgent",       "GenericEvaluatorAgent",  "final_brief"),
]


# ── Colour / score helpers ────────────────────────────────────────────────────

def _avg(scores: dict) -> Optional[float]:
    if not scores:
        return None
    return round(sum(scores.values()) / len(scores), 3)


def _head_avg(page: Optional[AgentPage]) -> Optional[float]:
    if not page or not page.iterations:
        return None
    head = next((it for it in page.iterations if it.iter_num == page.head_iter), None)
    return _avg(head.scores) if head else None


def _node_color(avg: Optional[float]) -> str:
    if avg is None:
        return "#adb5bd"
    if avg >= 0.85:
        return "#34A853"
    if avg >= 0.65:
        return "#FBBC04"
    return "#EA4335"


# ── Graph builder ─────────────────────────────────────────────────────────────

def _build_agraph(pages_by_name: dict[str, Optional[AgentPage]]):
    from streamlit_agraph import Node, Edge, Config

    selected = st.session_state.get("pg_selected")
    nodes = []
    for agent_name in DEMO_AGENTS:
        page = pages_by_name.get(agent_name)
        avg = _head_avg(page)
        colour = _node_color(avg)
        is_sel = agent_name == selected
        version = page.image_version if page else "—"
        score_str = f"{avg:.2f}" if avg is not None else "—"
        label = f"{DISPLAY_NAME[agent_name]}\n{version} · {score_str}"

        nodes.append(Node(
            id=agent_name,
            label=label,
            color={
                "background": colour,
                "border": "#0d6efd" if is_sel else "#ffffff",
                "highlight": {"background": colour, "border": "#0d6efd"},
            },
            size=55 if is_sel else 45,
            shape="dot",
            x=AGENT_LEVEL[agent_name] * 220,
            y=0,
            fixed=True,
            borderWidth=5 if is_sel else 2,
            font={"size": 14, "color": "#ffffff", "multi": True},
        ))

    edges = [
        Edge(
            source=src,
            target=tgt,
            label=lbl,
            color={"color": "#6c757d", "highlight": "#0d6efd"},
            font={"size": 9, "color": "#495057", "align": "middle"},
            arrows="to",
            smooth={"type": "curvedCW", "roundness": 0.15},
        )
        for src, tgt, lbl in DEMO_EDGES
    ]

    config = Config(
        width="100%",
        height=300,
        directed=True,
        physics=False,
        hierarchical=False,
        nodeHighlightBehavior=True,
        highlightColor="#e8f0fe",
        collapsible=False,
        interaction={
            "zoomView": False,
        },
    )
    return nodes, edges, config


# ── Phoenix LLM I/O fetcher ───────────────────────────────────────────────────

def _attr(span: dict, key: str):
    if not isinstance(span, dict):
        return None
    if key in span:
        return span[key]
    attrs = span.get("attributes") or {}
    if isinstance(attrs, dict):
        return attrs.get(key)
    return None


def _spans_list(payload) -> list[dict]:
    if isinstance(payload, list):
        return [s for s in payload if isinstance(s, dict)]
    if isinstance(payload, dict):
        for k in ("items", "data", "spans", "results"):
            if isinstance(payload.get(k), list):
                return [s for s in payload[k] if isinstance(s, dict)]
    return []


def _fetch_llm_io(agent_name: str, trace_id: Optional[str]) -> dict:
    """Pull the most recent LLM span for agent_name from Arize Phoenix via MCP."""
    try:
        from app.instrumentation import SyncPhoenixMCPClient
        from app.instrumentation.phoenix_setup import PROJECT_NAME

        with SyncPhoenixMCPClient() as mcp:
            raw = mcp.get_spans(project_identifier=PROJECT_NAME, limit=300)

        spans = _spans_list(raw)

        # Build ID → span map for parent lookup
        span_by_id: dict[str, dict] = {}
        for s in spans:
            sid = (
                _attr(s, "context.span_id")
                or (_attr(s, "context") or {}).get("span_id")
                or _attr(s, "span_id")
                or _attr(s, "id")
                or ""
            )
            if sid:
                span_by_id[sid] = s

        # Collect span IDs belonging to our target agent
        agent_span_ids: set[str] = set()
        for s in spans:
            if _attr(s, "agent.name") == agent_name:
                sid = (
                    _attr(s, "context.span_id")
                    or (_attr(s, "context") or {}).get("span_id")
                    or _attr(s, "span_id")
                    or _attr(s, "id")
                    or ""
                )
                if sid:
                    agent_span_ids.add(sid)

        # LLM spans whose parent is one of the agent spans
        llm_spans = []
        for s in spans:
            kind = _attr(s, "openinference.span.kind") or ""
            if kind != "LLM" and _attr(s, "name") != "llm_call":
                continue
            parent_id = (
                _attr(s, "parent_id")
                or (_attr(s, "context") or {}).get("parent_id")
                or ""
            )
            if parent_id in agent_span_ids:
                llm_spans.append(s)

        # Prefer spans from the last known trace
        if trace_id and llm_spans:
            in_trace = [
                s for s in llm_spans
                if (
                    _attr(s, "context.trace_id")
                    or (_attr(s, "context") or {}).get("trace_id")
                    or _attr(s, "trace_id")
                ) == trace_id
            ]
            if in_trace:
                llm_spans = in_trace

        # Fallback: any LLM span that has input.value
        if not llm_spans:
            llm_spans = [
                s for s in spans
                if (
                    _attr(s, "openinference.span.kind") == "LLM"
                    or _attr(s, "name") == "llm_call"
                )
                and _attr(s, "input.value")
            ]

        if not llm_spans:
            return {"error": f"No LLM spans found for {agent_name}. Run the pipeline first."}

        span = llm_spans[0]
        span_id = (
            _attr(span, "context.span_id")
            or (_attr(span, "context") or {}).get("span_id")
            or _attr(span, "span_id")
            or _attr(span, "id")
            or ""
        )
        return {
            "input":   _attr(span, "input.value") or "(not captured)",
            "output":  _attr(span, "output.value") or "(not captured)",
            "model":   _attr(span, "llm.model_name") or "—",
            "span_id": span_id[:20],
        }

    except Exception as exc:
        return {"error": str(exc)}


# ── Inspection panel tabs ─────────────────────────────────────────────────────

def _render_prompt_tab(agent_name: str, page: Optional[AgentPage]) -> None:
    if page is None:
        st.info("No page record yet — run the pipeline once to create it.")
        return

    head = next((it for it in page.iterations if it.iter_num == page.head_iter), None)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Image version", page.image_version)
    c2.metric("Status", page.status)
    avg = _head_avg(page)
    c3.metric("HEAD avg score", f"{avg:.3f}" if avg is not None else "—")
    c4.metric("Iterations", len(page.iterations))

    if head:
        st.markdown(
            f"**HEAD → iter {head.iter_num}** · source: `{head.source}`"
            + (f" · Δ {head.delta_overall:+.1f}%" if head.delta_overall is not None else "")
        )
        if head.notes:
            st.caption(head.notes)
        if head.scores:
            st.markdown(
                "**Scores:** "
                + "  ".join(f"`{k}={v:.2f}`" for k, v in head.scores.items())
            )
        with st.expander("Current prompt snapshot (HEAD)", expanded=True):
            st.code(head.prompt_snapshot or "(empty)", language="text")
    else:
        st.info("No iterations yet.")

    # Read/write contract
    from app.agent_pages.dependency_tracker import BLACKBOARD_CONTRACTS
    contract = BLACKBOARD_CONTRACTS.get(agent_name, {})
    if contract:
        with st.expander("Blackboard contract"):
            col_r, col_w = st.columns(2)
            col_r.markdown("**Reads**")
            for k in contract.get("reads", []):
                col_r.code(k)
            col_w.markdown("**Writes**")
            for k in contract.get("writes", []):
                col_w.code(k)


def _render_llm_io_tab(agent_name: str) -> None:
    last_bb = _store.load_last_blackboard()
    trace_id = (last_bb or {}).get("blackboard", {}).get("trace_id")

    if trace_id:
        st.caption(f"Last known trace: `{trace_id[:24]}…`")
    else:
        st.caption("No saved trace ID — will fetch the most recent LLM span for this agent.")

    fetch_key = f"pg_llm_io_{agent_name}"

    if fetch_key not in st.session_state:
        with st.spinner("Querying Phoenix via MCP — this takes ~5 s…"):
            st.session_state[fetch_key] = _fetch_llm_io(agent_name, trace_id)

    if st.button("Refresh LLM I/O from Phoenix", key=f"fetch_io_{agent_name}", type="secondary"):
        with st.spinner("Querying Phoenix via MCP — this takes ~5 s…"):
            st.session_state[fetch_key] = _fetch_llm_io(agent_name, trace_id)

    result: Optional[dict] = st.session_state.get(fetch_key)

    if "error" in result:
        st.error(result["error"])
        return

    st.markdown(
        f"**Model:** `{result.get('model', '—')}`  ·  "
        f"**Span:** `{result.get('span_id', '—')}`"
    )
    st.markdown("---")

    col_in, col_out = st.columns(2)
    with col_in:
        st.markdown("#### LLM Input (prompt sent to model)")
        st.text_area(
            "llm_input",
            value=result.get("input", ""),
            height=420,
            label_visibility="collapsed",
            key=f"pg_in_{agent_name}",
            disabled=True,
        )
    with col_out:
        st.markdown("#### LLM Output (model response)")
        st.text_area(
            "llm_output",
            value=result.get("output", ""),
            height=420,
            label_visibility="collapsed",
            key=f"pg_out_{agent_name}",
            disabled=True,
        )


def _render_run_tab(agent_name: str, page: Optional[AgentPage]) -> None:
    last_bb = _store.load_last_blackboard()
    has_context = last_bb is not None

    idx = DEMO_AGENTS.index(agent_name)
    downstream = DEMO_AGENTS[idx + 1:]

    st.markdown(
        f"Re-runs **{agent_name}** with its current HEAD prompt, "
        f"then continues through: "
        + " → ".join(f"`{a}`" for a in downstream) if downstream
        else f"Re-runs **{agent_name}** (final governance agent — no downstream)."
    )

    if not has_context and agent_name != "TaskFramerAgent":
        st.warning(
            "No saved pipeline context found.  \n"
            "Run the full pipeline at least once first, or start from **TaskFramerAgent** "
            "which needs no prior context."
        )

    # Product selector
    product_key_options = ["lashcomb_pro"]
    try:
        import json
        from pathlib import Path
        pi = Path(__file__).resolve().parents[3] / "product_inputs.json"
        product_key_options = list(json.loads(pi.read_text()).keys())
    except Exception:
        pass

    product_key = st.selectbox(
        "Product",
        product_key_options,
        help="Used only when running from TaskFramerAgent or when no saved context exists.",
        key=f"pg_pk_{agent_name}",
    )

    run_disabled = not has_context and agent_name != "TaskFramerAgent"
    result_key = f"pg_run_result_{agent_name}"

    col_run, col_clear = st.columns([2, 1])
    with col_run:
        if st.button(
            f"▶  Run from {DISPLAY_NAME[agent_name].replace(chr(10), ' ')} →",
            type="primary",
            key=f"pg_run_{agent_name}",
            disabled=run_disabled,
        ):
            st.session_state.pop(result_key, None)
            with st.spinner(f"Running {agent_name} + downstream agents…"):
                try:
                    from app.main import run_from_agent
                    bb = run_from_agent(agent_name, product_key=product_key)
                    st.session_state[result_key] = bb
                except Exception as exc:
                    st.error(f"Run failed: {exc}")
                    return
    with col_clear:
        if st.button("Clear result", key=f"pg_clear_{agent_name}"):
            st.session_state.pop(result_key, None)
            st.rerun()

    result = st.session_state.get(result_key)
    if not result:
        return

    status = result.get("status", "?")
    icon = {"pass": "✅", "escalate": "⚠️", "failed": "❌"}.get(status, "↻")
    st.success(
        f"{icon} Run complete — **{status}**  ·  "
        f"trace: `{result.get('trace_id', '')[:20]}…`"
    )

    # Stage scores table
    eval_results = result.get("eval_results", {})
    rows = []
    for stage, ev in eval_results.items():
        if isinstance(ev, dict) and ev.get("scores"):
            avg = _avg(ev["scores"])
            rows.append({
                "Stage":   stage,
                "Status":  ev.get("status", "—"),
                "Avg":     f"{avg:.3f}" if avg else "—",
                "Scores":  "  ".join(f"{k}={v:.2f}" for k, v in ev["scores"].items()),
            })
    if rows:
        st.markdown("**Stage scores:**")
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)

    # Final brief preview
    final = result.get("final_brief", {})
    if final:
        with st.expander("Final brief — executive summary & recommendation"):
            st.markdown(f"**Summary:** {final.get('executive_summary', '—')}")
            st.markdown(f"**Recommendation:** {final.get('recommendation', '—')}")
            caveats = final.get("caveats", [])
            if caveats:
                st.markdown("**Caveats:** " + "  •  ".join(caveats))

    # Quality warnings
    warnings = result.get("quality_warnings", [])
    if warnings:
        with st.expander(f"{len(warnings)} quality warning(s)"):
            for w in warnings:
                st.warning(
                    f"Stage `{w.get('stage')}` iter {w.get('iteration')}: "
                    + ", ".join(f"{k}={v:.2f}" for k, v in w.get("scores_below_threshold", {}).items())
                )

    # Promote button — only shown when the run passed
    if status == "pass" and page is not None:
        st.markdown("---")
        st.markdown("Run passed — promote this agent's HEAD prompt to the Image Registry?")
        if st.button(
            f"Promote {agent_name} → Image Registry",
            type="primary",
            key=f"pg_promote_{agent_name}",
        ):
            updated = page_manager.promote(agent_name)
            st.success(f"Promoted {agent_name} → {updated.image_version}")
            st.session_state.pop(result_key, None)
            st.rerun()


# ── Iterate & Promote tab ─────────────────────────────────────────────────────

def _render_improve_tab(agent_name: str, page: Optional[AgentPage]) -> None:
    if page is None:
        st.info("No page record yet — run the pipeline once to create it.")
        return

    from app.agent_pages.auto_improver import preview_inspection, apply_inspection

    # ── Iteration table ───────────────────────────────────────────────────────
    if page.iterations:
        rows = []
        for it in page.iterations:
            avg = _avg(it.scores)
            rows.append({
                "#":      it.iter_num,
                "Date":   it.timestamp[:16].replace("T", " "),
                "Source": it.source,
                "Scores": (
                    ", ".join(f"{k}={v:.2f}" for k, v in it.scores.items())
                    if it.scores else "pending…"
                ),
                "Avg":    f"{avg:.3f}" if avg is not None else "—",
                "Δ":      f"{it.delta_overall:+.1f}%" if it.delta_overall is not None else "—",
                "HEAD":   "◉" if it.iter_num == page.head_iter else "",
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

        st.markdown("---")
        iter_options = [it.iter_num for it in page.iterations]
        c1, c2, c3 = st.columns(3)
        with c1:
            chosen = st.selectbox(
                "Move HEAD to iteration", iter_options,
                index=iter_options.index(page.head_iter) if page.head_iter in iter_options else 0,
                key=f"pg_head_sel_{agent_name}",
            )
            if st.button("Set HEAD", key=f"pg_set_head_{agent_name}"):
                page_manager.move_head(agent_name, chosen)
                st.success(f"HEAD → iter {chosen}")
                st.rerun()
        with c2:
            if st.button("Pick best-scoring", key=f"pg_best_{agent_name}"):
                page_manager.pick_best_head(agent_name)
                st.success("HEAD moved to best-scoring iteration")
                st.rerun()
        with c3:
            if st.button("Mark ready for promotion", key=f"pg_ready_{agent_name}"):
                page_manager.mark_ready(agent_name)
                st.success("Status → ready")
                st.rerun()
    else:
        st.info("No iterations yet.")

    # ── Phoenix Inspector ─────────────────────────────────────────────────────
    st.markdown("---")
    st.markdown("#### Phoenix Inspector")
    st.caption(
        "Reads real error traces from Arize Phoenix and proposes a targeted prompt fix."
    )

    used, total = page.auto_budget_used, page.auto_budget_total
    st.progress(used / total if total else 0, text=f"Budget: {used}/{total}")

    exhausted = used >= total
    preview_key = f"inspector_preview_{agent_name}"
    edit_key    = f"inspector_edit_{agent_name}"

    ca, cb = st.columns(2)
    with ca:
        if st.button(
            "Run Phoenix Inspector",
            disabled=exhausted,
            key=f"pg_auto_{agent_name}",
            help="Queries Arize Phoenix for real failure traces and returns a proposal for your review.",
        ):
            with st.spinner("Querying Phoenix traces…"):
                st.session_state[preview_key] = preview_inspection(agent_name)
                st.session_state.pop(edit_key, None)
        if exhausted:
            st.caption("Budget exhausted — reset to allow more cycles.")
    with cb:
        if st.button("Reset budget", key=f"pg_reset_{agent_name}"):
            page_manager.reset_auto_budget(agent_name)
            st.session_state.pop(preview_key, None)
            st.session_state.pop(edit_key, None)
            st.success("Budget reset to 0/3")
            st.rerun()

    proposal = st.session_state.get(preview_key)
    if proposal:
        pat = proposal.get("_pattern", {})
        addition = proposal.get("suggested_addition", "")
        is_unavailable = not addition or proposal.get("agent") == "n/a"

        with st.container(border=True):
            st.markdown("##### Proposal")
            if is_unavailable:
                st.warning(f"Inspector unavailable: {proposal.get('rationale', '')}")
            else:
                c1, c2, c3 = st.columns(3)
                c1.metric("Pattern", pat.get("pattern_name", "—"))
                c2.metric("Affected spans", pat.get("affected_span_count", 0))
                c3.metric("Avg failing score", f"{pat.get('avg_failing_score', 0):.2f}")
                st.markdown(
                    f"**Metric:** `{proposal.get('target_metric', '—')}`  |  "
                    f"**Expected lift:** `+{proposal.get('expected_lift', 0):.0%}`"
                )
                st.info(proposal.get("rationale", "—"))

                if edit_key not in st.session_state:
                    st.session_state[edit_key] = addition

                edited = st.text_area(
                    "Suggested addition (editable)",
                    key=edit_key,
                    height=140,
                    label_visibility="collapsed",
                    placeholder="Paste or type the prompt addition…",
                )
                developer_modified = edited.strip() != addition.strip()
                if developer_modified and edited.strip():
                    st.success("✎ Developer edit active — edited text will be applied.")
                elif not edited.strip():
                    st.warning("Suggestion is empty — edit before applying.")
                if developer_modified:
                    if st.button("↩ Revert to AI suggestion", key=f"pg_revert_{agent_name}"):
                        st.session_state[edit_key] = addition
                        st.rerun()

            col_apply, col_dismiss = st.columns(2)
            with col_apply:
                apply_disabled = is_unavailable or exhausted or not (
                    edited.strip() if not is_unavailable else True
                )
                if st.button(
                    "Apply this improvement", type="primary",
                    key=f"pg_apply_{agent_name}", disabled=apply_disabled,
                ):
                    final_proposal = {**proposal, "suggested_addition": edited.strip()}
                    if developer_modified:
                        final_proposal["rationale"] = (
                            proposal.get("rationale", "") + "\n\n[Developer-modified before apply]"
                        )
                    if apply_inspection(agent_name, final_proposal):
                        st.session_state.pop(preview_key, None)
                        st.session_state.pop(edit_key, None)
                        label = "developer-edited" if developer_modified else "AI-generated"
                        st.success(f"Iteration queued ({label}) — scores fill on next run.")
                        st.rerun()
                    else:
                        st.error("Budget exhausted — cannot apply.")
            with col_dismiss:
                if st.button("Dismiss", key=f"pg_dismiss_{agent_name}"):
                    st.session_state.pop(preview_key, None)
                    st.session_state.pop(edit_key, None)
                    st.rerun()

    # ── Developer injection ───────────────────────────────────────────────────
    st.markdown("---")
    st.markdown("#### Inject change")
    st.caption("Provide a rule directly — unlimited, no Phoenix budget consumed.")
    with st.form(f"pg_inj_{agent_name}"):
        change_type = st.selectbox(
            "Change type",
            ["prompt_rule", "threshold_change", "routing_change"],
            format_func=lambda x: x.replace("_", " ").title(),
        )
        instruction = st.text_area(
            "Instruction", height=100,
            placeholder="e.g. Every claim must cite a source_id.",
        )
        apply_mode = st.radio(
            "Apply mode",
            ["next_iteration", "immediate"],
            format_func=lambda x: (
                "Next auto-improve iteration" if x == "next_iteration"
                else "Immediately (new iteration now)"
            ),
            horizontal=True,
        )
        author = st.text_input("Your name / email (optional)")
        submitted = st.form_submit_button("Queue injection")

    if submitted:
        if not instruction.strip():
            st.error("Instruction cannot be empty.")
        else:
            page_manager.queue_injection(
                agent_name, instruction.strip(), change_type, apply_mode, author.strip()
            )
            st.success("Injection queued")
            st.rerun()

    # ── Promote ───────────────────────────────────────────────────────────────
    st.markdown("---")
    if page.status in ("ready", "stable", "manual", "auto_locked", "improving"):
        if st.button(
            f"Promote HEAD (iter {page.head_iter}) → Image Registry",
            type="primary",
            key=f"pg_promote_improve_{agent_name}",
        ):
            page_manager.promote(agent_name)
            st.success(f"Promoted → {page.image_version}  (recorded in Image Registry)")
            st.rerun()
    else:
        st.caption(f"Status is `{page.status}` — mark ready for promotion first.")


# ── Main entry point ──────────────────────────────────────────────────────────

def render_playground(pages: list[AgentPage]) -> None:
    """Render the Playground tab inside the Agent Pages dashboard."""
    st.markdown("## Pipeline Playground")
    st.caption(
        "**Click an agent node** to open its inspection panel.  "
        "Inspect the current prompt and the latest LLM input/output from Phoenix.  "
        "Run the agent + all downstream agents with the current HEAD prompt, then promote if the scores look good."
    )

    pages_by_name: dict[str, Optional[AgentPage]] = {p.agent_name: p for p in pages}
    for name in DEMO_AGENTS:
        if name not in pages_by_name:
            pages_by_name[name] = page_manager.get_or_create_page(name)

    # ── Graph ─────────────────────────────────────────────────────────────────
    st.markdown(
        """
        <style>
        iframe[title="streamlit_agraph.agraph"] {
            display: block;
            margin: 0 auto;
            width: 100% !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    try:
        from streamlit_agraph import agraph
        nodes, edges, config = _build_agraph(pages_by_name)
        clicked = agraph(nodes=nodes, edges=edges, config=config)
        if clicked and clicked in DEMO_AGENTS:
            # Clear stale LLM I/O cache when a different node is clicked
            prev = st.session_state.get("pg_selected")
            if prev != clicked:
                st.session_state.pop(f"pg_llm_io_{prev}", None)
            st.session_state["pg_selected"] = clicked
    except ImportError:
        st.error(
            "`streamlit-agraph` is not installed.  \n"
            "Run `uv add streamlit-agraph` and restart the dashboard."
        )
        clicked = st.selectbox("Select agent (fallback)", DEMO_AGENTS, key="pg_fallback")
        if clicked:
            st.session_state["pg_selected"] = clicked

    # Score legend
    st.caption("🟢 ≥ 0.85  🟡 ≥ 0.65  🔴 < 0.65  ⬜ no data  ·  ▲ = selected node")

    # ── Inspection panel ──────────────────────────────────────────────────────
    selected = st.session_state.get("pg_selected")
    if not selected or selected not in DEMO_AGENTS:
        st.info("⬆ Click an agent node above to inspect it.")
        return

    page = pages_by_name.get(selected)
    avg = _head_avg(page)
    colour = _node_color(avg)

    st.markdown("---")
    h1, h2, h3 = st.columns([4, 1, 1])
    h1.markdown(f"### {selected}")
    h2.metric("Version", page.image_version if page else "—")
    h3.markdown(
        f"<span style='background:{colour};color:white;padding:4px 12px;"
        f"border-radius:8px;font-size:0.9rem'>"
        f"{'%.2f' % avg if avg is not None else 'no data'}</span>",
        unsafe_allow_html=True,
    )

    t_prompt, t_improve, t_io, t_run = st.tabs(
        ["📋 Prompt", "⚙️ Iterate & Promote", "🔍 LLM I/O", "▶ Run from here"]
    )
    with t_prompt:
        _render_prompt_tab(selected, page)
    with t_improve:
        _render_improve_tab(selected, page)
    with t_io:
        _render_llm_io_tab(selected)
    with t_run:
        _render_run_tab(selected, page)
