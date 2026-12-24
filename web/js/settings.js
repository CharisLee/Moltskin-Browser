/* ---------------- 日志 ---------------- */
const LOG_TOOL_LABELS = {
  snapshot_page: "页面快照",
  navigate_page: "打开网页",
  list_profiles: "读取窗口列表",
  launch_profile: "启动窗口",
  stop_profile: "关闭窗口",
  click_element: "点击元素",
  fill_input: "填写表单",
  arrange_windows: "排列窗口",
  check_proxies: "检测代理",
};
const LOG_LAYOUT_LABELS = {
  grid: "网格平铺",
  cascade: "层叠排列",
  horizontal: "横向平铺",
  vertical: "纵向平铺",
};

function resolveLogTarget(targetId) {
  if (!targetId) return '<span class="log-target-id">—</span>';
  const prof = (state.profiles || []).find((p) => p.id === targetId);
  if (prof) {
    return `<span class="log-target" title="${esc(targetId)}"><span class="log-target-name">${esc(prof.name)}</span></span>`;
  }
  const px = (state.proxies || []).find((p) => p.id === targetId);
  if (px) {
    return `<span class="log-target" title="${esc(targetId)}"><span class="log-target-name">${esc(px.name || px.host)}</span></span>`;
  }
  const grp = (state.groups || []).find((g) => g.id === targetId);
  if (grp) {
    return `<span class="log-target" title="${esc(targetId)}"><span class="log-target-name">${esc(grp.name)}</span></span>`;
  }
  if (targetId.startsWith("vt_")) {
    return `<span class="log-target" title="${esc(targetId)}"><span class="log-target-id">凭证 #${esc(targetId.slice(3, 9))}</span></span>`;
  }
  return `<span class="log-target-id" title="${esc(targetId)}">${esc(targetId)}</span>`;
}

function logDotClass(action, parsed) {
  if (parsed && parsed.ok === false) return "err";
  if (/(delete|purge|trash|crashed|error|fail)/i.test(action)) return "err";
  if (/(create|launch|start|restore|install|warmup)/i.test(action)) return "ok";
  if (/(reveal|assign|reset|stop|reap)/i.test(action)) return "warn";
  return "";
}

function formatLogDetailChips(rawDetail) {
  if (!rawDetail) return '<span class="log-target-id">—</span>';
  let parsed = null;
  try {
    parsed = JSON.parse(rawDetail);
  } catch (_) {
    return `<div class="log-chips"><span class="log-chip">${esc(rawDetail)}</span></div>`;
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return `<div class="log-chips"><span class="log-chip">${esc(String(parsed ?? ""))}</span></div>`;
  }
  const chips = [];
  if (typeof parsed.ok === "boolean") {
    chips.push(`<span class="log-chip ${parsed.ok ? "ok" : "err"}">${parsed.ok ? "成功" : "失败"}</span>`);
  }
  if (parsed.title) {
    chips.push(`<span class="log-chip strong" title="${esc(parsed.title)}">${esc(parsed.title)}</span>`);
  }
  if (parsed.name) {
    chips.push(`<span class="log-chip strong" title="${esc(parsed.name)}">${esc(parsed.name)}</span>`);
  }
  if (parsed.tool) {
    const tl = LOG_TOOL_LABELS[parsed.tool] || parsed.tool;
    chips.push(`<span class="log-chip" title="${esc(parsed.tool)}">${esc(tl)}</span>`);
  }
  if (parsed.layout) {
    chips.push(`<span class="log-chip">${esc(LOG_LAYOUT_LABELS[parsed.layout] || parsed.layout)}</span>`);
  }
  if (parsed.count != null) {
    chips.push(`<span class="log-chip">${esc(parsed.count)} 项</span>`);
  }
  if (parsed.mode) {
    chips.push(`<span class="log-chip">${esc(parsed.mode === "pool" ? "代理池分配" : parsed.mode)}</span>`);
  }
  if (parsed.proxy_id) {
    const px = (state.proxies || []).find((p) => p.id === parsed.proxy_id);
    chips.push(`<span class="log-chip">${esc(px ? (px.name || px.host) : `#${String(parsed.proxy_id).slice(3, 9)}`)}</span>`);
  }
  if (parsed.session_id) {
    chips.push(`<span class="log-chip mono" title="${esc(parsed.session_id)}">会话 #${esc(String(parsed.session_id).slice(3, 9))}</span>`);
  }
  const handled = new Set(["ok", "title", "name", "tool", "layout", "count", "mode", "proxy_id", "session_id"]);
  Object.entries(parsed).forEach(([k, v]) => {
    if (handled.has(k)) return;
    const str = Array.isArray(v) ? v.filter(Boolean).join(", ") : (v == null ? "" : String(v).trim());
    if (!str) return;
    chips.push(`<span class="log-chip" title="${esc(k + ": " + str)}">${esc(k)}: ${esc(str)}</span>`);
  });
  return chips.length ? `<div class="log-chips">${chips.join("")}</div>` : '<span class="log-target-id">—</span>';
}

async function loadLogs() {
  try {
    const params = new URLSearchParams({ page: state.logs.page, page_size: state.logs.pageSize });
    if (state.logs.action) params.set("action", state.logs.action);
    const res = await fetch(`/api/v1/logs?${params}`, { headers: { Authorization: "Bearer " + TOKEN } });
    const body = await res.json();
    state.logs.total = Number(res.headers.get("X-Total-Count") || 0);
    const rows = body?.data || [];
    $("logEmpty").style.display = rows.length ? "none" : "block";
    $("logRows").innerHTML = rows.map((l) => `<tr>
        <td class="log-time">${fmtTime(l.created_at)}</td>
        <td><span class="log-act" title="${esc(l.action)}"><span class="log-act-txt">${esc(actionLabel(l.action))}</span></span></td>
        <td>${resolveLogTarget(l.target_id)}</td>
        <td>${formatLogDetailChips(l.detail)}</td>
      </tr>`).join("");
    const totalPages = Math.max(1, Math.ceil(state.logs.total / state.logs.pageSize));
    $("logTotal").textContent = `共 ${state.logs.total} 条`;
    syncPager($("logPager"), state.logs.page, totalPages, "data-logpage", state.logs.pageSize);
  } catch (err) {
    toast(err.message, true);
  }
}
$("logPager").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-logpage]");
  if (!btn || btn.disabled || !$("logPager").contains(btn)) return;
  const nextPage = Number(btn.dataset.logpage);
  if (!Number.isFinite(nextPage) || nextPage < 1) return;
  state.logs.page = nextPage;
  loadLogs();
});
$("refreshLogs").onclick = loadLogs;
$("logAction").addEventListener("change", (e) => {
  state.logs.action = e.target.value;
  state.logs.page = 1;
  loadLogs();
});
$("logFilterPills")?.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-log-filter]");
  if (!btn) return;
  const val = btn.getAttribute("data-log-filter") || "";
  state.logs.action = val;
  state.logs.page = 1;
  if ($("logAction")) $("logAction").value = val;
  document.querySelectorAll("#logFilterPills [data-log-filter]").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  loadLogs();
});

/* ---------------- 设置 ---------------- */
let settingsCache = null;
function syncSettingSwitches() {
  document.querySelectorAll(".st-switch[data-bind-select]").forEach((btn) => {
    const sel = $(btn.getAttribute("data-bind-select"));
    if (sel) btn.setAttribute("aria-checked", sel.value === "true" ? "true" : "false");
  });
}
document.addEventListener("click", (ev) => {
  const sw = ev.target && ev.target.closest && ev.target.closest(".st-switch[data-bind-select]");
  if (sw) {
    const sel = $(sw.getAttribute("data-bind-select"));
    if (!sel) return;
    const next = sel.value !== "true";
    sel.value = next ? "true" : "false";
    sw.setAttribute("aria-checked", next ? "true" : "false");
    return;
  }
  const modeCard = ev.target && ev.target.closest && ev.target.closest("#sAgentModeCards .ai-mode-card[data-ai-mode]");
  if (modeCard) {
    const val = modeCard.getAttribute("data-ai-mode");
    const sel = $("sAgentDefaultMode");
    if (sel && val) sel.value = val;
    document.querySelectorAll("#sAgentModeCards .ai-mode-card").forEach((c) => {
      const on = c === modeCard;
      c.classList.toggle("active", on);
      c.setAttribute("aria-checked", on ? "true" : "false");
    });
    return;
  }
  const eyeBtn = ev.target && ev.target.closest && ev.target.closest("#sDeepseekKeyToggle");
  if (eyeBtn) {
    const inp = $("sDeepseekKey");
    if (inp) inp.type = inp.type === "password" ? "text" : "password";
  }
});

function syncBgResidentUi(enabled) {
  const on = enabled !== false;
  document.querySelectorAll("#sBgResidentSeg [data-bg-resident]").forEach((btn) => {
    const active = (btn.dataset.bgResident === "true") === on;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-checked", String(active));
  });
}

$("sBgResidentSeg")?.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-bg-resident]");
  if (!btn) return;
  const enabled = btn.dataset.bgResident === "true";
  syncBgResidentUi(enabled);
  try {
    await api("/settings", { method: "PUT", body: JSON.stringify({ background_resident: enabled }) });
    if (settingsCache) settingsCache.background_resident = enabled;
    toast(enabled
      ? "已开启常态驻留后台（关闭面板后保留菜单栏与定时服务）"
      : "已关闭常态驻留（关闭面板且无运行窗口时自动彻底退出并清理后台进程）");
  } catch (err) {
    toast(err.message || "保存失败", true);
  }
});

function syncQuitOnCloseUi(enabled) {
  const on = enabled !== false;
  document.querySelectorAll("#sQuitOnCloseSeg [data-quit-on-close]").forEach((btn) => {
    const active = (btn.dataset.quitOnClose === "true") === on;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-checked", String(active));
  });
}

$("sQuitOnCloseSeg")?.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-quit-on-close]");
  if (!btn) return;
  const enabled = btn.dataset.quitOnClose === "true";
  syncQuitOnCloseUi(enabled);
  try {
    await api("/settings", { method: "PUT", body: JSON.stringify({ quit_on_last_window_close: enabled }) });
    if (settingsCache) settingsCache.quit_on_last_window_close = enabled;
    toast(enabled
      ? "已开启关闭最后窗口自动退出环境进程"
      : "已改为保留后台进程（macOS 原生行为，需 Cmd+Q 或面板停止）");
  } catch (err) {
    toast(err.message || "保存失败", true);
  }
});

async function loadSettings() {
  try {
    const [s, engine] = await Promise.all([api("/settings"), api("/engine")]);
    state.engine = engine;
    settingsCache = s;
    $("sMax").value = s.max_concurrent;
    $("sHeadless").value = String(s.headless);
    $("sManager").value = String(s.open_manager_on_launch);
    syncBgResidentUi(s.background_resident !== false);
    syncQuitOnCloseUi(s.quit_on_last_window_close !== false);
    $("sProfileLimit").value = s.profile_limit ?? 200;
    $("sDailyLimit").value = s.daily_open_limit ?? 20000;
    $("sProxyUrl").value = s.proxy_check_url;
    $("sProxyHealth").value = s.proxy_health_check_minutes ?? 30;
    $("sRequireProxy").value = String(s.require_proxy_ok ?? false);
    if ($("sDirectIpProbe")) $("sDirectIpProbe").value = String(s.direct_ip_probe_enabled !== false);
    state.directIpProbeEnabled = s.direct_ip_probe_enabled !== false;
    if ($("sProxyRelayMode")) $("sProxyRelayMode").value = s.proxy_relay_mode || "auto";
    syncProxyRelayStatusUi(s.system_proxy_url || null);
    $("sPortScan").value = String(s.port_scan_protection ?? true);
    $("sPortScanAllow").value = s.port_scan_allowlist ?? "";
    if ($("sWidevineMode")) $("sWidevineMode").value = s.widevine_cdm_mode || "auto";
    if ($("sWidevinePath")) $("sWidevinePath").value = s.widevine_cdm_path || "";
    syncWidevineUi(s.widevine_status || null);
    $("dataDir").textContent = s.data_dir || "data/";
    syncSettingSwitches();
    renderEngine(engine);
    hydrateProfileDefaultsForm(s.profile_defaults || {}, engine);
    loadUpdateStatus();
    loadKernels();
    loadAgentSkills();
    loadBitbrowserCompatStatus();
  } catch (err) {
    toast(err.message, true);
  }
}

let kernelsPollTimer = null;

function renderKernelsList(data) {
  const box = $("kernelsList");
  if (!box) return;
  const items = Array.isArray(data?.kernels) ? data.kernels : [];
  if (!items.length) {
    box.innerHTML = `<div class="st-row-desc">暂无可用内核信息</div>`;
    return;
  }
  let hasBusy = false;
  box.innerHTML = items.map(k => {
    const task = k.task || null;
    const busy = task && ["downloading", "verifying", "extracting"].includes(task.state);
    if (busy) hasBusy = true;
    const label = (window.__moltskinLang === "en" ? k.channel_label : k.channel_label_zh) || k.channel_label;
    const desc = (window.__moltskinLang === "en" ? k.description : k.description_zh) || k.description || "";

    const dotClass = busy ? "busy" : (task && task.state === "failed" ? "err" : (k.installed ? "ok" : ""));
    const defaultTag = k.is_default ? `<span class="st-rec-pill">默认</span>` : "";

    const metaParts = [];
    if (desc) metaParts.push(esc(desc));
    if (k.installed && k.capabilities_count > 0) metaParts.push(`${k.capabilities_count} 项原生能力`);
    if (k.installed && !k.is_default && k.installed_size_mb > 0) metaParts.push(`${k.installed_size_mb} MB`);
    if (!k.installed && k.download_available && k.download_size_mb > 0) metaParts.push(`约 ${k.download_size_mb} MB`);
    if (k.profiles_count > 0) metaParts.push(`${k.profiles_count} 个环境使用`);

    let actionHtml = "";
    if (k.is_default) {
      actionHtml = `<span class="km-state ok">已内置</span>`;
    } else if (busy) {
      const stateMap = { downloading: `下载中 ${task.progress_pct || 0}%`, verifying: "校验中…", extracting: "解压中…" };
      actionHtml = `<span class="km-state">${esc(stateMap[task.state] || "处理中…")}</span>`;
    } else if (!k.installed && k.download_available) {
      actionHtml = `<button class="btn small primary" type="button" data-kernel-install="${esc(k.version)}">下载安装</button>`;
    } else if (k.can_uninstall) {
      const dis = k.running_count > 0 ? "disabled title='请先关闭使用该内核的窗口'" : "";
      actionHtml = `<span class="km-state ok">已安装</span><button class="btn small" type="button" ${dis} data-kernel-uninstall="${esc(k.version)}">卸载</button>`;
    } else if (k.installed) {
      actionHtml = `<span class="km-state ok">已安装</span>`;
    } else {
      actionHtml = `<span class="km-state">待发布</span>`;
    }

    let progressBar = "";
    if (busy) {
      const pct = Math.max(4, Math.min(100, Number(task.progress_pct || 0)));
      const dlMb = task.downloaded_bytes ? `${(task.downloaded_bytes / (1024 * 1024)).toFixed(1)} MB` : "";
      const totMb = task.total_bytes ? ` / ${(task.total_bytes / (1024 * 1024)).toFixed(1)} MB` : "";
      progressBar = `
        <div class="km-prog">
          <div class="km-prog-track"><div class="km-prog-fill" style="width:${pct}%"></div></div>
          ${dlMb ? `<div class="km-prog-meta mono">${dlMb}${totMb}</div>` : ""}
        </div>`;
    }

    const errLine = (task && task.state === "failed" && task.error)
      ? `<div class="km-state err" style="margin-top:4px;font-weight:400">${esc(task.error)}</div>`
      : "";

    return `
      <div class="km-row">
        <div class="km-main">
          <span class="km-dot ${dotClass}" aria-hidden="true"></span>
          <div class="km-info">
            <div class="km-title">
              <span class="km-ver mono">Chromium ${esc(k.version)}</span>
              <span class="km-channel">${esc(label)}</span>
              ${defaultTag}
            </div>
            <div class="km-desc">${metaParts.join(" · ")}</div>
            ${progressBar}
            ${errLine}
          </div>
        </div>
        <div class="km-act">${actionHtml}</div>
      </div>`;
  }).join("");

  if (kernelsPollTimer) {
    clearTimeout(kernelsPollTimer);
    kernelsPollTimer = null;
  }
  if (hasBusy) {
    kernelsPollTimer = setTimeout(() => loadKernels(true), 1200);
  }
}

async function loadKernels(silent = false) {
  try {
    const data = await api("/kernels");
    renderKernelsList(data);
    if (silent) {
      const engine = await api("/engine");
      renderEngine(engine);
    }
  } catch (err) {
    if (!silent) toast(err.message, true);
  }
}

async function installKernelVersion(version) {
  try {
    await api("/kernels/install", { method: "POST", body: JSON.stringify({ version }) });
    toast(`开始下载安装 Chromium ${version}`);
    loadKernels(true);
  } catch (err) {
    toast(err.message, true);
  }
}

async function uninstallKernelVersion(version) {
  if (!confirm(`确认卸载扩展内核 Chromium ${version}？不会删除任何浏览器环境数据。`)) return;
  try {
    await api(`/kernels/${encodeURIComponent(version)}`, { method: "DELETE" });
    toast(`已卸载 Chromium ${version}`);
    await loadKernels(true);
  } catch (err) {
    toast(err.message, true);
  }
}

if ($("refreshKernelsBtn")) {
  $("refreshKernelsBtn").addEventListener("click", () => loadKernels(false));
}

function renderAgentSkillsList(data) {
  const box = $("agentSkillsList");
  if (!box) return;
  const agents = Array.isArray(data?.agents) ? data.agents : [];
  if (!agents.length) {
    box.innerHTML = `<div class="st-row-desc">暂无可检测的外部 Agent</div>`;
    return;
  }
  box.innerHTML = agents.map(a => {
    const dotClass = a.installed ? "ok" : "";
    const statusText = a.installed
      ? `<span class="km-state ok">已接入</span>`
      : `<button class="btn small" type="button" data-agent-skill-install="${esc(a.id)}">安装</button>`;
    const hint = a.detected ? "已检测到本机配置目录" : "未检测到配置目录（点击安装会自动创建）";
    return `
      <div class="km-row">
        <div class="km-main">
          <span class="km-dot ${dotClass}" aria-hidden="true"></span>
          <div class="km-info">
            <div class="km-title">
              <span class="km-ver">${esc(a.name)}</span>
              <span class="km-channel">${esc(hint)}</span>
            </div>
            <div class="km-desc mono">${esc(a.skill_path || "")}</div>
          </div>
        </div>
        <div class="km-act">${statusText}</div>
      </div>`;
  }).join("");
}

document.addEventListener("click", (ev) => {
  const target = ev.target && ev.target.closest ? ev.target : null;
  if (!target) return;
  const instK = target.closest("[data-kernel-install]");
  if (instK) { installKernelVersion(instK.dataset.kernelInstall); return; }
  const uninstK = target.closest("[data-kernel-uninstall]");
  if (uninstK) { uninstallKernelVersion(uninstK.dataset.kernelUninstall); return; }
  const instA = target.closest("[data-agent-skill-install]");
  if (instA) { installAgentSkills([instA.dataset.agentSkillInstall]); }
});

async function loadAgentSkills(silent = true) {
  try {
    const data = await api("/agent-skills");
    renderAgentSkillsList(data);
  } catch (err) {
    if (!silent) toast(err.message, true);
  }
}

async function installAgentSkills(targets = null) {
  try {
    const payload = targets ? { targets } : {};
    const data = await api("/agent-skills/install", { method: "POST", body: JSON.stringify(payload) });
    renderAgentSkillsList(data);
    toast(targets ? `已安装 ${targets.join(", ")} Skill` : "已为本机外部 AI Agent 安装 moltskin-browser Skill");
  } catch (err) {
    toast(err.message, true);
  }
}

if ($("installAllAgentSkillsBtn")) {
  $("installAllAgentSkillsBtn").addEventListener("click", () => installAgentSkills(null));
}

let updatePollTimer = null;

function formatUpdateBytes(bytes) {
  const n = Number(bytes || 0);
  if (n <= 0) return "";
  return `${Math.max(1, Math.round(n / (1024 * 1024)))} MB`;
}

