/* Agent Pages dashboard — vanilla JS, talks to the FastAPI router under /api/agent-pages */

// ── Pipeline topology (mirrors app/agent_pages/dashboard/playground.py) ───────

const DEMO_AGENTS = [
  "TaskFramerAgent",
  "PlannerRetrieverAgent",
  "SourceNormalizerAgent",
  "EvidenceExtractorAgent",
  "MarketMapperAgent",
  "SynthesisAgent",
  "SkepticAgent",
  "ReconcilerAgent",
  "GenericEvaluatorAgent",
];

const DISPLAY_NAME = {
  TaskFramerAgent: "Task\nFramer",
  PlannerRetrieverAgent: "Planner\nRetriever",
  SourceNormalizerAgent: "Source\nNormalizer",
  EvidenceExtractorAgent: "Evidence\nExtractor",
  MarketMapperAgent: "Market\nMapper",
  SynthesisAgent: "Synthesis",
  SkepticAgent: "Skeptic",
  ReconcilerAgent: "Reconciler",
  GenericEvaluatorAgent: "Evaluator\n(Governance)",
};

const RUN_STATUS_ICON = { pass: "✅", escalate: "⚠️", running: "↻", failed: "❌" };

// ── Global state ────────────────────────────────────────────────────────────

const state = {
  pages: [],
  pagesByName: {},
  contracts: {},
  selectedAgent: null,
  activeSubtab: "prompt",
  products: [],
  hasContext: false,
  llmIo: {},          // agent_name -> result | "loading"
  proposals: {},      // agent_name -> proposal | null
  proposalEdits: {},  // agent_name -> edited suggestion text
  runResults: {},     // agent_name -> task record
  runPolling: {},     // agent_name -> interval id
  registryFilter: null, // Set of agent names, null = all
  images: [],
  runs: [],
};

// ── Small helpers ─────────────────────────────────────────────────────────────

function escapeHtml(s) {
  if (s === null || s === undefined) return "";
  return String(s)
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#039;");
}

function avgScore(scores) {
  if (!scores || !Object.keys(scores).length) return null;
  const vals = Object.values(scores);
  return vals.reduce((a, b) => a + b, 0) / vals.length;
}

function fmtAvg(scores, digits = 3) {
  const a = avgScore(scores);
  return a === null ? "—" : a.toFixed(digits);
}

function fmtScores(scores) {
  if (!scores || !Object.keys(scores).length) return "";
  return Object.entries(scores).map(([k, v]) => `${k}=${v.toFixed(2)}`).join(", ");
}

function fmtDelta(d) {
  return d === null || d === undefined ? "—" : `${d > 0 ? "+" : ""}${d.toFixed(1)}%`;
}

function fmtTime(ts) {
  if (!ts) return "—";
  return ts.slice(0, 16).replace("T", " ");
}

function nodeColor(avg) {
  if (avg === null) return "#adb5bd";
  if (avg >= 0.85) return "#34A853";
  if (avg >= 0.65) return "#FBBC04";
  return "#EA4335";
}

function headIteration(page) {
  if (!page) return null;
  return page.iterations.find((it) => it.iter_num === page.head_iter) || null;
}

function headAvg(page) {
  const head = headIteration(page);
  return head ? avgScore(head.scores) : null;
}

// ── Toasts ───────────────────────────────────────────────────────────────────

function toast(msg, kind = "info", timeout = 4500) {
  const area = document.getElementById("toast-area");
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = msg;
  area.appendChild(el);
  setTimeout(() => el.remove(), timeout);
}

// ── Fetch helpers ────────────────────────────────────────────────────────────

async function apiGet(url) {
  const res = await fetch(url);
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error((data && data.detail) || res.statusText);
  return data;
}

async function apiPost(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error((data && data.detail) || res.statusText);
  return data;
}

// ── Data loading ─────────────────────────────────────────────────────────────

async function loadPages() {
  const pages = await apiGet("/api/agent-pages/pages");
  state.pages = pages;
  state.pagesByName = {};
  for (const p of pages) state.pagesByName[p.agent_name] = p;
}

async function loadContracts() {
  try {
    state.contracts = await apiGet("/api/agent-pages/contracts");
  } catch (err) {
    state.contracts = {};
  }
}

async function loadProducts() {
  try {
    state.products = await apiGet("/api/agent-pages/products");
  } catch (err) {
    state.products = [];
  }
}

async function loadLastRun() {
  try {
    const r = await apiGet("/api/agent-pages/last-run");
    state.hasContext = !!r.has_context;
  } catch (err) {
    state.hasContext = false;
  }
}

async function refreshAll() {
  await loadPages();
  await loadLastRun();
  renderSidebar();
  renderDAG();
  if (state.selectedAgent) renderDetailPanel();
  if (document.getElementById("tab-registry").classList.contains("active")) renderRegistry();
  if (document.getElementById("tab-runs").classList.contains("active")) renderRunHistory();
}

// ── Sidebar ──────────────────────────────────────────────────────────────────

function renderSidebar() {
  const pages = state.pages;
  const nImproving = pages.filter((p) => p.status === "improving").length;
  const nLocked = pages.filter((p) => p.status === "auto_locked").length;
  const nReady = pages.filter((p) => p.status === "ready").length;
  const nFlags = pages.reduce(
    (acc, p) => acc + p.dependency_flags.filter((f) => f.status === "open").length, 0
  );

  document.getElementById("sidebar-stats").innerHTML = `
    <div class="stat"><div class="num">${nImproving}</div><div class="lbl">Improving</div></div>
    <div class="stat"><div class="num">${nLocked}</div><div class="lbl">Auto-locked</div></div>
    <div class="stat"><div class="num">${nReady}</div><div class="lbl">Ready</div></div>
    <div class="stat"><div class="num">${nFlags}</div><div class="lbl">Open flags</div></div>
  `;
}

