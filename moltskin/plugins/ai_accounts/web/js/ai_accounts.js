/* ============================================================================
 * AI 多账号与额度工作台插件前端控制器 (Zero-Build, Strict CSP-Safe)
 * ============================================================================ */
(function initAiAccountsPlugin() {
  "use strict";

  const EXT_API = "/ext/ai-accounts";

  const aia = {
    providers: [],
    accounts: [],
    allAccounts: [],
    stats: { total: 0, running: 0, authenticated: 0, healthy: 0, exhausted: 0, alerts: 0 },
    settings: { sync_interval_mins: 0, default_run_mode: "web", auto_launch_on_smart_switch: false, warm_pool_limit: 3 },
    activeProviderFilter: "all",
    searchQuery: "",
    activeAccountId: localStorage.getItem("moltskin.aia.activeId") || "",
    stageMode: localStorage.getItem("moltskin.aia.stageMode") || "dock", // dock | embed | window
    stageView: localStorage.getItem("moltskin.aia.stageView") === "web" ? "web" : "quota", // dock | web | quota
    detailOpen: false,
    sortByQuota: false,
    embedAccountId: "",
    activateSeq: 0,
    refreshing: new Set(),
    addTab: "new",
    pageOpen: false,
    restoredAgentDock: false,
    busyIds: new Set(),
  };

  /* ---- Side-by-Side Docked True Chromium 159 Workspace State ---- */
  const dock = {
    active: false,
    savedBounds: null,
    panelBounds: null,
    watchTimer: null,
    resizeTimer: null,
    lastWatchKey: "",
  };

  /* ---- Embedded Live Chromium Viewport State (reuses Moltskin binary WS bridge) ---- */
  const embed = {
    profileId: "",
    lastStreamProfileId: "",
    targetId: "",
    ws: null,
    connectSeq: 0,
    connectedAt: 0,
    reconnectTimer: null,
    resizeTimer: null,
    resizeObserver: null,
    lastFitW: 0,
    lastFitH: 0,
    decoding: false,
    latestBuf: null,
    deviceWidth: 1280,
    deviceHeight: 800,
    pendingMove: null,
    moveRaf: 0,
    wheelAcc: null,
    wheelRaf: 0,
    composing: false,
    frameCache: new Map(), // accountId -> ImageBitmap (0ms instant switch preview)
    touchedProfiles: new Set(), // relays to release cleanly when leaving AI Accounts page
    decoder: new TextDecoder("utf-8"),
  };

  const PROVIDER_UI_ORDER = [
    "chatgpt", "claude", "gemini", "muse", "cue", "hark",
    "deepseek", "grok", "xiaodou", "perplexity", "instinct",
  ];
  const QUICK_CREATE_PROVIDERS = [
    "chatgpt", "claude", "gemini",
    "muse", "cue", "hark",
    "deepseek", "grok", "xiaodou",
  ];

  function sortProvidersForUi(list) {
    return [...(list || [])].sort((a, b) => {
      if (Boolean(a.is_custom) !== Boolean(b.is_custom)) return a.is_custom ? 1 : -1;
      const ra = PROVIDER_UI_ORDER.indexOf(a.id || a.provider_id);
      const rb = PROVIDER_UI_ORDER.indexOf(b.id || b.provider_id);
      const ka = ra >= 0 ? ra : PROVIDER_UI_ORDER.length + 1;
      const kb = rb >= 0 ? rb : PROVIDER_UI_ORDER.length + 1;
      if (ka !== kb) return ka - kb;
      return String(a.name || "").localeCompare(String(b.name || ""));
    });
  }

  function providerById(pid) {
    return aia.providers.find((p) => p.id === pid) || null;
  }

  function getActiveAccount() {
    return aia.accounts.find((x) => x.id === aia.activeAccountId) || null;
  }

  function iconHref(iconName) {
    if (!iconName) return "#i-ai-custom";
    if (iconName.startsWith("b-")) return `#${iconName}`;
    return `#i-${iconName}`;
  }

  function quotaTone(left) {
    if (!Number.isFinite(left)) return "";
    if (left <= 0) return "err";
    return left < 20 ? "warn" : "ok";
  }

  function remaining(acc) {
    const pct = acc.quota_remaining_percent;
    return Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : null;
  }

  function accountStatusText(acc) {
    if (acc.auth_state === "logged_out" || (acc.auth_state === "authenticated" && acc.cookie_expiry?.expired)) {
      return { text: "登录已失效", tone: "err" };
    }
    if (acc.auth_state === "error" || acc.last_error) return { text: "同步失败", tone: "err" };
    if (acc.cooldown_remaining_secs > 0) return { text: "冷却中", tone: "warn" };
    if (acc.exhausted) return { text: "已用尽", tone: "err" };
    if (acc.auth_state !== "authenticated") {
      return { text: Number(acc.cookie_count || 0) > 0 ? "待同步" : "待登录", tone: "" };
    }
    const left = remaining(acc);
    if (left === 0 && acc.has_extra_quota) return { text: "额外额度可用", tone: "ok" };
    if (quotaTone(left) === "warn") return { text: "额度偏低", tone: "warn" };
    return { text: "在线可用", tone: "ok" };
  }

  function setDetails(open) {
    aia.detailOpen = open;
    $("aiaShell").classList.toggle("detail-closed", !open);
    $("aiaDetailCol").hidden = !open;
    $("aiaToggleDetailBtn").setAttribute("aria-expanded", String(open));
    if (open) {
      hideHoverCard();
      renderDetailDrawer();
      $("aiaDetailCloseBtn").focus();
    }
  }

  function providerIcon(acc) {
    if (acc.provider_id === "xiaodou" || acc.provider_id === "doubao") {
      return `<span class="aia-brand aia-brand-img"><img src="/assets/brands/doubao.png" alt=""></span>`;
    }
    const color = ["chatgpt", "grok", "hark"].includes(acc.provider_id) ? "var(--text)" : acc.provider_color;
    return `<span class="aia-brand" style="color:${esc(color)}">
      <svg aria-hidden="true"><use href="${esc(iconHref(acc.provider_icon))}"/></svg>
    </span>`;
  }

  function visibleAccounts() {
    if (!aia.sortByQuota) return aia.accounts;
    return [...aia.accounts].sort((a, b) => (remaining(b) ?? -1) - (remaining(a) ?? -1));
  }

  function clearFilters() {
    aia.activeProviderFilter = "all";
    aia.searchQuery = "";
    $("aiaSearchInput").value = "";
    $("aiaProviderFilter").value = "all";
  }

  function renderPlatformRail() {
    const rail = $("aiaRail");
    if (!rail) return;
    const total = aia.allAccounts.length;
    const withAccounts = aia.providers.filter((p) => p.count > 0);
    const activeIds = new Set(withAccounts.map((p) => p.id));
    const quickOthers = QUICK_CREATE_PROVIDERS
      .map((id) => providerById(id))
      .filter((p) => p && !activeIds.has(p.id));

    const allBtn = `<button type="button" class="aia-rail-btn ${aia.activeProviderFilter === "all" ? "active" : ""}" data-aia-rail="all" title="全部 AI 平台 (${total})">
      <svg class="i" aria-hidden="true"><use href="#i-aia-overview"/></svg>
      ${total > 0 ? `<span class="aia-rail-cnt">${total > 99 ? "99+" : total}</span>` : ""}
    </button>`;

    const activeBtns = withAccounts.map((p) => `
      <button type="button" class="aia-rail-btn ${aia.activeProviderFilter === p.id ? "active" : ""}" data-aia-rail="${esc(p.id)}" title="${esc(p.name)} (${p.count} 个账号)">
        ${providerIcon({ provider_id: p.id, provider_color: p.color, provider_icon: p.icon })}
        <span class="aia-rail-cnt">${p.count > 99 ? "99+" : p.count}</span>
      </button>`).join("");

    const quickBtns = quickOthers.map((p) => `
      <button type="button" class="aia-rail-btn" data-aia-rail-add="${esc(p.id)}" title="快速添加 ${esc(p.name)} 账号" style="opacity:.62">
        ${providerIcon({ provider_id: p.id, provider_color: p.color, provider_icon: p.icon })}
      </button>`).join("");

    rail.innerHTML = [
      allBtn,
      activeBtns ? `<span class="aia-rail-sep" aria-hidden="true"></span>${activeBtns}` : "",
      quickBtns ? `<span class="aia-rail-sep" aria-hidden="true"></span>${quickBtns}` : "",
    ].join("");
  }

  function renderPoolBar() {
    const bar = $("aiaPoolBar");
    if (!bar) return;
    const running = aia.allAccounts.filter((x) => x.profile_status === "running").length;
    const limit = Number(aia.settings?.warm_pool_limit || 3);
    bar.hidden = running === 0;
    if (running > 0 && $("aiaPoolText")) {
      $("aiaPoolText").textContent = `热驻留 ${running}/${limit} · 秒切就绪`;
    }
  }

  // The state endpoint already returns all accounts. Filter immediately so
  // an earlier search cannot undo a subsequent account switch.
  function applyFilters() {
    const query = aia.searchQuery.trim().toLowerCase();
    aia.accounts = aia.allAccounts.filter((acc) => {
      if (aia.activeProviderFilter !== "all" && acc.provider_id !== aia.activeProviderFilter) return false;
      return !query || [acc.display_name, acc.email, acc.profile_name, acc.provider_name,
        acc.provider_short, acc.proxy_name, acc.proxy_exit_ip, acc.proxy_country]
        .some((value) => value?.toLowerCase().includes(query));
    });
    const previousId = aia.activeAccountId;
    if (!getActiveAccount()) {
      aia.activeAccountId = visibleAccounts()[0]?.id || "";
      aia.embedAccountId = "";
      setDetails(false);
    }
    if (dock.active && aia.activeAccountId && previousId !== aia.activeAccountId) {
      dockActiveAccount(getActiveAccount());
    }
    renderPlatformRail();
    renderPoolBar();
    renderAccountList();
    renderStageHeaderAndBody();
    if (aia.detailOpen) renderDetailDrawer();
  }

  let loadVersion = 0;
  async function loadState({ silent = false } = {}) {
    const version = ++loadVersion;
    try {
      const data = await api(`${EXT_API}/state`);
      if (version !== loadVersion) return;
      aia.providers = sortProvidersForUi(data.providers || []);
      // Keep the platform rail stable while surfacing new accounts across all providers.
      aia.allAccounts = (data.accounts || []).sort((a, b) =>
        Number(b.pinned) - Number(a.pinned) || String(b.created_at).localeCompare(String(a.created_at)));
      aia.stats = data.stats;
      aia.settings = data.settings;
      setNavBadge("navAiAccountsCount", aia.stats.total);
      const badge = $("aiaOverviewAlertBadge");
      badge.hidden = !aia.stats.alerts;
      badge.textContent = aia.stats.alerts > 99 ? "99+" : String(aia.stats.alerts);

      const filter = $("aiaProviderFilter");
      filter.options.length = 1;
      for (const p of aia.providers) {
        if (p.count || p.id === aia.activeProviderFilter) filter.add(new Option(p.short_name, p.id));
      }
      filter.value = aia.activeProviderFilter;
      applyFilters();
    } catch (err) {
      if (!silent && version === loadVersion) toast(err.message, true);
    }
  }

  function renderAccountList() {
    const host = $("aiaAccountGroups");
    const focused = host.contains(document.activeElement) && document.activeElement.dataset.aiaAccount;
    hideHoverCard();
    $("aiaCount").textContent = String(aia.accounts.length);
    $("aiaSortQuotaBtn").setAttribute("aria-pressed", String(aia.sortByQuota));
    $("aiaSortQuotaBtn").querySelector("span").textContent = aia.sortByQuota ? "恢复默认" : "额度排序";
    const listHtml = visibleAccounts().map((acc) => {
      const active = acc.id === aia.activeAccountId;
      const left = remaining(acc);
      const state = accountStatusText(acc);
      const label = acc.exhausted
        ? "已用尽"
        : left === null
          ? (acc.auth_state === "unknown" && !acc.cookie_count ? "待登录" : "待同步")
          : `剩 ${left}%`;
      const title = `${acc.provider_short} · ${acc.display_name}`;
      const isRunning = acc.profile_status === "running";
      const flag = isRunning ? "运行中" : "";
      const alert = state.tone === "err" || acc.cooldown_remaining_secs > 0;
      const tag = alert && state.text !== label ? state.text : flag;
      const shortReset = String(acc.reset_text || "")
        .replace(/^Weekly limit resets on\s+/i, "")
        .replace(/^Resets\s+/i, "")
        .replace(/\s*重置$/, "")
        .trim();
      const rowHint = aia.stageView === "dock"
        ? "点击秒切右侧真窗 · 再次点击对齐窗口"
        : "双击进入贴合真窗";
      return `<button type="button" class="aia-row ${active ? "active" : ""}" data-aia-account="${esc(acc.id)}" aria-pressed="${active}" title="${esc(title)}（${rowHint}）">
        <span class="aia-brand-wrap">
          ${providerIcon(acc)}
          ${isRunning ? '<i class="aia-live-dot" title="后台热驻留 · 秒切就绪"></i>' : ""}
        </span>
        <span class="aia-row-main">
          <span class="aia-row-top">
            <strong data-no-i18n>${esc(title)}</strong>
            ${acc.pinned ? '<svg class="i"><use href="#i-pin"/></svg>' : ""}
            ${tag ? `<small class="${alert ? state.tone : "ok"}">${esc(tag)}</small>` : ""}
            ${active ? '<svg class="i"><use href="#i-check"/></svg>' : ""}
          </span>
          <span class="aia-row-quota ${quotaTone(left)}">
            <span class="aia-mini-bar"><span style="width:${left ?? 0}%"></span></span>
            <span>${esc(label)}</span>
            ${shortReset ? `<span class="aia-row-reset" title="${esc(acc.reset_text)}">${esc(shortReset)}</span>` : ""}
          </span>
        </span>
      </button>`;
    }).join("");
    if (host.dataset.sig !== listHtml) {
      host.dataset.sig = listHtml;
      host.innerHTML = listHtml;
      if (focused) Array.from(host.children).find((el) => el.dataset.aiaAccount === focused)?.focus({ preventScroll: true });
    }
  }

  /* ---------------- Hover Quota Detail Card ---------------- */
  function showHoverCard(rowEl, accountId) {
    const card = $("aiaHoverCard");
    if (!card) return;
    const acc = aia.accounts.find((x) => x.id === accountId);
    if (!acc) return;
    const d = acc.quota_detail;
    const st = accountStatusText(acc);
    const used = d?.plan_used_percent ?? acc.quota_used_percent;
    const tone = quotaTone(Number.isFinite(used) ? 100 - used : null);

    let quotaHtml = "";
    if (d) {
      const pct = typeof d.plan_used_percent === "number" ? Math.max(0, Math.min(100, d.plan_used_percent)) : null;
      quotaHtml = `<div class="aia-qbar-wrap">
        <div class="aia-qbar-top"><strong>${esc(d.plan_label || "套餐额度")}</strong><span>${esc(d.plan_value || "")}</span></div>
        ${pct !== null ? `<div class="aia-qbar-track"><div class="aia-qbar-fill ${tone}" style="width:${pct}%"></div></div>` : ""}
        ${d.plan_subtext ? `<div class="aia-qbar-foot"><span>${esc(d.plan_subtext)}</span></div>` : ""}
      </div>`;
      if (d.extra_label || d.extra_value) {
        const ep = typeof d.extra_used_percent === "number" ? Math.max(0, Math.min(100, d.extra_used_percent)) : null;
        quotaHtml += `<div class="aia-qbar-wrap" style="padding-top:4px;border-top:1px solid var(--border-soft)">
          <div class="aia-qbar-top"><span>${esc(d.extra_label || "额外额度")}</span><span>${esc(d.extra_value || "")}</span></div>
          ${ep !== null ? `<div class="aia-qbar-track"><div class="aia-qbar-fill" style="width:${ep}%"></div></div>` : ""}
          ${d.extra_subtext ? `<div class="aia-qbar-foot"><span>${esc(d.extra_subtext)}</span></div>` : ""}
        </div>`;
      }
    } else {
      quotaHtml = `<div class="aia-kv"><span class="aia-kv-k">额度</span><span class="aia-kv-v">${esc(acc.quota_text || "点击「刷新额度」同步")}</span></div>`;
    }

    card.innerHTML = `
      <div class="aia-card-head">
        <strong data-no-i18n class="aia-card-title">${esc(acc.display_name)}</strong>
        <span class="aia-plat-pill">${esc(acc.provider_short)}</span>
      </div>
      <div class="aia-kv"><span class="aia-kv-k">状态</span><span class="aia-kv-v ${st.tone}">${esc(st.text)}</span></div>
      ${quotaHtml}
      <div class="aia-kv"><span class="aia-kv-k">Cookie</span><span class="aia-kv-v">${esc(acc.cookie_expiry?.short || "—")}</span></div>
      <div class="aia-kv"><span class="aia-kv-k">代理</span><span class="aia-kv-v">${esc(acc.proxy_name || acc.proxy_exit_ip || "直连网络")}</span></div>
    `;
    card.hidden = false;
    const r = rowEl.getBoundingClientRect();
    const preferred = document.dir === "rtl" ? r.left - card.offsetWidth - 10 : r.right + 10;
    const left = Math.max(12, Math.min(window.innerWidth - card.offsetWidth - 12, preferred));
    const top = Math.max(10, Math.min(window.innerHeight - card.offsetHeight - 10, r.top));
    card.style.left = `${left}px`;
    card.style.top = `${top}px`;
  }

  let hoverTimer;
  function hideHoverCard() {
    clearTimeout(hoverTimer);
    const card = $("aiaHoverCard");
    if (card) card.hidden = true;
  }

  function syncViewToggleUi() {
    const seg = $("aiaViewSeg");
    if (!seg) return;
    seg.querySelectorAll("[data-aia-view]").forEach((btn) => {
      const act = btn.dataset.aiaView === aia.stageView;
      btn.classList.toggle("active", act);
      btn.setAttribute("aria-selected", String(act));
    });
    $("aiaStageCol")?.classList.toggle("is-web-view", aia.stageView === "web");
  }

  function renderStageHeaderAndBody() {
    const acc = getActiveAccount();
    const inWebView = !!acc && aia.pageOpen && (aia.stageView === "web" || acc.id === aia.embedAccountId);
    const liveReady = inWebView && acc.profile_status === "running" && acc.id === aia.embedAccountId;
    syncViewToggleUi();
    $("aiaStageHead").hidden = !acc;
    $("aiaStagePlaceholder").hidden = inWebView;
    $("aiaEmbedChrome").hidden = !inWebView;
    $("aiaEmbedCanvasWrap").hidden = !inWebView;
    $("aiaDashboard").hidden = !acc || inWebView;
    $("aiaEmpty").hidden = !!acc;
    if (!inWebView) teardownEmbedStream();
    if (!acc) {
      const filtered = Boolean(aia.searchQuery || aia.activeProviderFilter !== "all");
      const emptyEl = $("aiaEmpty");
      if (filtered) {
        emptyEl.classList.remove("has-quick");
        emptyEl.innerHTML = `<svg class="i"><use href="#i-ai-hub"/></svg>
          <h2>未找到匹配的账号</h2>
          <button type="button" class="btn" data-aia-clear>清除筛选</button>`;
      } else {
        const quickList = QUICK_CREATE_PROVIDERS.map((id) => providerById(id)).filter(Boolean);
        const quickHtml = quickList.length
          ? `<div class="aia-quick-grid">${quickList.map((p) => `
              <button type="button" class="aia-quick-tile" data-aia-quick-prov="${esc(p.id)}">
                ${providerIcon({ provider_id: p.id, provider_color: p.color, provider_icon: p.icon })}
                <span class="aia-quick-name" data-no-i18n>${esc(p.short_name)}</span>
                <svg class="i" aria-hidden="true"><use href="#i-plus"/></svg>
              </button>`).join("")}</div>`
          : "";
        emptyEl.classList.toggle("has-quick", Boolean(quickHtml));
        emptyEl.innerHTML = `<svg class="i"><use href="#i-ai-hub"/></svg>
          <h2>暂无账号</h2>
          <p class="aia-empty-sub">优先选择同平台剩余额度最多的可用账号</p>
          ${quickHtml}
          <div class="aia-empty-actions">
            <button type="button" class="btn primary" data-aia-empty-add>添加账号</button>
            <button type="button" class="aia-tool" data-aia-empty-discover><svg class="i"><use href="#i-import"/></svg>导入已有窗</button>
            <button type="button" class="aia-tool" data-aia-empty-custom><svg class="i"><use href="#i-globe"/></svg>自定义站点</button>
          </div>`;
      }
      return;
    }

    const left = remaining(acc);
    const label = acc.quota_window_label;
    const plan = label && label !== acc.provider_short ? `${acc.provider_short} · ${label}` : acc.provider_short;
    const status = accountStatusText(acc);
    const identityEl = $("aiaIdentity");
    const idSig = `${acc.id}|${acc.provider_id}|${acc.display_name}|${plan}`;
    if (identityEl.dataset.sig !== idSig) {
      identityEl.dataset.sig = idSig;
      identityEl.innerHTML = `${providerIcon(acc)}<div><strong data-no-i18n title="${esc(acc.display_name)}">${esc(acc.display_name)}</strong>
        <span title="${esc(plan)}">${esc(plan)}</span></div>`;
    }
    $("aiaStatus").className = status.tone;
    $("aiaStatus").textContent = inWebView && left !== null
      ? `${status.text} · 剩 ${left}%`
      : status.text;
    $("aiaStageRefreshQuotaBtn").disabled = aia.refreshing.has(acc.id);
    if (inWebView) {
      if (aia.busyIds.has(acc.id)) return;
      if (liveReady) {
        if (embed.profileId !== acc.profile_id || embed.ws?.readyState > WebSocket.OPEN) {
          connectEmbedStream(acc);
        }
      } else {
        activateAccountForEmbed(acc);
      }
      return;
    }

    const ring = $("aiaRing");
    ring.setAttribute("stroke-dasharray", `${left ?? 0} 100`);
    ring.style.opacity = left ? "1" : "0";
    ring.setAttribute("class", quotaTone(left));
    $("aiaRemainingPct").innerHTML = left === null ? "—" : `${left}<small>%</small>`;
    $("aiaUsageLabel").textContent = left === null ? "额度信息" : "已用额度";
    $("aiaUsed").textContent = left === null
      ? acc.quota_detail?.plan_value || acc.quota_text || (acc.auth_state === "unknown" && !acc.cookie_count ? "请先打开网页登录" : "待同步")
      : `${100 - left}%`;
    $("aiaReset").textContent = acc.reset_text?.replace(/\s*重置$/, "") || "未提供";
    $("aiaExpiry").textContent = acc.cookie_expiry?.short?.replace(/^Cookie\s*/, "") || "未提供";
    const notice = $("aiaQuotaNotice");
    notice.hidden = !(acc.last_error && left !== null);
    notice.textContent = "仅显示上次同步的额度";
    $("aiaDashboard").querySelectorAll("[data-aia-launch-mode]").forEach((btn) => {
      btn.disabled = aia.busyIds.has(acc.id);
    });
    $("aiaDashboard").querySelector("[data-aia-stop-active]").hidden = acc.profile_status !== "running";
  }

  /* ---------------- Embedded Binary WebSocket LiveView Client ---------------- */
  function clearFrameCache() {
    for (const bmp of embed.frameCache.values()) {
      try { bmp.close(); } catch (_) {}
    }
    embed.frameCache.clear();
  }

  function storeCachedFrame(accountId, bmp) {
    if (!accountId || !bmp) return;
    const prev = embed.frameCache.get(accountId);
    if (prev && prev !== bmp) {
      try { prev.close(); } catch (_) {}
    }
    embed.frameCache.delete(accountId);
    embed.frameCache.set(accountId, bmp);
    while (embed.frameCache.size > 10) {
      const oldestKey = embed.frameCache.keys().next().value;
      const oldBmp = embed.frameCache.get(oldestKey);
      embed.frameCache.delete(oldestKey);
      try { oldBmp?.close(); } catch (_) {}
    }
  }

  function paintCachedFrame(accountId) {
    const bmp = embed.frameCache.get(accountId);
    const canvas = $("aiaEmbedCanvas");
    if (!bmp || !canvas) return false;
    try {
      if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
        canvas.width = bmp.width;
        canvas.height = bmp.height;
      }
      const ctx = canvas.getContext("2d", { alpha: false });
      ctx.drawImage(bmp, 0, 0);
      return true;
    } catch (_) {
      embed.frameCache.delete(accountId);
      return false;
    }
  }

  function releaseAllEmbedRelays() {
    const pids = new Set(embed.touchedProfiles);
    if (embed.profileId) pids.add(embed.profileId);
    if (embed.lastStreamProfileId) pids.add(embed.lastStreamProfileId);
    embed.touchedProfiles.clear();
    embed.lastStreamProfileId = "";
    for (const pid of pids) {
      api(`/profiles/${encodeURIComponent(pid)}/live`, { method: "DELETE" }).catch(() => {});
    }
  }

  function teardownEmbedStream({ releaseIdleRelay = false } = {}) {
    embed.connectSeq += 1;
    if (embed.reconnectTimer) {
      clearTimeout(embed.reconnectTimer);
      embed.reconnectTimer = null;
    }
    if (embed.resizeTimer) {
      clearTimeout(embed.resizeTimer);
      embed.resizeTimer = null;
    }
    if (embed.moveRaf) {
      cancelAnimationFrame(embed.moveRaf);
      embed.moveRaf = 0;
    }
    if (embed.wheelRaf) {
      cancelAnimationFrame(embed.wheelRaf);
      embed.wheelRaf = 0;
    }
    embed.pendingMove = null;
    embed.wheelAcc = null;
    embed.latestBuf = null;
    if (embed.ws) {
      const old = embed.ws;
      embed.ws = null;
      old.onopen = old.onmessage = old.onerror = old.onclose = null;
      try { old.close(); } catch (_) {}
    }
    embed.profileId = "";
    embed.targetId = "";
    if (releaseIdleRelay) {
      releaseAllEmbedRelays();
    }
  }

  function setEmbedStatus(text, isLive = false) {
    const el = $("aiaEmbedStatus");
    if (!el) return;
    el.textContent = text;
    el.classList.toggle("live", isLive);
  }

  function applyEmbedMeta(meta) {
    if (!meta) return;
    if (meta.target_id) embed.targetId = meta.target_id;
    if (meta.viewport?.width && meta.viewport?.height) {
      embed.deviceWidth = meta.viewport.width;
      embed.deviceHeight = meta.viewport.height;
    }
    const urlInput = $("aiaEmbedUrlInput");
    if (meta.url && urlInput && document.activeElement !== urlInput) {
      urlInput.value = meta.url;
    }
    if (Array.isArray(meta.tabs) && $("aiaEmbedTabs")) {
      const tabsEl = $("aiaEmbedTabs");
      const sig = meta.tabs.map((t) => `${t.target_id}:${t.active ? 1 : 0}:${t.title || t.url || ""}`).join("|");
      if (tabsEl.dataset.sig !== sig) {
        tabsEl.dataset.sig = sig;
        const tabsHtml = meta.tabs.map((t) => {
          const label = String(t.title || t.url || "新标签页").slice(0, 26);
          return `<div class="aia-embed-tab ${t.active ? "active" : ""}" role="tab" aria-selected="${t.active ? "true" : "false"}" data-aia-tab="${esc(t.target_id)}" title="${esc(t.url || label)}">
            <span class="aia-embed-tab-title">${esc(label)}</span>
            <button type="button" class="aia-embed-tab-x" data-aia-tab-close="${esc(t.target_id)}" title="关闭标签页" aria-label="关闭标签页"><svg class="i"><use href="#i-x"/></svg></button>
          </div>`;
        }).join("");
        tabsEl.innerHTML = `${tabsHtml}<button type="button" class="aia-embed-tab-add" data-aia-tab-new="1" title="新建标签页" aria-label="新建标签页"><svg class="i"><use href="#i-plus"/></svg></button>`;
      }
    }
  }

  async function pumpEmbedFrames() {
    if (embed.decoding) return;
    embed.decoding = true;
    const canvas = $("aiaEmbedCanvas");
    if (!canvas) { embed.decoding = false; return; }
    const ctx = canvas.getContext("2d", { alpha: false });
    try {
      while (embed.latestBuf) {
        const buf = embed.latestBuf;
        embed.latestBuf = null;
        if (buf.byteLength < 8) continue;
        const metaLen = new DataView(buf, 0, 4).getUint32(0, false);
        if (4 + metaLen >= buf.byteLength) continue;
        let header;
        try {
          header = JSON.parse(embed.decoder.decode(new Uint8Array(buf, 4, metaLen)));
        } catch (_) { continue; }
        if (header.w > 0 && header.h > 0) {
          embed.deviceWidth = header.w;
          embed.deviceHeight = header.h;
        }
        const urlInput = $("aiaEmbedUrlInput");
        if (header.url && urlInput && document.activeElement !== urlInput) {
          urlInput.value = header.url;
        }
        const blob = new Blob([new Uint8Array(buf, 4 + metaLen)], { type: "image/jpeg" });
        if (typeof createImageBitmap === "function") {
          const source = embed.ws;
          const accountAtDecode = aia.embedAccountId;
          const bmp = await createImageBitmap(blob);
          if (source !== embed.ws) {
            bmp.close();
            continue;
          }
          const needResize = canvas.width === 0 || canvas.height === 0
            || Math.abs((bmp.width / bmp.height) - (canvas.width / canvas.height)) > 0.015
            || bmp.width > canvas.width;
          if (needResize) {
            canvas.width = bmp.width;
            canvas.height = bmp.height;
          }
          ctx.drawImage(bmp, 0, 0, canvas.width, canvas.height);
          storeCachedFrame(accountAtDecode, bmp);
        }
        const overlay = $("aiaEmbedOverlay");
        if (overlay) {
          overlay.hidden = true;
          overlay.classList.remove("subtle");
        }
        setEmbedStatus("实时投屏", true);
      }
    } catch (_) {
      /* ignore transient decode errors */
    } finally {
      embed.decoding = false;
      if (embed.latestBuf) pumpEmbedFrames();
    }
  }

  function ensureEmbedResizeObserver() {
    if (embed.resizeObserver || typeof ResizeObserver !== "function") return;
    const wrap = $("aiaEmbedCanvasWrap");
    if (!wrap) return;
    embed.resizeObserver = new ResizeObserver(() => {
      if (!aia.pageOpen || !embed.profileId || !embed.ws || embed.ws.readyState !== WebSocket.OPEN) return;
      if (performance.now() - embed.connectedAt < 800) return;
      const w = Math.max(500, Math.round(wrap.clientWidth || 0));
      const h = Math.max(360, Math.round(wrap.clientHeight || 0));
      if (!w || !h) return;
      if (Math.abs(w - embed.lastFitW) <= 28 && Math.abs(h - embed.lastFitH) <= 28) return;
      clearTimeout(embed.resizeTimer);
      embed.resizeTimer = setTimeout(() => {
        if (!aia.pageOpen || !embed.profileId || !embed.ws || embed.ws.readyState !== WebSocket.OPEN) return;
        embed.lastFitW = w;
        embed.lastFitH = h;
        const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
        embedControl("fit_viewport", { width: w, height: h, dpr, quality: 85 });
      }, 350);
    });
    embed.resizeObserver.observe(wrap);
  }

  // A profile can host multiple providers. Keep project tabs intact and never use
  // shared sign-in domains (e.g. accounts.google.com) to identify a provider.
  async function providerTab(acc, isCurrent, { cold = false, activate = false } = {}) {
    if (!acc.entry_url) return "";
    const entry = new URL(acc.entry_url);
    const custom = providerById(acc.provider_id)?.is_custom;
    const path = `/profiles/${encodeURIComponent(acc.profile_id)}/pages`;
    const matches = (tab) => {
      try {
        const url = new URL(tab.url);
        return url.origin === entry.origin && (!custom || url.href === entry.href);
      } catch (_) { return false; }
    };
    // A just-launched Chromium may still expose an empty target before the startup URL.
    for (let attempt = 0; isCurrent(); attempt++) {
      const { pages = [] } = await api(path);
      if (!isCurrent()) return "";
      const tab = pages.find(matches);
      if (tab) {
        if (activate) await api(path + "/activate", {
          method: "POST", body: JSON.stringify({ target_id: tab.target_id }),
        });
        return tab.target_id;
      }
      if (!cold || attempt >= 6 || pages.some((p) => /^https?:/.test(p.url))) break;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    if (!isCurrent()) return "";
    const created = await api(path, {
      method: "POST", body: JSON.stringify({ url: entry.href, background: !activate }),
    });
    return created.target_id;
  }

  async function connectEmbedStream(acc, cold = false) {
    const profileId = acc.profile_id;
    teardownEmbedStream();
    const cseq = ++embed.connectSeq;
    embed.profileId = profileId;
    embed.lastStreamProfileId = profileId;
    embed.touchedProfiles.add(profileId);
    embed.connectedAt = performance.now();
    ensureEmbedResizeObserver();

    const hadCached = paintCachedFrame(acc.id);
    if (!hadCached) {
      $("aiaEmbedCanvas").width = 0;
      $("aiaEmbedUrlInput").value = "";
      const tabsEl = $("aiaEmbedTabs");
      if (tabsEl) {
        tabsEl.dataset.sig = "";
        tabsEl.replaceChildren();
      }
    }
    const overlay = $("aiaEmbedOverlay");
    if (overlay) {
      overlay.hidden = false;
      overlay.classList.toggle("subtle", hadCached);
      $("aiaEmbedOverlayText").textContent = hadCached ? "秒切同步实时画面…" : "正在连接隔离浏览器实时视口…";
    }
    setEmbedStatus(hadCached ? "秒切中…" : "连接中…", false);
    try {
      const wrap = $("aiaEmbedCanvasWrap");
      const sw = Math.max(640, Math.round(wrap?.clientWidth || 1080));
      const sh = Math.max(420, Math.round(wrap?.clientHeight || 720));
      const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
      embed.lastFitW = sw;
      embed.lastFitH = sh;
      const current = () => cseq === embed.connectSeq && aia.pageOpen && aia.activeAccountId === acc.id;
      const targetId = await providerTab(acc, current, { cold });
      if (!current()) return;
      const sess = await api(`/profiles/${encodeURIComponent(profileId)}/live/session`, {
        method: "POST",
        body: JSON.stringify({ width: sw, height: sh, dpr, quality: 85, target_id: targetId }),
      });
      if (cseq !== embed.connectSeq || !aia.pageOpen || embed.profileId !== profileId) return;
      applyEmbedMeta(sess);
      const wsUrl = sess.ws_url || "";
      if (!wsUrl) {
        embed.profileId = "";
        setEmbedStatus("投屏不可用", false);
        return;
      }
      if (embed.ws) {
        const stale = embed.ws;
        embed.ws = null;
        stale.onopen = stale.onmessage = stale.onerror = stale.onclose = null;
        try { stale.close(); } catch (_) {}
      }
      const ws = new WebSocket(wsUrl);
      ws.binaryType = "arraybuffer";
      embed.ws = ws;
      embed.connectedAt = performance.now();
      ws.onopen = () => {
        if (embed.ws === ws) setEmbedStatus("已连接", true);
      };
      ws.onmessage = (ev) => {
        if (embed.ws !== ws) return;
        if (ev.data instanceof ArrayBuffer) {
          embed.latestBuf = ev.data;
          pumpEmbedFrames();
        } else if (typeof ev.data === "string") {
          try {
            const msg = JSON.parse(ev.data);
            if (msg.type === "meta") applyEmbedMeta(msg);
          } catch (_) {}
        }
      };
      ws.onclose = () => {
        if (embed.ws === ws) {
          embed.ws = null;
          embed.profileId = "";
          setEmbedStatus("连接已断开", false);
        }
      };
    } catch (err) {
      if (cseq !== embed.connectSeq || embed.profileId !== profileId) return;
      embed.profileId = "";
      setEmbedStatus("连接失败", false);
      if (overlay) overlay.classList.remove("subtle");
      if ($("aiaEmbedOverlayText")) $("aiaEmbedOverlayText").textContent = err.message || "无法连接实时视口";
    }
  }

  function embedCoords(ev) {
    const canvas = $("aiaEmbedCanvas");
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return { x: 0, y: 0 };
    const ratioCanvas = canvas.width && canvas.height ? canvas.width / canvas.height : (embed.deviceWidth / embed.deviceHeight);
    const ratioRect = rect.width / rect.height;
    let drawW = rect.width;
    let drawH = rect.height;
    let offX = 0;
    let offY = 0;
    if (ratioRect > ratioCanvas) {
      drawW = rect.height * ratioCanvas;
      offX = (rect.width - drawW) / 2;
    } else {
      drawH = rect.width / ratioCanvas;
      offY = (rect.height - drawH) / 2;
    }
    const x = Math.max(0, Math.min(embed.deviceWidth, ((ev.clientX - rect.left - offX) / drawW) * embed.deviceWidth));
    const y = Math.max(0, Math.min(embed.deviceHeight, ((ev.clientY - rect.top - offY) / drawH) * embed.deviceHeight));
    return { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10 };
  }

  function embedSendInput(events) {
    if (!embed.profileId || !events.length) return;
    if (embed.ws && embed.ws.readyState === WebSocket.OPEN) {
      embed.ws.send(JSON.stringify({ type: "input", events }));
    }
  }

  function embedControl(action, extra = {}) {
    if (!embed.profileId) return;
    if (embed.ws && embed.ws.readyState === WebSocket.OPEN) {
      embed.ws.send(JSON.stringify({ type: "control", action, ...extra }));
      return;
    }
    api(`/profiles/${encodeURIComponent(embed.profileId)}/live/control`, {
      method: "POST",
      body: JSON.stringify({ action, ...extra }),
    }).then(applyEmbedMeta).catch((err) => toast(err.message, true));
  }

  function bindEmbedCanvasInput() {
    const canvas = $("aiaEmbedCanvas");
    const ime = $("aiaEmbedImeInput");
    if (!canvas) return;

    const mods = (ev) => (ev.altKey ? 1 : 0) | (ev.ctrlKey ? 2 : 0) | (ev.metaKey ? 4 : 0) | (ev.shiftKey ? 8 : 0);
    const btnName = (b) => (b === 2 ? "right" : b === 1 ? "middle" : "left");

    canvas.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      canvas.focus({ preventScroll: true });
      if (ime) ime.focus({ preventScroll: true });
      const { x, y } = embedCoords(ev);
      embedSendInput([{ kind: "mouse", type: "mousePressed", x, y, button: btnName(ev.button), clickCount: ev.detail || 1, modifiers: mods(ev) }]);
    });
    canvas.addEventListener("pointerup", (ev) => {
      const { x, y } = embedCoords(ev);
      embedSendInput([{ kind: "mouse", type: "mouseReleased", x, y, button: btnName(ev.button), clickCount: ev.detail || 1, modifiers: mods(ev) }]);
    });
    canvas.addEventListener("pointermove", (ev) => {
      embed.pendingMove = { ...embedCoords(ev), modifiers: mods(ev) };
      if (!embed.moveRaf) {
        embed.moveRaf = requestAnimationFrame(() => {
          embed.moveRaf = 0;
          if (!embed.pendingMove) return;
          const m = embed.pendingMove;
          embed.pendingMove = null;
          embedSendInput([{ kind: "mouse", type: "mouseMoved", x: m.x, y: m.y, button: "none", modifiers: m.modifiers }]);
        });
      }
    });
    canvas.addEventListener("contextmenu", (ev) => ev.preventDefault());
    canvas.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      const pos = embedCoords(ev);
      if (!embed.wheelAcc) embed.wheelAcc = { x: pos.x, y: pos.y, dx: 0, dy: 0, modifiers: mods(ev) };
      embed.wheelAcc.dx += ev.deltaX;
      embed.wheelAcc.dy += ev.deltaY;
      if (!embed.wheelRaf) {
        embed.wheelRaf = requestAnimationFrame(() => {
          embed.wheelRaf = 0;
          const w = embed.wheelAcc;
          embed.wheelAcc = null;
          if (w) embedSendInput([{ kind: "wheel", x: w.x, y: w.y, deltaX: Math.round(w.dx), deltaY: Math.round(w.dy), modifiers: w.modifiers }]);
        });
      }
    }, { passive: false });

    const onKeyDown = (ev) => {
      if (embed.composing || ev.isComposing || ev.keyCode === 229) return;
      // Preserve global quick-switch shortcuts (Cmd/Ctrl + 1..9 / [ / ]) even while inside embedded browser
      if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && /^[1-9\[\]]$/.test(ev.key)) return;
      const key = ev.key;
      const lower = key.toLowerCase();
      // Let browser fire native paste event on IME sink so clipboard text flows via insertText
      if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && lower === "v") return;

      const vk = ev.keyCode || ev.which;
      const m = mods(ev);
      if ((ev.metaKey || ev.ctrlKey) && !ev.altKey) {
        const cmdMap = {
          a: "selectAll",
          c: "copy",
          x: "cut",
          z: ev.shiftKey ? "redo" : "undo",
          y: "redo",
        };
        const cmd = cmdMap[lower];
        if (cmd) {
          ev.preventDefault();
          embedSendInput([{
            kind: "key",
            type: "rawKeyDown",
            key,
            code: ev.code,
            windowsVirtualKeyCode: vk,
            modifiers: m,
            commands: [cmd],
          }]);
          return;
        }
      }

      ev.preventDefault();
      const isPrintable = key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey;
      if (isPrintable) {
        embedSendInput([
          { kind: "key", type: "rawKeyDown", key, code: ev.code, windowsVirtualKeyCode: vk, modifiers: m },
          { kind: "key", type: "char", key, code: ev.code, text: key, unmodifiedText: key, windowsVirtualKeyCode: vk, modifiers: m },
        ]);
      } else {
        const batch = [{ kind: "key", type: "rawKeyDown", key, code: ev.code, windowsVirtualKeyCode: vk, modifiers: m }];
        if (key === "Enter") {
          batch.push({ kind: "key", type: "char", text: "\r", unmodifiedText: "\r", key: "Enter", windowsVirtualKeyCode: 13, modifiers: m });
        }
        embedSendInput(batch);
      }
    };
    const onKeyUp = (ev) => {
      if (embed.composing || ev.isComposing) return;
      embedSendInput([{ kind: "key", type: "keyUp", key: ev.key, code: ev.code, windowsVirtualKeyCode: ev.keyCode || ev.which, modifiers: mods(ev) }]);
    };
    const onPaste = (ev) => {
      const txt = ev.clipboardData?.getData("text");
      if (txt) {
        ev.preventDefault();
        embedSendInput([{ kind: "insertText", text: txt }]);
      }
    };

    canvas.addEventListener("keydown", onKeyDown);
    canvas.addEventListener("keyup", onKeyUp);
    canvas.addEventListener("paste", onPaste);
    if (ime) {
      ime.addEventListener("compositionstart", () => { embed.composing = true; });
      ime.addEventListener("compositionend", (ev) => {
        embed.composing = false;
        const txt = ev.data || ime.value;
        ime.value = "";
        if (txt) embedSendInput([{ kind: "insertText", text: txt }]);
      });
      ime.addEventListener("paste", onPaste);
      ime.addEventListener("keydown", onKeyDown);
      ime.addEventListener("keyup", onKeyUp);
    }
  }

  /* ---------------- Right Details Panel ("详细信息") ---------------- */
  function renderDetailDrawer() {
    const body = $("aiaDetailBody");
    if (!body) return;
    const acc = getActiveAccount();
    if (!acc) return;

    const st = accountStatusText(acc);
    const ce = acc.cookie_expiry || { tone: "none", short: "未检测到 Cookie" };
    const ceTone = ce.tone === "expired" || ce.tone === "critical" ? "err" : (ce.tone === "warn" ? "warn" : (ce.tone === "normal" ? "ok" : ""));
    const d = acc.quota_detail;
    const usedPct = d?.plan_used_percent ?? acc.quota_used_percent;
    const tone = quotaTone(Number.isFinite(usedPct) ? 100 - usedPct : null);

    let quotaCardInner = "";
    if (d) {
      const fillW = typeof d.plan_used_percent === "number" ? Math.max(0, Math.min(100, d.plan_used_percent)) : 0;
      const pctText = d.plan_value || (typeof d.plan_used_percent === "number" ? `已用 ${d.plan_used_percent}%` : "—");
      quotaCardInner = `
        <div class="aia-qbar-wrap">
          <div class="aia-qbar-top">
            <strong>${esc(d.plan_label || "套餐额度")}</strong>
            <span class="aia-kv-v ${tone}">${esc(pctText)}</span>
          </div>
          ${typeof d.plan_used_percent === "number" ? `<div class="aia-qbar-track"><div class="aia-qbar-fill ${tone}" style="width:${fillW}%"></div></div>` : ""}
          <div class="aia-qbar-foot">
            <span>${esc(d.plan_subtext || "—")}</span>
            ${typeof d.extra_used_percent !== "number" && (d.extra_label || d.extra_value) ? `<span>${esc([d.extra_label, d.extra_value].filter(Boolean).join(" "))}</span>` : ""}
          </div>
        </div>`;
      if (typeof d.extra_used_percent === "number") {
        const ew = Math.max(0, Math.min(100, d.extra_used_percent));
        quotaCardInner += `
          <div class="aia-qbar-wrap" style="padding-top:6px;border-top:1px solid var(--border-soft)">
            <div class="aia-qbar-top">
              <span>${esc(d.extra_label || "额外额度")}</span>
              <span>${esc(d.extra_value || `${ew}%`)}</span>
            </div>
            <div class="aia-qbar-track"><div class="aia-qbar-fill ${quotaTone(100 - ew)}" style="width:${ew}%"></div></div>
            ${d.extra_subtext ? `<div class="aia-qbar-foot"><span>${esc(d.extra_subtext)}</span></div>` : ""}
          </div>`;
      }
    } else {
      quotaCardInner = `<div class="aia-kv"><span class="aia-kv-k">当前额度</span><span class="aia-kv-v">${esc(acc.quota_text || "尚未检测，点击下方刷新")}</span></div>`;
    }
    if (acc.last_error) {
      quotaCardInner += `<div style="font-size:11px;color:var(--warn)">${esc(acc.last_error)}</div>`;
    }

    const proxyText = acc.proxy_id
      ? [flagOf(acc.proxy_country), acc.proxy_name || acc.proxy_exit_ip, acc.proxy_latency != null ? `${acc.proxy_latency}ms` : ""].filter(Boolean).join(" · ")
      : "直连网络";
    const tzText = acc.browser_timezone || "跟随系统";
    const fpText = acc.fp_mode === "isolated_persona" ? "微噪隔离 · 防关联" : "纯净真机 · 防降智";
    const modeLabel = aia.stageMode === "dock" ? "贴合真窗" : (aia.stageMode === "embed" ? "投影内嵌" : "独立窗口");
    const isCooling = acc.cooldown_remaining_secs > 0;

    body.innerHTML = `
      <div class="aia-card">
        <div class="aia-detail-hero">
          ${providerIcon(acc)}
          <div class="aia-detail-hero-info">
            <div data-no-i18n class="aia-detail-hero-name" title="${esc(acc.display_name)}">${esc(acc.display_name)}</div>
            <div class="aia-detail-hero-sub">
              <span>${esc(acc.provider_short)}</span>
              <span>·</span>
              <span class="${st.tone ? `aia-kv-v ${st.tone}` : ""}" title="${esc(st.text)}">${esc(st.text)}</span>
            </div>
          </div>
          <button type="button" class="aia-pin-btn ${acc.pinned ? "pinned" : ""}" data-aia-act="pin" title="${acc.pinned ? "取消置顶该账号" : "置顶该账号"}">
            <svg class="i"><use href="#i-pin"/></svg>
          </button>
        </div>
        <div class="aia-kv-list">
          <div class="aia-kv"><span class="aia-kv-k">运行模式</span><span class="aia-kv-v">${esc(modeLabel)}</span></div>
          <div class="aia-kv"><span class="aia-kv-k">Cookie</span><span class="aia-kv-v ${ceTone}">${esc(ce.short)}</span></div>
        </div>
      </div>

      <div class="aia-sec-head">
        <span class="aia-sec-title">额度与套餐</span>
        <button type="button" class="aia-sec-mini-btn" data-aia-act="refresh-quota" title="刷新额度">
          <svg class="i"><use href="#i-refresh"/></svg><span>刷新额度</span>
        </button>
      </div>
      <div class="aia-card">
        ${quotaCardInner}
        <div class="aia-kv" style="border-top:1px solid var(--border-soft);padding-top:7px"><span class="aia-kv-k">最近同步</span><span class="aia-kv-v">${esc(acc.last_sync_at ? relTime(acc.last_sync_at) : "未同步")}</span></div>
      </div>

      <div class="aia-sec-head"><span class="aia-sec-title">网络与环境隔离</span></div>
      <div class="aia-card">
        <div class="aia-kv-list">
          <div class="aia-kv"><span class="aia-kv-k">代理路由</span><span class="aia-kv-v" title="${esc(proxyText)}">${esc(proxyText)}</span></div>
          <div class="aia-kv"><span class="aia-kv-k">伪装时区</span><span class="aia-kv-v">${esc(tzText)}</span></div>
          <div class="aia-kv"><span class="aia-kv-k">指纹画像</span><span class="aia-kv-v">${esc(fpText)}</span></div>
          <div class="aia-kv"><span class="aia-kv-k">WebRTC</span><span class="aia-kv-v ${acc.webrtc_policy === "proxy" || acc.webrtc_policy === "disabled" ? "ok" : "warn"}">${acc.webrtc_policy === "proxy" ? "仅走代理" : (acc.webrtc_policy === "disabled" ? "已禁用" : "标准")}</span></div>
        </div>
      </div>

      <div class="aia-sec-head"><span class="aia-sec-title">快捷操作</span></div>
      <div class="aia-action-grid">
        <button type="button" class="aia-act-tile" data-aia-act="edit" title="编辑名称 / 代理 / Cookie">
          <svg class="i"><use href="#i-edit"/></svg><span>编辑配置</span>
        </button>
        <button type="button" class="aia-act-tile" data-aia-act="copy-cookie" title="复制 Cookie">
          <svg class="i"><use href="#i-copy"/></svg><span>复制 Cookie</span>
        </button>
        <button type="button" class="aia-act-tile" data-aia-act="toggle-mode" title="贴合真窗无缝打开">
          <svg class="i"><use href="#i-columns"/></svg><span>贴合真窗</span>
        </button>
        <button type="button" class="aia-act-tile" data-aia-act="reload-page" title="刷新账号页面">
          <svg class="i"><use href="#i-refresh"/></svg><span>刷新页面</span>
        </button>
        <button type="button" class="aia-act-tile ${isCooling ? "active-warn" : ""}" data-aia-act="cooldown" title="${isCooling ? "解除限流冷却" : "标记冷却（15 分钟）"}">
          <svg class="i"><use href="#i-clock"/></svg><span>${isCooling ? "解除冷却" : "冷却 15m"}</span>
        </button>
        <button type="button" class="aia-act-tile" data-aia-act="refresh-quota" title="刷新额度与状态">
          <svg class="i"><use href="#i-bolt"/></svg><span>刷新额度</span>
        </button>
      </div>
      <div class="aia-danger-pair">
        <button type="button" class="aia-act-tile subtle-warn" data-aia-act="clear-session" title="清理会话并重登">
          <svg class="i"><use href="#i-cookie"/></svg><span>清理重登</span>
        </button>
        <button type="button" class="aia-act-tile danger" data-aia-act="remove" title="移除该账号">
          <svg class="i"><use href="#i-trash"/></svg><span>移除账号</span>
        </button>
      </div>
    `;
  }

  /* ---------------- Side-by-Side Docked True-Window Mode ---------------- */
  function setDockBanner(text, title = "") {
    const el = $("aiaDockBannerText");
    if (!el) return;
    el.textContent = text;
    if (title) el.title = title;
  }

  function computeTargetPanelRect() {
    const availLeft = Math.round(typeof window.screen?.availLeft === "number" ? window.screen.availLeft : 0);
    const availTop = Math.round(typeof window.screen?.availTop === "number" ? window.screen.availTop : 25);
    const availW = Math.round(window.screen?.availWidth || window.innerWidth || 1440);
    const availH = Math.round(window.screen?.availHeight || window.innerHeight || 900);
    const width = Math.min(400, Math.max(360, Math.round(availW * 0.24)));
    return { left: availLeft, top: availTop, width, height: availH, availLeft, availTop, availW, availH };
  }

  function computeRightWindowBounds(actualPanel = null) {
    const spec = computeTargetPanelRect();
    let pLeft = spec.left;
    let pTop = spec.top;
    let pW = spec.width;
    let pH = spec.height;

    if (actualPanel && Number.isFinite(actualPanel.width) && actualPanel.width <= spec.availW * 0.55) {
      pLeft = Math.round(actualPanel.left);
      pTop = Math.round(actualPanel.top);
      pW = Math.round(actualPanel.width);
      pH = Math.round(actualPanel.height);
    } else if (window.outerWidth > 0 && window.outerWidth <= spec.availW * 0.52) {
      pLeft = Math.round(window.screenX);
      pTop = Math.round(window.screenY);
      pW = Math.round(window.outerWidth);
      pH = Math.round(window.outerHeight);
    }

    const rightLeft = Math.round(pLeft + pW);
    const rightWidth = Math.max(600, Math.round(spec.availLeft + spec.availW - rightLeft));
    const rightHeight = Math.max(480, Math.round(pH));
    return { left: rightLeft, top: pTop, width: rightWidth, height: rightHeight };
  }

  async function applyPanelBounds(bounds) {
    if (!bounds) return null;
    try {
      const res = await api(`${EXT_API}/dock/panel`, {
        method: "POST",
        body: JSON.stringify({
          bounds: {
            left: Math.round(bounds.left),
            top: Math.round(bounds.top),
            width: Math.round(bounds.width),
            height: Math.round(bounds.height),
          },
        }),
      });
      if (res?.ok && res?.bounds) return res.bounds;
    } catch (_) {
      /* fallback to DOM moveTo/resizeTo below */
    }
    try {
      window.moveTo(Math.round(bounds.left), Math.round(bounds.top));
      window.resizeTo(Math.round(bounds.width), Math.round(bounds.height));
    } catch (_) {}
    return null;
  }

  function stopDockWatch() {
    if (dock.watchTimer) {
      clearInterval(dock.watchTimer);
      dock.watchTimer = null;
    }
    if (dock.resizeTimer) {
      clearTimeout(dock.resizeTimer);
      dock.resizeTimer = null;
    }
    dock.lastWatchKey = "";
  }

  function scheduleDockRealign() {
    if (!dock.active || !aia.pageOpen) return;
    clearTimeout(dock.resizeTimer);
    dock.resizeTimer = setTimeout(() => {
      if (!dock.active || !aia.pageOpen) return;
      const spec = computeTargetPanelRect();
      if (window.outerWidth <= 0 || window.outerWidth > spec.availW * 0.55) return;
      dock.panelBounds = {
        left: Math.round(window.screenX),
        top: Math.round(window.screenY),
        width: Math.round(window.outerWidth),
        height: Math.round(window.outerHeight),
      };
      const acc = getActiveAccount();
      if (acc && !aia.busyIds.has(acc.id)) dockActiveAccount(acc, { forceBounds: true, realignOnly: true });
    }, 320);
  }

  function startDockWatch() {
    stopDockWatch();
    const snapshotKey = () => `${Math.round(window.screenX / 12)},${Math.round(window.screenY / 12)},${Math.round(window.outerWidth / 12)},${Math.round(window.outerHeight / 12)}`;
    dock.lastWatchKey = snapshotKey();
    dock.watchTimer = setInterval(() => {
      if (!dock.active || !aia.pageOpen || document.visibilityState !== "visible") return;
      const key = snapshotKey();
      if (key !== dock.lastWatchKey) {
        dock.lastWatchKey = key;
        scheduleDockRealign();
      }
    }, 1100);
  }

  async function dockActiveAccount(acc, { forceBounds = false, realignOnly = false } = {}) {
    if (!acc || !aia.pageOpen) return;
    const seq = ++aia.activateSeq;
    const isWarm = acc.profile_status === "running";
    setDockBanner(isWarm ? `秒切中 · ${acc.display_name}` : `正在拉起真窗 · ${acc.display_name}`);
    aia.busyIds.add(acc.id);
    try {
      const rightBounds = computeRightWindowBounds(dock.panelBounds);
      const res = await api(`${EXT_API}/accounts/${encodeURIComponent(acc.id)}/dock`, {
        method: "POST",
        body: JSON.stringify({ bounds: rightBounds, force_bounds: Boolean(forceBounds) }),
      });
      const current = () => seq === aia.activateSeq && aia.pageOpen && dock.active && aia.activeAccountId === acc.id;
      if (!current()) return;
      if (!realignOnly) await providerTab(acc, current, { cold: res?.launched, activate: true });
      if (!current()) return;
      const updatedAcc = res?.account;
      if (updatedAcc) {
        const row = aia.allAccounts.find((x) => x.id === updatedAcc.id);
        if (row) Object.assign(row, updatedAcc);
      }
      if (Array.isArray(res?.evicted) && res.evicted.length) {
        const names = res.evicted.map((x) => x.display_name).join("、");
        for (const ev of res.evicted) {
          const r = aia.allAccounts.find((x) => x.id === ev.account_id);
          if (r) r.profile_status = "ready";
        }
        toast(`已自动休眠旧后台号（${names}）以遵守热池上限 ${res.warm_pool_limit || 3}`);
      }
      const ms = Number.isFinite(res?.elapsed_ms) ? `${Math.round(res.elapsed_ms)}ms` : "";
      setDockBanner(`已贴合 · ${acc.display_name}`, ms ? `原生真窗切换耗时 ${ms}` : "");
      renderPoolBar();
      renderAccountList();
      if (typeof refresh === "function") refresh({ silent: true, background: true }).catch(() => {});
    } catch (err) {
      if (seq !== aia.activateSeq) return;
      setDockBanner("贴合失败，点击重试");
      toast(err.message, true);
    } finally {
      aia.busyIds.delete(acc.id);
    }
  }

  async function enterDockMode(accOverride = null) {
    if (!aia.pageOpen) return;
    const target = accOverride || getActiveAccount();
    if (!target) return toast("请先添加一个 AI 账号", true);

    const spec = computeTargetPanelRect();
    if (spec.availW < 960) {
      toast("当前屏幕宽度不足以分屏贴合，已为您切换为投影内嵌模式");
      return setStageView("web");
    }

    teardownEmbedStream({ releaseIdleRelay: true });
    aia.embedAccountId = "";
    setDetails(false);
    hideHoverCard();

    if (!dock.active) {
      dock.savedBounds = {
        left: Math.round(window.screenX),
        top: Math.round(window.screenY),
        width: Math.round(window.outerWidth),
        height: Math.round(window.outerHeight),
      };
    }

    dock.active = true;
    aia.stageView = "dock";
    aia.stageMode = "dock";
    localStorage.setItem("moltskin.aia.stageMode", "dock");
    document.body.classList.add("aia-docked-shell");
    renderAccountList();
    renderStageHeaderAndBody();
    setDockBanner(`正在贴合 · ${target.display_name}`);

    const actualPanel = await applyPanelBounds(spec);
    if (!dock.active || !aia.pageOpen) return;
    dock.panelBounds = actualPanel || {
      left: Math.round(window.screenX),
      top: Math.round(window.screenY),
      width: Math.round(window.outerWidth),
      height: Math.round(window.outerHeight),
    };
    startDockWatch();
    await dockActiveAccount(target, { forceBounds: true });
  }

  async function exitDockMode({ restoreWindow = true, nextView = "quota" } = {}) {
    const wasActive = dock.active;
    stopDockWatch();
    dock.active = false;
    dock.panelBounds = null;
    document.body.classList.remove("aia-docked-shell");
    const saved = dock.savedBounds;
    dock.savedBounds = null;

    if (aia.stageView === "dock") {
      aia.stageView = nextView === "web" ? "web" : "quota";
      localStorage.setItem("moltskin.aia.stageView", aia.stageView);
    }
    if (wasActive && restoreWindow && saved && saved.width >= 640 && saved.height >= 480) {
      await applyPanelBounds(saved);
    }
    if (aia.pageOpen) {
      renderAccountList();
      renderStageHeaderAndBody();
    }
  }

  /* ---------------- Actions ---------------- */
  async function setStageView(view) {
    if (view === "dock") {
      await enterDockMode();
      return;
    }
    const next = view === "web" ? "web" : "quota";
    if (dock.active) {
      await exitDockMode({ restoreWindow: true, nextView: next });
    }
    aia.stageView = next;
    localStorage.setItem("moltskin.aia.stageView", next);
    if (next === "quota") {
      aia.embedAccountId = "";
      teardownEmbedStream({ releaseIdleRelay: true });
      renderStageHeaderAndBody();
    } else {
      renderStageHeaderAndBody();
    }
  }

  async function activateAccountForEmbed(acc) {
    if (!acc || !aia.pageOpen) return;
    if (aia.embedAccountId === acc.id && embed.profileId === acc.profile_id && embed.ws?.readyState <= WebSocket.OPEN) return;
    if (embed.profileId) teardownEmbedStream();
    const seq = ++aia.activateSeq;
    aia.stageView = "web";
    localStorage.setItem("moltskin.aia.stageView", "web");
    aia.stageMode = "embed";
    localStorage.setItem("moltskin.aia.stageMode", "embed");
    aia.embedAccountId = acc.id;
    syncViewToggleUi();

    // Paint cached preview immediately (0ms perceived switch) while activating & connecting WS
    const overlay = $("aiaEmbedOverlay");
    const hadCached = paintCachedFrame(acc.id);
    if (!hadCached) {
      $("aiaEmbedCanvas").width = 0;
    }
    if (overlay) {
      overlay.hidden = false;
      overlay.classList.toggle("subtle", hadCached);
      $("aiaEmbedOverlayText").textContent = acc.profile_status === "running"
        ? (hadCached ? "秒切同步实时画面…" : "正在接管已驻留的隔离视口…")
        : `正在热启动 ${acc.display_name} 的反检测隔离会话…`;
    }
    setEmbedStatus(acc.profile_status === "running" ? "秒切中…" : "启动中…", false);

    aia.busyIds.add(acc.id);
    try {
      const res = await api(`${EXT_API}/accounts/${encodeURIComponent(acc.id)}/activate`, {
        method: "POST",
        body: "{}",
      });
      if (seq !== aia.activateSeq || !aia.pageOpen || aia.activeAccountId !== acc.id || aia.stageView !== "web") {
        return;
      }
      const updatedAcc = res?.account;
      if (updatedAcc) {
        const row = aia.allAccounts.find((x) => x.id === updatedAcc.id);
        if (row) Object.assign(row, updatedAcc);
      }
      if (Array.isArray(res?.evicted) && res.evicted.length) {
        const names = res.evicted.map((x) => x.display_name).join("、");
        for (const ev of res.evicted) {
          const r = aia.allAccounts.find((x) => x.id === ev.account_id);
          if (r) r.profile_status = "ready";
        }
        toast(`已自动休眠旧后台号（${names}）以遵守热池上限 ${res.warm_pool_limit || 3}`);
      }
      renderPoolBar();
      renderAccountList();
      await connectEmbedStream(acc, res?.launched);
      if (typeof refresh === "function") refresh({ silent: true, background: true }).catch(() => {});
    } catch (err) {
      if (seq !== aia.activateSeq) return;
      setEmbedStatus("启动失败", false);
      if (overlay) overlay.classList.remove("subtle");
      if ($("aiaEmbedOverlayText")) $("aiaEmbedOverlayText").textContent = err.message || "无法启动隔离会话";
      toast(err.message, true);
    } finally {
      aia.busyIds.delete(acc.id);
    }
  }

  async function releaseWarmPool() {
    const btn = $("aiaReleasePoolBtn");
    if (btn) btn.disabled = true;
    try {
      teardownEmbedStream({ releaseIdleRelay: true });
      aia.embedAccountId = "";
      if (dock.active) {
        await exitDockMode({ restoreWindow: true, nextView: "quota" });
      } else if (aia.stageView === "web") {
        aia.stageView = "quota";
        localStorage.setItem("moltskin.aia.stageView", "quota");
      }
      const res = await api(`${EXT_API}/warm-pool/release`, { method: "POST", body: "{}" });
      clearFrameCache();
      toast(res?.released ? `已释放 ${res.released} 个后台热驻留账号并持久化 Cookie` : "当前没有运行中的后台账号");
      await loadState({ silent: true });
      if (typeof refresh === "function") refresh({ silent: true, background: true }).catch(() => {});
    } catch (err) {
      toast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function selectAccount(accountId, { forceWeb = false, forceDock = false } = {}) {
    if (!accountId) return;
    if (forceWeb) {
      if (dock.active) await exitDockMode({ restoreWindow: true, nextView: "web" });
      aia.stageView = "web";
      localStorage.setItem("moltskin.aia.stageView", "web");
    }
    const changed = accountId !== aia.activeAccountId;
    if (changed && aia.stageView !== "web" && aia.stageView !== "dock") {
      aia.embedAccountId = "";
      setDetails(false);
    }
    aia.activeAccountId = accountId;
    localStorage.setItem("moltskin.aia.activeId", accountId);
    // A smart switch or an overview alert can target an account outside the current search.
    if (!getActiveAccount()) {
      clearFilters();
      if (aia.allAccounts.some((a) => a.id === accountId)) applyFilters();
      else await loadState();
    } else {
      renderAccountList();
      renderStageHeaderAndBody();
      if (aia.detailOpen) renderDetailDrawer();
    }
    $("aiaAccountGroups").querySelector(".active")?.scrollIntoView({ block: "nearest" });
    const active = getActiveAccount();
    if (!active) return;
    if (forceDock) {
      await enterDockMode(active);
      return;
    }
    if (aia.stageView === "dock" && dock.active) {
      dockActiveAccount(active, { forceBounds: !changed });
      return;
    }
    if (aia.stageView === "web" && !aia.busyIds.has(active.id) && (changed || forceWeb || embed.profileId !== active.profile_id)) {
      activateAccountForEmbed(active);
    }
  }

  async function launchActiveAccount(mode) {
    const acc = getActiveAccount();
    if (!acc) return;
    setDetails(false);
    aia.stageMode = mode;
    localStorage.setItem("moltskin.aia.stageMode", mode);
    if (mode === "dock") {
      await enterDockMode(acc);
      return;
    }
    if (mode === "embed") {
      if (dock.active) await exitDockMode({ restoreWindow: true, nextView: "web" });
      await activateAccountForEmbed(acc);
      return;
    }
    aia.busyIds.add(acc.id);
    renderStageHeaderAndBody();
    try {
      const res = await api(`/profiles/${encodeURIComponent(acc.profile_id)}/focus`, {
        method: "POST",
        body: JSON.stringify({ launch_if_stopped: true }),
      });
      await providerTab(acc, () => aia.activeAccountId === acc.id && aia.pageOpen, {
        cold: res?.launched_now, activate: true,
      });
      if (aia.activeAccountId === acc.id && aia.pageOpen) {
        aia.embedAccountId = "";
      }
      await loadState({ silent: true });
      if (typeof refresh === "function") refresh({ silent: true, background: true }).catch(() => {});
    } catch (err) {
      toast(err.message, true);
    } finally {
      aia.busyIds.delete(acc.id);
      renderStageHeaderAndBody();
    }
  }

  async function stopActiveAccount() {
    const acc = getActiveAccount();
    if (!acc) return;
    aia.embedAccountId = "";
    teardownEmbedStream({ releaseIdleRelay: true });
    if (aia.stageView === "web") {
      aia.stageView = "quota";
      localStorage.setItem("moltskin.aia.stageView", "quota");
    }
    try {
      await api(`/profiles/${encodeURIComponent(acc.profile_id)}/stop`, { method: "POST" });
      toast("已关闭隔离会话并保存登录态");
      await loadState({ silent: true });
      if (typeof refresh === "function") refresh({ silent: true, background: true }).catch(() => {});
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function doSmartSwitch(providerIdOverride = "") {
    const active = getActiveAccount();
    const targetProv = providerIdOverride || active?.provider_id;
    const btn = $("aiaSmartSwitchBtn");
    if (!targetProv || btn.disabled) return;
    btn.disabled = true;
    try {
      const res = await api(`${EXT_API}/smart-switch`, {
        method: "POST",
        body: JSON.stringify({ provider_id: targetProv, open_browser: false }),
      });
      if (!aia.pageOpen || getActiveAccount()?.id !== active?.id || !res.account?.id) return;
      const chosen = res.account;
      const row = aia.allAccounts.find((a) => a.id === chosen.id);
      if (row) Object.assign(row, chosen);
      await selectAccount(chosen.id);
      if (!aia.pageOpen || aia.activeAccountId !== chosen.id || !getActiveAccount()) return;
      if (chosen.id === active?.id) return toast("当前账号已是最优选择");
      toast(res.reason || `已切换至 ${chosen.display_name}`);
      if (aia.stageView !== "web" && aia.stageView !== "dock" && aia.settings.auto_launch_on_smart_switch) {
        await launchActiveAccount(aia.stageMode);
      }
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  function doSortByQuota() {
    aia.sortByQuota = !aia.sortByQuota;
    renderAccountList();
    $("aiaAccountGroups").scrollTop = 0;
  }

  async function doRefreshAll() {
    const btn = $("aiaRefreshAllBtn");
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      const res = await api(`${EXT_API}/refresh-all`, {
        method: "POST",
        body: JSON.stringify({ provider_id: "all" }),
      });
      toast(`已刷新 ${res?.refreshed || 0} 个账号额度与 Cookie 状态`);
      await loadState({ silent: true });
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  async function doRefreshSingle(accountId) {
    if (aia.refreshing.has(accountId)) return;
    aia.refreshing.add(accountId);
    $("aiaStageRefreshQuotaBtn").disabled = true;
    try {
      const updated = await api(`${EXT_API}/accounts/${encodeURIComponent(accountId)}/refresh`, { method: "POST", body: "{}" });
      const msg = updated.last_error
        || (updated.auth_state === "unknown" && !updated.cookie_count ? "尚未检测到登录 Cookie，请先打开「内嵌网页」或「独立窗口」登录" : "已更新账号额度与状态");
      toast(msg, !!updated.last_error);
      await loadState({ silent: true });
    } catch (err) {
      toast(err.message, true);
    } finally {
      aia.refreshing.delete(accountId);
      $("aiaStageRefreshQuotaBtn").disabled = aia.refreshing.has(aia.activeAccountId);
    }
  }

  async function doDiscoverProfiles() {
    try {
      const res = await api(`${EXT_API}/accounts/discover`, { method: "POST" });
      const n = Number(res?.discovered || 0);
      toast(n > 0 ? `已自动导入 ${n} 个已有 AI 浏览器窗口` : "未发现新的未关联 AI 窗口");
      await loadState({ silent: true });
    } catch (err) {
      toast(err.message, true);
    }
  }

  /* ---------------- Modals Helpers ---------------- */
  function proxySelectOptionsHtml(selectedId = "") {
    const opts = ['<option value="">直连网络（使用系统网络）</option>'];
    for (const px of state.proxies || []) {
      const label = [flagOf(px.country), px.name || px.host, px.exit_ip ? `(${px.exit_ip})` : ""].filter(Boolean).join(" ");
      opts.push(`<option value="${esc(px.id)}" ${px.id === selectedId ? "selected" : ""}>${esc(label)}</option>`);
    }
    return opts.join("");
  }

  function applyProviderToProfileEditor(providerId) {
    const prov = providerById(providerId);
    if (!prov) return;
    if (typeof renderModuleCheckboxes === "function") {
      renderModuleCheckboxes("fModule", ["ai_accounts"]);
    }
    if (typeof setSelectedSocialPlatforms === "function" && typeof SOCIAL_META === "object" && SOCIAL_META) {
      const socialKey = prov.id === "xiaodou" ? "doubao" : prov.id;
      if (SOCIAL_META[socialKey]) {
        setSelectedSocialPlatforms([socialKey], socialKey);
      } else {
        setSelectedSocialPlatforms([], "");
      }
    }
    const fName = $("fName");
    if (fName && !fName.value.trim()) {
      fName.placeholder = `例如：${prov.short_name} · 主力号（留空将自动随机命名）`;
    }
    if ($("fStartupPage") && $("fStartupUrls") && prov.entry_url) {
      $("fStartupPage").value = "custom";
      $("fStartupUrls").value = prov.entry_url;
      if (typeof renderStartupHint === "function") renderStartupHint("f");
    }
    if (typeof renderEditorSettings === "function") renderEditorSettings();
  }

  function renderBindProfileSelect(providerId) {
    const sel = $("aiaProfBindSelect");
    if (!sel) return;
    const boundProfileIds = new Set(
      aia.allAccounts.filter((x) => x.provider_id === providerId).map((x) => x.profile_id)
    );
    const profs = state.profiles || [];
    if (!profs.length) {
      sel.innerHTML = '<option value="">暂无已有窗口，请切换「新建隔离窗口」</option>';
      return;
    }
    sel.innerHTML = profs.map((p) => {
      const boundTag = boundProfileIds.has(p.id) ? "（已绑定该平台）" : "";
      const platTag = p.social_platform ? ` · ${p.social_platform}` : "";
      return `<option value="${esc(p.id)}">#${profileSeq(p.id)} ${esc(p.name)}${esc(platTag)}${esc(boundTag)}</option>`;
    }).join("");
  }

  function teardownProfileModalExtension() {
    $("aiaProfBar")?.remove();
    $("aiaProfBindPane")?.remove();
    $("aiaProfBindSubmitBtn")?.remove();
    const mask = $("profileMask");
    if (mask) {
      const layout = mask.querySelector(".editor-layout");
      if (layout) layout.hidden = false;
    }
    if ($("previewPreset")) $("previewPreset").hidden = false;
    if ($("confirmProfile")) {
      $("confirmProfile").hidden = false;
      $("confirmProfile").textContent = "创建窗口";
    }
    if ($("fName")) $("fName").placeholder = "例如：店铺-菲律宾-01";
  }

  async function openAddAccountModal(defaultProviderId = "", { initialMode = "new" } = {}) {
    const targetProv = defaultProviderId || (aia.activeProviderFilter !== "all" ? aia.activeProviderFilter : (aia.providers[0]?.id || "chatgpt"));

    // Reuse Moltskin's native full-featured Create Window modal (#profileMask) when available!
    if (typeof openProfileModal === "function" && $("profileMask")) {
      let currentMode = initialMode === "bind" ? "bind" : "new";
      let selectedProvId = targetProv;
      const provOptionsHtml = aia.providers.map((p) =>
        `<option value="${esc(p.id)}" ${p.id === targetProv ? "selected" : ""}>${esc(p.name)}</option>`
      ).join("");

      const syncModeUi = () => {
        const mask = $("profileMask");
        if (!mask) return;
        const isBind = currentMode === "bind";
        const layout = mask.querySelector(".editor-layout");
        if (layout) layout.hidden = isBind;
        if ($("aiaProfBindPane")) $("aiaProfBindPane").hidden = !isBind;
        if ($("aiaProfCkToggle")) $("aiaProfCkToggle").hidden = isBind;
        if ($("aiaProfCookiesWrap") && isBind) $("aiaProfCookiesWrap").hidden = true;
        if ($("previewPreset")) $("previewPreset").hidden = isBind;
        if ($("confirmProfile")) $("confirmProfile").hidden = isBind;
        if ($("aiaProfBindSubmitBtn")) $("aiaProfBindSubmitBtn").hidden = !isBind;
        $("aiaProfBar")?.querySelectorAll("[data-aia-prof-mode]").forEach((b) => {
          const act = b.dataset.aiaProfMode === currentMode;
          b.classList.toggle("active", act);
          b.setAttribute("aria-selected", String(act));
        });
        if (isBind) renderBindProfileSelect(selectedProvId);
      };

      await openProfileModal(null, {
        engine: "chromium",
        section: "profileBasics",
        beforeOpen() {
          teardownProfileModalExtension();
          const modalEl = $("profileMask")?.querySelector(".modal.profile-editor");
          const headEl = modalEl?.querySelector(".head");
          const layoutEl = modalEl?.querySelector(".editor-layout");
          const footEl = modalEl?.querySelector(".foot");
          if (!modalEl || !headEl || !layoutEl || !footEl) return;

          $("profileModalTitle").textContent = "添加 AI 隔离账号 · 创建窗口";
          $("confirmProfile").textContent = "创建并接入叠号台";

          const bar = document.createElement("div");
          bar.id = "aiaProfBar";
          bar.className = "aia-prof-bar";
          bar.innerHTML = `
            <div class="aia-prof-bar-row">
              <div class="aia-prof-seg" role="tablist" aria-label="添加方式">
                <button type="button" class="active" data-aia-prof-mode="new" role="tab" aria-selected="true">新建防封隔离窗口</button>
                <button type="button" data-aia-prof-mode="bind" role="tab" aria-selected="false">绑定已有浏览器窗口</button>
              </div>
              <div class="aia-prof-plat-wrap">
                <label for="aiaProfProvider">AI 平台</label>
                <select class="select" id="aiaProfProvider">${provOptionsHtml}</select>
              </div>
              <button type="button" class="aia-prof-ck-btn" id="aiaProfCkToggle" aria-expanded="false">
                <svg class="i"><use href="#i-cookie"/></svg><span>初始 Cookie</span>
              </button>
            </div>
            <div class="aia-prof-ck-wrap" id="aiaProfCookiesWrap" hidden>
              <textarea class="input mono" id="aiaProfCookies" rows="2" placeholder="可选：粘贴 JSON / Netscape / Cookie 请求头，创建后可直接免密同步额度与登录态"></textarea>
            </div>
          `;
          headEl.insertAdjacentElement("afterend", bar);

          const bindPane = document.createElement("div");
          bindPane.id = "aiaProfBindPane";
          bindPane.className = "aia-prof-bind-pane";
          bindPane.hidden = true;
          bindPane.innerHTML = `
            <p class="aia-prof-bind-hint">直接把 Moltskin 中已有的独立浏览器窗口接入 AI 叠号台，保留原有指纹、代理和已登录 Cookie，不重复创建环境。</p>
            <div class="field">
              <label for="aiaProfBindSelect">选择已有 Moltskin 窗口</label>
              <div class="aia-prof-bind-row">
                <select class="select" id="aiaProfBindSelect"></select>
                <button type="button" class="btn small" id="aiaProfBindDiscoverBtn"><svg class="i"><use href="#i-import"/></svg><span>自动扫描 AI 窗口</span></button>
              </div>
            </div>
            <div class="field">
              <label for="aiaProfBindAlias">账号备注 / 邮箱（可选，留空沿用窗口名称）</label>
              <input class="input" id="aiaProfBindAlias" placeholder="例如 alice@example.com 或 Plus 主号">
            </div>
            <div class="field">
              <label for="aiaProfBindCookies">补充或更新 Cookie（可选 · 支持 JSON / Netscape / Cookie 请求头）</label>
              <textarea class="input mono" id="aiaProfBindCookies" rows="3" placeholder="留空直接复用该窗口已有登录态"></textarea>
            </div>
          `;
          layoutEl.insertAdjacentElement("afterend", bindPane);

          const bindSubmit = document.createElement("button");
          bindSubmit.type = "button";
          bindSubmit.id = "aiaProfBindSubmitBtn";
          bindSubmit.className = "btn primary";
          bindSubmit.textContent = "绑定到叠号台";
          bindSubmit.hidden = true;
          footEl.appendChild(bindSubmit);

          bar.addEventListener("click", (ev) => {
            const tabBtn = ev.target.closest("[data-aia-prof-mode]");
            if (tabBtn) {
              currentMode = tabBtn.dataset.aiaProfMode === "bind" ? "bind" : "new";
              syncModeUi();
              return;
            }
            if (ev.target.closest("#aiaProfCkToggle")) {
              const wrap = $("aiaProfCookiesWrap");
              const btn = $("aiaProfCkToggle");
              if (wrap && btn) {
                const open = wrap.hidden;
                wrap.hidden = !open;
                btn.classList.toggle("active", open);
                btn.setAttribute("aria-expanded", String(open));
                if (open) $("aiaProfCookies")?.focus();
              }
            }
          });
          $("aiaProfProvider")?.addEventListener("change", (ev) => {
            selectedProvId = ev.target.value;
            applyProviderToProfileEditor(selectedProvId);
            if (currentMode === "bind") renderBindProfileSelect(selectedProvId);
          });
          $("aiaProfBindDiscoverBtn")?.addEventListener("click", async () => {
            closeModal("profileMask");
            await doDiscoverProfiles();
          });
          bindSubmit.addEventListener("click", async () => {
            const profileId = $("aiaProfBindSelect")?.value;
            if (!profileId) return toast("请先选择一个已有浏览器窗口", true);
            bindSubmit.disabled = true;
            try {
              const created = await api(`${EXT_API}/accounts`, {
                method: "POST",
                body: JSON.stringify({
                  provider_id: selectedProvId,
                  profile_id: profileId,
                  alias: $("aiaProfBindAlias")?.value.trim() || "",
                  cookies: $("aiaProfBindCookies")?.value.trim() || undefined,
                }),
              });
              closeModal("profileMask");
              toast(`已绑定到 AI 叠号台：${created.display_name}`);
              await selectAccount(created.id);
              await loadState({ silent: true });
            } catch (err) {
              toast(err.message, true);
            } finally {
              bindSubmit.disabled = false;
            }
          });

          applyProviderToProfileEditor(selectedProvId);
          syncModeUi();
        },
        async onCreated(createdProfile) {
          const provId = $("aiaProfProvider")?.value || selectedProvId || "chatgpt";
          const rawCookies = $("aiaProfCookies")?.value.trim() || undefined;
          try {
            const bound = await api(`${EXT_API}/accounts`, {
              method: "POST",
              body: JSON.stringify({
                provider_id: provId,
                profile_id: createdProfile.id,
                alias: createdProfile.name || "",
                cookies: rawCookies,
              }),
            });
            toast(`已创建并接入 AI 叠号台：${bound.display_name}`);
            await selectAccount(bound.id);
            await loadState({ silent: true });
          } catch (err) {
            toast(`窗口已创建，但接入叠号台失败：${err.message}`, true);
          }
        },
        onClose() {
          teardownProfileModalExtension();
        },
      });
      return;
    }

    // Fallback: standalone lightweight modal (#aiaAddMask)
    const provSel = $("aiaAddProvider");
    if (provSel) {
      provSel.innerHTML = aia.providers.map((p) =>
        `<option value="${esc(p.id)}" ${p.id === targetProv ? "selected" : ""}>${esc(p.name)}</option>`
      ).join("");
    }
    if ($("aiaAddProxy")) $("aiaAddProxy").innerHTML = proxySelectOptionsHtml("");
    if ($("aiaAddProfileSelect")) {
      const profs = (state.profiles || []).map((p) =>
        `<option value="${esc(p.id)}">#${profileSeq(p.id)} ${esc(p.name)}${p.social_platform ? ` · ${esc(p.social_platform)}` : ""}</option>`
      );
      $("aiaAddProfileSelect").innerHTML = profs.length ? profs.join("") : '<option value="">暂无已有窗口</option>';
    }
    if ($("aiaAddAlias")) $("aiaAddAlias").value = "";
    if ($("aiaAddTimezone")) $("aiaAddTimezone").value = "";
    if ($("aiaAddCookies")) $("aiaAddCookies").value = "";
    setAddModalTab(initialMode);
    openModal("aiaAddMask");
  }

  function setAddModalTab(tab) {
    aia.addTab = tab === "bind" ? "bind" : "new";
    $("aiaAddModeSeg")?.querySelectorAll("[data-aia-add-tab]").forEach((b) => {
      const act = b.dataset.aiaAddTab === aia.addTab;
      b.classList.toggle("active", act);
      b.setAttribute("aria-selected", String(act));
    });
    if ($("aiaAddNewWrap")) $("aiaAddNewWrap").hidden = aia.addTab !== "new";
    if ($("aiaAddBindWrap")) $("aiaAddBindWrap").hidden = aia.addTab !== "bind";
  }

  function openEditAccountModal(acc) {
    if (!acc) return;
    $("aiaEditId").value = acc.id;
    $("aiaEditAlias").value = acc.alias || acc.display_name || "";
    $("aiaEditProxy").innerHTML = proxySelectOptionsHtml(acc.proxy_id || "");
    $("aiaEditTimezone").value = acc.browser_timezone || "";
    $("aiaEditCookies").value = "";
    $("aiaEditCookieMode").value = "merge";
    openModal("aiaEditMask");
  }

  async function openOverviewModal() {
    try {
      const ov = await api(`${EXT_API}/overview`);
      const st = ov?.stats || {};
      const plats = sortProvidersForUi(Array.isArray(ov?.by_provider) ? ov.by_provider : []);
      const alerts = Array.isArray(ov?.alerts) ? ov.alerts : [];

      const platsHtml = plats.length
        ? `<div class="aia-ov-grid">${plats.map((p) => {
            const pid = p.provider_id || p.id;
            const spec = providerById(pid);
            const hasAvg = typeof p.avg_remaining_percent === "number";
            const rem = hasAvg ? Math.max(0, Math.min(100, p.avg_remaining_percent)) : null;
            const avg = hasAvg ? `均余 ${rem}%` : "待同步";
            const barTone = quotaTone(rem);
            return `<div class="aia-ov-plat">
              <div class="aia-ov-plat-head">
                ${providerIcon({ provider_id: pid, provider_color: spec?.color || p.color, provider_icon: spec?.icon || p.icon })}
                <strong style="font-size:13px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(p.name)}</strong>
                <span class="aia-plat-pill">${p.total} 号</span>
              </div>
              <div style="font-size:11.5px;color:var(--muted)">在线 ${p.authenticated} · 运行 ${p.running} · 限额 ${p.exhausted}</div>
              ${rem !== null ? `<div class="aia-qbar-track"><div class="aia-qbar-fill ${barTone}" style="width:${rem}%"></div></div>` : ""}
              <div style="font-size:11.5px;font-weight:600;color:${barTone === "err" ? "var(--err)" : (barTone === "warn" ? "var(--warn)" : "var(--accent-strong)")}">${esc(avg)}</div>
            </div>`;
          }).join("")}</div>`
        : '<div class="muted" style="font-size:12.5px;margin-bottom:12px">暂无已添加的平台账号</div>';

      const alertsHtml = alerts.length
        ? `<div class="aia-ov-alerts">${alerts.map((al) => `
            <div class="aia-ov-alert ${esc(al.severity)}">
              <div>
                <strong>${esc(al.display_name)}</strong>
                <span class="aia-plat-pill" style="margin-left:6px">${esc(al.provider_short)}</span>
                <div style="font-size:11.5px;color:var(--muted);margin-top:2px">${esc(al.message)}</div>
              </div>
              <div style="display:flex;gap:6px;flex:none">
                ${al.kind === "exhausted" || al.kind === "low_quota"
                  ? `<button type="button" class="btn small primary" data-ov-smart="${esc(al.provider_id)}">智能切号</button>` : ""}
                <button type="button" class="btn small" data-ov-focus="${esc(al.account_id)}">定位</button>
              </div>
            </div>
          `).join("")}</div>`
        : '<div class="muted" style="font-size:12.5px">所有账号额度与 Cookie 状态正常，暂无异常预警。</div>';

      $("aiaOverviewBody").innerHTML = `
        <div class="aia-ov-kpis">
          <div class="aia-ov-kpi"><span>总账号数</span><strong>${st.total || 0}</strong></div>
          <div class="aia-ov-kpi"><span>健康可用</span><strong style="color:var(--ok)">${st.healthy || 0}</strong></div>
          <div class="aia-ov-kpi"><span>运行中</span><strong>${st.running || 0}</strong></div>
          <div class="aia-ov-kpi"><span>预警提醒</span><strong style="color:${(st.alerts || 0) > 0 ? "var(--err)" : "var(--text)"}">${st.alerts || 0}</strong></div>
        </div>
        <div class="aia-sec-title" style="margin-bottom:8px">各平台账号与额度分布</div>
        ${platsHtml}
        <div class="aia-sec-title" style="margin-bottom:8px">异常与预警 (${alerts.length})</div>
        ${alertsHtml}
      `;
      openModal("aiaOverviewMask");
    } catch (err) {
      toast(err.message, true);
    }
  }

  /* ---------------- Event Wiring ---------------- */
  function bindEvents() {
    bindEmbedCanvasInput();

    const tools = $("aiaTools");
    tools.addEventListener("click", (event) => {
      if (event.target.closest("button")) tools.open = false;
    });
    document.addEventListener("click", (event) => {
      if (tools.open && !tools.contains(event.target)) tools.open = false;
    });
    $("aiaProviderFilter").addEventListener("change", (event) => {
      aia.activeProviderFilter = event.target.value;
      applyFilters();
    });
    $("aiaRail")?.addEventListener("click", (event) => {
      const addBtn = event.target.closest("[data-aia-rail-add]");
      if (addBtn) {
        openAddAccountModal(addBtn.dataset.aiaRailAdd);
        return;
      }
      const btn = event.target.closest("[data-aia-rail]");
      if (!btn) return;
      aia.activeProviderFilter = btn.dataset.aiaRail || "all";
      if ($("aiaProviderFilter")) $("aiaProviderFilter").value = aia.activeProviderFilter;
      applyFilters();
    });
    $("aiaViewSeg")?.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-aia-view]");
      if (btn) setStageView(btn.dataset.aiaView);
    });
    $("aiaExitDockBtn")?.addEventListener("click", () => exitDockMode({ restoreWindow: true, nextView: "quota" }));
    $("aiaDockAlignBtn")?.addEventListener("click", () => {
      const acc = getActiveAccount();
      if (acc) dockActiveAccount(acc, { forceBounds: true });
    });
    $("aiaDockSmartBtn")?.addEventListener("click", () => doSmartSwitch());
    $("aiaDockRefreshBtn")?.addEventListener("click", () => {
      if (aia.activeAccountId) doRefreshSingle(aia.activeAccountId);
    });
    $("aiaReleasePoolBtn")?.addEventListener("click", () => releaseWarmPool());
    window.addEventListener("resize", () => {
      if (dock.active && aia.pageOpen) scheduleDockRealign();
    });

    // Search input
    $("aiaSearchInput")?.addEventListener("input", (e) => {
      aia.searchQuery = e.target.value || "";
      applyFilters();
    });

    // Workspace actions
    $("aiaAddBtn")?.addEventListener("click", () => openAddAccountModal());
    $("aiaSmartSwitchBtn")?.addEventListener("click", () => doSmartSwitch());
    $("aiaSortQuotaBtn")?.addEventListener("click", () => doSortByQuota());
    $("aiaRefreshAllBtn")?.addEventListener("click", () => doRefreshAll());
    $("aiaOverviewBtn")?.addEventListener("click", () => openOverviewModal());
    $("aiaCustomSiteBtn")?.addEventListener("click", () => {
      $("aiaCpName").value = "";
      $("aiaCpUrl").value = "";
      $("aiaCpHosts").value = "";
      openModal("aiaCustomProvMask");
    });
    $("aiaDiscoverBtn")?.addEventListener("click", () => doDiscoverProfiles());
    $("aiaSettingsBtn")?.addEventListener("click", () => {
      if ($("aiaSetWarmPoolLimit")) $("aiaSetWarmPoolLimit").value = String(aia.settings.warm_pool_limit || 3);
      $("aiaSetSyncInterval").value = String(aia.settings.sync_interval_mins || 0);
      $("aiaSetAutoLaunch").checked = Boolean(aia.settings.auto_launch_on_smart_switch);
      openModal("aiaSettingsMask");
    });

    const list = $("aiaAccountGroups");
    list.addEventListener("click", (e) => {
      const row = e.target.closest("[data-aia-account]");
      if (row) selectAccount(row.dataset.aiaAccount);
    });
    list.addEventListener("dblclick", (e) => {
      const row = e.target.closest("[data-aia-account]");
      if (!row) return;
      if (aia.stageView === "web") selectAccount(row.dataset.aiaAccount, { forceWeb: true });
      else if (aia.stageView === "dock" && dock.active) {
        const acc = aia.allAccounts.find((x) => x.id === row.dataset.aiaAccount);
        if (acc) dockActiveAccount(acc, { forceBounds: true });
      } else selectAccount(row.dataset.aiaAccount, { forceDock: true });
    });
    list.addEventListener("mouseover", (e) => {
      const row = e.target.closest("[data-aia-account]");
      if (row && e.relatedTarget instanceof Node && row.contains(e.relatedTarget)) return;
      hideHoverCard();
      if (row && !row.classList.contains("active") && !aia.detailOpen && matchMedia("(hover: hover)").matches) {
        hoverTimer = setTimeout(() => showHoverCard(row, row.dataset.aiaAccount), 500);
      }
    });
    list.addEventListener("mouseleave", hideHoverCard);
    list.addEventListener("scroll", hideHoverCard);
    $("aiaStageSmartBtn")?.addEventListener("click", () => doSmartSwitch());
    $("aiaStageRefreshQuotaBtn").addEventListener("click", () => {
      if (aia.activeAccountId) doRefreshSingle(aia.activeAccountId);
    });
    $("aiaStagePopoutBtn")?.addEventListener("click", () => launchActiveAccount("window"));
    $("aiaToggleDetailBtn").addEventListener("click", () => setDetails(!aia.detailOpen));
    $("aiaDetailCloseBtn").addEventListener("click", () => {
      setDetails(false);
      $("aiaToggleDetailBtn").focus();
    });
    $("aiaBackToQuota")?.addEventListener("click", () => setStageView("quota"));

    // Embed toolbar buttons
    $("aiaEmbedBackBtn")?.addEventListener("click", () => embedControl("back"));
    $("aiaEmbedFwdBtn")?.addEventListener("click", () => embedControl("forward"));
    $("aiaEmbedReloadBtn")?.addEventListener("click", () => embedControl("reload"));
    $("aiaPopoutBtn")?.addEventListener("click", () => launchActiveAccount("window"));
    $("aiaEmbedStopBtn")?.addEventListener("click", () => stopActiveAccount());
    $("aiaEmbedUrlInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        const url = $("aiaEmbedUrlInput").value.trim();
        if (url) embedControl("navigate", { url });
      }
    });
    $("aiaEmbedTabs")?.addEventListener("click", (e) => {
      const closeBtn = e.target.closest("[data-aia-tab-close]");
      if (closeBtn) {
        e.stopPropagation();
        embedControl("close_tab", { target_id: closeBtn.dataset.aiaTabClose });
        return;
      }
      if (e.target.closest("[data-aia-tab-new]")) {
        const acc = getActiveAccount();
        embedControl("new_tab", { url: acc?.entry_url || "https://www.google.com" });
        return;
      }
      const tab = e.target.closest("[data-aia-tab]");
      if (tab) embedControl("switch_tab", { target_id: tab.dataset.aiaTab });
    });

    // Stage placeholder buttons
    $("aiaStagePlaceholder")?.addEventListener("click", (e) => {
      const quickProv = e.target.closest("[data-aia-quick-prov]");
      if (quickProv) return openAddAccountModal(quickProv.dataset.aiaQuickProv);
      if (e.target.closest("[data-aia-empty-add]")) return openAddAccountModal();
      if (e.target.closest("[data-aia-empty-discover]")) return doDiscoverProfiles();
      if (e.target.closest("[data-aia-empty-custom]")) return $("aiaCustomSiteBtn")?.click();
      if (e.target.closest("[data-aia-clear]")) {
        clearFilters();
        return applyFilters();
      }
      const launchBtn = e.target.closest("[data-aia-launch-mode]");
      if (launchBtn) return launchActiveAccount(launchBtn.dataset.aiaLaunchMode);
      if (e.target.closest("[data-aia-stop-active]")) return stopActiveAccount();
    });

    // Right details drawer quick actions
    $("aiaDetailBody")?.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-aia-act]");
      if (!btn) return;
      const acc = getActiveAccount();
      if (!acc) return;
      const act = btn.dataset.aiaAct;
      try {
        if (act === "pin") {
          await api(`${EXT_API}/accounts/${encodeURIComponent(acc.id)}/pin`, {
            method: "POST",
            body: JSON.stringify({ pinned: !acc.pinned }),
          });
          toast(acc.pinned ? "已取消置顶" : "已置顶该账号");
          await loadState({ silent: true });
        } else if (act === "edit") {
          openEditAccountModal(acc);
        } else if (act === "toggle-mode") {
          await launchActiveAccount("dock");
        } else if (act === "copy-cookie") {
          const res = await api(`${EXT_API}/accounts/${encodeURIComponent(acc.id)}/cookies?format=header`);
          if (!res?.text) return toast("该账号暂无可复制的平台 Cookie", true);
          await navigator.clipboard.writeText(res.text);
          toast(`已复制 ${res.count} 条 Cookie 到剪贴板`);
        } else if (act === "refresh-quota") {
          await doRefreshSingle(acc.id);
        } else if (act === "reload-page") {
          if (acc.profile_status !== "running") return toast("请先启动该账号页面", true);
          if (embed.profileId === acc.profile_id) embedControl("reload");
          else await api(`/profiles/${encodeURIComponent(acc.profile_id)}/pages/navigate`, { method: "POST", body: JSON.stringify({ url: acc.entry_url }) });
          toast("已刷新账号页面");
        } else if (act === "cooldown") {
          const mins = acc.cooldown_remaining_secs > 0 ? 0 : 15;
          await api(`${EXT_API}/accounts/${encodeURIComponent(acc.id)}/cooldown`, {
            method: "POST",
            body: JSON.stringify({ minutes: mins }),
          });
          toast(mins > 0 ? "已标记限流冷却 15 分钟（智能切号将自动跳过）" : "已解除冷却状态");
          await loadState({ silent: true });
        } else if (act === "clear-session") {
          const ok = await askConfirm({
            title: "清理会话并重登",
            text: `确定清空 <strong>${esc(acc.display_name)}</strong> 的全部 Cookie 并重新登录吗？`,
            okText: "清理并重登",
            danger: true,
          });
          if (!ok) return;
          teardownEmbedStream();
          await api(`${EXT_API}/accounts/${encodeURIComponent(acc.id)}/clear-session`, {
            method: "POST",
            body: JSON.stringify({ relaunch: true }),
          });
          toast("已清理会话并重新打开登录页");
          await loadState({ silent: true });
        } else if (act === "remove") {
          const ok = await askConfirm({
            title: "移除该 AI 账号",
            text: `确定将 <strong>${esc(acc.display_name)}</strong> 从 AI 叠号台移除吗？（底层浏览器窗口和数据将保留在基础环境中）`,
            okText: "确认移除",
            danger: true,
          });
          if (!ok) return;
          teardownEmbedStream();
          await api(`${EXT_API}/accounts/${encodeURIComponent(acc.id)}`, { method: "DELETE" });
          toast("已移除该账号");
          await loadState({ silent: true });
        }
      } catch (err) {
        toast(err.message, true);
      }
    });

    // Add Account modal
    $("aiaAddModeSeg")?.addEventListener("click", (e) => {
      const b = e.target.closest("[data-aia-add-tab]");
      if (b) setAddModalTab(b.dataset.aiaAddTab);
    });
    $("aiaAddSubmitBtn")?.addEventListener("click", async () => {
      const btn = $("aiaAddSubmitBtn");
      btn.disabled = true;
      try {
        const body = {
          provider_id: $("aiaAddProvider").value,
          alias: $("aiaAddAlias").value.trim(),
          cookies: $("aiaAddCookies").value.trim() || undefined,
        };
        if (aia.addTab === "bind") {
          body.profile_id = $("aiaAddProfileSelect").value;
          if (!body.profile_id) throw new Error("请先选择一个已有浏览器窗口");
        } else {
          body.proxy_id = $("aiaAddProxy").value || undefined;
          body.timezone = $("aiaAddTimezone").value.trim() || undefined;
          body.fp_mode = $("aiaAddFpMode").value;
        }
        const created = await api(`${EXT_API}/accounts`, { method: "POST", body: JSON.stringify(body) });
        closeModal("aiaAddMask");
        toast(`已添加账号：${created.display_name}`);
        await selectAccount(created.id);
        if (typeof refresh === "function") refresh({ silent: true, background: true }).catch(() => {});
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    // Edit Account modal -> jump to full native #profileMask editor
    $("aiaEditFullProfileBtn")?.addEventListener("click", () => {
      const id = $("aiaEditId")?.value;
      const acc = aia.allAccounts.find((x) => x.id === id) || getActiveAccount();
      if (!acc?.profile_id || typeof openProfileModal !== "function") return;
      closeModal("aiaEditMask");
      openProfileModal(acc.profile_id, {
        onSaved() {
          loadState({ silent: true });
        },
      });
    });

    // Edit Account modal
    $("aiaEditSaveBtn")?.addEventListener("click", async () => {
      const id = $("aiaEditId").value;
      if (!id) return;
      const btn = $("aiaEditSaveBtn");
      btn.disabled = true;
      try {
        const body = {
          alias: $("aiaEditAlias").value.trim(),
          proxy_id: $("aiaEditProxy").value,
          timezone: $("aiaEditTimezone").value.trim(),
        };
        const rawCk = $("aiaEditCookies").value.trim();
        if (rawCk) {
          body.cookies = rawCk;
          body.cookie_mode = $("aiaEditCookieMode").value;
        }
        await api(`${EXT_API}/accounts/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) });
        closeModal("aiaEditMask");
        toast("已保存账号配置");
        await loadState({ silent: true });
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    // Custom Site modal
    $("aiaCpSubmitBtn")?.addEventListener("click", async () => {
      const btn = $("aiaCpSubmitBtn");
      btn.disabled = true;
      try {
        const created = await api(`${EXT_API}/providers`, {
          method: "POST",
          body: JSON.stringify({
            name: $("aiaCpName").value.trim(),
            entry_url: $("aiaCpUrl").value.trim(),
            allowed_hosts: $("aiaCpHosts").value.trim(),
            color: $("aiaCpColor").value,
          }),
        });
        closeModal("aiaCustomProvMask");
        toast(`已添加自定义站点：${created.name}`);
        await loadState({ silent: true });
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    // Overview modal actions
    $("aiaOverviewRefreshBtn")?.addEventListener("click", async () => {
      await doRefreshAll();
      await openOverviewModal();
    });
    $("aiaOverviewBody")?.addEventListener("click", (e) => {
      const smartBtn = e.target.closest("[data-ov-smart]");
      if (smartBtn) {
        closeModal("aiaOverviewMask");
        doSmartSwitch(smartBtn.dataset.ovSmart);
        return;
      }
      const focusBtn = e.target.closest("[data-ov-focus]");
      if (focusBtn) {
        closeModal("aiaOverviewMask");
        selectAccount(focusBtn.dataset.ovFocus);
      }
    });

    // Settings modal
    $("aiaSetSaveBtn")?.addEventListener("click", async () => {
      try {
        aia.settings = await api(`${EXT_API}/settings`, {
          method: "PUT",
          body: JSON.stringify({
            warm_pool_limit: Number($("aiaSetWarmPoolLimit")?.value || 3),
            sync_interval_mins: Number($("aiaSetSyncInterval").value || 0),
            auto_launch_on_smart_switch: Boolean($("aiaSetAutoLaunch").checked),
          }),
        });
        renderPoolBar();
        closeModal("aiaSettingsMask");
        toast("已保存插件偏好设置");
      } catch (err) {
        toast(err.message, true);
      }
    });

    // Keyboard shortcuts when inside AI Accounts page (Cmd/Ctrl + 1..9, Cmd/Ctrl + [ / ])
    document.addEventListener("keydown", (e) => {
      if (!aia.pageOpen || document.querySelector("dialog[open]")) return;
      if (e.key === "Escape") {
        if (tools.open) {
          tools.open = false;
          tools.querySelector("summary").focus();
        } else if (aia.detailOpen) $("aiaDetailCloseBtn").click();
        return;
      }
      if (!(e.metaKey || e.ctrlKey) || e.altKey) return;
      const accounts = visibleAccounts();
      if (/^[1-9]$/.test(e.key)) {
        const idx = Number(e.key) - 1;
        if (accounts[idx]) {
          e.preventDefault();
          selectAccount(accounts[idx].id);
        }
      } else if (e.key === "[" || e.key === "]") {
        if (accounts.length <= 1) return;
        e.preventDefault();
        const curIdx = accounts.findIndex((x) => x.id === aia.activeAccountId);
        const delta = e.key === "[" ? -1 : 1;
        const nextIdx = (curIdx + delta + accounts.length) % accounts.length;
        selectAccount(accounts[nextIdx].id);
      }
    });
  }

  bindEvents();

  if (typeof window.registerPageHooks === "function") {
    const hooks = {
      open() {
        aia.pageOpen = true;
        if (typeof toggleSideAgent === "function" && typeof agentState === "object" && agentState?.open) {
          aia.restoredAgentDock = true;
          toggleSideAgent(false);
        }
        loadState({ silent: false });
      },
      leave() {
        if (!aia.pageOpen) return;
        aia.pageOpen = false;
        aia.activateSeq += 1;
        aia.embedAccountId = "";
        if (dock.active) exitDockMode({ restoreWindow: true, nextView: "quota" });
        $("aiaTools").open = false;
        setDetails(false);
        hideHoverCard();
        teardownEmbedStream({ releaseIdleRelay: true });
        clearFrameCache();
        if (aia.restoredAgentDock && typeof toggleSideAgent === "function" && typeof agentState === "object" && !agentState?.open) {
          toggleSideAgent(true);
        }
        aia.restoredAgentDock = false;
      },
      onRefresh() {
        if (aia.pageOpen) loadState({ silent: true });
      },
    };
    window.registerPageHooks("ai-accounts", hooks);
    // The core router can run before deferred extension scripts on a deep link.
    if ($("page-ai-accounts").classList.contains("active")) {
      window.syncWorkspaceModeForPage?.("ai-accounts");
      hooks.open();
    }
  }
})();
