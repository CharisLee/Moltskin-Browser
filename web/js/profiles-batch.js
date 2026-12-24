/* Profiles batch & detail: batch creation, JSON export/import, fingerprint detail & module picker. */
/* ---------------- 批量创建 ---------------- */
let batchTemplateHardwareMode = "random_auto";
let batchTemplateHardwareOs = "auto";

function batchHardwareModeToOs(mode) {
  const m = String(mode || "manual").trim().toLowerCase();
  if (m === "random" || m === "random_auto") return "auto";
  if (m === "random_macos") return "macos";
  if (m === "random_windows") return "windows";
  return "";
}

async function openBatchModal() {
  fillBatchSelects();
  if (typeof settingsCache === "undefined" || !settingsCache) {
    try {
      const fetched = await api("/settings");
      if (typeof settingsCache !== "undefined") settingsCache = fetched;
    } catch (_) {}
  }
  const pd = (typeof settingsCache !== "undefined" && settingsCache?.profile_defaults) || {};
  batchTemplateHardwareMode = String(pd.hardware_mode || "random_auto").trim().toLowerCase();
  batchTemplateHardwareOs = batchHardwareModeToOs(batchTemplateHardwareMode);
  const isTemplateRandom = Boolean(batchTemplateHardwareOs);
  const hasManualFixedHw = !isTemplateRandom && Boolean(
    pd.chromium_platform || pd.chromium_webgl || pd.chromium_screen || pd.browser_window_size
  );
  const templateDraft = {
    browser_language: pd.language_mode === "fixed" ? (pd.browser_language || "") : "",
    browser_timezone: pd.browser_timezone || "",
    startup_page: pd.startup_page || "default",
    startup_urls: Array.isArray(pd.startup_urls) ? pd.startup_urls : [],
    chromium_platform: isTemplateRandom ? "" : (pd.chromium_platform || ""),
    chromium_user_agent: pd.chromium_user_agent || "",
    browser_window_size: isTemplateRandom ? "" : (pd.browser_window_size || ""),
    chromium_screen: isTemplateRandom ? "" : (pd.chromium_screen || ""),
    chromium_webgl: isTemplateRandom ? "" : (pd.chromium_webgl || ""),
    webrtc_policy: pd.webrtc_policy || "standard",
    geolocation: pd.geolocation || "standard",
    local_fonts: pd.local_fonts || "restricted",
    media_capture: pd.media_capture || "standard",
    block_images: Boolean(pd.block_images),
    chromium_mute_audio: Boolean(pd.chromium_mute_audio),
    chromium_canvas_noise: Boolean(pd.chromium_canvas_noise),
    chromium_audio_noise: pd.chromium_audio_noise !== undefined ? Boolean(pd.chromium_audio_noise) : true,
  };
  $("bCount").value = 5;
  $("bPrefix").value = "";
  $("bStart").value = 1;
  $("bEngine").value = "chromium";
  $("bEngine").disabled = true;
  $("bLocalFonts").value = templateDraft.local_fonts;
  $("bMediaCapture").value = templateDraft.media_capture;
  $("bGeolocation").value = templateDraft.geolocation;
  $("bWebrtcPolicy").value = templateDraft.webrtc_policy;
  $("bAutoChromiumPreset").checked = isTemplateRandom ? true : !hasManualFixedHw;
  $("bStartupPage").value = templateDraft.startup_page;
  $("bStartupUrls").value = (templateDraft.startup_urls || []).join("\n");
  renderStartupHint("b");
  $("bBlockImages").value = templateDraft.block_images ? "1" : "0";
  setEngineFields("b", templateDraft);
  if (templateDraft.chromium_user_agent) {
    $("bUserAgent").value = templateDraft.chromium_user_agent;
    validateUserAgent("b");
  }
  if ($("bTags")) $("bTags").value = "";
  const check = $("batchPreview");
  check.textContent = "";
  openModal("batchMask");
  updateBatchPreview();
}
function updateBatchPreview() {
  const count = Math.max(1, Math.min(1000, Number($("bCount").value) || 1));
  const prefix = $("bPrefix").value.trim() || "环境";
  const start = Math.max(1, Number($("bStart").value) || 1);
  const pad = (n) => String(n).padStart(String(start + count - 1).length, "0");
  const names = Array.from({ length: Math.min(count, 3) }, (_, i) => `${prefix}-${pad(start + i)}`);
  $("batchPreview").textContent = count > 3
    ? `${names.join("、")} … 共 ${count} 个`
    : names.join("、");
}
["bCount", "bPrefix", "bStart"].forEach((id) => {
  $(id).addEventListener("input", updateBatchPreview);
});
function fillBatchSelects() {
  const current = readModuleCheckboxes("bModule");
  const initial = current.length ? current : (defaultNewWindowModule() ? [defaultNewWindowModule()] : []);
  renderModuleCheckboxes("bModule", initial);
}
$("confirmBatch").onclick = async () => {
  const batchModules = readModuleCheckboxes("bModule");
  if (!validateProxyChoice("b") || !validatePrivacyChoices("b") || !updatePlatformPreviewActions("b", true) || !validateUserAgent("b", true)) return;
  const count = Math.max(1, Math.min(1000, Number($("bCount").value) || 1));
  const prefix = $("bPrefix").value.trim() || "环境";
  const start = Math.max(1, Number($("bStart").value) || 1);
  const pad = (n) => String(n).padStart(String(start + count - 1).length, "0");
  const base = {
    ...engineSettings("b", true),
    module: batchModules.join(","),
    modules: batchModules,
    headless: $("bHeadless").value === "1",
    startup_page: $("bStartupPage").value,
    startup_urls: $("bStartupPage").value === "custom" ? parseStartupUrlsInput("b") : [],
    block_images: $("bBlockImages").value === "1",
    tags: ($("bTags")?.value || "").split(",").map((x) => x.trim()).filter(Boolean),
    remark: "",
  };
  const autoChromium = $("bEngine").value === "chromium" && $("bAutoChromiumPreset").checked;
  const btn = $("confirmBatch");
  btn.disabled = true;
  btn.textContent = `创建中 0/${count}`;
  let ok = 0, failed = 0, firstError = "", lastCreatedId = "";
  const batchUsedSignatures = [];
  const batchSigCounts = new Map();
  let hwPoolExhausted = false;
  let hwExistingCollisions = 0;
  for (let i = 0; i < count; i++) {
    try {
      let rowPayload = { ...base, name: `${prefix}-${pad(start + i)}` };
      let rowHwSig = "";
      let rowHwExhausted = false;
      let rowHwCollision = false;
      if (autoChromium) {
        const preset = await api("/chromium/fingerprint-preset", {
          method: "POST",
          body: JSON.stringify({
            os_family: batchTemplateHardwareOs || "auto",
            chromium_version: base.chromium_version || "",
            proxy_id: base.proxy_id || null,
            exclude_signatures: batchUsedSignatures,
            avoid_existing: true,
            min_window_size: base.browser_window_size || "",
          }),
        });
        rowHwSig = preset.hardware_signature || "";
        rowHwExhausted = Boolean(preset.hardware_pool_exhausted);
        rowHwCollision = Boolean(preset.hardware_collision);
        if (batchTemplateHardwareOs) {
          // Template random mode: draw coherent hardware tuple only, keeping fixed recipe
          // (local_fonts, canvas/audio noise, WebRTC, geolocation, auto-by-IP locale, empty same-OS UA).
          rowPayload = {
            ...rowPayload,
            chromium_platform: rowPayload.chromium_platform || ($("bChromiumPlatform").disabled ? "" : preset.chromium_platform),
            chromium_webgl: rowPayload.chromium_webgl || ($("bChromiumWebgl").disabled ? "" : preset.chromium_webgl),
            chromium_screen: rowPayload.chromium_screen || ($("bChromiumScreen").disabled ? "" : preset.chromium_screen),
            browser_window_size: rowPayload.browser_window_size || ($("bBrowserWindowSize").disabled ? "" : preset.browser_window_size),
            chromium_hardware_concurrency: rowPayload.chromium_hardware_concurrency || ($("bHardwareConcurrency").disabled ? 0 : preset.chromium_hardware_concurrency),
            chromium_device_memory: rowPayload.chromium_device_memory || ($("bDeviceMemory").disabled ? 0 : preset.chromium_device_memory),
            chromium_user_agent: rowPayload.chromium_user_agent || (
              preset.cross_os_simulated && !$("bUserAgent").disabled ? preset.chromium_user_agent : ""
            ),
          };
        } else {
          const canGeoAuto = !$("bGeolocation").disabled && !$("bGeolocation").querySelector('[value="auto"]')?.disabled;
          const canWebrtcProxy = !$("bWebrtcPolicy").disabled && !$("bWebrtcPolicy").querySelector('[value="proxy"]')?.disabled;
          rowPayload = {
            ...rowPayload,
            chromium_platform: rowPayload.chromium_platform || ($("bChromiumPlatform").disabled ? "" : preset.chromium_platform),
            chromium_user_agent: rowPayload.chromium_user_agent || ($("bUserAgent").disabled ? "" : preset.chromium_user_agent),
            chromium_webgl: rowPayload.chromium_webgl || ($("bChromiumWebgl").disabled ? "" : preset.chromium_webgl),
            chromium_screen: rowPayload.chromium_screen || ($("bChromiumScreen").disabled ? "" : preset.chromium_screen),
            browser_window_size: rowPayload.browser_window_size || ($("bBrowserWindowSize").disabled ? "" : preset.browser_window_size),
            browser_language: rowPayload.browser_language || ($("bBrowserLanguage").disabled ? "" : preset.browser_language),
            browser_timezone: rowPayload.browser_timezone || ($("bBrowserTimezone").disabled ? "" : preset.browser_timezone),
            chromium_hardware_concurrency: rowPayload.chromium_hardware_concurrency || ($("bHardwareConcurrency").disabled ? 0 : preset.chromium_hardware_concurrency),
            chromium_device_memory: rowPayload.chromium_device_memory || ($("bDeviceMemory").disabled ? 0 : preset.chromium_device_memory),
            chromium_canvas_noise: rowPayload.chromium_canvas_noise || (!$("bCanvasNoise").disabled && Boolean(preset.chromium_canvas_noise)),
            chromium_audio_noise: rowPayload.chromium_audio_noise || (!$("bAudioNoise").disabled && Boolean(preset.chromium_audio_noise)),
            geolocation: rowPayload.geolocation !== "standard" ? rowPayload.geolocation : (canGeoAuto ? preset.geolocation : "standard"),
            webrtc_policy: rowPayload.webrtc_policy !== "standard" ? rowPayload.webrtc_policy : (canWebrtcProxy ? preset.webrtc_policy : "standard"),
          };
        }
      }
      const created = await api("/profiles", {
        method: "POST",
        body: JSON.stringify(rowPayload),
      });
      lastCreatedId = created.id;
      if (rowHwSig) {
        batchUsedSignatures.push(rowHwSig);
        batchSigCounts.set(rowHwSig, (batchSigCounts.get(rowHwSig) || 0) + 1);
      }
      if (rowHwExhausted) hwPoolExhausted = true;
      if (rowHwCollision) hwExistingCollisions++;
      ok++;
    } catch (err) {
      if (!failed) firstError = err.message;
      failed++;
    }
    btn.textContent = `创建中 ${i + 1}/${count}`;
  }
  btn.disabled = false;
  btn.textContent = "开始创建";
  closeModal("batchMask");
  let batchCollisionPairs = 0;
  for (const c of batchSigCounts.values()) {
    if (c > 1) batchCollisionPairs += (c * (c - 1)) / 2;
  }
  let summaryMsg = `创建 ${ok} 个`;
  if (autoChromium && ok > 0) {
    summaryMsg += `，本批硬件画像碰撞 ${batchCollisionPairs} 对`;
    if (hwPoolExhausted) {
      summaryMsg += hwExistingCollisions > 0 && batchCollisionPairs === 0
        ? `（画像组合池已用尽，与存量复用 ${hwExistingCollisions} 个）`
        : "（画像组合池已用尽，存在复用）";
    }
  }
  if (failed > 0) summaryMsg += `，失败 ${failed} 个。首条错误：${firstError}`;
  toast(summaryMsg, failed > 0);
  await refresh();
  revealCreatedProfile(lastCreatedId);
};

