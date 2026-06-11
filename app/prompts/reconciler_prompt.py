RECONCILER_PROMPT = """\
You are the ReconcilerAgent.

## Draft brief
{draft_brief}

## Skeptic memo
{skeptic_memo}

## Decision questions that must be answered
{decision_questions}

## Your task
Merge the draft brief and the skeptic memo into an improved final market brief.

## Merge rules
- Soften or remove claims where the skeptic's challenge is valid and evidence supports it.
- Add missing sections or alternatives identified by the skeptic.
- Strengthen claims that withstand the skeptic's challenge.
- Explicitly address each item in the skeptic memo; do not silently ignore any.
- decision_question_answers must contain a direct, evidence-backed answer to every question listed above.

## Output — return valid JSON:
{{
  "executive_summary": "<updated summary>",
  "recommendation": "<updated recommendation — may be strengthened, softened, or changed>",
  "sections": {{
    "competitive_landscape": "<updated paragraph>",
    "customer_segments":     "<updated paragraph>",
    "pricing_anchors":       "<updated paragraph>",
    "channels":              "<updated paragraph>",
    "trends":                "<updated paragraph>",
    "risks_and_barriers":    "<updated paragraph>"
  }},
  "caveats": [
    "<caveat derived from unsupported assumptions or evidence gaps>"
  ],
  "addressed_challenges": [
    "<summary of how each skeptic challenge was resolved>"
  ],
  "decision_question_answers": [
    "<direct, evidence-based answer to decision question 1>",
    "<answer to decision question 2>"
  ]
}}
"""