function renderUpdateView(statusData, checkData) {
  if (statusData?.current_version) {
    syncServerVersion(statusData.current_version);
  }
  const check = checkData || statusData?.last_check || null;
  const job = statusData?.job || null;
  const tagEl = $("updStatusTag");
  const descEl = $("updDescText");
  const installBtn = $("updInstallBtn");
  const linkEl = $("updReleaseLink");
  const notesEl = $("updNotesBox");
  const progWrap = $("updProgressWrap");
  const progFill = $("updProgressFill");
  const progMsg = $("updProgressMsg");

  const busy = job && ["downloading", "verifying", "applying"].includes(job.state);
  $("updCheckBtn").disabled = Boolean(busy);

  if (check) {
    if (check.html_url) linkEl.href = check.html_url;
    if (check.has_update) {
      const sz = formatUpdateBytes(check.asset_size);
      tagEl.hidden = false;
      tagEl.className = "upd-status-tag has-update";
      tagEl.textContent = `可升级至 v${check.latest_version}`;
      descEl.textContent = `发现新版本 v${check.latest_version}${sz ? `（${sz}）` : ""}。升级仅替换客户端程序，全部浏览器窗口、Cookie 登录态与本地配置 100% 保留。`;
      installBtn.hidden = false;
      installBtn.disabled = Boolean(busy);
      installBtn.textContent = check.can_auto_install ? "一键下载并安装" : "下载新版本安装包";
      linkEl.hidden = false;
      if (check.notes_summary) {
        notesEl.hidden = false;
        notesEl.textContent = check.notes_summary;
      } else {
        notesEl.hidden = true;
      }
    } else if (check.channel_isolated) {
      tagEl.hidden = false;
      tagEl.className = "upd-status-tag";
      tagEl.textContent = "独立更新通道";
      descEl.textContent = check.message || "当前为带扩展的定制版本，已屏蔽公开开源版更新以防覆盖扩展。";
      installBtn.hidden = true;
      linkEl.hidden = true;
      notesEl.hidden = true;
    } else {
      tagEl.hidden = false;
      tagEl.className = "upd-status-tag";
      tagEl.textContent = "已是最新版本";
      descEl.textContent = "当前运行版本已是最新发行版；所有窗口指纹、Cookie 登录态与代理数据均独立存储于本地数据目录。";
      installBtn.hidden = true;
      linkEl.hidden = true;
      notesEl.hidden = true;
    }
  }

  if (job && job.state !== "idle") {
    if (["downloading", "verifying", "applying", "ready_manual"].includes(job.state)) {
      progWrap.hidden = false;
      progFill.style.width = `${Math.max(2, Math.min(100, Number(job.percent || 0)))}%`;
      progMsg.textContent = job.message || "正在处理更新…";
    } else if (job.state === "error") {
      progWrap.hidden = false;
      progFill.style.width = "0%";
      progMsg.textContent = job.error || "下载更新失败，请重试或点击「版本详情」手动下载";
    }
  } else {
    progWrap.hidden = true;
  }
}

async function loadUpdateStatus() {
  try {
    const statusData = await api("/system/update/status");
    renderUpdateView(statusData, null);
    if (statusData?.job && ["downloading", "verifying", "applying"].includes(statusData.job.state)) {
      scheduleUpdatePolling();
    }
  } catch (_) {}
}

function scheduleUpdatePolling() {
  if (updatePollTimer) return;
  let sawApplying = false;
  const startVer = $("updCurrentVer")?.textContent || "";
  updatePollTimer = setInterval(async () => {
    try {
      const statusData = await api("/system/update/status");
      renderUpdateView(statusData, null);
      const st = statusData?.job?.state;
      const newVer = statusData?.current_version ? `v${statusData.current_version}` : "";
      if (st === "applying") sawApplying = true;
      if (sawApplying && (st === "idle" || (startVer && newVer && newVer !== startVer))) {
        clearInterval(updatePollTimer);
        updatePollTimer = null;
        toast(`已升级至 ${newVer || "最新版本"}，正在自动刷新界面…`);
        setTimeout(() => window.location.reload(), 900);
        return;
      }
      if (!["downloading", "verifying", "applying"].includes(st)) {
        clearInterval(updatePollTimer);
        updatePollTimer = null;
        if (st === "ready_manual") toast("新版本安装包已下载校验完成并为您打开");
        if (st === "error" && statusData?.job?.error) toast(statusData.job.error, true);
      }
    } catch (_) {
      // During macOS self-update apply, daemon restarts briefly — keep polling until it comes back
      sawApplying = true;
    }
  }, 900);
}

$("updCheckBtn").onclick = async () => {
  const btn = $("updCheckBtn");
  const txt = $("updCheckBtnText");
  btn.disabled = true;
  txt.textContent = "正在检查…";
  try {
    const checkData = await api("/system/update/check", { method: "POST" });
    const statusData = await api("/system/update/status");
    renderUpdateView(statusData, checkData);
    if (checkData.has_update) {
      toast(`发现新版本 v${checkData.latest_version}`);
    } else if (checkData.channel_isolated && checkData.message) {
      toast(checkData.message);
    } else {
      toast(`当前已是最新版本 v${checkData.current_version}`);
    }
  } catch (err) {
    toast(err.message || "检查更新失败", true);
  } finally {
    btn.disabled = false;
    txt.textContent = "检查更新";
  }
};

$("updInstallBtn").onclick = async () => {
  const btn = $("updInstallBtn");
  btn.disabled = true;
  try {
    await api("/system/update/install", { method: "POST" });
    const statusData = await api("/system/update/status");
    renderUpdateView(statusData, null);
    scheduleUpdatePolling();
  } catch (err) {
    btn.disabled = false;
    toast(err.message || "启动更新失败", true);
  }
};

function renderEngine(engine) {
  $("sManagerHint").textContent = engine.dashboard_startup_available === false ? "本机已禁用启动时打开本地页面。" :
    "选择「沿用默认设置」并开启此项后，" + (engine.chromium?.supports_session_workbench ?
      "有头 Chromium 的首个标签页显示当前环境的工作台，无头 Chromium 打开空白页。" : "Chromium 默认打开空白页。");
  if ($("batchMask").open) {
    setEngineFields("b");
    renderStartupHint("b");
  }
  if (editor.classList.contains("show")) {
    setEngineFields("f");
    renderEditorSettings();
  }
  const card = $("engineCard");
  const chromium = engine.chromium;
  const version = chromium?.version || (chromium?.available ? "需选择版本" : "未就绪");
  const hostText = [chromium?.host_os, chromium?.host_arch].filter(Boolean).join(" · ") || "本机";
  const shortHost = [String(chromium?.host_os || "").split(" ")[0], chromium?.host_arch].filter(Boolean).join(" · ") || "本机";
  card.innerHTML = `<div class="engine-row"><strong>内核</strong><small>${esc(version)}</small></div>
    <div class="engine-row"><strong>宿主</strong><small>${esc(shortHost)}</small></div>`;
  const installedHtml = (chromium?.installed_versions || []).map((b) => esc(b.version)).join("<br>") || "—";
  $("enginePanel").innerHTML = `
    <div class="field"><label>Moltskin Chromium 默认版本</label><div class="mono">${esc(version)}</div>
      ${!chromium?.available && chromium?.message ? `<div class="hint">${esc(chromium.message)}</div>` : ""}</div>
    <div class="field"><label>本机运行环境</label><div class="mono">${esc(hostText)}</div></div>
    <div class="field"><label>已安装的 Chromium 内核</label><div class="mono">${installedHtml}</div></div>`;
}

function hydrateProfileDefaultsForm(pd, engine) {
  const info = engine?.chromium || {};
  const fill = (id, list, emptyLabel, labelFn = (v) => v) => {
    const el = $(id);
    if (!el) return;
    const opts = [["", emptyLabel], ...(list || []).map((v) => [v, labelFn(v)])];
    el.innerHTML = opts.map(([val, lbl]) => `<option value="${esc(val)}">${esc(lbl)}</option>`).join("");
  };
  fill("pdBrowserLanguage", info.browser_languages, "自动按 IP 匹配", (v) => (typeof regionLabel === "function" ? regionLabel(v) : v));
  fill("pdBrowserTimezone", info.browser_timezones, "自动按 IP 匹配", (v) => (typeof regionLabel === "function" ? regionLabel(v) : v));
  fill("pdPlatform", info.chromium_platform_presets, "跟随本机系统", (v) => (typeof regionLabel === "function" ? regionLabel(v) : v));
  fill("pdWindowSize", info.browser_window_sizes, "浏览器默认");
  fill("pdScreen", info.chromium_screen_presets, "跟随系统", (v) => (typeof regionLabel === "function" ? regionLabel(v) : v));
  fill("pdWebgl", info.chromium_webgl_presets, "跟随系统", (v) => (typeof webglLabel === "function" ? webglLabel(v) : v.split("|")[0]));

  const d = pd || {};
  if ($("pdLangMode")) $("pdLangMode").value = d.language_mode || "auto_ip";
  if ($("pdBrowserLanguage")) $("pdBrowserLanguage").value = d.browser_language || "";
  if ($("pdBrowserTimezone")) $("pdBrowserTimezone").value = d.browser_timezone || "";
  if ($("pdStartupPage")) $("pdStartupPage").value = d.startup_page || "default";
  if ($("pdStartupUrls")) $("pdStartupUrls").value = Array.isArray(d.startup_urls) ? d.startup_urls.join("\n") : "";
  if ($("pdHardwareMode")) $("pdHardwareMode").value = d.hardware_mode || "random_auto";
  if ($("pdPlatform")) $("pdPlatform").value = d.chromium_platform || "";
  if ($("pdWindowSize")) $("pdWindowSize").value = d.browser_window_size || "";
  if ($("pdScreen")) $("pdScreen").value = d.chromium_screen || "";
  if ($("pdWebgl")) $("pdWebgl").value = d.chromium_webgl || "";
  if ($("pdWebrtc")) $("pdWebrtc").value = d.webrtc_policy || "standard";
  if ($("pdGeolocation")) $("pdGeolocation").value = d.geolocation || "standard";
  if ($("pdLocalFonts")) $("pdLocalFonts").value = d.local_fonts || "restricted";
  if ($("pdUserAgent")) $("pdUserAgent").value = d.chromium_user_agent || "";
  if ($("pdBlockImages")) $("pdBlockImages").checked = Boolean(d.block_images);
  if ($("pdMuteAudio")) $("pdMuteAudio").checked = Boolean(d.chromium_mute_audio);
  if ($("pdCanvasNoise")) $("pdCanvasNoise").checked = Boolean(d.chromium_canvas_noise);
  if ($("pdAudioNoise")) $("pdAudioNoise").checked = d.chromium_audio_noise !== undefined ? Boolean(d.chromium_audio_noise) : true;
  if ($("pdShowBookmarkBar")) $("pdShowBookmarkBar").checked = d.show_bookmark_bar !== false;
  syncProfileDefaultsLangState();
  syncProfileDefaultsHardwareState();
}

function syncProfileDefaultsLangState() {
  const mode = $("pdLangMode")?.value || "auto_ip";
  if ($("pdBrowserLanguage")) $("pdBrowserLanguage").disabled = mode !== "fixed";
}

function syncProfileDefaultsHardwareState() {
  const mode = $("pdHardwareMode")?.value || "random_auto";
  const isRandom = mode !== "manual";
  for (const id of ["pdPlatform", "pdWindowSize", "pdScreen", "pdWebgl"]) {
    const el = $(id);
    if (!el) continue;
    el.disabled = isRandom;
    if (isRandom) el.value = "";
  }
}

function collectProfileDefaultsForm() {
  const rawUrls = ($("pdStartupUrls")?.value || "")
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
  let startupPage = $("pdStartupPage")?.value || "default";
  if (rawUrls.length && startupPage === "default") startupPage = "custom";
  const hwMode = $("pdHardwareMode")?.value || "random_auto";
  const isManualHw = hwMode === "manual";
  return {
    language_mode: $("pdLangMode")?.value || "auto_ip",
    browser_language: ($("pdLangMode")?.value === "fixed") ? ($("pdBrowserLanguage")?.value || "") : "",
    browser_timezone: $("pdBrowserTimezone")?.value || "",
    startup_page: startupPage,
    startup_urls: rawUrls,
    hardware_mode: hwMode,
    chromium_platform: isManualHw ? ($("pdPlatform")?.value || "") : "",
    chromium_user_agent: ($("pdUserAgent")?.value || "").trim(),
    browser_window_size: isManualHw ? ($("pdWindowSize")?.value || "") : "",
    chromium_screen: isManualHw ? ($("pdScreen")?.value || "") : "",
    chromium_webgl: isManualHw ? ($("pdWebgl")?.value || "") : "",
    webrtc_policy: $("pdWebrtc")?.value || "standard",
    geolocation: $("pdGeolocation")?.value || "standard",
    local_fonts: $("pdLocalFonts")?.value || "restricted",
    block_images: Boolean($("pdBlockImages")?.checked),
    chromium_mute_audio: Boolean($("pdMuteAudio")?.checked),
    chromium_canvas_noise: Boolean($("pdCanvasNoise")?.checked),
    chromium_audio_noise: Boolean($("pdAudioNoise")?.checked),
    show_bookmark_bar: Boolean($("pdShowBookmarkBar") ? $("pdShowBookmarkBar").checked : true),
  };
}

$("pdLangMode")?.addEventListener("change", syncProfileDefaultsLangState);
$("pdHardwareMode")?.addEventListener("change", syncProfileDefaultsHardwareState);
$("pdStartupUrls")?.addEventListener("input", () => {
  if (($("pdStartupUrls").value || "").trim() && $("pdStartupPage")?.value === "default") {
    $("pdStartupPage").value = "custom";
  }
});

