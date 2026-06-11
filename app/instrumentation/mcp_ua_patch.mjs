// Preloaded into the @arizeai/phoenix-mcp subprocess via NODE_OPTIONS=--import.
//
// Phoenix Cloud sits behind a WAF that 302-redirects browser-engine User-Agents
// (including "undici", Node's built-in fetch) to the SPA HTML. phoenix-mcp then
// JSON-parses "<html>" and throws `Unexpected token '<'`. Forcing a non-browser
// User-Agent makes MCP requests reach the JSON API. Harmless for local Phoenix.
const origFetch = globalThis.fetch;
globalThis.fetch = (input, init) => {
  try {
    if (input instanceof Request) {
      if (!input.headers.has("user-agent")) {
        const h = new Headers(input.headers);
        h.set("user-agent", "node-fetch");
        return origFetch(new Request(input, { headers: h }), init);
      }
      return origFetch(input, init);
    }
    const h = new Headers((init && init.headers) || undefined);
    if (!h.has("user-agent")) h.set("user-agent", "node-fetch");
    return origFetch(input, { ...(init || {}), headers: h });
  } catch {
    return origFetch(input, init);
  }
};
