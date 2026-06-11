"""
Phoenix MCP client wrapper.

Spawns the `@arizeai/phoenix-mcp` Node server as a stdio subprocess and exposes
its tools to Python callers. Used by PhoenixInspectorAgent to introspect traces,
spans, prompts, datasets, and experiments at runtime.

The MCP call itself is wrapped in an OpenInference span so it is visible in
Phoenix as evidence of partner MCP integration.

Two interfaces:
  - Async:  `async with PhoenixMCPClient() as c: spans = await c.list_spans(...)`
  - Sync:   `c = PhoenixMCPClient.sync(); spans = c.list_spans(...); c.close()`
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openinference.semconv.trace import SpanAttributes

from app.instrumentation.phoenix_setup import get_tracer


def _default_base_url() -> str:
    """The Phoenix MCP server needs the SPACE base URL
    (e.g. https://app.phoenix.arize.com/s/<space>), not the bare domain.

    Prefer an explicit PHOENIX_BASE_URL; otherwise derive it from the OTLP
    collector endpoint by stripping the trailing /v1/traces — this guarantees
    the MCP reads the same space the traces are written to. (A bare-domain base
    URL makes phoenix-mcp fail with "server version could not be determined".)
    """
    explicit = os.getenv("PHOENIX_BASE_URL")
    if explicit:
        return explicit
    collector = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "")
    if collector.endswith("/v1/traces"):
        return collector[: -len("/v1/traces")]
    return "https://app.phoenix.arize.com"


PHOENIX_BASE_URL = _default_base_url()
PHOENIX_API_KEY = os.getenv("PHOENIX_API_KEY", "")
MCP_PACKAGE = os.getenv("PHOENIX_MCP_PACKAGE", "@arizeai/phoenix-mcp@latest")


class PhoenixMCPUnavailable(RuntimeError):
    """Raised when the MCP subprocess cannot be started or initialized."""


def _server_params() -> StdioServerParameters:
    npx = shutil.which("npx")
    if npx is None:
        raise PhoenixMCPUnavailable(
            "`npx` not found on PATH. Install Node.js (>= 18) to use Phoenix MCP."
        )
    project = os.getenv("PHOENIX_PROJECT_NAME", "")
    args = ["-y", MCP_PACKAGE, "--baseUrl", PHOENIX_BASE_URL]
    if PHOENIX_API_KEY:
        args += ["--apiKey", PHOENIX_API_KEY]
    if project:
        args += ["--project", project]

    env = os.environ.copy()
    # Phoenix Cloud's WAF redirects browser-engine User-Agents (incl. undici, Node's
    # fetch) to HTML, breaking phoenix-mcp. Preload a patch that forces a non-browser
    # UA on the subprocess's fetch so MCP reaches the JSON API. Harmless for local.
    from pathlib import Path
    _patch = Path(__file__).with_name("mcp_ua_patch.mjs").as_uri()
    _node_opts = env.get("NODE_OPTIONS", "").strip()
    env["NODE_OPTIONS"] = f"{_node_opts} --import {_patch}".strip()

    return StdioServerParameters(command=npx, args=args, env=env)


class PhoenixMCPClient:
    """Async MCP client. Use via `async with` or `PhoenixMCPClient.sync()`."""

    def __init__(self) -> None:
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._tool_names: set[str] = set()

    # ── async context manager ────────────────────────────────────────────────

    async def __aenter__(self) -> "PhoenixMCPClient":
        await self._connect()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self._disconnect()

    async def _connect(self) -> None:
        self._stack = AsyncExitStack()
        try:
            read, write = await self._stack.enter_async_context(
                stdio_client(_server_params())
            )
            self._session = await self._stack.enter_async_context(
                ClientSession(read, write)
            )
            await self._session.initialize()
            tools_result = await self._session.list_tools()
            self._tool_names = {t.name for t in tools_result.tools}
        except Exception as exc:
            await self._disconnect()
            raise PhoenixMCPUnavailable(f"Failed to start Phoenix MCP: {exc}") from exc

    async def _disconnect(self) -> None:
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception:
                pass
        self._stack = None
        self._session = None

    # ── public API ───────────────────────────────────────────────────────────

    @property
    def available_tools(self) -> set[str]:
        return set(self._tool_names)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict:
        """Call any MCP tool by name. Wrapped in an OpenInference span."""
        if self._session is None:
            raise PhoenixMCPUnavailable("MCP session not started")

        tracer = get_tracer()
        with tracer.start_as_current_span(
            f"mcp.{name}",
            attributes={
                SpanAttributes.OPENINFERENCE_SPAN_KIND: "TOOL",
                "tool.name": name,
                "tool.kind": "mcp",
                "mcp.server": "@arizeai/phoenix-mcp",
            },
        ) as span:
            span.set_attribute("tool.arguments", json.dumps(arguments or {}))
            try:
                result = await self._session.call_tool(name, arguments=arguments or {})
            except Exception as exc:
                span.record_exception(exc)
                raise
            payload = _extract_text(result)
            span.set_attribute("tool.output_preview", payload[:500])

            # Surface MCP failures loudly instead of returning them as "data".
            # (1) protocol-level error flag; (2) a JSON-returning Phoenix tool
            # that yields non-JSON text — e.g. "server version could not be
            # determined" — which means the connection/space is wrong.
            if getattr(result, "isError", False):
                span.set_attribute("tool.is_error", True)
                raise PhoenixMCPUnavailable(
                    f"Phoenix MCP tool '{name}' returned an error: {payload[:300]}"
                )
            parsed = _parse_json(payload)
            if set(parsed.keys()) == {"raw"}:
                span.set_attribute("tool.is_error", True)
                raise PhoenixMCPUnavailable(
                    f"Phoenix MCP tool '{name}' returned non-JSON output "
                    f"(check PHOENIX_BASE_URL / space): {payload[:300]}"
                )
            return parsed

    async def _first_available(
        self, candidates: list[str], arguments: dict[str, Any] | None = None
    ) -> dict:
        """Call the first tool whose name matches any of `candidates`."""
        for name in candidates:
            if name in self._tool_names:
                return await self.call_tool(name, arguments)
        raise PhoenixMCPUnavailable(
            f"None of {candidates} are exposed by Phoenix MCP. "
            f"Available: {sorted(self._tool_names)}"
        )

    # ── convenience wrappers around real Phoenix MCP tool names ──────────────

    async def list_projects(self) -> dict:
        return await self.call_tool("list-projects")

    async def list_traces(
        self, project_identifier: str | None = None, limit: int = 50
    ) -> dict:
        args: dict[str, Any] = {"limit": limit}
        if project_identifier:
            args["project_identifier"] = project_identifier
        return await self.call_tool("list-traces", args)

    async def get_spans(
        self,
        project_identifier: str | None = None,
        status_codes: list[str] | None = None,
        limit: int = 50,
    ) -> dict:
        args: dict[str, Any] = {"limit": limit}
        if project_identifier:
            args["project_identifier"] = project_identifier
        if status_codes:
            args["status_codes"] = status_codes
        return await self.call_tool("get-spans", args)

    async def list_prompts(self, limit: int = 50) -> dict:
        return await self.call_tool("list-prompts", {"limit": limit})

    async def get_prompt(self, prompt_identifier: str) -> dict:
        return await self.call_tool(
            "get-prompt-by-identifier", {"prompt_identifier": prompt_identifier}
        )

    async def list_datasets(self) -> dict:
        return await self.call_tool("list-datasets")

    async def list_experiments_for_dataset(self, dataset_id: str) -> dict:
        return await self.call_tool(
            "list-experiments-for-dataset", {"dataset_id": dataset_id}
        )

    async def get_span_annotations(self, span_ids: list[str]) -> dict:
        return await self.call_tool("get-span-annotations", {"span_ids": span_ids})

    # ── sync facade ──────────────────────────────────────────────────────────

    @classmethod
    def sync(cls) -> "SyncPhoenixMCPClient":
        return SyncPhoenixMCPClient()


class SyncPhoenixMCPClient:
    """
    Synchronous facade. Runs a dedicated background event loop so existing
    sync agent code can call MCP without becoming async.
    """

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, daemon=True, name="phoenix-mcp-loop"
        )
        self._thread.start()
        self._client = PhoenixMCPClient()
        self._submit(self._client._connect()).result()

    def _submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    @property
    def available_tools(self) -> set[str]:
        return self._client.available_tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict:
        return self._submit(self._client.call_tool(name, arguments)).result()

    def list_projects(self) -> dict:
        return self._submit(self._client.list_projects()).result()

    def list_traces(self, **kw) -> dict:
        return self._submit(self._client.list_traces(**kw)).result()

    def get_spans(self, **kw) -> dict:
        return self._submit(self._client.get_spans(**kw)).result()

    def list_prompts(self, **kw) -> dict:
        return self._submit(self._client.list_prompts(**kw)).result()

    def get_prompt(self, **kw) -> dict:
        return self._submit(self._client.get_prompt(**kw)).result()

    def list_datasets(self) -> dict:
        return self._submit(self._client.list_datasets()).result()

    def list_experiments_for_dataset(self, **kw) -> dict:
        return self._submit(self._client.list_experiments_for_dataset(**kw)).result()

    def get_span_annotations(self, span_ids: list[str]) -> dict:
        return self._submit(self._client.get_span_annotations(span_ids=span_ids)).result()

    def close(self) -> None:
        try:
            self._submit(self._client._disconnect()).result(timeout=5)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2)

    def __enter__(self) -> "SyncPhoenixMCPClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


# ── helpers ──────────────────────────────────────────────────────────────────


def _extract_text(call_result: Any) -> str:
    """Pull plain text from an MCP CallToolResult content list."""
    content = getattr(call_result, "content", None) or []
    parts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts) if parts else ""


def _parse_json(text: str) -> dict:
    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {"items": data}
    except json.JSONDecodeError:
        return {"raw": text}
