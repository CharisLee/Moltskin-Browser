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
    settings: { sync_interval_mins: 0, default_run_mode: "web", auto_launch_on_smart_switch: false },
    activeProviderFilter: "all",
    searchQuery: "",
    activeAccountId: localStorage.getItem("moltskin.aia.activeId") || "",
    stageMode: localStorage.getItem("moltskin.aia.stageMode") || "embed", // embed | window
    detailOpen: false,
    sortByQuota: false,
    embedAccountId: "",
    refreshing: new Set(),
    addTab: "new",
    pageOpen: false,
    restoredAgentDock: false,
    busyIds: new Set(),
  };

  /* ---- Embedded Live Chromium Viewport State (reuses Moltskin binary WS bridge) ---- */
  const embed = {
    profileId: "",
    targetId: "",
    ws: null,
    reconnectTimer: null,
    decoding: false,
    latestBuf: null,
    deviceWidth: 1280,
    deviceHeight: 800,
    pendingMove: null,
    moveRaf: 0,
    wheelAcc: null,
    wheelRaf: 0,
    composing: false,
    decoder: new TextDecoder("utf-8"),
  };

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
    if (acc.auth_state === "logged_out" || acc.cookie_expiry?.expired) return { text: "登录已失效", tone: "err" };
    if (acc.auth_state === "error" || acc.last_error) return { text: "同步失败", tone: "err" };
    if (acc.cooldown_remaining_secs > 0) return { text: "冷却中", tone: "warn" };
    if (acc.exhausted) return { text: "已用尽", tone: "err" };
    if (acc.auth_state !== "authenticated") return { text: "待同步", tone: "" };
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
    const color = ["chatgpt", "grok"].includes(acc.provider_id) ? "var(--text)" : acc.provider_color;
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
    if (!getActiveAccount()) {
      aia.activeAccountId = visibleAccounts()[0]?.id || "";
      aia.embedAccountId = "";
      setDetails(false);
    }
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
      aia.providers = data.providers || [];
      const order = new Map(aia.providers.map((p, index) => [p.id, index]));
      // Preserve the server's order within each provider, with pinned accounts first.
      aia.allAccounts = (data.accounts || []).sort((a, b) =>
        Number(b.pinned) - Number(a.pinned) || order.get(a.provider_id) - order.get(b.provider_id));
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
    host.innerHTML = visibleAccounts().map((acc) => {
      const active = acc.id === aia.activeAccountId;
      const left = remaining(acc);
      const state = accountStatusText(acc);
      const label = acc.exhausted ? "已用尽" : left === null ? "待同步" : `剩 ${left}%`;
      const title = `${acc.provider_short} · ${acc.display_name}`;
      const flag = acc.profile_status === "running" ? "运行中" : "";
      const alert = state.tone === "err" || acc.cooldown_remaining_secs > 0;
      const tag = alert && state.text !== label ? state.text : flag;
      return `<button type="button" class="aia-row ${active ? "active" : ""}" data-aia-account="${esc(acc.id)}" aria-pressed="${active}" title="${esc(title)}">
        ${providerIcon(acc)}
        <span class="aia-row-main">
          <span class="aia-row-top">
            <strong data-no-i18n>${esc(title)}</strong>
            ${acc.pinned ? '<svg class="i"><use href="#i-pin"/></svg>' : ""}
            ${tag ? `<small class="${state.tone}">${esc(tag)}</small>` : ""}
            ${active ? '<svg class="i"><use href="#i-check"/></svg>' : ""}
          </span>
          <span class="aia-row-quota ${quotaTone(left)}">
            <span class="aia-mini-bar"><span style="width:${left ?? 0}%"></span></span>
            <span>${esc(label)}</span>
          </span>
        </span>
      </button>`;
    }).join("");
    if (focused) Array.from(host.children).find((el) => el.dataset.aiaAccount === focused)?.focus({ preventScroll: true });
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

  function renderStageHeaderAndBody() {
    const acc = getActiveAccount();
    const live = !!acc && acc.id === aia.embedAccountId && acc.profile_status === "running" && aia.pageOpen;
    $("aiaStageHead").hidden = !acc;
    $("aiaStagePlaceholder").hidden = live;
    $("aiaEmbedChrome").hidden = !live;
    $("aiaEmbedCanvasWrap").hidden = !live;
    $("aiaDashboard").hidden = !acc;
    $("aiaEmpty").hidden = !!acc;
    if (!live) teardownEmbedStream();
    if (!acc) {
      const filtered = aia.searchQuery || aia.activeProviderFilter !== "all";
      $("aiaEmpty").innerHTML = `<svg class="i"><use href="#i-ai-hub"/></svg>
        <h2>${filtered ? "未找到匹配的账号" : "暂无账号"}</h2>
        ${filtered ? '<button type="button" class="btn" data-aia-clear>清除筛选</button>'
          : '<button type="button" class="btn primary" data-aia-empty-add>添加账号</button><button type="button" class="aia-tool" data-aia-empty-discover>导入已有窗</button>'}`;
      return;
    }

    const left = remaining(acc);
    const label = acc.quota_window_label;
    const plan = label && label !== acc.provider_short ? `${acc.provider_short} · ${label}` : acc.provider_short;
    const status = accountStatusText(acc);
    $("aiaIdentity").innerHTML = `${providerIcon(acc)}<div><strong data-no-i18n title="${esc(acc.display_name)}">${esc(acc.display_name)}</strong>
      <span title="${esc(plan)}">${esc(plan)}</span></div>`;
    $("aiaStatus").className = status.tone;
    $("aiaStatus").textContent = status.text;
    $("aiaStageRefreshQuotaBtn").disabled = aia.refreshing.has(acc.id);
    if (live) {
      if (embed.profileId !== acc.profile_id || embed.ws?.readyState > WebSocket.OPEN) connectEmbedStream(acc.profile_id);
      return;
    }

    const ring = $("aiaRing");
    ring.setAttribute("stroke-dasharray", `${left ?? 0} 100`);
    ring.style.opacity = left ? "1" : "0";
    ring.setAttribute("class", quotaTone(left));
    $("aiaRemainingPct").innerHTML = left === null ? "—" : `${left}<small>%</small>`;
    $("aiaUsageLabel").textContent = left === null ? "额度信息" : "已用额度";
    $("aiaUsed").textContent = left === null ? acc.quota_detail?.plan_value || acc.quota_text || "待同步" : `${100 - left}%`;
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
  function teardownEmbedStream() {
    if (embed.reconnectTimer) {
      clearTimeout(embed.reconnectTimer);
      embed.reconnectTimer = null;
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
      $("aiaEmbedTabs").innerHTML = meta.tabs.map((t) => {
        const label = String(t.title || t.url || "新标签页").slice(0, 24);
        return `<button type="button" class="aia-embed-tab ${t.active ? "active" : ""}" data-aia-tab="${esc(t.target_id)}" title="${esc(t.url || label)}"><span>${esc(label)}</span></button>`;
      }).join("");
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
          const bmp = await createImageBitmap(blob);
          if (source !== embed.ws) {
            bmp.close();
            continue;
          }
          if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
            canvas.width = bmp.width;
            canvas.height = bmp.height;
          }
          ctx.drawImage(bmp, 0, 0);
          bmp.close();
        }
        $("aiaEmbedOverlay").hidden = true;
        setEmbedStatus("实时投屏", true);
      }
    } catch (_) {
      /* ignore transient decode errors */
    } finally {
      embed.decoding = false;
      if (embed.latestBuf) pumpEmbedFrames();
    }
  }

  async function connectEmbedStream(profileId) {
    teardownEmbedStream();
    embed.profileId = profileId;
    $("aiaEmbedUrlInput").value = "";
    $("aiaEmbedTabs").replaceChildren();
    $("aiaEmbedCanvas").width = 0;
    const overlay = $("aiaEmbedOverlay");
    if (overlay) {
      overlay.hidden = false;
      $("aiaEmbedOverlayText").textContent = "正在连接隔离浏览器实时视口…";
    }
    setEmbedStatus("连接中…", false);
    try {
      const wrap = $("aiaEmbedCanvasWrap");
      const sw = Math.max(640, Math.round(wrap?.clientWidth || 1080));
      const sh = Math.max(420, Math.round(wrap?.clientHeight || 720));
      const sess = await api(`/profiles/${encodeURIComponent(profileId)}/live/session`, {
        method: "POST",
        body: JSON.stringify({ width: sw, height: sh }),
      });
      if (!aia.pageOpen || embed.profileId !== profileId) return;
      applyEmbedMeta(sess);
      const wsUrl = sess.ws_url || "";
      if (!wsUrl) {
        embed.profileId = "";
        setEmbedStatus("投屏不可用", false);
        return;
      }
      const ws = new WebSocket(wsUrl);
      ws.binaryType = "arraybuffer";
      embed.ws = ws;
      ws.onopen = () => setEmbedStatus("已连接", true);
      ws.onmessage = (ev) => {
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
      if (embed.profileId !== profileId) return;
      embed.profileId = "";
      setEmbedStatus("连接失败", false);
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
      if ((ev.metaKey || ev.ctrlKey) && /^[1-9\[\]]$/.test(ev.key)) return;
      ev.preventDefault();
      const key = ev.key;
      const isPrintable = key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey;
      if (isPrintable) {
        embedSendInput([{ kind: "text", text: key }]);
      } else {
        embedSendInput([{ kind: "key", type: "rawKeyDown", key, code: ev.code, windowsVirtualKeyCode: ev.keyCode, modifiers: mods(ev) }]);
      }
    };
    const onKeyUp = (ev) => {
      if (embed.composing || ev.isComposing) return;
      embedSendInput([{ kind: "key", type: "keyUp", key: ev.key, code: ev.code, windowsVirtualKeyCode: ev.keyCode, modifiers: mods(ev) }]);
    };

    canvas.addEventListener("keydown", onKeyDown);
    canvas.addEventListener("keyup", onKeyUp);
    if (ime) {
      ime.addEventListener("compositionstart", () => { embed.composing = true; });
      ime.addEventListener("compositionend", (ev) => {
        embed.composing = false;
        const txt = ev.data || ime.value;
        ime.value = "";
        if (txt) embedSendInput([{ kind: "text", text: txt }]);
      });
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
    const modeLabel = aia.stageMode === "embed" ? "网页隔离模式（内嵌）" : "独立桌面窗口模式";
    const isCooling = acc.cooldown_remaining_secs > 0;

    body.innerHTML = `
      <div class="aia-card">
        <div class="aia-card-head">
          <strong data-no-i18n class="aia-card-title" title="${esc(acc.display_name)}">${esc(acc.display_name)}</strong>
          <span class="aia-plat-pill">${esc(acc.provider_short)}</span>
        </div>
        <div class="aia-kv"><span class="aia-kv-k">运行模式</span><span class="aia-kv-v">${esc(modeLabel)}</span></div>
        <div class="aia-kv"><span class="aia-kv-k">账号状态</span><span class="aia-kv-v ${st.tone}">${esc(st.text)}</span></div>
        <div class="aia-kv"><span class="aia-kv-k">Cookie</span><span class="aia-kv-v ${ceTone}">${esc(ce.short)}</span></div>
      </div>

      <div class="aia-sec-title">额度与套餐</div>
      <div class="aia-card">
        ${quotaCardInner}
        <div class="aia-kv"><span class="aia-kv-k">最近同步</span><span class="aia-kv-v">${esc(acc.last_sync_at ? relTime(acc.last_sync_at) : "未同步")}</span></div>
      </div>

      <div class="aia-sec-title">网络与环境隔离</div>
      <div class="aia-card">
        <div class="aia-kv"><span class="aia-kv-k">代理路由</span><span class="aia-kv-v" title="${esc(proxyText)}">${esc(proxyText)}</span></div>
        <div class="aia-kv"><span class="aia-kv-k">伪装时区</span><span class="aia-kv-v">${esc(tzText)}</span></div>
        <div class="aia-kv"><span class="aia-kv-k">指纹画像</span><span class="aia-kv-v">${esc(fpText)}</span></div>
        <div class="aia-kv"><span class="aia-kv-k">WebRTC</span><span class="aia-kv-v ${acc.webrtc_policy === "proxy" || acc.webrtc_policy === "disabled" ? "ok" : "warn"}">${acc.webrtc_policy === "proxy" ? "仅走代理" : (acc.webrtc_policy === "disabled" ? "已禁用" : "标准")}</span></div>
      </div>

      <div class="aia-sec-title">快捷操作</div>
      <div class="aia-action-stack">
        <button type="button" class="aia-action-btn" data-aia-act="pin"><span>${acc.pinned ? "取消置顶该账号" : "置顶该账号"}</span><span>${acc.pinned ? "★" : "☆"}</span></button>
        <button type="button" class="aia-action-btn" data-aia-act="edit"><span>编辑名称 / 代理 / Cookie</span></button>
        <button type="button" class="aia-action-btn" data-aia-act="toggle-mode"><span>${aia.stageMode === "embed" ? "切换独立桌面窗口" : "切换内嵌实时网页"}</span></button>
        <button type="button" class="aia-action-btn" data-aia-act="copy-cookie"><span>复制 Cookie</span></button>
        <button type="button" class="aia-action-btn" data-aia-act="refresh-quota"><span>刷新额度与状态</span></button>
        <button type="button" class="aia-action-btn" data-aia-act="reload-page"><span>刷新账号页面</span></button>
        <button type="button" class="aia-action-btn" data-aia-act="cooldown"><span>${isCooling ? "解除限流冷却" : "标记冷却（15 分钟）"}</span></button>
        <button type="button" class="aia-action-btn" data-aia-act="clear-session"><span>清理会话并重登</span></button>
        <button type="button" class="aia-action-btn danger" data-aia-act="remove"><span>移除该账号</span></button>
      </div>
    `;
  }

  /* ---------------- Actions ---------------- */
  async function selectAccount(accountId) {
    if (!accountId) return;
    if (accountId !== aia.activeAccountId) {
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
    }
    $("aiaAccountGroups").querySelector(".active")?.scrollIntoView({ block: "nearest" });
  }

  async function launchActiveAccount(mode) {
    const acc = getActiveAccount();
    if (!acc) return;
    setDetails(false);
    aia.stageMode = mode;
    localStorage.setItem("moltskin.aia.stageMode", mode);
    aia.busyIds.add(acc.id);
    renderStageHeaderAndBody();
    try {
      if (mode === "embed") {
        if (acc.profile_status !== "running") {
          await api(`/profiles/${encodeURIComponent(acc.profile_id)}/launch`, {
            method: "POST",
            body: JSON.stringify({ background: true }),
          });
        }
      } else {
        await api(`/profiles/${encodeURIComponent(acc.profile_id)}/focus`, {
          method: "POST",
          body: JSON.stringify({ url: acc.entry_url || "", launch_if_stopped: true }),
        });
      }
      if (aia.activeAccountId === acc.id && aia.pageOpen) {
        aia.embedAccountId = mode === "embed" ? acc.id : "";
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
    teardownEmbedStream();
    try {
      await api(`/profiles/${encodeURIComponent(acc.profile_id)}/stop`, { method: "POST" });
      toast("已关闭隔离会话并保存登录态");
      await loadState({ silent: true });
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
      if (aia.settings.auto_launch_on_smart_switch) await launchActiveAccount(aia.stageMode);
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
      toast(updated.last_error || "已更新账号额度与状态", !!updated.last_error);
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

  function openAddAccountModal(defaultProviderId = "") {
    const provSel = $("aiaAddProvider");
    const targetProv = defaultProviderId || (aia.activeProviderFilter !== "all" ? aia.activeProviderFilter : (aia.providers[0]?.id || "chatgpt"));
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
    setAddModalTab("new");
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
      const plats = Array.isArray(ov?.by_provider) ? ov.by_provider : [];
      const alerts = Array.isArray(ov?.alerts) ? ov.alerts : [];

      const platsHtml = plats.length
        ? `<div class="aia-ov-grid">${plats.map((p) => {
            const avg = typeof p.avg_remaining_percent === "number" ? `均余 ${p.avg_remaining_percent}%` : "待同步";
            return `<div class="aia-ov-plat">
              <div style="display:flex;justify-content:space-between;align-items:center">
                <strong style="font-size:13px">${esc(p.name)}</strong>
                <span class="aia-plat-pill">${p.total} 号</span>
              </div>
              <div style="font-size:11.5px;color:var(--muted)">在线 ${p.authenticated} · 运行 ${p.running} · 限额 ${p.exhausted}</div>
              <div style="font-size:11.5px;font-weight:600;color:var(--accent-strong)">${esc(avg)}</div>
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
      $("aiaSetSyncInterval").value = String(aia.settings.sync_interval_mins || 0);
      $("aiaSetAutoLaunch").checked = Boolean(aia.settings.auto_launch_on_smart_switch);
      openModal("aiaSettingsMask");
    });

    const list = $("aiaAccountGroups");
    list.addEventListener("click", (e) => {
      const row = e.target.closest("[data-aia-account]");
      if (row) selectAccount(row.dataset.aiaAccount);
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
    $("aiaStageRefreshQuotaBtn").addEventListener("click", () => {
      if (aia.activeAccountId) doRefreshSingle(aia.activeAccountId);
    });
    $("aiaToggleDetailBtn").addEventListener("click", () => setDetails(!aia.detailOpen));
    $("aiaDetailCloseBtn").addEventListener("click", () => {
      setDetails(false);
      $("aiaToggleDetailBtn").focus();
    });
    $("aiaBackToQuota").addEventListener("click", () => {
      aia.embedAccountId = "";
      renderStageHeaderAndBody();
    });

    // Embed toolbar buttons
    $("aiaEmbedBackBtn")?.addEventListener("click", () => embedControl("back"));
    $("aiaEmbedFwdBtn")?.addEventListener("click", () => embedControl("forward"));
    $("aiaEmbedReloadBtn")?.addEventListener("click", () => embedControl("reload"));
    $("aiaPopoutBtn")?.addEventListener("click", () => launchActiveAccount("window"));
    $("aiaEmbedUrlInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        const url = $("aiaEmbedUrlInput").value.trim();
        if (url) embedControl("navigate", { url });
      }
    });
    $("aiaEmbedTabs")?.addEventListener("click", (e) => {
      const tab = e.target.closest("[data-aia-tab]");
      if (tab) embedControl("switch_tab", { target_id: tab.dataset.aiaTab });
    });

    // Stage placeholder buttons
    $("aiaStagePlaceholder")?.addEventListener("click", (e) => {
      if (e.target.closest("[data-aia-empty-add]")) return openAddAccountModal();
      if (e.target.closest("[data-aia-empty-discover]")) return doDiscoverProfiles();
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
          const nextMode = aia.stageMode === "embed" ? "window" : "embed";
          if (acc.profile_status === "running") await launchActiveAccount(nextMode);
          else {
            aia.stageMode = nextMode;
            localStorage.setItem("moltskin.aia.stageMode", nextMode);
            renderStageHeaderAndBody();
            renderDetailDrawer();
          }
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
            sync_interval_mins: Number($("aiaSetSyncInterval").value || 0),
            auto_launch_on_smart_switch: Boolean($("aiaSetAutoLaunch").checked),
          }),
        });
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
        aia.embedAccountId = "";
        $("aiaTools").open = false;
        setDetails(false);
        hideHoverCard();
        teardownEmbedStream();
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
