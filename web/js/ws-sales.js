(function initSalesWorkspace() {
  const CHANNEL_LABELS = {
    linkedin: "LinkedIn",
    x: "X / Twitter",
    instagram: "Instagram",
    tiktok: "TikTok",
    douyin: "抖音",
    youtube: "YouTube",
    whatsapp: "WhatsApp",
    email: "邮件",
    xiaohongshu: "小红书",
    website: "独立站",
    other: "其他",
  };
  const TIER_STYLES = {
    S: "background:#fef3c7;color:#92400e;border-color:#f59e0b",
    A: "background:#dbeafe;color:#1e40af;border-color:#93c5fd",
    B: "background:#f3f4f6;color:#374151;border-color:#d1d5db",
    C: "background:#fafafa;color:#6b7280;border-color:#e5e7eb",
  };
  const KIND_LABELS = {
    dm: "社媒私信",
    email: "邮件往来",
    quote: "报价/样品",
    call: "语音/视频",
    note: "跟进备忘",
    window_open: "打开窗口",
    stage_change: "阶段变更",
  };
  const SOCIAL_HINTS = ["linkedin", "x", "twitter", "instagram", "tiktok", "whatsapp", "youtube", "gmail", "xiaohongshu"];

  const salesState = {
    allItems: [],
    view: "history",
    freeWindow: false,
    openingChat: null,
    selection: 0,
    overview: 0,
    tab: "chat",          // "chat" | "radar" | "outreach"
    rhythm: "",           // "" | "needs_reply" | "followup_48h" | "pending_icebreak"
    stageProfileId: "",   // Currently selected fingerprint window in main stage (works even with 0 leads!)
    termOpen: false,      // Docked split terminal visible below live browser
    termExpanded: false,  // Full-stage terminal expansion
    drawerOpen: false,    // Collapsible right customer dossier drawer
    drawerTab: "timeline",// "timeline" | "edit"
    items: [],
    summary: {},
    radarRevision: 0,
    radarPresets: [],
    radarCandidates: [],
    radarMode: "keyword_comments",
    activeLeadId: "",
    activeLead: null,
    outreachIndex: 0,
    aiOptions: [],
    outreachOptions: [],
    termHistory: [],
    termHistIdx: -1,
  };

  const launchButtons = ["scLiveLaunchBtn", "scLiveOverlayStartBtn", "scLiveOverlayInboxBtn", "scLiveInboxBtn"];
  const chatDrafts = new SalesDrafts();
  const outreachDrafts = new SalesDrafts();

  function resetSuggestions(outreach) {
    const box = $(outreach ? "oqOptionChips" : "scAiOptionsBox");
    box.hidden = true;
    box.replaceChildren();
    if (outreach) salesState.outreachOptions = [];
    else {
      salesState.aiOptions = [];
      $("scAiProviderHint").textContent = "";
    }
  }

  function bindChatDraft(lead) {
    const previous = chatDrafts.draft;
    if (previous) {
      previous.text = $("scComposer").value;
      previous.log = $("recLogInput").value;
      previous.kind = $("recLogKind").value;
      previous.dir = $("recLogDir").value;
      previous.scenario = $("scAiScenario").value;
    }
    if (!chatDrafts.bind(lead?.id, activeStageProfileId())) return;
    const draft = chatDrafts.draft;
    $("scComposer").value = draft.text;
    $("recLogInput").value = draft.log;
    $("recLogKind").value = draft.kind || "note";
    $("recLogDir").disabled = $("recLogKind").value === "note";
    $("recLogDir").value = draft.dir || "outbound";
    $("scAiScenario").value = draft.scenario || (lead?.pending_icebreak ? "icebreaker" : lead?.followup_48h ? "followup_warmup" : "inquiry_reply");
    resetSuggestions(false);
    if (salesState.openingChat) {
      salesState.openingChat = null;
      for (const id of launchButtons) $(id).disabled = false;
    }
    salesState.termHistory = [];
    salesState.termHistIdx = -1;
    $("scTermInput").value = "";
    $("scLiveUrlInput").value = lead?.conversation_url || lead?.profile_url || "";
    if (slLive.slot === "chat") _slTeardown();
  }

  function canReturnToIntake() {
    return salesState.tab === "chat" && salesState.freeWindow && !salesState.allItems.length;
  }

  function syncFreeWindowButton() {
    const button = $("scFreeWindow");
    const back = canReturnToIntake();
    const icon = back ? "#i-edit" : "#i-window";
    const use = button.querySelector("use");
    if (use.getAttribute("href") === icon) return;
    const label = back ? "快速录入" : "浏览器窗口";
    use.setAttribute("href", icon);
    button.querySelector("span").textContent = label;
    button.setAttribute("aria-label", label);
    button.title = label;
  }

  function syncView() {
    syncFreeWindowButton();
    const lead = salesState.activeLead;
    const welcome = !lead && !salesState.allItems.length && !salesState.freeWindow;
    const noResults = !lead && salesState.allItems.length > 0 && !salesState.items.length && !salesState.freeWindow;
    const browser = !welcome && !noResults && (!lead || salesState.view === "browser");
    $("scNoResults").hidden = !noResults;
    $("scStart").hidden = !welcome;
    $("scHistory").hidden = !lead || browser;
    $("scBrowser").hidden = !browser;
    $("scViewBar").hidden = !lead;
    $("scHistoryBtn").setAttribute("aria-pressed", String(!browser));
    $("scBrowserBtn").setAttribute("aria-pressed", String(browser));
    $("scOpenChatBtn").hidden = browser;
    $("scInsertLiveBtn").hidden = !browser;
    $("scLogSentQuickBtn").hidden = !lead;
    $("scGenOptionsBtn").hidden = !lead;
    $("scAiScenario").hidden = !lead;
    $("scRhythmText").hidden = !lead;
    $("scDueShortcut").hidden = !lead;
    $("scCapturePageBtn").disabled = !findProfile(activeStageProfileId());
    $("scSyncWindowBtn").hidden = !lead || !browser;
    updatePreviewButton();
    if (!browser) {
      if (slLive.slot === "chat") _slTeardown();
      $("scComposerDock").hidden = !lead;
    } else {
      $("scComposerDock").hidden = salesState.termExpanded || (!lead && !activeStageProfileId());
      syncChatLiveView();
    }
  }

  function showView(view) {
    salesState.view = view;
    if (view === "browser") {
      salesState.drawerOpen = false;
      syncDrawerLayout();
    }
    syncView();
  }

  function browseFreely(pid = "") {
    salesState.selection++;
    salesState.freeWindow = true;
    salesState.pending = "";
    $("salesDesk").inert = false;
    if (pid) salesState.stageProfileId = pid;
    renderActiveChat(null);
  }

  /* Shared live connection for the customer and outreach panes. */

  const slLive = {
    generation: 0,
    connecting: false,
    ready: false,
    clicked: false,
    target: "",
    url: "",
    slot: "chat",         // "chat" | "outreach"
    profileId: "",
    ws: null,
    decoding: false,
    latestBuf: null,
    deviceWidth: 1280,
    deviceHeight: 800,
    composing: false,
    pendingMove: null,
    moveRaf: 0,
    wheelAcc: null,
    wheelRaf: 0,
  };
  const _slTextDecoder = new TextDecoder("utf-8");

  function _slotEls(slot = slLive.slot) {
    if (slot === "outreach") {
      return {
        canvas: $("oqLiveCanvas"),
        stage: $("oqLiveStage"),
        overlay: $("oqLiveOverlay"),
        overlayTitle: $("oqLiveOverlayTitle"),
        overlaySub: $("oqLiveOverlaySub"),
        statusPill: $("oqLiveStatusPill"),
        urlInput: $("oqLiveUrlInput"),
        tabsBar: null,
      };
    }
    return {
      canvas: $("scLiveCanvas"),
      stage: $("scLiveStage"),
      overlay: $("scLiveOverlay"),
      overlayTitle: $("scLiveOverlayTitle"),
      overlaySub: $("scLiveOverlaySub"),
      statusPill: $("scLiveStatusPill"),
      urlInput: $("scLiveUrlInput"),
      tabsBar: $("scLiveTabsBar"),
    };
  }

  function _slSetStatus(text, ok = false, slot = slLive.slot) {
    const { statusPill } = _slotEls(slot);
    if (!statusPill) return;
    statusPill.textContent = text;
    if (ok) {
      statusPill.setAttribute("style", "margin:0;font-size:10.5px;flex-shrink:0;background:#dcfce7;color:#166534;border-color:#86efac");
    } else {
      statusPill.setAttribute("style", "margin:0;font-size:10.5px;flex-shrink:0");
    }
  }

  function _slTeardown() {
    discardWindowPreview();
    slLive.generation++;
    slLive.connecting = false;
    slLive.ready = false;
    $("scSyncWindowBtn").disabled = true;
    slLive.clicked = false;
    slLive.target = "";
    slLive.url = "";
    const { canvas, overlay, tabsBar } = _slotEls();
    if (canvas && slLive.profileId) canvas.width = canvas.width;
    if (overlay) overlay.hidden = false;
    if (tabsBar) tabsBar.hidden = true;
    if (slLive.moveRaf) { cancelAnimationFrame(slLive.moveRaf); slLive.moveRaf = 0; }
    if (slLive.wheelRaf) { cancelAnimationFrame(slLive.wheelRaf); slLive.wheelRaf = 0; }
    slLive.pendingMove = null;
    slLive.wheelAcc = null;
    slLive.latestBuf = null;
    if (slLive.ws) {
      const old = slLive.ws;
      slLive.ws = null;
      old.onopen = old.onmessage = old.onerror = old.onclose = null;
      try { old.close(); } catch (_) {}
    }
    slLive.profileId = "";
  }

  function _slCoords(ev, canvasEl) {
    const canvas = canvasEl || _slotEls().canvas;
    if (!canvas) return { x: 0, y: 0 };
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return { x: 0, y: 0 };
    // object-fit: contain can leave margins on either axis.
    const scale = Math.min(rect.width / canvas.width, rect.height / canvas.height);
    const point = (offset, size, pixels, units) => {
      const ratio = (offset - (size - pixels * scale) / 2) / (pixels * scale);
      return Math.round(Math.max(0, Math.min(1, ratio)) * units * 10) / 10;
    };
    return {
      x: point(ev.clientX - rect.left, rect.width, canvas.width, slLive.deviceWidth),
      y: point(ev.clientY - rect.top, rect.height, canvas.height, slLive.deviceHeight),
    };
  }

  function _slMods(ev) {
    return (ev.altKey ? 1 : 0) | (ev.ctrlKey ? 2 : 0) | (ev.metaKey ? 4 : 0) | (ev.shiftKey ? 8 : 0);
  }

  function _slPostInput(events) {
    if (!slLive.ready || !slLive.profileId || !events.length) return;
    if (slLive.ws && slLive.ws.readyState === WebSocket.OPEN) {
      slLive.ws.send(JSON.stringify({ type: "input", events }));
      return;
    }
    api(`/profiles/${encodeURIComponent(slLive.profileId)}/live/input`, {
      method: "POST",
      body: JSON.stringify({ events }),
    }).catch(() => {});
  }

  async function _slControl(action, extra = {}) {
    slLive.clicked = false;
    const generation = slLive.generation;
    const pid = slLive.profileId || (salesState.tab === "outreach" ? $("oqProfileSelect").value : activeStageProfileId());
    if (!pid) return;
    if (slLive.ws && slLive.ws.readyState === WebSocket.OPEN) {
      slLive.ws.send(JSON.stringify({ type: "control", action, ...extra }));
      return;
    }
    try {
      const data = await api(`/profiles/${encodeURIComponent(pid)}/live/control`, {
        method: "POST",
        body: JSON.stringify({ action, ...extra }),
      });
      if (generation === slLive.generation) _slApplyMeta(data);
    } catch (err) { toast(err.message, true); }
  }

  function _slApplyMeta(meta) {
    if (!meta) return;
    const { urlInput, tabsBar } = _slotEls();
    if (meta.target_id && meta.target_id !== slLive.target) {
      discardWindowPreview();
      slLive.target = meta.target_id;
      slLive.clicked = false;
    }
    if (meta.viewport?.width && meta.viewport?.height) {
      slLive.deviceWidth = meta.viewport.width;
      slLive.deviceHeight = meta.viewport.height;
    }
    if (meta.url && slLive.url !== meta.url) {
      discardWindowPreview();
      slLive.url = meta.url;
      slLive.clicked = false;
    }
    if (meta.url && urlInput && document.activeElement !== urlInput) {
      urlInput.value = String(meta.url).startsWith("about:") ? "" : meta.url;
    }
    if (tabsBar && Array.isArray(meta.tabs) && meta.tabs.length) {
      tabsBar.hidden = false;
      const sig = meta.tabs.map((t) => `${t.target_id}:${t.active ? 1 : 0}:${t.title || t.url || ""}`).join("|");
      if (tabsBar.dataset.sig !== sig) {
        tabsBar.dataset.sig = sig;
        tabsBar.innerHTML = meta.tabs.map((t) => {
          const lbl = String(t.title || t.url || "新标签页").slice(0, 24);
          const actStyle = t.active
            ? "background:var(--accent);color:#fff;border-color:var(--accent)"
            : "background:var(--panel-2);color:var(--text-2);border-color:var(--border)";
          return `<button type="button" data-sl-tab="${esc(t.target_id)}" style="padding:2px 8px;border-radius:6px;border:1px solid;font-size:11px;cursor:pointer;white-space:nowrap;${actStyle}" title="${esc(t.url || lbl)}">${esc(lbl)}</button>`;
        }).join("") + `<button type="button" data-sl-newtab="1" style="padding:2px 7px;border-radius:6px;border:1px solid var(--border);background:var(--panel-2);font-size:11px;cursor:pointer">+</button>`;
      }
    }
  }

  async function _slPumpFrames() {
    if (slLive.decoding) return;
    slLive.decoding = true;
    const generation = slLive.generation;
    const { canvas, overlay, urlInput } = _slotEls();
    const ctx = canvas?.getContext("2d", { alpha: false });
    try {
      while (slLive.latestBuf && canvas && ctx) {
        const buf = slLive.latestBuf;
        slLive.latestBuf = null;
        if (buf.byteLength < 8) continue;
        const metaLen = new DataView(buf, 0, 4).getUint32(0, false);
        if (4 + metaLen >= buf.byteLength) continue;
        let header;
        try { header = JSON.parse(_slTextDecoder.decode(new Uint8Array(buf, 4, metaLen))); } catch (_) { continue; }
        if (header.w > 0 && header.h > 0) {
          slLive.deviceWidth = header.w;
          slLive.deviceHeight = header.h;
        }
        if (header.url && header.url !== slLive.url) {
          discardWindowPreview();
          slLive.url = header.url;
          slLive.clicked = false;
        }
        if (header.url && urlInput && document.activeElement !== urlInput) {
          urlInput.value = String(header.url).startsWith("about:") ? "" : header.url;
        }
        const blob = new Blob([new Uint8Array(buf, 4 + metaLen)], { type: "image/jpeg" });
        if (typeof createImageBitmap === "function") {
          const bmp = await createImageBitmap(blob);
          if (generation !== slLive.generation) { bmp.close(); return; }
          if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
            canvas.width = bmp.width;
            canvas.height = bmp.height;
          }
          ctx.drawImage(bmp, 0, 0);
          bmp.close();
        }
        if (!slLive.ready) {
          slLive.ready = true;
          updatePreviewButton();
        }
        if (overlay) overlay.hidden = true;
        _slSetStatus("实时操控中", true);
      }
    } catch (_) {
    } finally {
      slLive.decoding = false;
      if (slLive.latestBuf) _slPumpFrames();
    }
  }

  async function _slConnect(profileId, slot = "chat", targetId = "") {
    if (!profileId || state.page !== "sales-hub" || salesState.tab !== slot) return;
    if (slot === "chat" && ($("scBrowser").hidden || salesState.termExpanded || activeStageProfileId() !== profileId)) return;
    if (slot === "outreach" && $("oqProfileSelect").value !== profileId) return;
    if (!targetId && slLive.slot === slot && slLive.profileId === profileId &&
        (slLive.connecting || (slLive.ws && slLive.ws.readyState <= WebSocket.OPEN))) return;
    _slTeardown();
    const generation = slLive.generation;
    slLive.connecting = true;
    slLive.slot = slot;
    slLive.profileId = profileId;
    _slSetStatus("连接投屏中…", false, slot);
    const { stage, overlay, overlayTitle, overlaySub } = _slotEls(slot);
    overlayTitle.textContent = "连接投屏中…";
    overlaySub.textContent = findProfile(profileId)?.name || "";
    try {
      const sw = Math.max(720, Math.round(stage?.clientWidth || 1024));
      const sh = Math.max(460, Math.round(stage?.clientHeight || 640));
      const sess = await api(`/profiles/${encodeURIComponent(profileId)}/live/session`, {
        method: "POST",
        body: JSON.stringify({ width: sw, height: sh, target_id: targetId }),
      });
      if (generation !== slLive.generation) return;
      if (slot === "chat" && (salesState.tab !== "chat" || salesState.termExpanded)) return;
      if (slot === "outreach" && salesState.tab !== "outreach") return;
      if (targetId && sess.target_id !== targetId) throw new Error("请先启动上方实时窗口并点选聊天输入框");
      _slApplyMeta(sess);
      const ws = new WebSocket(sess.ws_url);
      ws.binaryType = "arraybuffer";
      slLive.ws = ws;
      ws.onopen = () => _slSetStatus("实时操控中", true, slot);
      ws.onmessage = (ev) => {
        if (ev.data instanceof ArrayBuffer) {
          slLive.latestBuf = ev.data;
          _slPumpFrames();
        } else if (typeof ev.data === "string") {
          try {
            const msg = JSON.parse(ev.data);
            if (msg.type === "meta") _slApplyMeta(msg);
          } catch (_) {}
        }
      };
      ws.onclose = () => {
        if (slLive.ws !== ws) return;
        _slTeardown();
        overlayTitle.textContent = "已断开";
        _slSetStatus("已断开", false, slot);
      };
    } catch (err) {
      if (generation !== slLive.generation) return;
      _slSetStatus("窗口未启动", false, slot);
      overlayTitle.textContent = "已断开";
      overlaySub.textContent = err.message;
      overlay.hidden = false;
    } finally {
      if (generation === slLive.generation) slLive.connecting = false;
    }
  }

  /* ---------------- 通用工具与窗口优先级 ---------------- */
  function fmtMoney(v) {
    const n = Number(v || 0);
    if (!n) return "";
    if (n >= 10000) return `$${(n / 1000).toFixed(1)}k`;
    return `$${Math.round(n).toLocaleString()}`;
  }

  function fmtFollowers(n) {
    const v = Number(n || 0);
    if (!v) return "";
    if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M 粉`;
    if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K 粉`;
    return `${v} 粉`;
  }

  function fmtShortTime(iso) {
    if (!iso) return "";
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return iso.slice(5, 16).replace("T", " ");
      const m = String(d.getMonth() + 1).padStart(2, "0");
      const day = String(d.getDate()).padStart(2, "0");
      const hh = String(d.getHours()).padStart(2, "0");
      const mm = String(d.getMinutes()).padStart(2, "0");
      return `${m}-${day} ${hh}:${mm}`;
    } catch (_) { return ""; }
  }

  function orderedProfiles() {
    return (state.profiles || []).toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
  }

  function isSocialProfile(p) {
    const plat = String(p.social_platform || "").toLowerCase();
    const name = String(p.name || "").toLowerCase();
    return Boolean(plat) || SOCIAL_HINTS.some((k) => name.includes(k));
  }

  function pickDefaultStageProfile() {
    const all = orderedProfiles();
    if (!all.length) return "";
    if (salesState.stageProfileId && all.some((p) => p.id === salesState.stageProfileId)) {
      return salesState.stageProfileId;
    }
    const runningSocial = all.find((p) => p.status === "running" && isSocialProfile(p));
    if (runningSocial) return runningSocial.id;
    const anyRunning = all.find((p) => p.status === "running");
    if (anyRunning) return anyRunning.id;
    const anySocial = all.find((p) => isSocialProfile(p));
    return (anySocial || all[0]).id;
  }

  function activeStageProfileId() {
    return salesState.activeLead ? (salesState.activeLead.profile_id || "") : pickDefaultStageProfile();
  }

  function findProfile(pid) {
    return (state.profiles || []).find((x) => x.id === pid) || null;
  }

  function autoSelectRadarProfileForChannel(channel) {
    const sel = $("radarProfileSelect");
    if (!sel) return;
    const ch = String(channel || "").toLowerCase();
    const keywords = {
      linkedin: ["linkedin", "领英"],
      x: ["x /", "twitter", " x ", "推特"],
      instagram: ["instagram", "ins", "ig"],
      tiktok: ["tiktok", "抖音"],
      youtube: ["youtube", "油管"],
    }[ch] || [ch];
    const match = orderedProfiles().find((p) => {
      const plat = String(p.social_platform || "").toLowerCase();
      const name = String(p.name || "").toLowerCase();
      return plat === ch || keywords.some((k) => k && name.includes(k));
    });
    if (match && Array.from(sel.options).some((o) => o.value === match.id)) sel.value = match.id;
  }

  let profileOptionsKey = "";
  function populateProfileSelects() {
    const ordered = orderedProfiles();
    const desired = activeStageProfileId();
    const key = JSON.stringify(ordered.map(p => [p.id, p.name, p.status, p.social_platform]));
    const changed = key !== profileOptionsKey;
    profileOptionsKey = key;
    if (!changed && $("scStageProfileSelect").value === desired) return false;
    const options = ordered.map((p) => {
      const tag = p.status === "running" ? " ●运行中" : "";
      return `<option value="${esc(p.id)}">#${profileSeq(p.id)} ${esc(p.name)}${tag}</option>`;
    }).join("");
    const targets = [
      ["salesProfileFilter", "全部窗口"],
      ["scStageProfileSelect", ""],
      ["scBindProfileSelect", "未绑定窗口"],
      ["radarProfileSelect", ""],
      ["oqProfileSelect", "未绑定窗口"],
      ["slProfileBind", "暂不绑定"],
      ["salesScraperProfileSelect", "保留原采集窗口"],
    ];
    for (const [id, emptyLbl] of targets) {
      const el = $(id);
      if (!el) continue;
      if (!changed && id !== "scStageProfileSelect") continue;
      const prev = el.value;
      const label = emptyLbl || (!options && "请先创建至少一个社媒指纹窗口");
      el.innerHTML = (label ? `<option value="">${esc(label)}</option>` : "") + options;
      if (id === "scStageProfileSelect") {
        if (!desired || !findProfile(desired)) {
          el.insertAdjacentHTML("afterbegin", '<option value="">未绑定窗口</option>');
          el.value = "";
        }
        salesState.stageProfileId = desired;
        if (desired && Array.from(el.options).some((o) => o.value === desired)) el.value = desired;
      } else if (prev && Array.from(el.options).some((o) => o.value === prev)) {
        el.value = prev;
      } else if (id === "radarProfileSelect") {
        autoSelectRadarProfileForChannel($("radarChannel")?.value || "linkedin");
      }
    }
    return changed;
  }

  function renderHeaderBadges(counts) {
    const s = salesState.summary || {};
    if ($("salesBadgeChat")) $("salesBadgeChat").textContent = String(s.total || 0);
    if ($("salesBadgeRadar")) $("salesBadgeRadar").textContent = String(s.radar_pending ?? salesState.radarCandidates.length);
    if ($("salesBadgeOutreach")) $("salesBadgeOutreach").textContent = String(s.pending_icebreak || 0);
    $("srCntAll").textContent = counts.total;
    $("srCntReply").textContent = counts.needs_reply;
    $("srCnt48h").textContent = counts.followup_48h;
    $("srCntIce").textContent = counts.pending_icebreak;
  }

  /* ---------------- 视图与布局切换（双栏/抽屉/分屏终端） ---------------- */
  function syncDrawerLayout() {
    const grid = $("salesPaneChat");
    const card = $("salesRightCard");
    const toggleBtn = $("scToggleDrawerBtn");
    const hasLead = Boolean(salesState.activeLead);
    const open = hasLead && salesState.drawerOpen;
    if (open && card.hidden) toggleList(false);
    if (card) card.hidden = !open;
    if (grid) grid.classList.toggle("has-drawer", open);
    if (toggleBtn) {
      toggleBtn.classList.toggle("active", open);
      toggleBtn.setAttribute("aria-expanded", String(open));
      toggleBtn.disabled = !hasLead;
      toggleBtn.title = hasLead ? "展开/收起右侧客户档案与跟进记录" : "选中客户或点击「抓取当前页建档」后可查看档案";
    }
    if ($("scDrawerCount")) {
      const cnt = (salesState.activeLead?.activities || []).length;
      $("scDrawerCount").textContent = hasLead && cnt ? `(${cnt})` : "";
    }
  }

  function switchDrawerTab(tab) {
    salesState.drawerTab = tab;
    if ($("scDrawerTimeline")) $("scDrawerTimeline").hidden = tab !== "timeline";
    if ($("scDrawerEdit")) $("scDrawerEdit").hidden = tab !== "edit";
    $("scDrawerTabs")?.querySelectorAll("[data-drawer-tab]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.drawerTab === tab));
      b.classList.toggle("active", b.dataset.drawerTab === tab);
    });
  }

  function syncTerminalLayout() {
    const dock = $("scModeTerminal");
    const liveStage = $("scLiveStage");
    const navRow = $("scLiveNavRow");
    const tabsBar = $("scLiveTabsBar");
    const compDock = $("scComposerDock");
    const toggleBtn = $("scToggleTermBtn");
    const expBtn = $("scTermExpandBtn");

    if (dock) {
      dock.hidden = !salesState.termOpen;
      dock.classList.toggle("expanded", salesState.termOpen && salesState.termExpanded);
    }
    const hideLive = salesState.termOpen && salesState.termExpanded;
    if (liveStage) liveStage.hidden = hideLive;
    if (navRow) navRow.hidden = hideLive;
    if (tabsBar && hideLive) tabsBar.hidden = true;
    if (compDock) compDock.hidden = hideLive;
    if (toggleBtn) toggleBtn.classList.toggle("active", salesState.termOpen);
    if (expBtn) expBtn.textContent = salesState.termExpanded ? "分屏模式" : "全屏终端";

    if (salesState.termOpen) {
      ensureTerminalWelcome();
      if (hideLive) _slTeardown();
      setTimeout(() => $("scTermInput")?.focus(), 40);
    }
    if (!hideLive && salesState.tab === "chat") {
      syncChatLiveView();
    }
  }

  function switchMainTab(tab, { freeWindow = false } = {}) {
    salesState.tab = tab;
    for (const b of $("salesMainTabs").querySelectorAll("[data-sales-tab]")) {
      b.setAttribute("aria-pressed", String(b.dataset.salesTab === tab));
    }
    const isChat = tab === "chat";
    const isRadar = tab === "radar";
    const isOutreach = tab === "outreach";
    if ($("salesPaneChat")) $("salesPaneChat").hidden = !isChat;
    if ($("salesPaneRadar")) $("salesPaneRadar").hidden = !isRadar;
    if ($("salesPaneOutreach")) $("salesPaneOutreach").hidden = !isOutreach;
    $("salesTabChatBtn")?.classList.toggle("active", isChat);
    $("salesTabRadarBtn")?.classList.toggle("active", isRadar);
    $("salesTabOutreachBtn")?.classList.toggle("active", isOutreach);
    _slTeardown();
    if (!isChat) syncFreeWindowButton();
    if (isRadar) loadRadar();
    else if (isOutreach) renderOutreachQueue();
    else {
      toggleList(false);
      if (freeWindow) return browseFreely();
      if (canReturnToIntake()) {
        salesState.freeWindow = false;
        return renderActiveChat(null);
      }
      renderChatList();
      syncDrawerLayout();
      syncView();
    }
  }

  /* ---------------- 实战工作台：实时指纹视口同步（窗口先行，0 客户立即可用） ---------------- */
  function syncChatLiveView() {
    const { overlay, overlayTitle, overlaySub, tabsBar } = _slotEls("chat");
    if ($("scBrowser").hidden || salesState.tab !== "chat" || state.page !== "sales-hub" || (salesState.termOpen && salesState.termExpanded)) {
      if (slLive.slot === "chat") _slTeardown();
      return;
    }
    const pid = activeStageProfileId();
    const prof = findProfile(pid);
    const lead = salesState.activeLead;
    const missing = !pid || !prof;
    const stopped = missing || prof.status !== "running";
    $("scLiveOverlayStartBtn").hidden = missing;
    $("scLiveOverlayInboxBtn").hidden = missing;
    $("scCreateProfileBtn").hidden = !missing;
    $("scCreateProfileBtn").textContent = lead && state.profiles?.length ? "绑定跟进指纹窗口" : "创建窗口";
    $("scLiveNavRow").hidden = stopped;
    $("scLiveLaunchBtn").hidden = !lead;
    $("scBrowserActions").hidden = missing && !state.profiles?.length;
    // A dashboard refresh can finish before open-chat supplies the exact browser tab.
    if (salesState.openingChat?.()) {
      overlay.hidden = false;
      overlayTitle.textContent = "连接投屏中…";
      overlaySub.textContent = prof?.name || "";
      return;
    }
    if (stopped) {
      if (slLive.slot === "chat") _slTeardown();
      tabsBar.hidden = true;
      overlay.hidden = false;
      overlayTitle.textContent = missing ? (lead ? "未绑定窗口" : "尚未创建任何社媒指纹窗口") : `#${profileSeq(pid)} ${prof.name}`;
      overlaySub.textContent = lead?.conversation_url || lead?.profile_url || "";
      _slSetStatus(missing ? "无窗口" : "未启动", false, "chat");
      return;
    }

    _slConnect(pid, "chat");
  }

  function inbox() {
    return salesInbox(salesState.allItems, {
      query: $("salesSearchInput").value, channel: $("salesChannelFilter").value,
      profile: $("salesProfileFilter").value, rhythm: salesState.rhythm,
    });
  }

  function initials(name) {
    return name.trim().split(/\s+/).slice(0, 2).map(w => Array.from(w)[0]).join("").toUpperCase();
  }

  function rhythmLabel(it) {
    if (it.needs_reply) return "待回复";
    if (it.followup_48h) return "待跟进";
    if (it.pending_icebreak) return "待破冰";
    if (it.stage === "won") return "已成交";
    if (it.stage === "lost") return "暂搁置";
    return "跟进中";
  }

  const chatRows = new Map();
  const chatTemplate = document.createElement("template");
  function syncChatSelection() {
    if (!salesState.items.length) return renderChatList();
    const selected = $("salesChatList").querySelector('[aria-pressed="true"]');
    const next = chatRows.get(salesState.activeLeadId)?.node;
    if (selected === next) return;
    selected?.setAttribute("aria-pressed", "false");
    next?.setAttribute("aria-pressed", "true");
  }

  function renderChatList() {
    const box = $("salesChatList");
    const items = salesState.items;
    const empty = !salesState.allItems.length;
    const profiles = empty ? orderedProfiles() : [];
    $("scFilters").hidden = empty;
    $("scListBtn").querySelector("span").textContent = empty ? "浏览器窗口" : "客户列表";
    $("scListCount").textContent = String(empty ? profiles.length : items.length);
    if (!items.length) {
      chatRows.clear();
      if (salesState.allItems.length) {
        box.innerHTML = `<div class="sales-empty"><span>没有匹配的客户</span>
          <button type="button" class="btn small" data-reset>清除筛选</button></div>`;
        return;
      }
      profiles.sort((a, b) => Number(b.status === "running") - Number(a.status === "running"));
      const activeProfile = activeStageProfileId();
      box.innerHTML = `<div class="sales-rail-head"><strong>浏览器窗口</strong>
        <button type="button" class="btn small" data-create-profile>创建窗口</button></div>` + profiles.map(p => `
        <button type="button" class="sales-entry" data-quick-win="${esc(p.id)}" aria-pressed="${p.id === activeProfile}">
          <svg class="i"><use href="#i-window"/></svg><span class="ellipsis" translate="no">#${profileSeq(p.id)} ${esc(p.name)}</span>
          <span class="muted">${p.status === "running" ? "运行中" : "启动窗口"}</span>
        </button>`).join("");
      return;
    }
    if (!chatRows.size) box.replaceChildren();
    const keep = new Set(items.map(it => it.id));
    for (const [id, row] of chatRows) {
      if (keep.has(id)) continue;
      row.node.remove();
      chatRows.delete(id);
    }
    let cursor = box.firstElementChild;
    for (const it of items) {
      const seq = profileSeq(it.profile_id);
      // Timestamps cover persisted fields. Window labels, conflicts and due status can change on their own.
      const key = JSON.stringify([it.updated_at, it.rhythm_bucket, rhythmLabel(it), seq, it.profile_name, it.conflict_count]);
      let row = chatRows.get(it.id);
      if (!row || row.key !== key) {
        chatTemplate.innerHTML = chatRowHtml(it);
        const node = chatTemplate.content.firstElementChild;
        if (row) {
          if (cursor === row.node) cursor = node;
          const focused = document.activeElement === row.node;
          row.node.replaceWith(node);
          if (focused) node.focus({ preventScroll: true });
        }
        row = { key, node };
        chatRows.set(it.id, row);
      }
      if (row.node !== cursor) box.insertBefore(row.node, cursor);
      cursor = row.node.nextElementSibling;
    }
    syncChatSelection();
  }

  function chatRowHtml(it) {
    const when = it.last_inbound_at && it.needs_reply ? it.last_inbound_at : it.last_contacted_at || it.created_at;
    const subtitle = [CHANNEL_LABELS[it.channel] || it.channel, it.company || it.social_handle].filter(Boolean).join(" · ");
    return `<button type="button" data-chat-select="${esc(it.id)}" class="sales-entry" aria-pressed="false">
      <span class="sales-avatar" aria-hidden="true" translate="no">${esc(initials(it.name))}</span>
      <span class="sales-entry-body">
        <span class="sales-line"><strong class="ellipsis" translate="no">${esc(it.name)}</strong>
          <span class="sales-status" data-state="${esc(it.rhythm_bucket)}">${rhythmLabel(it)}</span></span>
        <span class="ellipsis muted" translate="no">${esc(subtitle)}</span>
        <span class="ellipsis" translate="no">${esc(it.last_message_snippet || it.notes || it.email || it.profile_name || "")}</span>
        <span class="sales-line muted"><span class="sales-tier">${esc(it.intent_tier)}</span>
          ${it.profile_id ? `<span class="ellipsis" translate="no">#${profileSeq(it.profile_id)} ${esc(it.profile_name)}</span>` : "<span>未绑定窗口</span>"}
          ${it.conflict_count ? '<span class="sales-alert">撞号</span>' : ""}
          <time>${esc(fmtShortTime(when))}</time></span>
      </span>
    </button>`;
  }

  let recordKey = "";
  function renderRecordPanel(lead, { preserveInputs = false } = {}) {
    if (!preserveInputs) {
      if ($("recName")) $("recName").value = lead.name || "";
      if ($("recCompany")) $("recCompany").value = lead.company || "";
      if ($("recRole")) $("recRole").value = lead.role_title || "";
      if ($("recEmail")) $("recEmail").value = lead.email || "";
      if ($("recWhatsapp")) $("recWhatsapp").value = lead.whatsapp || lead.phone || "";
      if ($("recEstValue")) $("recEstValue").value = lead.estimated_value ? String(lead.estimated_value) : "";
      if ($("recConvUrl")) $("recConvUrl").value = lead.conversation_url || lead.profile_url || "";
      if ($("recFollowers")) $("recFollowers").value = lead.followers_count ? String(lead.followers_count) : "";
      if ($("recNotes")) $("recNotes").value = lead.notes || "";
    }
    const listBox = $("scRecordList");
    if (!listBox) return;
    const acts = lead.activities || [];
    const key = JSON.stringify([lead.id, lead.name, acts, !acts.length && (lead.notes || lead.last_message_snippet)]);
    if (key === recordKey) return;
    recordKey = key;
    if (!acts.length) {
      listBox.innerHTML = `<div class="sales-empty"><svg class="i"><use href="#i-history"/></svg>
        <span>暂无跟进记录</span><div translate="no">${esc(lead.notes || lead.last_message_snippet || "")}</div></div>`;
      return;
    }
    listBox.innerHTML = acts.map(a => {
      const internal = a.direction === "internal" || a.kind === "note";
      const author = internal ? "" : a.direction === "inbound" ? lead.name : "我方";
      const icon = internal ? "edit" : a.direction === "inbound" ? "down" : "up";
      return `<article class="sales-event" data-direction="${internal ? "internal" : esc(a.direction)}">
        <span><svg class="i"><use href="#i-${icon}"/></svg></span>
        <div><div class="sales-line">
          <strong ${a.direction === "inbound" ? 'translate="no"' : ""}>${esc(author)}</strong>
          <span class="muted">${esc(KIND_LABELS[a.kind] || a.kind)}</span>
          <time class="muted">${esc(fmtShortTime(a.created_at))}</time>
        </div><p translate="no" dir="auto">${esc(a.content)}</p></div>
      </article>`;
    }).join("");
  }

  /* ---------------- 窗口终端 ---------------- */
  function appendTermLine(text, color = "#e2e8f0") {
    const log = $("scTermLog");
    if (!log) return;
    const div = document.createElement("div");
    div.style.color = color;
    div.style.marginBottom = "5px";
    div.textContent = text;
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
  }

  function ensureTerminalWelcome() {
    const log = $("scTermLog");
    if (!log) return;
    const pid = activeStageProfileId();
    const prof = findProfile(pid);
    const lead = salesState.activeLead;
    const tag = `${lead?.id || "free"}:${pid || "none"}`;
    if ($("scTermPrompt")) {
      $("scTermPrompt").textContent = pid ? `#${profileSeq(pid) || "win"}>` : "moltskin>";
    }
    if (log.dataset.boundTag !== tag) {
      log.dataset.boundTag = tag;
      log.replaceChildren();
      const winLabel = prof ? `#${profileSeq(pid)} ${prof.name}` : "未选择指纹窗口";
      appendTermLine(`Moltskin 窗口终端 · 窗口：${winLabel}${lead ? ` | 客户：${lead.name}` : " | 自由浏览模式"}`, "#38bdf8");
      appendTermLine("常用命令：inbox（直达私信箱）· snap · click @1 · fill @2 文本 · capture（抓当前页建档）· grab --save · help", "#94a3b8");
    }
  }

  async function runTerminalCommand(cmdText) {
    const current = chatDrafts.ticket();
    const cmd = (cmdText || "").trim();
    if (!cmd) return;
    salesState.termHistory.unshift(cmd);
    if (salesState.termHistory.length > 40) salesState.termHistory.pop();
    salesState.termHistIdx = -1;

    const pid = activeStageProfileId();
    const promptText = $("scTermPrompt")?.textContent || "moltskin>";
    appendTermLine(`${promptText} ${cmd}`, "#4ade80");
    try {
      const res = await api("/sales-ops/terminal/exec", {
        method: "POST",
        body: JSON.stringify({
          command: cmd,
          target_id: slLive.slot === "chat" && slLive.profileId === pid ? slLive.target : "",
          lead_id: salesState.activeLeadId || "",
          profile_id: pid || "",
        }),
      });
      if (!current()) return;
      appendTermLine(res.output || "OK", "#e2e8f0");
      if (res.created_lead_id) {
        await loadSalesHub();
        if (current()) await selectChatLead(res.created_lead_id);
      } else if (res.refresh_lead && salesState.activeLeadId) {
        const fresh = await api(`/sales-ops/leads/${salesState.activeLeadId}`);
        if (current()) renderActiveChat(fresh, { preserveRecordInputs: true });
      }
      if (res.refresh_radar || res.refresh_live) {
        if (typeof refresh === "function") await refresh({ silent: true });
        if (!current()) return;
        if (res.refresh_live && pid) {
          populateProfileSelects();
          if (!salesState.termExpanded) await _slConnect(pid, "chat");
        }
        if (res.refresh_radar) loadSalesHub();
      }
    } catch (err) {
      if (current()) appendTermLine(`错误：${err.message}`, "#f87171");
    }
  }

  function renderActiveChat(lead, { preserveRecordInputs = false, openDrawer = null } = {}) {
    const sameLead = lead && lead.id === salesState.activeLeadId;
    salesState.activeLeadId = lead?.id || "";
    salesState.activeLead = lead;
    if (!sameLead) {
      salesState.view = lead ? "history" : "browser";
      salesState.drawerOpen = false;
      switchDrawerTab("timeline");
      salesState.termOpen = salesState.termExpanded = false;
      $("scModeTerminal").hidden = true;
      $("scLiveStage").hidden = false;
      $("scToggleTermBtn").classList.remove("active");
      $("scTermExpandBtn").textContent = "全屏终端";
      $("scRecordList").scrollTop = 0;
    }
    if (openDrawer !== null) salesState.drawerOpen = Boolean(openDrawer);
    $("scLeadContextBar").hidden = !lead;
    $("scConflictCard").hidden = true;
    populateProfileSelects();
    bindChatDraft(lead);
    if (!lead) {
      syncDrawerLayout();
      syncView();
      syncChatSelection();
      return;
    }
    salesState.freeWindow = false;
    $("scAvatar").textContent = initials(lead.name);
    $("scCompany").textContent = [lead.company, lead.role_title, lead.email || lead.social_handle].filter(Boolean).join(" · ");
    $("scBinding").textContent = lead.profile_name ? `#${profileSeq(lead.profile_id)} ${lead.profile_name}` : "";
    $("scOpenChatBtn").querySelector("span").textContent = findProfile(lead.profile_id) ? "打开会话" : (state.profiles?.length ? "绑定跟进指纹窗口" : "创建窗口");
    $("scRhythmText").textContent = rhythmLabel(lead);
    $("scRhythmText").dataset.state = lead.rhythm_bucket;
    $("scCustomerName").textContent = lead.name;
    const reminder = lead.next_followup_at || "";
    $("scDueShortcut").querySelector("time").textContent = fmtShortTime(reminder);
    if (!sameLead || !preserveRecordInputs || $("scDueInput").dataset.saved !== reminder) {
      const date = new Date(reminder);
      $("scDueInput").value = Number.isNaN(+date) ? "" :
        new Date(+date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
      $("scDueInput").dataset.saved = reminder;
    }
    $("scTierTag").textContent = `${lead.intent_tier} 级`;
    $("scTierTag").setAttribute("style", `margin:0;font-size:10.5px;${TIER_STYLES[lead.intent_tier] || TIER_STYLES.B}`);
    $("scChannelTag").textContent = CHANNEL_LABELS[lead.channel] || lead.channel;

    // Unified right dossier drawer
    const cCard = $("scConflictCard");
    if (lead.conflicts && lead.conflicts.length) {
      cCard.hidden = false;
      const hitStr = lead.conflicts.map((c) => `「${c.name}」(${c.profile_name || "未绑窗"})`).join("、");
      cCard.textContent = `跨窗口防撞号预警：该客户已在 ${hitStr} 存在记录，请避免多号重复触达。`;
    } else {
      cCard.hidden = true;
    }
    const sigs = [...(lead.signal_reasons || []), ...(lead.tags || [])].filter((v, i, arr) => v && arr.indexOf(v) === i);
    $("scSignalsBox").innerHTML = sigs.length
      ? sigs.map((s) => `<span class="tag" style="margin:0;font-size:10px">${esc(s)}</span>`).join("")
      : `<span class="muted" style="font-size:11px">暂无标签</span>`;
    $("scValueLine").textContent = [fmtFollowers(lead.followers_count), lead.estimated_value > 0 ? `预估 ${fmtMoney(lead.estimated_value)}` : ""].filter(Boolean).join(" · ");
    $("scOriginContext").textContent = lead.notes || lead.last_message_snippet || "暂无原帖摘录";
    $("scStageSelect").value = lead.stage || "new";
    $("scBindProfileSelect").value = lead.profile_id || "";
    $("scTierSelect").value = lead.intent_tier || "A";
    const contacts = [
      lead.social_handle,
      lead.email,
      lead.whatsapp ? `WA: ${lead.whatsapp}` : "",
      lead.conversation_url || lead.profile_url,
    ].filter(Boolean);
    $("scContactBox").textContent = contacts.join("\n") || "暂无公开联系方式";

    renderRecordPanel(lead, { preserveInputs: preserveRecordInputs && sameLead });
    syncDrawerLayout();
    if (salesState.termOpen) ensureTerminalWelcome();
    syncView();
    syncChatSelection();
  }

  async function selectChatLead(leadId, { openDrawer = false } = {}) {
    if (!leadId) return;
    const selection = ++salesState.selection;
    salesState.freeWindow = false;
    salesState.pending = leadId;
    $("salesDesk").inert = true;
    try {
      const lead = await api(`/sales-ops/leads/${leadId}`);
      if (selection === salesState.selection) {
        renderActiveChat(lead, { openDrawer });
        $("scRecordList").scrollTop = 0;
      }
    } catch (err) {
      if (selection === salesState.selection) toast(err.message, true);
    } finally {
      if (selection === salesState.selection) {
        salesState.pending = "";
        $("salesDesk").inert = false;
      }
    }
  }

  async function requestAiThreeOptions(leadId, scenario, lang, targetBoxId, targetTextareaId, providerHintId) {
    const drafts = targetBoxId === "oqOptionChips" ? outreachDrafts : chatDrafts;
    const current = drafts.ticket("suggestions");
    const input = $(targetTextareaId);
    const before = input.value;
    try {
      const res = await api(`/sales-ops/leads/${leadId}/reply-options`, {
        method: "POST",
        body: JSON.stringify({
          scenario,
          language: lang,
          offer_context: targetBoxId === "oqOptionChips" ? ($("oqOfferHint")?.value || "").trim() : "",
        }),
      });
      if (!current() || drafts.draft?.leadId !== leadId) return;
      const opts = res.options || [];
      if (targetBoxId === "oqOptionChips") salesState.outreachOptions = opts;
      else salesState.aiOptions = opts;
      if (providerHintId && $(providerHintId)) {
        $(providerHintId).textContent = res.used_llm ? `AI · ${res.provider}` : res.provider;
      }
      const box = $(targetBoxId);
      if (box) {
        box.hidden = !opts.length;
        box.innerHTML = opts.map((o, idx) => `
          <button type="button" data-pick-opt-box="${esc(targetBoxId)}" data-pick-opt-idx="${idx}" style="text-align:left;padding:6px 8px;border-radius:7px;border:1px solid var(--border);background:var(--panel-2);cursor:pointer;display:flex;flex-direction:column;gap:2px">
            <strong style="font-size:10.5px;color:var(--accent)">${esc(o.style)}</strong>
            <span style="font-size:11px;color:var(--text-2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;line-height:1.35">${esc(o.text)}</span>
          </button>
        `).join("");
      }
      if (opts[0] && input.value === before && !before.trim()) {
        $(targetTextareaId).value = opts[0].text;
      }
    } catch (err) { toast(err.message, true); }
  }

  /* ==================== TAB 2：社媒找客雷达 ==================== */
  function setRadarMode(mode) {
    salesState.radarMode = mode;
    const isKw = mode === "keyword_comments";
    if ($("radarFieldKeywords")) $("radarFieldKeywords").hidden = !isKw;
    if ($("radarFieldUrl")) $("radarFieldUrl").hidden = !isKw;
    if ($("radarFieldRole")) $("radarFieldRole").hidden = isKw;
    if ($("radarFieldIndustry")) $("radarFieldIndustry").hidden = isKw;
    $("radarModeSeg")?.querySelectorAll("button[data-radar-mode]").forEach((b) => {
      b.classList.toggle("active", b.dataset.radarMode === mode);
    });
  }

  async function loadRadar() {
    const revision = ++salesState.radarRevision;
    const box = $("radarCandidateList");
    box.inert = true;
    box.setAttribute("aria-busy", "true");
    $("radarAcceptBatchBtn").disabled = true;
    try {
      const data = await api("/sales-ops/overview?view=radar");
      if (revision !== salesState.radarRevision) return;
      salesState.radarPresets = data.radar_presets || [];
      salesState.radarCandidates = data.radar_candidates || [];
      salesState.summary.radar_pending = data.summary.radar_pending;
      $("salesBadgeRadar").textContent = String(data.summary.radar_pending);
      if (salesState.tab === "radar") renderRadarPane();
    } catch (err) {
      if (revision !== salesState.radarRevision) return;
      box.replaceChildren();
      $("radarCountHint").textContent = "—";
      toast(err.message, true);
    } finally {
      if (revision === salesState.radarRevision) {
        box.inert = false;
        box.removeAttribute("aria-busy");
      }
    }
  }

  function renderRadarPane() {
    populateProfileSelects();
    const presetsBar = $("radarPresetsBar");
    if (presetsBar && salesState.radarPresets.length) {
      presetsBar.innerHTML = salesState.radarPresets.map((p) => `
        <button type="button" class="btn small" data-radar-preset="${esc(p.id)}" style="height:26px;font-size:11.5px" title="${esc(p.desc)}">${esc(p.label)}</button>
      `).join("");
    }
    const list = salesState.radarCandidates || [];
    $("radarAcceptBatchBtn").disabled = !list.some(it => ["S", "A"].includes(it.intent_tier));
    const total = salesState.summary.radar_pending ?? list.length;
    $("radarCountHint").textContent = total > list.length ? `${list.length} / ${total}` : String(total);
    const box = $("radarCandidateList");
    if (!box) return;
    if (!list.length) {
      box.innerHTML = `<div class="sales-empty" style="grid-column:1/-1"><svg class="i"><use href="#i-search"/></svg><span>候选流暂无待审核客户</span></div>`;
      return;
    }
    box.innerHTML = list.map((c) => {
      const tierStyle = TIER_STYLES[c.intent_tier] || TIER_STYLES.B;
      const reasons = (c.signal_reasons || []).map((r) => `<span class="tag" style="margin:0;font-size:10.5px;background:#f0fdf4;color:#166534;border-color:#bbf7d0">${esc(r)}</span>`).join("");
      const conflictHtml = c.conflict_count > 0
        ? `<span class="tag" style="margin:0;font-size:10.5px;background:#fef2f2;color:#b91c1c;border-color:#fca5a5">线索池已存在 (${c.conflict_count})</span>`
        : "";
      return `
        <div class="card" style="padding:13px 14px;display:flex;flex-direction:column;gap:8px">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <strong style="font-size:14px">${esc(c.name)}</strong>
            <span class="tag" style="margin:0;font-size:10.5px;${tierStyle}">${esc(c.intent_tier)} 级</span>
            <span class="tag" style="margin:0;font-size:10.5px">${esc(CHANNEL_LABELS[c.channel] || c.channel)}</span>
            ${conflictHtml}
          </div>
          <div class="muted ellipsis" style="font-size:11.5px">${esc([c.role_title, c.company, c.social_handle, c.email, fmtFollowers(c.followers_count)].filter(Boolean).join(" · ") || c.profile_url)}</div>
          <div style="display:flex;flex-wrap:wrap;gap:4px">${reasons}</div>
          <div style="padding:8px 10px;border-radius:8px;background:var(--panel-2);border:1px solid var(--border);font-size:11.5px;line-height:1.5;color:var(--text-2);max-height:76px;overflow:hidden">${esc(c.post_context || "发现于社媒搜索页")}</div>
          ${c.suggested_opener ? `<div style="font-size:11.5px;color:var(--muted);line-height:1.45"><strong style="color:var(--text)">AI 建议破冰：</strong>${esc(c.suggested_opener)}</div>` : ""}
          <div style="display:flex;gap:6px;margin-top:auto;padding-top:4px">
            <button type="button" class="btn small primary" data-radar-accept="${esc(c.id)}" data-radar-mode-go="outreach">加入破冰队列</button>
            <button type="button" class="btn small" data-radar-accept="${esc(c.id)}" data-radar-mode-go="chat">客户跟进</button>
            <button type="button" class="btn small" data-radar-skip="${esc(c.id)}" style="margin-left:auto">跳过</button>
          </div>
        </div>
      `;
    }).join("");
  }

  /* ==================== TAB 3：AI 半自动破冰队列（含右侧内嵌实时窗口） ==================== */
  function getOutreachList() {
    return salesState.allItems.filter((it) => it.pending_icebreak);
  }

  function syncOutreachLiveView(cur) {
    const { overlay, overlayTitle, overlaySub, urlInput } = _slotEls("outreach");
    if (!cur || salesState.tab !== "outreach" || state.page !== "sales-hub") {
      if (slLive.slot === "outreach") _slTeardown();
      return;
    }
    const pid = $("oqProfileSelect").value;
    const prof = findProfile(pid);
    if (urlInput && document.activeElement !== urlInput) {
      urlInput.value = cur.conversation_url || cur.profile_url || "";
    }
    if (!pid || !prof) {
      if (slLive.slot === "outreach") _slTeardown();
      if (overlay) overlay.hidden = false;
      if (overlayTitle) overlayTitle.textContent = "请先在左侧选择发送破冰的指纹窗口";
      if (overlaySub) overlaySub.textContent = "选好对应社媒指纹窗口后，点「1. 加载到右侧实时窗」即可直接在这里查看 TA 主页并键入私信。";
      _slSetStatus("未选窗", false, "outreach");
      return;
    }
    if (prof.status !== "running") {
      if (slLive.slot === "outreach") _slTeardown();
      if (overlay) overlay.hidden = false;
      if (overlayTitle) overlayTitle.textContent = `窗口「#${profileSeq(pid)} ${prof.name}」尚未启动`;
      if (overlaySub) overlaySub.textContent = `点击下方按钮或「1. 加载到右侧实时窗」，将启动该窗口并直达 ${cur.name} 的主页/私信框。`;
      _slSetStatus("未启动", false, "outreach");
      return;
    }
    _slConnect(pid, "outreach");
  }

  function renderOutreachQueue() {
    populateProfileSelects();
    const queue = getOutreachList();
    $("oqPrevBtn").disabled = queue.length < 2;
    $("oqNextBtn").disabled = queue.length < 2;
    if ($("outreachEmpty")) $("outreachEmpty").hidden = queue.length > 0;
    if ($("outreachActive")) $("outreachActive").hidden = queue.length === 0;
    if (!queue.length) {
      bindOutreachDraft(null);
      if (slLive.slot === "outreach") _slTeardown();
      return;
    }
    if (salesState.outreachIndex >= queue.length) salesState.outreachIndex = 0;
    if (salesState.outreachIndex < 0) salesState.outreachIndex = queue.length - 1;
    const cur = queue[salesState.outreachIndex];

    $("oqProgressText").textContent = `待破冰第 ${salesState.outreachIndex + 1} / ${queue.length} 位`;
    $("oqName").textContent = cur.name;
    $("oqTierBadge").textContent = `${cur.intent_tier} 级`;
    $("oqTierBadge").setAttribute("style", `margin:0;${TIER_STYLES[cur.intent_tier] || TIER_STYLES.B}`);
    $("oqChannelBadge").textContent = CHANNEL_LABELS[cur.channel] || cur.channel;
    $("oqRoleCompany").textContent = [cur.role_title, cur.company, cur.social_handle, fmtFollowers(cur.followers_count), fmtMoney(cur.estimated_value)].filter(Boolean).join(" · ") || "高净值目标客户";

    const cWarn = $("oqConflictWarn");
    if (cur.conflicts && cur.conflicts.length) {
      cWarn.hidden = false;
      cWarn.textContent = `跨窗口撞号提示：已有 ${cur.conflicts.length} 条同客记录，建议确认后再发。`;
    } else {
      cWarn.hidden = true;
    }
    const sigs = [...(cur.signal_reasons || []), ...(cur.tags || [])].filter((v, i, arr) => v && arr.indexOf(v) === i);
    $("oqSignals").innerHTML = sigs.length
      ? sigs.map((s) => `<span class="tag" style="margin:0;font-size:10.5px">${esc(s)}</span>`).join("")
      : `<span class="muted" style="font-size:11px">高意向线索</span>`;
    $("oqContext").textContent = cur.notes || cur.last_message_snippet || "暂无原帖背景";
    if (outreachDrafts.draft?.leadId !== cur.id) $("oqProfileSelect").value = cur.profile_id || "";
    bindOutreachDraft(cur);
    syncOutreachLiveView(cur);
  }

  function bindOutreachDraft(cur) {
    const box = $("oqMessageBox");
    const previous = outreachDrafts.draft;
    if (previous) {
      previous.text = box.value;
      previous.offer = $("oqOfferHint").value;
    }
    if (!outreachDrafts.bind(cur?.id, cur ? $("oqProfileSelect").value : "")) return;
    if (slLive.slot === "outreach") _slTeardown();
    const draft = outreachDrafts.draft;
    resetSuggestions(true);
    if (!draft.initialized) {
      draft.initialized = true;
      // A public comment may quote the legacy opener marker. Never turn it into a draft.
      draft.text = cur?.source_type === "comment" ? "" :
        (cur?.notes || "").match(/【AI 建议破冰】(.+)/)?.[1]?.trim() || "";
    }
    box.value = draft.text;
    $("oqOfferHint").value = draft.offer;
  }

  function filterInbox({ reset = false } = {}) {
    if (reset) {
      salesState.rhythm = "";
      for (const id of ["salesSearchInput", "salesChannelFilter", "salesProfileFilter"]) $(id).value = "";
    }
    for (const b of $("salesRhythmPills").querySelectorAll("[data-rhythm]")) {
      b.setAttribute("aria-pressed", String(b.dataset.rhythm === salesState.rhythm));
    }
    const result = inbox();
    salesState.items = result.items;
    renderHeaderBadges(result.counts);
    renderChatList();
  }

  function applyFilters() {
    filterInbox();
    if (salesState.items.some(it => it.id === (salesState.pending || salesState.activeLeadId))) return;
    if (salesState.items.length) return selectChatLead(salesState.items[0].id);
    salesState.selection++;
    salesState.freeWindow = false;
    salesState.pending = "";
    $("salesDesk").inert = false;
    renderActiveChat(null);
  }

  async function loadSalesHub({ refreshRadar = true } = {}) {
    const revision = ++salesState.overview;
    const selection = salesState.selection;
    const radarRevision = salesState.radarRevision;
    try {
      const data = await api("/sales-ops/overview?view=inbox");
      if (revision !== salesState.overview) return;
      const queued = getOutreachList()[salesState.outreachIndex]?.id;
      salesState.allItems = data.items || [];
      if (radarRevision !== salesState.radarRevision && salesState.summary.radar_pending != null) {
        data.summary.radar_pending = salesState.summary.radar_pending;
      }
      salesState.summary = data.summary;
      const profilesChanged = populateProfileSelects();
      filterInbox();
      if (refreshRadar && salesState.tab === "radar" && radarRevision === salesState.radarRevision) await loadRadar();
      if (revision !== salesState.overview) return;
      if (salesState.tab === "outreach") {
        const index = getOutreachList().findIndex(it => it.id === queued);
        if (index >= 0) salesState.outreachIndex = index;
        renderOutreachQueue();
      }
      if (selection !== salesState.selection || salesState.pending) return;
      const id = salesState.activeLeadId;
      const item = id && salesState.items.find(it => it.id === id);
      if (item) {
        const active = salesState.activeLead;
        // Every saved activity updates the parent. Conflicts and follow-up flags can change independently.
        if (item.updated_at && item.updated_at === active?.updated_at && Array.isArray(active.activities)) {
          const { activities, ...previous } = active;
          if (profilesChanged || JSON.stringify(previous) !== JSON.stringify(item)) {
            renderActiveChat({ ...item, activities }, { preserveRecordInputs: true });
          } else if (salesState.view === "browser" && salesState.tab === "chat") {
            syncChatLiveView();
          }
          return;
        }
        const fresh = await api(`/sales-ops/leads/${id}`);
        if (revision === salesState.overview && selection === salesState.selection && id === salesState.activeLeadId) {
          renderActiveChat(fresh, { preserveRecordInputs: true });
        }
      } else if (salesState.items.length && !salesState.freeWindow) {
        await selectChatLead(salesState.items[0].id);
      } else if (id || !chatDrafts.draft) {
        renderActiveChat(null);
      } else if (salesState.tab === "chat") {
        bindChatDraft(null);
        syncView();
      }
    } catch (err) { if (revision === salesState.overview) toast(err.message, true); }
  }

  window.loadSalesHub = loadSalesHub;
  window.openCommentCustomer = (leadId) => {
    filterInbox({ reset: true });
    go("sales-hub");
    switchMainTab("chat");
    selectChatLead(leadId, { openDrawer: true });
  };
  // Lead Discovery hands its fresh leads straight to the first-contact queue.
  window.openOutreachForLeads = async (leadIds = []) => {
    go("sales-hub");
    try { await loadSalesHub({ refreshRadar: false }); } catch (_) {}
    switchMainTab("outreach");
    const queue = getOutreachList();
    const idx = queue.findIndex((it) => leadIds.includes(it.id));
    if (idx >= 0) {
      salesState.outreachIndex = idx;
      renderOutreachQueue();
    }
  };
  for (const id of ["salesGoDiscoveryBtn", "outreachGoDiscoveryBtn"]) {
    $(id)?.addEventListener("click", () => go("sales-comments"));
  }
  window.addEventListener("hashchange", () => {
    if (location.hash !== "#/sales-hub") _slTeardown();
  });

  /* ==================== 事件绑定：双视口 Canvas 实时交互 ==================== */
  function bindLiveCanvasEvents(canvasEl) {
    if (!canvasEl) return;
    canvasEl.addEventListener("contextmenu", (e) => e.preventDefault());
    canvasEl.addEventListener("mousedown", (e) => {
      e.preventDefault();
      if (!slLive.ready || _slotEls().canvas !== canvasEl) return;
      slLive.clicked = true;
      canvasEl.focus({ preventScroll: true });
      const { x, y } = _slCoords(e, canvasEl);
      const btn = e.button === 2 ? "right" : e.button === 1 ? "middle" : "left";
      const mods = _slMods(e);
      _slPostInput([
        { kind: "mouse", type: "mouseMoved", x, y, button: "none", buttons: 0, modifiers: mods },
        { kind: "mouse", type: "mousePressed", x, y, button: btn, buttons: e.buttons || 1, clickCount: e.detail || 1, modifiers: mods },
      ]);
    });
    canvasEl.addEventListener("mouseup", (e) => {
      const { x, y } = _slCoords(e, canvasEl);
      const btn = e.button === 2 ? "right" : e.button === 1 ? "middle" : "left";
      _slPostInput([{ kind: "mouse", type: "mouseReleased", x, y, button: btn, buttons: e.buttons || 0, clickCount: e.detail || 1, modifiers: _slMods(e) }]);
    });
    canvasEl.addEventListener("mousemove", (e) => {
      if (!slLive.profileId) return;
      const { x, y } = _slCoords(e, canvasEl);
      slLive.pendingMove = { kind: "mouse", type: "mouseMoved", x, y, button: e.buttons & 1 ? "left" : "none", buttons: e.buttons || 0, modifiers: _slMods(e) };
      if (!slLive.moveRaf) {
        slLive.moveRaf = requestAnimationFrame(() => {
          slLive.moveRaf = 0;
          const mv = slLive.pendingMove;
          slLive.pendingMove = null;
          if (mv) _slPostInput([mv]);
        });
      }
    });
    canvasEl.addEventListener("wheel", (e) => {
      e.preventDefault();
      const { x, y } = _slCoords(e, canvasEl);
      if (!slLive.wheelAcc) slLive.wheelAcc = { x, y, deltaX: 0, deltaY: 0, modifiers: _slMods(e) };
      slLive.wheelAcc.x = x;
      slLive.wheelAcc.y = y;
      slLive.wheelAcc.deltaX += e.deltaX;
      slLive.wheelAcc.deltaY += e.deltaY;
      if (!slLive.wheelRaf) {
        slLive.wheelRaf = requestAnimationFrame(() => {
          slLive.wheelRaf = 0;
          const w = slLive.wheelAcc;
          slLive.wheelAcc = null;
          if (w) _slPostInput([{ kind: "wheel", ...w }]);
        });
      }
    }, { passive: false });
    canvasEl.addEventListener("keydown", (e) => {
      if (slLive.composing || e.isComposing || e.keyCode === 229) return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "v") {
        const generation = slLive.generation;
        navigator.clipboard?.readText?.().then((txt) => {
          if (generation === slLive.generation && txt) _slPostInput([{ kind: "insertText", text: txt }]);
        }).catch(() => {});
        return;
      }
      e.preventDefault();
      if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        _slPostInput([{ kind: "insertText", text: e.key }]);
      } else {
        const vk = e.keyCode || e.which || 0;
        const mods = _slMods(e);
        _slPostInput([
          { kind: "key", type: "rawKeyDown", key: e.key, code: e.code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers: mods },
          { kind: "key", type: "keyUp", key: e.key, code: e.code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers: mods },
        ]);
      }
    });
  }
  bindLiveCanvasEvents($("scLiveCanvas"));
  bindLiveCanvasEvents($("oqLiveCanvas"));

  const slIme = $("scLiveIme");
  if (slIme) {
    slIme.addEventListener("compositionstart", () => { slLive.composing = true; });
    slIme.addEventListener("compositionend", (e) => {
      slLive.composing = false;
      const txt = e.data || slIme.value;
      slIme.value = "";
      if (txt) _slPostInput([{ kind: "insertText", text: txt }]);
    });
  }

  /* ---------------- 窗口先行启动 / 私信箱直达 / 一键抓页建档 ---------------- */
  async function launchAndConnectStageWindow({ goInbox = false } = {}) {
    const pid = activeStageProfileId();
    let targetId = "";
    if (!pid) return toast("请先创建并选择一个社媒指纹窗口", true);
    salesState.stageProfileId = pid;
    if (salesState.openingChat?.()) return;
    const current = chatDrafts.ticket("launch");
    salesState.openingChat = current;
    if (slLive.slot === "chat") _slTeardown();
    if ($("scBrowser").hidden) showView("browser");
    else syncChatLiveView();
    for (const id of launchButtons) $(id).disabled = true;
    try {
      if (goInbox) {
        const res = await api("/sales-ops/terminal/exec", {
          method: "POST",
          body: JSON.stringify({ command: "inbox", profile_id: pid, lead_id: salesState.activeLeadId || "" }),
        });
        toast(res.output || "已打开私信箱");
      } else if (salesState.activeLeadId && salesState.activeLead?.profile_id === pid) {
        const res = await api(`/sales-ops/leads/${salesState.activeLeadId}/open-chat`, { method: "POST", body: JSON.stringify({ profile_id: pid }) });
        if (res.navigation?.warning) throw new Error(res.navigation.warning);
        targetId = res.navigation?.target_id || "";
        toast(`已连接指纹窗口「${res.profile_name}」`);
      } else {
        const prof = findProfile(pid);
        if (!prof || prof.status !== "running") {
          await api(`/profiles/${encodeURIComponent(pid)}/launch`, { method: "POST", body: JSON.stringify({ background: true }) });
        }
        toast(`指纹窗口「${prof?.name || pid}」已就绪`);
      }
      if (typeof refresh === "function") await refresh({ silent: true });
      if (!current()) return;
      populateProfileSelects();
      renderChatList();
      if (salesState.termOpen) ensureTerminalWelcome();
      await _slConnect(pid, "chat", targetId);
    } catch (err) {
      if (current()) {
        $("scLiveOverlayTitle").textContent = "已断开";
        $("scLiveOverlaySub").textContent = err.message;
        toast(err.message, true);
      }
    } finally {
      if (salesState.openingChat === current) {
        salesState.openingChat = null;
        for (const id of launchButtons) $(id).disabled = false;
      }
    }
  }

  async function captureCurrentPageToLead() {
    const pid = activeStageProfileId();
    if (!pid) return toast("请先选择并启动一个社媒指纹窗口", true);
    const current = chatDrafts.ticket("capture");
    const btn = $("scCapturePageBtn");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/sales-ops/scan-window", {
        method: "POST",
        body: JSON.stringify({ profile_id: pid, auto_save: true }),
      });
      const lead = res.lead;
      if (res.duplicate && lead) {
        toast(`客户「${lead.name}」已在档案中，已为你定位并展开档案`);
      } else if (lead) {
        toast(`已从当前页建档「${lead.name}」（${lead.intent_tier} 级）并绑定本窗口`);
      }
      await loadSalesHub();
      if (current() && lead?.id) {
        filterInbox({ reset: true });
        await selectChatLead(lead.id);
      }
    } catch (err) { toast(err.message, true); }
    finally { if (btn) btn.disabled = false; }
  }

  $("scStageProfileSelect").addEventListener("change", e => browseFreely(e.target.value));
  $("scFreeWindow").addEventListener("click", () => {
    switchMainTab("chat", { freeWindow: !canReturnToIntake() });
  });
  function toggleList(open) {
    $("salesPaneChat").classList.toggle("list-open", open);
    $("scListBtn").setAttribute("aria-expanded", String(open));
  }
  $("scListBtn").addEventListener("click", () => toggleList($("scListBtn").getAttribute("aria-expanded") !== "true"));
  $("scClearLeadBtn").addEventListener("click", () => browseFreely());
  $("scHistoryBtn").addEventListener("click", () => showView("history"));
  $("scBrowserBtn").addEventListener("click", () => showView("browser"));
  function bindOrCreate() {
    if (salesState.activeLead && state.profiles?.length) {
      salesState.drawerOpen = true;
      switchDrawerTab("timeline");
      syncDrawerLayout();
      $("scBindProfileSelect").focus();
    } else {
      go("windows");
      $("windowEmptyCreate").click();
    }
  }
  $("scCreateProfileBtn").addEventListener("click", bindOrCreate);
  $("scOpenChatBtn").addEventListener("click", () => {
    if (!findProfile(activeStageProfileId())) return bindOrCreate();
    launchAndConnectStageWindow();
  });

  $("scCapturePageBtn")?.addEventListener("click", captureCurrentPageToLead);
  $("scLiveLaunchBtn")?.addEventListener("click", () => launchAndConnectStageWindow({ goInbox: false }));
  $("scLiveOverlayStartBtn")?.addEventListener("click", () => launchAndConnectStageWindow({ goInbox: false }));
  $("scLiveInboxBtn")?.addEventListener("click", () => launchAndConnectStageWindow({ goInbox: true }));
  $("scLiveOverlayInboxBtn")?.addEventListener("click", () => launchAndConnectStageWindow({ goInbox: true }));
  $("scToggleTermBtn")?.addEventListener("click", () => {
    salesState.termOpen = !salesState.termOpen;
    if (!salesState.termOpen) salesState.termExpanded = false;
    syncTerminalLayout();
  });
  $("scTermExpandBtn")?.addEventListener("click", () => {
    salesState.termExpanded = !salesState.termExpanded;
    syncTerminalLayout();
  });
  $("scTermCloseBtn")?.addEventListener("click", () => {
    salesState.termOpen = false;
    salesState.termExpanded = false;
    syncTerminalLayout();
  });
  $("scToggleDrawerBtn")?.addEventListener("click", () => {
    if (!salesState.activeLead) return;
    salesState.drawerOpen = !salesState.drawerOpen;
    syncDrawerLayout();
    if ($("scDrawerBackdrop").getClientRects().length) $("scCloseDrawerBtn").focus({ preventScroll: true });
  });
  function closeCustomerDrawer() {
    salesState.drawerOpen = false;
    syncDrawerLayout();
    $("scToggleDrawerBtn").focus({ preventScroll: true });
  }
  $("scCloseDrawerBtn").addEventListener("click", closeCustomerDrawer);
  $("scDrawerBackdrop").addEventListener("click", closeCustomerDrawer);
  $("salesPaneChat").addEventListener("keydown", e => {
    if (e.key !== "Escape" || e.isComposing || !$("scDrawerBackdrop").getClientRects().length) return;
    e.preventDefault();
    closeCustomerDrawer();
  });
  $("scDrawerTabs")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-drawer-tab]");
    if (btn) switchDrawerTab(btn.dataset.drawerTab);
  });

  $("scLiveBackBtn")?.addEventListener("click", () => _slControl("back"));
  $("scLiveFwdBtn")?.addEventListener("click", () => _slControl("forward"));
  $("scLiveReloadBtn")?.addEventListener("click", () => _slControl("reload"));
  $("scLiveUrlInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      const u = ($("scLiveUrlInput").value || "").trim();
      if (u) _slControl("navigate", { url: u });
    }
  });
  $("scLiveTabsBar")?.addEventListener("click", (e) => {
    const tabBtn = e.target.closest("[data-sl-tab]");
    if (tabBtn) { _slControl("switch_tab", { target_id: tabBtn.dataset.slTab }); return; }
    if (e.target.closest("[data-sl-newtab]")) _slControl("new_tab", { url: "https://www.google.com" });
  });
  $("scOpenWindowBtn")?.addEventListener("click", async () => {
    const pid = activeStageProfileId();
    if (!pid) return toast("请先选择一个指纹窗口", true);
    try {
      const res = await api("/sales-ops/terminal/exec", {
        method: "POST",
        body: JSON.stringify({ command: "focus", profile_id: pid }),
      });
      toast(res.output || "已置顶外部指纹窗口");
    } catch (err) { toast(err.message, true); }
  });

  /* ==================== 主导航、筛选、AI 话术与档案保存 ==================== */
  $("salesMainTabs")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sales-tab]");
    if (btn) switchMainTab(btn.dataset.salesTab);
  });
  $("outreachGoRadarBtn")?.addEventListener("click", () => switchMainTab("radar"));
  $("outreachGoStageBtn")?.addEventListener("click", () => switchMainTab("chat"));
  $("salesRefreshBtn")?.addEventListener("click", loadSalesHub);

  // Close <details id="salesIoMenu"> cleanly when clicking outside
  document.addEventListener("click", (e) => {
    const menu = $("salesIoMenu");
    if (menu && menu.open && !menu.contains(e.target)) menu.open = false;
  });

  $("salesRhythmPills")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-rhythm]");
    if (!btn) return;
    salesState.rhythm = btn.dataset.rhythm || "";
    applyFilters();
  });
  function resetInboxFilters() {
    toggleList(false);
    filterInbox({ reset: true });
    applyFilters();
  }
  $("scResetFilters").addEventListener("click", resetInboxFilters);
  $("salesSearchInput").addEventListener("input", applyFilters);
  $("salesChannelFilter").addEventListener("change", applyFilters);
  $("salesProfileFilter").addEventListener("change", applyFilters);
  $("salesChatList").addEventListener("click", e => {
    const leadBtn = e.target.closest("[data-chat-select]");
    if (leadBtn) {
      toggleList(false);
      return selectChatLead(leadBtn.dataset.chatSelect);
    }
    const winBtn = e.target.closest("[data-quick-win]");
    if (winBtn) {
      toggleList(false);
      browseFreely(winBtn.dataset.quickWin);
      return launchAndConnectStageWindow();
    }
    if (e.target.closest("[data-reset]")) resetInboxFilters();
    if (e.target.closest("[data-create-profile]")) bindOrCreate();
  });

  $("scGenOptionsBtn")?.addEventListener("click", () => {
    if (!salesState.activeLeadId) return toast("请先选中一位客户或点右上角「抓取当前页建档」", true);
    requestAiThreeOptions(salesState.activeLeadId, $("scAiScenario").value, $("scAiLang").value, "scAiOptionsBox", "scComposer", "scAiProviderHint");
  });
  $("scTranslateBtn")?.addEventListener("click", async () => {
    const txt = ($("scComposer")?.value || "").trim();
    if (!txt) return toast("请先输入要翻译的内容", true);
    try {
      const current = chatDrafts.ticket("translation");
      const before = $("scComposer").value;
      const res = await api("/sales-ops/translate", {
        method: "POST",
        body: JSON.stringify({ text: txt, target_language: $("scAiLang").value }),
      });
      if (!current() || before !== $("scComposer").value) return;
      $("scComposer").value = res.translated || txt;
      $("scAiProviderHint").textContent = res.used_llm ? `已翻译 · ${res.provider}` : res.provider;
      if (!res.used_llm) toast(res.provider, true);
    } catch (err) { toast(err.message, true); }
  });
  function insertInView(slot, pid, text) {
    if (!text.trim()) return toast("输入框为空", true);
    if (!pid || !slLive.ready || !slLive.clicked || slLive.slot !== slot || pid !== slLive.profileId ||
        slLive.ws?.readyState !== WebSocket.OPEN || _slotEls(slot).overlay.hidden === false) {
      return toast("请先启动上方实时窗口并点选聊天输入框", true);
    }
    _slPostInput([{ kind: "insertText", text }]);
    _slotEls(slot).canvas.focus({ preventScroll: true });
    toast("已直接键入到上方实时窗口当前焦点（请核对后按回车发送）");
  }
  $("scInsertLiveBtn").addEventListener("click", () => {
    insertInView("chat", activeStageProfileId(), $("scComposer").value);
  });

  $("scCopyBtn")?.addEventListener("click", async () => {
    const txt = ($("scComposer")?.value || "").trim();
    if (!txt) return toast("输入框为空", true);
    try { await navigator.clipboard.writeText(txt); toast("已复制"); } catch (_) { toast("复制失败", true); }
  });
  $("scLogSentQuickBtn")?.addEventListener("click", async () => {
    if (!salesState.activeLeadId) return toast("请先选中或建档一位客户", true);
    const txt = ($("scComposer")?.value || "").trim();
    if (!txt) return toast("请先输入要记入档案的话术", true);
    $("scLogSentQuickBtn").disabled = true;
    try {
      const current = chatDrafts.ticket();
      const updated = await api(`/sales-ops/leads/${salesState.activeLeadId}/activities`, {
        method: "POST",
        body: JSON.stringify({ kind: salesState.activeLead.channel === "email" ? "email" : "dm", direction: "outbound", content: txt }),
      });
      if (!current()) return loadSalesHub();
      if ($("scComposer").value.trim() === txt) $("scComposer").value = "";
      renderActiveChat(updated, { preserveRecordInputs: true });
      toast("已记入客户跟进档案，48h 未回将自动提醒");
      loadSalesHub();
    } catch (err) { toast(err.message, true); }
    finally { $("scLogSentQuickBtn").disabled = false; }
  });

  // 终端输入
  $("scTermRunBtn")?.addEventListener("click", () => {
    const inp = $("scTermInput");
    const cmd = (inp?.value || "").trim();
    if (!cmd) return;
    inp.value = "";
    runTerminalCommand(cmd);
  });
  $("scTermInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      const cmd = ($("scTermInput").value || "").trim();
      if (!cmd) return;
      $("scTermInput").value = "";
      runTerminalCommand(cmd);
    } else if (e.key === "ArrowUp") {
      if (salesState.termHistory.length) {
        e.preventDefault();
        salesState.termHistIdx = Math.min(salesState.termHistory.length - 1, salesState.termHistIdx + 1);
        $("scTermInput").value = salesState.termHistory[salesState.termHistIdx];
      }
    } else if (e.key === "ArrowDown") {
      if (salesState.termHistIdx > 0) {
        e.preventDefault();
        salesState.termHistIdx -= 1;
        $("scTermInput").value = salesState.termHistory[salesState.termHistIdx];
      } else {
        salesState.termHistIdx = -1;
        $("scTermInput").value = "";
      }
    }
  });
  $("scTermClearBtn")?.addEventListener("click", () => {
    if ($("scTermLog")) $("scTermLog").replaceChildren();
  });

  // Save just the field that changed, leaving concurrent edits intact.
  async function saveCustomerField(field, value) {
    const id = salesState.activeLeadId;
    if (!id) return;
    const current = chatDrafts.ticket("save");
    try {
      const updated = await api(`/sales-ops/leads/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ [field]: value }),
      });
      if (current()) {
        renderActiveChat(updated, { preserveRecordInputs: true });
        toast("客户状态已同步保存");
      }
      await loadSalesHub();
    } catch (err) {
      if (current()) renderActiveChat(salesState.activeLead, { preserveRecordInputs: true });
      toast(err.message, true);
    }
  }
  for (const [id, field] of [["scStageSelect", "stage"], ["scTierSelect", "intent_tier"], ["scBindProfileSelect", "profile_id"]]) {
    $(id).addEventListener("change", e => saveCustomerField(field, e.target.value));
  }
  $("scDueShortcut").addEventListener("click", () => {
    salesState.drawerOpen = true;
    switchDrawerTab("timeline");
    syncDrawerLayout();
    $("scDueInput").focus();
  });
  $("scSaveDue").addEventListener("click", () => {
    const input = $("scDueInput");
    if (input.reportValidity()) saveCustomerField("next_followup_at", input.value ? new Date(input.value).toISOString() : "");
  });

  // 编辑资料统一保存
  $("scRecSaveProfileBtn")?.addEventListener("click", async () => {
    if (!salesState.activeLeadId) return;
    try {
      const current = chatDrafts.ticket("save");
      const updated = await api(`/sales-ops/leads/${salesState.activeLeadId}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: $("recName").value.trim(),
          company: $("recCompany").value.trim(),
          role_title: $("recRole").value.trim(),
          email: $("recEmail").value.trim(),
          whatsapp: $("recWhatsapp").value.trim(),
          estimated_value: Number($("recEstValue").value || 0),
          conversation_url: $("recConvUrl").value.trim(),
          profile_url: $("recConvUrl").value.trim(),
          followers_count: Number($("recFollowers").value || 0),
          notes: $("recNotes").value.trim(),
        }),
      });
      if (!current()) return loadSalesHub();
      renderActiveChat(updated);
      toast("客户完整档案已保存");
      loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });

  async function submitRecordLog() {
    if (!salesState.activeLeadId) return;
    const content = ($("recLogInput")?.value || "").trim();
    if (!content) return toast("请输入要记录的跟进内容", true);
    if ($("recLogAddBtn").disabled) return;
    $("recLogAddBtn").disabled = true;
    try {
      const current = chatDrafts.ticket();
      const updated = await api(`/sales-ops/leads/${salesState.activeLeadId}/activities`, {
        method: "POST",
        body: JSON.stringify({ kind: $("recLogKind").value, direction: $("recLogKind").value === "note" ? "internal" : $("recLogDir").value, content }),
      });
      if (!current()) return loadSalesHub();
      if ($("recLogInput").value.trim() === content) $("recLogInput").value = "";
      renderActiveChat(updated, { preserveRecordInputs: true });
      toast("已写入客户跟进记录");
      loadSalesHub();
    } catch (err) { toast(err.message, true); }
    finally { $("recLogAddBtn").disabled = false; }
  }
  $("recLogAddBtn")?.addEventListener("click", submitRecordLog);
  $("recLogInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      submitRecordLog();
    }
  });
  let windowPreview = null;
  let previewRevision = 0;
  function updatePreviewButton() {
    $("scSyncWindowBtn").disabled = !(salesState.activeLead?.profile_id && slLive.slot === "chat" &&
      slLive.ready && slLive.target && slLive.profileId === salesState.activeLead.profile_id);
  }
  function discardWindowPreview() {
    ++previewRevision;
    windowPreview = null;
    closeModal("salesPreviewMask");
    $("scPreviewText").value = "";
    $("scPreviewCustomer").textContent = "";
    $("scPreviewUrl").textContent = "";
  }
  function updatePreviewLength() {
    const length = Array.from($("scPreviewText").value.trim()).length;
    $("scPreviewCount").textContent = length + " / 3000";
    $("scPreviewSave").disabled = !length || length > 3000;
  }
  $("scPreviewText").addEventListener("input", updatePreviewLength);
  $("salesPreviewMask").addEventListener("close", () => {
    if (!$("salesPreviewMask").open) discardWindowPreview();
  });
  $("scSyncWindowBtn").addEventListener("click", async () => {
    const { target, profileId, generation, url } = slLive;
    const lead = salesState.activeLead;
    if (!lead || !slLive.ready || !target || slLive.slot !== "chat" || profileId !== lead.profile_id) return;
    const revision = ++previewRevision;
    const current = chatDrafts.ticket("preview");
    const valid = () => current() && previewRevision === revision && slLive.generation === generation &&
      slLive.ready && slLive.target === target && slLive.url === url && salesState.activeLeadId === lead.id &&
      salesState.activeLead?.conversation_url === lead.conversation_url;
    $("scSyncWindowBtn").disabled = true;
    try {
      const result = await api("/sales-ops/leads/" + lead.id + "/sync-messages", {
        method: "POST", body: JSON.stringify({ profile_id: profileId, target_id: target }),
      });
      if (!valid()) return;
      if (result.target_id !== target || result.profile_id !== profileId || result.lead?.id !== lead.id ||
          !result.preview || !url || result.url !== url) return toast("请核对当前会话标签页", true);
      windowPreview = { valid, id: lead.id, profileId, target, url, thread: lead.conversation_url };
      $("scPreviewCustomer").textContent = [lead.name, result.profile_name].join(" · ");
      $("scPreviewUrl").textContent = result.url;
      $("scPreviewText").value = result.preview;
      updatePreviewLength();
      openModal("salesPreviewMask", $("scPreviewText"));
    } catch (err) { if (valid()) toast(err.message, true); }
    finally { updatePreviewButton(); }
  });
  $("scPreviewForm").addEventListener("submit", async e => {
    e.preventDefault();
    const preview = windowPreview;
    if (!preview?.valid()) {
      discardWindowPreview();
      return toast("请核对当前会话标签页", true);
    }
    if ($("scPreviewSave").disabled) return;
    const content = $("scPreviewText").value.trim();
    if (!content || Array.from(content).length > 3000) return;
    $("scPreviewSave").disabled = true;
    try {
      const updated = await api("/sales-ops/leads/" + preview.id + "/activities", {
        method: "POST", body: JSON.stringify({
          kind: "note", direction: "internal", content, profile_id: preview.profileId,
          window_source: { target_id: preview.target, url: preview.url, conversation_url: preview.thread },
        }),
      });
      if (preview.valid()) {
        discardWindowPreview();
        renderActiveChat(updated, { preserveRecordInputs: true });
        showView("history");
      }
      await loadSalesHub();
    } catch (err) {
      if (preview.valid()) { updatePreviewLength(); toast(err.message, true); }
    }
  });
  $("scDeleteLeadBtn")?.addEventListener("click", async () => {
    if (!salesState.activeLeadId) return;
    const id = salesState.activeLeadId;
    const ok = await askConfirm({
      title: "删除客户档案",
      text: `确定删除「${salesState.activeLead?.name || ""}」及其跟进记录吗？`,
      okText: "删除",
      danger: true,
    });
    if (!ok) return;
    try {
      await api(`/sales-ops/leads/${id}`, { method: "DELETE" });
      chatDrafts.forget(id);
      outreachDrafts.forget(id);
      if (salesState.activeLeadId === id) renderActiveChat(null);
      toast("已删除");
      loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });

  // 委托点击（终端快捷命令 / AI 3 版选项 / 找客雷达预设与操作）
  $("page-sales-hub")?.addEventListener("click", (e) => {
    const termBtn = e.target.closest("[data-term-cmd]");
    if (termBtn) { runTerminalCommand(termBtn.dataset.termCmd); return; }

    const optBtn = e.target.closest("[data-pick-opt-box]");
    if (optBtn) {
      const boxId = optBtn.dataset.pickOptBox;
      const idx = Number(optBtn.dataset.pickOptIdx);
      const list = boxId === "oqOptionChips" ? salesState.outreachOptions : salesState.aiOptions;
      const chosen = list[idx];
      if (chosen) {
        const target = boxId === "oqOptionChips" ? $("oqMessageBox") : $("scComposer");
        if (target) { target.value = chosen.text; target.focus(); }
      }
      return;
    }

    const presetBtn = e.target.closest("[data-radar-preset]");
    if (presetBtn) {
      const p = salesState.radarPresets.find((x) => x.id === presetBtn.dataset.radarPreset);
      if (p) {
        setRadarMode(p.mode || "keyword_comments");
        $("radarChannel").value = p.channel || "linkedin";
        autoSelectRadarProfileForChannel(p.channel || "linkedin");
        if ($("radarKeywords")) $("radarKeywords").value = p.keywords || "";
        if ($("radarRole")) $("radarRole").value = p.role || "";
        if ($("radarIndustry")) $("radarIndustry").value = p.industry || "";
        if ($("radarTargetUrl")) $("radarTargetUrl").value = "";
        toast(`已填入打法：${p.label}`);
      }
      return;
    }

    const accBtn = e.target.closest("[data-radar-accept]");
    if (accBtn) {
      const cid = accBtn.dataset.radarAccept;
      const goMode = accBtn.dataset.radarModeGo;
      accBtn.disabled = true;
      api(`/sales-ops/radar/candidates/${cid}/accept`, {
        method: "POST",
        body: JSON.stringify({ profile_id: $("radarProfileSelect")?.value || "", stage: "to_contact" }),
      }).then((lead) => {
        toast(`已将「${lead.name}」加入${goMode === "chat" ? "客户跟进" : "首次联系"}`);
        loadSalesHub({ refreshRadar: false }).then(() => {
          if (goMode === "chat") {
            toggleList(false);
            switchMainTab("chat");
            filterInbox({ reset: true });
            selectChatLead(lead.id);
          } else {
            salesState.outreachIndex = Math.max(0, getOutreachList().findIndex(it => it.id === lead.id));
            switchMainTab("outreach");
          }
        });
      }).catch((err) => { accBtn.disabled = false; toast(err.message, true); });
      return;
    }

    const skipBtn = e.target.closest("[data-radar-skip]");
    if (skipBtn) {
      const cid = skipBtn.dataset.radarSkip;
      skipBtn.disabled = true;
      api(`/sales-ops/radar/candidates/${cid}/skip`, { method: "POST", body: JSON.stringify({}) })
        .then(loadRadar)
        .catch((err) => { skipBtn.disabled = false; toast(err.message, true); });
    }
  });

  // Tab 2 雷达操作
  $("radarChannel")?.addEventListener("change", (e) => autoSelectRadarProfileForChannel(e.target.value));
  $("radarModeSeg")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-radar-mode]");
    if (btn) setRadarMode(btn.dataset.radarMode);
  });
  $("radarRunBtn")?.addEventListener("click", async () => {
    const pid = $("radarProfileSelect")?.value || "";
    if (!pid) return toast("请先选择一个社媒指纹窗口", true);
    const btn = $("radarRunBtn");
    btn.disabled = true;
    try {
      const res = await api("/sales-ops/radar/run", {
        method: "POST",
        body: JSON.stringify({
          profile_id: pid,
          channel: $("radarChannel").value,
          mode: salesState.radarMode,
          keywords: ($("radarKeywords")?.value || "").trim(),
          role: ($("radarRole")?.value || "").trim(),
          industry: ($("radarIndustry")?.value || "").trim(),
          target_url: ($("radarTargetUrl")?.value || "").trim(),
          scan_current_page: Boolean($("radarCurrentPageOnly")?.checked),
          min_followers: Number($("radarMinFollowers")?.value || 0),
          only_high_value: Boolean($("radarOnlyHighValue")?.checked),
        }),
      });
      await loadRadar();
      toast(`雷达扫描完成：发现 ${res.found} 位候选，新增 ${res.saved} 位待审核`);
    } catch (err) { toast(err.message, true); }
    finally { btn.disabled = false; }
  });
  $("radarAcceptBatchBtn")?.addEventListener("click", async () => {
    try {
      const res = await api("/sales-ops/radar/candidates/accept-batch", {
        method: "POST",
        body: JSON.stringify({ tiers: ["S", "A"], profile_id: $("radarProfileSelect")?.value || "" }),
      });
      toast(`已批量加入 ${res.accepted} 位 S/A 级客户到破冰队列${res.skipped_conflict ? `（跳过撞号 ${res.skipped_conflict} 位）` : ""}`);
      await loadSalesHub({ refreshRadar: !res.accepted });
      if (res.accepted > 0) switchMainTab("outreach");
    } catch (err) { toast(err.message, true); }
  });

  // Tab 3 破冰队列 + 内嵌实时窗口控制
  async function loadOutreachLeadIntoLiveWindow() {
    const cur = getOutreachList()[salesState.outreachIndex];
    if (!cur) return;
    const pid = $("oqProfileSelect").value;
    if (!pid) return toast("请先在左侧选择发送破冰的指纹窗口", true);
    const current = outreachDrafts.ticket("launch");
    const btn = $("oqStep1OpenBtn");
    if (btn) btn.disabled = true;
    try {
      const res = await api(`/sales-ops/leads/${cur.id}/open-chat`, {
        method: "POST",
        body: JSON.stringify({ profile_id: pid }),
      });
      if (res.navigation?.warning) throw new Error(res.navigation.warning);
      toast(`已加载到右侧实时窗口「${res.profile_name}」`);
      if (typeof refresh === "function") await refresh({ silent: true });
      if (current()) await _slConnect(res.profile_id || pid, "outreach", res.navigation?.target_id);
    } catch (err) { toast(err.message, true); }
    finally { if (btn) btn.disabled = false; }
  }

  $("oqPrevBtn")?.addEventListener("click", () => { salesState.outreachIndex -= 1; renderOutreachQueue(); });
  $("oqNextBtn")?.addEventListener("click", () => { salesState.outreachIndex += 1; renderOutreachQueue(); });
  $("oqProfileSelect")?.addEventListener("change", () => {
    const cur = getOutreachList()[salesState.outreachIndex];
    bindOutreachDraft(cur);
    if (cur) syncOutreachLiveView(cur);
  });
  $("oqRegenBtn")?.addEventListener("click", () => {
    const cur = getOutreachList()[salesState.outreachIndex];
    if (!cur) return;
    requestAiThreeOptions(cur.id, "icebreaker", $("oqLangSelect").value, "oqOptionChips", "oqMessageBox", "");
  });
  $("oqStep1OpenBtn")?.addEventListener("click", loadOutreachLeadIntoLiveWindow);
  $("oqOverlayStartBtn")?.addEventListener("click", loadOutreachLeadIntoLiveWindow);
  $("oqLiveReloadBtn")?.addEventListener("click", () => _slControl("reload"));
  $("oqLiveUrlInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      const u = ($("oqLiveUrlInput").value || "").trim();
      if (u) _slControl("navigate", { url: u });
    }
  });
  $("oqOpenExternalBtn")?.addEventListener("click", async () => {
    const cur = getOutreachList()[salesState.outreachIndex];
    const pid = $("oqProfileSelect")?.value || cur?.profile_id || "";
    if (!pid) return toast("请先选择指纹窗口", true);
    try {
      const res = await api("/sales-ops/terminal/exec", { method: "POST", body: JSON.stringify({ command: "focus", profile_id: pid }) });
      toast(res.output || "已置顶外部指纹窗口");
    } catch (err) { toast(err.message, true); }
  });
  $("oqStep2FillBtn")?.addEventListener("click", async () => {
    const cur = getOutreachList()[salesState.outreachIndex];
    if (!cur) return;
    insertInView("outreach", $("oqProfileSelect").value, $("oqMessageBox").value);
  });
  $("oqStep3DoneBtn")?.addEventListener("click", async () => {
    const cur = getOutreachList()[salesState.outreachIndex];
    if (!cur) return;
    const msg = ($("oqMessageBox")?.value || "").trim();
    if (!msg) return toast("请先生成或填写破冰私信", true);
    $("oqStep3DoneBtn").disabled = true;
    try {
      await api(`/sales-ops/leads/${cur.id}/complete-icebreak`, {
        method: "POST",
        body: JSON.stringify({ message: msg, profile_id: $("oqProfileSelect").value || cur.profile_id, fill_window: false }),
      });
      toast(`已标记「${cur.name}」完成破冰，48h 未回将自动提醒`);
      outreachDrafts.forget(cur.id);
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
    finally { $("oqStep3DoneBtn").disabled = false; }
  });

  // 弹窗与导入导出（点击菜单项自动收起下拉）
  function closeIoMenu() {
    if ($("salesIoMenu")) $("salesIoMenu").open = false;
  }
  let parseRevision = 0;
  function openCreateModal() {
    parseRevision++;
    populateProfileSelects();
    $("salesCreateForm")?.reset();
    $("slSnippet").required = false;
    $("slProfileBind").value = salesState.activeLead || salesState.freeWindow ? activeStageProfileId() : "";
    if ($("salesSmartConflictWarn")) { $("salesSmartConflictWarn").hidden = true; $("salesSmartConflictWarn").textContent = ""; }
    openModal("salesCreateMask", $("salesSmartText"));
  }
  $("salesNewLeadBtn").addEventListener("click", openCreateModal);
  $("scStart").addEventListener("click", e => {
    const item = e.target.closest("[data-import-source]");
    if (item) $(item.dataset.importSource).click();
  });
  $("scParsePaste").addEventListener("click", () => {
    const text = $("scPaste").value.trim();
    if (!text) return $("scPaste").focus();
    openCreateModal();
    $("salesSmartText").value = text;
    $("slInbound").checked = $("scPasteInquiry").checked;
    $("slSnippet").required = $("slInbound").checked;
    $("slSnippet").value = text.slice(0, 1000);
    $("salesSmartParseBtn").click();
  });
  $("salesSmartParseBtn")?.addEventListener("click", async () => {
    const text = ($("salesSmartText")?.value || "").trim();
    if (!text) return toast("请先粘贴客户主页简介或询盘内容", true);
    const request = ++parseRevision;
    try {
      const d = await api("/sales-ops/parse-text", { method: "POST", body: JSON.stringify({ text }) });
      if (request !== parseRevision || !$("salesCreateMask").open || $("salesSmartText").value.trim() !== text) return;
      if (d.name) $("slName").value = d.name;
      if (d.company) $("slCompany").value = d.company;
      if (d.role_title) $("slRole").value = d.role_title;
      if (d.channel) $("slChannel").value = d.channel;
      if (d.email) $("slEmail").value = d.email;
      if (d.conversation_url || d.profile_url) $("slConvUrl").value = d.conversation_url || d.profile_url;
      if (d.intent_tier) $("slTier").value = d.intent_tier;
      if (d.estimated_value) $("slEstValue").value = String(d.estimated_value);
      if (!$("slSnippet").value) $("slSnippet").value = ($("slInbound").checked ? text : d.last_message_snippet || text).slice(0, 1000);
      const warn = $("salesSmartConflictWarn");
      if (d.conflicts?.length && warn) {
        warn.hidden = false;
        warn.textContent = `防撞号预警：该客户已存在于线索池（${d.conflicts.map((c) => `${c.name} / ${c.profile_name || "未绑窗"}`).join("；")}）`;
      } else if (warn) warn.hidden = true;
      toast(`已自动识别并评为 ${d.intent_tier} 级`);
    } catch (err) { toast(err.message, true); }
  });
  $("recLogKind").addEventListener("change", () => {
    $("recLogDir").disabled = $("recLogKind").value === "note";
  });
  $("scAiLang").addEventListener("change", () => {
    chatDrafts.ticket("translation");
    chatDrafts.ticket("suggestions");
    resetSuggestions(false);
  });
  $("scAiScenario").addEventListener("change", () => {
    chatDrafts.ticket("suggestions");
    resetSuggestions(false);
  });
  $("oqLangSelect").addEventListener("change", () => {
    outreachDrafts.ticket("suggestions");
    resetSuggestions(true);
  });
  $("slInbound").addEventListener("change", () => { $("slSnippet").required = $("slInbound").checked; });
  $("salesCreateForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const lead = await api("/sales-ops/leads", {
        method: "POST",
        body: JSON.stringify({
          name: $("slName").value.trim(),
          channel: $("slChannel").value,
          company: $("slCompany").value.trim(),
          role_title: $("slRole").value.trim(),
          email: $("slEmail").value.trim(),
          profile_id: $("slProfileBind").value,
          intent_tier: $("slTier").value,
          stage: $("slInbound").checked ? "chatting" : "to_contact",
          estimated_value: Number($("slEstValue").value || 0),
          conversation_url: $("slConvUrl").value.trim(),
          profile_url: $("slConvUrl").value.trim(),
          last_message_snippet: $("slSnippet").value.trim(),
        }),
      });
      closeModal("salesCreateMask");
      $("scPaste").value = "";
      toggleList(false);
      filterInbox({ reset: true });
      switchMainTab("chat");
      salesState.selection++;
      salesState.pending = "";
      $("salesDesk").inert = false;
      renderActiveChat(lead);
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });
  $("salesImportScraperBtn")?.addEventListener("click", async (event) => {
    closeIoMenu();
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const { scraper_jobs: jobs } = await api("/sales-ops/overview?view=import");
      if (state.page !== "sales-hub") return;
      populateProfileSelects();
      $("salesScraperJobSelect").innerHTML = jobs.length
        ? jobs.map((j) => `<option value="${esc(j.id)}">${esc(j.name)}（${j.record_count} 条记录）</option>`).join("")
        : `<option value="">暂无已执行的数据采集任务</option>`;
      openModal("salesScraperMask");
    } catch (err) { toast(err.message, true); }
    finally { button.disabled = false; }
  });
  $("salesScraperConfirmBtn")?.addEventListener("click", async () => {
    const jobId = $("salesScraperJobSelect")?.value || "";
    if (!jobId) return toast("请选择采集任务", true);
    try {
      const res = await api("/sales-ops/import-scraper", {
        method: "POST",
        body: JSON.stringify({
          job_id: jobId,
          profile_id: $("salesScraperProfileSelect").value,
          min_followers: Number($("salesScraperMinFollowers").value || 0),
          default_tier: $("salesScraperDefaultTier").value,
          only_with_contact: Boolean($("salesScraperOnlyContact").checked),
        }),
      });
      closeModal("salesScraperMask");
      toast(`已导入 ${res.created} 位客户，追加 ${res.appended || 0} 条原评，跳过重复 ${res.skipped_duplicate} 条`);
      loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });
  $("salesExportCsvBtn")?.addEventListener("click", async () => {
    closeIoMenu();
    try {
      const res = await fetch("/api/v1/sales-ops/export-csv", { headers: { Authorization: "Bearer " + TOKEN } });
      if (!res.ok) throw new Error(`导出失败 (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `moltskin-sales-leads-${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      toast("已导出 CSV");
    } catch (err) { toast(err.message, true); }
  });
  $("salesImportCsvBtn")?.addEventListener("click", () => {
    closeIoMenu();
    const inp = $("salesCsvFileInput");
    if (inp) { inp.value = ""; inp.click(); }
  });
  $("salesCsvFileInput")?.addEventListener("change", async (e) => {
    const file = e.target?.files?.[0];
    if (!file) return;
    e.target.value = "";
    const fd = new FormData();
    fd.append("file", file);
    try {
      const resp = await fetch("/api/v1/sales-ops/import-csv", {
        method: "POST",
        headers: { Authorization: "Bearer " + TOKEN },
        body: fd,
      });
      let body = null;
      try { body = await resp.json(); } catch (_) {}
      if (!resp.ok || (body && body.error)) throw new Error(body?.error?.message || `导入失败 (${resp.status})`);
      const res = body?.data || {};
      $("scCsvTotal").textContent = res.total ?? "—";
      $("scCsvAdded").textContent = res.created || 0;
      $("scCsvDup").textContent = res.skipped_duplicate || 0;
      $("scCsvEmpty").textContent = res.skipped_empty || 0;
      $("scCsvErrors").textContent = (res.invalid || 0) +
        (res.invalid_lines?.length ? " (#" + res.invalid_lines.join(", #") + ")" : "");
      $("scCsvRemaining").textContent = res.remaining || 0;
      $("scCsvSimilar").textContent = res.similar_phone || 0;
      openModal("salesCsvReport");
      loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });
})();