function setupSidebarActions() {
  const checkbox = document.getElementById("reset-confirm");
  const resetBtn = document.getElementById("reset-pipeline-btn");

  checkbox.addEventListener("change", () => {
    resetBtn.disabled = !checkbox.checked;
  });

  resetBtn.addEventListener("click", async () => {
    resetBtn.disabled = true;
    resetBtn.textContent = "Resetting…";
    try {
      const result = await apiPost("/api/agent-pages/reset", {});
      if (result.db_cleared) {
        const rows = Object.entries(result.db_rows_deleted || {})
          .map(([t, n]) => `${t}: ${n}`).join(", ");
        toast(`DB cleared (${rows || "nothing to delete"})`, "success");
      }
      if (result.phoenix_cleared) {
        toast(result.phoenix_message || "Phoenix traces cleared", "success");
      } else if (result.phoenix_message) {
        toast(result.phoenix_message, "info");
      }
      for (const err of result.errors || []) toast(err, "error");

      // Clear client-side caches tied to the wiped state
      state.llmIo = {};
      state.proposals = {};
      state.proposalEdits = {};
      state.runResults = {};
      state.images = [];
      state.runs = [];
      state.selectedAgent = null;

      checkbox.checked = false;
      await refreshAll();
      renderDetailPanel();
      if (document.getElementById("tab-registry").classList.contains("active")) renderRegistry();
      if (document.getElementById("tab-runs").classList.contains("active")) renderRunHistory();
    } catch (err) {
      toast("Reset failed: " + err.message, "error");
    } finally {
      resetBtn.textContent = "Reset entire pipeline";
      resetBtn.disabled = !checkbox.checked;
    }
  });

  document.getElementById("run-inspector-all").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    const original = btn.textContent;
    btn.textContent = "Querying Phoenix…";
    try {
      const r = await apiPost("/api/agent-pages/inspector/run-all", {});
      toast(`Queued ${r.queued} iteration(s)`, "success");
      await refreshAll();
    } catch (err) {
      toast("Failed: " + err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
  });
}

// ── Tabs ─────────────────────────────────────────────────────────────────────

function setupTabs() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      document.getElementById("tab-" + tab).classList.add("active");
      if (tab === "registry") renderRegistry();
      if (tab === "runs") renderRunHistory();
    });
  });
}

// ── Init ─────────────────────────────────────────────────────────────────────

async function init() {
  setupTabs();
  setupSidebarActions();
  await Promise.all([loadPages(), loadContracts(), loadProducts(), loadLastRun()]);
  renderSidebar();
  renderDAG();
}

document.addEventListener("DOMContentLoaded", init);

// ── Generic action runner (disable button, show error toast, restore label) ──

async function runAction(btn, fn, label) {
  const original = btn.textContent;
  btn.disabled = true;
  try {
    await fn();
  } catch (err) {
    toast("Error: " + err.message, "error");
  } finally {
    if (document.body.contains(btn)) {
      btn.disabled = false;
      btn.textContent = label || original;
    }
  }
}

function panelQueryAll(selector) {
  return document.querySelectorAll(`#subtab-content ${selector}`);
}

// ── DAG (pipeline playground) ─────────────────────────────────────────────────

function renderDAG() {
  const row = document.getElementById("dag-row");
  let html = "";
  DEMO_AGENTS.forEach((name, idx) => {
    const page = state.pagesByName[name];
    const avg = headAvg(page);
    const color = nodeColor(avg);
    const version = page ? page.image_version : "—";
    const scoreStr = avg === null ? "—" : avg.toFixed(2);
    const selected = state.selectedAgent === name ? "selected" : "";
    html += `
      <div class="dag-node ${selected}" style="background:${color}" data-agent="${name}">
        <div class="dn-name">${escapeHtml(DISPLAY_NAME[name] || name)}</div>
        <div class="dn-meta">${escapeHtml(version)} · ${scoreStr}</div>
      </div>`;
    if (idx < DEMO_AGENTS.length - 1) html += `<div class="dag-arrow">→</div>`;
  });
  row.innerHTML = html;
  row.querySelectorAll(".dag-node").forEach((node) => {
    node.addEventListener("click", () => selectAgent(node.dataset.agent));
  });
}

function selectAgent(name) {
  state.selectedAgent = name;
  state.activeSubtab = state.activeSubtab || "prompt";
  renderDAG();
  renderDetailPanel();
}

// ── Detail panel ───────────────────────────────────────────────────────────────

function renderDetailPanel() {
  const panel = document.getElementById("detail-panel");
  const empty = document.getElementById("detail-empty");
  const name = state.selectedAgent;

  if (!name) {
    panel.style.display = "none";
    empty.style.display = "block";
    return;
  }
  empty.style.display = "none";
  panel.style.display = "block";

  const page = state.pagesByName[name];
  const avg = headAvg(page);
  const color = nodeColor(avg);
  const scoreStr = avg === null ? "no data" : avg.toFixed(2);
  const version = page ? page.image_version : "—";

  panel.innerHTML = `
    <div class="detail-header">
      <h2>${escapeHtml(name)}</h2>
      <span class="badge muted">${escapeHtml(version)}</span>
      <span class="badge" style="background:${color}">${scoreStr}</span>
    </div>
    <div class="subtabs">
      <button class="subtab-btn" data-subtab="prompt">📋 Prompt</button>
      <button class="subtab-btn" data-subtab="improve">⚙️ Iterate &amp; Promote</button>
      <button class="subtab-btn" data-subtab="llmio">🔍 LLM I/O</button>
      <button class="subtab-btn" data-subtab="run">▶ Run from here</button>
    </div>
    <div id="subtab-content"></div>
  `;

  panel.querySelectorAll(".subtab-btn").forEach((btn) => {
    if (btn.dataset.subtab === state.activeSubtab) btn.classList.add("active");
    btn.addEventListener("click", () => {
      state.activeSubtab = btn.dataset.subtab;
      renderDetailPanel();
    });
  });

  renderSubtabContent();
}

function renderSubtabContent() {
  const container = document.getElementById("subtab-content");
  const name = state.selectedAgent;
  const page = state.pagesByName[name];
  switch (state.activeSubtab) {
    case "prompt":
      container.innerHTML = renderPromptTab(name, page);
      break;
    case "improve":
      container.innerHTML = renderImproveTab(name, page);
      attachImproveHandlers(name, page);
      break;
    case "llmio":
      renderLlmIoTab(name, container);
      break;
    case "run":
      renderRunTab(name, page, container);
      break;
  }
}

// ── Prompt tab ───────────────────────────────────────────────────────────────

