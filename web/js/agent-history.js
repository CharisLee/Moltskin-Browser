/* Side Agent history & settings: thread history search/load, drawer toggle & provider config forms. */
/* ---------------- 历史对话列表切换 ---------------- */
const threadHistory = $("agentThreadHistory");
const historySearch = $("agentHistorySearch");
const historyClearBtn = $("agentHistoryClearBtn");
const historyNewBtn = $("agentHistoryNewBtn");
const historyList = $("agentHistoryList");
let historyItems = null;
let historyRequest = 0;
let historySelection = 0;
let renamingThreadId = null;
let confirmDeleteThreadId = null;
const expandedThreadScopes = new Set();
const expandedHistoryGroups = new Set();
const HISTORY_GROUP_LIMIT = { "近 7 天": 10, "更早": 6 };
const escapeRegExp = (v) => String(v).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
let historySearchTimer = 0;

function historyHighlight(text, terms) {
  const raw = String(text ?? "");
  if (!terms.length) return esc(raw);
  const re = new RegExp(`(${terms.map(escapeRegExp).join("|")})`, "gi");
  return raw.split(re).map((part, i) => (i % 2 ? `<mark class="thread-hit">${esc(part)}</mark>` : esc(part))).join("");
}

function threadWindowLabels(thread) {
  return (thread.scope_profiles || [])
    .map(id => {
      const p = state.profiles.find(profile => profile.id === id);
      return p ? `#${profileSeq(id)} ${p.name}` : "";
    })
    .filter(Boolean);
}

function placeThreadHistory() {
  const bar = $("agentThreadsBtn").closest(".agent-head").getBoundingClientRect();
  threadHistory.style.setProperty("--history-top", `${bar.bottom + 5}px`);
  threadHistory.style.setProperty("--history-right", `${Math.max(8, document.documentElement.clientWidth - bar.right + 8)}px`);
  threadHistory.style.setProperty("--history-width", `${bar.width - 16}px`);
}
new ResizeObserver(() => {
  if (threadHistory.matches(":popover-open")) placeThreadHistory();
}).observe($("agentDock"));

function formatHistoryTime(date, isToday, isYesterday, sameYear, inPinnedGroup) {
  if (!Number.isFinite(date.getTime())) return "";
  const hm = date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  if (isToday) return hm;
  if (isYesterday) return inPinnedGroup ? `昨天 ${hm}` : hm;
  const md = `${date.getMonth() + 1}/${date.getDate()}`;
  return sameYear ? md : `${date.getFullYear()}/${md}`;
}

