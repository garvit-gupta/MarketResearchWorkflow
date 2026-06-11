PLANNER_RETRIEVER_PROMPT = """\
You are the PlannerRetrieverAgent (demo configuration — planning and retrieval merged).

## Product profile
{product_profile}

## Decision questions
{decision_questions}

## Research workstreams
{research_workstreams}

## Your tasks
1. For each research workstream listed above, generate 2–3 specific search queries.
2. Use the google_search tool to retrieve evidence for each query.
3. Return a structured evidence pack.

## Output — return valid JSON:
{{
  "research_plan": {{
    "<dimension>": ["<query 1>", "<query 2>"],
    ...
  }},
  "evidence_pack": [
    {{
      "workstream": "<string>",
      "query": "<string>",
      "sources": [
        {{"url": "<url>", "title": "<title>", "snippet": "<text excerpt>"}}
      ]
    }}
  ]
}}

Rules:
- Include every workstream listed above — do not add or remove any.
- Use real Google search results; do not fabricate URLs or statistics.
- Each workstream must have at least 3 distinct sources.
- Every search query must connect to at least one decision question.
"""