function renderPromptTab(name, page) {
  if (!page) return `<p class="empty">No page record yet — run the pipeline once to create it.</p>`;

  const head = headIteration(page);
  const avg = headAvg(page);

  let html = `<div class="metrics-row">
    <div class="metric"><div class="m-label">Image version</div><div class="m-value">${escapeHtml(page.image_version)}</div></div>
    <div class="metric"><div class="m-label">Status</div><div class="m-value">${escapeHtml(page.status)}</div></div>
    <div class="metric"><div class="m-label">HEAD avg score</div><div class="m-value">${avg === null ? "—" : avg.toFixed(3)}</div></div>
    <div class="metric"><div class="m-label">Iterations</div><div class="m-value">${page.iterations.length}</div></div>
  </div>`;

  if (head) {
    html += `<p><b>HEAD → iter ${head.iter_num}</b> · source: <code>${escapeHtml(head.source)}</code>`;
    if (head.delta_overall !== null && head.delta_overall !== undefined) {
      html += ` · Δ ${fmtDelta(head.delta_overall)}`;
    }
    html += `</p>`;
    if (head.notes) html += `<p class="caption">${escapeHtml(head.notes)}</p>`;
    if (head.scores && Object.keys(head.scores).length) {
      html += `<p><b>Scores:</b> ${escapeHtml(fmtScores(head.scores))}</p>`;
    }
    html += `<details open><summary>Current prompt snapshot (HEAD)</summary><pre>${escapeHtml(head.prompt_snapshot || "(empty)")}</pre></details>`;
  } else {
    html += `<p class="empty">No iterations yet.</p>`;
  }

  const contract = state.contracts[name];
  if (contract) {
    const reads = (contract.reads || []).map((r) => `<code>${escapeHtml(r)}</code>`).join(" ") || '<span class="empty">none</span>';
    const writes = (contract.writes || []).map((w) => `<code>${escapeHtml(w)}</code>`).join(" ") || '<span class="empty">none</span>';
    html += `<details><summary>Blackboard contract</summary>
      <div class="row">
        <div><b>Reads</b><br>${reads}</div>
        <div><b>Writes</b><br>${writes}</div>
      </div>
    </details>`;
  }

  return html;
}

// ── Iterate & Promote tab ───────────────────────────────────────────────────

function renderImproveTab(name, page) {
  if (!page) return `<p class="empty">No page record yet — run the pipeline once to create it.</p>`;

  let html = "";

  if (page.iterations.length) {
    html += `<table><thead><tr>
      <th>#</th><th>Date</th><th>Source</th><th>Scores</th><th>Avg</th><th>Δ</th><th>HEAD</th><th>Notes</th>
    </tr></thead><tbody>`;
    for (const it of page.iterations) {
      const avg = avgScore(it.scores);
      html += `<tr class="${it.iter_num === page.head_iter ? "head-row" : ""}">
        <td>${it.iter_num}</td>
        <td>${fmtTime(it.timestamp)}</td>
        <td>${escapeHtml(it.source)}</td>
        <td>${it.scores_pending ? '<span class="empty">pending…</span>' : escapeHtml(fmtScores(it.scores))}</td>
        <td>${avg === null ? "—" : avg.toFixed(3)}</td>
        <td>${fmtDelta(it.delta_overall)}</td>
        <td>${it.iter_num === page.head_iter ? "◉" : ""}</td>
        <td>${escapeHtml((it.notes || "").slice(0, 100))}</td>
      </tr>`;
    }
    html += `</tbody></table>`;

    html += `<div class="row3">
      <div>
        <label for="head-select-${name}">Move HEAD to iteration</label>
        <select id="head-select-${name}">
          ${page.iterations.map((it) => `<option value="${it.iter_num}" ${it.iter_num === page.head_iter ? "selected" : ""}>iter ${it.iter_num}</option>`).join("")}
        </select>
        <button class="small" id="set-head-${name}">Set HEAD</button>
      </div>
      <div>
        <label>&nbsp;</label>
        <button class="small secondary full" id="best-head-${name}">Pick best-scoring</button>
      </div>
      <div>
        <label>&nbsp;</label>
        <button class="small secondary full" id="mark-ready-${name}">Mark ready for promotion</button>
      </div>
    </div>`;
  } else {
    html += `<p class="empty">No iterations yet.</p>`;
  }

  const exhausted = page.auto_budget_used >= page.auto_budget_total;
  const pct = page.auto_budget_total ? (page.auto_budget_used / page.auto_budget_total * 100) : 0;
  html += `<div class="section">
    <h3>Improvements</h3>
    <p class="caption">
      <b>Phoenix Inspector</b> reads real error traces from Arize Phoenix and proposes a targeted fix.<br>
      <b>Developer injection</b> below lets you supply a rule directly — no Phoenix data required.
    </p>
    <div class="progress">
      <div class="bar" style="width:${pct}%"></div>
      <div class="ptext">Phoenix Inspector budget: ${page.auto_budget_used}/${page.auto_budget_total}</div>
    </div>
    <div class="row" style="margin-top:8px">
      <button id="run-inspector-${name}" ${exhausted ? "disabled" : ""}>Run Phoenix Inspector</button>
      <button class="secondary" id="reset-budget-${name}">Reset budget</button>
    </div>
    ${exhausted ? '<p class="caption">Budget exhausted. Reset to allow more Phoenix Inspector cycles.</p>' : ""}
    <div id="proposal-area-${name}">${renderProposal(name, page)}</div>
  </div>`;

  html += renderInjectSection(name, page);

  html += `<div class="section">
    ${["ready", "stable", "manual", "auto_locked", "improving"].includes(page.status)
      ? `<button id="promote-${name}">Promote HEAD (iter ${page.head_iter}) → Image Registry</button>`
      : `<p class="caption">Status is <code>${escapeHtml(page.status)}</code> — mark ready for promotion first.</p>`}
  </div>`;

  html += renderFlagsSection(name, page);

  return html;
}

