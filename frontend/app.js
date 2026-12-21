/* Basalt Studio — Frontend Workspace & Live Preview Controller */

const state = {
  settings: null,
  status: null,
  conversations: [],
  activeConvId: null,
  activeConv: null,
  artifacts: [],
  activeArtifactId: null,
  previewOpen: false,
  previewExpanded: false,
  previewTab: "render", // render | code | console
  previewUrlMode: false,
  previewCustomUrl: "",
  previewIsDashboard: false,
  statusPollTimer: null,
  consoleLogs: [],
  consoleErrors: 0,
  attachments: [], // [{ name, data_url }]
  streaming: false,
  abortController: null,
  logsOpen: false,
  lastLogSeq: 0,
  searchQuery: "",
  hubOpen: false,
  hubTab: "browse",
  hubCatalog: [],
  hubSelectedRepo: null,
  hubSelectedModel: null,
  hubPacks: [],
  hubLoadingPacks: false,
  hubPacksError: "",
  downloads: [],
  completedNotified: new Set(),
  engineInfo: null,
  engineModalOpen: false,
  engineBannerDismissed: false,
  engineJobPollTimer: null,
  apiConn: null,
  apiTab: "openai",
  apiKeyVisible: false,
};

// ---------- Helpers ----------
const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(message, kind = "info") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  $("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      detail = j.detail || j.message || detail;
    } catch {}
    throw new Error(detail);
  }
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) return res.json();
  return res.text();
}

function inferKindFromLang(lang, code) {
  const l = (lang || "").toLowerCase().trim();
  if (l === "html" || l === "htm") return "html";
  if (l === "svg") return "svg";
  if (l === "mermaid" || l === "mmd") return "mermaid";
  if (l === "jsx" || l === "tsx" || l === "react") return "react";
  if (l === "md" || l === "markdown") return "markdown";
  if (/<!doctype\s+html|<html[\s>]/i.test(code)) return "html";
  if (/^\s*<svg[\s>]/i.test(code)) return "svg";
  return "code";
}

function artifactIcon(kind) {
  switch (kind) {
    case "html": return "🌐";
    case "react": return "⚛️";
    case "svg": return "✨";
    case "mermaid": return "🗺️";
    case "markdown": return "📄";
    default: return "💻";
  }
}

function formatTimeAgo(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return d.toLocaleDateString();
}

// Configure marked
if (window.marked) {
  marked.setOptions({ breaks: true, gfm: true });
}

// Render markdown into container with rich code headers (Preview / Copy / Download)
function renderMarkdownInto(container, markdownText, messageId) {
  const html = window.marked ? marked.parse(markdownText || "") : `<pre>${escapeHtml(markdownText)}</pre>`;
  container.innerHTML = html;

  container.querySelectorAll("pre").forEach((pre, idx) => {
    const codeEl = pre.querySelector("code");
    if (!codeEl) return;
    const rawCode = codeEl.textContent || "";
    const clsMatch = (codeEl.className || "").match(/language-([a-zA-Z0-9_+-]+)/);
    const lang = clsMatch ? clsMatch[1] : "";
    const kind = inferKindFromLang(lang, rawCode);

    if (window.hljs) {
      try { hljs.highlightElement(codeEl); } catch {}
    }

    const wrap = document.createElement("div");
    wrap.className = "code-block-wrap";

    const header = document.createElement("div");
    header.className = "code-block-header";
    header.innerHTML = `
      <span class="code-block-lang">${escapeHtml(lang || kind || "text")}</span>
      <div class="code-block-btns">
        <button class="code-mini-btn preview-btn" data-act="preview">▶ Preview</button>
        <button class="code-mini-btn" data-act="copy">Copy</button>
        <button class="code-mini-btn" data-act="download">Download</button>
      </div>
    `;

    header.querySelector('[data-act="copy"]').addEventListener("click", async (e) => {
      await navigator.clipboard.writeText(rawCode);
      e.target.textContent = "Copied!";
      setTimeout(() => (e.target.textContent = "Copy"), 1400);
    });

    header.querySelector('[data-act="download"]').addEventListener("click", () => {
      const ext = { html: "html", svg: "svg", mermaid: "mmd", markdown: "md", react: "jsx" }[kind] || lang || "txt";
      downloadTextFile(rawCode, `snippet-${idx + 1}.${ext}`);
    });

    header.querySelector('[data-act="preview"]').addEventListener("click", async () => {
      await previewCodeSnippet(rawCode, lang, kind, messageId, idx + 1);
    });

    pre.parentNode.insertBefore(wrap, pre);
    wrap.appendChild(header);
    wrap.appendChild(pre);
  });
}

function downloadTextFile(content, filename) {
  const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

// ---------- Basalt Status & Engine Control ----------
async function refreshStatus() {
  try {
    const st = await api("/api/basalt/status");
    const wasOffline = state.status && !state.status.online;
    state.status = st;
    renderEngineStatus(st);
    // If user opened the built-in Basalt Dashboard while offline and Basalt just came online, auto-reload it!
    if (wasOffline && st.online && state.previewOpen && state.previewIsDashboard) {
      openBasaltDashboard(false);
    }
  } catch (err) {
    console.error("status poll failed:", err);
  }
}

function scheduleStatusPoll() {
  if (state.statusPollTimer) clearTimeout(state.statusPollTimer);
  const liveState = state.status?.telemetry?.live_state || state.status?.state || "offline";
  const fast = state.streaming || liveState === "generating" || liveState === "reading" || liveState === "loading" || liveState === "starting";
  state.statusPollTimer = setTimeout(async () => {
    await refreshStatus();
    scheduleStatusPoll();
  }, fast ? 750 : 2500);
}

function formatRate(val) {
  if (typeof val !== "number" || !Number.isFinite(val) || val <= 0) return "—";
  if (val >= 1000) return `${Math.round(val).toLocaleString()} t/s`;
  return `${val.toFixed(1)} t/s`;
}

function renderLiveStatsPill(st) {
  const pill = $("btn-live-stats");
  const dot = $("stats-dot");
  const decWrap = $("stat-dec-wrap");
  const preWrap = $("stat-pre-wrap");
  const decVal = $("stat-dec-val");
  const preVal = $("stat-pre-val");
  if (!pill) return;

  const tel = st.telemetry || {};
  dot.className = `status-dot ${st.state || "offline"}`;

  decVal.textContent = formatRate(tel.decode_tok_s);
  preVal.textContent = formatRate(tel.prefill_tok_s);

  decWrap.classList.toggle("live-dec", Boolean(tel.decode_live));
  preWrap.classList.toggle("live-pre", Boolean(tel.prefill_live));
  pill.classList.toggle("active-dec", Boolean(tel.decode_live));
  pill.classList.toggle("active-pre", Boolean(tel.prefill_live));

  const tips = [];
  if (!st.online) {
    tips.push("Basalt is offline — click to open Dashboard");
  } else {
    tips.push(`State: ${tel.live_state || st.state}`);
    if (tel.decode_tok_s) tips.push(`Decode: ${formatRate(tel.decode_tok_s)}${tel.decode_live ? " (live)" : " (last)"}`);
    if (tel.prefill_tok_s) tips.push(`Prefill: ${formatRate(tel.prefill_tok_s)}${tel.prefill_live ? " (live)" : " (last)"}`);
    if (tel.best_decode_tok_s) tips.push(`Best decode: ${formatRate(tel.best_decode_tok_s)}`);
    if (tel.best_prefill_tok_s) tips.push(`Best prefill: ${formatRate(tel.best_prefill_tok_s)}`);
    if (tel.slots_total) tips.push(`Slots: ${tel.slots_active || 0}/${tel.slots_total} active`);
    tips.push("Click to open built-in Basalt Dashboard inside app");
  }
  pill.title = tips.join("\n");
}

function renderEngineStatus(st) {
  const dot = $("engine-dot");
  const txt = $("engine-status-text");
  const modelLbl = $("engine-model-label");
  const btn = $("btn-engine-toggle");
  const sleepBtn = $("btn-engine-sleep");
  const speedBadge = $("engine-speed-badge");
  const offlineBanner = $("offline-banner");

  dot.className = `status-dot ${st.state || "offline"}`;

  let statusLabel = "Offline";
  if (st.state === "ready") statusLabel = "Ready";
  else if (st.state === "loading") {
    statusLabel = st.load_percent != null ? `Loading ${Math.round(st.load_percent)}%` : "Loading...";
  } else if (st.state === "starting") statusLabel = "Starting...";
  else if (st.state === "sleeping") statusLabel = "Sleeping";
  else if (st.state === "paused") statusLabel = "Paused";
  txt.textContent = statusLabel;

  const activeName = st.active_model || (st.started_model ? st.started_model.split(/[\\/]/).pop() : "");
  modelLbl.textContent = activeName || "No model loaded";
  modelLbl.title = activeName || "";

  // Live speed if reported
  const liveTok = st.metrics?.live?.tok_s;
  if (st.online && typeof liveTok === "number" && liveTok > 0) {
    speedBadge.textContent = `${liveTok.toFixed(1)} t/s`;
    speedBadge.classList.remove("hidden");
  } else {
    speedBadge.classList.add("hidden");
  }

  // Start / Stop button
  if (st.managed) {
    btn.textContent = "Stop Basalt";
    btn.classList.add("stop");
  } else if (st.online) {
    btn.textContent = "Connected (External)";
    btn.classList.remove("stop");
  } else {
    btn.textContent = "Start Basalt";
    btn.classList.remove("stop");
  }

  sleepBtn.disabled = !st.online;
  sleepBtn.title = st.state === "sleeping" ? "Wake GPU" : "Sleep GPU";

  // Welcome screen offline / not-installed banner
  if (!st.online && !st.managed) {
    offlineBanner.classList.remove("hidden");
    const installed = state.engineInfo ? state.engineInfo.installed : true;
    const bannerBtn = $("btn-banner-start");
    if (!installed) {
      offlineBanner.querySelector("strong").textContent = "Basalt engine is not installed yet";
      const lat = state.engineInfo?.latest_version ? ` (${state.engineInfo.latest_version})` : "";
      $("offline-banner-sub").textContent = `Click to install Basalt${lat} automatically — no manual GitHub setup required.`;
      bannerBtn.textContent = `Install Basalt${lat}`;
      bannerBtn.dataset.mode = "install";
    } else if ((st.local_models || []).length === 0) {
      offlineBanner.querySelector("strong").textContent = "No .basalt models downloaded yet";
      $("offline-banner-sub").textContent = "Open the Model Hub to download Qwen4, Mistral 5 Nano, Gemma 4, or Muse Glimmer 1.5.";
      bannerBtn.textContent = "Download a Model";
      bannerBtn.dataset.mode = "hub";
    } else {
      offlineBanner.querySelector("strong").textContent = "Basalt engine is currently offline";
      const sel = state.settings?.selected_model_path?.split(/[\\/]/).pop() || (st.local_models[0]?.filename) || "your model";
      $("offline-banner-sub").textContent = `Ready to launch ${sel} on ${st.base_url}`;
      bannerBtn.textContent = "Start Basalt Now";
      bannerBtn.dataset.mode = "start";
    }
  } else {
    offlineBanner.classList.add("hidden");
  }

  // Logs PID badge
  $("logs-pid").textContent = st.pid ? `PID ${st.pid}` : (st.online ? "External process" : "Stopped");

  // Populate Model Picker Dropdown
  populateModelDropdown(st);
  // Update topbar live decode/prefill telemetry pill
  renderLiveStatsPill(st);
}

function populateModelDropdown(st) {
  const select = $("model-select");
  const prevVal = select.value;
  const localModels = st.local_models || [];
  const selectedSaved = (state.settings?.selected_model_path || "").toLowerCase();

  // Avoid disturbing user if options haven't changed
  const signature = JSON.stringify(localModels.map((m) => m.path)) + "|" + (st.active_model || "");
  if (select.dataset.sig === signature) return;
  select.dataset.sig = signature;

  select.innerHTML = "";
  if (localModels.length === 0) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "No .basalt models found (configure in Settings)";
    select.appendChild(opt);
    return;
  }

  localModels.forEach((m) => {
    const opt = document.createElement("option");
    opt.value = m.path;
    const isLoaded = st.online && st.active_model && (
      m.name.toLowerCase() === st.active_model.toLowerCase() ||
      m.filename.toLowerCase() === st.active_model.toLowerCase()
    );
    opt.textContent = `${isLoaded ? "● " : ""}${m.name} (${m.size_gib} GiB)`;
    if (m.path.toLowerCase() === selectedSaved || (prevVal && m.path === prevVal)) {
      opt.selected = true;
    }
    select.appendChild(opt);
  });
}