function renderThreadHistory() {
  if (!historyItems) return;
  const rawQuery = historySearch.value.trim();
  if (historyClearBtn) historyClearBtn.hidden = !rawQuery;
  const terms = rawQuery.toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const today = new Date();
  const todayStart = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  const yesterdayStart = todayStart - 86400000;
  const weekStart = todayStart - 6 * 86400000;

  const groupOrder = ["置顶", "今天", "昨天", "近 7 天", "更早"];
  const groups = new Map(groupOrder.map(g => [g, []]));
  let matches = 0;

  for (const thread of historyItems) {
    const title = thread.title || "新对话";
    const preview = (thread.preview || "").trim();
    const windows = thread._wins || (thread._wins = threadWindowLabels(thread));
    if (terms.length) {
      const hay = thread._hay || (thread._hay = [title, preview, thread.search_text || "", ...windows].join("\n").toLocaleLowerCase());
      if (!terms.every(t => hay.includes(t))) continue;
    }
    matches++;

    const tsRaw = thread.updated_at || thread.created_at || "";
    const date = new Date(tsRaw);
    const dated = Number.isFinite(date.getTime());
    const dayMs = dated ? new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime() : NaN;
    const isToday = dayMs === todayStart;
    const isYesterday = dayMs === yesterdayStart;
    const sameYear = dated && date.getFullYear() === today.getFullYear();

    let group = "更早";
    if (thread.pinned) group = "置顶";
    else if (isToday) group = "今天";
    else if (isYesterday) group = "昨天";
    else if (dated && dayMs >= weekStart) group = "近 7 天";

    const time = dated ? formatHistoryTime(date, isToday, isYesterday, sameYear, group === "置顶") : "";
    const current = thread.id === agentState.sessionId;
    const isRenaming = renamingThreadId === thread.id;
    const isConfirming = confirmDeleteThreadId === thread.id;
    const turnCount = Number(thread.turn_count || 0);
    const expandedWins = expandedThreadScopes.has(thread.id);
    const shownWins = expandedWins || windows.length <= 2 ? windows : windows.slice(0, 2);
    const hiddenWinCount = windows.length - shownWins.length;
    const hasMeta = turnCount > 1 || windows.length > 0;

    if (isRenaming) {
      groups.get(group).push(`<div class="thread-history-row is-renaming ${current ? 'is-current' : ''}" data-thread-id="${esc(thread.id)}">
        <form class="thread-rename-form" data-rename-form="${esc(thread.id)}">
          <input type="text" class="thread-rename-input" value="${esc(title)}" maxlength="60" aria-label="重命名对话" autocomplete="off">
          <button type="submit" class="thread-act-btn" title="保存 (Enter)" aria-label="保存标题">${icon("check")}</button>
          <button type="button" class="thread-act-btn" data-cancel-rename title="取消 (Esc)" aria-label="取消重命名">${icon("x")}</button>
        </form>
      </div>`);
      continue;
    }

    groups.get(group).push(`<div class="thread-history-row ${current ? 'is-current' : ''} ${thread.pinned ? 'is-pinned' : ''} ${isConfirming ? 'is-confirming' : ''}" data-thread-id="${esc(thread.id)}">
      <button type="button" class="thread-history-open" data-load-thread="${esc(thread.id)}" ${current ? 'aria-current="true"' : ''}>
        <span class="thread-history-top">
          <span class="thread-history-title-wrap">
            ${thread.pinned && group !== "置顶" ? `<span class="thread-history-pin-mark" aria-hidden="true">${icon("pin")}</span>` : ""}
            <span class="thread-history-title" title="${esc(title)}">${historyHighlight(title, terms)}</span>
            ${current ? '<span class="thread-history-badge">当前</span>' : ""}
          </span>
          ${time ? `<time class="thread-history-time" datetime="${esc(tsRaw)}">${esc(time)}</time>` : '<span class="thread-history-time"></span>'}
        </span>
        ${preview ? `<span class="thread-history-preview">${historyHighlight(preview, terms)}</span>` : ""}
      </button>
      ${hasMeta ? `<div class="thread-history-meta" data-meta-load="${esc(thread.id)}">
        ${turnCount > 1 ? `<span class="thread-meta-turns">${turnCount} 轮</span>` : ""}
        ${shownWins.map(w => `<span class="thread-meta-pill" title="${esc(w)}">${esc(w)}</span>`).join("")}
        ${hiddenWinCount > 0 ? `<button type="button" class="thread-win-more" data-expand-wins="${esc(thread.id)}" title="${esc(windows.slice(2).join(" · "))}">+${hiddenWinCount}</button>` : ""}
      </div>` : ""}
      <div class="thread-history-actions">
        ${isConfirming ? `
          <button type="button" class="thread-del-pill confirm" data-confirm-del="${esc(thread.id)}">删除</button>
          <button type="button" class="thread-del-pill cancel" data-cancel-del>取消</button>
        ` : `
          <button type="button" class="thread-act-btn ${thread.pinned ? 'active' : ''}" data-pin-thread="${esc(thread.id)}" title="${thread.pinned ? '取消置顶' : '置顶对话'}" aria-label="${thread.pinned ? '取消置顶' : '置顶对话'}">${icon("pin")}</button>
          <button type="button" class="thread-act-btn" data-rename-thread="${esc(thread.id)}" title="重命名" aria-label="重命名对话">${icon("edit")}</button>
          <button type="button" class="thread-act-btn danger" data-del-thread="${esc(thread.id)}" title="删除" aria-label="删除对话">${icon("trash")}</button>
        `}
      </div>
    </div>`);
  }

  const sectionsHtml = groupOrder
    .filter(label => groups.get(label).length > 0)
    .map(label => {
      const rows = groups.get(label);
      const limit = terms.length ? Infinity : (HISTORY_GROUP_LIMIT[label] || Infinity);
      const folded = !expandedHistoryGroups.has(label) && rows.length > limit;
      const shown = folded ? rows.slice(0, limit) : rows;
      const more = folded
        ? `<button type="button" class="thread-history-more" data-expand-group="${esc(label)}">展开其余 ${rows.length - limit} 段</button>`
        : "";
      return `<section class="thread-history-section"><h3 class="thread-history-group">${esc(label)}<span class="thread-history-group-count">${rows.length}</span></h3>${shown.join("")}${more}</section>`;
    })
    .join("");

  historyList.innerHTML = sectionsHtml || (terms.length
    ? `<p class="thread-history-state" role="status">没有找到「${esc(rawQuery)}」相关的对话<br><button type="button" class="btn small" data-history-clear-search>清除搜索</button></p>`
    : '<p class="thread-history-state" role="status">暂无历史对话，发送消息后将自动保存</p>');
  $("agentHistoryCount").textContent = terms.length ? `匹配 ${matches} / ${historyItems.length} 段` : `共 ${matches} 段对话`;

  if (renamingThreadId) {
    const inp = historyList.querySelector(".thread-rename-input");
    if (inp) {
      inp.focus();
      inp.select();
    }
  }
}