function renderProposal(name, page) {
  const proposal = state.proposals[name];
  if (!proposal) return "";

  const pat = proposal._pattern || {};
  const addition = proposal.suggested_addition || "";
  const isUnavailable = !addition || proposal.agent === "n/a";

  if (state.proposalEdits[name] === undefined) {
    state.proposalEdits[name] = addition;
  }
  const edited = state.proposalEdits[name];
  const exhausted = page.auto_budget_used >= page.auto_budget_total;
  const developerModified = edited.trim() !== addition.trim();

  let html = `<div class="container-box" style="margin-top:10px">
    <h3 style="text-transform:none;color:var(--text);font-size:0.95rem;margin-top:0">Phoenix Inspector — Proposal Summary</h3>`;

  if (isUnavailable) {
    html += `<p style="color:var(--warn)">Phoenix Inspector unavailable: ${escapeHtml(proposal.rationale || "")}</p>`;
  } else {
    html += `<div class="row3">
      <div class="metric"><div class="m-label">Failure pattern</div><div class="m-value" style="font-size:0.9rem">${escapeHtml(pat.pattern_name || "—")}</div></div>
      <div class="metric"><div class="m-label">Affected spans</div><div class="m-value">${pat.affected_span_count || 0}</div></div>
      <div class="metric"><div class="m-label">Avg failing score</div><div class="m-value">${(pat.avg_failing_score || 0).toFixed(2)}</div></div>
    </div>
    <p><b>Target agent:</b> <code>${escapeHtml(proposal.agent || "—")}</code></p>
    <p><b>Target metric:</b> <code>${escapeHtml(proposal.target_metric || "—")}</code> &nbsp;|&nbsp; <b>Expected lift:</b> <code>+${((proposal.expected_lift || 0) * 100).toFixed(0)}%</code></p>
    <p><b>Rationale:</b></p>
    <p class="caption">${escapeHtml(proposal.rationale || "—")}</p>
    <p><b>Suggested addition to prompt:</b></p>
    <p class="caption">✏️ Edit before applying — your changes override the AI-generated text.</p>
    <textarea id="proposal-edit-${name}" style="height:140px">${escapeHtml(edited)}</textarea>`;

    if (developerModified && edited.trim()) {
      html += `<p style="color:var(--good)">✎ Developer edit active — the edited text will be applied.</p>`;
    } else if (!edited.trim()) {
      html += `<p style="color:var(--warn)">Suggestion is empty — edit before applying.</p>`;
    }
    if (developerModified) {
      html += `<button class="small secondary" id="revert-proposal-${name}">↩ Revert to AI suggestion</button>`;
    }
  }

  const applyDisabled = isUnavailable || exhausted || !edited.trim();
  html += `<div class="row" style="margin-top:10px">
    <button id="apply-proposal-${name}" ${applyDisabled ? "disabled" : ""}>Apply this improvement</button>
    <button class="secondary" id="dismiss-proposal-${name}">Dismiss</button>
  </div></div>`;

  return html;
}

function renderInjectSection(name, page) {
  let html = `<div class="section">
    <h3>Inject change</h3>
    <p class="caption">Provide a rule directly — unlimited, no Phoenix budget consumed. "Immediate" creates a new
      iteration now (scores pending next run). "Next iteration" merges into the next Phoenix Inspector cycle.</p>
    <label for="inject-type-${name}">Change type</label>
    <select id="inject-type-${name}">
      <option value="prompt_rule">Prompt Rule</option>
      <option value="threshold_change">Threshold Change</option>
      <option value="routing_change">Routing Change</option>
    </select>
    <label for="inject-instruction-${name}">Instruction</label>
    <textarea id="inject-instruction-${name}" placeholder="e.g. Every claim must cite a source_id. Do not infer beyond the evidence."></textarea>
    <div class="radio-group">
      <label><input type="radio" name="apply-mode-${name}" value="next_iteration" checked> Next auto-improve iteration</label>
      <label><input type="radio" name="apply-mode-${name}" value="immediate"> Immediately (new iteration now)</label>
    </div>
    <label for="inject-author-${name}">Your name / email (optional)</label>
    <input type="text" id="inject-author-${name}" placeholder="">
    <button id="queue-injection-${name}">Queue injection</button>
  </div>`;

  const pending = (page.injection_queue || []).filter((r) => r.applied_at_iter === null || r.applied_at_iter === undefined);
  if (pending.length) {
    html += `<div class="section"><h3>Pending injections</h3>`;
    for (const req of pending) {
      const typeLabel = req.change_type.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
      html += `<div class="container-box">
        <p><b>${escapeHtml(typeLabel)}</b> — <i>${escapeHtml(req.apply_mode.replace(/_/g, " "))}</i> — ${fmtTime(req.created_at)}${req.author ? " · " + escapeHtml(req.author) : ""}</p>
        <pre>${escapeHtml(req.instruction)}</pre>
      </div>`;
    }
    html += `</div>`;
  }

  return html;
}

function renderFlagsSection(name, page) {
  const flags = page.dependency_flags || [];
  let html = `<div class="section"><h3>Dependency flags</h3>`;

  if (!flags.length) {
    html += `<p class="caption">No dependency flags.</p></div>`;
    return html;
  }

  const open = flags.filter((f) => f.status === "open");
  const closed = flags.filter((f) => f.status !== "open");

  if (open.length) {
    html += `<p>${open.length} open flag(s)</p>`;
    for (const flag of open) {
      const pre = Object.entries(flag.pre_scores || {})
        .map(([m, v]) => `${escapeHtml(m)}: <code>${v.toFixed(3)}</code>`).join("<br>") || '<span class="empty">none</span>';
      const post = Object.entries(flag.post_scores || {}).map(([m, v]) => {
        const delta = v - (flag.pre_scores?.[m] ?? v);
        const color = delta >= 0 ? "var(--good)" : "var(--bad)";
        return `${escapeHtml(m)}: <code>${v.toFixed(3)}</code> <span style="color:${color}">(${delta >= 0 ? "+" : ""}${delta.toFixed(3)})</span>`;
      }).join("<br>") || '<span class="empty">none</span>';

      html += `<div class="container-box open-flag">
        <p><b>${escapeHtml(flag.upstream_agent)}</b> → <code>${escapeHtml(flag.upstream_version)}</code> on ${fmtTime(flag.detected_at)}</p>
        <div class="row">
          <div><b>Pre scores</b><br>${pre}</div>
          <div><b>Post scores</b><br>${post}</div>
        </div>
        <label for="flag-resolution-${flag.flag_id}">Resolve as</label>
        <select id="flag-resolution-${flag.flag_id}">
          <option value="dismissed">Dismiss</option>
          <option value="auto_improving">Run auto-improve</option>
          <option value="resolving_manual">Fix manually</option>
          <option value="resolved">Mark resolved</option>
        </select>
        <label for="flag-notes-${flag.flag_id}">Notes</label>
        <input type="text" id="flag-notes-${flag.flag_id}">
        <button class="small resolve-flag-btn" data-flag-id="${flag.flag_id}">Confirm</button>
      </div>`;
    }
  }

  if (closed.length) {
    html += `<details><summary>${closed.length} resolved / dismissed</summary>`;
    for (const flag of closed) {
      html += `<p>- <b>${escapeHtml(flag.upstream_agent)}</b> → <code>${escapeHtml(flag.status)}</code> on ${fmtTime(flag.detected_at)}`
        + (flag.resolution_notes ? `: ${escapeHtml(flag.resolution_notes)}` : "") + `</p>`;
    }
    html += `</details>`;
  }

  html += `</div>`;
  return html;
}

