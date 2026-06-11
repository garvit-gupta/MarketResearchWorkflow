"""
TaskFramerAgent — Stage 0.

Converts a free-form product brief into a structured research contract.
Writes product_profile and decision_questions to the blackboard.
"""

import json
from opentelemetry import trace as otel_trace
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import model as _model
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.prompts import TASK_FRAMER_PROMPT, fetch_prompt


class ProductProfileSchema(BaseModel):
    name: str = Field(description="Name of the product")
    category: str = Field(description="Category of the product")
    geography: str = Field(description="Geography scope of the product")
    buyer: str = Field(description="Target buyer persona")
    primary_decision: str = Field(description="The primary launch or strategic decision to evaluate")


class ScopeConstraintsSchema(BaseModel):
    regulatory_sensitivity: str = Field(description="E.g. low, medium, high")
    geography_scope: str = Field(description="E.g. US, Global")
    evidence_sources: str = Field(description="Types of sources to prioritize, e.g. public_web")


class TaskFramerResponse(BaseModel):
    product_profile: ProductProfileSchema
    decision_questions: list[str] = Field(description="A list of 3-5 specific questions to evaluate the opportunity")
    scope_constraints: ScopeConstraintsSchema
    research_workstreams: list[str] = Field(
        description="Ordered list of research dimensions for this product (snake_case). "
                    "Start from the standard six; add product-specific dimensions only where "
                    "the decision questions require research they do not cover.",
        default_factory=list,
    )


class TaskFramerAgent:
    MODEL = _model()

    def run(self, blackboard: dict, parent_ctx=None) -> None:
        tracer = get_tracer()

        with tracer.start_as_current_span(
            "TaskFramerAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "TaskFramerAgent")
            span.set_attribute("stage", "task_framing")

            prompt = fetch_prompt("task_framer_prompt", TASK_FRAMER_PROMPT, agent_name="TaskFramerAgent").format(
                task_input=json.dumps(blackboard["task_input"], indent=2)
            )

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                llm.set_attribute(SpanAttributes.INPUT_VALUE, prompt)
                result = self._call_llm(blackboard["task_input"])
                llm.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(result))

            blackboard["product_profile"] = result["product_profile"]
            blackboard["decision_questions"] = result["decision_questions"]
            blackboard["scope_constraints"] = result.get("scope_constraints", {})
            blackboard["research_workstreams"] = result.get("research_workstreams", [])

            span.set_attribute(
                SpanAttributes.OUTPUT_VALUE,
                json.dumps(blackboard["product_profile"]),
            )
            span.set_attribute(
                "research_workstreams",
                json.dumps(blackboard["research_workstreams"]),
            )
            _pp = blackboard["product_profile"]
            _dqs = blackboard["decision_questions"]
            _ws = blackboard["research_workstreams"]
            _lines = [
                f"  [TaskFramer] framed \"{_pp.get('name', '?')}\" "
                f"({_pp.get('category', '?')}, {_pp.get('geography', '?')})",
                f"               primary decision: {_pp.get('primary_decision', '?')}",
                f"               {len(_dqs)} decision questions:",
            ]
            _lines += [f"                 {i}. {q}" for i, q in enumerate(_dqs, 1)]
            _lines.append(f"               {len(_ws)} research workstreams (chosen for this product):")
            _lines += [f"                 • {w}" for w in _ws]
            print("\n".join(_lines))

    def _call_llm(self, task_input: dict) -> dict:
        """Call Gemini to frame the task using structured outputs."""
        client = get_gemini_client()
        prompt = fetch_prompt("task_framer_prompt", TASK_FRAMER_PROMPT, agent_name="TaskFramerAgent").format(
            task_input=json.dumps(task_input, indent=2)
        )

        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=TaskFramerResponse,
                temperature=0.2,
            ),
        )
        return json.loads(response.text)