$("pdSaveBtn")?.addEventListener("click", async () => {
  const btn = $("pdSaveBtn");
  btn.disabled = true;
  try {
    const res = await api("/settings", {
      method: "PUT",
      body: JSON.stringify({ profile_defaults: collectProfileDefaultsForm() }),
    });
    settingsCache = res;
    hydrateProfileDefaultsForm(res.profile_defaults || {}, state.engine);
    toast("新建环境全局偏好模板已保存，后续新建窗口将自动应用");
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

$("pdResetBtn")?.addEventListener("click", async () => {
  const btn = $("pdResetBtn");
  btn.disabled = true;
  try {
    const res = await api("/settings", {
      method: "PUT",
      body: JSON.stringify({
        profile_defaults: {
          language_mode: "auto_ip",
          browser_language: "",
          browser_timezone: "",
          startup_page: "default",
          startup_urls: [],
          hardware_mode: "random_auto",
          chromium_platform: "",
          chromium_user_agent: "",
          browser_window_size: "",
          chromium_screen: "",
          chromium_webgl: "",
          webrtc_policy: "standard",
          geolocation: "standard",
          local_fonts: "restricted",
          block_images: false,
          chromium_mute_audio: false,
          chromium_canvas_noise: false,
          chromium_audio_noise: true,
          show_bookmark_bar: true,
        },
      }),
    });
    settingsCache = res;
    hydrateProfileDefaultsForm(res.profile_defaults || {}, state.engine);
    toast("已恢复出厂默认偏好（同系统随机硬件 · 字体受限 · 音频微噪声 · 按 IP 匹配语言）");
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

function syncWidevineUi(st) {
  const modeEl = $("sWidevineMode");
  const pathRow = $("sWidevinePathRow");
  const statusEl = $("sWidevineStatus");
  const mode = (modeEl ? modeEl.value : (st && st.mode)) || "auto";
  if (pathRow) pathRow.style.display = mode === "custom" ? "" : "none";
  if (!statusEl) return;
  statusEl.textContent = "";
  const setStatus = (label, suffix, color) => {
    const a = document.createElement("span");
    a.textContent = label;
    statusEl.appendChild(a);
    if (suffix) {
      const b = document.createElement("span");
      b.textContent = suffix;
      statusEl.appendChild(b);
    }
    statusEl.style.color = color || "";
  };
  if (st && st.env_override) {
    const ver = st.detected && st.version ? ` · ${st.version}` : "";
    if (st.reason === "disabled") {
      setStatus("当前状态：已由环境变量 MOLTSKIN_WIDEVINE_CDM_PATH 禁用（覆盖设置页）", "", "var(--warn, #b45309)");
    } else if (st.ready) {
      setStatus("当前状态：已由环境变量 MOLTSKIN_WIDEVINE_CDM_PATH 接管（覆盖设置页）", ver, "var(--accent, #0f766e)");
    } else if (st.reason === "kernel_unsupported") {
      setStatus("当前状态：环境变量已配置，但当前内核暂不支持外部 Widevine CDM 加载", ver, "var(--warn, #b45309)");
    } else {
      setStatus("当前状态：环境变量 MOLTSKIN_WIDEVINE_CDM_PATH 指向的目录无效", "", "var(--warn, #b45309)");
    }
    return;
  }
  if (!st || mode === "off") {
    if (mode === "off") setStatus("当前状态：已关闭", "", "");
    return;
  }
  if (st.mode && mode !== st.mode) {
    setStatus("当前状态：模式已更改，点击保存后刷新检测状态", "", "");
    return;
  }
  const srcVer = st.detected ? `${st.source || "Widevine"} ${st.version || ""}`.trim() : "";
  if (st.ready) {
    setStatus("当前状态：已就绪", srcVer ? ` · ${srcVer}` : "", "var(--accent, #0f766e)");
  } else if (st.reason === "kernel_unsupported") {
    setStatus("当前状态：当前内核暂不支持外部 Widevine CDM 加载", srcVer ? ` · ${srcVer}` : "", "var(--warn, #b45309)");
  } else if (st.reason === "invalid_custom_path") {
    setStatus("当前状态：请填写有效的 WidevineCdm 目录", "", "var(--warn, #b45309)");
  } else {
    setStatus("当前状态：未检测到本机 Chrome / Edge / Brave 的 Widevine CDM", "", "");
  }
}

if ($("sWidevineMode")) {
  $("sWidevineMode").addEventListener("change", () => syncWidevineUi(settingsCache?.widevine_status || null));
}

function syncProxyRelayStatusUi(systemProxyUrl, probeResult = null) {
  const el = $("sProxyRelayStatus");
  if (!el) return;
  const setText = (text, color = "") => {
    el.textContent = text;
    el.style.color = color;
  };
  if (probeResult) {
    if (!probeResult.configured) {
      setText("当前未检测到本机系统代理", "var(--warn, #b45309)");
      return;
    }
    if (probeResult.status === "ok" || probeResult.status === "slow") {
      const geo = [countryNameZh(probeResult.country), probeResult.city].filter(Boolean).join(" · ");
      const ms = probeResult.latency_ms != null ? ` · ${probeResult.latency_ms}ms` : "";
      setText(
        `系统代理可用：${probeResult.system_proxy} → ${probeResult.exit_ip || ""}${geo ? "（" + geo + "）" : ""}${ms}`,
        "var(--ok, #059669)",
      );
      return;
    }
    setText(
      `系统代理不可用：${probeResult.system_proxy || ""}（${probeResult.error || "连接失败"}）`,
      "var(--danger, #dc2626)",
    );
    return;
  }
  if (systemProxyUrl) {
    setText(`当前已检测到本机系统代理：${systemProxyUrl}`, "var(--ok, #059669)");
  } else {
    setText("当前未检测到本机系统代理（仅在代理软件开启系统代理时生效）", "");
  }
}

if ($("sCheckSystemProxyBtn")) {
  $("sCheckSystemProxyBtn").addEventListener("click", async () => {
    const btn = $("sCheckSystemProxyBtn");
    btn.disabled = true;
    btn.textContent = "检测中…";
    try {
      const res = await api("/network/system-proxy?probe=true");
      syncProxyRelayStatusUi(res?.system_proxy || null, res);
      if (res?.status === "ok" || res?.status === "slow") {
        toast(`系统代理可用：${res.exit_ip || res.system_proxy}`);
      } else {
        toast(res?.error || "系统代理不可用", true);
      }
    } catch (err) {
      toast(err.message || "检测失败", true);
    } finally {
      btn.disabled = false;
      btn.textContent = "检测系统代理";
    }
  });
}

$("saveSettings").onclick = async () => {
  const btn = $("saveSettings");
  btn.disabled = true;
  try {
    const saved = await api("/settings", { method: "PUT", body: JSON.stringify({
      max_concurrent: Number($("sMax").value),
      headless: $("sHeadless").value === "true",
      open_manager_on_launch: $("sManager").value === "true",
      profile_limit: Number($("sProfileLimit").value),
      daily_open_limit: Number($("sDailyLimit").value),
      proxy_check_url: $("sProxyUrl").value.trim(),
      proxy_health_check_minutes: Number($("sProxyHealth").value) || 0,
      require_proxy_ok: $("sRequireProxy").value === "true",
      direct_ip_probe_enabled: $("sDirectIpProbe") ? $("sDirectIpProbe").value === "true" : true,
      proxy_relay_mode: $("sProxyRelayMode") ? $("sProxyRelayMode").value : "auto",
      port_scan_protection: $("sPortScan").value === "true",
      port_scan_allowlist: $("sPortScanAllow").value.trim(),
      widevine_cdm_mode: $("sWidevineMode") ? $("sWidevineMode").value : "auto",
      widevine_cdm_path: $("sWidevinePath") ? $("sWidevinePath").value.trim() : "",
      profile_defaults: collectProfileDefaultsForm(),
    })});
    if (saved) {
      settingsCache = saved;
      if (saved.widevine_status) syncWidevineUi(saved.widevine_status);
      syncProxyRelayStatusUi(saved.system_proxy_url || null);
    }
    const directProbeOn = $("sDirectIpProbe") ? $("sDirectIpProbe").value === "true" : true;
    state.directIpProbeEnabled = directProbeOn;
    if (!directProbeOn) {
      state.directIp = null;
      if (typeof renderDirectIpHints === "function") renderDirectIpHints();
    } else {
      if (typeof probeSystemNetworkSilently === "function") probeSystemNetworkSilently().catch(() => {});
    }
    toast("已保存");
    await refresh();
  } catch (err) { toast(err.message, true); }
  finally { btn.disabled = false; }
};

/* ---------------- 备份 / 恢复 ---------------- */
$("backupBtn").onclick = async () => {
  const includeProfiles = $("backupProfiles").checked;
  const btn = $("backupBtn");
  btn.disabled = true;
  btn.textContent = "打包中…";
  try {
    const res = await fetch(`/api/v1/backup?include_profiles=${includeProfiles ? "true" : "false"}`, {
      headers: { Authorization: "Bearer " + TOKEN },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body?.error?.message || "导出失败");
    }
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `moltskin-backup-${new Date().toISOString().slice(0, 10)}.zip`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast("备份已下载");
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "导出备份";
  }
};

$("restoreBtn").onclick = () => $("restoreFile").click();

$("restoreFile").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  const ok = await askConfirm({
    title: "恢复备份",
    text: "恢复会用备份里的数据库替换当前数据，当前数据库会自动留一份 <b>.bak</b>。<br>确定继续？",
    okText: "恢复", danger: true,
  });
  if (!ok) return;
  const form = new FormData();
  form.append("file", file);
  try {
    const res = await fetch("/api/v1/backup/restore", {
      method: "POST",
      headers: { Authorization: "Bearer " + TOKEN },
      body: form,
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body?.error?.message || "恢复失败");
    toast(`已恢复：${body.data.manifest?.profiles?.length ?? 0} 个环境配置`);
    await refresh();
    go("windows");
  } catch (err) {
    toast(err.message, true);
  }
});

/* ---------------- 扩展中心双分类标签（工作台插件 / Chrome 扩展） ---------------- */
let _extCenterTab = sessionStorage.getItem("moltskin.ext_center_tab") === "chrome" ? "chrome" : "plugins";

function setExtensionsCenterTab(tab) {
  const next = tab === "chrome" ? "chrome" : "plugins";
  _extCenterTab = next;
  sessionStorage.setItem("moltskin.ext_center_tab", next);
  const isPlugins = next === "plugins";
  $("extTabPlugins")?.classList.toggle("active", isPlugins);
  $("extTabPlugins")?.setAttribute("aria-selected", String(isPlugins));
  $("extTabChrome")?.classList.toggle("active", !isPlugins);
  $("extTabChrome")?.setAttribute("aria-selected", String(!isPlugins));
  if ($("extPanePlugins")) $("extPanePlugins").hidden = !isPlugins;
  if ($("extPaneChrome")) $("extPaneChrome").hidden = isPlugins;
  if ($("extPluginsHeadActions")) $("extPluginsHeadActions").hidden = !isPlugins;
  if ($("extChromeHeadActions")) $("extChromeHeadActions").hidden = isPlugins;
  if ($("extPageSubtitle")) {
    $("extPageSubtitle").textContent = isPlugins
      ? "按需开关 AI 叠号台、跨境电商等内置工作台，或加载本地私有商业插件；停用后自动释放路由、界面与 MCP / AI 工具"
      : "支持 Chrome 应用商店链接 / 扩展 ID 一键下载，或上传本地 .crx / .zip 扩展包，按窗口独立挂载并隔离存储";
  }
  if (isPlugins) loadAppPlugins();
}
window.setExtensionsCenterTab = setExtensionsCenterTab;

if ($("extCenterTabs")) {
  $("extCenterTabs").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-ext-tab]");
    if (btn) setExtensionsCenterTab(btn.dataset.extTab);
  });
  setExtensionsCenterTab(_extCenterTab);
}

/* ---------------- 扩展中心与可加载应用插件 ---------------- */
let _appPluginsState = { disabled_by_env: false, plugins: [], needsReload: false };

async function loadAppPlugins() {
  if (!$("appPluginsGrid")) return;
  try {
    const res = await api("/plugins");
    _appPluginsState = {
      disabled_by_env: Boolean(res?.disabled_by_env),
      plugins: Array.isArray(res?.plugins) ? res.plugins : [],
      needsReload: _appPluginsState.needsReload,
    };
    renderAppPlugins();
  } catch (err) {
    toast(err.message, true);
  }
}

function renderAppPlugins() {
  const grid = $("appPluginsGrid");
  if (!grid) return;
  const reloadBar = $("appPluginsReloadBar");
  if (reloadBar) {
    if (_appPluginsState.needsReload) {
      reloadBar.hidden = false;
      reloadBar.innerHTML = `<span>插件启用状态已变更，刷新面板即可立即挂载或卸载对应工作台界面。</span><button class="btn small primary" type="button" id="appPluginApplyReloadBtn">立即刷新面板</button>`;
      $("appPluginApplyReloadBtn")?.addEventListener("click", () => window.location.reload());
    } else {
      reloadBar.hidden = true;
      reloadBar.replaceChildren();
    }
  }
  if (_appPluginsState.disabled_by_env) {
    grid.innerHTML = `<div class="app-plugin-empty">当前以 <code>MOLTSKIN_DISABLE_EXTENSIONS=1</code> 纯核心模式运行，应用插件加载已关闭。</div>`;
    return;
  }
  const list = _appPluginsState.plugins || [];
  const enabledCount = list.filter((x) => x.enabled).length;
  const tabCnt = $("extTabPluginsCount");
  if (tabCnt) {
    tabCnt.hidden = list.length === 0;
    tabCnt.textContent = `${enabledCount}/${list.length}`;
  }
  if (!list.length) {
    grid.innerHTML = `<div class="app-plugin-empty">暂无已发现的工作台插件，可点击右上角「加载本地插件」挂载含 <code>moltskin_extension.py</code> 的目录。</div>`;
    return;
  }
  const sourceLabel = {
    builtin: "内置插件",
    bundled: "本地扩展",
    user_dir: "自定义目录",
    env: "环境变量",
    entry_point: "Python 包",
  };
  const pluginIconName = {
    ai_accounts: "layers",
    ai_web: "nav-shield",
    ecommerce: "nav-store",
    scraper: "nav-bolt",
    social: "nav-post-cal",
  };
  const pluginTint = {
    ai_accounts: "#7c3aed",
    ai_web: "#2563eb",
    ecommerce: "#ea580c",
    scraper: "#0d9488",
    social: "#db2777",
  };
  grid.innerHTML = list.map((p) => {
    const firstMode = (p.workspace_modes || [])[0];
    const modeLoaded = firstMode && (window.MOLTSKIN_EXTENSIONS || []).some((e) => e.id === p.id);
    const caps = [
      p.has_mcp_tools ? `<span class="apc-cap" title="启用后自动向 MCP 暴露该工作台工具">MCP</span>` : "",
      p.agent_tool_count > 0 ? `<span class="apc-cap" title="启用后自动向 AI 中控暴露 ${p.agent_tool_count} 个工具">AI 工具</span>` : "",
    ].join("");
    const meta = [p.author, `v${p.version || "0.1.0"}`, sourceLabel[p.source] || p.source || "插件"].filter(Boolean);
    let action = "";
    if (p.enabled && firstMode && modeLoaded) {
      action = `<button class="apc-open" type="button" data-app-plugin-open="${esc(firstMode.key)}">打开工作台${icon("right")}</button>`;
    } else if (p.enabled && firstMode) {
      action = `<span class="apc-hint">刷新面板后可打开</span>`;
    } else if (!p.enabled) {
      action = `<span class="apc-hint">未启用</span>`;
    }
    return `<article class="app-plugin-card ${p.enabled ? "is-on" : "is-off"}" style="--plg:${pluginTint[p.id] || "var(--accent)"}">
      <div class="apc-head">
        <div class="apc-ico" aria-hidden="true">${icon(pluginIconName[p.id] || "layers")}</div>
        <div class="apc-title">
          <div class="apc-name" title="${esc(p.name)} · ${esc(p.id)}">${esc(p.name)}</div>
          <div class="apc-meta">${meta.map((m) => `<span>${esc(m)}</span>`).join("")}</div>
        </div>
        <label class="switch" title="${p.enabled ? "已启用" : "已停用"}">
          <input type="checkbox" data-app-plugin-toggle="${esc(p.id)}" ${p.enabled ? "checked" : ""} aria-label="${esc(p.name)}">
          <span></span>
        </label>
      </div>
      <p class="apc-desc">${esc(p.description || "Moltskin 可插拔工作台插件。")}</p>
      <div class="apc-foot">
        <div class="apc-caps">${caps}</div>
        <div class="apc-ops">
          ${action}
          ${p.removable ? `<button class="icon-btn danger" type="button" data-app-plugin-remove="${esc(p.id)}" aria-label="移除本地插件" title="移除本地插件">${icon("trash")}</button>` : ""}
        </div>
      </div>
    </article>`;
  }).join("");
}

if ($("appPluginsGrid")) {
  $("appPluginsGrid").addEventListener("change", async (e) => {
    const toggle = e.target.closest("[data-app-plugin-toggle]");
    if (!toggle) return;
    const pid = toggle.dataset.appPluginToggle;
    const nextEnabled = Boolean(toggle.checked);
    toggle.disabled = true;
    try {
      const updated = await api(`/plugins/${encodeURIComponent(pid)}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: nextEnabled }),
      });
      _appPluginsState.needsReload = true;
      toast(`插件「${updated?.name || pid}」已${nextEnabled ? "启用" : "停用"}，点击「立即刷新面板」生效`);
      await loadAppPlugins();
    } catch (err) {
      toggle.checked = !nextEnabled;
      toast(err.message, true);
    } finally {
      toggle.disabled = false;
    }
  });
  $("appPluginsGrid").addEventListener("click", async (e) => {
    const openBtn = e.target.closest("[data-app-plugin-open]");
    if (openBtn) {
      const modeKey = openBtn.dataset.appPluginOpen;
      if (typeof window.setWorkspaceMode === "function") {
        window.setWorkspaceMode(modeKey, true);
      }
      return;
    }
    const delBtn = e.target.closest("[data-app-plugin-remove]");
    if (delBtn) {
      const pid = delBtn.dataset.appPluginRemove;
      const ok = await askConfirm({
        title: "移除本地插件目录",
        text: `确定从 Moltskin 卸载本地插件 <strong>${esc(pid)}</strong> 吗？（不会删除磁盘源码文件）`,
        okText: "确认移除",
        danger: true,
      });
      if (!ok) return;
      try {
        await api(`/plugins/${encodeURIComponent(pid)}`, { method: "DELETE" });
        _appPluginsState.needsReload = true;
        toast("已移除本地插件");
        await loadAppPlugins();
      } catch (err) {
        toast(err.message, true);
      }
    }
  });
}

if ($("appPluginRefreshBtn")) {
  $("appPluginRefreshBtn").onclick = () => loadAppPlugins();
}

if ($("appPluginLoadDirBtn")) {
  $("appPluginLoadDirBtn").onclick = async () => {
    const dir = await askText({
      title: "加载本地应用插件",
      label: "本地插件目录路径（需包含 moltskin_extension.py）",
      value: "",
      hint: "加载后将自动校验并注册插件路由与工作台界面，刷新面板即可使用。",
    });
    if (!dir || !dir.trim()) return;
    try {
      const created = await api("/plugins/load", {
        method: "POST",
        body: JSON.stringify({ path: dir.trim() }),
      });
      _appPluginsState.needsReload = true;
      toast(`已加载插件：${created?.name || created?.id}`);
      await loadAppPlugins();
    } catch (err) {
      toast(err.message, true);
    }
  };
}

async function loadExtensions() {
  loadAppPlugins();
  try {
    state.extensions = await api("/extensions");
    renderExtensions();
    setNavBadge("navExtensions", state.extensions.length);
  } catch (err) { toast(err.message, true); }
}

function renderExtensions() {
  const list = state.extensions || [];
  const chromeCnt = $("extTabChromeCount");
  if (chromeCnt) {
    chromeCnt.hidden = list.length === 0;
    chromeCnt.textContent = String(list.length);
  }
  const enabledCnt = list.filter((e) => e.enabled !== false).length;
  const totalMounts = list.reduce((acc, e) => acc + Number(e.profiles || 0), 0);
  const coveredSet = new Set();
  list.forEach((e) => (e.profile_ids || []).forEach((pid) => coveredSet.add(pid)));
  const totalProfs = (state.profiles || []).length;

  if ($("extQuota")) {
    $("extQuota").innerHTML = `
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">已安装扩展</span><span class="quota-meta">本地离线库</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${list.length.toLocaleString("zh-CN")}</strong><span class="quota-limit">个扩展包</span></div></div>
        <div class="quota-track" aria-hidden="true"><span style="width:${list.length ? 100 : 0}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">启用状态</span><span class="quota-meta">${list.length ? Math.round((enabledCnt / list.length) * 100) + "%" : "—"}</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${enabledCnt.toLocaleString("zh-CN")}</strong><span class="quota-limit">/ ${list.length.toLocaleString("zh-CN")} 已启用</span></div></div>
        <div class="quota-track" aria-hidden="true"><span style="width:${list.length ? ((enabledCnt / list.length) * 100).toFixed(1) : 0}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">窗口挂载</span><span class="quota-meta">覆盖 ${coveredSet.size} / ${totalProfs} 窗</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${totalMounts.toLocaleString("zh-CN")}</strong><span class="quota-limit">次分配</span></div></div>
        <div class="quota-track" aria-hidden="true"><span style="width:${totalProfs ? Math.min(100, (coveredSet.size / totalProfs) * 100).toFixed(1) : 0}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">存储隔离</span><span class="quota-meta">CRX3 / MV3</span></div>
        <div class="quota-main"><div class="quota-value"><strong>独立</strong><span class="quota-limit">随窗口持久化</span></div></div>
        <div class="quota-track" aria-hidden="true"><span style="width:100%"></span></div>
      </div>`;
  }

  $("extEmpty").style.display = list.length ? "none" : "block";
  $("extGrid").innerHTML = list.map((e) => {
    const size = e.size > 1024 * 1024 ? `${(e.size / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(e.size / 1024))} KB`;
    const pids = Array.isArray(e.profile_ids) ? e.profile_ids : [];
    const mountedProfs = pids.map((pid) => state.profiles.find((p) => p.id === pid)).filter(Boolean);
    const avatarsHtml = mountedProfs.length && typeof agentAvatar === "function"
      ? `<span class="group-avatar-stack">${mountedProfs.slice(0, 4).map((m) => agentAvatar(m, true)).join("")}${mountedProfs.length > 4 ? `<span class="group-avatar-more">+${mountedProfs.length - 4}</span>` : ""}</span>`
      : "";
    const mountCnt = Number(e.profiles ?? pids.length);
    return `<article class="ext-card ${e.enabled === false ? "disabled" : ""}">
      <div class="ext-card-top">
        <div class="ext-icon">${e.icon ? `<img src="${e.icon}" alt="">` : icon("puzzle")}</div>
        <div class="ext-head-main">
          <div class="ext-name" title="${esc(e.name)}">${esc(e.name)}</div>
          <div class="ext-badges">
            ${e.version ? `<span class="ext-badge">v${esc(e.version)}</span>` : ""}
            ${e.manifest_version ? `<span class="ext-badge">MV${esc(e.manifest_version)}</span>` : ""}
            <span class="ext-badge">${size}</span>
            ${e.chrome_id ? `<span class="ext-badge" title="Chrome 扩展 ID: ${esc(e.chrome_id)}">${esc(e.chrome_id.slice(0, 8))}…</span>` : ""}
          </div>
        </div>
        <label class="switch" title="${e.enabled === false ? "已全局停用" : "已启用"}">
          <input type="checkbox" data-ext-enable="${esc(e.id)}" ${e.enabled === false ? "" : "checked"}>
          <span></span>
        </label>
      </div>
      <div class="ext-desc" title="${esc(e.description || "")}">${esc(e.description || "本地解包 Chromium 扩展，分配窗口后在启动时自动加载。")}</div>
      <div class="ext-card-foot">
        <div class="ext-mount-info">
          ${avatarsHtml}
          <span class="proxy-use-pill ${mountCnt ? "" : "zero"}">${mountCnt ? `${mountCnt} 窗口挂载` : "暂未分配"}</span>
        </div>
        <div class="ext-actions">
          <button class="btn small" type="button" data-ext-assign="${esc(e.id)}">分配窗口</button>
          <button class="icon-btn danger" type="button" data-ext-del="${esc(e.id)}" aria-label="删除扩展">${icon("trash")}</button>
        </div>
      </div>
    </article>`;
  }).join("");
}

function readFileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(new Error("读取文件失败"));
    reader.readAsDataURL(file);
  });
}

async function uploadExtensionFile(file) {
  if (!file) return;
  if (!/\.(crx|zip)$/i.test(file.name)) {
    return toast("请选择 .crx 或 .zip 格式的 Chromium 扩展包", true);
  }
  const btn = $("uploadExtBtn");
  btn.disabled = true;
  btn.textContent = "解析上传中…";
  try {
    const content = await readFileBase64(file);
    const created = await api("/extensions", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content }),
    });
    toast(`已添加扩展：${created.name}`);
    await loadExtensions();
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.innerHTML = `<svg class="i"><use href="#i-plus"/></svg>上传本地包`;
    $("extFile").value = "";
  }
}

async function installExtensionFromStore() {
  const input = $("extStoreInput");
  const btn = $("extStoreInstallBtn");
  const source = (input?.value || "").trim();
  if (!source) {
    toast("请先粘贴 Chrome 应用商店链接或 32 位扩展 ID", true);
    input?.focus();
    return;
  }
  if (btn) {
    btn.disabled = true;
    btn.textContent = "下载解压中…";
  }
  try {
    const res = await api("/extensions/from-store", {
      method: "POST",
      body: JSON.stringify({ source }),
    });
    if (res?.already_installed) {
      toast(`扩展「${res.name}」已在本地扩展库中`);
    } else {
      toast(`已从 Chrome 商店安装：${res?.name || source}`);
    }
    if (input) input.value = "";
    await loadExtensions();
  } catch (err) {
    toast(err.message || "从商店安装失败", true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "下载并安装";
    }
  }
}

if ($("extStoreInstallBtn")) {
  $("extStoreInstallBtn").onclick = installExtensionFromStore;
}
if ($("extStoreInput")) {
  $("extStoreInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      if (e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      installExtensionFromStore();
    }
  });
}
if ($("extStoreBar")) {
  $("extStoreBar").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-ext-store-id]");
    if (!chip) return;
    const id = chip.getAttribute("data-ext-store-id") || "";
    const inp = $("extStoreInput");
    if (inp && id) {
      inp.value = id;
      inp.focus();
      inp.select();
    }
  });
}

/* ---------------- BitBrowser Local API 兼容模式 ---------------- */
/* ---------------- 设置分类标签页 ---------------- */
const SETTINGS_TABS = ["general", "defaults", "network", "kernel", "ai", "team", "data", "usage"];
function openSettingsSection(target) {
  let cat = target;
  if (!SETTINGS_TABS.includes(cat)) {
    const el = typeof target === "string" ? $(target) : target;
    cat = el?.closest?.("[data-st-cat]")?.dataset.stCat || "general";
  }
  try { localStorage.setItem("moltskin.settings_tab", cat); } catch (_) {}
  document.querySelectorAll("#settingsJumpBar [data-st-tab]").forEach((btn) => {
    const on = btn.dataset.stTab === cat;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", String(on));
    btn.tabIndex = on ? 0 : -1;
  });
  document.querySelectorAll("#page-settings .settings-grid > [data-st-cat]").forEach((panel) => {
    panel.hidden = panel.dataset.stCat !== cat;
  });
  const scroller = $("settingsScroll");
  if (scroller) scroller.scrollTop = 0;
  // 图表在隐藏状态下宽度为 0，切换后触发一次重排
  if (cat === "usage") requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  return cat;
}
window.openSettingsSection = openSettingsSection;
if ($("settingsJumpBar")) {
  $("settingsJumpBar").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-st-tab]");
    if (btn) openSettingsSection(btn.dataset.stTab);
  });
  $("settingsJumpBar").addEventListener("keydown", (e) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    const tabs = [...$("settingsJumpBar").querySelectorAll("[data-st-tab]")];
    const cur = tabs.findIndex((t) => t.classList.contains("active"));
    let next = e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : cur + (e.key === "ArrowRight" ? 1 : -1);
    next = (next + tabs.length) % tabs.length;
    e.preventDefault();
    openSettingsSection(tabs[next].dataset.stTab);
    tabs[next].focus();
  });
  let initialTab = "general";
  try { initialTab = localStorage.getItem("moltskin.settings_tab") || "general"; } catch (_) {}
  openSettingsSection(SETTINGS_TABS.includes(initialTab) ? initialTab : "general");
}

function _renderBitbrowserCompat(data) {
  if (!data) return;
  const enabled = Boolean(data.enabled);
  const running = Boolean(data.running);
  const port = Number(data.port || 54345);
  const origin = window.location.origin || "http://127.0.0.1:8765";

  if ($("bbCompatEnabled")) $("bbCompatEnabled").value = enabled ? "true" : "false";
  if ($("bbCompatEnabledSwitch")) $("bbCompatEnabledSwitch").setAttribute("aria-checked", enabled ? "true" : "false");
  if ($("bbCompatPort")) $("bbCompatPort").value = String(port);
  if ($("bbCompatAuthUrl")) $("bbCompatAuthUrl").value = `${origin}/api/v1/compat/bitbrowser`;
  if ($("bbCompatBridgeUrl")) $("bbCompatBridgeUrl").value = `http://127.0.0.1:${port}`;

  const pill = $("bbCompatStatusPill");
  if (pill) {
    if (running) {
      pill.textContent = `监听中 · 127.0.0.1:${port}`;
      pill.classList.add("ok");
    } else if (enabled && data.last_error) {
      pill.textContent = "端口占用 / 启动失败";
      pill.classList.remove("ok");
    } else {
      pill.textContent = "已关闭 · 仅鉴权路由可用";
      pill.classList.remove("ok");
    }
  }
  if ($("bbCompatMsg") && data.last_error) {
    $("bbCompatMsg").textContent = data.last_error;
  }
}

async function loadBitbrowserCompatStatus() {
  if (!$("bitbrowserCompatCard")) return;
  try {
    const data = await api("/compat/bitbrowser/status");
    _renderBitbrowserCompat(data);
  } catch { /* non-fatal */ }
}

if ($("bbCompatSaveBtn")) {
  $("bbCompatSaveBtn").onclick = async () => {
    const btn = $("bbCompatSaveBtn");
    const enabled = $("bbCompatEnabled")?.value === "true";
    const port = Number($("bbCompatPort")?.value || 54345);
    if (!Number.isInteger(port) || port < 1024 || port > 65535) {
      return toast("兼容端口必须是 1024-65535 之间的整数", true);
    }
    btn.disabled = true;
    btn.textContent = "保存中…";
    try {
      const data = await api("/compat/bitbrowser/config", {
        method: "PUT",
        body: JSON.stringify({ enabled, port }),
      });
      _renderBitbrowserCompat(data);
      toast(data?.running
        ? `已开启 BitBrowser 兼容端口：http://127.0.0.1:${data.port}`
        : "已关闭本地 54345 兼容端口（鉴权兼容路由仍可用）");
    } catch (err) {
      toast(err.message || "保存 BitBrowser 兼容配置失败", true);
    } finally {
      btn.disabled = false;
      btn.textContent = "保存兼容配置";
    }
  };
}

if ($("bbCompatCopyAuthBtn")) {
  $("bbCompatCopyAuthBtn").onclick = async () => {
    try {
      await navigator.clipboard.writeText($("bbCompatAuthUrl")?.value || "");
      toast("已复制鉴权兼容接口地址");
    } catch { toast("复制失败", true); }
  };
}
if ($("bbCompatCopyBridgeBtn")) {
  $("bbCompatCopyBridgeBtn").onclick = async () => {
    try {
      await navigator.clipboard.writeText($("bbCompatBridgeUrl")?.value || "");
      toast("已复制 BitBrowser 兼容端口地址");
    } catch { toast("复制失败", true); }
  };
}
if ($("bbCompatCopyPyBtn")) {
  $("bbCompatCopyPyBtn").onclick = async () => {
    const base = $("bbCompatEnabled")?.value === "true"
      ? ($("bbCompatBridgeUrl")?.value || "http://127.0.0.1:54345")
      : ($("bbCompatAuthUrl")?.value || "http://127.0.0.1:8765/api/v1/compat/bitbrowser");
    const needsAuth = base.includes("/api/v1/compat/bitbrowser");
    const snippet = [
      "import requests",
      "from playwright.sync_api import sync_playwright",
      "",
      `BASE = "${base}"`,
      needsAuth ? 'HEADERS = {"Authorization": "Bearer <YOUR_MOLTSKIN_TOKEN>"}' : "HEADERS = {}",
      'res = requests.post(f"{BASE}/browser/open", json={"id": "<PROFILE_ID_OR_NAME>"}, headers=HEADERS).json()',
      'assert res["success"], res',
      'ws = res["data"]["ws"]',
      "with sync_playwright() as p:",
      "    browser = p.chromium.connect_over_cdp(ws)",
      "    page = browser.contexts[0].pages[0]",
      '    page.goto("https://example.com")',
    ].join("\n");
    try {
      await navigator.clipboard.writeText(snippet);
      toast("已复制 Playwright 接入示例代码");
    } catch { toast("复制失败", true); }
  };
}

$("uploadExtBtn").onclick = () => $("extFile").click();
$("emptyExtAdd").onclick = (e) => { e.stopPropagation(); $("extFile").click(); };
if ($("extDropzone")) {
  const dz = $("extDropzone");
  dz.addEventListener("click", (e) => {
    if (!e.target.closest("button")) $("extFile").click();
  });
  dz.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("extFile").click(); }
  });
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
  }));
  dz.addEventListener("drop", (e) => {
    const f = e.dataTransfer?.files?.[0];
    if (f) uploadExtensionFile(f);
  });
}
$("extFile").addEventListener("change", (e) => uploadExtensionFile(e.target.files[0]));

