"""
Agent Pages Dashboard — Streamlit UI.

Run with:
    streamlit run app/agent_pages/dashboard/app.py

Three top-level views (tabs):
  Pages & Timeline  — all agent pages, timeline chart, per-agent iteration detail
  Image Registry    — every promoted Agent Image across all agents
  Run History       — every pipeline run with scores and active image versions
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import altair as alt
import pandas as pd
import streamlit as st

from app.agent_pages.page_manager import page_manager
from app.agent_pages.auto_improver import run_auto_improve, preview_inspection, apply_inspection
from app.agent_pages import registry
from app.agent_pages.models import AgentPage
from app.reset import reset_pipeline

# ── Page config ───────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="Agent Pages",
    page_icon="🤖",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Constants ─────────────────────────────────────────────────────────────────

STATUS_COLOUR = {
    "stable":      "#6c757d",
    "improving":   "#0d6efd",
    "auto_locked": "#fd7e14",
    "manual":      "#198754",
    "ready":       "#0dcaf0",
    "promoted":    "#6f42c1",
}
STATUS_ICON = {
    "stable":      "✓",
    "improving":   "↻",
    "auto_locked": "⏸",
    "manual":      "✎",
    "ready":       "→",
    "promoted":    "✔",
}
SOURCE_COLOUR = {
    "base":      "#adb5bd",
    "auto":      "#4285F4",
    "developer": "#34A853",
    "inspector": "#FF6D00",
}
RUN_STATUS_ICON = {"pass": "✅", "escalate": "⚠️", "running": "↻", "failed": "❌"}

# ── Helpers ───────────────────────────────────────────────────────────────────

def _avg(scores: dict) -> float | None:
    if not scores:
        return None
    return round(sum(scores.values()) / len(scores), 3)


def _flag_count(page: AgentPage) -> int:
    return sum(1 for f in page.dependency_flags if f.status == "open")


def _reload():
    st.rerun()


# ── Timeline chart ────────────────────────────────────────────────────────────

def _build_timeline_df(pages: list[AgentPage]) -> pd.DataFrame:
    rows = []
    for page in pages:
        for it in page.iterations:
            avg = _avg(it.scores)
            rows.append({
                "agent":     page.agent_name,
                "version":   page.image_version,
                "iter_num":  it.iter_num,
                "timestamp": it.timestamp[:19].replace("T", " "),
                "source":    it.source,
                "avg_score": avg if avg is not None else 0.0,
                "on_path":   it.on_path,
                "is_head":   it.iter_num == page.head_iter,
                "pending":   it.scores_pending,
                "notes":     (it.notes or "")[:80],
                "delta":     f"{it.delta_overall:+.1f}%" if it.delta_overall is not None else "—",
            })
        if not page.iterations:
            rows.append({
                "agent": page.agent_name, "version": page.image_version,
                "iter_num": 0, "timestamp": page.created_at[:19].replace("T", " "),
                "source": "base", "avg_score": 0.0, "on_path": True,
                "is_head": False, "pending": False,
                "notes": "no iterations yet", "delta": "—",
            })
    return pd.DataFrame(rows)


def _render_timeline(pages: list[AgentPage]):
    df = _build_timeline_df(pages)
    if df.empty:
        st.info("No iterations yet. Run the pipeline once to populate the timeline.")
        return

    circles = alt.Chart(df).mark_circle(size=90).encode(
        x=alt.X("timestamp:T", title="Date / Time", axis=alt.Axis(format="%b %d")),
        y=alt.Y("agent:N", title="", sort=None),
        color=alt.Color(
            "source:N",
            scale=alt.Scale(
                domain=list(SOURCE_COLOUR.keys()),
                range=list(SOURCE_COLOUR.values()),
            ),
            legend=alt.Legend(title="Source"),
        ),
        opacity=alt.condition(alt.datum["on_path"], alt.value(0.9), alt.value(0.22)),
        tooltip=["agent", "version", "iter_num", "source", "avg_score", "delta", "notes"],
    ).transform_filter(~alt.datum["is_head"] & ~alt.datum["pending"])

    heads = alt.Chart(df).mark_point(
        size=200, shape="triangle", filled=True, color="#ff4b4b"
    ).encode(
        x=alt.X("timestamp:T"),
        y=alt.Y("agent:N", sort=None),
        tooltip=["agent", "version", "iter_num", "source", "avg_score", "delta", "notes"],
    ).transform_filter(alt.datum["is_head"])

    pending_marks = alt.Chart(df).mark_circle(
        size=90, opacity=0.35, color="#ced4da"
    ).encode(
        x=alt.X("timestamp:T"),
        y=alt.Y("agent:N", sort=None),
        tooltip=["agent", "iter_num", "notes"],
    ).transform_filter(alt.datum["pending"])

    chart = (circles + heads + pending_marks).properties(
        height=max(300, len(pages) * 55)
    ).interactive()

    st.altair_chart(chart, width='stretch')
    st.caption(
        "▲ red = HEAD  |  ● coloured = iteration  |  faded = off-path  |  grey = scores pending  "
        "|  🟠 orange = inspector-driven"
    )


# ── Iteration detail ──────────────────────────────────────────────────────────

def _render_iterations(page: AgentPage):
    if not page.iterations:
        st.info("No iterations yet.")
        return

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
            "Path":   "" if it.on_path else "off-path",
            "Notes":  (it.notes or "")[:100],
        })
    st.dataframe(pd.DataFrame(rows), width='stretch', hide_index=True)

    st.markdown("---")
    col1, col2, col3 = st.columns(3)
    iter_options = [it.iter_num for it in page.iterations]
    with col1:
        chosen = st.selectbox(
            "Move HEAD to iteration", iter_options,
            index=iter_options.index(page.head_iter) if page.head_iter in iter_options else 0,
            key=f"head_sel_{page.agent_name}",
        )
        if st.button("Set HEAD", key=f"set_head_{page.agent_name}"):
            page_manager.move_head(page.agent_name, chosen)
            st.success(f"HEAD → iter {chosen}")
            _reload()
    with col2:
        if st.button("Pick best-scoring", key=f"best_{page.agent_name}"):
            page_manager.pick_best_head(page.agent_name)
            st.success("HEAD moved to best-scoring iteration")
            _reload()
    with col3:
        if st.button("Mark ready for promotion", key=f"ready_{page.agent_name}"):
            page_manager.mark_ready(page.agent_name)
            st.success("Status → ready")
            _reload()

    # Prompt viewer
    view_iter = st.selectbox(
        "View prompt snapshot", iter_options,
        key=f"pv_{page.agent_name}",
    )
    it_obj = next((it for it in page.iterations if it.iter_num == view_iter), None)
    if it_obj:
        with st.expander(f"Prompt — iter {view_iter} ({it_obj.source})", expanded=False):
            st.code(it_obj.prompt_snapshot or "(empty)", language="text")

    # ── Improvement sources ───────────────────────────────────────────────────
    st.markdown("---")
    st.markdown("#### Improvements")
    st.caption(
        "Two paths to improve this agent:  \n"
        "**Phoenix Inspector** — reads real error traces from Arize Phoenix and proposes a targeted fix.  \n"
        "**Developer injection** — use the *Inject change* tab to provide a rule directly."
    )

    used, total = page.auto_budget_used, page.auto_budget_total
    st.progress(used / total if total else 0, text=f"Phoenix Inspector budget: {used}/{total}")

    exhausted = used >= total
    preview_key = f"inspector_preview_{page.agent_name}"

    edit_key = f"inspector_edit_{page.agent_name}"

    ca, cb = st.columns(2)
    with ca:
        if st.button(
            "Run Phoenix Inspector",
            disabled=exhausted, key=f"auto_{page.agent_name}",
            help="Queries Arize Phoenix for real failure traces and returns a proposal for your review.",
        ):
            with st.spinner("Querying Phoenix traces…"):
                st.session_state[preview_key] = preview_inspection(page.agent_name)
                # Reset any previous developer edit so the new suggestion seeds fresh
                st.session_state.pop(edit_key, None)
        if exhausted:
            st.caption("Budget exhausted. Reset to allow more Phoenix Inspector cycles.")
    with cb:
        if st.button("Reset budget", key=f"reset_{page.agent_name}"):
            page_manager.reset_auto_budget(page.agent_name)
            st.session_state.pop(preview_key, None)
            st.session_state.pop(edit_key, None)
            st.success("Budget reset to 0/3")
            _reload()

    # ── Proposal preview ─────────────────────────────────────────────────────
    proposal = st.session_state.get(preview_key)
    if proposal:
        pat = proposal.get("_pattern", {})
        addition = proposal.get("suggested_addition", "")
        is_unavailable = not addition or proposal.get("agent") == "n/a"

        with st.container(border=True):
            st.markdown("##### Phoenix Inspector — Proposal Summary")

            if is_unavailable:
                st.warning(f"Phoenix Inspector unavailable: {proposal.get('rationale', '')}")
            else:
                c1, c2, c3 = st.columns(3)
                c1.metric("Failure pattern", pat.get("pattern_name", "—"))
                c2.metric("Affected spans", pat.get("affected_span_count", 0))
                c3.metric("Avg failing score", f"{pat.get('avg_failing_score', 0):.2f}")

                st.markdown(f"**Target agent:** `{proposal.get('agent', '—')}`")
                st.markdown(f"**Target metric:** `{proposal.get('target_metric', '—')}`  |  "
                            f"**Expected lift:** `+{proposal.get('expected_lift', 0):.0%}`")
                st.markdown("**Rationale:**")
                st.info(proposal.get("rationale", "—"))

                # ── Editable suggestion ───────────────────────────────────────
                st.markdown("**Suggested addition to prompt:**")
                st.caption(
                    "✏️ You can edit the suggestion below before applying. "
                    "Your changes override the AI-generated text."
                )

                # Seed with AI suggestion on first render; preserve edits on reruns
                if edit_key not in st.session_state:
                    st.session_state[edit_key] = addition

                edited_addition = st.text_area(
                    "Edit suggestion",
                    key=edit_key,
                    height=160,
                    label_visibility="collapsed",
                    placeholder="Paste or type the prompt addition you want to apply…",
                )

                # Show a subtle diff badge when the developer has modified the text
                developer_modified = edited_addition.strip() != addition.strip()
                if developer_modified and edited_addition.strip():
                    st.success("✎ Developer edit active — the edited text will be applied.")
                elif not edited_addition.strip():
                    st.warning("Suggestion is empty — edit before applying.")

                # Restore AI suggestion if developer wants to revert their edits
                if developer_modified:
                    if st.button(
                        "↩ Revert to AI suggestion",
                        key=f"revert_{page.agent_name}",
                    ):
                        st.session_state[edit_key] = addition
                        _reload()

            # ── Action row ────────────────────────────────────────────────────
            col_apply, col_dismiss = st.columns(2)
            with col_apply:
                apply_disabled = is_unavailable or exhausted or not edited_addition.strip()
                if st.button(
                    "Apply this improvement", type="primary",
                    key=f"apply_{page.agent_name}", disabled=apply_disabled,
                ):
                    # Build the final proposal — swap in whatever the developer wrote
                    final_proposal = {
                        **proposal,
                        "suggested_addition": edited_addition.strip(),
                    }
                    if developer_modified:
                        final_proposal["rationale"] = (
                            proposal.get("rationale", "") +
                            "\n\n[Developer-modified before apply]"
                        )
                    if apply_inspection(page.agent_name, final_proposal):
                        st.session_state.pop(preview_key, None)
                        st.session_state.pop(edit_key, None)
                        label = "developer-edited" if developer_modified else "AI-generated"
                        st.success(
                            f"Iteration queued ({label}) — scores fill on next pipeline run."
                        )
                        _reload()
                    else:
                        st.error("Budget exhausted — cannot apply.")
            with col_dismiss:
                if st.button("Dismiss", key=f"dismiss_{page.agent_name}"):
                    st.session_state.pop(preview_key, None)
                    st.session_state.pop(edit_key, None)
                    _reload()

    # Promote → creates ImageRecord in registry
    st.markdown("---")
    if page.status in ("ready", "stable", "manual", "auto_locked", "improving"):
        if st.button(
            f"Promote HEAD (iter {page.head_iter}) → Image Registry",
            type="primary", key=f"promote_{page.agent_name}",
        ):
            page_manager.promote(page.agent_name)
            st.success(f"Promoted → {page.image_version}  (recorded in Image Registry)")
            _reload()


# ── Image History (per agent) ─────────────────────────────────────────────────

def _render_image_history(page: AgentPage):
    history = registry.get_image_history(page.agent_name)
    if not history:
        st.info("No images tagged yet. Use 'Promote HEAD' in the Iterations tab.")
        return

    current = history[0]
    col_cur, col_rb = st.columns([2, 1])
    col_cur.markdown(f"**Current image:** `{current.version}`  tagged {current.tagged_at[:16].replace('T', ' ')}")
    col_cur.markdown(f"Avg score at tag: **{_avg(current.scores) or '—'}**")

    # ── Rollback control ──────────────────────────────────────────────────────
    previous = [r for r in history if r.image_id != current.image_id]
    if previous:
        with col_rb:
            st.markdown("**Rollback to a previous image**")
            rb_options = {
                f"{r.version}  —  {r.tagged_at[:10]}  (avg {f'{_avg(r.scores):.3f}' if r.scores else '—'})": r.image_id
                for r in previous
            }
            rb_label = st.selectbox(
                "Select image", list(rb_options.keys()),
                key=f"rb_sel_{page.agent_name}", label_visibility="collapsed",
            )
            if st.button(
                "Rollback", key=f"rb_btn_{page.agent_name}", type="primary",
                help="Creates a new iteration with the selected image's prompt. Nothing is deleted.",
            ):
                page_manager.rollback_to_image(rb_options[rb_label])
                st.success(f"Rolled back — new iteration created, scores pending next pipeline run.")
                _reload()
    else:
        col_rb.caption("Only one image version — nothing to roll back to.")

    rows = []
    for rec in history:
        rows.append({
            "Version":      rec.version,
            "Tagged":       rec.tagged_at[:16].replace("T", " "),
            "Iter #":       rec.iter_num,
            "Avg Score":    f"{_avg(rec.scores):.3f}" if rec.scores else "—",
            "Improvements": len(rec.improvements),
            "Description":  rec.description[:120],
        })
    st.dataframe(pd.DataFrame(rows), width='stretch', hide_index=True)

    # Expandable detail per image
    for rec in history:
        with st.expander(f"{rec.version}  —  {rec.tagged_at[:10]}"):
            st.markdown(f"**Image ID:** `{rec.image_id}`")
            if rec.scores:
                st.markdown("**Scores at promotion:**")
                for m, v in rec.scores.items():
                    st.write(f"  {m}: `{v:.3f}`")
            if rec.improvements:
                st.markdown("**Improvement notes:**")
                for imp in rec.improvements:
                    st.markdown(f"- {imp}")
            with st.expander("Prompt snapshot", expanded=False):
                st.code(rec.prompt_snapshot or "(empty)", language="text")
            if rec.image_id != (history[0].image_id if history else ""):
                if st.button(
                    f"Rollback to {rec.version}",
                    key=f"rb_hist_{rec.image_id}",
                    help=f"Restore this agent's prompt to image {rec.version} (id={rec.image_id[:8]}…)",
                ):
                    page_manager.rollback_to_image(rec.image_id)
                    st.success(f"Rolled back to {rec.version} — new iteration created, scores pending.")
                    _reload()


# ── Inject panel ──────────────────────────────────────────────────────────────

def _render_inject(page: AgentPage):
    st.markdown("### Developer injection")
    st.caption(
        "Provide a rule or prompt change directly — no Phoenix data required. "
        "Injections are unlimited and do not consume the Phoenix Inspector budget. "
        "'Immediate' creates a new iteration now (scores pending next run). "
        "'Next iteration' merges into the next Phoenix Inspector cycle."
    )
    with st.form(f"inj_{page.agent_name}"):
        change_type = st.selectbox(
            "Change type",
            ["prompt_rule", "threshold_change", "routing_change"],
            format_func=lambda x: x.replace("_", " ").title(),
        )
        instruction = st.text_area(
            "Instruction", height=120,
            placeholder="e.g. Every claim must cite a source_id. Do not infer beyond the evidence.",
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
                page.agent_name, instruction.strip(), change_type, apply_mode, author.strip()
            )
            st.success("Injection queued")
            _reload()

    pending = page_manager.get_pending_injections(page.agent_name)
    if pending:
        st.markdown("#### Pending injections")
        for req in pending:
            with st.container(border=True):
                st.markdown(
                    f"**{req.change_type.replace('_',' ').title()}** — "
                    f"*{req.apply_mode.replace('_',' ')}* — "
                    f"{req.created_at[:16].replace('T',' ')}"
                    + (f" · {req.author}" if req.author else "")
                )
                st.code(req.instruction, language="text")


# ── Dependency flags ──────────────────────────────────────────────────────────

def _render_flags(page: AgentPage):
    open_flags = [f for f in page.dependency_flags if f.status == "open"]
    closed_flags = [f for f in page.dependency_flags if f.status != "open"]

    if not page.dependency_flags:
        st.success("No dependency flags.")
        return

    if open_flags:
        st.markdown(f"### {len(open_flags)} open flag(s)")
        for flag in open_flags:
            with st.container(border=True):
                st.markdown(
                    f"**{flag.upstream_agent}** → `{flag.upstream_version}` "
                    f"on {flag.detected_at[:10]}"
                )
                c1, c2 = st.columns(2)
                with c1:
                    st.markdown("**Pre scores**")
                    for m, v in flag.pre_scores.items():
                        st.write(f"  {m}: `{v:.3f}`")
                with c2:
                    st.markdown("**Post scores**")
                    for m, v in flag.post_scores.items():
                        delta = v - flag.pre_scores.get(m, v)
                        colour = "green" if delta >= 0 else "red"
                        st.markdown(f"  {m}: `{v:.3f}` :{colour}[({delta:+.3f})]")

                resolution = st.selectbox(
                    "Resolve as",
                    ["dismissed", "auto_improving", "resolving_manual", "resolved"],
                    format_func=lambda x: {
                        "dismissed": "Dismiss",
                        "auto_improving": "Run auto-improve",
                        "resolving_manual": "Fix manually",
                        "resolved": "Mark resolved",
                    }.get(x, x),
                    key=f"res_{flag.flag_id}",
                )
                notes = st.text_input("Notes", key=f"fnotes_{flag.flag_id}")
                if st.button("Confirm", key=f"resolve_{flag.flag_id}"):
                    page_manager.resolve_flag(page.agent_name, flag.flag_id, resolution, notes)
                    if resolution == "auto_improving":
                        run_auto_improve(page.agent_name)
                        st.success("Phoenix Inspector queued.")
                    else:
                        st.success(f"Resolved as '{resolution}'")
                    _reload()

    if closed_flags:
        with st.expander(f"{len(closed_flags)} resolved / dismissed"):
            for flag in closed_flags:
                st.markdown(
                    f"- **{flag.upstream_agent}** → `{flag.status}` on {flag.detected_at[:10]}"
                    + (f": {flag.resolution_notes}" if flag.resolution_notes else "")
                )


# ── Top-level view: Image Registry ───────────────────────────────────────────

def _view_image_registry():
    st.markdown("## Image Registry")
    st.caption(
        "Every time a page is promoted, an immutable ImageRecord is created here. "
        "This is the canonical history of all Agent Image versions."
    )

    all_images = registry.get_all_images()
    if not all_images:
        st.info("No images tagged yet. Promote an agent page to create the first entry.")
        return

    # Filter
    agents = sorted({r.agent_name for r in all_images})
    selected_agents = st.multiselect(
        "Filter by agent", agents, default=agents, key="reg_filter"
    )
    filtered = [r for r in all_images if r.agent_name in selected_agents]

    # Summary table
    rows = []
    for rec in filtered:
        rows.append({
            "Agent":        rec.agent_name,
            "Version":      rec.version,
            "Tagged":       rec.tagged_at[:16].replace("T", " "),
            "Iter #":       rec.iter_num,
            "Avg Score":    f"{_avg(rec.scores):.3f}" if rec.scores else "—",
            "Improvements": len(rec.improvements),
            "Description":  rec.description[:100],
            "Image ID":     rec.image_id[:8] + "…",
        })
    st.dataframe(pd.DataFrame(rows), width='stretch', hide_index=True)

    # Score trend chart per agent
    if len(filtered) > 1:
        st.markdown("### Score trend across promotions")
        chart_rows = []
        for rec in filtered:
            avg = _avg(rec.scores)
            if avg is not None:
                chart_rows.append({
                    "agent":   rec.agent_name,
                    "version": rec.version,
                    "tagged":  rec.tagged_at[:19].replace("T", " "),
                    "avg_score": avg,
                })
        if chart_rows:
            chart_df = pd.DataFrame(chart_rows)
            chart = alt.Chart(chart_df).mark_line(point=True).encode(
                x=alt.X("tagged:T", title="Tagged at"),
                y=alt.Y("avg_score:Q", title="Avg score", scale=alt.Scale(domain=[0, 1])),
                color=alt.Color("agent:N"),
                tooltip=["agent", "version", "avg_score", "tagged"],
            ).properties(height=280).interactive()
            st.altair_chart(chart, width='stretch')

    # ── Quick rollback by Image ID ────────────────────────────────────────────
    st.markdown("### Rollback")
    rb_col1, rb_col2 = st.columns([3, 1])
    with rb_col1:
        rb_image_id = st.text_input(
            "Image ID", placeholder="Paste full image_id here…",
            key="reg_rb_id", label_visibility="collapsed",
        )
    with rb_col2:
        if st.button("Rollback to this image", key="reg_rb_btn", disabled=not rb_image_id.strip()):
            try:
                page = page_manager.rollback_to_image(rb_image_id.strip())
                st.success(
                    f"Rolled back {page.agent_name} — new iteration created, "
                    "scores pending next pipeline run."
                )
                _reload()
            except ValueError as exc:
                st.error(str(exc))

    # Expandable detail per record
    st.markdown("### Detail")
    for rec in filtered:
        with st.expander(f"{rec.agent_name}  `{rec.version}`  —  {rec.tagged_at[:10]}"):
            st.markdown(f"**Image ID:** `{rec.image_id}`")
            c1, c2 = st.columns(2)
            with c1:
                st.markdown(f"**Iter promoted:** {rec.iter_num}")
                if rec.scores:
                    for m, v in rec.scores.items():
                        st.write(f"  {m}: `{v:.3f}`")
            with c2:
                st.markdown(f"**Description:** {rec.description}")
                if rec.improvements:
                    st.markdown("**Improvements included:**")
                    for imp in rec.improvements:
                        st.markdown(f"- {imp[:150]}")
            with st.expander("Prompt snapshot", expanded=False):
                st.code(rec.prompt_snapshot or "(empty)", language="text")
            if st.button(
                f"Rollback {rec.agent_name} to {rec.version}",
                key=f"rb_reg_{rec.image_id}",
                help=f"Restore {rec.agent_name} to image {rec.version} (id={rec.image_id[:8]}…)",
            ):
                page_manager.rollback_to_image(rec.image_id)
                st.success(
                    f"Rolled back {rec.agent_name} to {rec.version} — "
                    "new iteration created, scores pending next pipeline run."
                )
                _reload()


# ── Top-level view: Run History ───────────────────────────────────────────────

def _view_run_history():
    st.markdown("## Run History")
    st.caption(
        "Every pipeline execution is recorded here with its scores and "
        "the Agent Image version that was active for each agent."
    )

    runs = registry.get_run_history(limit=50)
    if not runs:
        st.info("No pipeline runs recorded yet.")
        return

    # Summary table
    rows = []
    for run in runs:
        icon = RUN_STATUS_ICON.get(run.status, "?")
        rows.append({
            "Run ID":    run.run_id,
            "Time":      run.timestamp[:16].replace("T", " "),
            "Mode":      run.mode,
            "Product":   run.product_name,
            "Status":    f"{icon} {run.status}",
            "Stages":    len(run.stage_scores),
            "Trace ID":  run.trace_id[:12] + "…" if run.trace_id else "—",
        })
    st.dataframe(pd.DataFrame(rows), width='stretch', hide_index=True)

    # Score sparkline chart across runs
    st.markdown("### Stage scores across runs")
    spark_rows = []
    for run in runs:
        for stage, scores in run.stage_scores.items():
            avg = _avg(scores)
            if avg is not None:
                spark_rows.append({
                    "run":   run.timestamp[:16].replace("T", " "),
                    "stage": stage,
                    "score": avg,
                    "product": run.product_name,
                    "status": run.status,
                })
    if spark_rows:
        spark_df = pd.DataFrame(spark_rows)
        stages = sorted(spark_df["stage"].unique())
        selected_stages = st.multiselect(
            "Filter stages", stages, default=stages[:4], key="stage_filter"
        )
        filtered_spark = spark_df[spark_df["stage"].isin(selected_stages)]
        chart = alt.Chart(filtered_spark).mark_line(point=True).encode(
            x=alt.X("run:T", title="Run time"),
            y=alt.Y("score:Q", title="Avg score", scale=alt.Scale(domain=[0, 1])),
            color=alt.Color("stage:N"),
            tooltip=["stage", "score", "run", "product", "status"],
        ).properties(height=280).interactive()
        st.altair_chart(chart, width='stretch')

    # Expandable run detail
    st.markdown("### Run detail")
    for run in runs[:10]:
        icon = RUN_STATUS_ICON.get(run.status, "?")
        with st.expander(
            f"{icon} {run.timestamp[:16].replace('T',' ')}  ·  {run.product_name}  "
            f"·  {run.mode}  ·  {run.run_id[:12]}…"
        ):
            st.markdown(f"**Trace ID:** `{run.trace_id}`")

            c1, c2 = st.columns(2)
            with c1:
                st.markdown("**Stage scores:**")
                for stage, scores in run.stage_scores.items():
                    avg = _avg(scores)
                    vals = "  ".join(f"{k}={v:.2f}" for k, v in scores.items())
                    st.markdown(f"- `{stage}`: avg={avg:.3f}  ({vals})" if avg else f"- `{stage}`: —")
            with c2:
                st.markdown("**Active image versions:**")
                for agent, ver in run.active_image_versions.items():
                    st.write(f"  {agent}: `{ver}`")


# ── Sidebar ───────────────────────────────────────────────────────────────────

def _render_sidebar(pages: list[AgentPage]) -> None:
    st.sidebar.title("Agent Pages")
    st.sidebar.markdown("---")

    n_improving = sum(1 for p in pages if p.status == "improving")
    n_locked    = sum(1 for p in pages if p.status == "auto_locked")
    n_ready     = sum(1 for p in pages if p.status == "ready")
    n_flags     = sum(_flag_count(p) for p in pages)

    cols = st.sidebar.columns(2)
    cols[0].metric("Improving",   n_improving)
    cols[1].metric("Auto-locked", n_locked)
    cols[0].metric("Ready",       n_ready)
    cols[1].metric("Open flags",  n_flags)

    st.sidebar.markdown("---")
    st.sidebar.markdown("**Phoenix Inspector**")
    st.sidebar.caption("Reads real traces from Arize Phoenix and proposes fixes.")
    if st.sidebar.button("Run Phoenix Inspector on all agents"):
        ran = 0
        for page in pages:
            if page.auto_budget_used < page.auto_budget_total and page.status != "promoted":
                if run_auto_improve(page.agent_name):
                    ran += 1
        st.sidebar.success(f"Queued {ran} iteration(s)")
        _reload()

    st.sidebar.markdown("---")
    st.sidebar.caption("Scores fill on next pipeline run.")
    st.sidebar.caption("DB: `app/agent_pages/data/pages.db`")

    # ── Reset section ─────────────────────────────────────────────────────────
    st.sidebar.markdown("---")
    st.sidebar.markdown("**⚠️ Danger Zone**")
    st.sidebar.caption(
        "Wipes the local agent-pages DB (all iterations, images, runs) "
        "and deletes all Phoenix traces for this project."
    )

    # Two-step confirmation: checkbox must be ticked before the button is active
    confirm = st.sidebar.checkbox(
        "I understand this cannot be undone",
        key="reset_confirm_checkbox",
    )
    if st.sidebar.button(
        "🗑 Reset entire pipeline",
        disabled=not confirm,
        type="primary",
        key="reset_pipeline_btn",
    ):
        with st.sidebar:
            with st.spinner("Resetting…"):
                result = reset_pipeline()
        # Clear Streamlit session state so stale UI elements are gone
        for key in list(st.session_state.keys()):
            del st.session_state[key]
        if result.success:
            rows = ", ".join(
                f"{t}: {n}" for t, n in result.db_rows_deleted.items()
            )
            st.sidebar.success(
                f"✓ DB cleared ({rows}).\n\n"
                f"✓ {result.phoenix_message}"
            )
        else:
            if result.db_cleared:
                rows = ", ".join(
                    f"{t}: {n}" for t, n in result.db_rows_deleted.items()
                )
                st.sidebar.success(f"✓ DB cleared ({rows})")
            if result.phoenix_cleared:
                st.sidebar.success(f"✓ {result.phoenix_message}")
            for err in result.errors:
                st.sidebar.error(f"✗ {err}")
        _reload()


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    pages = page_manager.get_all_pages()
    _render_sidebar(pages)

    # Top-level navigation tabs
    tab_pages, tab_registry, tab_runs = st.tabs(
        ["Pages & Playground", "Image Registry", "Run History"]
    )

    # ── Pages & Playground ────────────────────────────────────────────────────
    with tab_pages:
        from app.agent_pages.dashboard.playground import render_playground
        render_playground(pages)

    # ── Image Registry ────────────────────────────────────────────────────────
    with tab_registry:
        _view_image_registry()

    # ── Run History ───────────────────────────────────────────────────────────
    with tab_runs:
        _view_run_history()


if __name__ == "__main__":
    main()