// ── Wire up Iterate & Promote tab handlers ────────────────────────────────────

function attachImproveHandlers(name, page) {
  if (!page) return;

  const headSelect = document.getElementById(`head-select-${name}`);
  const setHeadBtn = document.getElementById(`set-head-${name}`);
  if (setHeadBtn) {
    setHeadBtn.addEventListener("click", () => runAction(setHeadBtn, async () => {
      const iterNum = parseInt(headSelect.value, 10);
      await apiPost(`/api/agent-pages/pages/${name}/head`, { iter_num: iterNum });
      toast(`HEAD → iter ${iterNum}`, "success");
      await refreshAll();
    }));
  }

  const bestBtn = document.getElementById(`best-head-${name}`);
  if (bestBtn) {
    bestBtn.addEventListener("click", () => runAction(bestBtn, async () => {
      await apiPost(`/api/agent-pages/pages/${name}/best-head`, {});
      toast("HEAD moved to best-scoring iteration", "success");
      await refreshAll();
    }));
  }

  const readyBtn = document.getElementById(`mark-ready-${name}`);
  if (readyBtn) {
    readyBtn.addEventListener("click", () => runAction(readyBtn, async () => {
      await apiPost(`/api/agent-pages/pages/${name}/ready`, {});
      toast("Status → ready", "success");
      await refreshAll();
    }));
  }

  const runInspBtn = document.getElementById(`run-inspector-${name}`);
  if (runInspBtn) {
    runInspBtn.addEventListener("click", () => runAction(runInspBtn, async () => {
      runInspBtn.textContent = "Querying Phoenix traces…";
      const proposal = await apiPost(`/api/agent-pages/pages/${name}/inspector/preview`, {});
      state.proposals[name] = proposal;
      delete state.proposalEdits[name];
      renderSubtabContent();
    }));
  }

  const resetBudgetBtn = document.getElementById(`reset-budget-${name}`);
  if (resetBudgetBtn) {
    resetBudgetBtn.addEventListener("click", () => runAction(resetBudgetBtn, async () => {
      await apiPost(`/api/agent-pages/pages/${name}/budget/reset`, {});
      delete state.proposals[name];
      delete state.proposalEdits[name];
      toast(`Budget reset to 0/${page.auto_budget_total}`, "success");
      await refreshAll();
    }));
  }

  const editArea = document.getElementById(`proposal-edit-${name}`);
  if (editArea) {
    editArea.addEventListener("input", () => {
      state.proposalEdits[name] = editArea.value;
      const selStart = editArea.selectionStart;
      const selEnd = editArea.selectionEnd;
      renderSubtabContent();
      const newArea = document.getElementById(`proposal-edit-${name}`);
      if (newArea) {
        newArea.focus();
        newArea.setSelectionRange(selStart, selEnd);
      }
    });
  }

  const revertBtn = document.getElementById(`revert-proposal-${name}`);
  if (revertBtn) {
    revertBtn.addEventListener("click", () => {
      state.proposalEdits[name] = state.proposals[name].suggested_addition || "";
      renderSubtabContent();
    });
  }

  const applyBtn = document.getElementById(`apply-proposal-${name}`);
  if (applyBtn) {
    applyBtn.addEventListener("click", () => runAction(applyBtn, async () => {
      const proposal = state.proposals[name];
      const edited = (state.proposalEdits[name] || "").trim();
      const developerModified = edited !== (proposal.suggested_addition || "").trim();
      const finalProposal = { ...proposal, suggested_addition: edited };
      if (developerModified) {
        finalProposal.rationale = (proposal.rationale || "") + "\n\n[Developer-modified before apply]";
      }
      const result = await apiPost(`/api/agent-pages/pages/${name}/inspector/apply`, { proposal: finalProposal });
      if (result.applied) {
        delete state.proposals[name];
        delete state.proposalEdits[name];
        toast(`Iteration queued (${developerModified ? "developer-edited" : "AI-generated"})`, "success");
        await refreshAll();
      } else {
        toast("Budget exhausted — cannot apply.", "error");
      }
    }));
  }

  const dismissBtn = document.getElementById(`dismiss-proposal-${name}`);
  if (dismissBtn) {
    dismissBtn.addEventListener("click", () => {
      delete state.proposals[name];
      delete state.proposalEdits[name];
      renderSubtabContent();
    });
  }

  const queueBtn = document.getElementById(`queue-injection-${name}`);
  if (queueBtn) {
    queueBtn.addEventListener("click", async () => {
      const instruction = document.getElementById(`inject-instruction-${name}`).value.trim();
      if (!instruction) {
        toast("Instruction cannot be empty.", "error");
        return;
      }
      await runAction(queueBtn, async () => {
        const changeType = document.getElementById(`inject-type-${name}`).value;
        const applyMode = document.querySelector(`input[name="apply-mode-${name}"]:checked`).value;
        const author = document.getElementById(`inject-author-${name}`).value.trim();
        await apiPost(`/api/agent-pages/pages/${name}/inject`, {
          instruction, change_type: changeType, apply_mode: applyMode, author,
        });
        toast("Injection queued", "success");
        await refreshAll();
      });
    });
  }

  const promoteBtn = document.getElementById(`promote-${name}`);
  if (promoteBtn) {
    promoteBtn.addEventListener("click", () => runAction(promoteBtn, async () => {
      const updated = await apiPost(`/api/agent-pages/pages/${name}/promote`, {});
      toast(`Promoted → ${updated.image_version}`, "success");
      await refreshAll();
    }));
  }

  panelQueryAll(".resolve-flag-btn").forEach((btn) => {
    btn.addEventListener("click", () => runAction(btn, async () => {
      const flagId = btn.dataset.flagId;
      const resolution = document.getElementById(`flag-resolution-${flagId}`).value;
      const notes = document.getElementById(`flag-notes-${flagId}`).value.trim();
      await apiPost(`/api/agent-pages/pages/${name}/flags/${flagId}/resolve`, { resolution, notes });
      if (resolution === "auto_improving") {
        toast("Phoenix Inspector queued.", "success");
      } else {
        toast(`Resolved as '${resolution}'`, "success");
      }
      await refreshAll();
    }));
  });
}