async function startBasalt(modelPath = null) {
  const target = modelPath || $("model-select").value || state.settings?.selected_model_path;
  if (!target) {
    toast("No .basalt model selected. Add a models folder in Settings.", "error");
    openSettingsModal();
    return;
  }
  try {
    toast("Starting Basalt server...", "info");
    const res = await api("/api/basalt/start", {
      method: "POST",
      body: JSON.stringify({ model_path: target }),
    });
    toast(`Basalt launching (PID ${res.pid}). Loading weights...`, "success");
    openLogsDrawer();
    await refreshStatus();
  } catch (err) {
    toast(`Failed to start Basalt: ${err.message}`, "error");
  }
}

async function stopBasalt() {
  try {
    await api("/api/basalt/stop", { method: "POST" });
    toast("Basalt server stopped.", "info");
    await refreshStatus();
  } catch (err) {
    toast(`Stop error: ${err.message}`, "error");
  }
}

// ---------- Conversations ----------
async function loadConversations() {
  const q = encodeURIComponent(state.searchQuery || "");
  const data = await api(`/api/conversations?q=${q}`);
  state.conversations = data.conversations || [];
  renderConversationList();
}

function renderConversationList() {
  const list = $("conversation-list");
  list.innerHTML = "";
  if (state.conversations.length === 0) {
    list.innerHTML = `<div style="padding:18px 12px;color:var(--text-muted);font-size:12px;text-align:center;">No conversations yet</div>`;
    return;
  }

  const pinned = state.conversations.filter((c) => c.pinned);
  const recent = state.conversations.filter((c) => !c.pinned);

  const renderGroup = (label, items) => {
    if (!items.length) return;
    const lbl = document.createElement("div");
    lbl.className = "conv-section-label";
    lbl.textContent = label;
    list.appendChild(lbl);

    items.forEach((c) => {
      const el = document.createElement("div");
      el.className = `conv-item ${c.id === state.activeConvId ? "active" : ""}`;
      el.innerHTML = `
        <div class="conv-item-main">
          <div class="conv-item-title">${escapeHtml(c.title)}</div>
          <div class="conv-item-meta">
            <span>${formatTimeAgo(c.updated_at)}</span>
            ${c.artifact_count > 0 ? `<span class="conv-art-tag">${c.artifact_count} preview${c.artifact_count > 1 ? "s" : ""}</span>` : ""}
          </div>
        </div>
        <div class="conv-item-actions">
          <button class="conv-action-btn" data-act="pin" title="${c.pinned ? "Unpin" : "Pin"}">${c.pinned ? "★" : "☆"}</button>
          <button class="conv-action-btn" data-act="rename" title="Rename">✎</button>
          <button class="conv-action-btn" data-act="export" title="Export Markdown">↓</button>
          <button class="conv-action-btn danger" data-act="delete" title="Delete">✕</button>
        </div>
      `;

      el.addEventListener("click", (e) => {
        if (e.target.closest(".conv-action-btn")) return;
        selectConversation(c.id);
      });

      el.querySelector('[data-act="pin"]').addEventListener("click", async (e) => {
        e.stopPropagation();
        await api(`/api/conversations/${c.id}`, {
          method: "PATCH",
          body: JSON.stringify({ pinned: !c.pinned }),
        });
        await loadConversations();
      });

      el.querySelector('[data-act="rename"]').addEventListener("click", async (e) => {
        e.stopPropagation();
        const next = prompt("Rename conversation:", c.title);
        if (next && next.trim()) {
          await api(`/api/conversations/${c.id}`, {
            method: "PATCH",
            body: JSON.stringify({ title: next.trim() }),
          });
          await loadConversations();
        }
      });

      el.querySelector('[data-act="export"]').addEventListener("click", async (e) => {
        e.stopPropagation();
        const md = await api(`/api/conversations/${c.id}/export`);
        downloadTextFile(md, `${c.title.replace(/[^a-z0-9-_]+/gi, "_")}.md`);
      });

      el.querySelector('[data-act="delete"]').addEventListener("click", async (e) => {
        e.stopPropagation();
        if (!confirm(`Delete "${c.title}"?`)) return;
        await api(`/api/conversations/${c.id}`, { method: "DELETE" });
        if (state.activeConvId === c.id) {
          state.activeConvId = null;
          state.activeConv = null;
          state.artifacts = [];
          state.activeArtifactId = null;
          renderMessages();
          renderArtifactSelector();
        }
        await loadConversations();
      });

      list.appendChild(el);
    });
  };

  renderGroup("Pinned", pinned);
  renderGroup("Recent", recent);
}

async function createNewConversation(selectIt = true) {
  const model = state.status?.active_model || "";
  const conv = await api("/api/conversations", {
    method: "POST",
    body: JSON.stringify({ title: "New Chat", model }),
  });
  await loadConversations();
  if (selectIt) {
    await selectConversation(conv.id);
  }
  return conv;
}

async function selectConversation(convId) {
  const conv = await api(`/api/conversations/${convId}`);
  state.activeConvId = conv.id;
  state.activeConv = conv;
  state.artifacts = (conv.artifacts || []).map((a) => ({
    ...a,
    preview_url: `/preview/${a.id}/`,
  }));
  $("input-system-prompt").value = conv.system_prompt || state.settings?.default_system_prompt || "";

  renderConversationList();
  renderMessages();
  renderArtifactSelector();

  if (state.artifacts.length > 0 && state.previewOpen) {
    openArtifact(state.artifacts[state.artifacts.length - 1].id, false);
  } else if (state.artifacts.length === 0 && !state.previewUrlMode) {
    clearPreviewDisplay();
  }
}

// ---------- Message Rendering ----------
function renderMessages() {
  const list = $("messages-list");
  const empty = $("empty-state");
  const msgs = state.activeConv?.messages || [];

  if (msgs.length === 0) {
    empty.classList.remove("hidden");
    list.innerHTML = "";
    return;
  }

  empty.classList.add("hidden");
  list.innerHTML = "";
  msgs.forEach((m) => {
    list.appendChild(createMessageNode(m));
  });
  scrollToBottom();
}

function createMessageNode(m) {
  const wrap = document.createElement("div");
  wrap.className = `msg msg-${m.role}`;
  wrap.dataset.msgId = m.id;

  if (m.role === "user") {
    const bubble = document.createElement("div");
    bubble.className = "msg-user-bubble";
    if (m.attachments && m.attachments.length > 0) {
      const imgs = document.createElement("div");
      imgs.className = "msg-user-images";
      m.attachments.forEach((att) => {
        if (att.data_url) {
          const img = document.createElement("img");
          img.src = att.data_url;
          img.alt = att.name || "attachment";
          imgs.appendChild(img);
        }
      });
      bubble.appendChild(imgs);
    }
    const textDiv = document.createElement("div");
    textDiv.textContent = m.content || "";
    bubble.appendChild(textDiv);
    wrap.appendChild(bubble);

    const footer = document.createElement("div");
    footer.className = "msg-footer";
    footer.innerHTML = `
      <div class="msg-footer-actions">
        <button class="code-mini-btn" data-act="copy">Copy</button>
        <button class="code-mini-btn" data-act="edit">Edit &amp; Resend</button>
      </div>
    `;
    footer.querySelector('[data-act="copy"]').addEventListener("click", () => {
      navigator.clipboard.writeText(m.content || "");
      toast("Copied", "info");
    });
    footer.querySelector('[data-act="edit"]').addEventListener("click", async () => {
      if (state.streaming) return;
      $("chat-input").value = m.content || "";
      autoResizeTextarea($("chat-input"));
      await api(`/api/conversations/${state.activeConvId}/messages/${m.id}`, { method: "DELETE" });
      await selectConversation(state.activeConvId);
      $("chat-input").focus();
    });
    wrap.appendChild(footer);
    return wrap;
  }

  // Assistant message
  const roleRow = document.createElement("div");
  roleRow.className = "msg-role-row";
  roleRow.innerHTML = `<span class="role-badge">B</span><span>${escapeHtml(m.stats?.model || state.status?.active_model || "Basalt")}</span>`;
  wrap.appendChild(roleRow);

  // Thinking box
  const thinkBox = document.createElement("div");
  thinkBox.className = `thinking-box ${m.reasoning_content ? "collapsed" : "hidden"}`;
  thinkBox.innerHTML = `
    <button class="thinking-toggle">
      <span class="thinking-label">💭 Reasoning</span>
      <span class="thinking-chevron">Show</span>
    </button>
    <div class="thinking-content"></div>
  `;
  if (m.reasoning_content) {
    thinkBox.querySelector(".thinking-content").textContent = m.reasoning_content;
    thinkBox.querySelector(".thinking-label").textContent = `💭 Reasoning (${m.reasoning_content.length.toLocaleString()} chars)`;
  }
  thinkBox.querySelector(".thinking-toggle").addEventListener("click", () => {
    const collapsed = thinkBox.classList.toggle("collapsed");
    thinkBox.querySelector(".thinking-chevron").textContent = collapsed ? "Show" : "Hide";
  });
  wrap.appendChild(thinkBox);

  // Prompt prefill bar (visible only while prefilling)
  const prefillEl = document.createElement("div");
  prefillEl.className = "prefill-bar hidden";
  wrap.appendChild(prefillEl);

  // Markdown body
  const body = document.createElement("div");
  body.className = "msg-markdown";
  renderMarkdownInto(body, m.content || "", m.id);
  wrap.appendChild(body);

  // Artifact cards attached to this message
  const msgArtifacts = state.artifacts.filter((a) => a.message_id === m.id);
  const cardsContainer = document.createElement("div");
  cardsContainer.className = `artifact-cards ${msgArtifacts.length ? "" : "hidden"}`;
  renderArtifactCardsInto(cardsContainer, msgArtifacts);
  wrap.appendChild(cardsContainer);

  // Footer
  const footer = document.createElement("div");
  footer.className = "msg-footer";
  const statsSpan = document.createElement("span");
  statsSpan.className = "msg-stats";
  statsSpan.textContent = formatStats(m.stats);
  const actions = document.createElement("div");
  actions.className = "msg-footer-actions";
  actions.innerHTML = `
    <button class="code-mini-btn" data-act="copy">Copy</button>
    <button class="code-mini-btn" data-act="regen">Regenerate</button>
  `;
  actions.querySelector('[data-act="copy"]').addEventListener("click", () => {
    navigator.clipboard.writeText(m.content || "");
    toast("Copied response", "info");
  });
  actions.querySelector('[data-act="regen"]').addEventListener("click", async () => {
    if (state.streaming) return;
    await api(`/api/conversations/${state.activeConvId}/messages/${m.id}`, { method: "DELETE" });
    await selectConversation(state.activeConvId);
    await sendMessage({ regenerate: true });
  });
  footer.appendChild(statsSpan);
  footer.appendChild(actions);
  wrap.appendChild(footer);

  return wrap;
}

