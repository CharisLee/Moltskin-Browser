/* ============================================================================
 * 工作台模式切换器 · 智能内存池（时间片换出） · 社媒运营工作台（月历 / 数据检测 / 询盘雷达）
 * ============================================================================ */
(function initWorkspaceModesAndSocialOps() {
  const WS_MODES = {
    base: { label: "基础环境", sub: "指纹窗口、住宅代理池与加密保险箱", defaultPage: "windows" },
  };
  const SPECIAL_MODES = [];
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
  if (!SPECIAL_MODES.includes(defaultSpecialMode)) defaultSpecialMode = SPECIAL_MODES[0] || "";

  let currentWsMode = localStorage.getItem("moltskin.ws_mode") || "base";
  if (!WS_MODES[currentWsMode]) currentWsMode = "base";

  function syncSpecialSlotButton() {
    const switcher = $("wsModeSwitcher");
    if (switcher) switcher.hidden = SPECIAL_MODES.length === 0;
    const slotBtn = $("wsSpecialSlotBtn");
    if (!slotBtn) return;
    const meta = WS_MODES[defaultSpecialMode] || WS_MODES[SPECIAL_MODES[0]];
    if (!meta) {
      slotBtn.hidden = true;
      return;
    }
    slotBtn.hidden = false;
    slotBtn.dataset.wsPick = defaultSpecialMode || SPECIAL_MODES[0];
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
    if (EXT_PAGE_TO_MODE.has(page)) {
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

  window.profileOptionsHtml = profileOptionsHtml;
  window.fmtCompact = fmtCompact;
  setTimeout(refreshSideMemSummary, 800);
  setInterval(refreshSideMemSummary, 15000);
})();

/* ============================================================================
 * 角色窗口页：数据采集 · 采集窗口（全局唯一）  /  社媒运营 · 账号窗口
 * 表格直接复用「管理指纹窗口」的行渲染（rowHtml）与行内操作（handleProfileAction），外观与功能保持一致。
 * ============================================================================ */
(function initRoleWindowPages() {
  const SOCIAL_OPS_KEYS = [
    "x", "tiktok", "instagram", "facebook", "reddit", "youtube", "discord", "linkedin", "telegram", "pinterest",
    "xiaohongshu", "douyin", "bilibili", "threads",
    "gmail", "outlook", "protonmail", "yahoo", "email",
  ];

  const platformsOf = (p) => (typeof parseProfilePlatforms === "function" ? parseProfilePlatforms(p) : []);
  const isSocialOps = (p) => profileModulesOf(p).includes("social");
  const isOpsWindow = (p) => platformsOf(p).length > 0 || Boolean(p.account_username);

  /** 与「管理指纹窗口」相同的列（去掉勾选、排序与所属模块列——细分模块页本身已按所属模块筛选）。 */
  function roleThead(actionWidth) {
    const c = state.columns;
    return `
      ${c.sequence ? '<th style="--column-width:56px">序号</th>' : ""}
      <th style="--column-width:355px">窗口名称</th>
      ${c.last_opened ? '<th style="--column-width:160px">最近打开时间</th>' : ""}
      ${c.proxy ? '<th style="--column-width:230px">代理 IP</th>' : ""}
      ${c.remark ? '<th style="--column-width:120px">备注</th>' : ""}
      ${c.created ? '<th style="--column-width:110px">创建时间</th>' : ""}
      ${c.config ? '<th style="--column-width:190px">配置</th>' : ""}
      ${c.browser_version ? '<th style="--column-width:130px">上次启动版本</th>' : ""}
      <th class="col-actions" style="--column-width:${actionWidth}px">操作</th>`;
  }

  function roleRow(p, actionCellHtml) {
    const prevGroup = state.columns.group;
    state.columns.group = false;
    let html;
    try {
      html = rowHtml(p, 0).replace(/<td(?:\s+class="col-select")?><input type="checkbox"[\s\S]*?<\/td>/, "");
    } finally {
      state.columns.group = prevGroup;
    }
    if (actionCellHtml) {
      html = html.replace(/<td class="col-actions">[\s\S]*?<\/td>\s*<\/tr>/, `<td class="col-actions"><div class="action-cell">${actionCellHtml}</div></td></tr>`);
    }
    return html;
  }

  /* ---------------- 采集窗口：每个窗口一个采集权限 ---------------- */
  let collect = null;
  const POLICY_LABEL = {
    default: "作为默认且允许完全使用",
    ask: "使用前询问",
    allow: "允许完全使用",
    deny: "拒绝作为采集窗口",
  };

  function policySelect(p) {
    const cand = collect?.candidates?.find((c) => c.id === p.id);
    const cur = cand?.is_default ? "default" : (cand?.policy || "ask");
    const opts = Object.entries(POLICY_LABEL).map(([k, v]) => `<option value="${k}" ${k === cur ? "selected" : ""}>${v}</option>`).join("");
    return `<select class="select pick-select policy-${cur}" data-sw-policy="${esc(p.id)}" data-sw-ops="${isOpsWindow(p) ? "1" : ""}" data-sw-prev="${cur}" aria-label="采集权限">${opts}</select>`;
  }

  function renderCollect() {
    if (!collect || !$("swRows")) return;
    const create = $("swCreateBtn");
    const shared = collect.candidates.find((c) => c.name === collect.shared_name);
    if (create) {
      create.querySelector("span").textContent = shared ? `「${collect.shared_name}」设为允许完全使用` : `恢复默认「${collect.shared_name}」窗口`;
      create.hidden = Boolean(shared && shared.policy === "allow");
    }
    const candMap = new Map((collect.candidates || []).map((c) => [c.id, c]));
    const allList = state.profiles
      .filter((p) => candMap.has(p.id))
      .sort((a, b) => Number(profileSeq(a.id)) - Number(profileSeq(b.id)));
    const defaultProf = allList.find((p) => candMap.get(p.id)?.is_default) || null;
    const otherList = defaultProf ? allList.filter((p) => p.id !== defaultProf.id) : allList;

    const hero = $("swDefaultCard");
    if (hero) {
      if (defaultProf) {
        const isClean = Boolean(candMap.get(defaultProf.id)?.is_default_clean);
        const opens = Number(defaultProf.open_count || 0);
        const lastUsed = defaultProf.last_opened_at ? relTime(defaultProf.last_opened_at) : "尚未使用";
        hero.hidden = false;
        hero.innerHTML = `
          <div class="card rw-card sw-default-card">
            <div class="rw-toolbar">
              <strong>默认采集窗口</strong>
              <span class="sw-default-badge">${isClean ? "默认免登录" : "优先调用"}</span>
              <span class="muted sw-default-sub">${isClean ? "无需账号密码 · AI 助手与采集接口优先直接调用" : "优先在此窗口直接调用数据采集，不再询问"}</span>
              <span class="muted" style="margin-left:auto;font-size:12px">打开 ${opens} 次 · ${esc(lastUsed)}</span>
            </div>
            <div class="list-scroll">
              <table class="grid rw-table">
                <caption class="sr-only">默认采集窗口</caption>
                <thead><tr>${roleThead(360)}</tr></thead>
                <tbody>${roleRow(defaultProf, `${policySelect(defaultProf)}${openBtn(defaultProf)}<button class="icon-btn" data-menu="${esc(defaultProf.id)}" aria-label="更多操作">${icon("more")}</button>`)}</tbody>
              </table>
            </div>
          </div>`;
      } else {
        hero.hidden = true;
        hero.replaceChildren();
      }
    }

    const allowN = collect.candidates.filter((c) => c.policy === "allow").length;
    const denyN = collect.candidates.filter((c) => c.policy === "deny").length;
    if ($("swListTitle")) $("swListTitle").textContent = defaultProf ? "其他可选窗口" : "可选窗口";
    $("swCount").textContent = `共 ${allList.length} 个窗口 · 允许 ${allowN} · 拒绝 ${denyN}`;
    $("swHead").innerHTML = roleThead(360);
    $("swRows").innerHTML = otherList.length
      ? otherList.map((p) => roleRow(p, `${policySelect(p)}${openBtn(p)}<button class="icon-btn" data-menu="${p.id}" aria-label="更多操作">${icon("more")}</button>`)).join("")
      : `<tr><td colspan="9" class="panel-empty">${defaultProf ? "暂无其他采集窗口；可点右上角「新建采集窗口」添加更多备用窗口" : "还没有可用窗口，点右上角新建采集窗口"}</td></tr>`;
  }

  window.loadScraperWindows = async function loadScraperWindows() {
    try {
      collect = await api("/scraper-ops/collect-window");
      renderCollect();
    } catch (err) {
      toast(err.message || "加载采集窗口失败", true);
    }
  };

  async function saveCollect(body, okMsg) {
    try {
      collect = await api("/scraper-ops/collect-window", { method: "PUT", body: JSON.stringify(body) });
      if (body.create_shared && typeof refresh === "function") await refresh({ silent: true });
      renderCollect();
      if (okMsg) toast(okMsg);
    } catch (err) {
      toast(err.message || "保存失败", true);
      renderCollect();
    }
  }

  $("swNewBtn")?.addEventListener("click", () => {
    openProfileModal();
    if (typeof renderModuleCheckboxes === "function") renderModuleCheckboxes("fModule", ["scraper"]);
  });
  $("swCreateBtn")?.addEventListener("click", () => saveCollect({ create_shared: true }, "「数据采集」窗口已设为允许完全使用"));
  $("swManageBtn")?.addEventListener("click", () => go("windows"));
  const handleSwPolicyChange = (e) => {
    const sel = e.target.closest("[data-sw-policy]");
    if (!sel) return;
    const policy = sel.value;
    if ((policy === "allow" || policy === "default") && sel.dataset.swOps && !confirm("这是绑定了社媒账号的运营号窗口。设为允许后，助手采集时会直接使用它已登录的账号，不再询问，可能增加账号风控风险。确定吗？")) {
      sel.value = sel.dataset.swPrev || "ask";
      return;
    }
    saveCollect({ profile_id: sel.dataset.swPolicy, policy }, `已设为「${POLICY_LABEL[policy]}」`);
  };
  $("swRows")?.addEventListener("change", handleSwPolicyChange);
  $("swRows")?.addEventListener("click", handleProfileAction);
  $("swDefaultCard")?.addEventListener("change", handleSwPolicyChange);
  $("swDefaultCard")?.addEventListener("click", (e) => {
    const seg = e.target.closest("[data-sw-seg]");
    if (seg) {
      const policy = seg.dataset.swSeg;
      if (seg.classList.contains("active")) return;
      saveCollect({ profile_id: seg.dataset.id, policy }, `已设为「${POLICY_LABEL[policy]}」`);
      return;
    }
    handleProfileAction(e);
  });
  {
    const heroBox = $("swDefaultCard");
    let heroBlocked = false;
    heroBox?.addEventListener("pointerdown", (e) => {
      heroBlocked = Boolean(e.target.closest("input, button, a, select, textarea"));
    });
    heroBox?.addEventListener("dragstart", (e) => {
      const card = e.target.closest("tr[data-profile-id]");
      if (!card || heroBlocked || !e.dataTransfer) {
        if (heroBlocked) e.preventDefault();
        return;
      }
      const pid = card.dataset.profileId;
      e.dataTransfer.effectAllowed = "copy";
      e.dataTransfer.setData("text/plain", pid);
      e.dataTransfer.setData("application/x-moltskin-agent-drop", JSON.stringify({ type: "profile", id: pid }));
    });
    heroBox?.addEventListener("dragend", () => { heroBlocked = false; });
  }

  /* ---------------- 社媒运营账号窗口 ---------------- */
  function renderSocialAccounts() {
    if (!$("saRows")) return;
    const all = state.profiles.filter(isSocialOps);
    const platSel = $("saPlatFilter");
    if (platSel) {
      const keep = platSel.value || "all";
      const keys = SOCIAL_OPS_KEYS.filter((k) => all.some((p) => platformsOf(p).includes(k)));
      platSel.innerHTML = `<option value="all">全部平台</option>` + keys.map((k) => `<option value="${esc(k)}">${esc(SOCIAL_META[k]?.label || k)}</option>`).join("");
      platSel.value = keys.includes(keep) ? keep : "all";
    }
    const plat = platSel?.value || "all";
    const st = $("saStateFilter")?.value || "all";
    const rows = all
      .filter((p) => {
        if (plat !== "all" && !platformsOf(p).includes(plat)) return false;
        if (st === "running") return p.status === "running";
        if (st === "idle") return p.status !== "running";
        if (st === "nocred") return !p.has_account_password;
        return true;
      })
      .sort((a, b) => Number(profileSeq(a.id)) - Number(profileSeq(b.id)));
    const nav = $("navSocialAccounts");
    if (nav) { nav.textContent = String(all.length); nav.hidden = !all.length; }
    $("saCount").textContent = `共 ${rows.length} 个账号窗口${rows.length !== all.length ? ` / ${all.length}` : ""}`;
    $("saHead").innerHTML = roleThead(176);
    $("saRows").innerHTML = rows.length
      ? rows.map((p) => roleRow(p)).join("")
      : `<tr><td colspan="9" class="panel-empty">${all.length ? "没有匹配的账号窗口" : "还没有绑定社媒账号的窗口。点右上角「新建账号窗口」，在「社媒与账号」里选择平台并填写账号"}</td></tr>`;
  }

  window.loadSocialAccountWindows = renderSocialAccounts;

  $("saNewBtn")?.addEventListener("click", () => openProfileModal(null, { section: "profileSocial" }));
  $("saPlatFilter")?.addEventListener("change", renderSocialAccounts);
  $("saStateFilter")?.addEventListener("change", renderSocialAccounts);
  $("saRows")?.addEventListener("click", handleProfileAction);

  /* 社媒运营账号窗口 / 采集窗口也支持直接拖入右侧 AI 对话引用 */
  for (const tbId of ["saRows", "swRows"]) {
    const tb = $(tbId);
    if (!tb) continue;
    let blocked = false;
    tb.addEventListener("pointerdown", (e) => {
      blocked = Boolean(e.target.closest("input, button, a, select, textarea"));
    });
    tb.addEventListener("dragstart", (e) => {
      const tr = e.target.closest("tr[data-profile-id]");
      if (!tr || blocked || !e.dataTransfer) {
        if (blocked) e.preventDefault();
        return;
      }
      const pid = tr.dataset.profileId;
      e.dataTransfer.effectAllowed = "copy";
      e.dataTransfer.setData("text/plain", pid);
      e.dataTransfer.setData("application/x-moltskin-agent-drop", JSON.stringify({ type: "profile", id: pid }));
    });
    tb.addEventListener("dragend", () => { blocked = false; });
  }

  /* 「管理指纹窗口」刷新列表时，同步刷新这两页（启动 / 关闭 / 改设置后立即生效） */
  const baseRenderList = renderList;
  renderList = function renderListWithRolePages(...args) {
    const out = baseRenderList.apply(this, args);
    try {
      if (state.page === "social-accounts") renderSocialAccounts();
      else if (state.page === "scraper-windows") renderCollect();
      else { const nav = $("navSocialAccounts"); if (nav) { const n = state.profiles.filter(isSocialOps).length; nav.textContent = String(n); nav.hidden = !n; } }
    } catch (_) { /* role pages must never break the windows list */ }
    return out;
  };

  /* 直接以 #/scraper-windows 等地址打开页面时，core.js 的首次路由早于本脚本，这里补一次加载 */
  if (state.page === "scraper-windows") window.loadScraperWindows();
  else if (state.page === "social-accounts") renderSocialAccounts();
})();