async function fetchThreadHistory() {
  const request = ++historyRequest;
  historyItems = null;
  renamingThreadId = null;
  confirmDeleteThreadId = null;
  $("agentHistoryCount").textContent = "";
  historyList.innerHTML = '<p class="thread-history-state" role="status">加载中…</p>';
  try {
    const data = await api("/agent/threads");
    if (request !== historyRequest) return;
    historyItems = Array.isArray(data) ? data : [];
    renderThreadHistory();
  } catch (err) {
    if (request !== historyRequest) return;
    historyList.innerHTML = `<p class="thread-history-state" role="status">未能加载历史对话 <button type="button" class="btn small" data-history-retry>重试</button></p>`;
  }
}

threadHistory.addEventListener("beforetoggle", event => {
  const open = event.newState === "open";
  $("agentThreadsBtn").setAttribute("aria-expanded", String(open));
  if (open) {
    placeThreadHistory();
    historySearch.value = "";
    expandedHistoryGroups.clear();
    if (historyClearBtn) historyClearBtn.hidden = true;
    fetchThreadHistory();
  } else {
    ++historyRequest;
    renamingThreadId = null;
    confirmDeleteThreadId = null;
  }
});

historySearch.addEventListener("input", () => {
  confirmDeleteThreadId = null;
  clearTimeout(historySearchTimer);
  historySearchTimer = setTimeout(renderThreadHistory, 90);
});
if (historyClearBtn) {
  historyClearBtn.addEventListener("click", event => {
    event.preventDefault();
    historySearch.value = "";
    historyClearBtn.hidden = true;
    renderThreadHistory();
    historySearch.focus();
  });
}
if (historyNewBtn) {
  historyNewBtn.addEventListener("click", async () => {
    if (agentState.streaming) return toast("请先停止当前回复，再新建对话。", true);
    threadHistory.hidePopover();
    await $("agentResetBtn").onclick();
    $("agentPromptInput")?.focus();
  });
}

