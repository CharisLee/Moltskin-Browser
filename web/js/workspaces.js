/* ============================================================================
 * 工作台模式切换器 · 智能内存池（时间片换出） · 社媒运营工作台（月历 / 数据检测 / 询盘雷达）
 * ============================================================================ */
(function initWorkspaceModesAndSocialOps() {
  const WS_MODES = {
    base: { label: "基础环境", sub: "指纹窗口、住宅代理池与加密保险箱", defaultPage: "windows" },
    social: { label: "社媒运营", sub: "账号窗口、定时发帖日历与自动养号", defaultPage: "social-accounts", special: true },
    ai_web: { label: "AI 网页", sub: "Claude / ChatGPT / Gemini 防封防降智稳定环境", defaultPage: "ai-web-hub", special: true, beta: true },
    ecommerce: { label: "跨境电商", sub: "一店一固定代理 IP、测试宽带/机房 IP 与老店 Cookie 免登录导入", defaultPage: "ecommerce-hub", special: true, beta: true },
    scraper: { label: "数据采集", sub: "多小号轮流抓取达人邮箱、客户联系方式与商品评价，抓完自动休眠省内存", defaultPage: "scraper-hub", special: true, beta: true },
  };
  const SPECIAL_MODES = ["social", "ai_web", "ecommerce", "scraper"];
  const EXT_PAGE_TO_MODE = new Map();
  for (const ext of window.MOLTSKIN_EXTENSIONS || []) {
    for (const wm of ext.workspace_modes || []) {
      if (!wm?.key || WS_MODES[wm.key]) continue;
      WS_MODES[wm.key] = {
        label: wm.label || wm.key,
        sub: wm.sub || "",
        defaultPage: wm.defaultPage || "windows",
        special: wm.special !== false,
        beta: Boolean(wm.beta),
      };
      if (wm.special !== false && !SPECIAL_MODES.includes(wm.key)) SPECIAL_MODES.push(wm.key);
      for (const pg of wm.pages || []) EXT_PAGE_TO_MODE.set(pg, wm.key);
    }
  }

  let defaultSpecialMode = localStorage.getItem("moltskin.ws_default_special") || "social";
  if (!SPECIAL_MODES.includes(defaultSpecialMode)) defaultSpecialMode = "social";

  let currentWsMode = localStorage.getItem("moltskin.ws_mode") || "base";
  if (!WS_MODES[currentWsMode]) currentWsMode = "base";

  function syncSpecialSlotButton() {
    const slotBtn = $("wsSpecialSlotBtn");
    if (!slotBtn) return;
    const meta = WS_MODES[defaultSpecialMode] || WS_MODES.social;
    slotBtn.dataset.wsPick = defaultSpecialMode;
    slotBtn.innerHTML = `${esc(meta.label)}${meta.beta ? '<span class="ws-beta-tag ws-slot-beta">Beta</span>' : ""}`;
  }

  function applyWsModeDom(mode) {
    currentWsMode = WS_MODES[mode] ? mode : "base";
    localStorage.setItem("moltskin.ws_mode", currentWsMode);
    syncSpecialSlotButton();
    const side = $("sidePanel");
    if (side) side.dataset.wsMode = currentWsMode;
    document.querySelectorAll("#sidePanel .nav-group[data-ws-group]").forEach((grp) => {
      grp.hidden = grp.dataset.wsGroup !== currentWsMode;
    });
    document.querySelectorAll("#wsModeSwitcher [data-ws-pick]").forEach((btn) => {
      const active = btn.dataset.wsPick === currentWsMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    const moreBtn = $("wsMoreModesBtn");
    if (moreBtn) {
      const unpinnedActive = currentWsMode !== "base" && currentWsMode !== defaultSpecialMode;
      moreBtn.classList.toggle("active", unpinnedActive);
    }
  }

  function buildWsMenuPopoverHtml() {
    const itemsHtml = Object.entries(WS_MODES).map(([key, meta]) => {
      const isCur = currentWsMode === key;
      const isDefaultSpecial = meta.special && defaultSpecialMode === key;
      const curTag = isCur ? '<span class="ws-stage-tag">当前</span>' : "";
      let pinControl = "";
      if (meta.special) {
        pinControl = isDefaultSpecial
          ? '<span class="ws-stage-tag is-default">默认展示</span>'
          : `<button type="button" class="ws-default-btn" data-ws-set-default="${key}">设为默认</button>`;
      }
      return `
        <div class="ws-pop-item" role="menuitem" tabindex="0" data-ws-menu-pick="${key}">
          <div class="ws-pop-top">
            <span class="ws-pop-title-wrap"><span>${esc(meta.label)}</span>${meta.beta ? '<span class="ws-beta-tag">Beta</span>' : ""}</span>
            <span class="ws-pop-badges">${curTag}${pinControl}</span>
          </div>
          <div class="ws-pop-sub">${esc(meta.sub)}</div>
        </div>
      `;
    }).join("");
    return `<div class="pop-title">切换业务工作台</div>${itemsHtml}`;
  }

  window.setDefaultSpecialWorkspace = async function setDefaultSpecialWorkspace(mode, switchNow = true) {
    if (!SPECIAL_MODES.includes(mode)) return;
    defaultSpecialMode = mode;
    localStorage.setItem("moltskin.ws_default_special", mode);
    syncSpecialSlotButton();
    if (switchNow) {
      window.setWorkspaceMode(mode, true);
    } else {
      applyWsModeDom(currentWsMode);
    }
    try {
      await api("/settings", {
        method: "PUT",
        body: JSON.stringify({ default_special_workspace: mode }),
      });
    } catch (_) { /* best-effort persistence */ }
    toast(`已将「${WS_MODES[mode].label}」设为默认展示工作台`);
  };

  window.setWorkspaceMode = function setWorkspaceMode(mode, navigateDefault = false) {
    applyWsModeDom(mode);
    if (navigateDefault && WS_MODES[currentWsMode]) {
      go(WS_MODES[currentWsMode].defaultPage);
    }
  };

  window.syncWorkspaceModeForPage = function syncWorkspaceModeForPage(page) {
    if (currentWsMode && document.querySelector(`.nav-group[data-ws-group="${currentWsMode}"] [data-page="${page}"]`)) {
      return;
    }
    if (["social-accounts", "social-calendar", "social-warmup", "social-radar"].includes(page)) {
      applyWsModeDom("social");
    } else if (page === "ai-web-hub") {
      applyWsModeDom("ai_web");
    } else if (["ecommerce-hub", "ecommerce-preflight", "ecommerce-migration", "ecommerce-listings", "ecommerce-profit", "ecommerce-voc"].includes(page)) {
      applyWsModeDom("ecommerce");
    } else if (["scraper-windows", "scraper-hub", "scraper-cli", "scraper-results"].includes(page)) {
      applyWsModeDom("scraper");
    } else if (EXT_PAGE_TO_MODE.has(page)) {
      applyWsModeDom(EXT_PAGE_TO_MODE.get(page));
    } else if (["windows", "trash", "proxies", "vault", "extensions", "schedules", "logs", "settings"].includes(page)) {
      applyWsModeDom("base");
    }
  };

  applyWsModeDom(currentWsMode);
  api("/settings").then((cfg) => {
    const saved = cfg && cfg.default_special_workspace;
    if (SPECIAL_MODES.includes(saved) && saved !== defaultSpecialMode) {
      defaultSpecialMode = saved;
      localStorage.setItem("moltskin.ws_default_special", saved);
      applyWsModeDom(currentWsMode);
    }
  }).catch(() => {});

  $("wsModeSwitcher")?.addEventListener("click", (e) => {
    const pick = e.target.closest("[data-ws-pick]");
    if (pick) {
      window.setWorkspaceMode(pick.dataset.wsPick, true);
      return;
    }
    const more = e.target.closest("#wsMoreModesBtn");
    if (more) {
      openPop(more, buildWsMenuPopoverHtml(), { align: "left" });
    }
  });

  $("pop")?.addEventListener("click", (e) => {
    const pinBtn = e.target.closest("[data-ws-set-default]");
    if (pinBtn) {
      e.stopPropagation();
      const targetMode = pinBtn.dataset.wsSetDefault;
      closePop();
      window.setDefaultSpecialWorkspace(targetMode, true);
      return;
    }
    const pick = e.target.closest("[data-ws-menu-pick]");
    if (!pick) return;
    closePop();
    window.setWorkspaceMode(pick.dataset.wsMenuPick, true);
  });

  $("sideMemStrip")?.addEventListener("click", () => go("memory-pool"));

  function profileOptionsHtml(includeEmptyLabel = "") {
    const sorted = (state.profiles || []).toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
    const head = includeEmptyLabel ? `<option value="">${esc(includeEmptyLabel)}</option>` : "";
    return head + sorted.map((p) => {
      const plat = p.social_platform ? ` · ${p.social_platform.split(",")[0]}` : "";
      return `<option value="${esc(p.id)}">#${profileSeq(p.id)} ${esc(p.name)}${esc(plat)}</option>`;
    }).join("");
  }

  function fmtCompact(n) {
    const num = Number(n || 0);
    if (num >= 1e6) return (num / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
    if (num >= 1e4) return (num / 1e4).toFixed(1).replace(/\.0$/, "") + "w";
    return num.toLocaleString("zh-CN");
  }

  /* ---------------- 1. 全局智能内存池与闲置休眠换出 ---------------- */
  let _lastSeenHibernateSeq = null;
  async function refreshSideMemSummary() {
    try {
      const data = await api("/memory-pool");
      if ($("sideMemSummary")) {
        $("sideMemSummary").textContent = `驻留 ${data.resident_count}/${data.config.max_concurrent} · 休眠 ${data.hibernated_count}`;
      }
      if ($("navHibernated")) {
        $("navHibernated").hidden = !data.hibernated_count;
        $("navHibernated").textContent = String(data.hibernated_count);
      }
      const evs = Array.isArray(data.recent_events) ? data.recent_events : [];
      if (_lastSeenHibernateSeq === null) {
        _lastSeenHibernateSeq = evs.length ? Number(evs[evs.length - 1].seq || 0) : 0;
      } else {
        let hadNew = false;
        for (const ev of evs) {
          const seq = Number(ev.seq || 0);
          if (seq > _lastSeenHibernateSeq) {
            _lastSeenHibernateSeq = seq;
            hadNew = true;
            const why = ev.reason === "auto_swap" ? "因达到并发上限已自动换出" : "因闲置超时已自动休眠";
            const tabInfo = ev.tabs_saved ? `（已保存 ${ev.tabs_saved} 个标签页，重新打开自动恢复）` : "（重新打开自动恢复）";
            toast(`窗口「${ev.profile_name || ev.profile_id}」${why}${tabInfo}`);
          }
        }
        if (hadNew && typeof refresh === "function") {
          refresh({ silent: true, background: true }).catch(() => {});
        }
      }
      return data;
    } catch (_) {
      return null;
    }
  }

  window.hibernateWindowById = async function hibernateWindowById(profileId) {
    try {
      const res = await api(`/profiles/${profileId}/hibernate`, {
        method: "POST",
        body: JSON.stringify({ reason: "manual", force: true }),
      });
      const tabCnt = (res.saved_tabs || []).length;
      toast(`已休眠释放内存${tabCnt ? `（保留 ${tabCnt} 个标签页）` : ""}`);
      await refresh();
      await refreshSideMemSummary();
      if (state.page === "memory-pool") window.loadMemoryPool();
    } catch (err) {
      toast(err.message, true);
    }
  };

  window.togglePinResidentById = async function togglePinResidentById(profileId) {
    const prof = (state.profiles || []).find((x) => x.id === profileId);
    const nextPinned = !(prof && prof.pinned_resident);
    try {
      await api(`/profiles/${profileId}/pin-resident`, {
        method: "POST",
        body: JSON.stringify({ pinned_resident: nextPinned }),
      });
      toast(nextPinned ? "已设为常驻锁定（豁免自动休眠换出）" : "已解除常驻锁定");
      await refresh();
      if (state.page === "memory-pool") window.loadMemoryPool();
    } catch (err) {
      toast(err.message, true);
    }
  };

  function renderMemRowIconHtml(profileId, winName) {
    const prof = (state.profiles || []).find((p) => p.id === profileId);
    if (typeof window.bareBrandMarkHtml === "function") {
      return window.bareBrandMarkHtml(prof || String(winName || ""), "mem-row-ico is-bare", true);
    }
    return "";
  }

  function syncMemPolicyStatusUi(markDirty = false) {
    const pill = $("memGovStatusPill");
    const govOn = Boolean($("memGovEnabled")?.checked);
    const swapOn = Boolean($("memAutoSwap")?.checked);
    if (pill) {
      pill.classList.toggle("off", !govOn);
      pill.textContent = !govOn
        ? "已暂停自动回收"
        : (swapOn ? "已启用 · 满额自动腾挪" : "已启用 · 仅闲置回收");
    }
    const saveBtn = $("memPolicySaveBtn");
    if (saveBtn) {
      saveBtn.classList.toggle("primary", Boolean(markDirty));
      saveBtn.textContent = markDirty ? "保存修改" : "保存策略";
    }
  }

  window.loadMemoryPool = async function loadMemoryPool() {
    if (!state.profiles?.length && typeof refresh === "function") {
      await refresh({ silent: true }).catch(() => {});
    }
    const data = await refreshSideMemSummary();
    if (!data) return;
    const cfg = data.config || {};
    if ($("memGovEnabled")) $("memGovEnabled").checked = Boolean(cfg.memory_governor_enabled);
    if ($("memMaxConc")) $("memMaxConc").value = cfg.max_concurrent ?? 10;
    if ($("memIdleMin")) $("memIdleMin").value = cfg.idle_hibernate_minutes ?? 20;
    if ($("memAutoSwap")) $("memAutoSwap").checked = Boolean(cfg.auto_swap_on_cap);
    if ($("memSliceConc")) $("memSliceConc").value = cfg.timeslice_concurrency ?? 3;
    syncMemPolicyStatusUi(false);

    const capPct = Math.min(100, (data.resident_count / Math.max(1, cfg.max_concurrent)) * 100);
    const totalWinBase = Math.max(data.hibernated_count + data.resident_count, (state.profiles || []).length, 6);
    const savedPct = Math.min(100, (data.hibernated_count / Math.max(1, totalWinBase)) * 100);
    const slicePct = Math.min(100, (data.active_leases_count / Math.max(1, cfg.timeslice_concurrency)) * 100);
    const swapTotal = data.stats?.total_hibernations || 0;
    const swapPct = Math.min(100, (swapTotal / Math.max(10, swapTotal)) * 100);

    $("memPoolKpis").innerHTML = `
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">驻留运行窗口</span><span class="quota-meta">${data.resident_mb.toLocaleString("zh-CN")} MB 物理内存</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${data.resident_count}</strong><span class="quota-limit">/ ${cfg.max_concurrent} 窗上限</span></div></div>
        <div class="quota-track" aria-hidden="true"><span class="bar-resident" style="width:${capPct.toFixed(1)}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">已休眠省内存</span><span class="quota-meta">0 MB 进程占用</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${data.hibernated_count}</strong><span class="quota-limit">窗 · 省约 ${data.estimated_saved_mb.toLocaleString("zh-CN")} MB</span></div></div>
        <div class="quota-track" aria-hidden="true"><span class="bar-saved" style="width:${savedPct.toFixed(1)}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">时间片波次调度</span><span class="quota-meta">并发槽位 ${cfg.timeslice_concurrency}</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${data.active_leases_count}</strong><span class="quota-limit">运行 · ${data.queued_calendar_tasks} 待跑排期</span></div></div>
        <div class="quota-track" aria-hidden="true"><span class="bar-slice" style="width:${slicePct.toFixed(1)}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">累计无损换出</span><span class="quota-meta">自动腾挪 ${data.stats?.auto_swaps || 0} 次</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${swapTotal}</strong><span class="quota-limit">次保存换出</span></div></div>
        <div class="quota-track" aria-hidden="true"><span class="bar-total" style="width:${swapPct.toFixed(1)}%"></span></div>
      </div>`;

    $("memResidentBadge").textContent = String(data.resident_count);
    $("memHibernatedBadge").textContent = String(data.hibernated_count);
    if ($("memHibernatedMeta")) {
      $("memHibernatedMeta").textContent = data.hibernated_count > 0
        ? `共省约 ${data.estimated_saved_mb.toLocaleString("zh-CN")} MB`
        : "唤醒自动恢复会话";
    }

    $("memResidentList").innerHTML = data.resident_windows.length
      ? data.resident_windows.map((w) => {
          const idleLabel = w.idle_seconds < 60 ? `${w.idle_seconds}s` : `${Math.floor(w.idle_seconds / 60)}m`;
          const badge = w.protected_reason
            ? `<span class="ops-badge accent">${esc(w.protected_reason)}</span>`
            : `<span class="ops-badge">闲置 ${esc(idleLabel)}</span>`;
          const seq = profileSeq(w.profile_id);
          return `<div class="mini-row">
            ${renderMemRowIconHtml(w.profile_id, w.name)}
            <div class="grow">
              <div class="nm-line">
                ${seq ? `<span class="home-seq">#${seq}</span>` : ""}
                <span class="nm">${esc(w.name)}</span>
                ${badge}
              </div>
              <div class="sub">PID ${w.pid || "—"} · <strong>${w.memory_mb} MB</strong>${w.account_username ? ` · ${esc(w.account_username)}` : ""}</div>
            </div>
            <div class="mini-row-actions">
              <button class="btn small" type="button" data-mem-pin="${esc(w.profile_id)}">${w.pinned_resident ? "取消常驻" : "常驻"}</button>
              <button class="btn small" type="button" data-mem-hib="${esc(w.profile_id)}">休眠</button>
            </div>
          </div>`;
        }).join("")
      : `<div class="panel-empty-clean">
          <span class="empty-badge"><svg class="i"><use href="#i-window"/></svg></span>
          <strong>当前无驻留浏览器进程</strong>
          <span>排期任务到点将按时间片静默唤醒并在完成后自动换出</span>
          <button class="btn small" type="button" data-mem-goto-win="1" style="margin-top:8px">查看浏览器窗口</button>
        </div>`;

    $("memHibernatedList").innerHTML = data.hibernated_windows.length
      ? data.hibernated_windows.map((h) => {
          const tabPreview = (h.tabs || []).map((t) => t.title || t.url).filter(Boolean).slice(0, 2).join(" · ");
          const tabSub = h.tabs_count > 0
            ? `<div class="sub">${h.tabs_count} 个标签页${tabPreview ? ` · ${esc(tabPreview)}` : ""}</div>`
            : "";
          const seq = profileSeq(h.profile_id);
          return `<div class="mini-row">
            ${renderMemRowIconHtml(h.profile_id, h.name)}
            <div class="grow">
              <div class="nm-line">
                ${seq ? `<span class="home-seq">#${seq}</span>` : ""}
                <span class="nm">${esc(h.name)}</span>
              </div>
              ${tabSub}
            </div>
            <div class="mini-row-actions">
              <span class="mem-row-time">${esc(relTime(h.hibernated_at))}</span>
              <button class="btn small mem-wake-btn" type="button" data-mem-wake="${esc(h.profile_id)}">唤醒</button>
            </div>
          </div>`;
        }).join("")
      : `<div class="panel-empty-clean">
          <span class="empty-badge"><svg class="i"><use href="#i-layers"/></svg></span>
          <strong>暂无休眠窗口</strong>
          <span>闲置超期或手动休眠的窗口会在此保留标签页与登录态</span>
        </div>`;
  };

  $("memPolicyForm")?.addEventListener("input", () => syncMemPolicyStatusUi(true));
  $("memPolicyForm")?.addEventListener("change", () => syncMemPolicyStatusUi(true));

  $("memRefreshBtn")?.addEventListener("click", () => window.loadMemoryPool());
  $("memReclaimAllBtn")?.addEventListener("click", async () => {
    try {
      const res = await api("/memory-pool/reclaim", { method: "POST", body: "{}" });
      toast(res.reclaimed_count
        ? `已无损休眠 ${res.reclaimed_count} 个闲置窗口，释放约 ${res.reclaimed_mb} MB 内存`
        : "当前没有可换出的闲置窗口（常驻或操控中窗口已自动豁免）");
      await refresh();
      window.loadMemoryPool();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("memPolicyForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/settings", {
        method: "PUT",
        body: JSON.stringify({
          memory_governor_enabled: $("memGovEnabled").checked,
          max_concurrent: Math.max(1, Number($("memMaxConc").value) || 10),
          idle_hibernate_minutes: Math.max(0, Number($("memIdleMin").value) || 0),
          auto_swap_on_cap: $("memAutoSwap").checked,
          timeslice_concurrency: Math.max(1, Number($("memSliceConc").value) || 3),
        }),
      });
      toast("智能内存池与时间片策略已保存");
      await refresh();
      window.loadMemoryPool();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("page-memory-pool")?.addEventListener("click", async (e) => {
    if (e.target.closest("[data-mem-goto-win]")) return go("windows");
    const pinBtn = e.target.closest("[data-mem-pin]");
    if (pinBtn) return window.togglePinResidentById(pinBtn.dataset.memPin);
    const hibBtn = e.target.closest("[data-mem-hib]");
    if (hibBtn) return window.hibernateWindowById(hibBtn.dataset.memHib);
    const wakeBtn = e.target.closest("[data-mem-wake]");
    if (wakeBtn) {
      await startProfile(wakeBtn.dataset.memWake);
      window.loadMemoryPool();
    }
  });

  /* ---------------- 3. 社媒排期与养号月历 ---------------- */
  const nowDate = new Date();
  let calYear = nowDate.getFullYear();
  let calMonth = nowDate.getMonth() + 1;
  let calView = "month";
  let calFilter = "all";
  let calPlatformFilter = "all";
  let calProfileFilter = "all";
  let calDraggingTaskId = "";
  let calDayDetailIso = "";
  let calTasks = [];
  let calAttentionTasks = [];
  let calNotifMessages = [];
  let calNotifyMeta = { desktop: true, onSuccess: false, webhook: "", missedGrace: 60 };

  function calMonthStr() {
    return `${calYear}-${String(calMonth).padStart(2, "0")}`;
  }

  const TASK_TYPE_LABEL = {
    post: "定时发帖",
    warmup: "站内养号",
    inspect: "数据体检",
    interact: "互动巡检",
  };
  const TASK_STATUS_LABEL = {
    draft: ["草稿", ""],
    pending_approval: ["待确认发布", "warn"],
    scheduled: ["已排期", "accent"],
    running: ["时间片运行中", "ok"],
    completed: ["已完成", "ok"],
    failed: ["发布失败", "danger"],
    cancelled: ["已取消", ""],
  };

  function classifyTaskBucket(t) {
    if (!t) return "scheduled";
    if (t.attention_kind === "captcha_waiting" || t.status === "pending_approval") return "waiting_verify";
    if (t.status === "failed") return "failed";
    if (t.status === "cancelled") return "paused";
    if (t.status === "completed") return "completed";
    return "scheduled";
  }

  function taskBadgeMeta(t) {
    if (!t) return ["未知", ""];
    if (t.review_required) return ["发布结果待核对", "warn"];
    if (t.attention_kind === "captcha_waiting") return ["等待人工过验证码", "warn"];
    if (t.attention_kind === "login_expired") return ["登录态已失效", "danger"];
    if (t.attention_kind === "draft_waiting") return ["草稿待人工确认", "warn"];
    if (t.attention_kind === "circuit_paused") return ["已熔断/暂停", ""];
    return TASK_STATUS_LABEL[t.status] || [t.status, ""];
  }

  function taskControls(t, view) {
    if (t.status === "running") return '<span class="muted">执行中</span>';
    const id = esc(t.id);
    const version = Number(t.version);
    if (t.review_required) {
      return ["yes", "no"].map((value) =>
        `<button class="btn small" type="button" data-cal-review="${id}" data-version="${version}" data-published="${value}">${value === "yes" ? "核实已发布" : "核实未发布"}</button>`
      ).join("");
    }
    const prefix = view === "day" ? "day" : "cal";
    const button = (action, label) =>
      `<button class="btn small" type="button" data-${prefix}-${action}="${id}" data-version="${version}">${label}</button>`;
    const issue = view === "issues";
    const run = issue && t.status === "cancelled"
      ? button("resume-one", "恢复排期")
      : (t.status === "completed" ? "" : button("run", issue ? "重新发送" : "立即执行"));
    return run + button("edit", "编辑") + (issue ? "" : button("del", "删除"));
  }

  async function reviewPost(button) {
    const id = button.dataset.calReview;
    const version = Number(button.dataset.version);
    const published = button.dataset.published === "yes";
    const task = [...calAttentionTasks, ...calTasks].find((t) => t.id === id && t.version === version);
    if (!task?.review_required) return window.loadSocialCalendar();
    if ($("calDayDetailMask")?.open) closeModal("calDayDetailMask");
    const label = published ? "已发布" : "未发布";
    const decision = published ? "标记为已发布" : "转回草稿";
    const confirmed = await askConfirm({
      title: "核对发布结果",
      text: `请在 ${esc(task.platform)} 核对窗口「${esc(task.profile_name || "未绑定窗口")}」的《${esc(task.title)}》。确认<strong>${label}</strong>后，系统将${decision}。此操作不会发送内容。`,
      okText: decision,
    });
    if (!confirmed) return;
    try {
      const result = await api(`/social-ops/calendar/${encodeURIComponent(id)}/review`, {
        method: "POST",
        body: JSON.stringify({ published, version }),
      });
      toast(result.summary);
    } catch (err) {
      toast(err.message, true);
    }
    await window.loadSocialCalendar();
  }

  function detectWebhookChannelLabel(url) {
    const low = String(url || "").toLowerCase();
    if (!low) return "";
    if (low.includes("feishu.cn") || low.includes("larksuite.com")) return "飞书机器人";
    if (low.includes("qyapi.weixin.qq.com")) return "企微机器人";
    if (low.includes("dingtalk.com")) return "钉钉机器人";
    if (low.includes("sctapi.ftqq.com") || low.includes("pushplus.plus")) return "个人微信推送";
    if (low.includes("hooks.slack.com")) return "Slack";
    if (low.includes("discord")) return "Discord";
    return "Webhook";
  }

  let calModalMedia = [];
  let cbmQueueItems = [];

  function mediaPreviewUrl(u) {
    if (!u) return "";
    const s = String(u);
    if (s.startsWith("/api/v1/social-ops/media/") || s.startsWith("/api/v1/social-ops/evidence/")) {
      return `${s}${s.includes("?") ? "&" : "?"}token=${encodeURIComponent(TOKEN)}`;
    }
    return s;
  }

  function fmtMediaSize(bytes) {
    const n = Number(bytes) || 0;
    if (!n) return "";
    if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
    return `${Math.max(1, Math.round(n / 1024))} KB`;
  }

  async function uploadSocialMediaFile(file) {
    const res = await fetch(`/api/v1/social-ops/media?filename=${encodeURIComponent(file.name)}`, {
      method: "POST",
      headers: {
        Authorization: "Bearer " + TOKEN,
        "Content-Type": file.type || "application/octet-stream",
      },
      body: file,
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body?.error?.message || "素材上传失败");
    return body.data;
  }

  function renderCalModalMediaList() {
    const box = $("calMediaList");
    if (!box) return;
    box.innerHTML = calModalMedia.map((m, idx) => {
      const thumb = m.kind === "video"
        ? `<video class="cal-media-thumb" src="${esc(mediaPreviewUrl(m.url))}" muted preload="metadata"></video>`
        : `<img class="cal-media-thumb" src="${esc(mediaPreviewUrl(m.url))}" alt="" loading="lazy">`;
      const sub = [m.kind === "video" ? "视频" : "图片", fmtMediaSize(m.size_bytes)].filter(Boolean).join(" · ");
      return `<div class="cal-media-card">
        ${thumb}
        <div class="cal-media-meta">
          <span class="cal-media-name" title="${esc(m.filename || "")}">${esc(m.filename || "素材")}</span>
          <span class="cal-media-sub">${esc(sub)}</span>
        </div>
        <button type="button" class="cal-media-rm" data-cal-med-rm="${idx}" aria-label="移除素材" title="移除素材">${icon("x")}</button>
      </div>`;
    }).join("");
  }

  async function ingestFilesIntoCalModal(fileList) {
    const files = [...(fileList || [])];
    if (!files.length) return;
    const textFiles = files.filter((f) => /\.(txt|md)$/i.test(f.name));
    const mediaFiles = files.filter((f) => !/\.(txt|md)$/i.test(f.name));
    for (const tf of textFiles) {
      const txt = (await tf.text()).trim();
      if (txt) {
        $("calTaskContent").value = $("calTaskContent").value.trim()
          ? `${$("calTaskContent").value.trim()}\n\n${txt}`
          : txt;
        if (!$("calTaskTitle").value.trim()) {
          $("calTaskTitle").value = tf.name.replace(/\.[^.]+$/, "").slice(0, 80);
        }
      }
    }
    for (const mf of mediaFiles) {
      try {
        const uploaded = await uploadSocialMediaFile(mf);
        calModalMedia.push(uploaded);
        if (!$("calTaskTitle").value.trim()) {
          $("calTaskTitle").value = mf.name.replace(/\.[^.]+$/, "").slice(0, 80);
        }
      } catch (err) {
        toast(err.message, true);
      }
    }
    renderCalModalMediaList();
  }

  const DRAFT_HINT_PLATFORMS = {
    Reddit: "Reddit 发帖通常需手动选择目标 Subreddit 社区，建议优先选「仅备好草稿」",
    Pinterest: "Pinterest 需选择目标画板 (Board)，建议优先选「仅备好草稿」",
    Facebook: "Facebook 公共主页/群组选择器常变动，建议优先选「仅备好草稿」",
  };

  function updateCalPlatformTierHint() {
    const el = $("calPlatformTierHint");
    const plat = $("calTaskPlatform")?.value || "";
    if (!el) return;
    const msg = DRAFT_HINT_PLATFORMS[plat] || "";
    el.hidden = !msg;
    el.textContent = msg;
  }

  function updateCalFanoutCount() {
    const lbl = $("calFanoutCount");
    const box = $("calFanoutProfiles");
    if (!lbl || !box) return;
    const checked = box.querySelectorAll("input[type='checkbox']:checked").length;
    lbl.textContent = checked ? `已额外勾选 ${checked} 个窗口` : "未追加其他窗口";
  }

  function renderCalFanoutProfiles(keepChecked = null) {
    const box = $("calFanoutProfiles");
    if (!box) return;
    const checkedSet = keepChecked || new Set(
      [...box.querySelectorAll("input[type='checkbox']:checked")].map((i) => i.value)
    );
    const primaryId = $("calTaskProfile")?.value || "";
    const others = (state.profiles || []).filter((p) => p.id !== primaryId);
    if (!others.length) {
      box.innerHTML = '<div class="muted" style="font-size:11.5px;grid-column:1/-1">暂无其他可选窗口</div>';
      updateCalFanoutCount();
      return;
    }
    box.innerHTML = others.map((p) => {
      const seq = typeof profileSeq === "function" ? profileSeq(p.id) : "";
      const plat = p.social_platform ? ` · ${p.social_platform.split(",")[0].trim()}` : "";
      const checked = checkedSet.has(p.id) ? "checked" : "";
      return `<label class="cal-fanout-chip" title="${esc(`${seq ? "#" + seq + " " : ""}${p.name}${plat}`)}">
        <input type="checkbox" value="${esc(p.id)}" ${checked}>
        <span>${esc(`${seq ? "#" + seq + " " : ""}${p.name}${plat}`)}</span>
      </label>`;
    }).join("");
    updateCalFanoutCount();
  }

  function openCalendarTaskModal(prefill = {}) {
    if (prefill.review_required) return setCalendarView("issues");
    if (prefill.status === "running") return toast("排期正在执行中");
    $("calTaskId").dataset.version = String(prefill.version || "");
    $("calTaskProfile").innerHTML = profileOptionsHtml("不指定（仅日历备忘）");
    $("calTaskId").value = prefill.id || "";
    $("calTaskModalTitle").textContent = prefill.id ? "编辑定时发帖" : "新建定时发帖";
    $("calTaskType").value = "post";
    $("calTaskProfile").value = prefill.profile_id || (state.profiles[0]?.id || "");
    const selProf = state.profiles.find((p) => p.id === $("calTaskProfile").value);
    const rawPlat = prefill.platform || (selProf?.social_platform ? selProf.social_platform.split(",")[0].trim() : "TikTok");
    if ($("calTaskPlatform")) {
      const matchedOpt = [...$("calTaskPlatform").options].find((o) => o.value.toLowerCase() === String(rawPlat).toLowerCase());
      $("calTaskPlatform").value = matchedOpt ? matchedOpt.value : "TikTok";
    }
    updateCalPlatformTierHint();
    if ($("calFanoutWrap")) {
      $("calFanoutWrap").hidden = Boolean(prefill.id);
      if ($("calFanoutDetails")) $("calFanoutDetails").open = false;
      renderCalFanoutProfiles(new Set());
    }

    const defaultDt = prefill.scheduled_at
      ? prefill.scheduled_at.slice(0, 16)
      : `${calMonthStr()}-${String(new Date().getDate()).padStart(2, "0")}T20:00`;
    $("calTaskScheduledAt").value = defaultDt;
    $("calTaskTitle").value = prefill.title || "";
    $("calTaskJitter").value = prefill.jitter_minutes ?? 12;
    $("calTaskSliceMin").value = prefill.slice_duration_min ?? 8;
    $("calTaskContent").value = prefill.content_body || "";
    $("calTaskUrl").value = prefill.target_url || "";
    $("calTaskSwapAfter").checked = prefill.swap_out_after !== false;
    if ($("calTaskPublishMode")) $("calTaskPublishMode").value = prefill.publish_mode === "draft" ? "draft" : "auto";
    calModalMedia = Array.isArray(prefill.media_items) && prefill.media_items.length
      ? prefill.media_items.map((x) => ({ ...x }))
      : (prefill.media_urls || []).map((u) => ({
          url: u,
          filename: String(u).split("/").pop(),
          kind: /\.(mp4|mov|webm|m4v)(\?|$)/i.test(u) ? "video" : "image",
        }));
    renderCalModalMediaList();
    if ($("calMediaFileInput")) $("calMediaFileInput").value = "";
    const execBanner = $("calTaskExecBanner");
    if (execBanner) {
      if (prefill.id && (prefill.result_summary || prefill.status === "failed" || prefill.status === "pending_approval")) {
        const [bLbl, bCls] = taskBadgeMeta(prefill);
        const needFocus = prefill.profile_id && (prefill.status === "pending_approval" || prefill.status === "failed");
        execBanner.hidden = false;
        execBanner.innerHTML = `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
            <div style="display:flex;align-items:center;gap:7px;min-width:0">
              <span class="ops-badge ${bCls}">${esc(bLbl)}</span>
              <span style="font-size:12px;color:var(--text)">${esc(prefill.result_summary || "等待人工检查窗口状态")}</span>
            </div>
            <div style="display:inline-flex;gap:6px;flex-wrap:wrap">
              ${needFocus ? `<button class="btn small primary" type="button" data-modal-focus="${esc(prefill.id)}">置顶窗口去验证</button>` : ""}
              ${prefill.evidence_url ? `<button class="btn small" type="button" data-modal-shot="${esc(prefill.id)}">现场截图</button>` : ""}
              ${prefill.profile_id ? `<button class="btn small" type="button" data-modal-manage="${esc(prefill.id)}">去删帖/管理</button>` : ""}
            </div>
          </div>`;
      } else {
        execBanner.hidden = true;
        execBanner.replaceChildren();
      }
    }
    openModal("calendarTaskMask");
  }

  $("calTaskProfile")?.addEventListener("change", () => {
    const selProf = state.profiles.find((p) => p.id === $("calTaskProfile").value);
    if (selProf?.social_platform) {
      const p0 = selProf.social_platform.split(",")[0].trim().toLowerCase();
      const matched = [...$("calTaskPlatform").options].find((o) => o.value.toLowerCase() === p0);
      if (matched) $("calTaskPlatform").value = matched.value;
    }
    updateCalPlatformTierHint();
    if (!$("calTaskId")?.value) renderCalFanoutProfiles();
  });
  $("calTaskPlatform")?.addEventListener("change", updateCalPlatformTierHint);
  $("calFanoutProfiles")?.addEventListener("change", updateCalFanoutCount);

  function setCalendarView(nextView) {
    calView = nextView;
    document.querySelectorAll("#calViewTabs button").forEach((b) => b.classList.toggle("active", b.dataset.calView === calView));
    renderCalendarBoard();
  }

  function renderCalendarIssuesAndMessages() {
    const attBox = $("calAttentionList");
    if (attBox) {
      if ($("calAttentionSub")) {
        $("calAttentionSub").textContent = calAttentionTasks.length
          ? `共 ${calAttentionTasks.length} 条需人工关注`
          : "当前全部排期运行正常";
      }
      attBox.innerHTML = calAttentionTasks.length
        ? calAttentionTasks.map((t) => {
            const [bLbl, bCls] = taskBadgeMeta(t);
            const profLabel = t.profile_name ? `#${profileSeq(t.profile_id)} ${t.profile_name}` : "未绑定窗口";
            const isPaused = t.status === "cancelled";
            const canFocus = Boolean(t.profile_id) && !isPaused;
            return `<div class="cal-issue-row">
              <div class="cal-issue-main">
                <div class="cal-issue-title">
                  <span class="ops-badge ${bCls}">${esc(bLbl)}</span>
                  <span>${esc(t.platform)} · ${esc(t.title)}</span>
                  <span class="muted" style="font-size:12px;font-weight:400">(${esc(profLabel)})</span>
                </div>
                <div class="cal-issue-desc">${esc(t.result_summary || "任务已暂停保留现场，请唤醒对应窗口检查后继续。")}</div>
                <div class="cal-issue-meta">计划时间：${esc(String(t.scheduled_at || "").replace("T", " ").slice(0, 16))}${t.last_run_at ? ` · 最近执行：${esc(relTime(t.last_run_at))}` : ""}</div>
              </div>
              <div class="cal-issue-actions">
                ${canFocus ? `<button class="btn small primary" type="button" data-cal-focus="${esc(t.id)}">置顶窗口去验证</button>` : ""}
                ${t.evidence_url ? `<button class="btn small" type="button" data-cal-shot="${esc(t.id)}">现场截图</button>` : ""}
                ${taskControls(t, "issues")}
                ${t.profile_id ? `<button class="btn small" type="button" data-cal-manage="${esc(t.id)}">去删帖/管理</button>` : ""}
              </div>
            </div>`;
          }).join("")
        : `<div class="panel-empty-clean" style="padding:26px 16px">
            <span class="empty-badge"><svg class="i"><use href="#i-shield"/></svg></span>
            <strong>当前没有发布失败或等待验证码的贴文</strong>
            <span>自动发帖遇到人机验证码、登录态过期或平台报错时，会自动停手保留窗口、熔断同号后续排期并在此汇总，点「置顶窗口去验证」即可人工接管。</span>
          </div>`;
    }

    const logBox = $("calNotifLogList");
    if (logBox) {
      const LEVEL_BADGE = {
        error: ["异常告警", "danger"],
        warn: ["待验证 / 提醒", "warn"],
        ok: ["执行正常", "ok"],
        info: ["系统通知", ""],
      };
      logBox.innerHTML = calNotifMessages.length
        ? calNotifMessages.map((m) => {
            const [lLbl, lCls] = LEVEL_BADGE[m.level] || ["通知", ""];
            const receipts = [];
            if (m.desktop_sent) receipts.push("桌面弹窗已送达");
            if (m.webhook_sent) receipts.push(`Webhook 已送达 (${m.webhook_detail || "OK"})`);
            else if (m.webhook_detail && m.webhook_detail !== "skipped") receipts.push(`Webhook 失败 (${m.webhook_detail})`);
            if (!receipts.length) receipts.push("站内消息记录");
            return `<div class="cal-issue-row">
              <div class="cal-issue-main">
                <div class="cal-issue-title">
                  <span class="ops-badge ${lCls}">${esc(lLbl)}</span>
                  <span>${esc(m.title)}</span>
                </div>
                ${m.message ? `<div class="cal-issue-desc">${esc(m.message)}</div>` : ""}
                <div class="cal-issue-meta">${esc(relTime(m.created_at))} · ${esc(receipts.join(" · "))}</div>
              </div>
              ${m.task_id ? `<div class="cal-issue-actions"><button class="btn small" type="button" data-cal-focus="${esc(m.task_id)}">查看窗口</button></div>` : ""}
            </div>`;
          }).join("")
        : `<div class="panel-empty-clean" style="padding:24px 16px">
            <span class="empty-badge"><svg class="i"><use href="#i-clock"/></svg></span>
            <strong>暂无发帖告警与通知记录</strong>
            <span>点击右上角「发送测试通知」可立即检验系统桌面通知及飞书 / 企微 / 钉钉投递回执</span>
          </div>`;
    }
  }

  function renderCalendarBoard() {
    $("calCurrentMonthLabel").textContent = `${calYear} 年 ${String(calMonth).padStart(2, "0")} 月`;
    $("calMonthWrap").hidden = calView !== "month";
    $("calListWrap").hidden = calView !== "list";
    if ($("calIssuesWrap")) $("calIssuesWrap").hidden = calView !== "issues";

    if ($("navSocialCal")) {
      const pendingCnt = calTasks.filter((t) => t.status === "scheduled" || t.status === "running").length;
      $("navSocialCal").hidden = !pendingCnt;
      $("navSocialCal").textContent = String(pendingCnt);
    }
    // Sync account filter options
    const profSel = $("calProfileFilter");
    if (profSel) {
      const curVal = calProfileFilter || "all";
      const opts = ['<option value="all">全部账号窗口</option>'];
      const seen = new Set();
      for (const p of (state.profiles || [])) {
        seen.add(p.id);
        const seq = typeof profileSeq === "function" ? profileSeq(p.id) : "";
        opts.push(`<option value="${esc(p.id)}">${esc(`${seq ? "#" + seq + " " : ""}${p.name}`)}</option>`);
      }
      for (const t of calTasks) {
        if (t.profile_id && !seen.has(t.profile_id)) {
          seen.add(t.profile_id);
          opts.push(`<option value="${esc(t.profile_id)}">${esc(t.profile_name || t.profile_id)}</option>`);
        }
      }
      profSel.innerHTML = opts.join("");
      profSel.value = seen.has(curVal) ? curVal : "all";
      if (profSel.value !== calProfileFilter) calProfileFilter = profSel.value;
    }

    const scopedTasks = calTasks.filter((t) => {
      if (calPlatformFilter !== "all" && String(t.platform || "").toLowerCase() !== calPlatformFilter.toLowerCase()) {
        return false;
      }
      if (calProfileFilter !== "all" && String(t.profile_id || "") !== calProfileFilter) {
        return false;
      }
      return true;
    });

    if ($("calEmptyHint")) {
      $("calEmptyHint").hidden = !(calView === "month" && calTasks.length === 0);
    }

    const scheduledCnt = scopedTasks.filter((t) => classifyTaskBucket(t) === "scheduled").length;
    const verifyCnt = scopedTasks.filter((t) => classifyTaskBucket(t) === "waiting_verify").length;
    const failedOnlyCnt = scopedTasks.filter((t) => classifyTaskBucket(t) === "failed").length;
    const pausedCnt = scopedTasks.filter((t) => classifyTaskBucket(t) === "paused").length;
    const doneCnt = scopedTasks.filter((t) => classifyTaskBucket(t) === "completed").length;

    if ($("calCntAll")) $("calCntAll").textContent = String(scopedTasks.length);
    if ($("calCntScheduled")) $("calCntScheduled").textContent = String(scheduledCnt);
    if ($("calCntVerify")) {
      $("calCntVerify").textContent = String(verifyCnt);
      $("calCntVerify").closest(".cal-filter-pill")?.classList.toggle("has-warn", verifyCnt > 0);
    }
    if ($("calCntFailed")) {
      $("calCntFailed").textContent = String(failedOnlyCnt);
      $("calCntFailed").closest(".cal-filter-pill")?.classList.toggle("has-err", failedOnlyCnt > 0);
    }
    if ($("calCntPaused")) $("calCntPaused").textContent = String(pausedCnt);
    if ($("calCntDone")) $("calCntDone").textContent = String(doneCnt);
    document.querySelectorAll("#calStatusPills [data-cal-filter]").forEach((b) => {
      b.classList.toggle("active", b.dataset.calFilter === calFilter);
    });

    if ($("calIssuesTabBadge")) {
      const totalAtt = calAttentionTasks.length;
      $("calIssuesTabBadge").hidden = totalAtt === 0;
      $("calIssuesTabBadge").textContent = String(totalAtt);
    }

    if ($("calChannelHintText") && $("calChannelDot")) {
      const whLabel = detectWebhookChannelLabel(calNotifyMeta.webhook);
      const anyOn = Boolean(calNotifyMeta.desktop || whLabel);
      $("calChannelDot").style.background = anyOn ? "#16a34a" : "#94a3b8";
      if (calNotifyMeta.desktop && whLabel) {
        $("calChannelHintText").textContent = `桌面通知 + ${whLabel}已开启`;
      } else if (whLabel) {
        $("calChannelHintText").textContent = `${whLabel}通知已开启`;
      } else if (calNotifyMeta.desktop) {
        $("calChannelHintText").textContent = "桌面通知已开启 · 点击接入飞书/企微/钉钉";
      } else {
        $("calChannelHintText").textContent = "通知未开启 · 点击配置告警通道";
      }
    }

    if ($("calEmergencyPauseBtn")) {
      $("calEmergencyPauseBtn").hidden = scheduledCnt === 0;
    }

    const alertBox = $("calAlertBanner");
    if (alertBox) {
      if ((failedOnlyCnt || verifyCnt || pausedCnt) && calView !== "issues") {
        const parts = [];
        if (verifyCnt) parts.push(`${verifyCnt} 条等待人工过验证码/确认`);
        if (failedOnlyCnt) parts.push(`${failedOnlyCnt} 条发布失败`);
        if (pausedCnt) parts.push(`${pausedCnt} 条待发已熔断/暂停`);
        alertBox.hidden = false;
        alertBox.classList.toggle("is-danger", failedOnlyCnt > 0);
        alertBox.innerHTML = `
          <div><strong>排期状态提醒：</strong>${esc(parts.join(" · "))}</div>
          <div class="cal-alert-actions">
            <button class="btn small" type="button" data-cal-goto-issues="1">前往异常与消息处理</button>
            ${pausedCnt ? '<button class="btn small primary" type="button" data-cal-resume-paused="1">恢复已暂停排期</button>' : ""}
          </div>`;
      } else {
        alertBox.hidden = true;
        alertBox.replaceChildren();
      }
    }

    const visibleTasks = calFilter === "all"
      ? scopedTasks
      : scopedTasks.filter((t) => classifyTaskBucket(t) === calFilter);

    // Build 7-column Monday-first month grid
    const firstDay = new Date(calYear, calMonth - 1, 1);
    const startOffset = (firstDay.getDay() + 6) % 7;
    const daysInMonth = new Date(calYear, calMonth, 0).getDate();
    const totalCells = Math.ceil((startOffset + daysInMonth) / 7) * 7;
    const todayIso = new Date().toLocaleDateString("sv-SE");

    const byDate = new Map();
    for (const t of visibleTasks) {
      const dKey = String(t.scheduled_at || "").slice(0, 10);
      if (!byDate.has(dKey)) byDate.set(dKey, []);
      byDate.get(dKey).push(t);
    }

    const cells = [];
    for (let idx = 0; idx < totalCells; idx++) {
      const cellDate = new Date(calYear, calMonth - 1, idx - startOffset + 1);
      const inMonth = cellDate.getMonth() === calMonth - 1;
      const y = cellDate.getFullYear();
      const m = String(cellDate.getMonth() + 1).padStart(2, "0");
      const d = String(cellDate.getDate()).padStart(2, "0");
      const isoDay = `${y}-${m}-${d}`;
      const isToday = isoDay === todayIso;
      const dayItems = byDate.get(isoDay) || [];

      const pillsHtml = dayItems.slice(0, 4).map((item) => {
        const hm = String(item.scheduled_at || "").slice(11, 16) || "00:00";
        const doneCls = item.status === "completed" ? "done" : "";
        const bucket = classifyTaskBucket(item);
        const stCls = bucket === "failed"
          ? "st-failed"
          : (bucket === "waiting_verify" ? "st-pending" : (bucket === "paused" ? "st-paused" : ""));
        const locked = item.review_required || item.status === "running";
        const miniState = item.review_required
          ? '<span class="cal-item-media-tag">待核对</span>'
          : item.attention_kind === "captcha_waiting"
          ? '<span class="cal-item-media-tag" style="background:#fef3c7;color:#b45309">待验证</span>'
          : (bucket === "failed"
              ? '<span class="cal-item-media-tag" style="background:#fee2e2;color:#b91c1c">失败</span>'
              : (item.status === "pending_approval"
                  ? '<span class="cal-item-media-tag" style="background:#fef3c7;color:#b45309">待确认</span>'
                  : ""));
        const mItems = item.media_items || [];
        const hasVid = mItems.some((m) => m.kind === "video");
        const mediaTag = (!miniState && mItems.length)
          ? `<span class="cal-item-media-tag">${hasVid ? "视频" : `${mItems.length}图`}</span>`
          : miniState;
        return `<button type="button" class="cal-item type-${esc(item.task_type)} ${doneCls} ${stCls}" draggable="${!locked}" ${locked ? "" : `data-cal-drag-id="${esc(item.id)}"`} data-cal-edit="${esc(item.id)}" title="${esc(`${hm} [${item.platform}] ${item.title}${item.result_summary ? ` — ${item.result_summary}` : ""}${locked ? "" : "（可拖拽到其他日期改期）"}`)}">
          <span class="cal-item-time">${esc(hm)}</span>
          ${mediaTag}
          <span class="cal-item-title">${esc(item.platform)} · ${esc(item.title)}</span>
        </button>`;
      }).join("");
      const moreHtml = dayItems.length > 4
        ? `<button type="button" class="cal-more-btn" data-cal-day-more="${isoDay}">+${dayItems.length - 4} 项排期 · 查看全部</button>`
        : "";

      cells.push(`<div class="cal-cell ${inMonth ? "" : "outside"} ${isToday ? "today" : ""}" data-cal-day="${isoDay}">
        <div class="cal-cell-head">
          <span class="cal-day-num">${cellDate.getDate()}</span>
          <button type="button" class="cal-add-quick" data-cal-new-day="${isoDay}" title="在此日期新建排期">+</button>
        </div>
        ${pillsHtml}${moreHtml}
      </div>`);
    }
    $("calMonthGrid").innerHTML = cells.join("");

    // Render queue table
    $("calListRows").innerHTML = visibleTasks.length
      ? visibleTasks.map((t) => {
          const [stLabel, stCls] = taskBadgeMeta(t);
          const needFocus = t.profile_id && (t.status === "pending_approval" || t.attention_kind === "captcha_waiting" || t.attention_kind === "login_expired");
          return `<tr>
            <td class="nowrap" style="font-variant-numeric:tabular-nums">
              <strong>${esc(String(t.scheduled_at || "").replace("T", " ").slice(0, 16))}</strong>
              <div class="muted" style="font-size:11px">${esc(t.timezone || "本地时间")} · ±${t.jitter_minutes || 0}m 随机偏移</div>
            </td>
            <td><span class="ops-badge">${esc(TASK_TYPE_LABEL[t.task_type] || t.task_type)}</span></td>
            <td>
              <div style="font-weight:560">${esc(t.platform)} · ${esc(t.profile_name ? `#${profileSeq(t.profile_id)} ${t.profile_name}` : "未绑定窗口")}</div>
              ${t.account_username ? `<div class="muted" style="font-size:11px">${esc(t.account_username)}</div>` : ""}
            </td>
            <td style="max-width:260px">
              <div style="display:flex;align-items:center;gap:8px;min-width:0">
                ${(t.media_items && t.media_items.length)
                  ? (t.media_items[0].kind === "video"
                      ? `<video class="cal-media-thumb" src="${esc(mediaPreviewUrl(t.media_items[0].url))}" muted preload="metadata"></video>`
                      : `<img class="cal-media-thumb" src="${esc(mediaPreviewUrl(t.media_items[0].url))}" alt="" loading="lazy">`)
                  : ""}
                <div style="min-width:0">
                  <div style="font-weight:550;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(t.title)}</div>
                  ${t.content_body ? `<div class="muted" style="font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(t.content_body)}</div>` : ""}
                </div>
              </div>
            </td>
            <td class="nowrap">
              <span class="ops-badge ${t.publish_mode === "draft" ? "" : "accent"}" style="margin-right:4px">${t.publish_mode === "draft" ? "草稿待确认" : "自动发布"}</span>
              ${t.swap_out_after ? '<span class="ops-badge ok">发完休眠</span>' : '<span class="ops-badge">保持常驻</span>'}
            </td>
            <td style="max-width:230px">
              <span class="ops-badge ${stCls}">${esc(stLabel)}</span>
              ${t.result_summary ? `<div class="muted" style="font-size:11px;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(t.result_summary)}">${esc(t.result_summary)}</div>` : ""}
            </td>
            <td style="text-align:right;white-space:nowrap">
              ${needFocus ? `<button class="btn small primary" type="button" data-cal-focus="${esc(t.id)}">置顶窗口去验证</button>` : ""}
              ${t.evidence_url ? `<button class="btn small" type="button" data-cal-shot="${esc(t.id)}">现场截图</button>` : ""}
              ${(t.profile_id && (t.status === "completed" || t.status === "pending_approval" || t.status === "failed"))
                ? `<button class="btn small" type="button" data-cal-manage="${esc(t.id)}" title="唤醒该窗口并直达平台作品管理页，方便快速删帖或补发">去删帖/管理</button>`
                : ""}
              ${taskControls(t, "list")}
            </td>
          </tr>`;
        }).join("")
      : `<tr><td colspan="7" class="panel-empty">${calFilter === "all" ? "本月暂无发布排期，可点击右上角「批量拖入素材」「新建定时发帖」或直接将视频图片拖入日期格子" : "当前筛选状态下暂无排期记录"}</td></tr>`;

    renderCalendarIssuesAndMessages();
  }

  window.loadSocialCalendar = async function loadSocialCalendar() {
    try {
      const [tasksRes, notifRes, cfgRes] = await Promise.allSettled([
        api(`/social-ops/calendar?domain=social&month=${encodeURIComponent(calMonthStr())}`),
        api("/social-ops/notifications?limit=50"),
        api("/settings"),
      ]);
      if (tasksRes.status === "fulfilled") {
        calTasks = (tasksRes.value || []).filter((t) => t.task_type === "post");
      } else {
        throw tasksRes.reason;
      }
      if (notifRes.status === "fulfilled" && notifRes.value) {
        calAttentionTasks = notifRes.value.attention_tasks || [];
        calNotifMessages = notifRes.value.messages || [];
      } else {
        calAttentionTasks = calTasks.filter((t) => ["waiting_verify", "failed", "paused"].includes(classifyTaskBucket(t)));
      }
      if (cfgRes.status === "fulfilled" && cfgRes.value) {
        calNotifyMeta = {
          desktop: cfgRes.value.social_notify_desktop !== false,
          onSuccess: Boolean(cfgRes.value.social_notify_on_success),
          webhook: cfgRes.value.social_notify_webhook_url || "",
          missedGrace: Number(cfgRes.value.social_missed_grace_minutes ?? 60),
        };
      }
      renderCalendarBoard();
    } catch (err) {
      toast(err.message, true);
    }
  };

  $("calViewTabs")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-cal-view]");
    if (!btn) return;
    setCalendarView(btn.dataset.calView);
  });

  $("calStatusPills")?.addEventListener("click", (e) => {
    const pill = e.target.closest("[data-cal-filter]");
    if (!pill) return;
    calFilter = pill.dataset.calFilter || "all";
    if (["waiting_verify", "failed", "paused"].includes(calFilter) && calView === "month") {
      const monthMatches = calTasks.filter((t) => classifyTaskBucket(t) === calFilter).length;
      if (!monthMatches) {
        setCalendarView("issues");
        return;
      }
    }
    if (calView === "issues" && calFilter === "all") {
      setCalendarView("month");
      return;
    }
    renderCalendarBoard();
  });
  $("calPrevMonthBtn")?.addEventListener("click", () => {
    calMonth -= 1;
    if (calMonth < 1) { calMonth = 12; calYear -= 1; }
    window.loadSocialCalendar();
  });
  $("calNextMonthBtn")?.addEventListener("click", () => {
    calMonth += 1;
    if (calMonth > 12) { calMonth = 1; calYear += 1; }
    window.loadSocialCalendar();
  });
  $("calTodayBtn")?.addEventListener("click", () => {
    const d = new Date();
    calYear = d.getFullYear();
    calMonth = d.getMonth() + 1;
    window.loadSocialCalendar();
  });
  $("calCreateTaskBtn")?.addEventListener("click", () => openCalendarTaskModal());
  $("calEmptyQuickCreateBtn")?.addEventListener("click", () => openCalendarTaskModal());
  $("calPlatformFilter")?.addEventListener("change", (e) => {
    calPlatformFilter = e.target.value || "all";
    renderCalendarBoard();
  });
  $("calProfileFilter")?.addEventListener("change", (e) => {
    calProfileFilter = e.target.value || "all";
    renderCalendarBoard();
  });

  let calActiveEvidenceTaskId = "";

  async function openTaskManagePage(taskId) {
    if (!taskId) return;
    try {
      toast("正在唤醒窗口并打开创作者作品管理页…");
      const res = await api(`/social-ops/calendar/${encodeURIComponent(taskId)}/open-manage`, {
        method: "POST",
        body: "{}",
      });
      toast(`已打开 ${res.platform} 创作者作品管理页，可在窗口内直接删帖或修改`);
      await refresh({ silent: true }).catch(() => {});
      await refreshSideMemSummary();
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function focusTaskWindowById(taskId) {
    if (!taskId) return;
    try {
      toast("正在唤醒并置顶对应浏览器窗口…");
      const res = await api(`/social-ops/calendar/${encodeURIComponent(taskId)}/focus-window`, {
        method: "POST",
        body: "{}",
      });
      toast(`已置顶窗口「${res.profile_name}」，请直接在窗口内完成验证码或确认发布`);
      await refresh({ silent: true }).catch(() => {});
      await refreshSideMemSummary();
    } catch (err) {
      toast(err.message, true);
    }
  }

  function showEvidenceModalForTask(item) {
    if (!item || !item.evidence_url) return;
    calActiveEvidenceTaskId = item.id;
    if ($("calEvidenceTitle")) $("calEvidenceTitle").textContent = `${item.platform} · 发帖现场留证截图`;
    if ($("calEvidenceMeta")) {
      $("calEvidenceMeta").textContent = `${item.title}${item.result_summary ? ` · ${item.result_summary}` : ""}`;
    }
    if ($("calEvidenceImg")) $("calEvidenceImg").src = mediaPreviewUrl(item.evidence_url);
    if ($("calEvidenceOpenManageBtn")) $("calEvidenceOpenManageBtn").hidden = !item.profile_id;
    openModal("calEvidenceMask");
  }

  async function openNotifySettingsModal() {
    try {
      const cfg = await api("/settings");
      if ($("calNotifyDesktop")) $("calNotifyDesktop").checked = cfg.social_notify_desktop !== false;
      if ($("calNotifySuccess")) $("calNotifySuccess").checked = Boolean(cfg.social_notify_on_success);
      if ($("calNotifyWebhook")) $("calNotifyWebhook").value = cfg.social_notify_webhook_url || "";
      if ($("calNotifyMissedGrace")) $("calNotifyMissedGrace").value = String(cfg.social_missed_grace_minutes ?? 60);
      openModal("calNotifyMask");
    } catch (err) {
      toast(err.message, true);
    }
  }

  $("calNotifyBtn")?.addEventListener("click", openNotifySettingsModal);
  $("calChannelHintBtn")?.addEventListener("click", openNotifySettingsModal);
  $("calInboxOpenSettingsBtn")?.addEventListener("click", openNotifySettingsModal);
  $("calRefreshIssuesBtn")?.addEventListener("click", () => window.loadSocialCalendar());

  $("calQuickTestNotifyBtn")?.addEventListener("click", async () => {
    const btn = $("calQuickTestNotifyBtn");
    btn.disabled = true;
    try {
      const res = await api("/social-ops/notifications/test", { method: "POST", body: "{}" });
      const parts = [
        res.desktop_sent ? "系统桌面通知已弹出" : "",
        res.webhook_sent ? `Webhook 已送达 (${res.webhook_detail})` : "",
      ].filter(Boolean);
      toast(parts.length ? `测试消息已发送：${parts.join(" + ")}` : "已写入站内通知记录（可在通知设置开启桌面或 Webhook）");
      await window.loadSocialCalendar();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("calClearNotifyLogBtn")?.addEventListener("click", async () => {
    try {
      await api("/social-ops/notifications", { method: "DELETE" });
      toast("已清空通知消息记录");
      window.loadSocialCalendar();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("calTaskExecBanner")?.addEventListener("click", async (e) => {
    const fBtn = e.target.closest("[data-modal-focus]");
    if (fBtn) {
      closeModal("calendarTaskMask");
      await focusTaskWindowById(fBtn.dataset.modalFocus);
      return;
    }
    const sBtn = e.target.closest("[data-modal-shot]");
    if (sBtn) {
      const item = [...calTasks, ...calAttentionTasks].find((x) => x.id === sBtn.dataset.modalShot);
      closeModal("calendarTaskMask");
      showEvidenceModalForTask(item);
      return;
    }
    const mBtn = e.target.closest("[data-modal-manage]");
    if (mBtn) {
      closeModal("calendarTaskMask");
      await openTaskManagePage(mBtn.dataset.modalManage);
    }
  });

  $("calTestNotifyBtn")?.addEventListener("click", async () => {
    const btn = $("calTestNotifyBtn");
    btn.disabled = true;
    try {
      const webhookUrl = ($("calNotifyWebhook")?.value || "").trim();
      const desktopOn = Boolean($("calNotifyDesktop")?.checked);
      const res = await api("/social-ops/notifications/test", {
        method: "POST",
        body: JSON.stringify({ desktop: desktopOn, webhook_url: webhookUrl }),
      });
      if (webhookUrl && !res.webhook_sent) {
        toast(`Webhook 发送失败：${res.webhook_detail || "请检查地址"}`, true);
      } else if (res.desktop_sent || res.webhook_sent) {
        const channels = [
          res.desktop_sent ? "系统桌面通知" : "",
          res.webhook_sent ? `Webhook (${res.webhook_detail})` : "",
        ].filter(Boolean).join(" + ");
        toast(`测试通知已送达：${channels}`);
      } else {
        toast("请至少勾选系统桌面通知或填写有效的 Webhook 地址", true);
      }
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("calNotifyForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/settings", {
        method: "PUT",
        body: JSON.stringify({
          social_notify_desktop: Boolean($("calNotifyDesktop")?.checked),
          social_notify_on_success: Boolean($("calNotifySuccess")?.checked),
          social_notify_webhook_url: ($("calNotifyWebhook")?.value || "").trim(),
          social_missed_grace_minutes: Number($("calNotifyMissedGrace")?.value ?? 60),
        }),
      });
      closeModal("calNotifyMask");
      toast("通知与异常兜底设置已保存");
      window.loadSocialCalendar();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("calEmergencyPauseBtn")?.addEventListener("click", async () => {
    const cnt = calTasks.filter((t) => t.status === "scheduled").length;
    if (!cnt) return toast("当前没有待发的排期任务");
    if (!window.confirm(`确认立即暂停全部待发排期吗？（本月含 ${cnt} 条待发任务，暂停后可随时一键恢复）`)) return;
    try {
      const res = await api("/social-ops/calendar/emergency-pause", {
        method: "POST",
        body: JSON.stringify({ domain: "social" }),
      });
      toast(`已紧急暂停 ${res.paused_count} 条待发排期，不会再自动触发`);
      window.loadSocialCalendar();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("calEvidenceOpenManageBtn")?.addEventListener("click", () => {
    const tid = calActiveEvidenceTaskId;
    closeModal("calEvidenceMask");
    openTaskManagePage(tid);
  });

  // Single-task dropzone & direct day-cell drag-and-drop
  function bindDropSurface(el, onFiles) {
    if (!el) return;
    el.addEventListener("dragover", (e) => {
      e.preventDefault();
      el.classList.add("drag-over");
    });
    el.addEventListener("dragleave", () => el.classList.remove("drag-over"));
    el.addEventListener("drop", (e) => {
      e.preventDefault();
      el.classList.remove("drag-over");
      if (e.dataTransfer?.files?.length) onFiles(e.dataTransfer.files);
    });
  }

  $("calMediaDropzone")?.addEventListener("click", () => $("calMediaFileInput")?.click());
  $("calMediaDropzone")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      $("calMediaFileInput")?.click();
    }
  });
  $("calMediaFileInput")?.addEventListener("change", (e) => {
    if (e.target.files?.length) ingestFilesIntoCalModal(e.target.files);
    e.target.value = "";
  });
  bindDropSurface($("calMediaDropzone"), (files) => ingestFilesIntoCalModal(files));
  $("calMediaList")?.addEventListener("click", (e) => {
    const rm = e.target.closest("[data-cal-med-rm]");
    if (!rm) return;
    calModalMedia.splice(Number(rm.dataset.calMedRm), 1);
    renderCalModalMediaList();
  });

  // Drag task cards across days to reschedule, OR drag local files onto any day cell to create
  $("calMonthGrid")?.addEventListener("dragstart", (e) => {
    const itemBtn = e.target.closest("[data-cal-drag-id]");
    if (!itemBtn) return;
    calDraggingTaskId = itemBtn.dataset.calDragId || "";
    itemBtn.classList.add("dragging");
    try {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/x-moltskin-cal-task", calDraggingTaskId);
    } catch (_) {}
  });
  $("calMonthGrid")?.addEventListener("dragend", () => {
    calDraggingTaskId = "";
    document.querySelectorAll("#calMonthGrid .cal-item.dragging").forEach((el) => el.classList.remove("dragging"));
    document.querySelectorAll("#calMonthGrid .cal-cell.drag-over").forEach((c) => c.classList.remove("drag-over"));
  });
  $("calMonthGrid")?.addEventListener("dragover", (e) => {
    const cell = e.target.closest(".cal-cell");
    if (!cell) return;
    e.preventDefault();
    document.querySelectorAll("#calMonthGrid .cal-cell.drag-over").forEach((c) => {
      if (c !== cell) c.classList.remove("drag-over");
    });
    cell.classList.add("drag-over");
  });
  $("calMonthGrid")?.addEventListener("dragleave", (e) => {
    const cell = e.target.closest(".cal-cell");
    if (cell && !cell.contains(e.relatedTarget)) cell.classList.remove("drag-over");
  });
  $("calMonthGrid")?.addEventListener("drop", async (e) => {
    const cell = e.target.closest(".cal-cell");
    document.querySelectorAll("#calMonthGrid .cal-cell.drag-over").forEach((c) => c.classList.remove("drag-over"));
    if (!cell) return;
    const draggedId = calDraggingTaskId || e.dataTransfer?.getData("text/x-moltskin-cal-task") || "";
    if (draggedId) {
      e.preventDefault();
      calDraggingTaskId = "";
      const task = calTasks.find((t) => t.id === draggedId);
      const targetDay = cell.dataset.calDay;
      if (!task || !targetDay || task.review_required || task.status === "running") return;
      const oldDay = String(task.scheduled_at || "").slice(0, 10);
      if (oldDay === targetDay) return;
      const oldHm = String(task.scheduled_at || "").slice(11, 16) || "20:00";
      const nextDt = `${targetDay}T${oldHm}`;
      try {
        await api(`/social-ops/calendar/${encodeURIComponent(draggedId)}`, {
          method: "PATCH",
          body: JSON.stringify({ scheduled_at: nextDt, version: task.version }),
        });
        toast(`已改期至 ${targetDay} ${oldHm}`);
        window.loadSocialCalendar();
      } catch (err) {
        toast(err.message, true);
      }
      return;
    }
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    openCalendarTaskModal({ scheduled_at: `${cell.dataset.calDay}T20:00` });
    await ingestFilesIntoCalModal(e.dataTransfer.files);
  });

  function openCalDayDetailModal(isoDay) {
    calDayDetailIso = isoDay;
    const list = $("calDayDetailList");
    if (!list) return;
    const dayItems = calTasks.filter((t) => {
      if (String(t.scheduled_at || "").slice(0, 10) !== isoDay) return false;
      if (calPlatformFilter !== "all" && String(t.platform || "").toLowerCase() !== calPlatformFilter.toLowerCase()) return false;
      if (calProfileFilter !== "all" && String(t.profile_id || "") !== calProfileFilter) return false;
      if (calFilter !== "all" && classifyTaskBucket(t) !== calFilter) return false;
      return true;
    });
    if ($("calDayDetailTitle")) {
      $("calDayDetailTitle").textContent = `${isoDay} 排期明细（共 ${dayItems.length} 条）`;
    }
    list.innerHTML = dayItems.length
      ? dayItems.map((t) => {
          const hm = String(t.scheduled_at || "").slice(11, 16) || "00:00";
          const [bLbl, bCls] = taskBadgeMeta(t);
          const profLabel = t.profile_name ? `#${profileSeq(t.profile_id)} ${t.profile_name}` : "未绑定窗口";
          return `<div class="cal-issue-row" style="padding:10px 4px">
            <div class="cal-issue-main">
              <div class="cal-issue-title">
                <span class="cal-item-time" style="font-size:11.5px">${esc(hm)}</span>
                <span class="ops-badge ${bCls}">${esc(bLbl)}</span>
                <span>${esc(t.platform)} · ${esc(t.title)}</span>
              </div>
              <div class="cal-issue-meta">${esc(profLabel)}${t.result_summary ? ` · ${esc(t.result_summary)}` : ""}</div>
            </div>
            <div class="cal-issue-actions">
              ${taskControls(t, "day")}
            </div>
          </div>`;
        }).join("")
      : '<div class="muted" style="padding:18px;text-align:center">当日暂无排期</div>';
    openModal("calDayDetailMask");
  }

  $("calDayDetailAddBtn")?.addEventListener("click", () => {
    const d = calDayDetailIso || new Date().toLocaleDateString("sv-SE");
    closeModal("calDayDetailMask");
    openCalendarTaskModal({ scheduled_at: `${d}T20:00` });
  });
  $("calDayDetailList")?.addEventListener("click", async (e) => {
    const review = e.target.closest("[data-cal-review]");
    if (review) return reviewPost(review);
    const ed = e.target.closest("[data-day-edit]");
    if (ed) {
      const item = calTasks.find((x) => x.id === ed.dataset.dayEdit);
      closeModal("calDayDetailMask");
      if (item) openCalendarTaskModal(item);
      return;
    }
    const rn = e.target.closest("[data-day-run]");
    if (rn) {
      closeModal("calDayDetailMask");
      try {
        toast("已分配时间片启动任务执行…");
        const res = await api(`/social-ops/calendar/${rn.dataset.dayRun}/run?version=${rn.dataset.version}`, { method: "POST", body: "{}" });
        toast(res.summary || "时间片任务执行完毕");
        await refresh();
        await refreshSideMemSummary();
        window.loadSocialCalendar();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const dl = e.target.closest("[data-day-del]");
    if (dl) {
      try {
        await api(`/social-ops/calendar/${dl.dataset.dayDel}?version=${dl.dataset.version}`, { method: "DELETE" });
        toast("已删除排期");
        await window.loadSocialCalendar();
        openCalDayDetailModal(calDayDetailIso);
      } catch (err) { toast(err.message, true); }
    }
  });

  // Batch drag-and-drop media + matching .txt/.md caption modal
  function renderCbmQueue() {
    const list = $("cbmQueueList");
    if (!list) return;
    if ($("cbmCountLabel")) {
      $("cbmCountLabel").textContent = cbmQueueItems.length
        ? `共 ${cbmQueueItems.length} 条待排期素材`
        : "尚未拖入素材";
    }
    list.innerHTML = cbmQueueItems.map((it, idx) => {
      const m0 = it.media[0];
      const thumb = m0
        ? (m0.kind === "video"
            ? `<video class="cbm-row-thumb" src="${esc(mediaPreviewUrl(m0.url))}" muted preload="metadata"></video>`
            : `<img class="cbm-row-thumb" src="${esc(mediaPreviewUrl(m0.url))}" alt="" loading="lazy">`)
        : `<div class="cbm-row-thumb" style="display:grid;place-items:center;color:#94a3b8;font-size:11px">纯文本</div>`;
      return `<div class="cbm-row" data-cbm-idx="${idx}">
        ${thumb}
        <div style="display:flex;flex-direction:column;gap:5px;min-width:0">
          <input class="input" data-cbm-title="${idx}" value="${esc(it.title)}" placeholder="排期标题" style="height:28px;font-size:12px">
          <textarea class="input" data-cbm-body="${idx}" rows="2" placeholder="发布正文与 #标签（可选）" style="font-size:12px">${esc(it.content_body)}</textarea>
        </div>
        <button type="button" class="cal-media-rm" data-cbm-rm="${idx}" aria-label="移除">${icon("x")}</button>
      </div>`;
    }).join("");
  }

  async function ingestFilesIntoBatchModal(fileList) {
    const files = [...(fileList || [])];
    if (!files.length) return;
    const textByStem = new Map();
    const mediaFiles = [];
    for (const f of files) {
      const stem = f.name.replace(/\.[^.]+$/, "").toLowerCase();
      if (/\.(txt|md)$/i.test(f.name)) {
        textByStem.set(stem, (await f.text()).trim());
      } else {
        mediaFiles.push({ file: f, stem, rawStem: f.name.replace(/\.[^.]+$/, "") });
      }
    }
    const usedStems = new Set();
    for (const mf of mediaFiles) {
      try {
        const uploaded = await uploadSocialMediaFile(mf.file);
        const pairedTxt = textByStem.get(mf.stem) || "";
        if (pairedTxt) usedStems.add(mf.stem);
        cbmQueueItems.push({
          title: mf.rawStem.slice(0, 80) || "社媒素材发布",
          content_body: pairedTxt,
          media: [uploaded],
        });
      } catch (err) {
        toast(err.message, true);
      }
    }
    for (const [stem, txt] of textByStem.entries()) {
      if (!usedStems.has(stem) && txt) {
        cbmQueueItems.push({ title: stem.slice(0, 80), content_body: txt, media: [] });
      }
    }
    renderCbmQueue();
  }

  $("calBatchImportBtn")?.addEventListener("click", () => {
    $("cbmProfile").innerHTML = profileOptionsHtml("不指定（仅日历备忘）");
    $("cbmProfile").value = state.profiles[0]?.id || "";
    const now = new Date();
    now.setHours(20, 0, 0, 0);
    const pad = (n) => String(n).padStart(2, "0");
    $("cbmStartAt").value = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T20:00`;
    cbmQueueItems = [];
    renderCbmQueue();
    openModal("calBatchMediaMask");
  });

  $("cbmDropzone")?.addEventListener("click", () => $("cbmFileInput")?.click());
  $("cbmFileInput")?.addEventListener("change", (e) => {
    if (e.target.files?.length) ingestFilesIntoBatchModal(e.target.files);
    e.target.value = "";
  });
  bindDropSurface($("cbmDropzone"), (files) => ingestFilesIntoBatchModal(files));

  $("cbmQueueList")?.addEventListener("input", (e) => {
    const tEl = e.target.closest("[data-cbm-title]");
    if (tEl && cbmQueueItems[tEl.dataset.cbmTitle]) cbmQueueItems[tEl.dataset.cbmTitle].title = tEl.value;
    const bEl = e.target.closest("[data-cbm-body]");
    if (bEl && cbmQueueItems[bEl.dataset.cbmBody]) cbmQueueItems[bEl.dataset.cbmBody].content_body = bEl.value;
  });
  $("cbmQueueList")?.addEventListener("click", (e) => {
    const rm = e.target.closest("[data-cbm-rm]");
    if (!rm) return;
    cbmQueueItems.splice(Number(rm.dataset.cbmRm), 1);
    renderCbmQueue();
  });

  $("calBatchMediaForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!cbmQueueItems.length) {
      return toast("请先拖入或选择至少 1 个视频、图片或文案文件", true);
    }
    const btn = $("cbmSubmitBtn");
    btn.disabled = true;
    try {
      const intervalMin = Math.max(60, (Number($("cbmIntervalHours").value) || 12) * 60);
      const res = await api("/social-ops/calendar/batch", {
        method: "POST",
        body: JSON.stringify({
          profile_id: $("cbmProfile").value || null,
          platform: $("cbmPlatform").value,
          publish_mode: $("cbmPublishMode")?.value || "auto",
          start_at: $("cbmStartAt").value,
          interval_minutes: intervalMin,
          items: cbmQueueItems.map((it) => ({
            title: it.title.trim() || "社媒素材排期",
            content_body: it.content_body,
            media_urls: it.media.map((m) => m.url),
          })),
        }),
      });
      closeModal("calBatchMediaMask");
      toast(`已错峰排入 ${res.created_count} 条社媒素材任务`);
      window.loadSocialCalendar();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("calendarTaskForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("calTaskId").value;
    const payload = {
      domain: "social",
      task_type: $("calTaskType").value,
      profile_id: $("calTaskProfile").value || null,
      platform: $("calTaskPlatform").value,
      scheduled_at: $("calTaskScheduledAt").value,
      title: $("calTaskTitle").value.trim(),
      jitter_minutes: Number($("calTaskJitter").value) || 0,
      slice_duration_min: Number($("calTaskSliceMin").value) || 8,
      content_body: $("calTaskContent").value,
      media_urls: calModalMedia.map((m) => m.url),
      target_url: $("calTaskUrl").value.trim(),
      swap_out_after: $("calTaskSwapAfter").checked,
      publish_mode: $("calTaskPublishMode")?.value || "auto",
    };
    try {
      if (id) {
        payload.version = Number($("calTaskId").dataset.version);
        await api(`/social-ops/calendar/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
        toast("排期任务已更新");
      } else {
        const extraIds = [...($("calFanoutProfiles")?.querySelectorAll("input[type='checkbox']:checked") || [])]
          .map((el) => el.value)
          .filter(Boolean);
        if (extraIds.length) {
          const allIds = [...new Set([payload.profile_id, ...extraIds].filter(Boolean))];
          const fanRes = await api("/social-ops/calendar/fanout", {
            method: "POST",
            body: JSON.stringify({
              ...payload,
              profile_ids: allIds,
              stagger_minutes: Math.max(0, Number($("calFanoutStaggerMin")?.value ?? 15)),
              auto_match_platform: Boolean($("calFanoutAutoMatch")?.checked),
            }),
          });
          const skipNote = fanRes.skipped_count ? `（跳过 ${fanRes.skipped_count} 个受限窗口）` : "";
          toast(`已一稿多发错峰排入 ${fanRes.created_count} 个窗口${skipNote}`);
        } else {
          await api("/social-ops/calendar", { method: "POST", body: JSON.stringify(payload) });
          toast("已加入运营排期月历");
        }
      }
      closeModal("calendarTaskMask");
      if (state.page !== "social-calendar") go("social-calendar");
      else window.loadSocialCalendar();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("page-social-calendar")?.addEventListener("click", async (e) => {
    const review = e.target.closest("[data-cal-review]");
    if (review) return reviewPost(review);
    if (e.target.closest("[data-cal-goto-issues]")) {
      setCalendarView("issues");
      return;
    }
    if (e.target.closest("[data-cal-goto-list]")) {
      setCalendarView("list");
      return;
    }
    const focusBtn = e.target.closest("[data-cal-focus]");
    if (focusBtn) {
      await focusTaskWindowById(focusBtn.dataset.calFocus);
      return;
    }
    const resumeOneBtn = e.target.closest("[data-cal-resume-one]");
    if (resumeOneBtn) {
      try {
        await api(`/social-ops/calendar/${encodeURIComponent(resumeOneBtn.dataset.calResumeOne)}`, {
          method: "PATCH",
          body: JSON.stringify({ status: "scheduled", version: Number(resumeOneBtn.dataset.version) }),
        });
        toast("已恢复该条待发排期");
        window.loadSocialCalendar();
      } catch (err) {
        toast(err.message, true);
      }
      return;
    }
    if (e.target.closest("[data-cal-resume-paused]")) {
      try {
        const res = await api("/social-ops/calendar/resume-paused", {
          method: "POST",
          body: JSON.stringify({ domain: "social" }),
        });
        toast(`已恢复 ${res.resumed_count} 条暂停的待发排期`);
        window.loadSocialCalendar();
      } catch (err) {
        toast(err.message, true);
      }
      return;
    }
    const shotBtn = e.target.closest("[data-cal-shot]");
    if (shotBtn) {
      const item = [...calTasks, ...calAttentionTasks].find((x) => x.id === shotBtn.dataset.calShot);
      showEvidenceModalForTask(item);
      return;
    }
    const mgrBtn = e.target.closest("[data-cal-manage]");
    if (mgrBtn) {
      await openTaskManagePage(mgrBtn.dataset.calManage);
      return;
    }
    const moreDay = e.target.closest("[data-cal-day-more]");
    if (moreDay) {
      openCalDayDetailModal(moreDay.dataset.calDayMore);
      return;
    }
    const addDay = e.target.closest("[data-cal-new-day]");
    if (addDay) {
      openCalendarTaskModal({ scheduled_at: `${addDay.dataset.calNewDay}T20:00` });
      return;
    }
    const editBtn = e.target.closest("[data-cal-edit]");
    if (editBtn) {
      const item = [...calTasks, ...calAttentionTasks].find((x) => x.id === editBtn.dataset.calEdit);
      if (item) openCalendarTaskModal(item);
      return;
    }
    const runBtn = e.target.closest("[data-cal-run]");
    if (runBtn) {
      try {
        toast("已分配时间片启动任务执行…");
        const res = await api(`/social-ops/calendar/${runBtn.dataset.calRun}/run?version=${runBtn.dataset.version}`, { method: "POST", body: "{}" });
        toast(res.summary || "时间片任务执行完毕");
        await refresh();
        await refreshSideMemSummary();
        window.loadSocialCalendar();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const delBtn = e.target.closest("[data-cal-del]");
    if (delBtn) {
      try {
        await api(`/social-ops/calendar/${delBtn.dataset.calDel}?version=${delBtn.dataset.version}`, { method: "DELETE" });
        toast("已删除排期");
        window.loadSocialCalendar();
      } catch (err) { toast(err.message, true); }
    }
  });

  /* ---------------- 4. 竞品爆款监控与 B2B 高意向询盘雷达 ---------------- */
  let radarTab = "signals";
  let radarSignals = [];
  let radarCompetitors = [];

  const SENTIMENT_META = {
    high_intent: ["高意向 B2B 询盘", "ok"],
    negative: ["负面客诉预警", "danger"],
    positive: ["正面互动", "accent"],
    neutral: ["常规提及", ""],
  };

  function renderRadar() {
    $("radarSignalsPanel").hidden = radarTab !== "signals";
    $("radarCompetitorsPanel").hidden = radarTab !== "competitors";

    const unreadLeads = radarSignals.filter((s) => s.status === "unread").length;
    if ($("navSocialSignals")) {
      $("navSocialSignals").hidden = !unreadLeads;
      $("navSocialSignals").textContent = String(unreadLeads);
    }

    $("radarSignalCount").textContent = `共 ${radarSignals.length} 条线索`;
    $("radarSignalList").innerHTML = radarSignals.length
      ? radarSignals.map((s) => {
          const [sLabel, sCls] = SENTIMENT_META[s.sentiment] || ["提及", ""];
          return `<div class="signal-card">
            <div class="signal-head">
              <div class="signal-meta">
                <span class="ops-badge ${sCls}">${esc(sLabel)}</span>
                <strong>${esc(s.platform)} · ${esc(s.author_handle)}</strong>
                ${s.keyword_matched ? `<span class="muted">命中词：${esc(s.keyword_matched)}</span>` : ""}
                ${s.profile_name ? `<span class="muted">→ 归属 #${profileSeq(s.profile_id)} ${esc(s.profile_name)}</span>` : ""}
              </div>
              <span class="muted" style="font-size:11.5px">${esc(relTime(s.captured_at))}</span>
            </div>
            <div class="signal-body">${esc(s.content)}</div>
            ${s.ai_suggested_reply ? `<div class="signal-reply-box"><strong>建议回复草稿：</strong>${esc(s.ai_suggested_reply)}</div>` : ""}
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <button class="btn small" type="button" data-sig-copy="${esc(s.id)}">复制建议回复</button>
              ${s.profile_id ? `<button class="btn small" type="button" data-sig-open-win="${esc(s.profile_id)}">打开归属窗口跟进</button>` : ""}
              ${s.status !== "followed_up" ? `<button class="btn small primary" type="button" data-sig-status="${esc(s.id)}" data-next="followed_up">标记已跟进</button>` : '<span class="ops-badge ok">已跟进</span>'}
              ${s.status !== "archived" ? `<button class="btn small ghost" type="button" data-sig-status="${esc(s.id)}" data-next="archived">归档</button>` : ""}
            </div>
          </div>`;
        }).join("")
      : `<div class="panel-empty-clean"><strong>暂无待跟进的询盘或舆情线索</strong><span>点击右上角「录入监听线索」或通过巡检时间片捕获高意向客户评论</span></div>`;

    $("radarCompetitorRows").innerHTML = radarCompetitors.length
      ? radarCompetitors.map((c) => `<tr>
          <td>
            <div style="font-weight:580">${esc(c.platform)} · ${esc(c.handle)}</div>
            <div class="muted" style="font-size:11.5px">${esc(c.category || c.profile_url)}</div>
          </td>
          <td class="nowrap" style="font-variant-numeric:tabular-nums"><strong>${fmtCompact(c.followers)}</strong></td>
          <td class="nowrap" style="font-variant-numeric:tabular-nums">${c.posts_per_week || 0} 篇/周 · 均播 ${fmtCompact(c.avg_views)}</td>
          <td style="max-width:260px">
            ${c.viral_alert ? `<span class="ops-badge danger">爆款异动 · ${fmtCompact(c.latest_viral_views)} 播</span>` : `<span class="ops-badge">平稳</span>`}
            ${c.latest_viral_title ? `<div class="muted" style="font-size:11.5px;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(c.latest_viral_title)}">${esc(c.latest_viral_title)}</div>` : ""}
          </td>
          <td class="muted nowrap">${c.scout_profile_name ? `#${profileSeq(c.scout_profile_id)} ${esc(c.scout_profile_name)}` : "默认侦察池"}</td>
          <td style="text-align:right;white-space:nowrap">
            <a class="btn small" href="${esc(c.profile_url)}" target="_blank" rel="noopener">查看主页</a>
            <button class="btn small" type="button" data-comp-del="${esc(c.id)}">移除</button>
          </td>
        </tr>`).join("")
      : `<tr><td colspan="6" class="panel-empty">尚未添加对标竞品账号，点击右上角「添加对标竞品」即可盯防同行爆款</td></tr>`;
  }

  window.loadSocialRadar = async function loadSocialRadar() {
    try {
      const sent = $("radarSentimentFilter")?.value || "all";
      const st = $("radarStatusFilter")?.value || "all";
      const [sigs, comps] = await Promise.all([
        api(`/social-ops/signals?sentiment=${encodeURIComponent(sent)}&status=${encodeURIComponent(st)}`),
        api("/social-ops/competitors"),
      ]);
      radarSignals = sigs || [];
      radarCompetitors = comps || [];
      renderRadar();
    } catch (err) {
      toast(err.message, true);
    }
  };

  $("radarViewTabs")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-radar-tab]");
    if (!btn) return;
    radarTab = btn.dataset.radarTab;
    document.querySelectorAll("#radarViewTabs button").forEach((b) => b.classList.toggle("active", b === btn));
    renderRadar();
  });
  $("radarSentimentFilter")?.addEventListener("change", () => window.loadSocialRadar());
  $("radarStatusFilter")?.addEventListener("change", () => window.loadSocialRadar());

  $("radarAddCompBtn")?.addEventListener("click", () => {
    $("compScoutProfile").innerHTML = profileOptionsHtml("不指定（公用）");
    $("competitorForm").reset();
    openModal("competitorMask");
  });
  $("competitorForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/social-ops/competitors", {
        method: "POST",
        body: JSON.stringify({
          platform: $("compPlatform").value,
          handle: $("compHandle").value.trim(),
          category: $("compCategory").value.trim(),
          scout_profile_id: $("compScoutProfile").value || null,
          followers: Number($("compFollowers").value) || 0,
          avg_views: Number($("compAvgViews").value) || 0,
          latest_viral_views: Number($("compViralViews").value) || 0,
          posts_per_week: Number($("compPostsWeek").value) || 0,
          latest_viral_title: $("compViralTitle").value.trim(),
        }),
      });
      closeModal("competitorMask");
      radarTab = "competitors";
      document.querySelectorAll("#radarViewTabs button").forEach((b) => b.classList.toggle("active", b.dataset.radarTab === "competitors"));
      toast("已加入对标竞品监控池");
      window.loadSocialRadar();
    } catch (err) { toast(err.message, true); }
  });

  $("radarAddSignalBtn")?.addEventListener("click", () => {
    $("sigProfile").innerHTML = profileOptionsHtml("不绑定特定窗口");
    $("signalForm").reset();
    openModal("signalMask");
  });
  $("signalForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/social-ops/signals", {
        method: "POST",
        body: JSON.stringify({
          platform: $("sigPlatform").value,
          author_handle: $("sigAuthor").value.trim(),
          profile_id: $("sigProfile").value || null,
          keyword_matched: $("sigKeyword").value.trim(),
          content: $("sigContent").value.trim(),
          source_url: $("sigUrl").value.trim(),
        }),
      });
      closeModal("signalMask");
      radarTab = "signals";
      document.querySelectorAll("#radarViewTabs button").forEach((b) => b.classList.toggle("active", b.dataset.radarTab === "signals"));
      toast("线索已识别入库并自动生成建议回复");
      window.loadSocialRadar();
    } catch (err) { toast(err.message, true); }
  });

  $("page-social-radar")?.addEventListener("click", async (e) => {
    const cp = e.target.closest("[data-sig-copy]");
    if (cp) {
      const item = radarSignals.find((x) => x.id === cp.dataset.sigCopy);
      if (item?.ai_suggested_reply) {
        await navigator.clipboard.writeText(item.ai_suggested_reply);
        toast("已复制建议回复草稿");
      }
      return;
    }
    const ow = e.target.closest("[data-sig-open-win]");
    if (ow) {
      await startProfile(ow.dataset.sigOpenWin);
      return;
    }
    const stBtn = e.target.closest("[data-sig-status]");
    if (stBtn) {
      try {
        await api(`/social-ops/signals/${stBtn.dataset.sigStatus}`, {
          method: "PATCH",
          body: JSON.stringify({ status: stBtn.dataset.next }),
        });
        window.loadSocialRadar();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const delComp = e.target.closest("[data-comp-del]");
    if (delComp) {
      try {
        await api(`/social-ops/competitors/${delComp.dataset.compDel}`, { method: "DELETE" });
        toast("已移除竞品监控");
        window.loadSocialRadar();
      } catch (err) { toast(err.message, true); }
    }
  });


  /* ---------------- 7. 自动养号与预置模版 ---------------- */
  let warmupDash = null;

  function warmupMetaFor(iconKey, platform) {
    const k = String(iconKey || platform || "").toLowerCase();
    return SOCIAL_META[k] || SOCIAL_META.custom;
  }

  function renderWarmupPage() {
    if (!warmupDash) return;
    const s = warmupDash.summary || {};
    if ($("navSocialWarmup")) {
      $("navSocialWarmup").hidden = !(s.total_plans || 0);
      $("navSocialWarmup").textContent = String(s.total_plans || 0);
    }

    const playbooks = warmupDash.playbooks || [];
    if ($("wmpTemplatesGrid")) {
      const cardsHtml = playbooks.map((tpl) => {
        const isCustom = Boolean(tpl.custom);
        const icoHtml = typeof window.bareBrandMarkHtml === "function"
          ? window.bareBrandMarkHtml(tpl.icon || tpl.platform || tpl.label, "wmp-tpl-ico is-bare", true)
          : "";
        return `<div class="wmp-tpl-card">
          <div class="wmp-tpl-top">
            ${icoHtml}
            <span class="wmp-tpl-name">${esc(tpl.label)}</span>
            ${isCustom ? `<span class="wmp-tpl-actions"><span class="ops-badge accent">自定义</span><button class="wmp-tpl-icon-btn" type="button" data-edit-tpl="${esc(tpl.key)}" title="编辑模版" aria-label="编辑模版">${icon("edit")}</button><button class="wmp-tpl-icon-btn danger" type="button" data-del-tpl="${esc(tpl.key)}" title="删除模版" aria-label="删除模版">${icon("trash")}</button></span>` : ""}
          </div>
          <div class="wmp-tpl-desc">${esc(tpl.summary || (tpl.phases && tpl.phases[0]) || "")}</div>
          <div class="wmp-tpl-foot">
            <span style="white-space:nowrap">${tpl.total_days} 天周期 · 每次 ${tpl.default_minutes} 分钟</span>
            <button class="btn small" type="button" data-use-tpl="${esc(tpl.key)}">使用模版</button>
          </div>
        </div>`;
      }).join("");
      const addCardHtml = `<button type="button" class="wmp-tpl-card is-add" data-open-custom-tpl="1">
        <div class="wmp-tpl-top">
          <span class="wmp-tpl-ico"><svg class="i" aria-hidden="true"><use href="#i-plus"/></svg></span>
          <span class="wmp-tpl-name">新建自定义养号模版</span>
        </div>
        <div class="wmp-tpl-desc">自定义所属平台、目标访问网址列表、养号周期天数、冷启动禁发帖与拟人滑动轮数</div>
      </button>`;
      $("wmpTemplatesGrid").innerHTML = cardsHtml + addCardHtml;
    }
    if ($("wmTemplate") && playbooks.length) {
      const prev = $("wmTemplate").value;
      $("wmTemplate").innerHTML = playbooks.map((tpl) =>
        `<option value="${esc(tpl.key)}">${esc(tpl.label)}（${tpl.total_days} 天${tpl.custom ? " · 自定义" : ""}）</option>`
      ).join("");
      if (playbooks.some((t) => t.key === prev)) $("wmTemplate").value = prev;
    }

    const plans = warmupDash.plans || [];
    if ($("wmpPlansCount")) $("wmpPlansCount").textContent = plans.length ? `· 共 ${plans.length} 个` : "";
    if ($("wmpPlansRows")) {
      $("wmpPlansRows").innerHTML = plans.length
        ? plans.map((w) => {
            const pct = Math.min(100, Math.round((w.current_day / Math.max(1, w.total_days)) * 100));
            const icoHtml = typeof window.bareBrandMarkHtml === "function"
              ? window.bareBrandMarkHtml(w.template_icon || w.platform, "wmp-inline-ico", true)
              : "";
            return `<tr>
              <td style="width:22%">
                <div style="font-weight:580;color:var(--text)">#${profileSeq(w.profile_id)} ${esc(w.profile_name)}</div>
                <div class="muted" style="font-size:11.5px">${esc(w.platform)}${w.account_username ? ` · ${esc(w.account_username)}` : ""}${w.proxy_country ? ` · ${esc(w.proxy_country)}` : ""}</div>
              </td>
              <td style="width:27%">
                <div style="display:flex;align-items:center;gap:6px;font-weight:550">
                  ${icoHtml}
                  <span>${esc(w.template_label)}</span>
                </div>
                <div class="muted" style="font-size:11.5px;margin-top:2px">${esc(w.niche_keywords || "推荐流自然浏览")} · ${w.daily_minutes} 分钟/次</div>
              </td>
              <td>
                <div class="wmp-prog-row">
                  <strong>第 ${w.current_day} / ${w.total_days} 天</strong>
                  <span class="wmp-prog-bar" aria-hidden="true"><span style="width:${pct}%"></span></span>
                  ${w.post_lock ? '<span class="ops-badge">冷启动禁发帖</span>' : ""}
                </div>
                <div class="muted" style="font-size:11.5px;margin-top:3px">${esc(w.progress_note || "")}</div>
              </td>
              <td style="text-align:right;white-space:nowrap">
                <button class="btn small primary" type="button" data-wmp-advance="${esc(w.id)}">执行一次</button>
                ${w.post_lock ? `<button class="btn small" type="button" data-wmp-lock="${esc(w.id)}" data-locked="1">解锁发帖</button>` : ""}
                <button class="btn small" type="button" data-wmp-del="${esc(w.id)}">移除</button>
              </td>
            </tr>`;
          }).join("")
        : `<tr><td colspan="4" class="panel-empty">暂无养号中的窗口，点击上方预置模版的「使用模版」即可添加</td></tr>`;
    }
  }

  function syncWarmupModalPreview() {
    if (!warmupDash || !$("wmTemplate") || !$("wmPhasePreview")) return;
    const tpl = (warmupDash.playbooks || []).find((p) => p.key === $("wmTemplate").value) || (warmupDash.playbooks || [])[0];
    if (tpl) {
      $("wmDailyMin").value = tpl.default_minutes || 12;
      $("wmStartDay").max = String(tpl.total_days || 14);
      if (tpl.default_keywords && $("wmKeywords") && !$("wmKeywords").value) {
        $("wmKeywords").value = tpl.default_keywords;
      }
      $("wmPhasePreview").innerHTML = (tpl.phases || []).map((ph) => `<div>· ${esc(ph)}</div>`).join("");
    }
  }

  function openWarmupCustomTplModal(editTpl = null) {
    $("warmupCustomTplForm")?.reset();
    if ($("warmupCustomTplTitle")) {
      $("warmupCustomTplTitle").textContent = editTpl ? "编辑自定义养号模版" : "新建自定义养号模版";
    }
    $("wctEditKey").value = editTpl ? editTpl.key : "";
    $("wctLabel").value = editTpl ? (editTpl.label || "") : "";
    $("wctIcon").value = editTpl ? (editTpl.icon || "custom") : "facebook";
    $("wctUrls").value = editTpl && Array.isArray(editTpl.target_urls) ? editTpl.target_urls.join("\n") : "";
    $("wctTotalDays").value = editTpl ? (editTpl.total_days || 7) : 7;
    $("wctColdDays").value = editTpl ? (editTpl.cold_start_days ?? 3) : 3;
    $("wctMinutes").value = editTpl ? (editTpl.default_minutes || 10) : 10;
    $("wctKeywords").value = editTpl ? (editTpl.default_keywords || "") : "";
    $("wctScrolls").value = editTpl ? (editTpl.scroll_steps || 3) : 3;
    $("wctSummary").value = editTpl ? (editTpl.summary || "") : "";
    openModal("warmupCustomTplMask", $("wctLabel"));
  }

  async function openWarmupEnrollModal(presetKey = "") {
    if (!warmupDash) await window.loadSocialWarmup();
    $("warmupEnrollForm").reset();
    if (presetKey && $("wmTemplate")) $("wmTemplate").value = presetKey;
    syncWarmupModalPreview();
    const sorted = (state.profiles || []).toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
    const eligible = sorted.filter((p) => !p.store_guard_enabled);
    $("wmProfileGrid").innerHTML = sorted.length
      ? sorted.map((p) => {
          const guarded = Boolean(p.store_guard_enabled);
          const autoCheck = !guarded && eligible.length === 1;
          return `<label class="pool-check-item${guarded ? " guarded" : ""}">
            <input type="checkbox" name="wmProfId" value="${esc(p.id)}" ${guarded ? "disabled" : ""}${autoCheck ? " checked" : ""}>
            <span>#${profileSeq(p.id)} ${esc(p.name)}${guarded ? " · 店铺" : ""}</span>
          </label>`;
        }).join("")
      : `<div class="muted" style="font-size:12px">请先创建一个浏览器窗口</div>`;
    openModal("warmupEnrollMask");
  }

  window.loadSocialWarmup = async function loadSocialWarmup() {
    try {
      warmupDash = await api("/social-ops/warmup");
      renderWarmupPage();
    } catch (err) { toast(err.message, true); }
  };

  $("wmpRefreshBtn")?.addEventListener("click", () => window.loadSocialWarmup());
  $("wmpCustomTplOpenBtn")?.addEventListener("click", () => openWarmupCustomTplModal());
  $("wmTemplate")?.addEventListener("change", syncWarmupModalPreview);
  $("wmpEnrollOpenBtn")?.addEventListener("click", () => openWarmupEnrollModal());

  $("warmupCustomTplForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const editKey = $("wctEditKey").value.trim();
    const btn = $("wctSaveBtn");
    if (btn) btn.disabled = true;
    try {
      const saved = await api(editKey ? `/social-ops/warmup/templates/${encodeURIComponent(editKey)}` : "/social-ops/warmup/templates", {
        method: editKey ? "PUT" : "POST",
        body: JSON.stringify({
          label: $("wctLabel").value.trim(),
          icon: $("wctIcon").value,
          target_urls: $("wctUrls").value,
          total_days: Number($("wctTotalDays").value) || 7,
          cold_start_days: Number($("wctColdDays").value ?? 3),
          default_minutes: Number($("wctMinutes").value) || 10,
          default_keywords: $("wctKeywords").value.trim(),
          scroll_steps: Number($("wctScrolls").value) || 3,
          summary: $("wctSummary").value.trim(),
        }),
      });
      closeModal("warmupCustomTplMask");
      await window.loadSocialWarmup();
      toast(editKey ? `已更新自定义模版：${saved.label}` : `已创建自定义模版：${saved.label}`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  $("warmupEnrollForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const pids = [...document.querySelectorAll('input[name="wmProfId"]:checked')].map((el) => el.value);
    if (!pids.length) {
      toast("请至少勾选 1 个窗口", true);
      return;
    }
    try {
      const res = await api("/social-ops/warmup", {
        method: "POST",
        body: JSON.stringify({
          profile_ids: pids,
          template_key: $("wmTemplate").value,
          niche_keywords: $("wmKeywords").value.trim(),
          daily_minutes: Number($("wmDailyMin").value) || 12,
          current_day: Number($("wmStartDay").value) || 1,
        }),
      });
      closeModal("warmupEnrollMask");
      toast(`已添加 ${res.enrolled_count} 个养号任务`);
      window.loadSocialWarmup();
    } catch (err) { toast(err.message, true); }
  });

  $("page-social-warmup")?.addEventListener("click", async (e) => {
    const openCustomBtn = e.target.closest("[data-open-custom-tpl]");
    if (openCustomBtn) {
      openWarmupCustomTplModal();
      return;
    }
    const editTplBtn = e.target.closest("[data-edit-tpl]");
    if (editTplBtn) {
      const hit = (warmupDash?.playbooks || []).find((x) => x.key === editTplBtn.dataset.editTpl);
      if (hit) openWarmupCustomTplModal(hit);
      return;
    }
    const delTplBtn = e.target.closest("[data-del-tpl]");
    if (delTplBtn) {
      try {
        await api(`/social-ops/warmup/templates/${encodeURIComponent(delTplBtn.dataset.delTpl)}`, { method: "DELETE" });
        toast("已删除自定义养号模版");
        window.loadSocialWarmup();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const tplBtn = e.target.closest("[data-use-tpl]");
    if (tplBtn) {
      openWarmupEnrollModal(tplBtn.dataset.useTpl);
      return;
    }
    const advBtn = e.target.closest("[data-wmp-advance]");
    if (advBtn) {
      const origText = advBtn.textContent;
      advBtn.disabled = true;
      advBtn.textContent = "执行中…";
      try {
        const res = await api(`/social-ops/warmup/${advBtn.dataset.wmpAdvance}/advance`, {
          method: "POST",
          body: JSON.stringify({ auto_launch_slice: true }),
        });
        toast(`已完成一次养号浏览（当前第 ${res.current_day}/${res.total_days} 天）`);
        window.loadSocialWarmup();
      } catch (err) {
        advBtn.disabled = false;
        advBtn.textContent = origText;
        toast(err.message, true);
      }
      return;
    }
    const lckBtn = e.target.closest("[data-wmp-lock]");
    if (lckBtn) {
      const nextLock = lckBtn.dataset.locked !== "1";
      try {
        await api(`/social-ops/warmup/${lckBtn.dataset.wmpLock}`, {
          method: "PATCH",
          body: JSON.stringify({ post_lock: nextLock }),
        });
        toast(nextLock ? "已开启冷启动禁发帖" : "已解锁正常发帖");
        window.loadSocialWarmup();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const delBtn = e.target.closest("[data-wmp-del]");
    if (delBtn) {
      try {
        await api(`/social-ops/warmup/${delBtn.dataset.wmpDel}`, { method: "DELETE" });
        window.loadSocialWarmup();
      } catch (err) { toast(err.message, true); }
    }
  });


  window.profileOptionsHtml = profileOptionsHtml;
  setTimeout(refreshSideMemSummary, 800);
  setInterval(refreshSideMemSummary, 15000);
})();