$("refreshExtensions").onclick = () => loadExtensions();

let assigningExtId = null;
function openExtAssignModal(ext) {
  if (!ext) return;
  if (!state.profiles.length) return toast("当前还没有创建浏览器窗口", true);
  assigningExtId = ext.id;
  $("extAssignTitle").textContent = `分配扩展 · ${ext.name}`;
  const selected = new Set(ext.profile_ids || []);
  const ordered = state.profiles.toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
  const groups = state.groups || [];

  $("extAssignGroupBar").innerHTML = `
    <button type="button" class="btn small" data-ext-sel="all">全选</button>
    <button type="button" class="btn small" data-ext-sel="none">清空</button>
    ${groups.map((g) => `<button type="button" class="btn small ghost" data-ext-grp="${esc(g.id)}">+ ${esc(g.name)}</button>`).join("")}
  `;

  $("extAssignList").innerHTML = ordered.map((p) => `
    <label class="ext-assign-row">
      <input type="checkbox" data-ext-pid="${esc(p.id)}" data-grp-id="${esc(p.group?.id || "")}" ${selected.has(p.id) ? "checked" : ""}>
      ${typeof agentAvatar === "function" ? agentAvatar(p, true) : ""}
      <span class="seq">#${profileSeq(p.id)}</span>
      <span class="nm">${esc(p.name)}</span>
      ${p.status === "running" ? `<span class="muted" style="font-size:11px;flex:none">运行中·重启生效</span>` : ""}
      <span class="grp">${esc(p.group?.name || "未归组")}</span>
    </label>
  `).join("");

  const syncCount = () => {
    const cnt = $("extAssignList").querySelectorAll("input:checked").length;
    $("extAssignCount").textContent = `已选 ${cnt} / ${ordered.length} 个窗口`;
  };
  syncCount();
  $("extAssignList").onchange = syncCount;
  $("extAssignGroupBar").onclick = (ev) => {
    const selBtn = ev.target.closest("[data-ext-sel]");
    const grpBtn = ev.target.closest("[data-ext-grp]");
    if (selBtn) {
      const check = selBtn.dataset.extSel === "all";
      $("extAssignList").querySelectorAll("input[type='checkbox']").forEach((cb) => { cb.checked = check; });
      syncCount();
    } else if (grpBtn) {
      const gid = grpBtn.dataset.extGrp;
      $("extAssignList").querySelectorAll(`input[data-grp-id="${CSS.escape(gid)}"]`).forEach((cb) => { cb.checked = true; });
      syncCount();
    }
  };
  openModal("extAssignMask");
}