function renderArtifactCardsInto(container, arts) {
  container.innerHTML = "";
  if (!arts || !arts.length) {
    container.classList.add("hidden");
    return;
  }
  container.classList.remove("hidden");
  arts.forEach((a) => {
    const card = document.createElement("button");
    card.className = "artifact-card";
    card.innerHTML = `
      <div class="artifact-card-icon">${artifactIcon(a.kind)}</div>
      <div class="artifact-card-info">
        <div class="artifact-card-title">${escapeHtml(a.title)}</div>
        <div class="artifact-card-sub">${escapeHtml(a.kind.toUpperCase())} · Live Preview</div>
      </div>
      <span class="artifact-card-cta">Open →</span>
    `;
    card.addEventListener("click", () => openArtifact(a.id, true));
    container.appendChild(card);
  });
}

function formatStats(stats) {
  if (!stats || (!stats.tok_s && !stats.elapsed_s)) return "";
  const parts = [];
  if (stats.tok_s) parts.push(`${stats.tok_s} t/s`);
  if (stats.completion_tokens) parts.push(`${stats.completion_tokens} tok`);
  if (stats.elapsed_s) parts.push(`${stats.elapsed_s}s`);
  return parts.join(" · ");
}

function scrollToBottom() {
  const sc = $("messages-scroll");
  sc.scrollTop = sc.scrollHeight;
}