/* ---------------- 导入导出 ---------------- */
async function exportProfiles(ids = null) {
  try {
    const options = { headers: { Authorization: "Bearer " + TOKEN } };
    if (ids !== null) {
      options.method = "POST";
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify({ ids });
    }
    const res = await fetch("/api/v1/export/profiles", options);
    const payload = await res.json();
    if (!res.ok) {
      if (payload.error?.code === "PROFILE_SELECTION_CHANGED") {
        for (const id of payload.error.missing_ids) state.selected.delete(id);
        await refresh({ silent: true });
      }
      throw new Error(payload.error?.message || `导出失败 (${res.status})`);
    }
    if (!Array.isArray(payload.profiles)) throw new Error("导出文件缺少环境列表");
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `moltskin-profiles-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast(`已导出 ${payload.profiles.length} 个环境`);
  } catch (err) { toast(err.message, true); }
}

$("importFile").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    const result = await api("/import/profiles", { method: "POST", body: JSON.stringify(data) });
    const { created, skipped = [], renamed = [] } = result;
    if (skipped.length || renamed.length) {
      $("importReportSummary").textContent = `已导入 ${created} 个环境，跳过 ${skipped.length} 条。`;
      $("importSkipped").hidden = !skipped.length;
      $("importSkipped").querySelector("ul").innerHTML = skipped.map((item) =>
        `<li>${item.row ? `第 ${esc(item.row)} 条 · ` : ""}${esc(item.name || "未命名")} — ${esc(item.reason)}</li>`).join("");
      $("importRenamed").hidden = !renamed.length;
      $("importRenamed").querySelector("ul").innerHTML = renamed.map((item) =>
        `<li>${esc(item.from)} → ${esc(item.to)}</li>`).join("");
      openModal("importReportMask");
    } else {
      toast(`已导入 ${created} 个环境`);
    }
    await refresh();
  } catch (err) {
    toast(err.message, true);
  } finally {
    e.target.value = "";
  }
});

/* ---------------- 详情 ---------------- */
function webrtcProtectionLabel(p) {
  if (p.webrtc_policy === "proxy") {
    const ip = p.proxy?.exit_ip;
    if (!ip) return "出口 IP 未知，仅禁用非代理 UDP";
    return ip.includes(":") ? "IPv6 出口，仅使用真实 TURN 中继" : "IPv4 出口，可向网站报告配置地址";
  }
  return p.webrtc_policy === "disabled" || p.proxy ? "禁用非代理 UDP" : "标准";
}

let detailId = null;
let verifyRequest = 0;
let detailView = 0;
$("editFingerprint").onclick = () => {
  if (!detailId) return;
  const id = detailId;
  closeModal("detailMask");
  openProfileModal(id, {section: "profileFingerprint"});
};
function openDetail(id, initialFocus = null) {
  const p = state.profiles.find((x) => x.id === id);
  if (!p) return;
  detailId = id;
  detailView++;
  $("detailName").textContent = p.name;
  $("detailSub").textContent = [
    moduleLabelsText(p),
    engineName(p),
    p.external_id ? `外部编号 · ${p.external_id}` : null,
    `上次启动版本 · ${lastBrowserVersion(p)}`,
    p.proxy ? "指定代理 · " + (p.proxy.name || proxyLabel(p).text) : "系统网络",
    `打开 ${p.open_count || 0} 次`,
  ].filter(Boolean).join(" · ");
  $("detailStatus").innerHTML = statusHtml(p);

  $("detailConfigHeading").textContent = "指纹设置";
  $("presetDetails").open = true;
  $("detailFingerprintActions").hidden = false;
  const running = p.status === "running";
  $("editFingerprint").querySelector("span").textContent = running ? "查看指纹设置" : "编辑指纹设置";
  $("detailFingerprintHint").textContent = running ? "关闭此窗口后可修改。" : "";
  const info = state.engine?.chromium;
  const defaultVersion = info?.version ? "跟随本机默认 · " + info.version : "跟随本机默认";
  $("fingerprintPreview").innerHTML = `<div class="kv"><div class="k">启动内核版本</div><div class="v">${esc(p.chromium_version || defaultVersion)}</div></div>
    <div class="kv"><div class="k">运行系统</div><div class="v">${esc([info?.host_os, info?.host_arch].filter(Boolean).join(" · ") || "未提供")}</div></div>
    <div class="kv full"><div class="k">本地兼容性预览设置</div><div class="v">${esc([p.preview_platform || "跟随本机系统", p.preview_architecture || "跟随本机架构", p.preview_platform_version && "系统版本 " + p.preview_platform_version].filter(Boolean).join(" · "))}</div></div>
    <div class="kv full"><div class="k">User-Agent</div><div class="v">${esc(p.chromium_user_agent || "跟随内核默认")}</div></div>
    <div class="kv"><div class="k">网站首选语言</div><div class="v">${esc(regionLabel(p.browser_language) || "自动按 IP 匹配")}</div></div>
    <div class="kv"><div class="k">时区</div><div class="v">${esc(regionLabel(p.browser_timezone) || "自动按 IP 匹配")}</div></div>
    <div class="kv"><div class="k">启动窗口大小</div><div class="v">${esc(regionLabel(p.browser_window_size) || "浏览器默认")}</div></div>
    <div class="kv"><div class="k">屏幕分辨率与像素比</div><div class="v">${esc(regionLabel(p.chromium_screen) || "跟随系统")}</div></div>
    <div class="kv"><div class="k">运行平台与架构</div><div class="v">${esc(regionLabel(p.chromium_platform) || "跟随系统")}</div></div>
    <div class="kv"><div class="k">WebGL 显卡型号</div><div class="v">${esc(webglLabel(p.chromium_webgl) || "跟随系统")}</div></div>
    <div class="kv"><div class="k">Canvas 与 WebGL 像素噪声</div><div class="v">${p.chromium_canvas_noise ? "开启" : "关闭"}</div></div>
    <div class="kv"><div class="k">AudioContext 指纹噪声</div><div class="v">${p.chromium_audio_noise ? "开启" : "关闭"}</div></div>
    <div class="kv"><div class="k">本机字体访问</div><div class="v">${fontsLabel(p)}</div></div>
    <div class="kv"><div class="k">Canvas 像素读取</div><div class="v">${p.canvas_readback === "blocked" ? "限制读取" : "标准"}</div></div>
    <div class="kv"><div class="k">WebGL 显卡信息</div><div class="v">${p.webgl_debug_info === "blocked" ? "限制读取" : "标准"}</div></div>
    <div class="kv"><div class="k">摄像头和麦克风</div><div class="v">${p.media_capture === "blocked" ? "始终阻止" : "由网站请求授权"}</div></div>
    <div class="kv"><div class="k">地理位置</div><div class="v">${p.geolocation === "blocked" ? "始终阻止" : p.geolocation === "auto" ? "跟随代理 IP 自动拟真" : p.geolocation === "custom" ? esc(`自定义 (${p.geolocation_latitude}, ${p.geolocation_longitude})`) : "由网站请求授权"}</div></div>
    <div class="kv"><div class="k">WebRTC 公网 IP 保护设置</div><div class="v">${webrtcProtectionLabel(p)}</div></div>
    <div class="kv"><div class="k">启动页面</div><div class="v">${p.startup_page === "restore" ? "恢复上次打开的标签页" : p.startup_page === "custom" ? esc(`自定义 (${(p.startup_urls || []).length} 个标签)`) : p.startup_page === "dashboard" ? "管理首页" : p.startup_page === "blank" ? "空白页" : "沿用默认设置"}</div></div>
    <div class="kv"><div class="k">启动方式</div><div class="v">${p.headless ? "无头（后台）" : "有头（显示窗口）"}</div></div>
    <div class="kv"><div class="k">逻辑处理器数量</div><div class="v">${p.chromium_hardware_concurrency ? esc(p.chromium_hardware_concurrency) + " 核" : "由 Chromium 分配"}</div></div>
    <div class="kv"><div class="k">设备内存容量</div><div class="v">${p.chromium_device_memory ? esc(p.chromium_device_memory) + " GiB" : "由 Chromium 分配"}</div></div>
    <div class="kv"><div class="k">网页可读取的硬件信息</div><div class="v">${p.hardware_reporting === "limited" ? "最多 4 个逻辑处理器、4 GiB 近似设备内存" : "Chromium 默认"}</div></div>
    <div class="kv"><div class="k">渲染进程上限</div><div class="v">${p.chromium_renderer_limit ? esc(p.chromium_renderer_limit) + " 个进程" : "由 Chromium 分配"}</div></div>
    <div class="kv"><div class="k">JS 老生代堆上限</div><div class="v">${p.chromium_js_heap_mb ? esc(p.chromium_js_heap_mb) + " MiB" : "由 Chromium 分配"}</div></div>
    <div class="kv"><div class="k">静音播放</div><div class="v">${p.chromium_mute_audio ? "开启" : "关闭"}</div></div>`;

  $("selfTestResult").replaceChildren();
  $("selfTestBtn").disabled = running;
  $("selfTestBtn").textContent = running ? "请先关闭环境" : "运行自检";
  openModal("detailMask", initialFocus);
  runVerify(id);
  loadDetailExtensions(id);
  loadCookieSummary(id);
  loadStateSize(id);
}

async function runVerify(id) {
  const request = ++verifyRequest;
  const box = $("consistency");
  box.textContent = "正在读取检查结果…";
  box.setAttribute("aria-busy", "true");
  try {
    const data = await api(`/profiles/${id}/verify`, { method: "POST" });
    if (request !== verifyRequest || detailId !== id) return;
    const measured = data.checks.filter((check) => check.source === "runtime");
    const other = data.checks.filter((check) => check.source !== "runtime");
    let note = "当前配置还没有实测记录。启动环境后，刷新结果即可查看。";
    if (data.measured_at) {
      note = `最近一次启动采样 · ${fmtTime(data.measured_at)}`;
    } else if (!("measured_at" in data) && !measured.length) {
      note = "当前服务只提供配置记录。更新并重启本机服务后，启动环境即可采样。";
    }
    let html = `<p class="hint">${esc(note)}</p>`;
    if (measured.length) {
      measured.sort((a, b) => Number(b.status === "mismatch") - Number(a.status === "mismatch"));
      const rows = measured.map((check) => {
        const { status } = check;
        const label = status === "match" ? "一致" : status === "mismatch" ? "不一致" : "未验证";
        return `<tr class="${status === "mismatch" ? "mismatch-row" : ""}">
          <th scope="row">${esc(check.name)}</th><td>${esc(check.expected ?? "—")}</td>
          <td>${esc(check.observed ?? "—")}</td><td><span class="check-state ${esc(status)}">${label}</span></td></tr>`;
      }).join("");
      html += `<table class="comparison-table" aria-label="预设值与浏览器实测值对照">
        <thead><tr><th scope="col">项目</th><th scope="col">预设值</th>
        <th scope="col">实测值</th><th scope="col">结果</th></tr></thead><tbody>${rows}</tbody></table>`;
    }
    if (other.length) {
      html += '<h4>配置与代理检查</h4>' + other.map((check) => {
        const known = check.source === "proxy" || check.source === "configuration";
        const status = known && check.ok === true ? "match" : known && check.ok === false ? "mismatch" : "";
        const label = status === "match" ? "正常" : status === "mismatch" ? "需检查" : known ? "未验证" : "配置记录";
        return `<div class="check-row"><div>${esc(check.name)}<span class="detail">${esc(check.detail)}</span></div>
          <span class="check-state ${status}">${label}</span></div>`;
      }).join("");
    }
    if (data.warnings?.length) html += `<div class="check-warning">${data.warnings.map(esc).join("<br>")}</div>`;
    box.innerHTML = html;
  } catch (err) {
    if (request === verifyRequest && detailId === id) box.innerHTML = `<div class="check-warning">${esc(err.message)}</div>`;
  } finally {
    if (request === verifyRequest && detailId === id) box.removeAttribute("aria-busy");
  }
}

$("recheckBtn").onclick = () => detailId && runVerify(detailId);
$("selfTestBtn").onclick = async () => {
  if (!detailId) return;
  const view = detailView;
  const btn = $("selfTestBtn");
  btn.disabled = true;
  btn.textContent = "运行中（约 20 秒）…";
  $("selfTestResult").innerHTML = '<div class="muted">正在打开 CreepJS 并截图…</div>';
  try {
    const data = await api(`/profiles/${detailId}/self-test`, { method: "POST" });
    if (detailView !== view) return;
    $("selfTestResult").innerHTML = `
      <img src="${esc(data.image_url)}" alt="CreepJS 自检截图">
      <div class="selftest-meta">${esc(data.url)} · ${esc(fmtTime(data.created_at))}</div>`;
  } catch (err) {
    if (detailView === view) $("selfTestResult").innerHTML = `<div class="check-warning">${esc(err.message)}</div>`;
  } finally {
    if (detailView === view) {
      btn.disabled = false;
      btn.textContent = "重新自检";
    }
  }
};



/* ---------------- 所属模块：设置 / 概览 ---------------- */
async function openModulePicker(ids) {
  if (!MODULES.length) {
    toast("暂未启用工作台插件，请先在「扩展中心 → 工作台插件」按需开启");
    return;
  }
  const first = state.profiles.find((p) => p.id === ids[0]);
  const initial = ids.length === 1 ? profileModulesOf(first) : [];
  const res = await askChoose({
    title: "设置所属模块（可多选）",
    label: ids.length > 1 ? `勾选目标模块（共 ${ids.length} 个窗口）` : `勾选目标模块 · ${first?.name || ""}`,
    multi: true,
    options: MODULES.map((m) => ({ value: m.key, title: m.label, hint: m.hint, label: `${m.label} · ${m.hint}` })),
    values: initial,
  });
  if (!res) return;
  const chosen = Array.isArray(res.values) ? res.values : [];
  try {
    const groups = new Map();
    for (const id of ids) {
      const prof = state.profiles.find((p) => p.id === id);
      const hidden = prof && typeof hiddenProfileModulesOf === "function" ? hiddenProfileModulesOf(prof) : [];
      const merged = [...chosen, ...hidden.filter((k) => !chosen.includes(k))];
      const key = merged.join(",");
      if (!groups.has(key)) groups.set(key, { ids: [], modules: merged });
      groups.get(key).ids.push(id);
    }
    let okTotal = 0, failedTotal = 0, firstErr = "";
    for (const grp of groups.values()) {
      const batchRes = typeof window.postProfilesBatch === "function"
        ? await window.postProfilesBatch("module", grp.ids, { modules: grp.modules, module: grp.modules.join(",") })
        : await api("/profiles/batch", {
            method: "POST",
            body: JSON.stringify({ action: "module", ids: grp.ids, modules: grp.modules, module: grp.modules.join(",") }),
          });
      okTotal += Number(batchRes?.ok || 0);
      failedTotal += Number(batchRes?.failed || 0);
      if (!firstErr) {
        const f = (batchRes?.results || []).find((r) => !r.ok);
        if (f?.error?.message) firstErr = f.error.message;
      }
    }
    if (okTotal === 0) {
      toast(`所属模块设置未生效（0 个窗口受影响）${firstErr ? `：${firstErr}` : ""}`, true);
    } else if (failedTotal > 0) {
      toast(`已更新 ${okTotal} 个窗口所属模块，失败 ${failedTotal} 个${firstErr ? `（${firstErr}）` : ""}`, true);
    } else {
      toast(chosen.length ? `已设为「${moduleLabelsText(chosen)}」（${okTotal} 个窗口）` : `已清除所属模块（${okTotal} 个窗口）`);
    }
    await refresh({ silent: true });
  } catch (err) { toast(err.message, true); }
}