if ($("saveExtAssignBtn")) {
  $("saveExtAssignBtn").onclick = async () => {
    if (!assigningExtId) return;
    const pids = [...$("extAssignList").querySelectorAll("input:checked")].map((cb) => cb.dataset.extPid);
    const btn = $("saveExtAssignBtn");
    btn.disabled = true;
    try {
      const res = await api(`/extensions/${encodeURIComponent(assigningExtId)}/profiles`, {
        method: "PUT",
        body: JSON.stringify({ profile_ids: pids }),
      });
      closeModal("extAssignMask");
      const note = res.running_affected ? `（${res.running_affected} 个运行中窗口将在下次重启后生效）` : "";
      toast(`已分配至 ${res.profile_ids.length} 个窗口${note}`);
      await loadExtensions();
      await refresh();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  };
}

$("extGrid").addEventListener("change", async (e) => {
  const toggle = e.target.closest("[data-ext-enable]");
  if (!toggle) return;
  try {
    await api(`/extensions/${encodeURIComponent(toggle.dataset.extEnable)}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled: toggle.checked }),
    });
    await loadExtensions();
  } catch (err) {
    toast(err.message, true);
    toggle.checked = !toggle.checked;
  }
});

$("extGrid").addEventListener("click", async (e) => {
  const del = e.target.closest("[data-ext-del]");
  const assign = e.target.closest("[data-ext-assign]");
  if (del) {
    const ext = state.extensions.find((x) => x.id === del.dataset.extDel);
    const ok = await askConfirm({
      title: "删除扩展",
      text: `删除「<b>${esc(ext?.name || "")}</b>」？已分配该扩展的环境将不再加载它。`,
      okText: "删除", danger: true,
    });
    if (!ok) return;
    try {
      await api(`/extensions/${ext.id}`, { method: "DELETE" });
      toast("已删除");
      await loadExtensions();
      await refresh();
    } catch (err) { toast(err.message, true); }
    return;
  }
  if (assign) {
    const ext = state.extensions.find((x) => x.id === assign.dataset.extAssign);
    openExtAssignModal(ext);
  }
});

/* 环境详情里的扩展选择 */
async function loadDetailExtensions(id) {
  const box = $("detailExtensions");
  box.innerHTML = '<span class="muted">加载中…</span>';
  try {
    const [all, current] = await Promise.all([
      Promise.resolve(state.extensions.length ? state.extensions : api("/extensions")),
      api(`/profiles/${id}/extensions`),
    ]);
    state.extensions = all;
    if (!all.length) {
      box.innerHTML = '<span class="muted">还没有扩展，先去「扩展中心」上传</span>';
      return;
    }
    const selected = new Set(current.ids);
    box.innerHTML = all.map((e) => `<label class="ext-option">
      <input type="checkbox" data-ext-toggle="${e.id}" ${selected.has(e.id) ? "checked" : ""}>
      <span class="grow">${esc(e.name)}${e.version ? ` · v${esc(e.version)}` : ""}</span>
    </label>`).join("");
  } catch (err) {
    box.innerHTML = `<div class="check-warning">${esc(err.message)}</div>`;
  }
}

$("reloadExtBtn").onclick = () => detailId && loadDetailExtensions(detailId);
$("detailExtensions").addEventListener("change", async (e) => {
  const box = e.target.closest("[data-ext-toggle]");
  if (!box || !detailId) return;
  const ids = [...$("detailExtensions").querySelectorAll("[data-ext-toggle]")]
    .filter((el) => el.checked)
    .map((el) => el.dataset.extToggle);
  try {
    await api(`/profiles/${detailId}/extensions`, { method: "PUT", body: JSON.stringify({ ids }) });
    toast("扩展已更新，重启窗口后生效");
    await loadExtensions();
  } catch (err) {
    toast(err.message, true);
    box.checked = !box.checked;
  }
});

/* ---------------- 环境同步 ---------------- */
async function loadStateSize(id) {
  const box = $("stateSize");
  try {
    const data = await api(`/profiles/${id}/state-size`);
    const mb = (n) => (n > 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(0, Math.round(n / 1024))} KB`);
    box.textContent = `Cookie ${mb(data.cookies_bytes)} · localStorage / IndexedDB ${mb(data.storage_bytes)}`;
  } catch (err) {
    box.textContent = err.message;
  }
}

$("stateSizeRefresh").onclick = () => detailId && loadStateSize(detailId);

$("syncStateBtn").onclick = async () => {
  if (!detailId) return;
  const others = state.profiles.filter((p) => p.id !== detailId);
  if (!others.length) return toast("没有其他环境可同步", true);
  const source = await askChoose({
    title: "同步登录态",
    label: "源环境（会覆盖当前环境的 Cookie 与本地存储）",
    options: others.map((p) => ({ value: p.id, label: `${p.name} · ${p.group?.name || "未分组"}` })),
  });
  if (!source || !source.value) return;
  const parts = await askChoose({
    title: "同步范围",
    label: "选择要同步的内容",
    options: [
      { value: "cookies,storage", label: "全部（Cookie + localStorage / IndexedDB）" },
      { value: "cookies", label: "只同步 Cookie" },
      { value: "storage", label: "只同步 localStorage / IndexedDB" },
    ],
  });
  if (!parts) return;
  const ok = await askConfirm({
    title: "确认覆盖",
    text: "当前环境对应数据会被源环境覆盖，操作不可撤销。",
    okText: "覆盖同步", danger: true,
  });
  if (!ok) return;
  try {
    const result = await api(`/profiles/${detailId}/sync-from/${source.value}?parts=${encodeURIComponent(parts.value)}`, { method: "POST" });
    toast(`已同步 ${result.cookies} 条 Cookie${result.storage ? " 与本地存储" : ""}`);
    await loadStateSize(detailId);
    await loadCookieSummary(detailId);
  } catch (err) { toast(err.message, true); }
};

/* ---------------- 从本地浏览器目录导入（AdsPower / Chrome / Chromium） ---------------- */
let _localDirScanData = null;

function _fmtLocalBytes(n) {
  if (!n || n <= 0) return "0 KB";
  if (n >= 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(n / 1024))} KB`;
}

function _resetLocalDirModal() {
  _localDirScanData = null;
  if ($("localDirWarn")) { $("localDirWarn").hidden = true; $("localDirWarn").textContent = ""; }
  if ($("localDirForceWrap")) $("localDirForceWrap").hidden = true;
  if ($("localDirForceRunning")) $("localDirForceRunning").checked = false;
  if ($("localDirPartsWrap")) $("localDirPartsWrap").hidden = true;
  if ($("localDirAdvancedWrap")) $("localDirAdvancedWrap").open = false;
  if ($("localDirSubmitBtn")) $("localDirSubmitBtn").disabled = true;
  if ($("localDirPreview")) {
    $("localDirPreview").textContent = "选择或粘贴本地浏览器配置目录后点击「扫描目录」，查看可导入的 LocalStorage、IndexedDB、书签、历史与密码兼容状态。";
  }
}

$("importLocalDirBtn")?.addEventListener("click", () => {
  if (!detailId) return;
  const p = state.profiles.find((x) => x.id === detailId);
  if (p && p.status === "running") {
    return toast("请先关闭当前浏览器窗口，再导入本地配置目录数据", true);
  }
  _resetLocalDirModal();
  openModal("localDirImportMask", $("localDirPath"));
});

async function scanLocalProfileDir() {
  if (!detailId) return;
  const rawPath = ($("localDirPath")?.value || "").trim();
  if (!rawPath) return toast("请先选择或输入本地浏览器配置目录路径", true);
  const scanBtn = $("localDirScanBtn");
  if (scanBtn) scanBtn.disabled = true;
  try {
    const data = await api(`/profiles/${detailId}/import-local-dir/inspect`, {
      method: "POST",
      body: JSON.stringify({ source_dir: rawPath }),
    });
    _localDirScanData = data;
    const warnBox = $("localDirWarn");
    const warns = [...(data.warnings || [])];
    if (warnBox) {
      if (warns.length) {
        warnBox.hidden = false;
        warnBox.textContent = warns.join(" ");
      } else {
        warnBox.hidden = true;
        warnBox.textContent = "";
      }
    }

    if ($("localDirForceWrap")) $("localDirForceWrap").hidden = !data.source_running;
    if ($("localDirForceRunning")) $("localDirForceRunning").checked = false;

    const st = data.storage || {};
    const bm = data.bookmarks || {};
    const hs = data.history || {};
    const ex = data.extensions_data || {};
    const ld = data.login_data || {};
    const ck = data.cookies || {};

    const fmtTag = st.local_storage_format === "leveldb" ? "LevelDB" : st.local_storage_format === "sqlite" ? "SQLite" : st.local_storage_format === "both" ? "LevelDB+SQLite" : "无";
    $("localDirPreview").textContent = `已识别目录：${data.profile_dir} · 网站存储 ${_fmtLocalBytes(st.bytes)}（${fmtTag}） · 书签 ${bm.count || 0} 条 · 历史 ${hs.count || 0} 条 · 密码 ${ld.count || 0} 条`;

    $("localDirPartStorage").disabled = !st.available;
    $("localDirPartStorage").checked = Boolean(st.available);
    $("localDirMetaStorage").textContent = st.available
      ? `检测到 ${_fmtLocalBytes(st.bytes)}（LocalStorage ${_fmtLocalBytes(st.local_storage_bytes)} · IndexedDB ${_fmtLocalBytes(st.indexeddb_bytes)} · SessionStorage ${_fmtLocalBytes(st.session_storage_bytes)}）`
      : "源目录未检测到网站存储数据";

    $("localDirPartBookmarks").disabled = !bm.available;
    $("localDirPartBookmarks").checked = Boolean(bm.available);
    $("localDirMetaBookmarks").textContent = bm.available
      ? `检测到 ${bm.count || 0} 条书签（${_fmtLocalBytes(bm.bytes)}），明文 JSON 直接生效`
      : "源目录未检测到书签文件";

    $("localDirPartHistory").disabled = !hs.available;
    $("localDirPartHistory").checked = Boolean(hs.available);
    $("localDirMetaHistory").textContent = hs.available
      ? `检测到 ${hs.count || 0} 条访问记录（${_fmtLocalBytes(hs.bytes)}），WAL 安全快照拷贝`
      : "源目录未检测到浏览历史";

    $("localDirPartExtData").disabled = !ex.available;
    $("localDirPartExtData").checked = false;
    const skippedExtNote = ex.skipped_internal_dirs?.length
      ? `（已自动跳过 Chromium 内部 ${ex.skipped_internal_dirs.join(" / ")}）`
      : "";
    $("localDirMetaExtData").textContent = ex.available
      ? `检测到 ${_fmtLocalBytes(ex.bytes)}（${(ex.dirs || []).join(" / ")}）${skippedExtNote}`
      : `源目录未检测到可迁移的扩展本地数据${skippedExtNote}`;

    $("localDirPartLoginData").disabled = !ld.available;
    $("localDirPartLoginData").checked = false;
    $("localDirMetaLoginData").textContent = ld.available
      ? `检测到 ${ld.count || 0} 条保存的登录（${_fmtLocalBytes(ld.bytes)}）。${ld.warning || "跨浏览器通常难以直接解密，建议导出 CSV 到密码保险箱。"}`
      : "源目录未检测到 Login Data 密码库";

    $("localDirPartCookies").disabled = !ck.available;
    $("localDirPartCookies").checked = false;
    const existingCkNote = data.target_has_cookies
      ? "⚠️ 注意：当前环境已有 Cookie（例如刚通过 TXT 导入），勾选此项会直接删除并覆盖！"
      : "";
    $("localDirMetaCookies").textContent = ck.available
      ? `${existingCkNote ? existingCkNote + " " : ""}检测到 ${ck.count || 0} 条本地 Cookie（${_fmtLocalBytes(ck.bytes)}）。${ck.warning || ""}`
      : "源目录未检测到本地 Cookies 数据库";
    if ($("localDirAdvancedWrap")) $("localDirAdvancedWrap").open = false;

    $("localDirPartsWrap").hidden = false;
    $("localDirSubmitBtn").disabled = false;
  } catch (err) {
    _resetLocalDirModal();
    toast(err.message, true);
  } finally {
    if (scanBtn) scanBtn.disabled = false;
  }
}

$("localDirPickBtn")?.addEventListener("click", async () => {
  const btn = $("localDirPickBtn");
  if (btn) btn.disabled = true;
  try {
    const res = await api("/system/pick-directory", {
      method: "POST",
      body: JSON.stringify({ prompt: "选择 AdsPower / Chrome 浏览器本地配置目录" }),
    });
    if (res && res.path) {
      $("localDirPath").value = res.path;
      await scanLocalProfileDir();
    } else if (res && res.supported === false) {
      toast("当前系统环境不支持弹窗选择文件夹，请直接粘贴本地目录路径", true);
    }
  } catch (err) {
    toast(err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
});

$("localDirScanBtn")?.addEventListener("click", scanLocalProfileDir);
$("localDirPath")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    scanLocalProfileDir();
  }
});

$("localDirSubmitBtn")?.addEventListener("click", async () => {
  if (!detailId || !_localDirScanData) return;
  const rawPath = ($("localDirPath")?.value || "").trim();
  const checkboxes = [
    $("localDirPartStorage"),
    $("localDirPartBookmarks"),
    $("localDirPartHistory"),
    $("localDirPartExtData"),
    $("localDirPartLoginData"),
    $("localDirPartCookies"),
  ];
  const parts = checkboxes.filter((el) => el && !el.disabled && el.checked).map((el) => el.value);
  if (!parts.length) return toast("请至少勾选一项要导入的数据", true);

  if (parts.includes("cookies")) {
    const ok = await askConfirm({
      title: "确认覆盖 Cookie",
      text: "你勾选了「本地 Cookies 数据库」，将覆盖当前窗口已有 Cookie（含之前通过表格/TXT 导入的 Cookie）。是否继续？",
      okText: "继续导入",
      danger: true,
    });
    if (!ok) return;
  }

  const forceRunning = Boolean($("localDirForceRunning")?.checked);
  if (_localDirScanData.source_running && !forceRunning) {
    return toast("源浏览器仍在运行中：请先关闭原窗口，或勾选「忽略运行锁强制导入」后再试", true);
  }

  const btn = $("localDirSubmitBtn");
  if (btn) btn.disabled = true;
  try {
    const res = await api(`/profiles/${detailId}/import-local-dir`, {
      method: "POST",
      body: JSON.stringify({ source_dir: rawPath, parts, force: forceRunning }),
    });
    closeModal("localDirImportMask");
    const summaryParts = [];
    if (res.imported_parts?.includes("storage")) summaryParts.push(`网站存储 ${_fmtLocalBytes(res.bytes_by_part?.storage)}`);
    if (res.imported_parts?.includes("bookmarks")) summaryParts.push(`书签 ${res.counts?.bookmarks || 0} 条`);
    if (res.imported_parts?.includes("history")) summaryParts.push(`历史 ${res.counts?.history || 0} 条`);
    if (res.imported_parts?.includes("extensions_data")) summaryParts.push(`扩展数据 ${_fmtLocalBytes(res.bytes_by_part?.extensions_data)}`);
    if (res.imported_parts?.includes("login_data")) summaryParts.push(`密码库 ${res.counts?.login_data || 0} 条`);
    if (res.imported_parts?.includes("cookies")) summaryParts.push(`本地 Cookie ${res.counts?.cookies || 0} 条`);
    toast(`已导入：${summaryParts.join(" · ") || _fmtLocalBytes(res.bytes)}`);
    if (res.warnings?.length) {
      toast(res.warnings[0], true);
    }
    await loadStateSize(detailId);
    await loadCookieSummary(detailId);
  } catch (err) {
    toast(err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
});

/* ---------------- 批量本地目录匹配导入（AdsPower 缓存补录，Issue #36） ---------------- */
function _bldCsvCell(v) {
  let s = String(v ?? "");
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  if (/[",\n\r]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
  return s;
}

window.downloadBatchImportCsv = function downloadBatchImportCsv(filename, headers, rows) {
  const lines = [headers.map(_bldCsvCell).join(",")];
  for (const r of rows) lines.push(r.map(_bldCsvCell).join(","));
  const blob = new Blob(["\uFEFF" + lines.join("\n")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

window.runBatchLocalDirImport = async function runBatchLocalDirImport(items, parts, opts = {}) {
  const force = Boolean(opts.force);
  const shouldStop = typeof opts.shouldStop === "function" ? opts.shouldStop : () => false;
  const onProgress = typeof opts.onProgress === "function" ? opts.onProgress : () => {};
  const onItemStatus = typeof opts.onItemStatus === "function" ? opts.onItemStatus : () => {};
  let succeeded = 0;
  let failed = 0;
  let stopped = false;
  const errors = [];
  const total = items.length;
  for (let i = 0; i < total; i += 1) {
    if (shouldStop()) {
      stopped = true;
      break;
    }
    const it = items[i];
    onItemStatus(it, "running", "");
    onProgress({ index: i, done: i, total, current: it, succeeded, failed, stopped: false });
    try {
      await api(`/profiles/${encodeURIComponent(it.profile_id)}/import-local-dir`, {
        method: "POST",
        body: JSON.stringify({ source_dir: it.source_dir, parts, force }),
      });
      succeeded += 1;
      onItemStatus(it, "done", "");
    } catch (err) {
      failed += 1;
      const reason = err?.message || "导入失败";
      errors.push({
        profile_id: it.profile_id,
        profile_name: it.profile_name || it.profile_id,
        folder_name: it.folder_name || "",
        source_dir: it.source_dir || "",
        reason,
      });
      onItemStatus(it, "failed", reason);
    }
    onProgress({ index: i + 1, done: i + 1, total, current: it, succeeded, failed, stopped: false });
  }
  return { total, succeeded, failed, stopped, errors };
};

let _bldMatched = [];
let _bldScanData = null;
let _bldLastErrors = [];
let _bldPwdData = null;
let _bldExtData = null;
let _bldBusy = false;
let _bldStopFlag = false;
let _bldPwdStopFlag = false;
let _bldPrefixTouched = false;

function _bldSelectedParts() {
  const out = [];
  if ($("bldPartStorage")?.checked) out.push("storage");
  if ($("bldPartBookmarks")?.checked) out.push("bookmarks");
  if ($("bldPartHistory")?.checked) out.push("history");
  return out;
}

function _bldUpdateRunBtn() {
  const btn = $("bldRunBtn");
  if (!btn) return;
  const checked = [...document.querySelectorAll(".bld-row-check:checked")].length;
  btn.disabled = _bldBusy || checked === 0;
  btn.textContent = _bldBusy ? "正在导入…" : (checked ? `开始批量导入 (${checked})` : "开始批量导入");
}

function _bldIsCoveredByHistory(m, parts) {
  if (!m || !Array.isArray(parts) || !parts.length) return false;
  const done = Array.isArray(m.last_imported_parts) ? m.last_imported_parts : [];
  return parts.every((p) => done.includes(p));
}

function _bldApplySkipImportedChecks() {
  const skip = Boolean($("bldSkipImported")?.checked);
  const parts = _bldSelectedParts();
  document.querySelectorAll(".bld-row-check").forEach((cb) => {
    const m = _bldMatched[Number(cb.dataset.idx)];
    if (!m || m.target_running) return;
    const covered = _bldIsCoveredByHistory(m, parts);
    cb.checked = !(skip && covered);
    const cell = document.querySelector(`[data-bld-status="${CSS.escape(m.profile_id)}"]`);
    if (cell && cell.textContent !== "导入中…" && cell.textContent !== "失败") {
      if (m.source_running) { cell.textContent = "源目录运行中"; cell.style.color = "#d97706"; }
      else if (covered) { cell.textContent = "已导入（跳过）"; cell.style.color = "#64748b"; }
      else if (m.already_imported) { cell.textContent = "可补录（缺项）"; cell.style.color = "#2563eb"; }
      else { cell.textContent = "可导入"; cell.style.color = "#16a34a"; }
    }
  });
  if ($("bldSelectAll")) {
    const enabled = [...document.querySelectorAll(".bld-row-check:not(:disabled)")];
    $("bldSelectAll").checked = enabled.length > 0 && enabled.every((cb) => cb.checked);
  }
  _bldUpdateRunBtn();
}

function _bldRenderIssues(openIfErrors = false) {
  const wrap = $("bldIssuesWrap");
  const titleEl = $("bldIssuesTitle");
  const listEl = $("bldIssuesList");
  if (!wrap || !titleEl || !listEl) return;
  const lines = [];
  const addLine = (tag, color, name, detail) => {
    lines.push(`<div><span style="display:inline-block;padding:0 5px;border-radius:4px;font-size:10.5px;margin-right:6px;background:${color}1a;color:${color}">${esc(tag)}</span><span class="mono">${esc(name)}</span>${detail ? ` — ${esc(detail)}` : ""}</div>`);
  };
  for (const e of _bldLastErrors) addLine("失败", "#dc2626", e.folder_name || e.profile_name, `${e.profile_name}：${e.reason}`);
  for (const u of (_bldScanData?.unsupported_dirs || [])) addLine("不支持内核", "#7c3aed", u.folder_name, u.reason);
  for (const a of (_bldScanData?.ambiguous || [])) addLine("歧义跳过", "#d97706", a.folder_name, a.reason);
  for (const u of (_bldScanData?.unmatched_dirs || [])) addLine("未匹配", "#64748b", u.folder_name, "未找到对应的 external_id / 名称");
  if (!lines.length) {
    wrap.hidden = true;
    wrap.open = false;
    listEl.innerHTML = "";
    return;
  }
  const counts = [];
  if (_bldLastErrors.length) counts.push(`失败 ${_bldLastErrors.length}`);
  if (_bldScanData?.unsupported_dirs?.length) counts.push(`不支持内核 ${_bldScanData.unsupported_dirs.length}`);
  if (_bldScanData?.ambiguous?.length) counts.push(`歧义 ${_bldScanData.ambiguous.length}`);
  if (_bldScanData?.unmatched_dirs?.length) counts.push(`未匹配 ${_bldScanData.unmatched_dirs.length}`);
  titleEl.textContent = `异常与跳过明细（${counts.join(" · ")}）`;
  listEl.innerHTML = lines.slice(0, 500).join("") + (lines.length > 500 ? `<div class="muted">…仅展示前 500 条，共 ${lines.length} 条，请点「导出结果报告 CSV」查看全部。</div>` : "");
  wrap.hidden = false;
  if (openIfErrors && _bldLastErrors.length) wrap.open = true;
}

function _bldSetRowStatus(profileId, state, reason) {
  const cell = document.querySelector(`[data-bld-status="${CSS.escape(profileId)}"]`);
  if (!cell) return;
  if (state === "running") {
    cell.textContent = "导入中…";
    cell.style.color = "var(--accent)";
    cell.title = "";
  } else if (state === "done") {
    cell.textContent = "已完成";
    cell.style.color = "#16a34a";
    cell.title = "";
  } else if (state === "failed") {
    cell.textContent = "失败";
    cell.style.color = "#dc2626";
    cell.title = reason || "";
  }
}

window.openBatchLocalDirModal = function openBatchLocalDirModal(initialRoot = "") {
  _bldMatched = [];
  _bldScanData = null;
  _bldLastErrors = [];
  _bldPwdData = null;
  _bldExtData = null;
  _bldBusy = false;
  _bldStopFlag = false;
  _bldPwdStopFlag = false;
  _bldPrefixTouched = false;
  if ($("bldRootPath")) $("bldRootPath").value = initialRoot || "";
  if ($("bldPartStorage")) $("bldPartStorage").checked = true;
  if ($("bldPartBookmarks")) $("bldPartBookmarks").checked = true;
  if ($("bldPartHistory")) $("bldPartHistory").checked = true;
  if ($("bldAllowPrefix")) $("bldAllowPrefix").checked = false;
  if ($("bldSkipImported")) $("bldSkipImported").checked = true;
  if ($("bldForceRunning")) $("bldForceRunning").checked = false;
  if ($("bldPreviewWrap")) $("bldPreviewWrap").hidden = true;
  if ($("bldPreviewRows")) $("bldPreviewRows").innerHTML = "";
  if ($("bldExtrasBar")) $("bldExtrasBar").hidden = true;
  if ($("bldRetryFailedBtn")) $("bldRetryFailedBtn").hidden = true;
  if ($("bldIssuesWrap")) { $("bldIssuesWrap").hidden = true; $("bldIssuesWrap").open = false; }
  if ($("bldPwdPanel")) $("bldPwdPanel").hidden = true;
  if ($("bldExtPanel")) $("bldExtPanel").hidden = true;
  if ($("bldProgressWrap")) $("bldProgressWrap").hidden = true;
  if ($("bldStopBtn")) $("bldStopBtn").hidden = true;
  if ($("bldSummary")) {
    $("bldSummary").textContent = "选择总目录后点击「扫描匹配」，即可为已导入的窗口批量补录存储、书签与历史（不会覆盖 TXT 导入的 Cookie）。";
  }
  _bldUpdateRunBtn();
  openModal("batchLocalDirMask", $("bldRootPath"));
};

async function _scanBatchLocalDir() {
  const raw = ($("bldRootPath")?.value || "").trim();
  if (!raw) return toast("请先选择或输入 AdsPower / Chromium 缓存总目录", true);
  const btn = $("bldScanBtn");
  if (btn) btn.disabled = true;
  try {
    const reqBody = { root_dir: raw };
    if (_bldPrefixTouched && $("bldAllowPrefix")) {
      reqBody.allow_prefix_match = Boolean($("bldAllowPrefix").checked);
    }
    const data = await api("/import-local-dir/batch-scan", {
      method: "POST",
      body: JSON.stringify(reqBody),
    });
    _bldScanData = data;
    if (!_bldPrefixTouched && $("bldAllowPrefix") && typeof data.prefix_match_enabled === "boolean") {
      $("bldAllowPrefix").checked = data.prefix_match_enabled;
    }
    _bldLastErrors = [];
    _bldPwdData = null;
    _bldExtData = null;
    if ($("bldPwdPanel")) $("bldPwdPanel").hidden = true;
    if ($("bldExtPanel")) $("bldExtPanel").hidden = true;
    if ($("bldRetryFailedBtn")) $("bldRetryFailedBtn").hidden = true;
    const s = data.summary || {};
    _bldMatched = Array.isArray(data.matched) ? data.matched : [];
    const extraNotes = [];
    if (s.already_imported_count) extraNotes.push(`已导入 ${s.already_imported_count}`);
    if (s.ambiguous_count) extraNotes.push(`歧义跳过 ${s.ambiguous_count}`);
    if (s.unsupported_count) extraNotes.push(`不支持内核 ${s.unsupported_count}`);
    if (s.running_target_count) extraNotes.push(`目标运行中 ${s.running_target_count}`);
    if (s.running_source_count) extraNotes.push(`源目录运行中 ${s.running_source_count}`);
    $("bldSummary").textContent = `扫描目录：${data.root_dir} · 共发现 ${s.total_dirs || 0} 个 Chromium 子目录，成功匹配 ${s.matched_count || 0} 个，未匹配 ${s.unmatched_count || 0} 个${extraNotes.length ? `（${extraNotes.join(" · ")}）` : ""}。`;

    const partLabels = { storage: "存储", bookmarks: "书签", history: "历史" };
    const matchLabels = {
      external_id: "外部编号",
      external_id_prefix: "编号前缀",
      name: "窗口名称",
      id: "环境 ID",
    };
    const skipImported = Boolean($("bldSkipImported")?.checked);
    const rowsHtml = _bldMatched.map((m, idx) => {
      const safeAvail = (m.available_parts || []).filter((p) => partLabels[p]).map((p) => partLabels[p]).join(" / ") || "无安全项";
      const matchTxt = (matchLabels[m.match_by] || m.match_by) + (m.is_flower && data.source_hint === "adspower" ? " (Flower)" : "");
      const covered = _bldIsCoveredByHistory(m, _bldSelectedParts());
      let stText = "可导入";
      let stStyle = "color:#16a34a";
      if (m.target_running) { stText = "目标运行中"; stStyle = "color:#d97706"; }
      else if (m.source_running) { stText = "源目录运行中"; stStyle = "color:#d97706"; }
      else if (covered) { stText = "已导入（跳过）"; stStyle = "color:#64748b"; }
      else if (m.already_imported) { stText = "可补录（缺项）"; stStyle = "color:#2563eb"; }
      const checked = !m.target_running && !(skipImported && covered);
      return `<tr>
        <td style="text-align:center"><input type="checkbox" class="bld-row-check" data-idx="${idx}" ${m.target_running ? "disabled" : (checked ? "checked" : "")}></td>
        <td class="mono" style="font-size:12px">${esc(m.folder_name)}</td>
        <td>${esc(m.profile_name)}</td>
        <td class="muted">${esc(matchTxt)}</td>
        <td class="muted">${esc(safeAvail)}</td>
        <td data-bld-status="${esc(m.profile_id)}" style="${stStyle}">${esc(stText)}</td>
      </tr>`;
    }).join("");
    if ($("bldPreviewRows")) $("bldPreviewRows").innerHTML = rowsHtml;
    if ($("bldPreviewWrap")) $("bldPreviewWrap").hidden = _bldMatched.length === 0;
    const hasAnything = _bldMatched.length > 0 || (s.unmatched_count || 0) > 0 || (s.ambiguous_count || 0) > 0 || (s.unsupported_count || 0) > 0;
    if ($("bldExtrasBar")) $("bldExtrasBar").hidden = !hasAnything;
    if ($("bldScanPwdBtn")) $("bldScanPwdBtn").disabled = _bldMatched.length === 0;
    if ($("bldScanExtBtn")) $("bldScanExtBtn").disabled = _bldMatched.length === 0;
    _bldApplySkipImportedChecks();
    _bldRenderIssues(false);
  } catch (err) {
    toast(err.message || "扫描失败", true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function _runBatchSelected(selected) {
  if (_bldBusy || !selected.length) return;
  const parts = _bldSelectedParts();
  if (!parts.length) return toast("请至少勾选一项要导入的数据", true);
  const force = Boolean($("bldForceRunning")?.checked);
  _bldBusy = true;
  _bldStopFlag = false;
  _bldUpdateRunBtn();
  if ($("bldStopBtn")) $("bldStopBtn").hidden = false;
  if ($("bldProgressWrap")) $("bldProgressWrap").hidden = false;
  if ($("bldRetryFailedBtn")) $("bldRetryFailedBtn").hidden = true;
  try {
    const res = await window.runBatchLocalDirImport(selected, parts, {
      force,
      shouldStop: () => _bldStopFlag,
      onItemStatus: (it, st, reason) => {
        _bldSetRowStatus(it.profile_id, st, reason);
        if (st === "done") {
          const merged = new Set([...(it.last_imported_parts || []), ...parts]);
          it.last_imported_parts = [...merged];
          it.already_imported = merged.size > 0;
        }
      },
      onProgress: ({ done, total, current, succeeded, failed }) => {
        const pct = total ? Math.round((done * 100) / total) : 100;
        if ($("bldProgressBar")) $("bldProgressBar").style.width = `${pct}%`;
        if ($("bldProgressText")) $("bldProgressText").textContent = `正在导入 ${done} / ${total}（成功 ${succeeded} · 失败 ${failed}）：${current?.profile_name || ""}`;
      },
    });
    _bldLastErrors = res.errors || [];
    const suffix = res.stopped ? "（已手动停止，下次可点「扫描匹配」自动跳过已完成项）" : "";
    if ($("bldProgressText")) $("bldProgressText").textContent = `批量导入完成：成功 ${res.succeeded} / ${res.total}，失败 ${res.failed}。${suffix}`;
    if ($("bldRetryFailedBtn")) $("bldRetryFailedBtn").hidden = _bldLastErrors.length === 0;
    _bldRenderIssues(true);
    toast(`批量本地目录导入完成：成功 ${res.succeeded}，失败 ${res.failed}`, res.failed > 0);
    if (typeof refresh === "function") await refresh({ silent: true });
  } finally {
    _bldBusy = false;
    if ($("bldStopBtn")) $("bldStopBtn").hidden = true;
    _bldApplySkipImportedChecks();
  }
}

$("bldPickBtn")?.addEventListener("click", async () => {
  const btn = $("bldPickBtn");
  if (btn) btn.disabled = true;
  try {
    const res = await api("/system/pick-directory", {
      method: "POST",
      body: JSON.stringify({ prompt: "选择本地浏览器缓存总目录（如 cache、browser_profiles 或 cwd_global/source/cache）" }),
    });
    if (res && res.path) {
      $("bldRootPath").value = res.path;
      await _scanBatchLocalDir();
    } else if (res && res.supported === false) {
      toast("当前系统环境不支持弹窗选择文件夹，请直接粘贴总目录路径", true);
    }
  } catch (err) {
    toast(err.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
});
$("bldScanBtn")?.addEventListener("click", _scanBatchLocalDir);
$("bldRootPath")?.addEventListener("input", () => { _bldPrefixTouched = false; });
$("bldAllowPrefix")?.addEventListener("change", () => {
  _bldPrefixTouched = true;
  if (_bldScanData) _scanBatchLocalDir();
});
$("bldSkipImported")?.addEventListener("change", _bldApplySkipImportedChecks);
$("bldPartStorage")?.addEventListener("change", _bldApplySkipImportedChecks);
$("bldPartBookmarks")?.addEventListener("change", _bldApplySkipImportedChecks);
$("bldPartHistory")?.addEventListener("change", _bldApplySkipImportedChecks);
$("bldSelectAll")?.addEventListener("change", (e) => {
  document.querySelectorAll(".bld-row-check:not(:disabled)").forEach((cb) => { cb.checked = e.target.checked; });
  _bldUpdateRunBtn();
});
$("bldPreviewRows")?.addEventListener("change", (e) => {
  if (e.target.classList?.contains("bld-row-check")) _bldUpdateRunBtn();
});
$("bldStopBtn")?.addEventListener("click", () => { _bldStopFlag = true; });
$("bldRunBtn")?.addEventListener("click", async () => {
  const selected = [...document.querySelectorAll(".bld-row-check:checked")].map((cb) => _bldMatched[Number(cb.dataset.idx)]).filter(Boolean);
  await _runBatchSelected(selected);
});
$("bldRetryFailedBtn")?.addEventListener("click", async () => {
  const failIds = new Set(_bldLastErrors.map((e) => e.profile_id));
  const retryItems = _bldMatched.filter((m) => failIds.has(m.profile_id) && !m.target_running);
  if (!retryItems.length) return toast("没有可重试的失败项", true);
  await _runBatchSelected(retryItems);
});
$("bldExportCsvBtn")?.addEventListener("click", () => {
  const rows = [];
  for (const e of _bldLastErrors) rows.push(["失败", e.folder_name, e.profile_name, e.profile_id, e.reason, e.source_dir]);
  for (const u of (_bldScanData?.unsupported_dirs || [])) rows.push(["不支持内核", u.folder_name, "", "", u.reason, u.source_dir]);
  for (const a of (_bldScanData?.ambiguous || [])) rows.push(["歧义跳过", a.folder_name, "", "", a.reason, a.source_dir]);
  for (const u of (_bldScanData?.unmatched_dirs || [])) rows.push(["未匹配", u.folder_name, "", "", "未找到对应的 external_id / 名称", u.source_dir]);
  for (const m of _bldMatched) {
    if (_bldLastErrors.some((e) => e.profile_id === m.profile_id)) continue;
    rows.push([m.already_imported ? "已导入" : "已匹配", m.folder_name, m.profile_name, m.profile_id, m.match_by, m.source_dir]);
  }
  window.downloadBatchImportCsv("moltskin-local-dir-report.csv", ["状态", "子目录名", "窗口名称", "环境ID", "说明", "源路径"], rows);
});

$("bldPwdStopBtn")?.addEventListener("click", () => { _bldPwdStopFlag = true; });
$("bldScanPwdBtn")?.addEventListener("click", async () => {
  if (!_bldMatched.length) return;
  const btn = $("bldScanPwdBtn");
  const stopBtn = $("bldPwdStopBtn");
  btn.disabled = true;
  _bldPwdStopFlag = false;
  if (stopBtn) stopBtn.hidden = false;
  if ($("bldPwdPanel")) $("bldPwdPanel").hidden = false;
  if ($("bldImportPwdBtn")) $("bldImportPwdBtn").hidden = true;
  if ($("bldExportPwdCsvBtn")) $("bldExportPwdCsvBtn").hidden = true;
  if ($("bldPwdTableWrap")) $("bldPwdTableWrap").hidden = true;
  try {
    const allItems = _bldMatched.map((m) => ({ profile_id: m.profile_id, profile_name: m.profile_name, source_dir: m.source_dir }));
    const chunkSize = 25;
    const aggSummary = {
      profiles_scanned: 0,
      profiles_with_passwords: 0,
      total_entries: 0,
      decryptable_entries: 0,
      undecryptable_entries: 0,
      encryption_kinds: {},
      local_state_sample: null,
      inventory_truncated: false,
    };
    const aggProfiles = [];
    const aggInventory = [];
    const maxInv = 20000;
    let stopped = false;
    for (let i = 0; i < allItems.length; i += chunkSize) {
      if (_bldPwdStopFlag) { stopped = true; break; }
      const batch = allItems.slice(i, i + chunkSize);
      if ($("bldPwdSummary")) $("bldPwdSummary").textContent = `正在扫描密码清单 ${Math.min(i + batch.length, allItems.length)} / ${allItems.length}…`;
      const chunk = await api("/import-local-dir/passwords/scan", { method: "POST", body: JSON.stringify({ items: batch }) });
      const cs = chunk.summary || {};
      aggSummary.profiles_scanned += cs.profiles_scanned || 0;
      aggSummary.profiles_with_passwords += cs.profiles_with_passwords || 0;
      aggSummary.total_entries += cs.total_entries || 0;
      aggSummary.decryptable_entries += cs.decryptable_entries || 0;
      aggSummary.undecryptable_entries += cs.undecryptable_entries || 0;
      for (const [k, v] of Object.entries(cs.encryption_kinds || {})) {
        aggSummary.encryption_kinds[k] = (aggSummary.encryption_kinds[k] || 0) + v;
      }
      if (!aggSummary.local_state_sample && cs.local_state_sample) aggSummary.local_state_sample = cs.local_state_sample;
      if (cs.inventory_truncated) aggSummary.inventory_truncated = true;
      aggProfiles.push(...(chunk.profiles || []));
      for (const row of (chunk.inventory || [])) {
        if (aggInventory.length < maxInv) aggInventory.push(row);
        else aggSummary.inventory_truncated = true;
      }
    }
    _bldPwdData = { summary: aggSummary, profiles: aggProfiles, inventory: aggInventory };
    const kinds = Object.entries(aggSummary.encryption_kinds).map(([k, v]) => `${k}: ${v}`).join("，");
    const ls = aggSummary.local_state_sample;
    const lsNote = ls ? ` Local State os_crypt: [${(ls.os_crypt_keys || []).join(", ") || "无"}].` : "";
    const stopNote = stopped ? "（已手动停止）" : "";
    $("bldPwdSummary").textContent = `已扫描 ${aggSummary.profiles_scanned} 个环境${stopNote}，其中 ${aggSummary.profiles_with_passwords} 个含密码，共 ${aggSummary.total_entries} 条（可离线解密 ${aggSummary.decryptable_entries} 条，不可离线解密 ${aggSummary.undecryptable_entries} 条）${kinds ? `；加密分布：${kinds}` : ""}。${lsNote}`;
    if ($("bldImportPwdBtn")) $("bldImportPwdBtn").hidden = !(aggSummary.decryptable_entries > 0);
    if ($("bldExportPwdCsvBtn")) $("bldExportPwdCsvBtn").hidden = !(aggInventory.length > 0);
    if ($("bldPwdRows")) {
      $("bldPwdRows").innerHTML = aggInventory.slice(0, 200).map((r) => `<tr>
        <td>${esc(r.profile_name)}</td>
        <td class="mono" style="font-size:11.5px">${esc(r.domain || r.site_url)}</td>
        <td class="mono" style="font-size:11.5px">${esc(r.username || "—")}</td>
        <td style="color:${r.decryptable ? "#16a34a" : "#d97706"}">${r.decryptable ? "可离线解密" : esc(r.encryption_kind)}</td>
      </tr>`).join("") + (aggInventory.length > 200 ? `<tr><td colspan="4" class="muted">仅预览前 200 条，共 ${aggInventory.length} 条，请导出 CSV 查看完整清单。</td></tr>` : "");
    }
    if ($("bldPwdTableWrap")) $("bldPwdTableWrap").hidden = aggInventory.length === 0;
  } catch (err) {
    toast(err.message || "扫描密码失败", true);
  } finally {
    btn.disabled = false;
    if (stopBtn) stopBtn.hidden = true;
  }
});
$("bldExportPwdCsvBtn")?.addEventListener("click", () => {
  const inv = _bldPwdData?.inventory || [];
  const rows = inv.map((r) => [r.profile_name, r.profile_id, r.domain, r.site_url, r.username, r.decryptable ? "可离线解密" : "需原浏览器导出", r.encryption_kind]);
  window.downloadBatchImportCsv("moltskin-password-inventory-no-secrets.csv", ["窗口名称", "环境ID", "域名", "网址", "用户名", "状态", "加密类型"], rows);
});
$("bldImportPwdBtn")?.addEventListener("click", async () => {
  if (!_bldMatched.length) return;
  const btn = $("bldImportPwdBtn");
  const stopBtn = $("bldPwdStopBtn");
  btn.disabled = true;
  _bldPwdStopFlag = false;
  if (stopBtn) stopBtn.hidden = false;
  try {
    const decPids = new Set((_bldPwdData?.profiles || []).filter((p) => p.decryptable > 0).map((p) => p.profile_id));
    const allItems = _bldMatched
      .filter((m) => decPids.size === 0 || decPids.has(m.profile_id))
      .map((m) => ({ profile_id: m.profile_id, profile_name: m.profile_name, source_dir: m.source_dir }));
    const chunkSize = 25;
    let created = 0, updated = 0, skipped = 0, undec = 0;
    let stopped = false;
    const baseText = ($("bldPwdSummary")?.textContent || "").replace(/\s*·\s*已导入保险箱.*$/, "");
    for (let i = 0; i < allItems.length; i += chunkSize) {
      if (_bldPwdStopFlag) { stopped = true; break; }
      const batch = allItems.slice(i, i + chunkSize);
      if ($("bldPwdSummary")) $("bldPwdSummary").textContent = `${baseText} · 正在导入密码 ${Math.min(i + batch.length, allItems.length)} / ${allItems.length}…`;
      const res = await api("/import-local-dir/passwords/import", { method: "POST", body: JSON.stringify({ items: batch }) });
      created += res.created || 0;
      updated += res.updated || 0;
      skipped += res.skipped || 0;
      undec += res.undecryptable_skipped || 0;
    }
    const stopNote = stopped ? "（已停止）" : "";
    toast(`密码保险箱导入完成${stopNote}：新增 ${created}，更新 ${updated}，跳过重复 ${skipped}，不可解密跳过 ${undec}`);
    if ($("bldPwdSummary")) $("bldPwdSummary").textContent = `${baseText} · 已导入保险箱${stopNote}：新增 ${created}，更新 ${updated}，跳过重复 ${skipped}，不可解密跳过 ${undec}。`;
  } catch (err) {
    toast(err.message || "导入密码失败", true);
  } finally {
    btn.disabled = false;
    if (stopBtn) stopBtn.hidden = true;
  }
});

$("bldScanExtBtn")?.addEventListener("click", async () => {
  if (!_bldMatched.length) return;
  const btn = $("bldScanExtBtn");
  btn.disabled = true;
  try {
    const items = _bldMatched.map((m) => ({ profile_id: m.profile_id, profile_name: m.profile_name, source_dir: m.source_dir }));
    const data = await api("/import-local-dir/extensions/scan", { method: "POST", body: JSON.stringify({ items }) });
    _bldExtData = data;
    const s = data.summary || {};
    const list = data.extensions || [];
    $("bldExtSummary").textContent = `已扫描 ${s.profiles_scanned || 0} 个环境，发现 ${s.unique_extensions || 0} 个独立扩展（已安装 ${s.already_installed_count || 0} 个，待安装 ${s.to_install_count || 0} 个）。`;
    if ($("bldExtRows")) {
      $("bldExtRows").innerHTML = list.map((ex, idx) => `<tr>
        <td style="text-align:center"><input type="checkbox" class="bld-ext-check" data-idx="${idx}" checked></td>
        <td>${esc(ex.display_name || ex.chrome_id)}</td>
        <td class="mono" style="font-size:11px">${esc(ex.chrome_id)}</td>
        <td>${ex.profile_count} 个</td>
        <td data-bld-ext-status="${esc(ex.chrome_id)}" style="color:${ex.already_installed ? "#16a34a" : "var(--muted)"}">${ex.already_installed ? "已安装(可补绑)" : "待安装"}</td>
      </tr>`).join("");
    }
    if ($("bldExtTableWrap")) $("bldExtTableWrap").hidden = list.length === 0;
    if ($("bldInstallExtBtn")) $("bldInstallExtBtn").hidden = list.length === 0;
    if ($("bldExtPanel")) $("bldExtPanel").hidden = false;
  } catch (err) {
    toast(err.message || "扫描扩展失败", true);
  } finally {
    btn.disabled = false;
  }
});
$("bldExtSelectAll")?.addEventListener("change", (e) => {
  document.querySelectorAll(".bld-ext-check").forEach((cb) => { cb.checked = e.target.checked; });
});
$("bldInstallExtBtn")?.addEventListener("click", async () => {
  const list = _bldExtData?.extensions || [];
  const chosen = [...document.querySelectorAll(".bld-ext-check:checked")].map((cb) => list[Number(cb.dataset.idx)]).filter(Boolean);
  if (!chosen.length) return toast("请至少勾选一个扩展", true);
  const btn = $("bldInstallExtBtn");
  btn.disabled = true;
  let ok = 0;
  let fail = 0;
  try {
    for (let i = 0; i < chosen.length; i += 1) {
      const ex = chosen[i];
      const cell = document.querySelector(`[data-bld-ext-status="${CSS.escape(ex.chrome_id)}"]`);
      if (cell) { cell.textContent = "处理中…"; cell.style.color = "var(--accent)"; }
      if ($("bldExtSummary")) $("bldExtSummary").textContent = `正在安装并绑定扩展 ${i + 1} / ${chosen.length}：${ex.display_name || ex.chrome_id}…`;
      try {
        await api("/extensions/from-store", {
          method: "POST",
          body: JSON.stringify({ source: ex.chrome_id, profile_ids: ex.profile_ids }),
        });
        ok += 1;
        if (cell) { cell.textContent = "已安装并绑定"; cell.style.color = "#16a34a"; }
      } catch (err) {
        fail += 1;
        if (cell) { cell.textContent = "失败"; cell.style.color = "#dc2626"; cell.title = err?.message || "安装失败"; }
      }
    }
    if ($("bldExtSummary")) $("bldExtSummary").textContent = `扩展批量处理完成：成功 ${ok} / ${chosen.length}，失败 ${fail}。`;
    toast(`扩展批量安装绑定完成：成功 ${ok}，失败 ${fail}`, fail > 0);
    if (typeof refresh === "function") await refresh({ silent: true });
  } finally {
    btn.disabled = false;
  }
});

/* ---------------- Cookie ---------------- */
let cookieSummaryRequest = 0;
async function loadCookieSummary(id) {
  const request = ++cookieSummaryRequest;
  const current = () => request === cookieSummaryRequest && detailId === id;
  const box = $("cookieSummary");
  const pendingBox = $("cookiePendingBox");
  if (pendingBox && pendingBox._profileId !== id) {
    pendingBox.hidden = true;
    pendingBox.replaceChildren();
  }
  try {
    const data = await api(`/profiles/${id}/cookies`);
    if (!current()) return;
    const domains = new Set(data.cookies.map((c) => c.domain));
    box.textContent = data.pending_error || (data.total
      ? `共 ${data.total} 条，覆盖 ${domains.size} 个域名`
      : "该环境还没有 Cookie");
    if (pendingBox) {
      if (data.pending_count || data.pending_error || data.snapshot_blocked || data.quarantined_count || data.quarantined_error) {
        const pdata = await api(`/profiles/${id}/cookies/pending`);
        if (!current()) return;
        renderPendingCookiesBox(id, pdata);
      } else {
        pendingBox.hidden = true;
        pendingBox.innerHTML = "";
      }
    }
  } catch (err) {
    if (current()) {
      box.textContent = err.message;
      if (pendingBox) { pendingBox.hidden = true; pendingBox.innerHTML = ""; }
    }
  }
}

function renderPendingCookiesBox(profileId, pdata) {
  const pendingBox = $("cookiePendingBox");
  if (!pendingBox) return;
  const items = Array.isArray(pdata?.items) ? pdata.items : [];
  const quarantined = Array.isArray(pdata?.quarantined) ? pdata.quarantined : [];
  const blocked = Boolean(pdata?.snapshot_blocked);
  if (!items.length && !blocked && !quarantined.length && !pdata?.quarantined_error) {
    pendingBox.hidden = true;
    pendingBox.innerHTML = "";
    return;
  }
  const profile = state.profiles.find((p) => p.id === profileId);
  const running = profile?.status === "running";
  const parts = [];
  if (items.length || blocked) {
    const head = items.length
      ? `有 ${items.length} 条待注入 / 失败 Cookie，关窗快照已暂停覆盖以防丢失。`
      : "检测到无法读取的待注入 Cookie 队列，关窗快照已暂停覆盖。";
    const rows = items.slice(0, 20).map((it, idx) => `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:3px 0;border-top:1px solid rgba(148,163,184,.2)">
        <div style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(it.reason || "")}">
          <span class="mono">${esc(it.domain)}/${esc(it.name)}</span>
          ${it.reason ? `<span class="hint" style="margin-left:6px">${esc(it.reason)}</span>` : ""}
        </div>
        <button type="button" class="btn small danger" data-pc-act="del-one" data-pc-idx="${idx}">删除</button>
      </div>`).join("");
    const extra = items.length > 20 ? `<div class="hint" style="margin-top:4px">仅显示前 20 条，共 ${items.length} 条</div>` : "";
    parts.push(`
      <div style="font-weight:600;color:#b45309;margin-bottom:6px">${esc(head)}</div>
      <div class="field-row" style="flex-wrap:wrap;margin-bottom:${items.length ? "6px" : "0"}">
        ${running && items.length ? `<button type="button" class="btn small" data-pc-act="retry">重试注入</button>` : ""}
        ${items.length && !pdata.quarantined_error ? `<button type="button" class="btn small" data-pc-act="quarantine">移入隔离区并恢复快照</button>` : ""}
        <button type="button" class="btn small danger" data-pc-act="clear-all">清空待注入</button>
      </div>
      ${rows}${extra}`);
  }
  if (quarantined.length || pdata.quarantined_error) {
    parts.push(`
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:${parts.length ? "8px" : "0"};padding-top:${parts.length ? "6px" : "0"};border-top:${parts.length ? "1px solid rgba(148,163,184,.25)" : "none"}">
        <span class="hint">${pdata.quarantined_error ? esc(pdata.quarantined_error) : `隔离区现有 ${quarantined.length} 条失败 Cookie（不再阻塞快照）`}</span>
        <button type="button" class="btn small danger" data-pc-act="clear-q">清空隔离区</button>
      </div>`);
  }
  pendingBox._items = items;
  pendingBox._profileId = profileId;
  pendingBox.innerHTML = parts.join("");
  pendingBox.hidden = false;
}

$("cookiePendingBox")?.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-pc-act]");
  const box = $("cookiePendingBox");
  if (!btn || !box) return;
  const pid = box._profileId;
  const items = box._items || [];
  const act = btn.dataset.pcAct;
  if (!pid || pid !== detailId) return;
  const view = detailView;
  btn.disabled = true;
  try {
    if (act === "del-one") {
      const it = items[Number(btn.dataset.pcIdx)];
      if (!it) return;
      const qs = new URLSearchParams({ domain: it.domain, path: it.path || "/", name: it.name });
      await api(`/profiles/${pid}/cookies/pending?${qs}`, { method: "DELETE" });
      toast("已删除该条待注入 Cookie");
    } else if (act === "clear-all") {
      const ok = await askConfirm({
        title: "清空待注入 Cookie",
        text: "清除全部待注入 / 失败 Cookie 并恢复快照保存？已注入到浏览器的 Cookie 不受影响。",
        okText: "清空", danger: true,
      });
      if (!ok || view !== detailView || pid !== detailId) return;
      await api(`/profiles/${pid}/cookies/pending`, { method: "DELETE" });
      toast("已清空待注入队列，快照保存已恢复");
    } else if (act === "quarantine") {
      const res = await api(`/profiles/${pid}/cookies/pending/quarantine`, { method: "POST" });
      toast(`已将 ${res.quarantined} 条移入隔离区，快照保存已恢复`);
    } else if (act === "retry") {
      const res = await api(`/profiles/${pid}/cookies/pending/retry`, { method: "POST" });
      const warning = res.warnings?.[0] || (res.failed ? `仍有 ${res.failed} 条失败` : "");
      toast(warning || `重试成功（已注入 ${res.applied} 条）`, Boolean(warning));
    } else if (act === "clear-q") {
      if (!await askConfirm({title: "清空隔离区", text: "确认永久删除该窗口隔离区内的全部 Cookie？", okText: "清空", danger: true})) return;
      if (view !== detailView || pid !== detailId) return;
      await api(`/profiles/${pid}/cookies/quarantined`, { method: "DELETE" });
      toast("已清空隔离区");
    }
    if (detailId === pid) await loadCookieSummary(pid);
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

$("cookieRefresh").onclick = () => detailId && loadCookieSummary(detailId);

let cookieImportTarget = null;
$("cookieImportBtn").onclick = () => {
  const profile = state.profiles.find((p) => p.id === detailId);
  if (!profile) return;
  cookieImportTarget = { id: profile.id, name: profile.name };
  $("cookieTarget").textContent = `目标环境　${profile.name}（${profile.id}）`;
  $("cookieFile").value = "";
  $("cookieText").value = "";
  $("cookieMode").value = "merge";
  setCookieImportBusy(false);
  openModal("cookieMask");
};

$("cookieFile").addEventListener("change", () => {
  if ($("cookieFile").files.length) $("cookieText").value = "";
});
$("cookieText").addEventListener("input", () => {
  if ($("cookieText").value) $("cookieFile").value = "";
});

function setCookieImportBusy(busy) {
  for (const id of ["cookieFile", "cookieText", "cookieMode", "cookieImportOk"]) {
    $(id).disabled = busy;
  }
  $("cookieImportOk").textContent = busy ? "正在导入…" : "导入";
}

$("cookieImportOk").onclick = async () => {
  const target = cookieImportTarget;
  if (!target || $("cookieImportOk").disabled) return;
  const file = $("cookieFile").files[0];
  const pasted = $("cookieText").value.trim();
  const mode = $("cookieMode").value;
  if (!file && !pasted) return toast("请选择文件或粘贴 Cookie 内容", true);
  setCookieImportBusy(true);
  try {
    const text = file ? await file.text() : pasted;
    if (target !== cookieImportTarget) return;
    const result = await api(`/profiles/${target.id}/cookies`, {
      method: "PUT",
      body: JSON.stringify({ text, mode }),
    });
    if (target === cookieImportTarget) closeModal("cookieMask");
    toast(`已向「${target.name}」写入 ${result.applied} 条 Cookie`);
    if (detailId === target.id) await loadCookieSummary(target.id);
  } catch (err) {
    if (target === cookieImportTarget) toast(err.message, true);
  } finally {
    if (target === cookieImportTarget) setCookieImportBusy(false);
  }
};

async function exportCookies(format) {
  if (!detailId) return;
  const p = state.profiles.find((x) => x.id === detailId);
  try {
    const res = await fetch(`/api/v1/profiles/${detailId}/cookies/export?format=${format}`, {
      headers: { Authorization: "Bearer " + TOKEN },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.error?.message || "导出失败");
    }
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    const name = (p?.name || detailId).replace(/[^\p{L}\p{N}_.-]+/gu, "_").slice(0, 40);
    a.download = `cookies-${name}.${format === "netscape" ? "txt" : "json"}`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast("已导出");
  } catch (err) { toast(err.message, true); }
}
$("cookieExportJson").onclick = () => exportCookies("json");
$("cookieExportNetscape").onclick = () => exportCookies("netscape");

$("cookieCopyBtn").onclick = async () => {
  if (!detailId) return;
  const pid = detailId, view = detailView;
  const others = state.profiles.filter((p) => p.id !== pid);
  if (!others.length) return toast("没有其他环境", true);
  const res = await askChoose({
    title: "从其他环境复制 Cookie",
    label: "源环境（会合并到当前环境）",
    options: others.map((p) => ({ value: p.id, label: `${p.name} · ${p.group?.name || "未分组"}` })),
  });
  if (!res || !res.value || pid !== detailId || view !== detailView) return;
  try {
    const result = await api(`/profiles/${pid}/cookies/copy-from/${res.value}`, { method: "POST" });
    toast(`已复制 ${result.applied} 条 Cookie`);
    if (pid === detailId) await loadCookieSummary(pid);
  } catch (err) { toast(err.message, true); }
};

$("cookieClearBtn").onclick = async () => {
  if (!detailId) return;
  const pid = detailId, view = detailView;
  const label = state.profiles.find((p) => p.id === pid)?.name || pid;
  const ok = await askConfirm({
    title: "清空 Cookie",
    text: `删除「${esc(label)}」的全部 Cookie？下次打开需要重新登录。`,
    okText: "清空", danger: true,
  });
  if (!ok || pid !== detailId || view !== detailView) return;
  try {
    await api(`/profiles/${pid}/cookies`, { method: "DELETE" });
    toast("已清空");
    if (pid === detailId) await loadCookieSummary(pid);
  } catch (err) { toast(err.message, true); }
};

/* ---------------- 定时任务 ---------------- */
async function loadSchedules() {
  try {
    state.schedules = await api("/schedules");
    renderSchedules();
    setNavBadge("navSchedules", state.schedules.filter((s) => s.enabled).length);
  } catch (err) { toast(err.message, true); }
}

const WEEK_NAMES = ["", "一", "二", "三", "四", "五", "六", "日"];

function scheduleTargetLabel(s) {
  if (s.target_type === "all") return "全部环境";
  if (s.target_type === "group") {
    const names = s.target_ids.map((id) => state.groups.find((g) => g.id === id)?.name).filter(Boolean);
    return names.length ? `分组：${names.join("、")}` : "分组：已删除";
  }
  const names = s.target_ids.map((id) => state.profiles.find((p) => p.id === id)?.name).filter(Boolean);
  return names.length ? `${names.length} 个环境` : "环境：已删除";
}

const WARMUP_PRESET_LABELS = {
  social_global: "社媒轨迹",
  ecommerce_us: "电商轨迹",
  tech_creator: "极客轨迹",
};

function schedulePermBadgeHtml(s) {
  if (["launch", "stop", "hibernate", "proxy_check"].includes(s.action)) {
    return '<span class="ops-badge">系统调度</span>';
  }
  const p = s.permissions || {};
  if (p.publish) {
    return '<span class="ops-badge warn" title="已授权 Solo 高敏发布/提交无人值守权限">Solo 全权</span>';
  }
  if (p.interact) {
    return '<span class="ops-badge accent" title="允许点击与拟人输入，高敏发布自动拦截待审">交互 · 发帖拦截</span>';
  }
  return '<span class="ops-badge ok" title="仅限打开网页、滚动浏览与读取内容快照">只读安全</span>';
}

function renderSchedules() {
  const list = state.schedules || [];
  if ($("scheduleResultCount")) {
    const enCnt = list.filter((s) => s.enabled).length;
    $("scheduleResultCount").textContent = list.length ? `共 ${list.length} 条计划（启用 ${enCnt} 条）` : "暂无计划";
  }
  $("scheduleEmpty").style.display = list.length ? "none" : "block";
  $("scheduleRows").innerHTML = list.map((s) => {
    const cfg = s.task_config || {};
    const days = s.mode === "interval"
      ? "循环间隔"
      : s.mode === "once"
        ? "单次定时"
        : (s.weekdays.length === 7
          ? "每天"
          : (JSON.stringify(s.weekdays.toSorted()) === "[1,2,3,4,5]" ? "周一至周五" : "周" + s.weekdays.map((d) => WEEK_NAMES[d]).join("、")));

    let triggerMain = s.time_of_day || "09:00";
    if (s.mode === "interval") triggerMain = `每 ${s.interval_minutes} 分钟`;
    else if (s.mode === "multi_time") triggerMain = (cfg.run_times && cfg.run_times.length) ? cfg.run_times.join(", ") : s.time_of_day;
    else if (s.mode === "once") triggerMain = (cfg.run_at || "").replace("T", " ") || "单次";
    else if (cfg.jitter_minutes > 0) triggerMain = `${s.time_of_day} ±${cfg.jitter_minutes}m`;

    const resSummary = s.last_result?.summary ? ` · ${s.last_result.summary.slice(0, 26)}` : "";
    const result = s.running ? "执行中" : s.last_result
      ? `成功 ${s.last_result.ok ?? 0}${s.last_result.failed ? ` · 失败 ${s.last_result.failed}` : ""}${resSummary}`
      : "尚未执行";

    const actMap = {
      ai_agent: { label: "AI 智能体", cls: "launch" },
      custom_flow: { label: "自定义动作流", cls: "launch" },
      social_warmup: { label: "阶梯养号", cls: "warmup" },
      warmup: { label: "Cookie 预热", cls: "warmup" },
      launch: { label: "打开窗口", cls: "launch" },
      hibernate: { label: "智能休眠", cls: "" },
      stop: { label: "关闭窗口", cls: "" },
      proxy_check: { label: "代理巡检", cls: "" },
    };
    const actInfo = actMap[s.action] || { label: s.action, cls: "" };
    let detailSub = "";
    if (s.action === "ai_agent" && cfg.agent_prompt) {
      detailSub = cfg.agent_prompt.slice(0, 32);
    } else if (s.action === "custom_flow" && Array.isArray(cfg.custom_urls) && cfg.custom_urls.length) {
      detailSub = `${cfg.custom_urls.length} 个网址 · 滑动 ${cfg.scroll_rounds ?? 2} 轮`;
    } else if (s.action === "social_warmup") {
      detailSub = cfg.warmup_template_key ? `模版 ${cfg.warmup_template_key}` : "按窗口养号计划推进";
    } else if (s.action === "warmup") {
      detailSub = WARMUP_PRESET_LABELS[s.warmup_preset] || "社媒轨迹";
    } else if (cfg.post_action === "hibernate" && !["launch", "stop", "hibernate", "proxy_check"].includes(s.action)) {
      detailSub = "跑完自动休眠";
    }
    const subHtml = detailSub ? `<span class="proxy-detail" title="${esc(detailSub)}">${esc(detailSub)}</span>` : "";
    const tgt = s.action === "proxy_check" && s.target_type === "all" ? "全部代理节点" : scheduleTargetLabel(s);

    return `<tr>
      <td><div class="proxy-lines"><button type="button" class="group-name-btn" data-sch-edit="${s.id}" title="${esc(s.name)}">${esc(s.name)}</button><span class="proxy-detail" title="${esc(tgt)}">${esc(tgt)}</span></div></td>
      <td><div class="proxy-lines"><span class="sch-act-pill ${actInfo.cls}">${esc(actInfo.label)}</span>${subHtml}</div></td>
      <td>${schedulePermBadgeHtml(s)}</td>
      <td><div class="proxy-lines"><span class="mono">${esc(triggerMain)}</span><span class="proxy-detail">${esc(days)}</span></div></td>
      <td><div class="proxy-lines"><span class="mono">${s.enabled && s.next_run_at ? esc(fmtTime(s.next_run_at)) : "已暂停"}</span><span class="proxy-detail" title="${esc(result)}">${esc(result)}</span></div></td>
      <td><div class="action-cell" style="gap:7px">
        <label class="switch" title="${s.enabled ? "已启用" : "已暂停"}"><input type="checkbox" data-sch-toggle="${s.id}" data-version="${s.version}" ${s.enabled ? "checked" : ""}><span></span></label>
        <button class="btn small" type="button" data-sch-run="${s.id}" data-version="${s.version}">运行</button>
        <button class="icon-btn" type="button" data-sch-edit="${s.id}" aria-label="编辑">${icon("edit")}</button>
        <button class="icon-btn danger" type="button" data-sch-del="${s.id}" aria-label="删除">${icon("trash")}</button>
      </div></td>
    </tr>`;
  }).join("");
}

function isSocialPluginActive() {
  return (window.MOLTSKIN_EXTENSIONS || []).some((e) => e.id === "social");
}

let editingSchedule = null;
let editingScheduleVersion = null;
async function populateScheduleWarmupTemplates(selectedKey = "") {
  const sel = $("scSocialWarmupTpl");
  if (!sel) return;
  if (!isSocialPluginActive()) {
    sel.innerHTML = `<option value="tiktok_7d">TikTok 新号破冷启动（7 天）</option>`;
    return;
  }
  try {
    const d = await api("/social-ops/warmup");
    const pbs = d.playbooks || [];
    sel.innerHTML = `<option value="">优先沿用窗口已绑定的养号计划（未绑定则默认 TikTok 7 天）</option>` + pbs.map((tpl) =>
      `<option value="${esc(tpl.key)}">${esc(tpl.label)}（${tpl.total_days} 天${tpl.custom ? " · 自定义" : ""}）</option>`
    ).join("");
    sel.value = selectedKey || "";
  } catch (_) {
    sel.innerHTML = `<option value="tiktok_7d">TikTok 新号破冷启动（7 天）</option>`;
  }
}

function syncScheduleSocialPluginUi(allowLegacy = false) {
  const active = isSocialPluginActive();
  const swPreset = document.querySelector('[data-sch-preset="social_warmup"]');
  if (swPreset) swPreset.hidden = !active;
  const swOpt = document.querySelector('#scAction option[value="social_warmup"]');
  if (swOpt) {
    swOpt.hidden = !active && !allowLegacy;
    swOpt.disabled = !active && !allowLegacy;
  }
}

async function openScheduleModal(schedule = null) {
  editingSchedule = schedule && schedule.id ? schedule.id : null;
  editingScheduleVersion = schedule?.version ?? null;
  $("scheduleModalTitle").textContent = editingSchedule ? "编辑定制化定时任务" : "新建定制化定时任务";
  const act = schedule?.action || "ai_agent";
  syncScheduleSocialPluginUi(act === "social_warmup");
  const cfg = schedule?.task_config || {};
  const perms = schedule?.permissions || {
    window_lifecycle: true,
    page_read: true,
    interact: ["ai_agent", "custom_flow"].includes(act),
    publish: false,
  };

  $("scName").value = schedule?.name || "";
  $("scAction").value = act;
  if ($("scWarmupPreset")) $("scWarmupPreset").value = schedule?.warmup_preset || "social_global";
  $("scAgentPrompt").value = cfg.agent_prompt || "";
  $("scCustomUrls").value = Array.isArray(cfg.custom_urls) ? cfg.custom_urls.join("\n") : (cfg.custom_urls || "");
  $("scDwellSec").value = cfg.dwell_seconds ?? 3;
  $("scScrollRounds").value = cfg.scroll_rounds ?? 2;
  $("scClickSel").value = cfg.click_selector || "";
  $("scFillSel").value = cfg.fill_selector || "";
  $("scFillText").value = cfg.fill_text || "";

  $("scMode").value = schedule?.mode || "daily";
  $("scInterval").value = schedule?.interval_minutes || 60;
  $("scTime").value = schedule?.time_of_day || "09:00";
  $("scJitter").value = cfg.jitter_minutes ?? 0;
  $("scMultiTimes").value = Array.isArray(cfg.run_times) && cfg.run_times.length ? cfg.run_times.join(", ") : "09:00, 15:00, 21:00";
  if ($("scOnceAt")) {
    const defOnce = new Date(Date.now() + 3600 * 1000);
    defOnce.setMinutes(defOnce.getMinutes() - defOnce.getTimezoneOffset());
    $("scOnceAt").value = cfg.run_at ? cfg.run_at.slice(0, 16) : defOnce.toISOString().slice(0, 16);
  }

  const days = new Set(schedule?.weekdays || [1, 2, 3, 4, 5, 6, 7]);
  $("scWeekdays").querySelectorAll("input").forEach((el) => { el.checked = days.has(Number(el.value)); });

  $("scTarget").value = schedule?.target_type || "all";
  $("scStaggerSec").value = cfg.stagger_seconds ?? 3;
  renderScheduleTarget(schedule?.target_type || "all", schedule?.target_ids || []);

  $("scPermLifecycle").checked = perms.window_lifecycle !== false;
  $("scPermRead").checked = perms.page_read !== false;
  $("scPermInteract").checked = Boolean(perms.interact);
  $("scPermPublish").checked = Boolean(perms.publish);
  $("scPostAction").value = cfg.post_action || (["launch", "stop", "hibernate", "proxy_check"].includes(act) ? "keep" : "hibernate");
  $("scWebhookUrl").value = cfg.webhook_url || "";

  await populateScheduleWarmupTemplates(cfg.warmup_template_key || "");
  toggleScheduleMode();
  openModal("scheduleMask");
}

function renderScheduleTarget(type, selected = []) {
  const wrap = $("scTargetWrap");
  const grid = $("scTargetChecks");
  if (!wrap || !grid) return;
  if (type === "all") {
    wrap.style.display = "none";
    grid.replaceChildren();
    return;
  }
  wrap.style.display = "";
  const selSet = new Set(selected || []);
  if (type === "group") {
    $("scTargetLabel").textContent = "勾选生效分组（可多选）";
    grid.innerHTML = state.groups.length
      ? state.groups.map((g) => `<label class="pool-check-item">
          <input type="checkbox" name="scTargetCheck" value="${esc(g.id)}"${selSet.has(g.id) ? " checked" : ""}>
          <span>${esc(g.name)}</span>
        </label>`).join("")
      : '<div class="muted" style="font-size:12px">暂无分组</div>';
  } else {
    $("scTargetLabel").textContent = "勾选目标浏览器窗口（可多选）";
    const sorted = (state.profiles || []).toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
    grid.innerHTML = sorted.length
      ? sorted.map((p) => `<label class="pool-check-item">
          <input type="checkbox" name="scTargetCheck" value="${esc(p.id)}"${selSet.has(p.id) ? " checked" : ""}>
          <span>#${profileSeq(p.id)} ${esc(p.name)}</span>
        </label>`).join("")
      : '<div class="muted" style="font-size:12px">暂无浏览器窗口</div>';
  }
}

$("scTarget").addEventListener("change", (e) => renderScheduleTarget(e.target.value, []));
$("scTargetAllBtn")?.addEventListener("click", () => {
  document.querySelectorAll('input[name="scTargetCheck"]').forEach((el) => { el.checked = true; });
});
$("scTargetClearBtn")?.addEventListener("click", () => {
  document.querySelectorAll('input[name="scTargetCheck"]').forEach((el) => { el.checked = false; });
});
$("scPermPublish")?.addEventListener("change", () => {
  if ($("scPermPublish").checked) $("scPermInteract").checked = true;
});

function toggleScheduleMode() {
  const mode = $("scMode").value;
  const act = $("scAction").value;
  $("scTimeWrap").style.display = mode === "daily" ? "" : "none";
  $("scMultiTimeWrap").style.display = mode === "multi_time" ? "" : "none";
  $("scIntervalWrap").style.display = mode === "interval" ? "" : "none";
  $("scOnceWrap").style.display = mode === "once" ? "" : "none";
  $("scWeekWrap").style.display = (mode === "daily" || mode === "multi_time") ? "" : "none";

  $("scAgentWrap").style.display = act === "ai_agent" ? "" : "none";
  $("scFlowWrap").style.display = act === "custom_flow" ? "" : "none";
  $("scSocialWarmupWrap").style.display = act === "social_warmup" ? "" : "none";
  if ($("scWarmupWrap")) $("scWarmupWrap").style.display = act === "warmup" ? "" : "none";

  const isSimpleSys = ["launch", "stop", "hibernate", "proxy_check"].includes(act);
  if ($("scPermSection")) $("scPermSection").style.display = isSimpleSys ? "none" : "";
  if ($("scPostActionWrap")) $("scPostActionWrap").style.display = isSimpleSys ? "none" : "";
}
$("scMode").addEventListener("change", toggleScheduleMode);
$("scAction").addEventListener("change", () => {
  const act = $("scAction").value;
  if (["ai_agent", "custom_flow"].includes(act)) $("scPermInteract").checked = true;
  toggleScheduleMode();
});

if ($("schedulePresets")) {
  $("schedulePresets").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sch-preset]");
    if (!btn) return;
    const key = btn.dataset.schPreset;
    const firstGrp = state.groups?.[0]?.id ? [state.groups[0].id] : [];
    const presets = {
      ai_patrol: {
        name: "每日 AI 智能体消息与通知巡检",
        action: "ai_agent",
        mode: "daily",
        time_of_day: "10:00",
        weekdays: [1, 2, 3, 4, 5, 6, 7],
        target_type: firstGrp.length ? "group" : "all",
        target_ids: firstGrp,
        task_config: {
          agent_prompt: "打开当前窗口的主页与通知页，检查是否有未读私信、客户评论或异常安全提示，并用简短要点总结。",
          jitter_minutes: 10,
          post_action: "hibernate",
        },
        permissions: { window_lifecycle: true, page_read: true, interact: false, publish: false },
      },
      custom_flow: {
        name: "多时段自定义网页浏览与签到动作流",
        action: "custom_flow",
        mode: "multi_time",
        time_of_day: "09:30",
        weekdays: [1, 2, 3, 4, 5, 6, 7],
        target_type: firstGrp.length ? "group" : "all",
        target_ids: firstGrp,
        task_config: {
          run_times: ["09:30", "15:30", "21:00"],
          custom_urls: ["https://www.reddit.com/", "https://x.com/home"],
          dwell_seconds: 3,
          scroll_rounds: 3,
          post_action: "hibernate",
        },
        permissions: { window_lifecycle: true, page_read: true, interact: true, publish: false },
      },
      social_warmup: {
        name: "每日社媒阶梯模版自动养号",
        action: "social_warmup",
        mode: "daily",
        time_of_day: "11:00",
        weekdays: [1, 2, 3, 4, 5, 6, 7],
        target_type: firstGrp.length ? "group" : "all",
        target_ids: firstGrp,
        task_config: { jitter_minutes: 15, post_action: "hibernate", stagger_seconds: 5 },
        permissions: { window_lifecycle: true, page_read: true, interact: false, publish: false },
      },
      morning_launch: {
        name: "工作日早间错峰批量开窗",
        action: "launch",
        mode: "daily",
        time_of_day: "09:00",
        weekdays: [1, 2, 3, 4, 5],
        target_type: firstGrp.length ? "group" : "all",
        target_ids: firstGrp,
        task_config: { stagger_seconds: 5, post_action: "keep" },
      },
      night_hibernate: {
        name: "夜间自动保存标签并休眠释放内存",
        action: "hibernate",
        mode: "daily",
        time_of_day: "23:30",
        weekdays: [1, 2, 3, 4, 5, 6, 7],
        target_type: "all",
        target_ids: [],
      },
      proxy_patrol: {
        name: "每小时代理池连通性与出口 IP 巡检",
        action: "proxy_check",
        mode: "interval",
        interval_minutes: 60,
        time_of_day: "09:00",
        weekdays: [1, 2, 3, 4, 5, 6, 7],
        target_type: "all",
        target_ids: [],
      },
    };
    if (key === "social_warmup" && !isSocialPluginActive()) {
      return toast("请先在「扩展中心 → 工作台插件」启用社媒运营工作台", true);
    }
    if (presets[key]) openScheduleModal(presets[key]);
  });
}
syncScheduleSocialPluginUi(false);

$("newScheduleBtn").onclick = () => openScheduleModal();
$("emptyScheduleAdd").onclick = () => openScheduleModal();
$("refreshSchedules").onclick = () => loadSchedules();

$("saveSchedule").onclick = async () => {
  const name = $("scName").value.trim();
  if (!name) return toast("请填写任务名称", true);
  const mode = $("scMode").value;
  const action = $("scAction").value;
  const weekdays = [...$("scWeekdays").querySelectorAll("input")]
    .filter((el) => el.checked)
    .map((el) => Number(el.value));
  if ((mode === "daily" || mode === "multi_time") && !weekdays.length) {
    return toast("请至少勾选一天生效星期", true);
  }
  const targetType = $("scTarget").value;
  const targetIds = targetType === "all"
    ? []
    : [...document.querySelectorAll('input[name="scTargetCheck"]:checked')].map((o) => o.value).filter(Boolean);
  if (targetType !== "all" && !targetIds.length) {
    return toast("请至少勾选 1 个目标分组或窗口", true);
  }

  const payload = {
    name,
    action,
    warmup_preset: $("scWarmupPreset") ? $("scWarmupPreset").value : "social_global",
    mode,
    interval_minutes: Number($("scInterval").value) || 60,
    time_of_day: $("scTime").value || "09:00",
    weekdays: weekdays.length ? weekdays : [1, 2, 3, 4, 5, 6, 7],
    target_type: targetType,
    target_ids: targetIds,
    task_config: {
      run_at: $("scOnceAt")?.value || "",
      run_times: $("scMultiTimes")?.value || "",
      jitter_minutes: Number($("scJitter")?.value || 0),
      stagger_seconds: Number($("scStaggerSec")?.value ?? 3),
      post_action: $("scPostAction")?.value || "hibernate",
      webhook_url: $("scWebhookUrl")?.value.trim() || "",
      agent_prompt: $("scAgentPrompt")?.value.trim() || "",
      warmup_template_key: $("scSocialWarmupTpl")?.value || "",
      custom_urls: $("scCustomUrls")?.value || "",
      dwell_seconds: Number($("scDwellSec")?.value || 3),
      scroll_rounds: Number($("scScrollRounds")?.value ?? 2),
      click_selector: $("scClickSel")?.value.trim() || "",
      fill_selector: $("scFillSel")?.value.trim() || "",
      fill_text: $("scFillText")?.value || "",
    },
    permissions: {
      window_lifecycle: Boolean($("scPermLifecycle")?.checked),
      page_read: Boolean($("scPermRead")?.checked),
      interact: Boolean($("scPermInteract")?.checked),
      publish: Boolean($("scPermPublish")?.checked),
      respect_ip_guard: true,
    },
  };

  const btn = $("saveSchedule");
  btn.disabled = true;
  try {
    if (editingSchedule) {
      payload.version = editingScheduleVersion;
      await api(`/schedules/${editingSchedule}`, { method: "PATCH", body: JSON.stringify(payload) });
    } else {
      await api("/schedules", { method: "POST", body: JSON.stringify(payload) });
    }
    toast("定时任务已保存");
    closeModal("scheduleMask");
    await loadSchedules();
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
};

$("scheduleRows").addEventListener("change", async (e) => {
  const toggle = e.target.closest("[data-sch-toggle]");
  if (!toggle) return;
  try {
    await api(`/schedules/${toggle.dataset.schToggle}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled: toggle.checked, version: Number(toggle.dataset.version) }),
    });
    await loadSchedules();
  } catch (err) {
    toast(err.message, true);
    toggle.checked = !toggle.checked;
  }
});