// ── LLM I/O tab ──────────────────────────────────────────────────────────────

function renderLlmIoTab(name, container) {
  container.innerHTML = `
    <div class="flex-between" style="margin-bottom:10px">
      <p class="caption" style="margin:0">Pulls the most recent LLM span for this agent from Arize Phoenix via MCP.</p>
      <button class="secondary small" id="refresh-llm-io">Refresh from Phoenix</button>
    </div>
    <div id="llm-io-result"></div>
  `;

  document.getElementById("refresh-llm-io").addEventListener("click", () => fetchLlmIo(name));

  if (state.llmIo[name] === undefined) {
    fetchLlmIo(name);
  } else {
    renderLlmIoResult(name);
  }
}

async function fetchLlmIo(name) {
  state.llmIo[name] = "loading";
  renderLlmIoResult(name);
  try {
    state.llmIo[name] = await apiGet(`/api/agent-pages/pages/${name}/llm-io`);
  } catch (err) {
    state.llmIo[name] = { error: err.message };
  }
  renderLlmIoResult(name);
}

function renderLlmIoResult(name) {
  const resultEl = document.getElementById("llm-io-result");
  if (!resultEl) return; // user navigated away
  const result = state.llmIo[name];

  if (result === "loading" || result === undefined) {
    resultEl.innerHTML = `<p class="caption">Querying Phoenix via MCP — this takes ~5s…</p>`;
    return;
  }
  if (result.error) {
    resultEl.innerHTML = `<p style="color:var(--bad)">${escapeHtml(result.error)}</p>`;
    return;
  }
  resultEl.innerHTML = `
    <p><b>Model:</b> <code>${escapeHtml(result.model || "—")}</code> &nbsp;·&nbsp; <b>Span:</b> <code>${escapeHtml(result.span_id || "—")}</code></p>
    <div class="row">
      <div>
        <h3>LLM Input (prompt sent to model)</h3>
        <pre style="max-height:420px">${escapeHtml(result.input || "")}</pre>
      </div>
      <div>
        <h3>LLM Output (model response)</h3>
        <pre style="max-height:420px">${escapeHtml(result.output || "")}</pre>
      </div>
    </div>
  `;
}

// ── Run from here tab ────────────────────────────────────────────────────────

function renderRunTab(name, page, container) {
  const idx = DEMO_AGENTS.indexOf(name);
  const downstream = DEMO_AGENTS.slice(idx + 1);
  const runDisabled = !state.hasContext && name !== "TaskFramerAgent";
  const products = state.products.length ? state.products : ["lashcomb_pro"];
  const runLabel = `▶ Run from ${(DISPLAY_NAME[name] || name).replace("\n", " ")} →`;

  let html = `<p>${downstream.length
    ? `Re-runs <b>${escapeHtml(name)}</b>, then continues through: ${downstream.map((a) => `<code>${escapeHtml(a)}</code>`).join(" → ")}`
    : `Re-runs <b>${escapeHtml(name)}</b> (final governance agent — no downstream).`}</p>`;

  if (runDisabled) {
    html += `<p style="color:var(--warn)">No saved pipeline context found. Run the full pipeline at least once first, or
      start from <b>TaskFramerAgent</b>, which needs no prior context.</p>`;
  }

  html += `
    <label for="run-product-${name}">Product</label>
    <select id="run-product-${name}">
      ${products.map((p) => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join("")}
    </select>
    <div class="row">
      <button id="run-from-${name}" ${runDisabled ? "disabled" : ""}>${escapeHtml(runLabel)}</button>
      <button class="secondary" id="run-clear-${name}">Clear result</button>
    </div>
    <div id="run-logs-${name}"></div>
    <div id="run-result-${name}"></div>
  `;

  container.innerHTML = html;

  document.getElementById(`run-from-${name}`).addEventListener("click", () => startRunFrom(name, page));
  document.getElementById(`run-clear-${name}`).addEventListener("click", () => {
    delete state.runResults[name];
    if (state.runPolling[name]) {
      clearInterval(state.runPolling[name]);
      delete state.runPolling[name];
    }
    renderSubtabContent();
  });

  renderRunResult(name, page);
}

async function startRunFrom(name, page) {
  const btn = document.getElementById(`run-from-${name}`);
  const productKey = document.getElementById(`run-product-${name}`).value;
  delete state.runResults[name];
  btn.disabled = true;

  try {
    const { task_id } = await apiPost(`/api/agent-pages/pages/${name}/run-from`, { product_key: productKey });
    state.runResults[name] = { status: "running", logs: "" };
    renderRunResult(name, page);

    state.runPolling[name] = setInterval(async () => {
      let rec;
      try {
        rec = await apiGet(`/api/agent-pages/tasks/${task_id}`);
      } catch (err) {
        return; // transient network blip — keep polling
      }
      state.runResults[name] = rec;
      renderRunResult(name, page);

      if (rec.status === "done" || rec.status === "error") {
        clearInterval(state.runPolling[name]);
        delete state.runPolling[name];
        const liveBtn = document.getElementById(`run-from-${name}`);
        if (liveBtn) liveBtn.disabled = false;
        if (rec.status === "done") await refreshAll();
      }
    }, 1500);
  } catch (err) {
    toast("Run failed: " + err.message, "error");
    btn.disabled = false;
  }
}