// ---------- Streaming Chat ----------
async function sendMessage({ promptOverride = null, regenerate = false } = {}) {
  if (state.streaming) {
    if (state.abortController) state.abortController.abort();
    return;
  }

  const input = $("chat-input");
  const text = promptOverride !== null ? promptOverride : input.value;
  if (!regenerate && !text.trim() && state.attachments.length === 0) return;

  if (!state.activeConvId) {
    await createNewConversation(true);
  }

  const sendAttachments = regenerate ? [] : [...state.attachments];
  if (!regenerate) {
    input.value = "";
    autoResizeTextarea(input);
    state.attachments = [];
    renderAttachmentsBar();
  }

  setStreamingUI(true);
  const controller = new AbortController();
  state.abortController = controller;

  // Hide welcome empty state immediately
  $("empty-state").classList.add("hidden");

  // Optimistic user bubble
  if (!regenerate) {
    const tempUser = {
      id: "temp_u_" + Date.now(),
      role: "user",
      content: text,
      attachments: sendAttachments,
    };
    $("messages-list").appendChild(createMessageNode(tempUser));
  }

  // Live assistant placeholder node
  const liveMsg = {
    id: "temp_a_" + Date.now(),
    role: "assistant",
    content: "",
    reasoning_content: "",
    stats: {},
  };
  const aNode = createMessageNode(liveMsg);
  $("messages-list").appendChild(aNode);
  scrollToBottom();

  const thinkBox = aNode.querySelector(".thinking-box");
  const thinkContent = thinkBox.querySelector(".thinking-content");
  const thinkLabel = thinkBox.querySelector(".thinking-label");
  const thinkChevron = thinkBox.querySelector(".thinking-chevron");
  const prefillEl = aNode.querySelector(".prefill-bar");
  const bodyEl = aNode.querySelector(".msg-markdown");
  const cardsEl = aNode.querySelector(".artifact-cards");
  const statsEl = aNode.querySelector(".msg-stats");

  let accReasoning = "";
  let accContent = "";
  let realAssistantId = liveMsg.id;
  let lastRenderT = 0;

  const flushMarkdown = (force = false) => {
    const now = performance.now();
    if (!force && now - lastRenderT < 60) return;
    lastRenderT = now;
    renderMarkdownInto(bodyEl, accContent, realAssistantId);
    scrollToBottom();
  };

  try {
    const payload = {
      content: text,
      attachments: sendAttachments,
      model: state.status?.active_model || undefined,
      temperature: parseFloat($("input-temp").value),
      top_p: parseFloat($("input-top-p").value),
      max_tokens: parseInt($("input-max-tokens").value, 10) || 16384,
      reasoning_effort: $("effort-select").value,
      system_prompt: $("input-system-prompt").value,
      regenerate,
    };

    const resp = await fetch(`/api/conversations/${state.activeConvId}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });

    if (!resp.ok) {
      throw new Error(`Server returned HTTP ${resp.status}`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop() || "";

      for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line.startsWith("data:")) continue;
        const jsonStr = line.slice(5).trim();
        if (!jsonStr) continue;
        let ev;
        try { ev = JSON.parse(jsonStr); } catch { continue; }

        if (ev.type === "meta") {
          realAssistantId = ev.assistant_id || realAssistantId;
          aNode.dataset.msgId = realAssistantId;
          loadConversations();
        } else if (ev.type === "prompt_progress") {
          const p = ev.progress || {};
          if (p.total && p.processed < p.total) {
            const pct = Math.round((p.processed / p.total) * 100);
            prefillEl.textContent = `Reading prompt: ${p.processed.toLocaleString()} / ${p.total.toLocaleString()} tokens (${pct}%)`;
            prefillEl.classList.remove("hidden");
          } else {
            prefillEl.classList.add("hidden");
          }
        } else if (ev.type === "reasoning") {
          prefillEl.classList.add("hidden");
          accReasoning += ev.delta;
          thinkBox.classList.remove("hidden", "collapsed");
          thinkChevron.textContent = "Hide";
          thinkLabel.textContent = `💭 Thinking... (${accReasoning.length.toLocaleString()} chars)`;
          thinkContent.textContent = accReasoning;
          thinkContent.scrollTop = thinkContent.scrollHeight;
          $("live-gen-status").textContent = "Thinking...";
          scrollToBottom();
        } else if (ev.type === "content") {
          prefillEl.classList.add("hidden");
          if (accReasoning && !thinkBox.classList.contains("collapsed")) {
            thinkBox.classList.add("collapsed");
            thinkChevron.textContent = "Show";
            thinkLabel.textContent = `💭 Reasoning (${accReasoning.length.toLocaleString()} chars)`;
          }
          accContent += ev.delta;
          $("live-gen-status").textContent = "Generating...";
          flushMarkdown(false);
        } else if (ev.type === "error") {
          prefillEl.classList.add("hidden");
          toast(ev.message || "Generation error", "error");
          accContent += `\n\n> **Error:** ${ev.message}`;
          flushMarkdown(true);
        } else if (ev.type === "done") {
          prefillEl.classList.add("hidden");
          flushMarkdown(true);
          statsEl.textContent = formatStats(ev.stats);
          if (ev.artifacts && ev.artifacts.length > 0) {
            ev.artifacts.forEach((a) => {
              state.artifacts.push(a);
            });
            renderArtifactCardsInto(cardsEl, ev.artifacts);
            renderArtifactSelector();
            const newest = ev.artifacts[ev.artifacts.length - 1];
            if (state.settings?.auto_open_preview !== false) {
              openArtifact(newest.id, true);
            }
          }
        }
      }
    }
  } catch (err) {
    if (err.name === "AbortError") {
      toast("Generation stopped", "info");
    } else {
      toast(err.message || "Chat failed", "error");
    }
  } finally {
    setStreamingUI(false);
    $("live-gen-status").textContent = "";
    state.abortController = null;
    if (state.activeConvId) {
      await loadConversations();
      // Sync state cleanly without jarring flash
      const fresh = await api(`/api/conversations/${state.activeConvId}`);
      state.activeConv = fresh;
      state.artifacts = (fresh.artifacts || []).map((a) => ({
        ...a,
        preview_url: `/preview/${a.id}/`,
      }));
      renderArtifactSelector();
    }
  }
}

function setStreamingUI(isStreaming) {
  state.streaming = isStreaming;
  const btn = $("btn-send");
  btn.classList.toggle("streaming", isStreaming);
  $("icon-send").classList.toggle("hidden", isStreaming);
  $("icon-stop").classList.toggle("hidden", !isStreaming);
  btn.title = isStreaming ? "Stop generating" : "Send message";
  scheduleStatusPoll();
}

// ---------- Built-in Preview Window / Browser ----------
function setPreviewOpen(open) {
  state.previewOpen = open;
  $("preview-pane").classList.toggle("hidden", !open);
  $("splitter").classList.toggle("hidden", !open);
  $("btn-toggle-preview").classList.toggle("active", open);
  if (!open) setPreviewExpanded(false);
}

function setPreviewExpanded(expanded) {
  state.previewExpanded = expanded;
  const ws = document.querySelector(".workspace");
  if (ws) ws.classList.toggle("preview-expanded", expanded);
  const btn = $("btn-preview-expand");
  if (btn) {
    btn.classList.toggle("active", expanded);
    btn.title = expanded ? "Restore split view" : "Expand preview full-width";
  }
}

function openBasaltDashboard(expandIfRequested = false) {
  state.previewUrlMode = true;
  state.previewIsDashboard = true;
  state.previewCustomUrl = "/basalt-ui/";
  state.activeArtifactId = null;
  setPreviewOpen(true);
  if (expandIfRequested) setPreviewExpanded(true);
  switchPreviewTab("render");

  $("preview-empty").classList.add("hidden");
  $("preview-frame-wrap").classList.remove("hidden");
  $("preview-iframe").src = `/basalt-ui/?t=${Date.now()}`;
  const baseUrl = state.status?.base_url || "http://127.0.0.1:9191";
  $("preview-url-input").value = `${baseUrl} (Basalt Dashboard)`;
}

function renderArtifactSelector() {
  const select = $("artifact-select");
  const pill = $("artifact-count-pill");

  if (state.artifacts.length > 0) {
    pill.textContent = String(state.artifacts.length);
    pill.classList.remove("hidden");
  } else {
    pill.classList.add("hidden");
  }

  select.innerHTML = "";
  if (state.artifacts.length === 0) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "No artifacts yet";
    select.appendChild(opt);
    return;
  }

  state.artifacts.forEach((a) => {
    const opt = document.createElement("option");
    opt.value = a.id;
    opt.textContent = `${artifactIcon(a.kind)} ${a.title}`;
    if (a.id === state.activeArtifactId) opt.selected = true;
    select.appendChild(opt);
  });
}

function clearPreviewDisplay() {
  state.activeArtifactId = null;
  state.previewUrlMode = false;
  $("preview-empty").classList.remove("hidden");
  $("preview-frame-wrap").classList.add("hidden");
  $("preview-iframe").src = "about:blank";
  $("preview-url-input").value = "";
  $("preview-code-editor").value = "";
  $("code-editor-meta").textContent = "No artifact selected";
}

function openArtifact(artifactId, forceOpenPane = true) {
  const art = state.artifacts.find((a) => a.id === artifactId);
  if (!art) return;
  state.activeArtifactId = art.id;
  state.previewUrlMode = false;
  state.previewIsDashboard = false;
  if (forceOpenPane) setPreviewOpen(true);

  resetPreviewConsole();
  renderArtifactSelector();

  const url = `${art.preview_url}?t=${Date.now()}`;
  $("preview-empty").classList.add("hidden");
  $("preview-frame-wrap").classList.remove("hidden");
  $("preview-iframe").src = url;
  $("preview-url-input").value = `preview://${art.title} (${art.kind})`;
  $("preview-code-editor").value = art.content || "";
  $("code-editor-meta").textContent = `${art.title} · ${art.kind.toUpperCase()}`;
  switchPreviewTab("render");
}

function openUrlInPreviewBrowser(rawUrl) {
  let url = (rawUrl || "").trim();
  if (!url) return;
  // Route Basalt server URLs cleanly through same-origin /basalt-ui/ proxy (bypasses frame-ancestors CSP + auto-auths)
  const basaltBase = (state.status?.base_url || "http://127.0.0.1:9191").replace(/\/+$/, "");
  if (url.startsWith(basaltBase) || url.includes("(Basalt Dashboard)")) {
    openBasaltDashboard(false);
    return;
  }
  if (!/^https?:\/\//i.test(url) && !url.startsWith("/")) {
    url = "http://" + url;
  }
  state.previewUrlMode = true;
  state.previewIsDashboard = false;
  state.previewCustomUrl = url;
  state.activeArtifactId = null;
  setPreviewOpen(true);
  switchPreviewTab("render");

  $("preview-empty").classList.add("hidden");
  $("preview-frame-wrap").classList.remove("hidden");
  $("preview-iframe").src = url;
  $("preview-url-input").value = url;
}

async function previewCodeSnippet(code, lang, kind, messageId, idx) {
  if (!state.activeConvId) {
    await createNewConversation(true);
  }
  try {
    const title = kind === "html" ? `HTML Preview #${idx}` :
                  kind === "svg" ? `SVG Graphic #${idx}` :
                  kind === "mermaid" ? `Mermaid Diagram #${idx}` :
                  kind === "react" ? `React Component #${idx}` :
                  `${(lang || "Code").toUpperCase()} Snippet #${idx}`;
    const saved = await api("/api/artifacts/render", {
      method: "POST",
      body: JSON.stringify({
        conversation_id: state.activeConvId,
        message_id: messageId || "manual",
        title,
        kind,
        language: lang || kind,
        content: code,
      }),
    });
    const existingIdx = state.artifacts.findIndex((a) => a.id === saved.id);
    if (existingIdx >= 0) state.artifacts[existingIdx] = saved;
    else state.artifacts.push(saved);
    openArtifact(saved.id, true);
  } catch (err) {
    toast(`Preview failed: ${err.message}`, "error");
  }
}

function switchPreviewTab(tab) {
  state.previewTab = tab;
  document.querySelectorAll(".preview-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  $("preview-render-view").classList.toggle("hidden", tab !== "render");
  $("preview-code-view").classList.toggle("hidden", tab !== "code");
  $("preview-console-view").classList.toggle("hidden", tab !== "console");
}

function resetPreviewConsole() {
  state.consoleLogs = [];
  state.consoleErrors = 0;
  $("preview-console-list").innerHTML = `<div style="color:var(--text-muted);font-size:12px;">No console output yet.</div>`;
  $("console-badge").classList.add("hidden");
}

function appendPreviewConsole(level, msg) {
  if (state.consoleLogs.length === 0) {
    $("preview-console-list").innerHTML = "";
  }
  state.consoleLogs.push({ level, msg });
  if (level === "error") {
    state.consoleErrors += 1;
    $("console-badge").textContent = String(state.consoleErrors);
    $("console-badge").classList.remove("hidden");
  }
  const el = document.createElement("div");
  el.className = `console-entry ${level}`;
  el.textContent = `[${level}] ${msg}`;
  $("preview-console-list").appendChild(el);
  $("preview-console-list").scrollTop = $("preview-console-list").scrollHeight;
}

window.addEventListener("message", (event) => {
  if (event.data && event.data.type === "basalt-preview-console") {
    appendPreviewConsole(event.data.level || "log", event.data.msg || "");
  } else if (event.data && event.data.type === "basalt-studio-start-engine") {
    startBasalt();
  }
});

// ---------- Attachments (Images for Vision) ----------
function addImageFiles(fileList) {
  Array.from(fileList).forEach((file) => {
    if (!file.type.startsWith("image/")) return;
    const reader = new FileReader();
    reader.onload = () => {
      state.attachments.push({ name: file.name, data_url: reader.result });
      renderAttachmentsBar();
    };
    reader.readAsDataURL(file);
  });
}

function renderAttachmentsBar() {
  const bar = $("attachments-bar");
  bar.innerHTML = "";
  if (state.attachments.length === 0) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  state.attachments.forEach((att, i) => {
    const chip = document.createElement("div");
    chip.className = "att-chip";
    chip.innerHTML = `<img src="${att.data_url}" alt="${escapeHtml(att.name)}" /><button class="att-remove" title="Remove">&times;</button>`;
    chip.querySelector(".att-remove").addEventListener("click", () => {
      state.attachments.splice(i, 1);
      renderAttachmentsBar();
    });
    bar.appendChild(chip);
  });
}

// ---------- Engine Logs Drawer ----------
function openLogsDrawer() {
  state.logsOpen = true;
  $("logs-drawer").classList.remove("hidden");
  pollLogs();
}

function closeLogsDrawer() {
  state.logsOpen = false;
  $("logs-drawer").classList.add("hidden");
}

async function pollLogs() {
  if (!state.logsOpen) return;
  try {
    const data = await api(`/api/basalt/logs?since=${state.lastLogSeq}`);
    const entries = data.logs || [];
    if (entries.length > 0) {
      const out = $("logs-output");
      entries.forEach((e) => {
        state.lastLogSeq = Math.max(state.lastLogSeq, e.seq);
        out.textContent += `[${e.stream}] ${e.line}\n`;
      });
      out.scrollTop = out.scrollHeight;
    }
  } catch {}
}

// ---------- Settings Modal ----------
async function loadSettings() {
  state.settings = await api("/api/settings");
  $("input-temp").value = state.settings.temperature ?? 0.7;
  $("val-temp").textContent = String(state.settings.temperature ?? 0.7);
  $("input-top-p").value = state.settings.top_p ?? 0.95;
  $("val-top-p").textContent = String(state.settings.top_p ?? 0.95);
  $("input-max-tokens").value = state.settings.max_tokens ?? 16384;
  $("effort-select").value = state.settings.reasoning_effort || "auto";
  $("input-system-prompt").value = state.settings.default_system_prompt || "";
}

function openSettingsModal() {
  const s = state.settings || {};
  $("set-basalt-bin").value = s.basalt_bin || "";
  $("set-basalt-root").value = s.basalt_root || "";
  $("set-models-dirs").value = (s.models_dirs || []).join("\n");
  $("set-host").value = s.host || "127.0.0.1";
  $("set-port").value = s.port || 9191;
  $("set-kv").value = s.kv ?? "int8";
  $("set-max-context").value = s.max_context ?? 266425;
  $("set-vision").value = s.vision ?? "dynamic";
  $("set-api-key-file").value = s.api_key_file || "";
  $("set-hf-token").value = s.hf_token || "";
  $("set-extra-args").value = s.extra_args || "";
  $("set-auto-preview").checked = s.auto_open_preview !== false;
  $("set-stop-on-exit").checked = s.stop_basalt_on_exit !== false;
  $("set-data-dir").textContent = s.data_dir || "data/";
  $("settings-modal").classList.remove("hidden");
}

async function saveSettingsModal() {
  const dirs = $("set-models-dirs").value
    .split(/\r?\n/)
    .map((x) => x.trim())
    .filter(Boolean);
  const patch = {
    basalt_bin: $("set-basalt-bin").value.trim(),
    basalt_root: $("set-basalt-root").value.trim(),
    models_dirs: dirs,
    host: $("set-host").value.trim() || "127.0.0.1",
    port: parseInt($("set-port").value, 10) || 9191,
    kv: $("set-kv").value,
    max_context: parseInt($("set-max-context").value, 10) || 0,
    vision: $("set-vision").value,
    api_key_file: $("set-api-key-file").value.trim(),
    hf_token: $("set-hf-token").value.trim(),
    extra_args: $("set-extra-args").value.trim(),
    auto_open_preview: $("set-auto-preview").checked,
    stop_basalt_on_exit: $("set-stop-on-exit").checked,
  };
  state.settings = await api("/api/settings", {
    method: "PUT",
    body: JSON.stringify(patch),
  });
  $("settings-modal").classList.add("hidden");
  $("model-select").dataset.sig = "";
  toast("Settings saved", "success");
  await refreshStatus();
}

// ---------- Model Hub & Hugging Face Downloader ----------
function formatBytesGiB(bytes) {
  if (!bytes || bytes <= 0) return "0.00 GiB";
  return `${(bytes / (1024 ** 3)).toFixed(2)} GiB`;
}

function formatEta(sec) {
  if (sec == null || sec < 0) return "";
  if (sec < 60) return `${sec}s left`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  if (m < 60) return `${m}m ${s}s left`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m left`;
}

function formatContext(ctx) {
  if (!ctx) return "";
  if (ctx >= 1000000) return "1M ctx";
  return `${Math.round(ctx / 1024)}K ctx`;
}

async function openHubModal(initialTab = "browse") {
  state.hubOpen = true;
  $("hub-modal").classList.remove("hidden");
  switchHubTab(initialTab);
  await loadHubCatalog();
  await pollDownloads();
  renderInstalledTab();
  if (!state.hubSelectedRepo && state.hubCatalog.length > 0) {
    selectHubModel(state.hubCatalog[0]);
  }
}

function closeHubModal() {
  state.hubOpen = false;
  $("hub-modal").classList.add("hidden");
}

function switchHubTab(tab) {
  state.hubTab = tab;
  document.querySelectorAll("[data-hub-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.hubTab === tab);
  });
  $("hub-tab-browse").classList.toggle("hidden", tab !== "browse");
  $("hub-tab-installed").classList.toggle("hidden", tab !== "installed");
  $("hub-tab-downloads").classList.toggle("hidden", tab !== "downloads");
  if (tab === "installed") renderInstalledTab();
  if (tab === "downloads") renderDownloadsTab();
}

async function loadHubCatalog() {
  try {
    const data = await api("/api/hub/catalog");
    state.hubCatalog = data.models || [];
    $("hub-models-dir").textContent = data.models_dir || "";
    $("hub-installed-count").textContent = String((data.local_models || []).length);
    renderHubCatalog();
  } catch (err) {
    toast(`Failed to load model catalog: ${err.message}`, "error");
  }
}

function findActiveDownloadForCatalogModel(m) {
  const repoJobs = state.downloads.filter(
    (d) => d.repo_id === m.repo_id && (d.status === "downloading" || d.status === "queued")
  );
  if (!repoJobs.length) return null;
  const sameRepoCount = state.hubCatalog.filter((x) => x.repo_id === m.repo_id).length;
  if (sameRepoCount <= 1) return repoJobs[0];
  // Disambiguate shared repos (e.g. Gemma-4-Basalt: 12B / 26B / 31B)
  const sizeMatch = (m.id || m.name || "").match(/\b(\d+b)\b/i);
  if (sizeMatch) {
    const token = sizeMatch[1].toLowerCase();
    return repoJobs.find((d) => (d.pack_name || "").toLowerCase().includes(token)) || null;
  }
  return repoJobs[0];
}

function findInstalledCountForCatalogModel(m) {
  const localModels = state.status?.local_models || [];
  if (!localModels.length) return 0;

  const norm = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9.]+/g, "-").replace(/^-+|-+$/g, "");
  const idNorm = norm(m.id);
  const nameNorm = norm(m.name);

  // Build specific prefixes for accurate matching (including short pack prefixes like Qwen3.8-FN)
  const prefixes = [idNorm, nameNorm];
  if (idNorm === "qwen3.8-flash-next") prefixes.push("qwen3.8-fn");
  if (idNorm === "muse-glimmer-1.5-30b") prefixes.push("muse-glimmer-1.5");
  if (idNorm === "deepseek-v4.1-flash") prefixes.push("deepseek-v4.1");
  if (idNorm === "gemma-4-26b-a4b") prefixes.push("gemma-4-26b");

  let count = 0;
  for (const lm of localModels) {
    const fn = norm(lm.name || lm.filename);
    if (prefixes.some((p) => p && fn.includes(p))) {
      count += 1;
    }
  }
  return count;
}

function renderHubCatalog() {
  const list = $("hub-catalog-list");
  const prevScroll = list.scrollTop;
  list.innerHTML = "";

  state.hubCatalog.forEach((m) => {
    const btn = document.createElement("button");
    const isSelected = state.hubSelectedRepo === m.repo_id && (!state.hubSelectedModel || state.hubSelectedModel.id === m.id);
    const dlJob = findActiveDownloadForCatalogModel(m);
    const installedCount = findInstalledCountForCatalogModel(m);
    btn.className = `hub-model-card ${isSelected ? "active" : ""} ${dlJob ? "downloading" : installedCount > 0 ? "installed" : ""}`;
    const hasVision = (m.input || []).includes("image");
    const hasVideo = (m.input || []).includes("video");
    const recKv = (m.recommend?.kv || [])[0];
    const dlLabel = installedCount > 1 ? `✓ ${installedCount} Downloaded` : "✓ Downloaded";
    btn.innerHTML = `
      <div class="hub-model-title">
        <span>${escapeHtml(m.name)}</span>
        <span class="hub-model-title-right">
          ${dlJob ? `<span class="hub-badge downloading-pill">⬇ ${dlJob.percent.toFixed(1)}%</span>` : ""}
          ${installedCount > 0 ? `<span class="hub-badge green">${dlLabel}</span>` : ""}
          ${m.successor ? `<span class="hub-badge amber">Older</span>` : ""}
        </span>
      </div>
      <div class="hub-badges">
        <span class="hub-badge">${escapeHtml((m.type || "moe").toUpperCase())}</span>
        <span class="hub-badge">${formatContext(m.maxContext)}</span>
        ${hasVision ? `<span class="hub-badge accent">Vision</span>` : ""}
        ${hasVideo ? `<span class="hub-badge accent">Video</span>` : ""}
        ${recKv ? `<span class="hub-badge">kv:${escapeHtml(recKv)}</span>` : ""}
      </div>
      ${dlJob ? `<div class="hub-card-progress"><div class="hub-card-progress-fill" style="width:${dlJob.percent}%"></div></div>` : ""}
    `;
    btn.addEventListener("click", () => selectHubModel(m));
    list.appendChild(btn);
  });
  list.scrollTop = prevScroll;
}

async function selectHubModel(modelObj) {
  state.hubSelectedModel = modelObj;
  state.hubSelectedRepo = modelObj.repo_id;
  renderHubCatalog();
  await fetchRepoPacks(modelObj.repo_id, modelObj.name, modelObj);
}

async function fetchRepoPacks(repoId, displayName = null, modelObj = null) {
  state.hubSelectedRepo = repoId;
  state.hubLoadingPacks = true;
  state.hubPacksError = "";
  state.hubPacks = [];

  $("hub-selected-name").textContent = displayName || repoId;
  const metaParts = [repoId];
  if (modelObj?.recommend?.kv?.length) metaParts.push(`Recommended --kv: ${modelObj.recommend.kv.join(" / ")}`);
  if (modelObj?.expertsInRam) metaParts.push("MoE experts stream/cache in RAM");
  $("hub-selected-meta").textContent = metaParts.join(" · ");

  const hfLink = $("hub-hf-link");
  hfLink.href = `https://huggingface.co/${repoId}`;
  hfLink.classList.remove("hidden");

  renderHubPacks();

  try {
    const res = await api(`/api/hub/files?repo=${encodeURIComponent(repoId)}`);
    state.hubPacks = res.packs || [];
    state.hubSelectedRepo = res.repo_id || repoId;
    hfLink.href = res.repo_url || `https://huggingface.co/${state.hubSelectedRepo}`;
  } catch (err) {
    state.hubPacksError = err.message;
  } finally {
    state.hubLoadingPacks = false;
    renderHubPacks();
  }
}

function findActiveJobForPack(repoId, packName) {
  return state.downloads.find(
    (d) => d.repo_id === repoId && d.pack_name === packName && (d.status === "downloading" || d.status === "queued")
  );
}

function renderHubPacks() {
  const list = $("hub-packs-list");
  list.innerHTML = "";

  if (state.hubLoadingPacks) {
    list.innerHTML = `<div class="hub-empty-msg">Fetching available .basalt packs from Hugging Face...</div>`;
    return;
  }
  if (state.hubPacksError) {
    list.innerHTML = `<div class="hub-empty-msg" style="color:var(--red);">${escapeHtml(state.hubPacksError)}</div>`;
    return;
  }
  if (!state.hubPacks.length) {
    list.innerHTML = `<div class="hub-empty-msg">No .basalt files found in this repository.</div>`;
    return;
  }

  const localModels = state.status?.local_models || [];

  state.hubPacks.forEach((pack) => {
    const localMatch = localModels.find((m) => m.filename.toLowerCase() === pack.primary_filename.toLowerCase());
    const activeJob = findActiveJobForPack(state.hubSelectedRepo, pack.name);

    const card = document.createElement("div");
    card.className = "pack-card";

    let actionHtml = "";
    if (activeJob) {
      actionHtml = `<button class="btn-danger-chip" data-act="cancel">Cancel</button>`;
    } else if (pack.installed || localMatch) {
      actionHtml = `
        <span class="hub-badge green">✓ Installed</span>
        <button class="btn-primary sm" data-act="load">Load</button>
      `;
    } else {
      actionHtml = `<button class="btn-primary sm" data-act="download">⬇ Download</button>`;
    }

    card.innerHTML = `
      <div class="pack-card-top">
        <div class="pack-info">
          <div class="pack-name">${escapeHtml(pack.name)}</div>
          <div class="pack-sub">
            <span><strong>${pack.size_gib} GiB</strong></span>
            ${pack.is_multipart ? `<span class="hub-badge">${pack.part_count} parts</span>` : ""}
            <span>${escapeHtml(pack.primary_filename)}</span>
          </div>
        </div>
        <div class="pack-actions">${actionHtml}</div>
      </div>
      ${activeJob ? `
        <div class="progress-track"><div class="progress-fill" style="width:${activeJob.percent}%"></div></div>
        <div class="dl-meta-row">
          <span>${activeJob.percent.toFixed(1)}% · ${formatBytesGiB(activeJob.downloaded_bytes)} / ${formatBytesGiB(activeJob.total_bytes)}${activeJob.total_parts > 1 ? ` (Part ${activeJob.current_part}/${activeJob.total_parts})` : ""}</span>
          <span>${activeJob.speed_mb_s > 0 ? `${activeJob.speed_mb_s} MB/s` : "Starting..."} ${formatEta(activeJob.eta_s)}</span>
        </div>
      ` : ""}
    `;

    const dlBtn = card.querySelector('[data-act="download"]');
    if (dlBtn) {
      dlBtn.addEventListener("click", () => startPackDownload(state.hubSelectedRepo, pack));
    }
    const cancelBtn = card.querySelector('[data-act="cancel"]');
    if (cancelBtn && activeJob) {
      cancelBtn.addEventListener("click", () => cancelDownloadJob(activeJob.id));
    }
    const loadBtn = card.querySelector('[data-act="load"]');
    if (loadBtn) {
      loadBtn.addEventListener("click", async () => {
        const targetPath = localMatch ? localMatch.path : `${$("hub-models-dir").textContent}\\${pack.primary_filename}`;
        closeHubModal();
        await startBasalt(targetPath);
      });
    }

    list.appendChild(card);
  });
}

async function startPackDownload(repoId, pack) {
  try {
    await api("/api/hub/download", {
      method: "POST",
      body: JSON.stringify({
        repo_id: repoId,
        pack_name: pack.name,
        files: pack.files,
      }),
    });
    toast(`Downloading ${pack.name} (${pack.size_gib} GiB)...`, "info");
    await pollDownloads();
  } catch (err) {
    toast(`Download failed to start: ${err.message}`, "error");
  }
}

async function cancelDownloadJob(jobId) {
  try {
    await api(`/api/hub/downloads/${jobId}/cancel`, { method: "POST" });
    toast("Download cancelled (partial file kept for resume)", "info");
    await pollDownloads();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function pollDownloads() {
  try {
    const data = await api("/api/hub/downloads");
    state.downloads = data.downloads || [];

    const active = state.downloads.filter((d) => d.status === "downloading" || d.status === "queued");
    const hubBtn = $("btn-open-hub");
    const hubLbl = $("hub-btn-label");
    const dlCount = $("hub-dl-count");

    if (active.length > 0) {
      hubBtn.classList.add("downloading");
      hubLbl.textContent = `⬇ ${Math.round(active[0].percent)}%`;
      dlCount.textContent = String(active.length);
      dlCount.classList.remove("hidden");
    } else {
      hubBtn.classList.remove("downloading");
      hubLbl.textContent = "Models";
      if (state.downloads.length > 0) {
        dlCount.textContent = String(state.downloads.length);
        dlCount.classList.remove("hidden");
      } else {
        dlCount.classList.add("hidden");
      }
    }

    // Notify & refresh local models when a download completes
    let anyNewlyCompleted = false;
    state.downloads.forEach((d) => {
      if (d.status === "completed" && !state.completedNotified.has(d.id)) {
        state.completedNotified.add(d.id);
        anyNewlyCompleted = true;
        toast(`Downloaded ${d.pack_name}! Ready to load.`, "success");
      }
    });
    if (anyNewlyCompleted) {
      $("model-select").dataset.sig = "";
      await refreshStatus();
      if (state.hubOpen && state.hubSelectedRepo) {
        await fetchRepoPacks(state.hubSelectedRepo, state.hubSelectedModel?.name, state.hubSelectedModel);
      }
    }

    if (state.hubOpen) {
      if (state.hubTab === "browse") {
        renderHubCatalog();
        if (!state.hubLoadingPacks) renderHubPacks();
      }
      if (state.hubTab === "downloads") renderDownloadsTab();
      if (state.hubTab === "installed") renderInstalledTab();
    }
  } catch {}
}

function renderInstalledTab() {
  const list = $("hub-installed-list");
  list.innerHTML = "";
  const models = state.status?.local_models || [];
  $("hub-installed-count").textContent = String(models.length);

  if (!models.length) {
    list.innerHTML = `<div class="hub-empty-msg">No local .basalt models found. Switch to "Browse &amp; Download" to get one!</div>`;
    return;
  }

  models.forEach((m) => {
    const isLoaded = state.status?.online && state.status?.active_model && (
      m.name.toLowerCase() === state.status.active_model.toLowerCase() ||
      m.filename.toLowerCase() === state.status.active_model.toLowerCase()
    );
    const card = document.createElement("div");
    card.className = "pack-card";
    card.innerHTML = `
      <div class="pack-card-top">
        <div class="pack-info">
          <div class="pack-name">${escapeHtml(m.name)} ${isLoaded ? `<span class="hub-badge green">Active</span>` : ""}</div>
          <div class="pack-sub">
            <span><strong>${m.size_gib} GiB</strong></span>
            <span>${escapeHtml(m.path)}</span>
          </div>
        </div>
        <div class="pack-actions">
          <button class="btn-primary sm" data-act="load">${isLoaded ? "Reload" : "Load Model"}</button>
          <button class="btn-danger-chip" data-act="delete">Delete</button>
        </div>
      </div>
    `;
    card.querySelector('[data-act="load"]').addEventListener("click", async () => {
      closeHubModal();
      await startBasalt(m.path);
    });
    card.querySelector('[data-act="delete"]').addEventListener("click", async () => {
      if (!confirm(`Delete ${m.filename} (${m.size_gib} GiB) from disk?`)) return;
      try {
        await api("/api/hub/delete", {
          method: "POST",
          body: JSON.stringify({ model_path: m.path }),
        });
        toast(`Deleted ${m.name}`, "info");
        $("model-select").dataset.sig = "";
        await refreshStatus();
        renderInstalledTab();
      } catch (err) {
        toast(`Delete failed: ${err.message}`, "error");
      }
    });
    list.appendChild(card);
  });
}

function renderDownloadsTab() {
  const list = $("hub-downloads-list");
  list.innerHTML = "";
  if (!state.downloads.length) {
    list.innerHTML = `<div class="hub-empty-msg">No downloads yet. Pick a model in "Browse &amp; Download" to start downloading.</div>`;
    return;
  }

  state.downloads.forEach((d) => {
    const card = document.createElement("div");
    card.className = "pack-card";
    const isActive = d.status === "downloading" || d.status === "queued";
    const fillCls = d.status === "completed" ? "done" : d.status === "error" ? "error" : "";

    let actions = "";
    if (isActive) {
      actions = `<button class="btn-danger-chip" data-act="cancel">Cancel</button>`;
    } else if (d.status === "completed") {
      actions = `<span class="hub-badge green">✓ Completed</span><button class="btn-primary sm" data-act="load">Load Model</button>`;
    } else {
      actions = `<span class="hub-badge amber">${escapeHtml(d.status)}</span><button class="btn-primary sm" data-act="resume">Resume</button>`;
    }

    card.innerHTML = `
      <div class="pack-card-top">
        <div class="pack-info">
          <div class="pack-name">${escapeHtml(d.pack_name)}</div>
          <div class="pack-sub">
            <span>${escapeHtml(d.repo_id)}</span>
            <span>${escapeHtml(d.current_file)}${d.total_parts > 1 ? ` (Part ${d.current_part}/${d.total_parts})` : ""}</span>
          </div>
        </div>
        <div class="pack-actions">${actions}</div>
      </div>
      <div class="progress-track"><div class="progress-fill ${fillCls}" style="width:${d.percent}%"></div></div>
      <div class="dl-meta-row">
        <span>${d.percent.toFixed(1)}% · ${formatBytesGiB(d.downloaded_bytes)} / ${formatBytesGiB(d.total_bytes)}</span>
        <span>${isActive ? `${d.speed_mb_s} MB/s ${formatEta(d.eta_s)}` : (d.error ? d.error : d.status)}</span>
      </div>
    `;

    const cancelBtn = card.querySelector('[data-act="cancel"]');
    if (cancelBtn) cancelBtn.addEventListener("click", () => cancelDownloadJob(d.id));
    const resumeBtn = card.querySelector('[data-act="resume"]');
    if (resumeBtn) {
      resumeBtn.addEventListener("click", () => startPackDownload(d.repo_id, { name: d.pack_name, files: d.files, size_gib: (d.total_bytes / (1024 ** 3)).toFixed(2) }));
    }
    const loadBtn = card.querySelector('[data-act="load"]');
    if (loadBtn) {
      loadBtn.addEventListener("click", async () => {
        closeHubModal();
        await startBasalt(d.final_model_path);
      });
    }
    list.appendChild(card);
  });
}

// ---------- Basalt Engine Version Checker & One-Click Installer/Updater ----------
async function checkEngineUpdates(force = false) {
  try {
    const info = await api(`/api/engine/check?force=${force ? "true" : "false"}`);
    state.engineInfo = info;
    renderEngineUpdateUI(info);
    if (state.status) renderEngineStatus(state.status);
    if (info.job && info.job.status === "running") {
      startEngineJobPolling();
    }
    return info;
  } catch (err) {
    console.error("engine check failed:", err);
    return null;
  }
}

function renderEngineUpdateUI(info) {
  if (!info) return;
  const chip = $("btn-engine-version");
  const banner = $("engine-update-banner");
  const badge = $("update-banner-badge");
  const bannerText = $("update-banner-text");
  const bannerInstallBtn = $("btn-banner-install-engine");

  // Sidebar version chip
  chip.classList.remove("has-update", "missing");
  if (!info.installed) {
    chip.textContent = "Install";
    chip.classList.add("missing");
    chip.title = "Basalt Engine not installed — click to install automatically";
  } else if (info.update_available) {
    chip.textContent = `${info.installed_version} → ${info.latest_version}`;
    chip.classList.add("has-update");
    chip.title = `Update available: ${info.latest_version} — click to update`;
  } else {
    chip.textContent = info.installed_version || "Engine";
    chip.title = `Basalt ${info.installed_version || ""} (${info.install_mode}) — click to check updates`;
  }

  // Top notice banner (shown when missing or update available, unless dismissed)
  if (!state.engineBannerDismissed && !info.installed) {
    banner.classList.remove("hidden");
    banner.classList.add("missing");
    badge.textContent = "Setup";
    badge.className = "hub-badge amber";
    const lat = info.latest_version ? ` (${info.latest_version})` : "";
    bannerText.textContent = `Basalt Engine isn't installed yet. Install the official release${lat} with one click — then download a model to start chatting.`;
    bannerInstallBtn.textContent = `Install Basalt${lat}`;
  } else if (!state.engineBannerDismissed && info.update_available) {
    banner.classList.remove("hidden", "missing");
    badge.textContent = "Update";
    badge.className = "hub-badge accent";
    bannerText.textContent = `New Basalt Engine release available: ${info.installed_version} → ${info.latest_version}${info.asset_size_mb ? ` (${info.asset_size_mb} MiB)` : ""}`;
    bannerInstallBtn.textContent = `Update to ${info.latest_version}`;
  } else {
    banner.classList.add("hidden");
  }

  // Modal details
  const statusPill = $("engine-modal-status-pill");
  if (!info.installed) {
    statusPill.textContent = "Not Installed";
    statusPill.className = "hub-badge amber";
  } else if (info.update_available) {
    statusPill.textContent = `Update Available (${info.latest_version})`;
    statusPill.className = "hub-badge accent";
  } else {
    statusPill.textContent = "Up to Date";
    statusPill.className = "hub-badge green";
  }

  $("eng-installed-ver").textContent = info.installed ? (info.installed_version || "Installed") : "Not Installed";
  const modeText = info.install_mode === "source_git"
    ? `Source git (${info.git_branch || "main"} @ ${info.git_commit || "?"}) · ${info.basalt_root}`
    : info.install_mode === "prebuilt"
      ? `Prebuilt release · ${info.basalt_root}`
      : `Will install to ${info.managed_install_dir}`;
  $("eng-installed-meta").textContent = modeText;

  $("eng-latest-ver").textContent = info.latest_version || (info.remote_error ? "Offline" : "Unknown");
  $("eng-latest-meta").textContent = info.remote_error
    ? `Could not reach GitHub: ${info.remote_error}`
    : (info.asset_name ? `${info.asset_name} (${info.asset_size_mb} MiB)` : "jesdga95/basalt");

  const relLink = $("eng-release-link");
  if (info.release_url) {
    relLink.href = info.release_url;
    relLink.classList.remove("hidden");
  }

  const prebuiltLbl = $("lbl-eng-install-prebuilt");
  if (!info.installed) {
    prebuiltLbl.textContent = `Install Basalt ${info.latest_version || "Latest"} (Prebuilt)`;
  } else if (info.update_available) {
    prebuiltLbl.textContent = `Update to ${info.latest_version} (Prebuilt)`;
  } else {
    prebuiltLbl.textContent = `Reinstall ${info.latest_version || "Latest"} (Prebuilt)`;
  }

  $("btn-eng-rebuild-source").classList.toggle("hidden", !info.can_build_source);

  const notesWrap = $("eng-notes-wrap");
  if (info.release_notes) {
    $("eng-release-notes").textContent = info.release_notes;
    notesWrap.classList.remove("hidden");
  } else {
    notesWrap.classList.add("hidden");
  }

  if (info.job) {
    renderEngineJob(info.job);
  }
}

function renderEngineJob(job) {
  const panel = $("eng-job-panel");
  if (!job) {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  $("eng-job-stage").textContent = job.stage || job.status;
  const speedPart = job.speed_mb_s > 0 ? ` · ${job.speed_mb_s} MB/s` : "";
  $("eng-job-stats").textContent = `${Math.round(job.percent || 0)}%${speedPart}`;

  const fill = $("eng-job-fill");
  fill.style.width = `${Math.max(0, Math.min(100, job.percent || 0))}%`;
  fill.classList.toggle("done", job.status === "completed");
  fill.classList.toggle("error", job.status === "error");

  const isRunning = job.status === "running";
  $("btn-eng-cancel").classList.toggle("hidden", !isRunning);
  $("btn-eng-install-prebuilt").disabled = isRunning;
  $("btn-eng-rebuild-source").disabled = isRunning;

  const logEl = $("eng-job-log");
  logEl.textContent = (job.logs || []).join("\n");
  logEl.scrollTop = logEl.scrollHeight;
}

async function openEngineModal(forceCheck = false) {
  state.engineModalOpen = true;
  $("engine-modal").classList.remove("hidden");
  await checkEngineUpdates(forceCheck);
}

function closeEngineModal() {
  state.engineModalOpen = false;
  $("engine-modal").classList.add("hidden");
}

async function triggerEngineInstall(mode = "prebuilt") {
  state.engineModalOpen = true;
  $("engine-modal").classList.remove("hidden");
  try {
    const job = await api("/api/engine/install", {
      method: "POST",
      body: JSON.stringify({ mode }),
    });
    renderEngineJob(job);
    toast(mode === "source" ? "Pulling & rebuilding Basalt from source..." : "Downloading & installing Basalt Engine...", "info");
    startEngineJobPolling();
  } catch (err) {
    toast(`Engine install failed: ${err.message}`, "error");
  }
}

function startEngineJobPolling() {
  if (state.engineJobPollTimer) clearInterval(state.engineJobPollTimer);
  state.engineJobPollTimer = setInterval(async () => {
    try {
      const res = await api("/api/engine/job");
      const job = res.job;
      if (!job) return;
      renderEngineJob(job);
      if (job.status !== "running") {
        clearInterval(state.engineJobPollTimer);
        state.engineJobPollTimer = null;
        if (job.status === "completed") {
          toast(job.stage || "Basalt Engine ready!", "success");
          await loadSettings();
          await checkEngineUpdates(false);
          $("model-select").dataset.sig = "";
          await refreshStatus();
        } else if (job.status === "error") {
          toast(`Engine install error: ${job.error}`, "error");
        }
      }
    } catch {}
  }, 600);
}

// ---------- Local Agent API Endpoint & Key Modal ----------
async function openApiModal() {
  $("api-modal").classList.remove("hidden");
  state.apiKeyVisible = false;
  $("api-key-val").type = "password";
  $("btn-toggle-api-key").textContent = "Show";
  try {
    const conn = await api("/api/basalt/connection");
    state.apiConn = conn;
    renderApiModal(conn);
  } catch (err) {
    toast(`Failed to load endpoint info: ${err.message}`, "error");
  }
}

function closeApiModal() {
  $("api-modal").classList.add("hidden");
}

function renderApiModal(conn) {
  if (!conn) return;
  const pill = $("api-modal-status");
  if (conn.online) {
    pill.textContent = `Online · ${conn.state}`;
    pill.className = "hub-badge green";
  } else {
    pill.textContent = "Offline (start Basalt to serve)";
    pill.className = "hub-badge amber";
  }

  $("api-openai-url").value = conn.openai_base_url || "";
  $("api-anthropic-url").value = conn.anthropic_base_url || "";
  $("api-model-id").value = conn.active_model || "";

  // WSL / LAN bind status banner & LAN URL row
  const wslBanner = $("api-wsl-banner");
  const wslTitle = $("api-wsl-title");
  const wslDesc = $("api-wsl-desc");
  const wslBtn = $("btn-api-toggle-lan");
  const lanRow = $("api-lan-row");

  if (conn.exposed_lan) {
    wslBanner.classList.add("enabled");
    wslTitle.textContent = `WSL / LAN Access Enabled (${conn.bind_host}:${conn.port})`;
    wslDesc.textContent = conn.lan_ip
      ? `Reachable from WSL2 via 127.0.0.1:${conn.port} (mirrored) or ${conn.lan_ip}:${conn.port}`
      : `Listening on all interfaces (${conn.bind_host}:${conn.port})`;
    wslBtn.textContent = "Switch to 127.0.0.1 only";
    if (conn.lan_openai_base_url) {
      $("api-lan-openai-url").value = conn.lan_openai_base_url;
      lanRow.classList.remove("hidden");
    } else {
      lanRow.classList.add("hidden");
    }
  } else {
    wslBanner.classList.remove("enabled");
    wslTitle.textContent = `Localhost Only (${conn.bind_host}:${conn.port})`;
    wslDesc.textContent = "WSL2 agents may not reach 127.0.0.1-only Windows sockets. Switch to 0.0.0.0 to allow WSL2 & LAN.";
    wslBtn.textContent = "Enable 0.0.0.0 (WSL / LAN)";
    lanRow.classList.add("hidden");
  }

  const keyInput = $("api-key-val");
  const keySrc = $("api-key-source");
  if (conn.api_key) {
    keyInput.value = conn.api_key;
    keyInput.placeholder = "";
    keySrc.textContent = conn.api_key_source === "override" ? "(from Settings override)" : `(from ${conn.api_key_file})`;
  } else {
    keyInput.value = "";
    keyInput.placeholder = "No API key configured (open on localhost)";
    keySrc.textContent = "(not required)";
  }

  renderApiSnippet();
}

function buildApiSnippet(tab, maskKey = true) {
  const c = state.apiConn || {};
  const key = c.api_key ? (maskKey && !state.apiKeyVisible ? "<YOUR_API_KEY>" : c.api_key) : "not-needed";
  const model = c.active_model || "default";
  const oai = c.openai_base_url || "http://127.0.0.1:9191/v1";
  const anth = c.anthropic_base_url || "http://127.0.0.1:9191";

  if (tab === "wsl") {
    const wslOai = (c.exposed_lan && c.lan_openai_base_url) ? c.lan_openai_base_url : oai;
    const wslAnth = (c.exposed_lan && c.lan_anthropic_base_url) ? c.lan_anthropic_base_url : anth;
    return [
      "# WSL2 bash / zsh (requires Host = 0.0.0.0 in Settings)",
      `export OPENAI_BASE_URL="${wslOai}"`,
      `export OPENAI_API_KEY="${key}"`,
      `export OPENAI_MODEL="${model}"`,
      "",
      "# Or for Claude Code / Anthropic SDK in WSL2:",
      `export ANTHROPIC_BASE_URL="${wslAnth}"`,
      `export ANTHROPIC_API_KEY="${key}"`,
      `export ANTHROPIC_MODEL="${model}"`,
    ].join("\n");
  }
  if (tab === "anthropic") {
    return [
      "# PowerShell (Claude Code / Anthropic SDK)",
      `$env:ANTHROPIC_BASE_URL = "${anth}"`,
      `$env:ANTHROPIC_API_KEY  = "${key}"`,
      `$env:ANTHROPIC_MODEL    = "${model}"`,
    ].join("\n");
  }
  if (tab === "json") {
    return JSON.stringify(
      {
        openai_base_url: oai,
        anthropic_base_url: anth,
        api_key: key,
        model,
      },
      null,
      2
    );
  }
  if (tab === "curl") {
    const authLine = c.api_key ? `  -H "Authorization: Bearer ${key}" \\\n` : "";
    return (
      `curl ${oai}/chat/completions \\\n` +
      `  -H "Content-Type: application/json" \\\n` +
      authLine +
      `  -d '{"model":"${model}","messages":[{"role":"user","content":"Hello!"}]}'`
    );
  }
  // Default: openai env
  return [
    "# PowerShell (OpenAI-compatible agents: Codex, OpenCode, Cline, SDK)",
    `$env:OPENAI_BASE_URL = "${oai}"`,
    `$env:OPENAI_API_KEY  = "${key}"`,
    `$env:OPENAI_MODEL    = "${model}"`,
  ].join("\n");
}

function renderApiSnippet() {
  document.querySelectorAll("[data-api-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.apiTab === state.apiTab);
  });
  $("api-snippet-code").textContent = buildApiSnippet(state.apiTab, true);
}

async function copyWithFeedback(text, btn, defaultLabel = "Copy") {
  await navigator.clipboard.writeText(text);
  if (btn) {
    btn.textContent = "Copied!";
    setTimeout(() => (btn.textContent = defaultLabel), 1400);
  }
  toast("Copied to clipboard", "success");
}

// ---------- Splitter Resize ----------
function initSplitter() {
  const splitter = $("splitter");
  const preview = $("preview-pane");
  const iframe = $("preview-iframe");
  let dragging = false;

  splitter.addEventListener("mousedown", () => {
    dragging = true;
    splitter.classList.add("dragging");
    iframe.style.pointerEvents = "none";
  });

  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const wsRect = document.querySelector(".workspace").getBoundingClientRect();
    const rightWidth = Math.max(320, Math.min(wsRect.width - 360, wsRect.right - e.clientX));
    preview.style.width = `${rightWidth}px`;
  });

  window.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    splitter.classList.remove("dragging");
    iframe.style.pointerEvents = "";
  });
}

function autoResizeTextarea(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 200) + "px";
}

