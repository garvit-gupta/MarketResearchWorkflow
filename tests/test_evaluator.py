"""Tests for GenericEvaluatorAgent."""

import pytest
from app.schemas.blackboard import new_blackboard
from app.agents.evaluator import GenericEvaluatorAgent


@pytest.fixture
def blackboard():
    return new_blackboard(
        {
            "product_name": "TestProduct",
            "brief": "Test brief for evaluation tests.",
            "geography": "US",
            "buyer": "developers",
        }
    )


@pytest.fixture
def evaluator():
    return GenericEvaluatorAgent()


def test_evaluate_returns_required_keys(evaluator, blackboard):
    stage_output = {"executive_summary": "Test output", "recommendation": "Go"}
    result = evaluator.evaluate("synthesis", stage_output, blackboard)
    assert "scores" in result
    assert "status" in result
    assert "feedback" in result


def test_evaluate_status_is_valid(evaluator, blackboard):
    stage_output = {"text": "some output"}
    result = evaluator.evaluate("synthesis", stage_output, blackboard)
    assert result["status"] in ("pass", "retry", "escalate")


def test_evaluate_writes_to_blackboard(evaluator, blackboard):
    stage_output = {"text": "output"}
    evaluator.evaluate("synthesis", stage_output, blackboard)
    assert "synthesis" in blackboard["eval_results"]
    assert "synthesis" in blackboard["quality_flags"]


def test_evaluate_scores_have_correct_metrics(evaluator, blackboard):
    stage_output = {"text": "output"}
    result = evaluator.evaluate("synthesis", stage_output, blackboard)
    expected_metrics = {
        "groundedness", "completeness", "assumption_explicitness",
        "recommendation_defensibility",
    }
    assert set(result["scores"].keys()) == expected_metrics


def test_evaluate_scores_in_range(evaluator, blackboard):
    stage_output = {"text": "output"}
    result = evaluator.evaluate("synthesis", stage_output, blackboard)
    for metric, score in result["scores"].items():
        assert 0.0 <= score <= 1.0, f"{metric} score out of range: {score}"


def test_evaluate_unknown_stage_returns_empty_scores(evaluator, blackboard):
    result = evaluator.evaluate("nonexistent_stage", {}, blackboard)
    assert result["scores"] == {}
    assert result["status"] == "pass"


def test_evaluate_passes_rubric_to_llm_call(evaluator, blackboard, monkeypatch):
    captured = {}

    def fake_call_llm(stage, criteria, stage_output, blackboard=None, rubric=None):
        captured["rubric"] = rubric
        return {"scores": {}, "status": "pass", "feedback": "", "retry_instruction": ""}

    monkeypatch.setattr(evaluator, "_call_llm", fake_call_llm)
    evaluator.evaluate("synthesis", {"text": "output"}, blackboard)

    assert captured["rubric"] == blackboard["eval_rubrics"]["synthesis"]
    assert "completeness" in captured["rubric"]


def test_call_llm_formats_rubric_into_prompt(evaluator, blackboard, monkeypatch):
    captured = {}

    class FakeResponse:
        text = '{"scores": {}, "status": "pass", "feedback": "", "retry_instruction": ""}'

    def fake_generate_with_retry(client, model, contents, config):
        captured["prompt"] = contents
        return FakeResponse()

    monkeypatch.setattr(
        "app.agents.evaluator.generate_with_retry", fake_generate_with_retry
    )

    rubric = blackboard["eval_rubrics"]["synthesis"]
    evaluator._call_llm("synthesis", blackboard["eval_criteria"]["synthesis"], {"text": "x"}, blackboard, rubric)

    assert "Scoring rubric" in captured["prompt"]
    assert "completeness" in captured["prompt"]