threadHistory.addEventListener("keydown", event => {
  if (event.isComposing || event.keyCode === 229) return;
  if (event.target.matches(".thread-rename-input") && event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    renamingThreadId = null;
    renderThreadHistory();
    historySearch.focus();
    return;
  }
  if (confirmDeleteThreadId && event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    confirmDeleteThreadId = null;
    renderThreadHistory();
    return;
  }
  if (event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return;
  const inSearch = event.target === historySearch;
  if (!inSearch && !event.target.matches("[data-load-thread]")) return;
  const entries = [...historyList.querySelectorAll("[data-load-thread]")];
  if (!entries.length) return;
  const index = entries.indexOf(event.target);
  if (event.key === "ArrowDown") {
    event.preventDefault();
    entries[Math.min(index + 1, entries.length - 1)].focus();
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    (inSearch ? entries.at(-1) : entries[index - 1] || historySearch).focus();
  } else if (event.key === "Enter" && inSearch) {
    event.preventDefault();
    entries[0].click();
  }
});

historyList.addEventListener("submit", async event => {
  const form = event.target.closest("[data-rename-form]");
  if (!form) return;
  event.preventDefault();
  const id = form.dataset.renameForm;
  const input = form.querySelector(".thread-rename-input");
  const nextTitle = (input?.value || "").trim();
  if (!nextTitle) return toast("请输入对话标题", true);
  try {
    const updated = await api(`/agent/threads/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify({ title: nextTitle }),
    });
    if (historyItems) {
      historyItems = historyItems.map(item => (item.id === id ? { ...item, ...updated, title: updated.title || nextTitle, title_custom: true } : item));
    }
    if (id === agentState.sessionId) {
      agentState.title = updated?.title || nextTitle;
    }
    renamingThreadId = null;
    renderThreadHistory();
  } catch (err) {
    toast(err.message || "重命名失败", true);
  }
});

historyList.addEventListener("click", async event => {
  const button = event.target.closest("button");
  if (button?.hasAttribute("data-history-retry")) {
    fetchThreadHistory();
    return;
  }
  if (button?.hasAttribute("data-expand-group")) {
    expandedHistoryGroups.add(button.dataset.expandGroup);
    renderThreadHistory();
    return;
  }
  if (button?.hasAttribute("data-history-clear-search")) {
    historySearch.value = "";
    renderThreadHistory();
    historySearch.focus();
    return;
  }
  const row = event.target.closest(".thread-history-row");
  if (!row) return;
  const id = row.dataset.threadId;

  if (button?.hasAttribute("data-expand-wins")) {
    event.stopPropagation();
    expandedThreadScopes.add(id);
    renderThreadHistory();
    return;
  }
  if (button?.hasAttribute("data-cancel-rename")) {
    renamingThreadId = null;
    renderThreadHistory();
    return;
  }
  if (button?.hasAttribute("data-rename-thread")) {
    confirmDeleteThreadId = null;
    renamingThreadId = id;
    renderThreadHistory();
    return;
  }
  if (button?.hasAttribute("data-pin-thread")) {
    const currentItem = historyItems?.find(item => item.id === id);
    if (!currentItem) return;
    const nextPinned = !currentItem.pinned;
    try {
      const updated = await api(`/agent/threads/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify({ pinned: nextPinned }),
      });
      if (historyItems) {
        historyItems = historyItems
          .map(item => (item.id === id ? { ...item, ...updated, pinned: nextPinned } : item))
          .sort((a, b) => (Number(Boolean(b.pinned)) - Number(Boolean(a.pinned))) || String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
      }
      renderThreadHistory();
    } catch (err) {
      toast(err.message || "置顶状态更新失败", true);
    }
    return;
  }
  if (button?.hasAttribute("data-del-thread")) {
    if (agentState.streaming && id === agentState.sessionId) return toast("请先停止当前回复，再删除对话。", true);
    renamingThreadId = null;
    confirmDeleteThreadId = id;
    renderThreadHistory();
    return;
  }
  if (button?.hasAttribute("data-cancel-del")) {
    confirmDeleteThreadId = null;
    renderThreadHistory();
    return;
  }
  if (button?.hasAttribute("data-confirm-del")) {
    if (agentState.streaming && id === agentState.sessionId) return toast("请先停止当前回复，再删除对话。", true);
    button.disabled = true;
    try {
      await api(`/agent/threads/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (id === agentState.sessionId) await $("agentResetBtn").onclick();
      if (historyItems) historyItems = historyItems.filter(item => item.id !== id);
      confirmDeleteThreadId = null;
      if (threadHistory.matches(":popover-open")) {
        renderThreadHistory();
        if (!threadHistory.contains(document.activeElement)) historySearch.focus();
      }
      toast("对话已删除");
    } catch (err) {
      button.disabled = false;
      toast(err.message || "删除失败，请重试", true);
    }
    return;
  }
  if (button?.hasAttribute("data-load-thread") || event.target.closest("[data-meta-load]")) {
    if (agentState.streaming && id !== agentState.sessionId) return toast("请先停止当前回复，再切换对话。", true);
    threadHistory.hidePopover();
    if (id !== agentState.sessionId) await loadSavedAgentThread(id);
  }
});

async function loadSavedAgentThread(threadId) {
  const selection = ++historySelection;
  try {
    const data = await api(`/agent/threads/${encodeURIComponent(threadId)}`);
    if (selection !== historySelection || agentState.streaming) return;
    agentState.sessionId = data.id;
    agentState.title = data.title || "新对话";
    agentState.pinnedIds = Array.isArray(data.scope_profiles) ? data.scope_profiles : [];
    syncAgentModeUI();
    renderPinnedWindowChips();
    const timeline = $("agentTimeline");
    timeline.replaceChildren();
    $("agentWelcome").hidden = Boolean(data.ui_events?.length);
    let curBot = null;
    for (const ev of data.ui_events || []) {
      if (ev.type === "user") {
        curBot = null;
        const u = document.createElement("div");
        u.className = "agent-msg-user";
        const pins = Array.isArray(ev.pinned) ? ev.pinned : [];
        const eps = Array.isArray(ev.endpoints) ? ev.endpoints : [];
        const media = Array.isArray(ev.media) ? ev.media : [];
        const mediaParts = renderAgentUserMediaHtml(media);
        if (pins.length || eps.length || mediaParts.videoPinsHtml || mediaParts.thumbsHtml) {
          const pinsHtml = pins.map((pid) => {
            const p = state.profiles.find((x) => x.id === pid);
            return `<span class="agent-user-pin">@ ${esc(p ? `#${profileSeq(pid)} ${p.name}` : pid)}</span>`;
          }).join("") + eps.map((ep) =>
            `<span class="agent-user-pin is-endpoint">⚡ ${esc(ep.title || ep.endpoint || `${ep.platform}/${ep.action}`)}</span>`
          ).join("") + mediaParts.videoPinsHtml;
          u.innerHTML = `${pinsHtml ? `<div class="agent-user-pins">${pinsHtml}</div>` : ""}${mediaParts.thumbsHtml}<div class="agent-msg-user-text">${esc(ev.text || "")}</div>`;
        } else {
          const td = document.createElement("div");
          td.className = "agent-msg-user-text";
          td.textContent = ev.text || "";
          u.appendChild(td);
        }
        timeline.appendChild(u);
      } else {
        if (!curBot) {
          curBot = document.createElement("div");
          curBot.className = "agent-msg-bot";
          timeline.appendChild(curBot);
        }
        if (ev.type === "step") {
          const s = document.createElement("div");
          s.className = "agent-step " + (ev.ok ? "ok" : "err");
          s.innerHTML = `<span class="agent-step-ico">${agentStepIcon(ev.ok ? "ok" : "err")}</span>
            <div class="agent-step-body"><strong>${esc(ev.title || ev.tool)}</strong><small>${esc(agentStepSummary(ev))}</small></div>`;
          curBot.appendChild(s);
          if (ev.card) curBot.appendChild(renderStructuredCard(ev.card));
        } else if (ev.type === "notice") {
          curBot.appendChild(renderAgentNoticeEl(ev));
        } else if (ev.type === "bot_text") {
          const t = document.createElement("div");
          t.className = "agent-bot-text";
          t.innerHTML = renderAgentMarkdown(ev.text || "");
          curBot.appendChild(t);
        }
      }
    }
    syncAgentModeUI();
    scrollAgentBottom();
  } catch (err) {
    if (selection === historySelection) toast(err.message, true);
  }
}

/* ---------------- 侧栏开关、宽屏切换与拖拽调宽 ---------------- */
async function loadAgentConfig() {
  syncProviderFormScope("settings", agentState.provider, agentState.model);
  try {
    const cfg = await api("/agent/config");
    applyAgentConfigPayload(cfg);
  } catch (_) { /* ignore on offline */ }
}

function toggleSideAgent(forceOpen, opts = {}) {
  const next = typeof forceOpen === "boolean" ? forceOpen : !agentState.open;
  if (!next && threadHistory.matches(":popover-open")) threadHistory.hidePopover();
  agentState.open = next;
  if (opts.userInitiated && location.hostname !== "panel.test") {
    try { localStorage.setItem("moltskin.agentClosed", next ? "0" : "1"); } catch (_) {}
  }
  $("agentDock").classList.toggle("open", next);
  document.querySelectorAll(".agent-trigger").forEach((btn) => {
    btn.classList.toggle("active", next);
    btn.setAttribute("aria-pressed", String(next));
  });
  $("agentEdgeHandle").hidden = next;
  if (next) {
    agentState.monitorHiddenByUser = false;
    renderPinnedWindowChips();
    syncRunningWindowsToMonitor();
    if (!opts.boot && !phoneLayout.matches) setTimeout(() => $("agentInput")?.focus(), 120);
  }
}

document.addEventListener("click", (e) => {
  if (e.target.closest(".agent-trigger")) {
    toggleSideAgent(undefined, { userInitiated: true });
  }
});
if ($("homeHeroAgentBtn")) $("homeHeroAgentBtn").onclick = () => toggleSideAgent(true, { userInitiated: true });
if ($("helpOpenAgentBtn")) $("helpOpenAgentBtn").onclick = () => toggleSideAgent(true, { userInitiated: true });
if ($("helpCopyMcpBtn")) $("helpCopyMcpBtn").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("helpMcpCmd").textContent.trim());
    toast("已复制 MCP 接入命令");
  } catch (_) { toast("请手动选中命令复制", true); }
};
$("agentEdgeHandle").onclick = () => toggleSideAgent(true, { userInitiated: true });
$("agentCollapseBtn").onclick = () => toggleSideAgent(false, { userInitiated: true });
$("agentWideBtn").onclick = () => {
  agentState.wide = !agentState.wide;
  $("agentDock").classList.toggle("wide", agentState.wide);
  $("agentWideBtn").classList.toggle("active", agentState.wide);
  if (agentState.wide && agentState.windowFrames.size > 1) {
    agentState.monitorGrid = true;
    renderAgentMonitor();
  }
};
$("agentHideMonitorBtn").onclick = () => {
  agentState.monitorHiddenByUser = true;
  for (const pid of [...agentMonitorStreams.keys()]) teardownMonitorStream(pid);
  agentState.windowFrames.clear();
  agentState.activeMonitorPid = "";
  agentState.monitorGrid = false;
  if ($("agentMonitorTabs")) $("agentMonitorTabs").dataset.sig = "";
  if ($("agentMonitorGrid")) $("agentMonitorGrid").dataset.sig = "";
  $("agentLiveMonitor").hidden = true;
};
$("agentMonitorSingleStage").title = "点击打开内嵌实时操控视口（可直接点击、输入、扫码）";
$("agentMonitorSingleStage").onclick = () => {
  const pid = agentState.activeMonitorPid;
  if (pid && pid !== "default") openLiveViewport(pid);
};

// Drag / double-click / keyboard resize for Side Agent width
$("agentResizeGrip").addEventListener("mousedown", (e) => {
  e.preventDefault();
  agentState.wide = false;
  $("agentDock").classList.remove("wide");
  $("agentWideBtn").classList.remove("active");
  document.body.style.userSelect = "none";
  const onMove = (ev) => {
    const isRtl = document.documentElement.dir === "rtl";
    const w = Math.max(360, Math.min(720, isRtl ? ev.clientX : window.innerWidth - ev.clientX));
    document.documentElement.style.setProperty("--agent-w", w + "px");
  };
  const onUp = () => {
    document.body.style.userSelect = "";
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
});
$("agentResizeGrip").addEventListener("dblclick", () => {
  agentState.wide = false;
  $("agentDock").classList.remove("wide");
  $("agentWideBtn").classList.remove("active");
  document.documentElement.style.setProperty("--agent-w", "440px");
});
$("agentResizeGrip").addEventListener("keydown", (e) => {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  e.preventDefault();
  agentState.wide = false;
  $("agentDock").classList.remove("wide");
  $("agentWideBtn").classList.remove("active");
  const cur = $("agentDock").getBoundingClientRect().width || 440;
  const isRtl = document.documentElement.dir === "rtl";
  const grow = isRtl ? e.key === "ArrowRight" : e.key === "ArrowLeft";
  const next = Math.max(360, Math.min(720, cur + (grow ? 24 : -24)));
  document.documentElement.style.setProperty("--agent-w", Math.round(next) + "px");
});

document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "j") {
    e.preventDefault();
    toggleSideAgent();
  }
});

if ($("agentModeSelect")) {
  $("agentModeSelect").onchange = async (e) => {
    agentState.mode = e.target.value;
    syncAgentModeUI();
    try { await api("/agent/config", { method: "PUT", body: JSON.stringify({ mode: agentState.mode }) }); } catch (_) {}
  };
}
if ($("agentInputModeSelect")) {
  $("agentInputModeSelect").onchange = async (e) => {
    agentState.inputMode = e.target.value;
    syncAgentModeUI();
    try { await api("/agent/config", { method: "PUT", body: JSON.stringify({ input_mode: agentState.inputMode }) }); } catch (_) {}
  };
}

$("agentModelSelect").onchange = async (e) => {
  const rawVal = e.target.value;
  if (rawVal === "__configure_new__") {
    renderComposerModelSelect();
    go("settings");
    window.openSettingsSection?.("ai");
    setTimeout(() => $("sDeepseekKey")?.focus(), 80);
    return;
  }
  try {
    const cfg = await api("/agent/config", { method: "PUT", body: JSON.stringify({ model: rawVal }) });
    applyAgentConfigPayload(cfg);
  } catch (_) {
    if (rawVal.includes("::")) {
      const [prov, mod] = rawVal.split("::", 2);
      agentState.provider = prov;
      agentState.model = mod;
    } else {
      agentState.model = rawVal;
    }
    syncAgentModeUI();
  }
};

function bindProviderFormEvents(scope) {
  const isSettings = scope === "settings";
  const provSel = $(isSettings ? "sAgentProvider" : "agentQuickProvider");
  const modSel = $(isSettings ? "sDeepseekModel" : "agentQuickModel");
  const customWrap = $(isSettings ? "sAgentCustomModelWrap" : "agentQuickCustomModelWrap");
  const customInput = $(isSettings ? "sAgentCustomModel" : "agentQuickCustomModel");
  if (provSel) {
    provSel.onchange = () => {
      syncProviderFormScope(scope, provSel.value);
    };
  }
  if (modSel) {
    modSel.onchange = () => {
      const provObj = findAgentProvider(provSel?.value);
      const hasFetched = Number(provObj?.fetched_count || 0) > 0;
      const showCustom = (isCustomAgentProvider(provObj) && !hasFetched) || modSel.value === "__custom__";
      if (customWrap) customWrap.hidden = !showCustom;
      if (showCustom && customInput) customInput.focus();
    };
  }
}
bindProviderFormEvents("settings");

function collectAgentFormPayload(scope) {
  const isSettings = scope === "settings";
  const prov = $(isSettings ? "sAgentProvider" : "agentQuickProvider")?.value || agentState.provider;
  const provObj = findAgentProvider(prov);
  const isCustomProv = isCustomAgentProvider(provObj);
  const modVal = $(isSettings ? "sDeepseekModel" : "agentQuickModel")?.value || "";
  const customMod = ($(isSettings ? "sAgentCustomModel" : "agentQuickCustomModel")?.value || "").trim();
  const useCustom = modVal === "__custom__" || (isCustomProv && Boolean(customMod));
  const finalModel = useCustom ? customMod : modVal;
  if (!finalModel) {
    throw new Error("请填写自定义模型名称（Model ID）");
  }
  const baseUrl = ($(isSettings ? "sAgentBaseUrl" : "agentQuickBaseUrl")?.value || "").trim();
  const keyInput = $(isSettings ? "sDeepseekKey" : "agentQuickKey");
  const rawKey = (keyInput?.value || "").trim();
  const modeVal = isSettings ? ($("sAgentDefaultMode")?.value || agentState.mode) : agentState.mode;
  const customName = isSettings && isCustomProv ? ($("sAgentCustomName")?.value || "").trim() : undefined;
  const customProtocol = isSettings && isCustomProv ? ($("sAgentCustomProtocol")?.value || "openai") : undefined;
  return { prov, finalModel, baseUrl, rawKey, keyInput, modeVal, customName, customProtocol };
}

async function saveAgentProviderFrom(scope) {
  const hintEl = $(scope === "settings" ? "sAgentTestResult" : "agentQuickHintText");
  try {
    const { prov, finalModel, baseUrl, rawKey, keyInput, modeVal, customName, customProtocol } = collectAgentFormPayload(scope);
    const body = {
      provider: prov,
      base_url: baseUrl,
      api_key: rawKey || undefined,
      model: finalModel,
      mode: modeVal,
    };
    if (customName) body.name = customName;
    if (customProtocol) body.protocol = customProtocol;
    const cfg = await api("/agent/config", {
      method: "PUT",
      body: JSON.stringify(body),
    });
    if (keyInput) keyInput.value = "";
    applyAgentConfigPayload(cfg);
    const msg = `✓ 已切换至 ${cfg.provider_name}（${cfg.model_label || cfg.model}${cfg.masked_key ? " · " + cfg.masked_key : ""}）`;
    if (hintEl) hintEl.textContent = msg;
    toast(`${cfg.provider_name} 接口配置已保存`);
    if (scope === "quick" && cfg.has_api_key) $("agentQuickCfg").hidden = true;
  } catch (err) {
    if (hintEl) hintEl.textContent = `✕ ${err.message}`;
    toast(err.message, true);
  }
}

async function testAgentProviderFrom(scope, btn) {
  const hintEl = $(scope === "settings" ? "sAgentTestResult" : "agentQuickHintText");
  const labelNode = btn.querySelector("span") || btn;
  btn.disabled = true;
  const orig = labelNode.textContent;
  labelNode.textContent = "测速中…";
  try {
    const { prov, finalModel, baseUrl, rawKey, customProtocol } = collectAgentFormPayload(scope);
    const res = await api("/agent/test", {
      method: "POST",
      body: JSON.stringify({
        provider: prov,
        base_url: baseUrl,
        api_key: rawKey,
        model: finalModel,
        protocol: customProtocol || undefined,
      }),
    });
    const msg = `✓ ${res.provider_name || prov} 接口连通正常（${res.model} · ${res.latency_ms}ms）`;
    if (hintEl) hintEl.textContent = msg;
    toast(msg);
  } catch (err) {
    if (hintEl) hintEl.textContent = `✕ ${err.message}`;
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    labelNode.textContent = orig;
  }
}

async function fetchAgentModelsFrom(scope, btn) {
  const isSettings = scope === "settings";
  const hintEl = $(isSettings ? "sAgentTestResult" : "agentQuickHintText");
  const prov = $(isSettings ? "sAgentProvider" : "agentQuickProvider")?.value || agentState.provider;
  const baseUrl = ($(isSettings ? "sAgentBaseUrl" : "agentQuickBaseUrl")?.value || "").trim();
  const keyInput = $(isSettings ? "sDeepseekKey" : "agentQuickKey");
  const rawKey = (keyInput?.value || "").trim();
  const labelNode = btn.querySelector("span") || btn;
  btn.disabled = true;
  const orig = labelNode.textContent;
  labelNode.textContent = "拉取中…";
  try {
    const provObj = findAgentProvider(prov);
    const customProtocol = isSettings && isCustomAgentProvider(provObj) ? ($("sAgentCustomProtocol")?.value || "openai") : undefined;
    const res = await api("/agent/fetch-models", {
      method: "POST",
      body: JSON.stringify({
        provider: prov,
        base_url: baseUrl,
        api_key: rawKey,
        protocol: customProtocol,
      }),
    });
    if (keyInput && rawKey) keyInput.value = "";
    if (res.config && Array.isArray(res.config.providers)) {
      agentState.providers = res.config.providers;
    }
    const picked = $(isSettings ? "sDeepseekModel" : "agentQuickModel")?.value;
    const fetchedIds = new Set((res.models || []).map((m) => m.id));
    const preferMod = (picked && fetchedIds.has(picked)) ? picked : (res.models?.[0]?.id || "");
    syncProviderFormScope(scope, prov, preferMod);
    const otherScope = isSettings ? "quick" : "settings";
    const otherProv = $(otherScope === "settings" ? "sAgentProvider" : "agentQuickProvider")?.value;
    if (otherProv === prov) {
      syncProviderFormScope(otherScope, prov, preferMod);
    }
    syncAgentModeUI();
    const msg = `✓ 已从接口拉取 ${res.count} 个可用模型`;
    if (hintEl) hintEl.textContent = msg;
    toast(msg);
  } catch (err) {
    if (hintEl) hintEl.textContent = `✕ ${err.message}`;
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    labelNode.textContent = orig;
  }
}

$("sSaveDeepseekBtn").onclick = () => saveAgentProviderFrom("settings");
$("sTestDeepseekBtn").onclick = (e) => testAgentProviderFrom("settings", e.currentTarget);
$("sFetchModelsBtn").onclick = (e) => fetchAgentModelsFrom("settings", e.currentTarget);

if ($("sAddCustomProviderBtn")) {
  $("sAddCustomProviderBtn").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/agent/providers", {
        method: "POST",
        body: JSON.stringify({ activate: true }),
      });
      if (res?.config) applyAgentConfigPayload(res.config);
      if (res?.id) syncProviderFormScope("settings", res.id);
      const nameInput = $("sAgentCustomName");
      if (nameInput) {
        nameInput.focus();
        nameInput.select();
      }
      if ($("sAgentTestResult")) {
        $("sAgentTestResult").textContent = `已新增「${res?.provider?.name || "自定义兼容接口"}」，填写名称、Base URL 与 API Key 后保存即可`;
      }
      toast(`已新增自定义接口：${res?.provider?.name || ""}`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  };
}

let _delCustomArmTimer = null;
if ($("sDeleteCustomProviderBtn")) {
  $("sDeleteCustomProviderBtn").onclick = async (e) => {
    const btn = e.currentTarget;
    const pid = $("sAgentProvider")?.value || "";
    const provObj = findAgentProvider(pid);
    if (!provObj?.deletable) return;
    if (btn.dataset.armed !== "1") {
      btn.dataset.armed = "1";
      btn.textContent = "再点确认删除";
      clearTimeout(_delCustomArmTimer);
      _delCustomArmTimer = setTimeout(() => {
        btn.dataset.armed = "0";
        btn.textContent = "删除此接口";
      }, 3000);
      return;
    }
    clearTimeout(_delCustomArmTimer);
    btn.disabled = true;
    try {
      const res = await api(`/agent/providers/${encodeURIComponent(pid)}`, { method: "DELETE" });
      if (res?.config) applyAgentConfigPayload(res.config);
      if ($("sAgentTestResult")) {
        $("sAgentTestResult").textContent = `✓ 已删除「${provObj.name}」`;
      }
      toast(`已删除自定义接口：${provObj.name}`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.dataset.armed = "0";
      btn.textContent = "删除此接口";
    }
  };
}

$("agentResetBtn").onclick = async () => {
  ++historySelection;
  if (agentState.streaming) await stopAgentStream();
  try {
    const res = await api("/agent/reset", { method: "POST", body: JSON.stringify({ session_id: agentState.sessionId }) });
    agentState.sessionId = res.session_id || "";
  } catch (_) {
    agentState.sessionId = "";
  }
  agentState.title = "新对话";
  agentState.awaitingConfirmPids.clear();
  agentState.windowFrames.clear();
  agentState.activeMonitorPid = "";
  agentState.userChoseSingle = false;
  for (const pid of [...agentMonitorStreams.keys()]) teardownMonitorStream(pid);
  if ($("agentMonitorTabs")) $("agentMonitorTabs").dataset.sig = "";
  if ($("agentMonitorGrid")) $("agentMonitorGrid").dataset.sig = "";
  syncAgentModeUI();
  $("agentTimeline").replaceChildren();
  $("agentWelcome").hidden = false;
  syncAgentModeUI();
  $("agentLiveMonitor").hidden = true;
  if (!agentState.monitorHiddenByUser) syncRunningWindowsToMonitor();
  toast("已开启新对话");
};

