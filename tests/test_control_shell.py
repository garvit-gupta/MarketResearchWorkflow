"""Tests for ControlShellAgent routing logic."""

import pytest
from app.schemas.blackboard import new_blackboard
from app.agents.control_shell import ControlShellAgent


@pytest.fixture
def bb():
    return new_blackboard({"product_name": "TestProduct", "brief": "test"})


@pytest.fixture
def shell():
    return ControlShellAgent()


def test_dispatch_increments_iteration_count(shell, bb):
    shell.dispatch("planning", bb)
    assert bb["iteration_counts"]["planning"] == 1
    shell.dispatch("planning", bb)
    assert bb["iteration_counts"]["planning"] == 2


def test_dispatch_sets_current_stage(shell, bb):
    shell.dispatch("synthesis", bb)
    assert bb["current_stage"] == "synthesis"


def test_dispatch_sets_worker_directive(shell, bb):
    shell.dispatch("extraction", bb)
    assert "agent" in bb["worker_directive"]
    assert bb["worker_directive"]["agent"] == "extraction"


def test_decide_advance_on_pass(shell, bb):
    bb["eval_results"]["synthesis"] = {"status": "pass", "feedback": ""}
    bb["iteration_counts"]["synthesis"] = 1
    decision = shell.decide_after_stage("synthesis", bb)
    assert decision == "advance"
    assert bb["status"] == "running"


def test_decide_retry_on_fail_within_max(shell, bb):
    bb["eval_results"]["synthesis"] = {"status": "retry", "feedback": "too low"}
    bb["iteration_counts"]["synthesis"] = 1
    decision = shell.decide_after_stage("synthesis", bb)
    assert decision == "retry"
    assert bb["status"] == "retry"


def test_decide_escalate_on_max_iterations(shell, bb):
    bb["eval_results"]["synthesis"] = {"status": "retry", "feedback": "still failing"}
    bb["iteration_counts"]["synthesis"] = bb["max_iterations"]
    decision = shell.decide_after_stage("synthesis", bb)
    assert decision == "escalate"
    assert bb["status"] == "escalate"