$("scheduleRows").addEventListener("click", async (e) => {
  const run = e.target.closest("[data-sch-run]");
  const edit = e.target.closest("[data-sch-edit]");
  const del = e.target.closest("[data-sch-del]");
  if (run) {
    run.disabled = true;
    run.textContent = "执行中…";
    try {
      const result = await api(`/schedules/${run.dataset.schRun}/run?version=${run.dataset.version}`, { method: "POST" });
      toast(result.reason === "profile_busy" ? result.summary : `成功 ${result.ok}${result.failed ? `，失败 ${result.failed}` : ""}${result.skipped ? `，跳过 ${result.skipped}` : ""}`, result.failed > 0);
    } catch (err) {
      toast(err.message, true);
    }
    await loadSchedules();
    await refresh();
    return;
  }
  if (edit) {
    const schedule = state.schedules.find((s) => s.id === edit.dataset.schEdit);
    if (schedule) openScheduleModal(schedule);
    return;
  }
  if (del) {
    const schedule = state.schedules.find((s) => s.id === del.dataset.schDel);
    const ok = await askConfirm({
      title: "删除定时任务",
      text: `删除「<b>${esc(schedule?.name || "")}</b>」？`,
      okText: "删除", danger: true,
    });
    if (!ok) return;
    try {
      await api(`/schedules/${schedule.id}?version=${schedule.version}`, { method: "DELETE" });
      toast("已删除");
      await loadSchedules();
    } catch (err) { toast(err.message, true); }
  }
});