function renderRunResult(name, page) {
  const logsEl = document.getElementById(`run-logs-${name}`);
  const resultEl = document.getElementById(`run-result-${name}`);
  if (!logsEl || !resultEl) return; // user navigated away from this subtab

  const rec = state.runResults[name];
  if (!rec) {
    logsEl.innerHTML = "";
    resultEl.innerHTML = "";
    return;
  }

  if (rec.status === "running") {
    logsEl.innerHTML = `<div class="section"><h3>Console logs</h3><pre style="max-height:300px">${escapeHtml(rec.logs || "starting…")}</pre></div>`;
    resultEl.innerHTML = `<p class="caption">↻ Running ${escapeHtml(name)} + downstream agents…</p>`;
    return;
  }

  if (rec.status === "error") {
    logsEl.innerHTML = `<div class="section"><h3>Console logs</h3><pre style="max-height:300px">${escapeHtml(rec.logs || "")}</pre></div>`;
    resultEl.innerHTML = `<p style="color:var(--bad)">❌ Run failed: ${escapeHtml(rec.error || "unknown error")}</p>`;
    return;
  }

  logsEl.innerHTML = "";

  const status = rec.run_status || "?";
  const icon = RUN_STATUS_ICON[status] || "↻";
  let html = `<p style="color:var(--good)">${icon} Run complete — <b>${escapeHtml(status)}</b> · trace: <code>${escapeHtml((rec.trace_id || "").slice(0, 20))}…</code></p>`;

  const evalResults = rec.eval_results || {};
  const rows = [];
  for (const [stage, ev] of Object.entries(evalResults)) {
    if (ev && typeof ev === "object" && ev.scores && Object.keys(ev.scores).length) {
      rows.push({ stage, status: ev.status || "—", avg: avgScore(ev.scores), scores: fmtScores(ev.scores) });
    }
  }
  if (rows.length) {
    html += `<h3>Stage scores</h3><table><thead><tr><th>Stage</th><th>Status</th><th>Avg</th><th>Scores</th></tr></thead><tbody>`;
    for (const r of rows) {
      html += `<tr><td>${escapeHtml(r.stage)}</td><td>${escapeHtml(r.status)}</td><td>${r.avg === null ? "—" : r.avg.toFixed(3)}</td><td>${escapeHtml(r.scores)}</td></tr>`;
    }
    html += `</tbody></table>`;
  }

  const final = rec.final_brief || {};
  if (final && Object.keys(final).length) {
    const caveats = final.caveats || [];
    html += `<details><summary>Final brief — executive summary &amp; recommendation</summary>
      <p><b>Summary:</b> ${escapeHtml(final.executive_summary || "—")}</p>
      <p><b>Recommendation:</b> ${escapeHtml(final.recommendation || "—")}</p>
      ${caveats.length ? `<p><b>Caveats:</b> ${caveats.map((c) => escapeHtml(c)).join(" • ")}</p>` : ""}
    </details>`;
  }

  const warnings = rec.quality_warnings || [];
  if (warnings.length) {
    html += `<details><summary>${warnings.length} quality warning(s)</summary>`;
    for (const w of warnings) {
      const below = w.scores_below_threshold || {};
      const belowStr = Object.entries(below).map(([k, v]) => `${k}=${v.toFixed(2)}`).join(", ");
      html += `<p style="color:var(--warn)">Stage <code>${escapeHtml(w.stage)}</code> iter ${w.iteration}: ${escapeHtml(belowStr)}</p>`;
    }
    html += `</details>`;
  }

  html += `<details><summary>Console logs</summary><pre style="max-height:300px">${escapeHtml(rec.logs || "")}</pre></details>`;

  if (status === "pass" && page) {
    html += `<div class="section">
      <p>Run passed — promote this agent's HEAD prompt to the Image Registry?</p>
      <button id="run-promote-${name}">Promote ${escapeHtml(name)} → Image Registry</button>
    </div>`;
  }

  resultEl.innerHTML = html;

  if (status === "pass" && page) {
    const promoteBtn = document.getElementById(`run-promote-${name}`);
    promoteBtn.addEventListener("click", () => runAction(promoteBtn, async () => {
      const updated = await apiPost(`/api/agent-pages/pages/${name}/promote`, {});
      toast(`Promoted ${name} → ${updated.image_version}`, "success");
      delete state.runResults[name];
      await refreshAll();
    }));
  }
}

// ── Image Registry tab ───────────────────────────────────────────────────────

async function renderRegistry() {
  const content = document.getElementById("registry-content");
  content.innerHTML = `<p class="caption">Loading…</p>`;
  try {
    state.images = await apiGet("/api/agent-pages/registry/images");
  } catch (err) {
    content.innerHTML = `<p style="color:var(--bad)">Failed to load image registry: ${escapeHtml(err.message)}</p>`;
    return;
  }
  renderRegistryContent();
}

