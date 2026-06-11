"""Tests for blackboard schema and factory."""

import pytest
from app.schemas.blackboard import (
    new_blackboard,
    DEFAULT_EVAL_CRITERIA,
    DEFAULT_EVAL_RUBRICS,
    Blackboard,
)


def test_new_blackboard_has_required_keys():
    bb = new_blackboard({"product_name": "TestProduct", "brief": "test brief"})
    required = [
        "task_type", "task_input", "product_profile", "decision_questions",
        "eval_criteria", "eval_rubrics", "eval_results", "quality_flags", "status",
        "iteration_counts", "max_iterations", "run_id", "trace_id",
        "improvement_log",
    ]
    for key in required:
        assert key in bb, f"Missing key: {key}"


def test_new_blackboard_default_status():
    bb = new_blackboard({})
    assert bb["status"] == "running"


def test_new_blackboard_has_eval_criteria():
    bb = new_blackboard({})
    assert "extraction" in bb["eval_criteria"]
    assert "citation_completeness" in bb["eval_criteria"]["extraction"]


def test_new_blackboard_custom_run_id():
    bb = new_blackboard({}, run_id="custom-run-001")
    assert bb["run_id"] == "custom-run-001"


def test_blackboard_model_validates():
    bb = Blackboard(
        task_input={"brief": "hello"},
        status="running",
    )
    assert bb.status == "running"
    assert bb.max_iterations == 3


def test_default_eval_criteria_thresholds():
    assert DEFAULT_EVAL_CRITERIA["extraction"]["citation_completeness"] == 0.90
    assert DEFAULT_EVAL_CRITERIA["synthesis"]["groundedness"] == 0.80
    assert DEFAULT_EVAL_CRITERIA["planning"]["workstream_coverage"] == 0.85


def test_new_blackboard_has_eval_rubrics():
    bb = new_blackboard({})
    assert "synthesis" in bb["eval_rubrics"]
    assert "completeness" in bb["eval_rubrics"]["synthesis"]
    assert isinstance(bb["eval_rubrics"]["synthesis"]["completeness"], str)
    assert bb["eval_rubrics"]["synthesis"]["completeness"]


def test_default_eval_rubrics_cover_all_criteria_metrics():
    # Every metric with a threshold should have a rubric definition for the same stage.
    for stage, metrics in DEFAULT_EVAL_CRITERIA.items():
        for metric in metrics:
            assert metric in DEFAULT_EVAL_RUBRICS.get(stage, {}), (
                f"Missing rubric for {stage}.{metric}"
            )