/* ---------------- 批量任务进度 ---------------- */
let jobTimer = null;
async function runBatchJob(action, ids) {
  const names = new Map(state.profiles.map((p) => [p.id, p.name]));
  $("jobTitle").textContent = action === "launch" ? "批量打开" : "批量关闭";
  $("jobSummary").textContent = `准备中…（${ids.length} 个环境）`;
  $("jobBarFill").style.width = "0%";
  $("jobList").innerHTML = ids.map((id) => `<div class="job-row" data-job="${id}">
    <span class="grow">${esc(names.get(id) || id)}</span><span class="st">等待</span></div>`).join("");
  openModal("jobMask");

  let job;
  try {
    job = await api("/profiles/batch-async", {
      method: "POST",
      body: JSON.stringify({ action, ids }),
    });
  } catch (err) {
    toast(err.message, true);
    closeModal("jobMask");
    return;
  }

  const tick = async () => {
    let current;
    try {
      current = await api(`/jobs/${job.id}`);
    } catch (_) {
      return;
    }
    const pct = current.total ? Math.round((current.done / current.total) * 100) : 100;
    $("jobBarFill").style.width = pct + "%";
    $("jobSummary").textContent = `完成 ${current.done}/${current.total} · 成功 ${current.ok} · 失败 ${current.failed}`;
    for (const item of current.items) {
      const row = $("jobList").querySelector(`[data-job="${item.id}"]`);
      if (!row) continue;
      row.className = "job-row " + item.state;
      const st = row.querySelector(".st");
      st.textContent = { pending: "等待", running: "进行中", done: "完成", failed: "失败" }[item.state] || item.state;
      if (item.error) row.title = item.error;
    }
    if (current.state === "finished") {
      clearInterval(jobTimer);
      jobTimer = null;
      toast(`批量${action === "launch" ? "打开" : "关闭"}完成：成功 ${current.ok}${current.failed ? `，失败 ${current.failed}` : ""}`, current.failed > 0);
      await refresh();
    }
  };
  await tick();
  clearInterval(jobTimer);
  jobTimer = setInterval(tick, 800);
}
$("jobMask").querySelectorAll("[data-close]").forEach((el) =>
  el.addEventListener("click", () => { if (jobTimer) { clearInterval(jobTimer); jobTimer = null; } }));