// ---------- Event Wiring ----------
function wireEvents() {
  // Sidebar
  $("btn-collapse-sidebar").addEventListener("click", () => {
    $("sidebar").classList.add("collapsed");
    $("btn-expand-sidebar").classList.remove("hidden");
  });
  $("btn-expand-sidebar").addEventListener("click", () => {
    $("sidebar").classList.remove("collapsed");
    $("btn-expand-sidebar").classList.add("hidden");
  });
  $("btn-new-chat").addEventListener("click", () => createNewConversation(true));
  $("search-conversations").addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    loadConversations();
  });

  // Engine controls
  $("btn-engine-toggle").addEventListener("click", () => {
    if (state.status?.managed) stopBasalt();
    else if (state.status?.online) toast("Connected to externally launched Basalt server", "info");
    else startBasalt();
  });
  $("btn-banner-start").addEventListener("click", () => {
    const mode = $("btn-banner-start").dataset.mode || "start";
    if (mode === "install") triggerEngineInstall("prebuilt");
    else if (mode === "hub") openHubModal("browse");
    else startBasalt();
  });

  // Engine Manager & Update Notice
  $("btn-engine-version").addEventListener("click", () => openEngineModal(false));
  $("btn-close-engine-modal").addEventListener("click", closeEngineModal);
  $("btn-banner-install-engine").addEventListener("click", () => triggerEngineInstall("prebuilt"));
  $("btn-banner-engine-details").addEventListener("click", () => openEngineModal(false));
  $("btn-banner-dismiss").addEventListener("click", () => {
    state.engineBannerDismissed = true;
    $("engine-update-banner").classList.add("hidden");
  });
  $("btn-eng-install-prebuilt").addEventListener("click", () => triggerEngineInstall("prebuilt"));
  $("btn-eng-rebuild-source").addEventListener("click", () => triggerEngineInstall("source"));
  $("btn-eng-recheck").addEventListener("click", async () => {
    toast("Checking GitHub for latest Basalt release...", "info");
    const info = await checkEngineUpdates(true);
    if (info && !info.remote_error) {
      toast(info.update_available ? `Update available: ${info.latest_version}` : `Up to date (${info.latest_version})`, "success");
    }
  });
  $("btn-eng-cancel").addEventListener("click", async () => {
    await api("/api/engine/cancel", { method: "POST" });
    toast("Engine install cancelled", "info");
  });
  $("btn-launch-model").addEventListener("click", () => startBasalt($("model-select").value));
  $("btn-engine-sleep").addEventListener("click", async () => {
    const endpoint = state.status?.state === "sleeping" ? "/api/basalt/wake" : "/api/basalt/sleep";
    try {
      await api(endpoint, { method: "POST" });
      toast(endpoint.endsWith("wake") ? "Waking Basalt GPU..." : "Basalt GPU put to sleep", "info");
      await refreshStatus();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Logs drawer
  $("btn-toggle-logs").addEventListener("click", () => {
    if (state.logsOpen) closeLogsDrawer();
    else openLogsDrawer();
  });
  $("btn-close-logs").addEventListener("click", closeLogsDrawer);
  $("btn-clear-logs").addEventListener("click", async () => {
    await api("/api/basalt/logs/clear", { method: "POST" });
    $("logs-output").textContent = "";
  });
  $("btn-run-doctor").addEventListener("click", async () => {
    const out = $("logs-output");
    out.textContent += "\n--- Running basalt doctor ---\n";
    const res = await api("/api/basalt/doctor");
    out.textContent += res.output + "\n---\n";
    out.scrollTop = out.scrollHeight;
  });

  // Params popover
  $("btn-params").addEventListener("click", () => $("params-popover").classList.toggle("hidden"));
  $("btn-close-params").addEventListener("click", () => $("params-popover").classList.add("hidden"));
  $("input-temp").addEventListener("input", (e) => ($("val-temp").textContent = e.target.value));
  $("input-top-p").addEventListener("input", (e) => ($("val-top-p").textContent = e.target.value));

  // Basalt Web Monitor & Live Stats Pill -> opens built-in Basalt Dashboard inside in-app browser
  $("btn-live-stats").addEventListener("click", () => openBasaltDashboard(false));
  $("btn-open-basalt-ui").addEventListener("click", () => openBasaltDashboard(false));

  // Preview pane controls
  $("btn-toggle-preview").addEventListener("click", () => setPreviewOpen(!state.previewOpen));
  $("btn-preview-expand").addEventListener("click", () => setPreviewExpanded(!state.previewExpanded));
  $("btn-preview-close").addEventListener("click", () => setPreviewOpen(false));
  document.querySelectorAll(".preview-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchPreviewTab(btn.dataset.tab));
  });
  $("artifact-select").addEventListener("change", (e) => {
    if (e.target.value) openArtifact(e.target.value, true);
  });
  document.querySelectorAll(".vp-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".vp-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const wrap = $("preview-frame-wrap");
      wrap.classList.remove("vp-tablet", "vp-mobile");
      if (btn.dataset.vp === "tablet") wrap.classList.add("vp-tablet");
      if (btn.dataset.vp === "mobile") wrap.classList.add("vp-mobile");
    });
  });

  // Preview browser URL bar
  $("btn-preview-go").addEventListener("click", () => openUrlInPreviewBrowser($("preview-url-input").value));
  $("preview-url-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") openUrlInPreviewBrowser(e.target.value);
  });
  $("btn-preview-reload").addEventListener("click", () => {
    if (state.previewIsDashboard) {
      openBasaltDashboard(false);
    } else if (state.previewUrlMode && state.previewCustomUrl) {
      $("preview-iframe").src = state.previewCustomUrl;
    } else if (state.activeArtifactId) {
      openArtifact(state.activeArtifactId, true);
    }
  });
  $("btn-preview-external").addEventListener("click", () => {
    if (state.previewIsDashboard) {
      window.open(state.status?.base_url || "http://127.0.0.1:9191", "_blank");
    } else if (state.previewUrlMode && state.previewCustomUrl) {
      window.open(state.previewCustomUrl, "_blank");
    } else if (state.activeArtifactId) {
      window.open(`/preview/${state.activeArtifactId}/`, "_blank");
    }
  });
  $("btn-preview-download").addEventListener("click", () => {
    const art = state.artifacts.find((a) => a.id === state.activeArtifactId);
    if (!art) return toast("No artifact selected to download", "info");
    const ext = { html: "html", svg: "svg", mermaid: "mmd", markdown: "md", react: "jsx" }[art.kind] || art.language || "txt";
    downloadTextFile(art.content, `${art.title.replace(/[^a-z0-9-_]+/gi, "_")}.${ext}`);
  });

  // Code editor in preview pane
  $("btn-code-copy").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("preview-code-editor").value);
    toast("Code copied", "info");
  });
  $("btn-code-apply").addEventListener("click", async () => {
    if (!state.activeArtifactId) return;
    const updated = await api(`/api/artifacts/${state.activeArtifactId}`, {
      method: "PUT",
      body: JSON.stringify({ content: $("preview-code-editor").value }),
    });
    const idx = state.artifacts.findIndex((a) => a.id === updated.id);
    if (idx >= 0) state.artifacts[idx] = updated;
    openArtifact(updated.id, true);
    toast("Preview updated & saved", "success");
  });
  $("btn-console-clear").addEventListener("click", resetPreviewConsole);

  // Composer
  const chatInput = $("chat-input");
  chatInput.addEventListener("input", () => autoResizeTextarea(chatInput));
  chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });
  chatInput.addEventListener("paste", (e) => {
    const items = e.clipboardData?.items || [];
    const files = [];
    for (const item of items) {
      if (item.type && item.type.startsWith("image/")) {
        const f = item.getAsFile();
        if (f) files.push(f);
      }
    }
    if (files.length) addImageFiles(files);
  });
  $("btn-send").addEventListener("click", () => sendMessage());
  $("btn-attach").addEventListener("click", () => $("file-input").click());
  $("file-input").addEventListener("change", (e) => {
    if (e.target.files?.length) addImageFiles(e.target.files);
    e.target.value = "";
  });

  // Starter cards
  document.querySelectorAll(".starter-card").forEach((card) => {
    card.addEventListener("click", () => sendMessage({ promptOverride: card.dataset.prompt }));
  });

  // Settings modal
  $("btn-open-settings").addEventListener("click", openSettingsModal);
  $("btn-close-settings").addEventListener("click", () => $("settings-modal").classList.add("hidden"));
  $("btn-cancel-settings").addEventListener("click", () => $("settings-modal").classList.add("hidden"));
  $("btn-save-settings").addEventListener("click", saveSettingsModal);
  $("btn-open-data-dir").addEventListener("click", () => api("/api/system/open-data-dir", { method: "POST" }));

  // Model Hub modal
  $("btn-open-hub").addEventListener("click", () => openHubModal("browse"));
  $("btn-close-hub").addEventListener("click", closeHubModal);

  // API Endpoint & Key modal
  $("btn-open-api").addEventListener("click", openApiModal);
  $("btn-close-api-modal").addEventListener("click", closeApiModal);
  $("btn-done-api-modal").addEventListener("click", closeApiModal);
  $("btn-set-host-lan").addEventListener("click", () => {
    const inp = $("set-host");
    inp.value = inp.value.trim() === "0.0.0.0" ? "127.0.0.1" : "0.0.0.0";
  });
  $("btn-api-toggle-lan").addEventListener("click", async () => {
    const nextHost = state.apiConn?.exposed_lan ? "127.0.0.1" : "0.0.0.0";
    if (nextHost === "0.0.0.0" && !state.apiConn?.api_key) {
      toast("Set an API Key File in Settings first (Basalt requires an API key for 0.0.0.0).", "error");
      return;
    }
    state.settings = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ host: nextHost }),
    });
    toast(`Host updated to ${nextHost}. Restarting Basalt if managed...`, "info");
    if (state.status?.managed) {
      await startBasalt();
    } else if (state.status?.online) {
      toast("Restart your externally launched Basalt with --host " + nextHost + " to apply.", "info");
    }
    const conn = await api("/api/basalt/connection");
    state.apiConn = conn;
    renderApiModal(conn);
  });
  $("btn-toggle-api-key").addEventListener("click", () => {
    state.apiKeyVisible = !state.apiKeyVisible;
    $("api-key-val").type = state.apiKeyVisible ? "text" : "password";
    $("btn-toggle-api-key").textContent = state.apiKeyVisible ? "Hide" : "Show";
    renderApiSnippet();
  });
  $("btn-copy-api-key").addEventListener("click", (e) => {
    const k = state.apiConn?.api_key || "";
    if (!k) return toast("No API key configured", "info");
    copyWithFeedback(k, e.currentTarget, "Copy Key");
  });
  document.querySelectorAll("[data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const val = $(btn.dataset.copyTarget)?.value || "";
      copyWithFeedback(val, btn, "Copy");
    });
  });
  document.querySelectorAll("[data-api-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.apiTab = btn.dataset.apiTab;
      renderApiSnippet();
    });
  });
  $("btn-copy-api-snippet").addEventListener("click", (e) => {
    // Always copy real key into clipboard so user can paste directly into terminal/agent!
    const text = buildApiSnippet(state.apiTab, false);
    copyWithFeedback(text, e.currentTarget, "Copy Snippet");
  });
  $("btn-copy-api-all").addEventListener("click", (e) => {
    const c = state.apiConn || {};
    const summary = [
      `OpenAI Base URL: ${c.openai_base_url || ""}`,
      `Anthropic Base URL: ${c.anthropic_base_url || ""}`,
      `Model: ${c.active_model || ""}`,
      `API Key: ${c.api_key || "(none)"}`,
    ].join("\n");
    copyWithFeedback(summary, e.currentTarget, "Copy All Details");
  });
  document.querySelectorAll("[data-hub-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchHubTab(btn.dataset.hubTab));
  });
  $("btn-hub-custom-fetch").addEventListener("click", () => {
    const raw = $("hub-custom-repo-input").value.trim();
    if (!raw) return;
    state.hubSelectedModel = null;
    fetchRepoPacks(raw, raw, null);
  });
  $("hub-custom-repo-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("btn-hub-custom-fetch").click();
  });

  document.querySelectorAll("[data-pick]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const res = await api("/api/system/pick-file", {
        method: "POST",
        body: JSON.stringify({ kind: btn.dataset.pick }),
      });
      if (res.path) $(btn.dataset.target).value = res.path;
    });
  });

  $("btn-add-model-dir").addEventListener("click", async () => {
    const res = await api("/api/system/pick-file", {
      method: "POST",
      body: JSON.stringify({ kind: "dir" }),
    });
    if (res.path) {
      const area = $("set-models-dirs");
      area.value = (area.value.trim() ? area.value.trim() + "\n" : "") + res.path;
    }
  });
}

// ---------- Boot ----------
async function init() {
  initSplitter();
  wireEvents();
  await loadSettings();
  await refreshStatus();
  await loadConversations();

  if (state.conversations.length > 0) {
    await selectConversation(state.conversations[0].id);
  }

  scheduleStatusPoll();
  setInterval(pollLogs, 1200);
  setInterval(pollDownloads, 1000);
  // Check Basalt Engine version against GitHub Releases on first load
  checkEngineUpdates(false);
}

init();