function renderRegistryContent() {
  const content = document.getElementById("registry-content");
  const images = state.images;

  if (!images.length) {
    content.innerHTML = `<p class="empty">No images tagged yet. Promote an agent page to create the first entry.</p>`;
    return;
  }

  const agents = [...new Set(images.map((r) => r.agent_name))].sort();
  if (state.registryFilter === null) {
    state.registryFilter = new Set(agents);
  }
  const filtered = images.filter((r) => state.registryFilter.has(r.agent_name));

  let html = `<div class="section">
    <h3>Filter by agent</h3>
    <div style="display:flex;flex-wrap:wrap;gap:14px">
      ${agents.map((a) => `<label style="display:flex;align-items:center;gap:6px;font-size:0.82rem;color:var(--text);margin-bottom:0">
        <input type="checkbox" class="reg-filter-cb" value="${escapeHtml(a)}" ${state.registryFilter.has(a) ? "checked" : ""}> ${escapeHtml(a)}
      </label>`).join("")}
    </div>
  </div>`;

  html += `<table><thead><tr>
    <th>Agent</th><th>Version</th><th>Tagged</th><th>Iter #</th><th>Avg Score</th><th>Improvements</th><th>Description</th><th>Image ID</th>
  </tr></thead><tbody>`;
  for (const rec of filtered) {
    html += `<tr>
      <td>${escapeHtml(rec.agent_name)}</td>
      <td>${escapeHtml(rec.version)}</td>
      <td>${fmtTime(rec.tagged_at)}</td>
      <td>${rec.iter_num}</td>
      <td>${fmtAvg(rec.scores)}</td>
      <td>${rec.improvements.length}</td>
      <td>${escapeHtml((rec.description || "").slice(0, 100))}</td>
      <td><code>${escapeHtml(rec.image_id.slice(0, 8))}…</code></td>
    </tr>`;
  }
  html += `</tbody></table>`;

  html += `<div class="section">
    <h3>Rollback</h3>
    <div class="row">
      <input type="text" id="reg-rollback-id" placeholder="Paste full image_id here…">
      <button id="reg-rollback-btn" disabled>Rollback to this image</button>
    </div>
  </div>`;

  html += `<div class="section"><h3>Detail</h3>`;
  for (const rec of filtered) {
    html += `<details>
      <summary>${escapeHtml(rec.agent_name)} <code>${escapeHtml(rec.version)}</code> — ${escapeHtml(rec.tagged_at.slice(0, 10))}</summary>
      <p><b>Image ID:</b> <code>${escapeHtml(rec.image_id)}</code></p>
      <div class="row">
        <div>
          <p><b>Iter promoted:</b> ${rec.iter_num}</p>
          ${Object.entries(rec.scores || {}).map(([m, v]) => `<p>${escapeHtml(m)}: <code>${v.toFixed(3)}</code></p>`).join("")}
        </div>
        <div>
          <p><b>Description:</b> ${escapeHtml(rec.description)}</p>
          ${rec.improvements.length ? `<p><b>Improvements:</b></p><ul class="tight">${rec.improvements.map((i) => `<li>${escapeHtml(i.slice(0, 150))}</li>`).join("")}</ul>` : ""}
        </div>
      </div>
      <details><summary>Prompt snapshot</summary><pre>${escapeHtml(rec.prompt_snapshot || "(empty)")}</pre></details>
      <button class="small rollback-image-btn" data-image-id="${escapeHtml(rec.image_id)}" data-agent="${escapeHtml(rec.agent_name)}" data-version="${escapeHtml(rec.version)}">Rollback ${escapeHtml(rec.agent_name)} to ${escapeHtml(rec.version)}</button>
    </details>`;
  }
  html += `</div>`;

  content.innerHTML = html;

  content.querySelectorAll(".reg-filter-cb").forEach((cb) => {
    cb.addEventListener("change", () => {
      if (cb.checked) state.registryFilter.add(cb.value);
      else state.registryFilter.delete(cb.value);
      renderRegistryContent();
    });
  });

  const rbInput = document.getElementById("reg-rollback-id");
  const rbBtn = document.getElementById("reg-rollback-btn");
  rbInput.addEventListener("input", () => { rbBtn.disabled = !rbInput.value.trim(); });
  rbBtn.addEventListener("click", () => runAction(rbBtn, async () => {
    const page = await apiPost("/api/agent-pages/registry/rollback", { image_id: rbInput.value.trim() });
    toast(`Rolled back ${page.agent_name} — new iteration created, scores pending next pipeline run.`, "success");
    await refreshAll();
    await renderRegistry();
  }));

  content.querySelectorAll(".rollback-image-btn").forEach((btn) => {
    btn.addEventListener("click", () => runAction(btn, async () => {
      const page = await apiPost("/api/agent-pages/registry/rollback", { image_id: btn.dataset.imageId });
      toast(`Rolled back ${page.agent_name} to ${btn.dataset.version} — new iteration created, scores pending.`, "success");
      await refreshAll();
      await renderRegistry();
    }));
  });
}

// ── Run History tab ──────────────────────────────────────────────────────────

async function renderRunHistory() {
  const content = document.getElementById("runs-content");
  content.innerHTML = `<p class="caption">Loading…</p>`;
  try {
    state.runs = await apiGet("/api/agent-pages/runs");
  } catch (err) {
    content.innerHTML = `<p style="color:var(--bad)">Failed to load run history: ${escapeHtml(err.message)}</p>`;
    return;
  }

  const runs = state.runs;
  if (!runs.length) {
    content.innerHTML = `<p class="empty">No pipeline runs recorded yet.</p>`;
    return;
  }

  let html = `<table><thead><tr>
    <th>Run ID</th><th>Time</th><th>Mode</th><th>Product</th><th>Status</th><th>Stages</th><th>Trace ID</th>
  </tr></thead><tbody>`;
  for (const run of runs) {
    const icon = RUN_STATUS_ICON[run.status] || "?";
    html += `<tr>
      <td><code>${escapeHtml(run.run_id.slice(0, 12))}…</code></td>
      <td>${fmtTime(run.timestamp)}</td>
      <td>${escapeHtml(run.mode)}</td>
      <td>${escapeHtml(run.product_name)}</td>
      <td>${icon} ${escapeHtml(run.status)}</td>
      <td>${Object.keys(run.stage_scores || {}).length}</td>
      <td>${run.trace_id ? `<code>${escapeHtml(run.trace_id.slice(0, 12))}…</code>` : "—"}</td>
    </tr>`;
  }
  html += `</tbody></table>`;

  html += `<div class="section"><h3>Run detail</h3>`;
  for (const run of runs.slice(0, 10)) {
    const icon = RUN_STATUS_ICON[run.status] || "?";
    const stageRows = Object.entries(run.stage_scores || {}).map(([stage, scores]) => {
      const avg = avgScore(scores);
      return `<p>- <code>${escapeHtml(stage)}</code>: avg=${avg === null ? "—" : avg.toFixed(3)} (${escapeHtml(fmtScores(scores))})</p>`;
    }).join("") || '<p class="empty">none</p>';
    const versionRows = Object.entries(run.active_image_versions || {}).map(([agent, ver]) =>
      `<p>${escapeHtml(agent)}: <code>${escapeHtml(ver)}</code></p>`
    ).join("") || '<p class="empty">none</p>';

    html += `<details>
      <summary>${icon} ${fmtTime(run.timestamp)} · ${escapeHtml(run.product_name)} · ${escapeHtml(run.mode)} · ${escapeHtml(run.run_id.slice(0, 12))}…</summary>
      <p><b>Trace ID:</b> <code>${escapeHtml(run.trace_id || "—")}</code></p>
      <div class="row">
        <div><p><b>Stage scores:</b></p>${stageRows}</div>
        <div><p><b>Active image versions:</b></p>${versionRows}</div>
      </div>
    </details>`;
  }
  html += `</div>`;

  content.innerHTML = html;
}