// Explicit refreshes supersede older reads. Idle polls never compete with a full refresh.
let dashboardRevision = 0;
let dashboardLoading = false;
let dashboardPoll = null;
let dashboardLastFull = 0;
const dashboardReconcileMs = 180000;
const DASHBOARD_INCREMENTAL_PATCH_LIMIT = 8;

const DASHBOARD_PROFILE_PAGE_CAP = 500;

async function loadDashboardProfiles(statusOnly = false) {
  const initialSize = Math.min(DASHBOARD_PROFILE_PAGE_CAP, Math.max(200, state.profiles.length));
  const readPage = (page, size) => api(
    "/profiles?page=" + page + "&page_size=" + size + (statusOnly ? "&status_only=true" : "")
  );
  const first = await readPage(1, initialSize);
  const firstItems = Array.isArray(first?.items) ? first.items : [];
  let total = Number(first?.total || 0);
  if (total <= firstItems.length || firstItems.length === 0) return first;

  const pageSize = Math.max(1, Math.min(DASHBOARD_PROFILE_PAGE_CAP, Number(first?.page_size || initialSize)));
  const seen = new Set();
  const merged = [];
  const activeIds = new Set(Array.isArray(first?.automation_active_ids) ? first.automation_active_ids : []);
  for (const item of firstItems) {
    if (item && !seen.has(item.id)) {
      seen.add(item.id);
      merged.push(item);
    }
  }
  const maxPages = Math.min(100, Math.ceil(total / pageSize));
  for (let page = 2; page <= maxPages; page++) {
    const chunk = await readPage(page, pageSize);
    const rows = Array.isArray(chunk?.items) ? chunk.items : [];
    if (chunk?.total != null) total = Number(chunk.total);
    if (Array.isArray(chunk?.automation_active_ids)) {
      for (const id of chunk.automation_active_ids) activeIds.add(id);
    }
    for (const item of rows) {
      if (item && !seen.has(item.id)) {
        seen.add(item.id);
        merged.push(item);
      }
    }
    if (rows.length < pageSize || merged.length >= total) break;
  }
  return {
    ...first,
    items: merged,
    total,
    page: 1,
    page_size: merged.length,
    ...(statusOnly ? { automation_active_ids: Array.from(activeIds).sort() } : {}),
  };
}

function pollDashboard() {
  if (dashboardPoll) return dashboardPoll;
  if (dashboardLoading) return Promise.resolve();
  const revision = dashboardRevision;
  dashboardPoll = (async () => {
    if (dashboardLastFull && Date.now() - dashboardLastFull < dashboardReconcileMs) {
      try {
        const result = await loadDashboardProfiles(true);
        if (revision !== dashboardRevision) return;
        if (Array.isArray(result.automation_active_ids) && typeof syncAutomationActivePids === "function") {
          syncAutomationActivePids(result.automation_active_ids);
        }
        const items = (result.items || []).filter(p => !(p && p.id === "pf_default_personal"));
        const known = new Map(state.profiles.map(p => [p.id, p]));
        if (items.length === known.size && items.every(p => known.has(p.id))) {
          const changed = [];
          let statusFlipped = false;
          for (const p of items) {
            const old = known.get(p.id);
            if (!old || old.status !== p.status || old.updated_at !== p.updated_at) {
              if (!old || old.status !== p.status) statusFlipped = true;
              changed.push(p);
            }
          }
          if (changed.length === 0) return;
          // Patch small incremental profile/status changes in-place instead of re-fetching
          // all 7 dashboard endpoints + every profile page on large 500+ workspaces (Issue #80).
          if (changed.length <= DASHBOARD_INCREMENTAL_PATCH_LIMIT) {
            const detailReqs = changed.map(c => api("/profiles/" + encodeURIComponent(c.id)));
            const statsReq = statusFlipped ? api("/stats").catch(() => null) : Promise.resolve(null);
            const [statsData, ...detailResults] = await Promise.all([
              statsReq,
              ...detailReqs.map(req => req.catch(() => null)),
            ]);
            if (revision !== dashboardRevision) return;
            const detailMap = new Map();
            let allFetched = true;
            for (let i = 0; i < changed.length; i++) {
              const row = detailResults[i];
              if (row && row.id === changed[i].id) detailMap.set(row.id, row);
              else allFetched = false;
            }
            if (allFetched) {
              state.profiles = state.profiles.map(p => detailMap.get(p.id) || p);
              if (statsData) state.stats = statsData;
              const edited = state.editingId && detailMap.get(state.editingId);
              if (edited) updateEditLock(edited.id, edited.status);
              state.sig = JSON.stringify([state.profiles, state.stats, state.proxies, state.groups, state.tags, state.extensions, state.schedules]);
              renderList();
              renderAgentWelcomeState(false);
              if (agentState.open && !agentState.monitorHiddenByUser) syncRunningWindowsToMonitor();
              return;
            }
          }
        }
      } catch (_) {
        if (revision !== dashboardRevision) return;
        // Confirm a transient status failure with the normal full read.
      }
    }
    await refresh({ silent: true, background: true });
  })().finally(() => { dashboardPoll = null; });
  return dashboardPoll;
}

async function refresh({ silent = false, background = false } = {}) {
  const revision = ++dashboardRevision;
  dashboardLoading = true;
  try {
    const sections = ["stats", "proxies", "groups", "tags", "extensions", "schedules"];
    if (!state.engine) sections.push("engine");
    const [profiles, ...results] = await Promise.allSettled([
      loadDashboardProfiles(), ...sections.map(key => api("/" + key)),
    ]);
    if (revision !== dashboardRevision) return;
    const initial = state.loading;
    state.loading = false;
    if (profiles.status === "rejected") {
      dashboardLastFull = 0;
      $("errorBanner").style.display = "flex";
      if (initial) renderList();
      if (!silent) toast(profiles.reason.message, true);
      return;
    }
    dashboardLastFull = Date.now();
    $("errorBanner").style.display = "none";
    state.profiles = profiles.value.items.filter(p => !(p && p.id === "pf_default_personal"));
    if (typeof syncAutomationActivePids === "function") {
      syncAutomationActivePids(
        state.profiles.filter(p => p.status === "running" && p.automation_active).map(p => p.id)
      );
    }
    const failed = [];
    sections.forEach((key, index) => {
      const result = results[index];
      if (result.status === "fulfilled") state[key] = result.value;
      else failed.push({ key, message: result.reason?.message || key });
    });
    const visibleFailure = failed.find(item => item.key === state.page);
    if (visibleFailure || (!silent && failed.length)) toast((visibleFailure || failed[0]).message, true);
    if (sections.includes("engine") && state.engine) renderEngine(state.engine);
    const edited = state.editingId && state.profiles.find(p => p.id === state.editingId);
    if (edited) updateEditLock(edited.id, edited.status);
    const sig = JSON.stringify([state.profiles, state.stats, state.proxies, state.groups, state.tags, state.extensions, state.schedules]);
    const redraw = !background || initial || sig !== state.sig;
    state.sig = sig;
    if (redraw) {
      fillSelects();
      renderList();
      setNavBadge("navProxies", state.proxies.length);
      setNavBadge("navExtensions", state.extensions.length);
      setNavBadge("navSchedules", state.schedules.filter(s => s.enabled).length);
      if (state.page === "proxies") renderProxies();
      if (state.page === "extensions") renderExtensions();
      if (state.page === "schedules") renderSchedules();
      renderAgentWelcomeState(false);
      if (agentState.open && !agentState.monitorHiddenByUser) syncRunningWindowsToMonitor();
    }
    // Business data can change independently of profile status (e.g. a reminder becomes due).
    if (state.page === "ai-web-hub") window.loadAiWebHub?.();
    window.notifyPageRefresh?.(state.page);
  } finally {
    if (revision === dashboardRevision) dashboardLoading = false;
  }
}

$("retryBtn").onclick = () => refresh();
$("refreshBtn").onclick = async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try { await refresh(); } finally { btn.disabled = false; }
};

/* ---------------- 键盘 ---------------- */
document.addEventListener("keydown", (e) => {
  const meta = e.metaKey || e.ctrlKey;
  if (document.querySelector("dialog[open]")) {
    if (meta && ["k", "n"].includes(e.key.toLowerCase())) e.preventDefault();
    return;
  }
  if (meta && e.key.toLowerCase() === "k") {
    e.preventDefault();
    go("windows");
    $("searchInput").focus();
  }
  if (meta && e.key.toLowerCase() === "n") {
    e.preventDefault();
    openProfileModal();
  }
  if (e.key === "Escape") {
    if (pop.classList.contains("show")) closePop();
  }
});

function canAutoRefresh() {
  if (mobileNav.open || trashDialog.open || document.querySelector(".mask.show")) return false;
  if (pop.classList.contains("show")) return false;
  const active = document.activeElement;
  if (active && (active.tagName === "INPUT" || active.tagName === "SELECT" || active.tagName === "TEXTAREA")) return false;
  return true;
}

/* ---------------- 侧栏底部：检查 GitHub 新版本更新 ---------------- */
let latestUpdateInfo = null;
function applyUpdateButtonState(info) {
  latestUpdateInfo = info || null;
  const btn = $("sideUpdateBtn");
  const badge = $("sideUpdateBadge");
  const label = $("sideUpdateLabel");
  if (!btn) return;
  const hasNew = Boolean(info && info.has_update);
  btn.classList.toggle("has-update", hasNew);
  if (badge) {
    badge.hidden = !hasNew;
    if (hasNew) badge.textContent = `v${info.latest_version}`;
  }
  if (label) label.textContent = hasNew ? "发现新版本" : "检查更新";
}

async function runUpdateCheck(manual = false) {
  const btn = $("sideUpdateBtn");
  const label = $("sideUpdateLabel");
  if (!btn) return;
  if (manual) {
    btn.disabled = true;
    if (label) label.textContent = "检查中…";
  }
  try {
    const info = manual
      ? await api("/system/update/check", { method: "POST" })
      : await api("/system/update-check");
    applyUpdateButtonState(info);
    if (!manual) return;
    if (info?.error) {
      toast(info.error, true);
      return;
    }
    const statusData = await api("/system/update/status").catch(() => null);
    if (statusData) renderUpdateView(statusData, info);
    if (info?.has_update) {
      const notesText = info.notes_summary || info.notes || "";
      const notesHtml = notesText
        ? `<div style="margin-top:8px;padding:8px 10px;border-radius:8px;background:var(--panel-2);font-size:12px;white-space:pre-wrap;max-height:160px;overflow:auto">${esc(notesText)}</div>`
        : "";
      const sz = formatUpdateBytes(info.asset_size);
      const canInApp = Boolean(info.download_url && info.asset_name);
      const modeHint = info.can_auto_install
        ? `<div class="muted" style="margin-top:6px;font-size:12px">将在应用内自动下载、校验签名并无损替换重启（本地窗口与登录态 100% 保留）。</div>`
        : (canInApp
            ? `<div class="muted" style="margin-top:6px;font-size:12px">将在应用内下载校验安装包并自动打开，覆盖安装即可（本地数据 100% 保留）。</div>`
            : "");
      const ok = await askConfirm({
        title: `发现新版本 v${info.latest_version}${sz ? `（${sz}）` : ""}`,
        text: `当前版本：<b>v${esc(info.current_version)}</b> → 最新版本：<b>v${esc(info.latest_version)}</b>${modeHint}${notesHtml}`,
        okText: info.can_auto_install ? "一键下载并自动更新" : (canInApp ? "应用内下载安装包" : "前往查看版本"),
      });
      if (ok) {
        if (canInApp) {
          go("settings");
          openSettingsSection("general");
          setTimeout(() => $("updCard")?.scrollIntoView({ behavior: "smooth", block: "center" }), 120);
          await api("/system/update/install", { method: "POST" });
          const st2 = await api("/system/update/status");
          renderUpdateView(st2, null);
          scheduleUpdatePolling();
          toast(`已开始应用内下载 v${info.latest_version}，请稍候…`);
        } else {
          window.open(info.html_url || info.release_url, "_blank", "noopener");
        }
      }
    } else if (info?.channel_isolated && info?.message) {
      toast(info.message);
    } else {
      toast(`当前已是最新版本（v${info?.current_version || ""}）`);
    }
  } catch (err) {
    if (manual) toast(err.message || "检查更新失败", true);
  } finally {
    if (manual) {
      btn.disabled = false;
      applyUpdateButtonState(latestUpdateInfo);
    }
  }
}

$("sideUpdateBtn")?.addEventListener("click", () => runUpdateCheck(true));
setTimeout(() => runUpdateCheck(false), 2500);

