"""
PageManager — core service for the Agent Page system.

Responsibilities:
  - Create and persist AgentPage records (one per agent).
  - Record eval scores from pipeline runs onto the correct iteration.
  - Manage HEAD pointer: move to any iteration, pick best, off-path marking.
  - Queue and apply developer injections.
  - Track the auto-improve budget (3 slots, manual runs are unlimited).
  - Raise DependencyFlags when an upstream promotion causes a downstream regression.

Usage:
    from app.agent_pages import page_manager
    page_manager.record_eval("SynthesisAgent", {"groundedness": 0.85, ...})
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from .models import AgentPage, DependencyFlag, InjectionRequest, Iteration
from . import store
from .dependency_tracker import (
    BLACKBOARD_CONTRACTS,
    AGENT_STAGE_MAP,
    get_agent_base_prompts,
    get_downstream_agents,
    detect_regression,
)


class PageManager:

    # ── Page lifecycle ────────────────────────────────────────────────────────

    def get_or_create_page(self, agent_name: str) -> AgentPage:
        page = store.load_page(agent_name)
        if page is not None:
            return page

        contract = BLACKBOARD_CONTRACTS.get(agent_name, {})
        page = AgentPage(
            page_id=str(uuid.uuid4()),
            agent_name=agent_name,
            stage=AGENT_STAGE_MAP.get(agent_name, ""),
            blackboard_reads=contract.get("reads", []),
            blackboard_writes=contract.get("writes", []),
        )
        store.save_page(page)
        return page

    def get_all_pages(self) -> list[AgentPage]:
        return store.load_all_pages()

    def get_page(self, agent_name: str) -> Optional[AgentPage]:
        return store.load_page(agent_name)

    # ── Eval recording (called by GenericEvaluatorAgent) ─────────────────────

    def record_eval(self, agent_name: str, scores: dict[str, float]) -> None:
        """
        Called after each pipeline evaluation.

        - If a pending iteration exists (scores_pending=True), fills in its scores.
        - If no iterations exist yet, creates the base (iter-1) record.
        - Ignored if scores are empty or the agent has no page entry.
        """
        if not scores:
            return

        page = self.get_or_create_page(agent_name)

        # Fill pending iteration scores first
        pending = next(
            (it for it in reversed(page.iterations) if it.scores_pending), None
        )
        if pending:
            pending.scores = scores
            pending.scores_pending = False
            pending.delta_overall = self._delta(page, pending)
            page.updated_at = datetime.now().isoformat()
            store.save_page(page)
            return

        # First ever run for this agent — create base iteration
        if not page.iterations:
            base_prompt = get_agent_base_prompts().get(agent_name, "")
            self._append_iteration(
                page, source="base", prompt=base_prompt, scores=scores
            )
            store.save_page(page)

    # ── HEAD management ───────────────────────────────────────────────────────

    def move_head(self, agent_name: str, iter_num: int) -> AgentPage:
        page = store.load_page(agent_name)
        if page is None:
            raise ValueError(f"No page for {agent_name}")
        if not any(it.iter_num == iter_num for it in page.iterations):
            raise ValueError(f"Iteration {iter_num} not found on {agent_name}")

        old_head = page.head_iter
        page.head_iter = iter_num

        # Mark iterations between new HEAD and old HEAD as off-path
        for it in page.iterations:
            if it.iter_num <= iter_num:
                it.on_path = True
            elif it.iter_num <= old_head:
                it.on_path = False

        page.updated_at = datetime.now().isoformat()
        store.save_page(page)
        return page

    def pick_best_head(self, agent_name: str) -> AgentPage:
        """Move HEAD to the highest average-scoring iteration."""
        page = store.load_page(agent_name)
        if page is None:
            raise ValueError(f"No page for {agent_name}")

        scored = [it for it in page.iterations if it.scores and not it.scores_pending]
        if not scored:
            return page

        best = max(scored, key=lambda it: sum(it.scores.values()) / len(it.scores))
        return self.move_head(agent_name, best.iter_num)

    # ── Developer injection ───────────────────────────────────────────────────

    def queue_injection(
        self,
        agent_name: str,
        instruction: str,
        change_type: str,
        apply_mode: str,
        author: str = "",
    ) -> InjectionRequest:
        page = self.get_or_create_page(agent_name)
        req = InjectionRequest(
            injection_id=str(uuid.uuid4()),
            instruction=instruction,
            change_type=change_type,  # type: ignore[arg-type]
            apply_mode=apply_mode,    # type: ignore[arg-type]
            author=author,
        )
        page.injection_queue.append(req)
        page.status = "manual"
        page.updated_at = datetime.now().isoformat()
        store.save_page(page)

        if apply_mode == "immediate":
            self._apply_injection(page, req)

        return req

    def _apply_injection(self, page: AgentPage, req: InjectionRequest) -> None:
        head_iter = next(
            (it for it in page.iterations if it.iter_num == page.head_iter), None
        )
        base = (
            head_iter.prompt_snapshot
            if head_iter and head_iter.prompt_snapshot
            else get_agent_base_prompts().get(page.agent_name, "")
        )
        new_prompt = base + f"\n\n[DEVELOPER RULE]: {req.instruction}"
        self._append_iteration(
            page,
            source="developer",
            prompt=new_prompt,
            notes=f"Developer injection: {req.instruction[:120]}",
            scores_pending=True,
        )
        req.applied_at_iter = page.head_iter
        store.save_page(page)

    def get_pending_injections(self, agent_name: str) -> list[InjectionRequest]:
        """Return queued injections that have not yet been applied."""
        page = store.load_page(agent_name)
        if page is None:
            return []
        return [r for r in page.injection_queue if r.applied_at_iter is None]

    def mark_injections_applied(self, agent_name: str, iter_num: int) -> None:
        page = store.load_page(agent_name)
        if page is None:
            return
        for req in page.injection_queue:
            if req.applied_at_iter is None:
                req.applied_at_iter = iter_num
        store.save_page(page)

    # ── Auto-improve budget ───────────────────────────────────────────────────

    def consume_auto_budget(self, agent_name: str) -> bool:
        """Consume one auto-improve slot. Returns False if budget exhausted."""
        page = self.get_or_create_page(agent_name)
        if page.auto_budget_used >= page.auto_budget_total:
            return False
        page.auto_budget_used += 1
        page.status = (
            "improving"
            if page.auto_budget_used < page.auto_budget_total
            else "auto_locked"
        )
        page.updated_at = datetime.now().isoformat()
        store.save_page(page)
        return True

    def reset_auto_budget(self, agent_name: str) -> AgentPage:
        page = store.load_page(agent_name)
        if page is None:
            raise ValueError(f"No page for {agent_name}")
        page.auto_budget_used = 0
        if page.status == "auto_locked":
            page.status = "stable"
        page.updated_at = datetime.now().isoformat()
        store.save_page(page)
        return page

    def add_auto_iteration(
        self, agent_name: str, prompt_snapshot: str, notes: str = ""
    ) -> AgentPage:
        page = self.get_or_create_page(agent_name)
        self._append_iteration(
            page,
            source="auto",
            prompt=prompt_snapshot,
            notes=notes,
            scores_pending=True,
        )
        store.save_page(page)
        return page

    # ── Readiness & promotion ─────────────────────────────────────────────────

    def mark_ready(self, agent_name: str) -> AgentPage:
        page = store.load_page(agent_name)
        if page is None:
            raise ValueError(f"No page for {agent_name}")
        page.status = "ready"
        page.updated_at = datetime.now().isoformat()
        store.save_page(page)
        return page

    def add_inspector_iteration(
        self, agent_name: str, suggested_addition: str, rationale: str
    ) -> None:
        """
        Create an iteration driven by PhoenixInspector's proposal.
        Does NOT consume the auto-improve budget — inspector is a separate signal.
        """
        if not suggested_addition:
            return
        page = self.get_or_create_page(agent_name)
        head_iter = next(
            (it for it in page.iterations if it.iter_num == page.head_iter), None
        )
        current_prompt = (
            head_iter.prompt_snapshot
            if head_iter and head_iter.prompt_snapshot
            else get_agent_base_prompts().get(agent_name, "")
        )
        new_prompt = (
            current_prompt
            + f"\n\n[PHOENIX INSPECTOR]: {suggested_addition}"
        )
        notes = f"Inspector proposal: {rationale[:200]}"
        self._append_iteration(
            page, source="inspector", prompt=new_prompt,
            notes=notes, scores_pending=True,
        )
        store.save_page(page)
        print(f"  [PageManager] inspector iteration queued for {agent_name}")

    def rollback_to_image(self, image_id: str) -> AgentPage:
        """
        Restore an agent's prompt to a previously promoted Image.

        Creates a new iteration (source='developer') with the image's prompt
        snapshot so the full history is preserved — nothing is deleted.
        Bumps image_version with a '-rb' suffix to mark the rollback.
        """
        record = store.load_image_by_id(image_id)
        if record is None:
            raise ValueError(f"No image found for image_id={image_id!r}")

        page = self.get_or_create_page(record.agent_name)

        # Bump version, flag as rollback
        parts = page.image_version.lstrip("v").split(".")
        major = parts[0]
        minor = int(parts[1]) if len(parts) > 1 else 0
        new_version = f"v{major}.{minor + 1}"
        page.image_version = new_version
        page.status = "stable"

        self._append_iteration(
            page,
            source="developer",
            prompt=record.prompt_snapshot,
            notes=(
                f"Rollback to image {record.version} "
                f"(id={record.image_id[:8]}…, "
                f"scored {round(sum(record.scores.values()) / len(record.scores), 3) if record.scores else '—'})"
            ),
            scores_pending=True,
        )
        page.updated_at = datetime.now().isoformat()
        store.save_page(page)
        print(
            f"  [PageManager] rolled back {record.agent_name} → {record.version} "
            f"(image_id={image_id[:8]}…) as {new_version}"
        )
        return page

    def promote(self, agent_name: str) -> AgentPage:
        """
        Promote the current HEAD iteration.

        Bumps image_version, writes an ImageRecord to the registry, marks
        status='promoted', and checks downstream agents for regressions.
        """
        from . import registry as reg

        page = store.load_page(agent_name)
        if page is None:
            raise ValueError(f"No page for {agent_name}")

        head = next(
            (it for it in page.iterations if it.iter_num == page.head_iter), None
        )
        head_scores = head.scores if head else {}
        head_prompt = head.prompt_snapshot if head else ""

        # Collect improvement notes from all on-path iterations since last promotion
        improvements = [
            it.notes for it in page.iterations
            if it.on_path and it.notes and it.source != "base"
        ]

        # Bump version minor number
        parts = page.image_version.lstrip("v").split(".")
        major = parts[0]
        minor = int(parts[1]) if len(parts) > 1 else 0
        new_version = f"v{major}.{minor + 1}"
        page.image_version = new_version
        page.status = "promoted"
        page.updated_at = datetime.now().isoformat()

        # Discard all intermediate iterations — the full history is preserved
        # in the ImageRecord (prompt_snapshot + scores + improvement notes).
        # Keep only the promoted HEAD, renumbered to iter 1, as the clean
        # starting point for the next improvement cycle.
        if head:
            head.iter_num = 1
            head.source = "base"
            head.on_path = True
            head.notes = f"Promoted from {new_version}"
        page.iterations = [head] if head else []
        page.head_iter = 1
        page.injection_queue = []

        store.save_page(page)

        # Write immutable record to image registry
        reg.tag_image(
            agent_name=agent_name,
            version=new_version,
            iter_num=1,
            prompt_snapshot=head_prompt,
            scores=head_scores,
            improvements=improvements,
        )

        print(f"  [PageManager] promoted {agent_name} → {new_version} (iterations reset to base)")

        # Flag downstream agents if this promotion may cause regressions
        for downstream in get_downstream_agents(agent_name):
            downstream_page = store.load_page(downstream)
            if downstream_page and downstream_page.iterations:
                last = next(
                    (it for it in reversed(downstream_page.iterations) if it.scores),
                    None,
                )
                if last:
                    self.check_and_flag_dependency(
                        downstream,
                        upstream_agent=agent_name,
                        upstream_version=new_version,
                        pre_scores=last.scores,
                        post_scores=last.scores,
                    )

        return page

    # ── Dependency flags ──────────────────────────────────────────────────────

    def check_and_flag_dependency(
        self,
        agent_name: str,
        upstream_agent: str,
        upstream_version: str,
        pre_scores: dict[str, float],
        post_scores: dict[str, float],
    ) -> Optional[DependencyFlag]:
        """Raise a DependencyFlag only if actual regression detected."""
        if not detect_regression(pre_scores, post_scores):
            return None

        page = self.get_or_create_page(agent_name)
        flag = DependencyFlag(
            flag_id=str(uuid.uuid4()),
            agent_name=agent_name,
            upstream_agent=upstream_agent,
            upstream_version=upstream_version,
            pre_scores=pre_scores,
            post_scores=post_scores,
        )
        page.dependency_flags.append(flag)
        page.updated_at = datetime.now().isoformat()
        store.save_page(page)
        print(
            f"  [PageManager] ⚠ dependency flag on {agent_name}: "
            f"{upstream_agent} promoted to {upstream_version}"
        )
        return flag

    def resolve_flag(
        self,
        agent_name: str,
        flag_id: str,
        resolution: str,
        notes: str = "",
    ) -> AgentPage:
        page = store.load_page(agent_name)
        if page is None:
            raise ValueError(f"No page for {agent_name}")
        for flag in page.dependency_flags:
            if flag.flag_id == flag_id:
                flag.status = resolution  # type: ignore[assignment]
                flag.resolution_notes = notes
        page.updated_at = datetime.now().isoformat()
        store.save_page(page)
        return page

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _append_iteration(
        self,
        page: AgentPage,
        source: str,
        prompt: str,
        scores: Optional[dict] = None,
        notes: str = "",
        scores_pending: bool = False,
    ) -> Iteration:
        next_num = max((it.iter_num for it in page.iterations), default=0) + 1
        it = Iteration(
            iter_num=next_num,
            source=source,  # type: ignore[arg-type]
            prompt_snapshot=prompt,
            scores=scores or {},
            notes=notes,
            scores_pending=scores_pending,
        )
        if scores and not scores_pending:
            it.delta_overall = self._delta(page, it)
        page.iterations.append(it)
        page.head_iter = next_num
        page.updated_at = datetime.now().isoformat()
        return it

    def _delta(self, page: AgentPage, new_iter: Iteration) -> Optional[float]:
        if not new_iter.scores:
            return None
        prev = next(
            (
                it for it in reversed(page.iterations)
                if it.iter_num != new_iter.iter_num and it.scores and not it.scores_pending
            ),
            None,
        )
        if not prev or not prev.scores:
            return None
        prev_avg = sum(prev.scores.values()) / len(prev.scores)
        new_avg = sum(new_iter.scores.values()) / len(new_iter.scores)
        return round((new_avg - prev_avg) * 100, 1)


# Module-level singleton used across the codebase
page_manager = PageManager()
