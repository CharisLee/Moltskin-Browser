/* Profiles module: Chromium field definitions, profile editor, fingerprint presets & creation menu. */
const chromiumProfileFields = [
  {control: "BrowserLanguage", key: "browser_language", options: "browser_languages", fallback: "自动按 IP 匹配"},
  {control: "BrowserTimezone", key: "browser_timezone", options: "browser_timezones", fallback: "自动按 IP 匹配"},
  {control: "BrowserWindowSize", key: "browser_window_size", options: "browser_window_sizes", fallback: "浏览器默认"},
  {control: "ChromiumScreen", key: "chromium_screen", options: "chromium_screen_presets", fallback: "跟随系统"},
  {control: "ChromiumPlatform", key: "chromium_platform", options: "chromium_platform_presets", fallback: "跟随系统"},
  {control: "ChromiumWebgl", key: "chromium_webgl", options: "chromium_webgl_presets", fallback: "跟随系统", label: webglLabel},
];
const chromiumPrivacyFields = [
  { key: "hardware_reporting", control: "HardwareReporting", hint: "HardwareReportingHint", restricted: "limited",
    description: "限制后，网页最多读到 4 个逻辑处理器和 4 GiB 近似设备内存。低于上限时沿用原读数。" },
  { key: "canvas_readback", control: "CanvasReadback", hint: "CanvasHint", restricted: "blocked",
    description: "限制后，网页无法读取 2D 画布像素，部分图片编辑和画布导出功能可能无法使用。" },
  { key: "webgl_debug_info", control: "WebglDebugInfo", hint: "WebglHint", restricted: "blocked",
    description: "限制网页通过 WebGL 调试扩展读取显卡厂商和型号。3D 绘图仍可使用。" },
];
const chromiumResourceFields = [
  {control: "HardwareConcurrency", key: "chromium_hardware_concurrency", options: "chromium_hardware_concurrency_values", unit: "核"},
  {control: "DeviceMemory", key: "chromium_device_memory", options: "chromium_device_memory_values", unit: "GiB"},
  {control: "RendererLimit", key: "chromium_renderer_limit", options: "chromium_renderer_limits", unit: "个进程"},
  {control: "HeapLimit", key: "chromium_js_heap_mb", options: "chromium_js_heap_limits", unit: "MiB"},
];
const regionNames = {
  "zh-CN": "简体中文", "zh-TW": "繁體中文", "en-US": "英语（美国）", "en-GB": "英语（英国）",
  "ja-JP": "日语", "ko-KR": "韩语", "de-DE": "德语", "fr-FR": "法语",
  "es-ES": "西班牙语", "pt-BR": "葡萄牙语（巴西）", "it-IT": "意大利语", "ru-RU": "俄语",
  "nl-NL": "荷兰语", "pl-PL": "波兰语", "tr-TR": "土耳其语", "vi-VN": "越南语",
  "th-TH": "泰语", "id-ID": "印尼语", "ar-SA": "阿拉伯语",
  "Asia/Shanghai": "上海", "Asia/Singapore": "新加坡",
  "Asia/Tokyo": "东京", "Asia/Seoul": "首尔", "Asia/Hong_Kong": "香港", "Asia/Taipei": "台北",
  "Europe/London": "伦敦", "Europe/Berlin": "柏林", "Europe/Paris": "巴黎", "Europe/Moscow": "莫斯科",
  "America/New_York": "纽约", "America/Chicago": "芝加哥", "America/Los_Angeles": "洛杉矶",
  "America/Toronto": "多伦多", "America/Sao_Paulo": "圣保罗", "Australia/Sydney": "悉尼",
};
function regionLabel(value) {
  if (/^\d+x\d+$/.test(value)) return value.replace("x", " × ");
  if (/^\d+x\d+x\d+@[\d.]+$/.test(value)) {
    const [geometry, scale] = value.split("@");
    return geometry.split("x").join(" × ") + " · " + scale + "x";
  }
  if (/^(windows|macos|linux|android|ios):/.test(value)) {
    const [os, version, arch] = value.split(":");
    if (os === "windows") {
      const major = Number(String(version || "").split(".")[0]);
      const winLabel = major >= 13 ? `Windows 11 (${version})` : `Windows 10 (${version})`;
      return `${winLabel} · ${arch}`;
    }
    const name = {macos: "macOS", linux: "Linux", android: "Android", ios: "iOS"}[os] || os;
    return `${name} ${version} · ${arch}`;
  }
  return regionNames[value] ? regionNames[value] + " · " + value : value;
}
function webglLabel(value) {
  return value ? value.split("|")[0] : "";
}
function chromiumConfigSummary(p) {
  return [p.browser_language, p.browser_timezone, p.browser_window_size && regionLabel(p.browser_window_size),
    p.chromium_screen && regionLabel(p.chromium_screen), p.chromium_platform && regionLabel(p.chromium_platform),
    p.chromium_webgl && webglLabel(p.chromium_webgl), p.chromium_canvas_noise && "像素噪声",
    p.chromium_audio_noise && "音频噪声"]
    .filter(Boolean).join(" · ") || "浏览器默认";
}

/* ---------------- 创建 / 编辑 ---------------- */
const editor = $("profileMask");
const editorNav = editor.querySelector(".editor-nav");
let profileForm = null;

function canPreviewPreset() {
  return Boolean(profileForm && !profileForm.id);
}

function renderPresetAction() {
  const button = $("previewPreset");
  button.hidden = !canPreviewPreset();
  button.disabled = Boolean(profileForm?.saving || profileForm?.generatingPreset || $("fLocalFonts").disabled);
  const label = button.querySelector("span");
  if (profileForm?.generatingPreset) label.textContent = "正在生成…";
  else if (profileForm?.generatedBundle) label.textContent = "换一套指纹配置";
  else label.textContent = "一键随机生成指纹配置";
  $("confirmProfile").disabled = Boolean(profileForm?.saving || profileForm?.generatingPreset);
}

$("previewPreset").onclick = async () => {
  if (!canPreviewPreset() || profileForm.saving || profileForm.generatingPreset) return;
  if (!await applyGeneratedChromiumPreset()) return;
  showEditorSection("profileBrowser");
  $("fPresetInfo").scrollIntoView({ block: "nearest" });
};
function showEditorSection(id) {
  const section = $(id);
  section.open = true;
  section.querySelector("summary").focus();
  section.scrollIntoView({ block: "nearest" });
}
editorNav.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (button) showEditorSection(button.getAttribute("aria-controls"));
});
editor.querySelectorAll(".editor-section").forEach((section) => {
  section.addEventListener("toggle", () => {
    for (const button of editorNav.querySelectorAll("button")) {
      if ($(button.getAttribute("aria-controls")).open) button.setAttribute("aria-current", "location");
      else button.removeAttribute("aria-current");
    }
  });
});

function renderStartupHint(prefix) {
  const startup = $(prefix + "StartupPage");
  const hint = $(prefix + "DashboardHint");
  const urlsWrap = $(prefix + "StartupUrlsWrap");
  if (urlsWrap) urlsWrap.hidden = startup.value !== "custom";
  const blocked = state.engine?.dashboard_startup_available === false;
  startup.querySelector('[value="dashboard"]').disabled = blocked;
  let text = "";
  if (blocked && startup.value === "dashboard") {
    text = "本机已禁用启动时打开本地页面。";
  } else if (startup.value === "restore") {
    text = "下次启动时自动恢复上次正常关闭前保留的标签页。";
  } else if (startup.value === "custom") {
    text = "启动时按顺序在独立标签页中打开下方填写的网址。";
  } else if (startup.value === "default" && $(prefix + "Engine").value === "chromium" && state.engine) {
    text = $(prefix + "Headless").value === "1" || !state.engine.chromium?.supports_session_workbench ?
      "此启动方式默认打开空白页。" :
      "开启「启动时打开本地页面」后，有头 Chromium 的首个标签页显示当前环境的工作台。关闭该设置或无头运行时打开空白页。";
  }
  hint.textContent = text;
  hint.hidden = !text;
}

function toggleGeoCustomFields(prefix) {
  const wrap = $(prefix + "GeoCustomFields");
  if (!wrap) return;
  const isChromium = $(prefix + "Engine").value === "chromium";
  const show = isChromium && $(prefix + "Geolocation").value === "custom";
  wrap.hidden = !show;
  wrap.style.display = show ? "grid" : "none";
}

function parseStartupUrlsInput(prefix) {
  const raw = ($(prefix + "StartupUrls")?.value || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  return raw;
}

// Share this mapping with batch creation. Only form fields belong in a save request.
const presetFields = [
  ...chromiumProfileFields,
  ...chromiumResourceFields.filter(field => ["HardwareConcurrency", "DeviceMemory"].includes(field.control)),
  {control: "UserAgent", key: "chromium_user_agent"},
  {control: "CanvasNoise", key: "chromium_canvas_noise"},
  {control: "AudioNoise", key: "chromium_audio_noise"},
  {control: "Geolocation", key: "geolocation"},
  {control: "WebrtcPolicy", key: "webrtc_policy"},
];

function selectedBuild(prefix) {
  const info = state.engine?.chromium;
  const pin = $(prefix + "ChromiumVersion").value;
  return pin ? info?.installed_versions?.find(build => build.version === pin) : info;
}

function presetControls(prefix) {
  const build = selectedBuild(prefix);
  return presetFields.filter(field => {
    const control = $(prefix + field.control);
    if (control.disabled || (build?.version && build["supports_" + field.key] === false)) return false;
    if (field.key === "geolocation") return !control.querySelector('[value="auto"]')?.disabled;
    if (field.key === "webrtc_policy") return !control.querySelector('[value="proxy"]')?.disabled;
    return true;
  });
}

function readEditorPreset() {
  const values = {};
  for (const field of presetFields) {
    const control = $("f" + field.control);
    values[field.key] = control.type === "checkbox" ? control.checked :
      field.unit ? Number(control.value) : control.value;
  }
  return values;
}

function hardwareModeToOsFamily(mode) {
  const m = String(mode || "manual").trim().toLowerCase();
  if (m === "random" || m === "random_auto") return "auto";
  if (m === "random_macos") return "macos";
  if (m === "random_windows") return "windows";
  return "";
}

async function applyTemplateHardwarePreset(osFamily, templateDefaults = {}) {
  const form = profileForm;
  if (!form || form.saving || form.generatingPreset || $("fLocalFonts").disabled) return false;
  const hwFieldControls = [
    ["chromium_platform", "fChromiumPlatform"],
    ["chromium_webgl", "fChromiumWebgl"],
    ["chromium_screen", "fChromiumScreen"],
    ["browser_window_size", "fBrowserWindowSize"],
    ["chromium_hardware_concurrency", "fHardwareConcurrency"],
    ["chromium_device_memory", "fDeviceMemory"],
  ];
  if (state.engine && !hwFieldControls.some(([, id]) => $(id) && !$(id).disabled)) return false;
  form.generatingPreset = true;
  $("fGenerateChromiumPreset").disabled = true;
  renderPresetAction();
  try {
    const preset = await api("/chromium/fingerprint-preset", {
      method: "POST",
      body: JSON.stringify({
        os_family: osFamily || "auto",
        chromium_version: $("fChromiumVersion").value || "",
        proxy_id: $("fProxy").value || null,
        avoid_existing: true,
      }),
    });
    if (profileForm !== form || $("fLocalFonts").disabled) return false;
    for (const [key, id] of hwFieldControls) {
      const control = $(id);
      const value = preset[key];
      if (!control || control.disabled || value == null) continue;
      control.value = String(value);
    }
    // Keep UA blank on same-OS when template left UA blank; fill UA on cross-OS so UA matches platform.
    if (preset.cross_os_simulated && !templateDefaults.chromium_user_agent && !$("fUserAgent").disabled && preset.chromium_user_agent) {
      $("fUserAgent").value = preset.chromium_user_agent;
      validateUserAgent("f");
    }
    form.generatedBundle = preset;
    form.generatedVersion = $("fChromiumVersion").value;
    form.generatedProxy = $("fProxy").value;
    renderEditorSettings();
    return true;
  } catch (err) {
    if (profileForm === form) toast(err.message, true);
    return false;
  } finally {
    if (profileForm === form) {
      form.generatingPreset = false;
      $("fGenerateChromiumPreset").disabled = $("fLocalFonts").disabled;
      renderPresetAction();
    }
  }
}

async function applyGeneratedChromiumPreset(osFamily = null) {
  const form = profileForm;
  if (!form || form.saving || form.generatingPreset || $("fLocalFonts").disabled) return false;
  const selection = () => JSON.stringify([
    $("fPresetOsFamily").value, $("fChromiumVersion").value, $("fProxy").value, readEditorPreset(),
  ]);
  const before = selection();
  form.generatingPreset = true;
  $("fGenerateChromiumPreset").disabled = true;
  renderPresetAction();
  try {
    const preset = await api("/chromium/fingerprint-preset", {
      method: "POST",
      body: JSON.stringify({
        os_family: osFamily || $("fPresetOsFamily").value || "auto",
        chromium_version: $("fChromiumVersion").value || "",
        proxy_id: $("fProxy").value || null,
      }),
    });
    if (profileForm !== form || $("fLocalFonts").disabled) return false;
    if (selection() !== before) {
      toast("生成期间设置已变更，已保留你的编辑。请按需重新生成。");
      return false;
    }
    const fields = presetControls("f");
    for (const field of fields) {
      const control = $("f" + field.control);
      const value = preset[field.key];
      if (value == null) continue;
      // Valid IANA zones may be absent from the short list of common choices.
      if (field.key === "browser_timezone" && value && !Array.from(control.options).some(o => o.value === value)) {
        control.add(new Option(regionLabel(value), value));
      }
      if (control.type === "checkbox") control.checked = Boolean(value);
      else control.value = String(value);
    }
    validateUserAgent("f");
    toggleGeoCustomFields("f");
    form.generatedBundle = preset;
    form.generatedVersion = $("fChromiumVersion").value;
    form.generatedProxy = $("fProxy").value;
    form.partialPreset = fields.length !== presetFields.length;
    renderEditorSettings();
    return true;
  } catch (err) {
    if (profileForm === form) toast(err.message, true);
    return false;
  } finally {
    if (profileForm === form) {
      form.generatingPreset = false;
      $("fGenerateChromiumPreset").disabled = $("fLocalFonts").disabled;
      renderPresetAction();
    }
  }
}

function renderEditorSettings() {
  const engine = state.engine;
  const chromiumInfo = engine?.chromium;
  $("fHostOs").textContent = chromiumInfo?.host_os || (engine ? "未提供" : "正在读取…");
  $("fHostArch").textContent = chromiumInfo?.host_arch || (engine ? "未提供" : "正在读取…");
  $("fBrowserSummary").textContent = ["Moltskin Chromium", $("fChromiumVersion").value || chromiumInfo?.version, chromiumInfo?.host_os].filter(Boolean).join(" · ");
  $("fFingerprintSummary").textContent = chromiumConfigSummary({
    browser_language: $("fBrowserLanguage").value, browser_timezone: $("fBrowserTimezone").value,
    browser_window_size: $("fBrowserWindowSize").value, chromium_screen: $("fChromiumScreen").value,
    chromium_platform: $("fChromiumPlatform").value, chromium_webgl: $("fChromiumWebgl").value,
    chromium_canvas_noise: $("fCanvasNoise").checked, chromium_audio_noise: $("fAudioNoise").checked,
  });
  $("fNetworkSummary").textContent = $("fProxy").selectedOptions[0]?.text || "";
  const startup = $("fStartupPage");
  renderStartupHint("f");
  $("fStartupSummary").textContent = [$("fHeadless").selectedOptions[0].text,
    startup.selectedOptions[0]?.text, $("fBlockImages").checked && "禁止图片", $("fMuteAudio").checked && "静音"].filter(Boolean).join(" · ");
  const hardwareSummary = chromiumResourceFields.map(f => $("f" + f.control))
    .filter(control => Number(control.value)).map(control => control.selectedOptions[0].text);
  if ($("fHardwareReporting").value === "limited") hardwareSummary.unshift("硬件读数受限");
  $("fHardwareSummary").textContent = hardwareSummary.join(" · ") || "由 Chromium 分配";
  renderPresetHints("f");
  renderEditorPreset();
}
function generateRandomProfileName(platforms = []) {
  const existing = new Set((state.profiles || []).map(p => String(p.name || "").trim().toLowerCase()));
  const firstPlat = Array.isArray(platforms) && platforms.length ? String(platforms[0] || "").trim() : "";
  const platMeta = firstPlat && typeof SOCIAL_PLATFORMS !== "undefined"
    ? (SOCIAL_PLATFORMS.find(item => item.key === firstPlat) || null)
    : null;
  const prefix = (platMeta?.label || firstPlat || "窗口").replace(/\s+/g, "").slice(0, 12);
  const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
  for (let attempt = 0; attempt < 20; attempt++) {
    let suffix = "";
    for (let i = 0; i < 4; i++) {
      suffix += alphabet[Math.floor(Math.random() * alphabet.length)];
    }
    const candidate = `${prefix}-${suffix}`;
    if (!existing.has(candidate.toLowerCase())) return candidate;
  }
  return `${prefix}-${Date.now().toString(36).slice(-4).toUpperCase()}`;
}
function updateEditorName() {
  $("fBasicSummary").textContent = $("fName").value.trim() || (state.editingId ? "待填写名称" : "留空将自动随机命名");
  $("fName").removeAttribute("aria-invalid");
  $("fNameError").textContent = "";
  $("fNameError").hidden = true;
}
function reportNameError(message) {
  $("profileBasics").open = true;
  $("fNameError").textContent = message;
  $("fNameError").hidden = false;
  $("fName").setAttribute("aria-invalid", "true");
  $("fName").focus();
}
function clearExternalIdError() {
  const inp = $("fExternalId");
  const err = $("fExternalIdError");
  if (inp) inp.removeAttribute("aria-invalid");
  if (err) {
    err.textContent = "";
    err.hidden = true;
  }
}
function reportExternalIdError(message) {
  $("profileBasics").open = true;
  const err = $("fExternalIdError");
  if (err) {
    err.textContent = message;
    err.hidden = false;
  }
  const inp = $("fExternalId");
  if (inp) {
    inp.setAttribute("aria-invalid", "true");
    inp.focus();
  }
}
$("fName").addEventListener("input", updateEditorName);
$("fExternalId")?.addEventListener("input", clearExternalIdError);
editor.addEventListener("change", renderEditorSettings);

function presetCompatibilityMessage(platform, webgl, hardwareConcurrency = 0) {
  const pairError = state.engine?.chromium?.incompatible_presets?.find(rule =>
    rule.platform === platform && rule.webgl === webgl)?.message || "";
  if (pairError) return pairError;
  if (webgl && hardwareConcurrency) {
    const chip = webglLabel(webgl);
    const validCores = state.engine?.chromium?.apple_silicon_valid_cores?.[chip];
    if (Array.isArray(validCores) && validCores.length && !validCores.includes(Number(hardwareConcurrency))) {
      return `${chip} 机型规格为 ${validCores.map(c => `${c} 核`).join(" / ")}，不能搭配 ${hardwareConcurrency} 核逻辑处理器。`;
    }
  }
  return "";
}

function renderPresetHints(prefix) {
  const platform = $(prefix + "ChromiumPlatform").value;
  const webgl = $(prefix + "ChromiumWebgl").value;
  const hwControl = $(prefix + "HardwareConcurrency");
  const hwCores = hwControl ? Number(hwControl.value || 0) : 0;
  const warning = presetCompatibilityMessage(platform, webgl, hwCores);
  const hint = $(prefix + "ChromiumWebglHint");
  const build = selectedBuild(prefix);
  const chip = webglLabel(webgl);
  const validCores = chip ? state.engine?.chromium?.apple_silicon_valid_cores?.[chip] : null;
  const coreTip = (!warning && Array.isArray(validCores) && validCores.length && !hwCores)
    ? `；建议同步将逻辑处理器设为 ${validCores.map(c => `${c} 核`).join(" / ")} 以匹配 ${chip}，避免与宿主机核数冲突。`
    : "。";
  hint.classList.toggle("field-error", Boolean(warning));
  hint.textContent = warning ||
    (build?.version && build.supports_chromium_webgl === false ? "所选内核不支持显卡预设，请选择跟随系统。" :
    $(prefix + "WebglDebugInfo").value === "blocked" ? "已限制网页读取显卡调试信息，3D 渲染仍使用本机图形能力。" :
    !webgl ? "跟随系统使用本机图形设备。" :
    `覆盖 WEBGL_debug_renderer_info 厂商/型号，并同步对应硬件家族的 WebGL 参数、扩展列表与 WebGPU 档位${coreTip}`);
  const platformHint = $(prefix + "ChromiumPlatformHint");
  platformHint.textContent = "同步 navigator.platform、UA-CH 与 platformVersion（Windows 11 为 15.0.0/19.0.0，UA 保持标准 Windows NT 10.0）。";
}

function renderEditorPreset() {
  if (!profileForm) return;
  const current = readEditorPreset();
  const preset = profileForm.generatedBundle;
  const matches = preset && !profileForm.partialPreset &&
    profileForm.generatedVersion === $("fChromiumVersion").value &&
    profileForm.generatedProxy === $("fProxy").value &&
    presetFields.every(({key}) => current[key] === preset[key]);
  $("fChromiumPresetLabel").textContent = matches ?
    `已套用 ${preset.template_label} · ${preset.fidelity_note || "仅供兼容性测试"}` :
    profileForm.partialPreset ? "部分设置无法应用，请核对当前表单。" :
    preset ? "已调整预设，以下设置以当前表单为准。" : "按所选平台生成一组可编辑的浏览器设置。";
  const values = $("fPresetValues");
  values.replaceChildren();
  const visible = Boolean(preset || current.chromium_platform || current.chromium_webgl ||
    current.chromium_screen || current.browser_window_size || current.chromium_user_agent ||
    current.chromium_hardware_concurrency || current.chromium_device_memory);
  $("fPresetInfo").hidden = !visible;
  if (!visible) return;
  $("fPresetCaption").textContent = $("fLocalFonts").disabled ? "已保存的窗口配置" :
    profileForm.partialPreset ? "部分预设未应用，请核对以下设置" : "当前表单配置 · 保存后生效";
  const items = [
    ["预设机型", matches && preset.template_label],
    ["运行平台", regionLabel(current.chromium_platform) || "跟随系统"],
    ["显卡渲染", webglLabel(current.chromium_webgl) || "跟随系统"],
    ["屏幕 / 窗口", [regionLabel(current.chromium_screen), current.browser_window_size && ("窗口 " + regionLabel(current.browser_window_size))].filter(Boolean).join(" · ")],
    ["网页硬件设置", [current.chromium_hardware_concurrency && `${current.chromium_hardware_concurrency} 个逻辑处理器`,
      current.chromium_device_memory && `近似内存 ${current.chromium_device_memory} GiB`].filter(Boolean).join(" · ")],
    ["语言 / 时区", [regionLabel(current.browser_language), regionLabel(current.browser_timezone)].filter(Boolean).join(" · ")],
    ["User-Agent", current.chromium_user_agent || "跟随内核默认"],
    ["配置提示", presetCompatibilityMessage(current.chromium_platform, current.chromium_webgl, current.chromium_hardware_concurrency)],
  ];
  for (const [label, value] of items) {
    if (!value) continue;
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = value;
    values.append(term, description);
  }
}

function updateOptions(control, choices, value) {
  if (control.options.length !== choices.length || choices.some(([key, label], i) =>
    control.options[i]?.value !== key || control.options[i]?.text !== label)) {
    control.replaceChildren(...choices.map(([key, label]) => new Option(label, key)));
  }
  if (control.value !== value) control.value = value;
}

function setChromiumBuildChoices(prefix, info, storedVersion, locked) {
  const catalog = info?.installed_versions;
  const version = $(prefix + "ChromiumVersion");
  const pin = storedVersion ?? version.value;
  const builds = catalog || [];
  const versionOptions = [["", info?.version ? "跟随本机默认 · " + info.version : "跟随本机默认"],
    ...builds.map(build => [build.version, build.version])];
  const selected = builds.find(build => build.version === pin);
  if (pin && !selected) versionOptions.push([pin, pin + "（本机未安装）"]);
  updateOptions(version, versionOptions, pin);
  if (pin && !selected) version.selectedOptions[0].disabled = true;
  version.disabled = locked || !catalog || (!builds.length && !pin);
  const versionHint = $(prefix + "ChromiumVersionHint");
  if (!state.engine) versionHint.textContent = "正在读取已安装内核…";
  else if (pin && !selected) versionHint.textContent = "此窗口固定的版本不可用。启动前请重新安装或选择其他版本。";
  else if (!catalog) versionHint.textContent = "当前服务未提供已安装版本列表。";
  else if (!builds.length) versionHint.textContent = "本机尚无可用内核。";
  else if (!info.version && !pin) versionHint.textContent = "本机缺少默认内核，请选择一个已安装版本。";
  else versionHint.textContent = `本机可用 ${builds.length} 个版本。选择具体版本可固定此窗口的内核。`;
  return pin ? selected : info;
}

function validateUserAgent(prefix, focusInvalid = false) {
  const ua = $(prefix + "UserAgent");
  const value = ua.value;
  const error = $(prefix + "UserAgentError");
  let message = "";
  if (!ua.disabled && $(prefix + "Engine").value === "chromium") {
    if (value.length > 512) message = "User-Agent 最多 512 个字符，请缩短后保存。";
    else if (/[^\x20-\x7e]/.test(value)) message = "请使用单行可打印 ASCII 字符，移除换行、制表符或非英文字符。";
    else if (value !== value.trim()) message = "请移除首尾空格，或清空以使用默认值。";
  }
  error.textContent = message;
  error.hidden = !message;
  ua.setAttribute("aria-invalid", String(Boolean(message)));
  $(prefix + "ResetUserAgent").disabled = ua.disabled || !value;
  if (focusInvalid && message) {
    if (prefix === "f") showEditorSection("profileBrowser");
    ua.focus();
  }
  return !message;
}

const platformPreviewChoices = [
  {control: "PreviewPlatform", key: "preview_platform", options: "preview_platforms", fallback: "跟随本机系统"},
  {control: "PreviewArchitecture", key: "preview_architecture", options: "preview_architectures", fallback: "跟随本机架构"},
];
let platformPreviewRequest = null;

function platformPreviewSettings(prefix) {
  return {
    preview_platform: $(prefix + "PreviewPlatform").value,
    preview_architecture: $(prefix + "PreviewArchitecture").value,
    preview_platform_version: $(prefix + "PreviewPlatformVersion").value,
  };
}

function clearPlatformPreview() {
  platformPreviewRequest?.abort();
  platformPreviewRequest = null;
  $("fPlatformPreviewResult").textContent = "";
}

function updatePlatformPreviewActions(prefix, focusInvalid = false) {
  const version = $(prefix + "PreviewPlatformVersion");
  const invalid = $(prefix + "Engine").value === "chromium" && !version.disabled && version.validity.patternMismatch;
  version.setAttribute("aria-invalid", String(invalid));
  $(prefix + "PreviewVersionError").hidden = !invalid;
  const settings = platformPreviewSettings(prefix);
  $(prefix + "ResetPlatformPreview").disabled = version.disabled || !Object.values(settings).some(Boolean);
  if (prefix === "f") {
    const build = $("fChromiumVersion");
    const hasBuild = build.value ? !build.selectedOptions[0]?.disabled : Boolean(state.engine?.chromium?.version);
    $("fRunPlatformPreview").disabled = version.disabled || !hasBuild || invalid || Boolean(platformPreviewRequest);
  }
  if (invalid && focusInvalid) {
    if (prefix === "f") showEditorSection("profileBrowser");
    version.focus();
  }
  return !invalid;
}

function setPlatformPreviewFields(prefix, info, saved, locked) {
  const supported = platformPreviewChoices.every(field => info?.[field.options]?.length);
  for (const {control, key, options, fallback} of platformPreviewChoices) {
    const input = $(prefix + control);
    const value = saved ? saved[key] || "" : input.value;
    const choices = [["", fallback], ...(info?.[options] || []).filter(Boolean).map(v => [v, v])];
    if (value && !choices.some(([key]) => key === value)) choices.push([value, value + "（已保存）"]);
    updateOptions(input, choices, value);
    input.disabled = locked || !supported;
  }
  const version = $(prefix + "PreviewPlatformVersion");
  if (saved) version.value = saved.preview_platform_version || "";
  version.disabled = locked || !supported;
  const note = $(prefix + "PreviewAvailability");
  note.textContent = !state.engine ? "正在读取预览选项…" : !supported ? "当前服务版本未提供本地预览。" :
    locked ? "关闭此窗口后可修改预览设置。" : "";
  note.hidden = !note.textContent;
  updatePlatformPreviewActions(prefix);
}

async function runPlatformPreview() {
  const button = $("fRunPlatformPreview");
  if (button.disabled || !profileForm) return;
  const result = $("fPlatformPreviewResult");
  const request = new AbortController();
  platformPreviewRequest = request;
  button.disabled = true;
  result.textContent = "正在读取本地测试页…";
  try {
    const data = await api("/chromium/platform-preview", {method: "POST", signal: request.signal,
      body: JSON.stringify({...platformPreviewSettings("f"), chromium_version: $("fChromiumVersion").value})});
    if (platformPreviewRequest !== request) return;
    const readings = [["系统", data.platform], ["系统版本", data.platform_version], ["架构", data.architecture], ["位数", data.bitness]];
    result.textContent = "UA-CH 实测　" + readings.map(([label, value]) => label + " " + (value || "浏览器未提供")).join(" · ");
  } catch (err) {
    if (platformPreviewRequest === request) result.textContent = "本地预览失败：" + err.message;
  } finally {
    if (platformPreviewRequest === request) {
      platformPreviewRequest = null;
      updatePlatformPreviewActions("f");
    }
  }
}

function setEngineFields(prefix, saved = null) {
  const select = $(prefix + "Engine");
  const chromium = select.value === "chromium";
  for (const field of select.closest("dialog").querySelectorAll("[data-engine]")) {
    field.hidden = field.dataset.engine !== select.value;
  }
  const hint = $(prefix + "EngineHint");
  const unavailable = state.engine?.chromium?.available === false;
  const locked = $(prefix + "LocalFonts").disabled;
  const proxy = $(prefix + "Proxy");
  proxy.disabled = chromium && locked;
  fillProxyChoices(prefix, saved ? saved.proxy?.id || "" : proxy.value);
  const info = state.engine?.chromium;
  const ua = $(prefix + "UserAgent");
  if (saved) ua.value = saved.chromium_user_agent || "";
  ua.disabled = locked || !info?.supports_custom_user_agent;
  $(prefix + "UserAgentHint").textContent = locked ? "关闭此窗口后可修改 User-Agent。" :
    !state.engine ? "正在读取内核设置…" : !info?.supports_custom_user_agent ? "当前服务版本未提供 UA 编辑，请更新后使用。" :
    "下次启动生效。最多 512 个可打印 ASCII 字符。Client Hints 由 Chromium 处理。";
  validateUserAgent(prefix);
  const capabilities = setChromiumBuildChoices(prefix, info, saved ? saved.chromium_version || "" : null, locked);
  for (const field of chromiumPrivacyFields) {
    const control = $(prefix + field.control);
    const supported = capabilities?.["supports_" + field.key + "_policy"] === true;
    if (saved) control.value = saved[field.key] || "standard";
    control.disabled = locked || !state.engine;
    control.querySelector(`option[value="${field.restricted}"]`).disabled = !supported;
    $(prefix + field.hint).textContent = !state.engine ? "正在读取内核设置…" :
      supported ? field.description : "当前选择的内核不支持此限制，可使用标准设置。";
  }
  setPlatformPreviewFields(prefix, info, saved, locked);
  for (const field of chromiumResourceFields) {
    const control = $(prefix + field.control);
    const limits = info?.[field.options] || [];
    const limit = saved ? String(saved[field.key] || 0) : control.value;
    const choices = [["0", "由 Chromium 分配"], ...limits.map(n => [String(n), n + " " + field.unit])];
    if (!choices.some(([key]) => key === limit)) choices.push([limit, limit + " " + field.unit + "（已保存）"]);
    updateOptions(control, choices, limit);
    control.disabled = locked || !limits.length;
  }
  const mute = $(prefix + "MuteAudio");
  if (saved) mute.checked = Boolean(saved.chromium_mute_audio);
  mute.disabled = locked || !info?.chromium_renderer_limits;
  const canvasNoise = $(prefix + "CanvasNoise");
  const canvasNoiseSupported = capabilities?.supports_canvas_noise_policy === true;
  if (saved) canvasNoise.checked = Boolean(saved.chromium_canvas_noise);
  canvasNoise.disabled = locked || !canvasNoiseSupported;
  const canvasNoiseHint = "开启后，Canvas 和 WebGL 读回的部分像素会有 ±1 的色值变化。精确取色、逐像素比对或无损复制时，请关闭此项。";
  $(prefix + "CanvasNoiseHint").textContent = locked ? (canvasNoise.checked ? canvasNoiseHint + "关闭窗口后可修改。" : "关闭此窗口后可修改像素噪声。") :
    !state.engine ? "正在读取内核设置…" : !canvasNoiseSupported ? "当前内核不支持像素噪声，请更新内核后使用。" :
    canvasNoiseHint;
  const audioNoise = $(prefix + "AudioNoise");
  const audioNoiseSupported = capabilities?.supports_audio_noise_policy === true;
  if (saved) audioNoise.checked = Boolean(saved.chromium_audio_noise);
  audioNoise.disabled = locked || !audioNoiseSupported;
  $(prefix + "AudioNoiseHint").textContent = locked ? "关闭此窗口后可修改音频噪声。" :
    !state.engine ? "正在读取内核设置…" : !audioNoiseSupported ? "当前内核不支持音频噪声，请更新内核后使用。" :
    "开启后，OfflineAudioContext 渲染结果和解码音频会带稳定的微小样本扰动，听感不变。";
  for (const field of chromiumProfileFields) {
    const choices = state.engine?.chromium?.[field.options] || [];
    const control = $(prefix + field.control);
    const value = saved ? saved[field.key] || "" : control.value;
    const values = ["", ...choices];
    if (value && !values.includes(value)) values.push(value);
    const optionLabel = field.label || regionLabel;
    if (values.length !== control.options.length || values.some((v, i) => control.options[i]?.value !== v)) {
      control.replaceChildren(...values.map(v => new Option(v ? optionLabel(v) : field.fallback, v)));
    }
    if (control.value !== value) control.value = value;
    control.disabled = locked || !choices.length;
  }
  if (prefix === "f") {
    const note = $("fRegionHint");
    note.textContent = locked ? "关闭此窗口后可修改指纹设置。" :
      !state.engine ? "正在读取内核支持的设置…" :
      chromiumProfileFields.every(f => !state.engine.chromium?.[f.options]?.length) ? "当前服务未提供区域设置选项。" : "";
    note.hidden = !note.textContent;
  }
  for (const [field, hintId, supported, label, message] of [
    ["MediaCapture", "MediaHint", capabilities?.supports_media_capture_policy, "媒体", "已经授权的网站也无法采集。"],
    ["Geolocation", "LocationHint", capabilities?.supports_geolocation_policy, "定位", "已经授权的网站也无法读取位置。"],
  ]) {
    const control = $(prefix + field);
    control.disabled = locked || supported === undefined;
    control.querySelector('[value="blocked"]').disabled = !supported;
    if (field === "Geolocation") {
      const spoofSupported = capabilities?.supports_geolocation_spoof_policy !== false;
      for (const mode of ["auto", "custom"]) {
        const opt = control.querySelector(`[value="${mode}"]`);
        if (opt) opt.disabled = !spoofSupported;
      }
      if (saved) {
        $(prefix + "GeoLat").value = saved.geolocation_latitude ?? "";
        $(prefix + "GeoLon").value = saved.geolocation_longitude ?? "";
        $(prefix + "GeoAcc").value = saved.geolocation_accuracy ? String(saved.geolocation_accuracy) : "";
      }
      for (const sub of ["GeoLat", "GeoLon", "GeoAcc"]) $(prefix + sub).disabled = locked;
      toggleGeoCustomFields(prefix);
    }
    $(prefix + hintId).textContent = !state.engine ? "正在读取内核信息…" :
      supported === undefined ? `选择支持${label}权限的已安装内核后可设置。` :
      !supported ? `需要安装支持${label}权限的 Moltskin Chromium，才能以阻止模式启动。` :
      field === "Geolocation" ? "自动定位使用代理出口坐标。缺少出口坐标时，窗口和自检都将阻止网站读取位置。" :
      "选择阻止后，" + message;
  }
  const webrtcControl = $(prefix + "WebrtcPolicy");
  if (webrtcControl) {
    if (saved) webrtcControl.value = saved.webrtc_policy || "standard";
    const webrtcIpSupported = capabilities?.supports_webrtc_ip_policy !== false;
    const proxyOpt = webrtcControl.querySelector('[value="proxy"]');
    if (proxyOpt) proxyOpt.disabled = !webrtcIpSupported;
    webrtcControl.disabled = locked || !state.engine;
  }
  if (prefix === "f") {
    $("fPresetOsFamily").disabled = locked;
    $("fGenerateChromiumPreset").disabled = locked || Boolean(profileForm?.generatingPreset);
  }
  if (prefix === "b") renderPresetHints(prefix);
  hint.textContent = chromium && unavailable ? "本机 Chromium 暂不可用，可先保存环境配置。" : "";
  if (chromium && locked) {
    hint.textContent += "关闭此窗口后可修改指纹设置。";
  }
  hint.hidden = !hint.textContent;
}

function engineSettings(prefix, creating) {
  const engine = $(prefix + "Engine").value;
  const values = creating ? { engine } : {};
  const proxy = $(prefix + "Proxy");
  if (!proxy.disabled) values.proxy_id = proxy.value || null;
  if (engine === "chromium") {
    const version = $(prefix + "ChromiumVersion");
    const ua = $(prefix + "UserAgent");
    if (!ua.disabled) values.chromium_user_agent = ua.value;
    if (!version.disabled && !version.selectedOptions[0]?.disabled) values.chromium_version = version.value;
    if (!$(prefix + "PreviewPlatformVersion").disabled) Object.assign(values, platformPreviewSettings(prefix));
    for (const field of chromiumResourceFields) {
      const control = $(prefix + field.control);
      if (!control.disabled) values[field.key] = Number(control.value);
    }
    const mute = $(prefix + "MuteAudio");
    if (!mute.disabled) values.chromium_mute_audio = mute.checked;
    const canvasNoise = $(prefix + "CanvasNoise");
    if (!canvasNoise.disabled) values.chromium_canvas_noise = canvasNoise.checked;
    const audioNoise = $(prefix + "AudioNoise");
    if (!audioNoise.disabled) values.chromium_audio_noise = audioNoise.checked;
    for (const field of chromiumProfileFields) {
      const control = $(prefix + field.control);
      if (!control.disabled) values[field.key] = control.value;
    }
    const fonts = $(prefix + "LocalFonts");
    if (!fonts.disabled) values.local_fonts = fonts.value;
    const media = $(prefix + "MediaCapture");
    if (!media.disabled) values.media_capture = media.value;
    const location = $(prefix + "Geolocation");
    if (!location.disabled) {
      values.geolocation = location.value;
      if (location.value === "custom") {
        const latRaw = $(prefix + "GeoLat").value.trim();
        const lonRaw = $(prefix + "GeoLon").value.trim();
        const accRaw = $(prefix + "GeoAcc").value.trim();
        values.geolocation_latitude = latRaw === "" ? null : Number(latRaw);
        values.geolocation_longitude = lonRaw === "" ? null : Number(lonRaw);
        values.geolocation_accuracy = accRaw === "" ? 0 : Number(accRaw);
      } else {
        values.geolocation_latitude = null;
        values.geolocation_longitude = null;
        values.geolocation_accuracy = 0;
      }
    }
    const webrtc = $(prefix + "WebrtcPolicy");
    if (webrtc && !webrtc.disabled) values.webrtc_policy = webrtc.value;
    for (const field of chromiumPrivacyFields) {
      const control = $(prefix + field.control);
      if (!control.disabled) values[field.key] = control.value;
    }
  }
  return values;
}

$("fEngine").onchange = () => { clearPlatformPreview(); setEngineFields("f"); toggleGeoCustomFields("f"); renderPresetAction(); };
$("fGeolocation").onchange = () => toggleGeoCustomFields("f");
$("bGeolocation").onchange = () => toggleGeoCustomFields("b");
for (const field of ["ChromiumPlatform", "ChromiumWebgl", "WebglDebugInfo"]) {
  $("b" + field).addEventListener("change", () => renderPresetHints("b"));
}
$("fStartupPage").onchange = () => renderStartupHint("f");
$("fProxy").addEventListener("change", () => {
  const form = profileForm;
  if (!form || !form.generatedBundle || form.generatedProxy === $("fProxy").value) return;
  const genLang = form.generatedBundle.browser_language || "";
  const genTz = form.generatedBundle.browser_timezone || "";
  if (genLang && $("fBrowserLanguage").value === genLang) $("fBrowserLanguage").value = "";
  if (genTz && $("fBrowserTimezone").value === genTz) $("fBrowserTimezone").value = "";
  form.generatedProxy = $("fProxy").value;
  renderEditorSettings();
});
$("fGenerateChromiumPreset").onclick = () => applyGeneratedChromiumPreset();
$("bEngine").onchange = () => { setEngineFields("b"); toggleGeoCustomFields("b"); renderStartupHint("b"); };
$("bHeadless").onchange = $("bStartupPage").onchange = () => renderStartupHint("b");
for (const prefix of ["f", "b"]) {
  $(prefix + "PlatformPreview").insertAdjacentHTML("beforeend", `<div class="preview-fields">
    <p class="preview-note">这些设置仅用于本地测试页的 UA-CH 读数。常规网页沿用“指纹设置”中的运行平台或本机默认值。</p>
    <div class="field"><label for="${prefix}PreviewPlatform">测试系统</label><select class="select" id="${prefix}PreviewPlatform"><option value="">跟随本机系统</option></select></div>
    <div class="field"><label for="${prefix}PreviewArchitecture">测试处理器架构</label><select class="select" id="${prefix}PreviewArchitecture"><option value="">跟随本机架构</option></select></div>
    <div class="field full"><label for="${prefix}PreviewPlatformVersion">预览系统版本（可选）</label>
      <input class="input" id="${prefix}PreviewPlatformVersion" pattern="[0-9]{1,5}([.][0-9]{1,5}){0,2}" placeholder="例如 15.4.1" dir="ltr" spellcheck="false" aria-describedby="${prefix}PreviewVersionHint ${prefix}PreviewVersionError">
      <span class="hint" id="${prefix}PreviewVersionHint">UA-CH 的 platformVersion。留空时，同一系统沿用本机读数，跨系统则留空。</span>
      <span class="hint field-error" id="${prefix}PreviewVersionError" aria-live="polite" hidden>请输入 1 至 3 段数字，每段 1 至 5 位，以英文句点分隔。</span>
    </div>
    <p class="preview-note" id="${prefix}PreviewAvailability" hidden></p>
    <div class="preview-actions">${prefix === "f" ? '<button class="btn" id="fRunPlatformPreview" type="button">运行本地预览</button>' : ""}
      <button class="btn" id="${prefix}ResetPlatformPreview" type="button">重置预览设置</button></div>
    ${prefix === "f" ? '<p class="preview-result" id="fPlatformPreviewResult" role="status"></p>' : ""}
  </div>`);
  const changed = () => {
    if (prefix === "f") clearPlatformPreview();
    updatePlatformPreviewActions(prefix);
  };
  $(prefix + "PreviewPlatform").onchange = changed;
  $(prefix + "PreviewArchitecture").onchange = changed;
  $(prefix + "PreviewPlatformVersion").oninput = changed;
  $(prefix + "ResetPlatformPreview").onclick = () => {
    for (const control of ["PreviewPlatform", "PreviewArchitecture", "PreviewPlatformVersion"]) $(prefix + control).value = "";
    changed();
    $(prefix + "PreviewPlatform").focus();
  };
  $(prefix + "ChromiumVersion").onchange = () => {
    if (prefix === "f") clearPlatformPreview();
    setEngineFields(prefix);
  };
  const ua = $(prefix + "UserAgent");
  ua.oninput = () => {
    validateUserAgent(prefix);
    if (prefix === "f") renderEditorPreset();
  };
  $(prefix + "ResetUserAgent").onclick = () => {
    ua.value = "";
    validateUserAgent(prefix);
    if (prefix === "f") renderEditorPreset();
    ua.focus();
  };
}
$("fRunPlatformPreview").onclick = runPlatformPreview;

function updateEditLock(id, status) {
  if (!$("profileMask").classList.contains("show") || state.editingId !== id || $("fEngine").value !== "chromium") return;
  $("fLocalFonts").disabled = status === "running";
  setEngineFields("f");
}

async function openProfileModal(id = null, {engine = "chromium", section = "profileBasics", autoPreset = false, credPlatform = "", onCreated = null, onSaved = null, onClose = null, beforeOpen = null} = {}) {
  clearPlatformPreview();
  const form = { id, saving: false, generatingPreset: false, generatedBundle: null, onCreated, onSaved, onClose };
  profileForm = form;
  state.editingId = id;
  const isEdit = Boolean(id);
  $("profileModalTitle").textContent = isEdit ? "编辑环境" : "创建窗口";
  $("confirmProfile").textContent = isEdit ? "保存更改" : "创建窗口";
  fillSelects();

  let p = null;
  if (isEdit) {
    try {
      p = await api(`/profiles/${id}`);
    } catch (err) {
      return toast(err.message, true);
    }
    if (profileForm !== form) return;
  } else {
    if (typeof settingsCache === "undefined" || !settingsCache) {
      try {
        const fetched = await api("/settings");
        if (typeof settingsCache !== "undefined") settingsCache = fetched;
      } catch (_) {}
    }
    if (profileForm !== form) return;
    const pd = (typeof settingsCache !== "undefined" && settingsCache?.profile_defaults) || {};
    p = {
      browser_language: pd.language_mode === "fixed" ? (pd.browser_language || "") : "",
      browser_timezone: pd.browser_timezone || "",
      startup_page: pd.startup_page || "default",
      startup_urls: Array.isArray(pd.startup_urls) ? pd.startup_urls : [],
      chromium_platform: pd.chromium_platform || "",
      chromium_user_agent: pd.chromium_user_agent || "",
      browser_window_size: pd.browser_window_size || "",
      chromium_screen: pd.chromium_screen || "",
      chromium_webgl: pd.chromium_webgl || "",
      webrtc_policy: pd.webrtc_policy || "standard",
      geolocation: pd.geolocation || "standard",
      local_fonts: pd.local_fonts || "restricted",
      block_images: Boolean(pd.block_images),
      chromium_mute_audio: Boolean(pd.chromium_mute_audio),
      chromium_canvas_noise: Boolean(pd.chromium_canvas_noise),
      chromium_audio_noise: pd.chromium_audio_noise !== undefined ? Boolean(pd.chromium_audio_noise) : true,
    };
  }
  $("fName").value = isEdit ? (p?.name || "") : "";
  updateEditorName();
  $("fEngine").value = "chromium";
  $("fEngine").disabled = true;
  $("fLocalFonts").value = p?.local_fonts || "standard";
  $("fLocalFonts").disabled = Boolean(isEdit && p?.status === "running");
  $("fMediaCapture").value = p?.media_capture || "standard";
  $("fGeolocation").value = p?.geolocation || "standard";
  $("fWebrtcPolicy").value = p?.webrtc_policy || "standard";
  setEngineFields("f", p || {});
  if (!isEdit && p?.chromium_user_agent) {
    $("fUserAgent").value = p.chromium_user_agent;
    validateUserAgent("f");
  }
  renderModuleCheckboxes("fModule", isEdit ? profileModulesOf(p) : (defaultNewWindowModule() ? [defaultNewWindowModule()] : []));
  $("fHeadless").value = p?.headless ? "1" : "0";
  if ($("fTags")) $("fTags").value = (p?.tags || []).join(", ");
  if ($("fBadgeText")) $("fBadgeText").value = p?.badge_text || "";
  if ($("fBadgeColor")) $("fBadgeColor").value = p?.badge_color || "";
  if ($("fExternalId")) {
    $("fExternalId").value = isEdit ? (p?.external_id || "") : "";
    clearExternalIdError();
  }
  $("fRemark").value = p?.remark || "";
  initSocialCredDrafts(p, credPlatform);
  if ($("fEmailProfile") && typeof window.buildEmailProfileOptionsHtml === "function") {
    $("fEmailProfile").innerHTML = window.buildEmailProfileOptionsHtml(id || "", p?.email_profile_id || "");
    $("fEmailProfile").value = p?.email_profile_id || "";
  }
  if ($("fSmsPhone")) $("fSmsPhone").value = p?.sms_phone || "";
  updateSocialSummary();
  $("fStartupPage").value = p?.startup_page || "default";
  $("fStartupUrls").value = (p?.startup_urls || []).join("\n");
  $("fBlockImages").checked = Boolean(p?.block_images);
  $("fNextLaunch").hidden = !isEdit;
  resetInlineCustomProxyFields();
  renderDirectIpHints();
  renderPresetAction();
  renderEditorSettings();
  if (!isEdit && autoPreset) {
    await applyGeneratedChromiumPreset("auto");
    if (profileForm !== form) return;
  } else if (!isEdit) {
    const pd = (typeof settingsCache !== "undefined" && settingsCache?.profile_defaults) || {};
    const templateRandomOs = hardwareModeToOsFamily(pd.hardware_mode ?? "random_auto");
    if (templateRandomOs) {
      if ($("fPresetOsFamily") && Array.from($("fPresetOsFamily").options).some((o) => o.value === templateRandomOs)) {
        $("fPresetOsFamily").value = templateRandomOs;
      }
      await applyTemplateHardwarePreset(templateRandomOs, pd);
      if (profileForm !== form) return;
    }
  }
  if (state.engine) {
    setEngineFields("f");
    renderEditorSettings();
  }
  if (typeof beforeOpen === "function") {
    beforeOpen(form);
  }
  $(section).open = true;
  openModal("profileMask", section === "profileBasics" ? $("fName") : $(section).querySelector("summary"));
  if (section === "profileBasics") editor.querySelector(".editor-sections").scrollTop = 0;
  else showEditorSection(section);
}

function fillProxyChoices(prefix, selected) {
  const control = $(prefix + "Proxy");
  const chromium = $(prefix + "Engine").value === "chromium";
  const choices = [["", chromium ? "系统网络" : "不使用代理"]];
  const unavailable = new Set();
  for (const p of state.proxies) {
    const compatible = p.chromium_compatible ?? ["http", "https", "socks5"].includes(p.protocol);
    if (chromium && !compatible) {
      choices.push([p.id, p.name + "（Chromium 不支持）"]);
      unavailable.add(p.id);
    } else {
      choices.push([p.id, `${p.name} · ${p.host}:${p.port}${p.country ? " (" + p.country + ")" : ""}`]);
    }
  }
  if (selected && !choices.some(([id]) => id === selected)) {
    choices.push([selected, "已选代理不在代理库中"]);
    unavailable.add(selected);
  }
  updateOptions(control, choices, selected);
  for (const option of control.options) option.disabled = unavailable.has(option.value);
  $(prefix + "ProxyHint").textContent = chromium ?
    "支持 HTTP、HTTPS 和 SOCKS5（含账号密码）。密码由本地代理桥转发，不会写入浏览器命令行。" :
    "可在「代理 IP」中添加代理，再绑定到窗口。";
}

$("fAlignProxy").onclick = async () => {
  const proxyId = $("fProxy").value;
  if (!proxyId) return toast("请先选择一个代理。", true);
  if (!state.editingId) return toast("请先保存环境，再按代理出口对齐时区和语言。", true);
  const button = $("fAlignProxy");
  button.disabled = true;
  try {
    const data = await api(`/profiles/${state.editingId}/align-proxy`, { method: "POST" });
    const tzControl = $("fBrowserTimezone");
    const tzValue = data.browser_timezone || "";
    if (tzValue && !Array.from(tzControl.options).some(o => o.value === tzValue)) {
      tzControl.add(new Option(regionLabel(tzValue), tzValue));
    }
    tzControl.value = tzValue;
    $("fBrowserLanguage").value = data.browser_language || "";
    renderEditorSettings();
    const hint = $("fAlignProxyHint");
    hint.hidden = false;
    hint.textContent = `已按出口 ${data.country || "未知"}（${data.exit_ip || "?"}）对齐：${data.browser_timezone} · ${data.browser_language}。保存后生效。`;
    toast("已按代理出口对齐时区和语言。");
  } catch (err) {
    toast(err.message, true);
  } finally {
    button.disabled = false;
  }
};

function validateProxyChoice(prefix) {
  const control = $(prefix + "Proxy");
  if (control.disabled || !control.selectedOptions[0]?.disabled) return true;
  if (prefix === "f") showEditorSection("profileNetwork");
  control.focus();
  toast("当前内核无法使用已选代理，请重新选择网络。", true);
  return false;
}

function validatePrivacyChoices(prefix) {
  if ($(prefix + "Engine").value !== "chromium") return true;
  for (const field of chromiumPrivacyFields) {
    const control = $(prefix + field.control);
    if (!control.disabled && control.selectedOptions[0]?.disabled) {
      if (prefix === "f") showEditorSection(control.closest(".editor-section").id);
      control.focus();
      toast(`请选择支持「${control.labels[0].textContent}」限制的内核，或将该设置改为标准。`, true);
      return false;
    }
  }
  return true;
}

function renderModuleCheckboxes(containerId, selectedKeys = []) {
  const box = $(containerId);
  if (!box) return;
  if (!MODULES.length) {
    box.innerHTML = `<div class="hint" style="padding:4px 0">暂未启用工作台插件，可在「扩展中心 → 工作台插件」按需开启</div>`;
    return;
  }
  const set = new Set(Array.isArray(selectedKeys) ? selectedKeys : []);
  box.innerHTML = MODULES.map((m) => {
    const checked = set.has(m.key);
    return `<label class="module-check-item">
      <input type="checkbox" value="${m.key}" ${checked ? "checked" : ""}>
      <span class="module-check-text"><strong>${esc(m.label)}</strong><small>${esc(m.hint)}</small></span>
    </label>`;
  }).join("");
}

function readModuleCheckboxes(containerId) {
  const box = $(containerId);
  if (!box) return [];
  return [...box.querySelectorAll('input[type="checkbox"]:checked')].map((el) => el.value);
}

function fillSelects() {
  fillProxyChoices("f", $("fProxy").value);
  if ($("batchMask").open) fillProxyChoices("b", $("bProxy").value);

  const modBox = $("fModule");
  if (modBox && !modBox.children.length) {
    renderModuleCheckboxes("fModule", defaultNewWindowModule() ? [defaultNewWindowModule()] : []);
  }
}

$("confirmProfile").onclick = async () => {
  const form = profileForm;
  if (!form || form.saving || form.generatingPreset) return;
  let name = $("fName").value.trim();
  if (!name) {
    if (state.editingId) return reportNameError("请填写窗口名称");
    name = generateRandomProfileName(getSelectedSocialPlatformList());
    $("fName").value = name;
  }
  if (Array.from(name).length > 120) return reportNameError("窗口名称最多 120 个字符");
  const selectedModules = readModuleCheckboxes("fModule");
  const editingProfile = state.editingId ? state.profiles.find((x) => x.id === state.editingId) : null;
  const hiddenModules = editingProfile && typeof hiddenProfileModulesOf === "function"
    ? hiddenProfileModulesOf(editingProfile)
    : [];
  const finalModules = [...selectedModules, ...hiddenModules.filter((k) => !selectedModules.includes(k))];
  if (!validateProxyChoice("f") || !validatePrivacyChoices("f") || !updatePlatformPreviewActions("f", true) || !validateUserAgent("f", true)) return;
  flushActiveSocialCredDraft();
  const selPlats = getSelectedSocialPlatformList();
  const primaryDraft = getSocialCredDraft(selPlats[0] || "__default__");
  const payload = {
    name,
    ...engineSettings("f", !state.editingId),
    startup_page: $("fStartupPage").value,
    startup_urls: $("fStartupPage").value === "custom" ? parseStartupUrlsInput("f") : [],
    block_images: $("fBlockImages").checked,
    module: finalModules.join(","),
    modules: finalModules,
    headless: $("fHeadless").value === "1",
    badge_text: ($("fBadgeText")?.value || "").trim(),
    badge_color: $("fBadgeColor")?.value || "",
    remark: $("fRemark").value.trim(),
    social_platform: $("fSocialPlatform").value,
    account_username: primaryDraft.username,
    email_profile_id: $("fEmailProfile")?.value || null,
    sms_phone: ($("fSmsPhone")?.value || "").trim(),
    tags: ($("fTags")?.value || "").split(",").map((x) => x.trim()).filter(Boolean),
  };
  const externalId = ($("fExternalId")?.value || "").trim();
  if (state.editingId || externalId) payload.external_id = externalId;
  if (primaryDraft.password) payload.account_password = primaryDraft.password;
  else if (!state.editingId) payload.account_password = "";
  if (primaryDraft.totp_secret) payload.totp_secret = primaryDraft.totp_secret;
  else if (!state.editingId) payload.totp_secret = "";
  if (selPlats.length) {
    payload.platform_credentials = selPlats.map((pk) => {
      const d = getSocialCredDraft(pk);
      const entry = { platform: pk, username: d.username };
      if (d.site_url) entry.site_url = d.site_url;
      if (d.password) entry.password = d.password;
      if (d.totp_secret) entry.totp_secret = d.totp_secret;
      return entry;
    });
  }
  form.saving = true;
  renderPresetAction();
  try {
    const customHost = $("fCustomHost").value.trim();
    const customPort = Number($("fCustomPort").value);
    const rawPaste = $("fProxyPaste").value.trim();
    if (!customHost && rawPaste) {
      const parsed = await api("/proxies/parse", { method: "POST", body: JSON.stringify({ text: rawPaste }) });
      fillInlineCustomProxyFields(parsed);
    }
    if ($("fCustomHost").value.trim()) {
      const pHost = $("fCustomHost").value.trim();
      const pPort = Number($("fCustomPort").value);
      if (!pPort || pPort < 1 || pPort > 65535) {
        showEditorSection("profileNetwork");
        $("fCustomPort").focus();
        throw new Error("自定义代理端口须在 1–65535 之间");
      }
      const createdProxy = await api("/proxies", {
        method: "POST",
        body: JSON.stringify({
          name: $("fCustomProxyName").value.trim() || `${pHost}:${pPort}`,
          protocol: $("fCustomProto").value,
          host: pHost,
          port: pPort,
          username: $("fCustomUser").value.trim() || null,
          password: $("fCustomPass").value || null,
        }),
      });
      payload.proxy_id = createdProxy.id;
      api(`/proxies/${createdProxy.id}/check?channel=${encodeURIComponent($("fProxyChannel").value)}`, { method: "POST" })
        .then(() => { refreshProxies(); refresh({ silent: true }); })
        .catch(() => {});
    }
    let savedProfile = null;
    const isEditing = Boolean(state.editingId);
    if (isEditing) {
      savedProfile = await api(`/profiles/${state.editingId}`, { method: "PATCH", body: JSON.stringify(payload) });
      state.profiles = state.profiles.map(profile => profile.id === savedProfile.id ? savedProfile : profile);
      toast("已保存");
    } else {
      savedProfile = await api("/profiles", { method: "POST", body: JSON.stringify(payload) });
      if (typeof form.onCreated !== "function") toast("创建成功");
    }
    if (!isEditing && typeof form.onCreated === "function" && savedProfile) {
      await form.onCreated(savedProfile);
    }
    if (isEditing && typeof form.onSaved === "function" && savedProfile) {
      await form.onSaved(savedProfile);
    }
    if (profileForm === form) closeModal("profileMask");
    await refreshProxies();
    await refresh();
    if (!isEditing) revealCreatedProfile(savedProfile?.id);
  } catch (err) {
    if (profileForm !== form) return;
    if (err.code === "PROFILE_NAME_EXISTS") return reportNameError("已有同名窗口，请换一个名称");
    if (err.code === "EXTERNAL_ID_CONFLICT") {
      const msg = err.message || "外部编号已被其他窗口占用，请换一个或先清空原窗口";
      reportExternalIdError(msg);
      return toast(msg, true);
    }
    toast(err.message, true);
  } finally {
    form.saving = false;
    if (profileForm === form) renderPresetAction();
  }
};

function openChromiumSettingsDraft(section = "profileFingerprint") {
  return openProfileModal(null, {engine: "chromium", section});
}
$("createMenuBtn").onclick = (e) => {
  openPop(e.currentTarget, `
    <button data-create="chromium-auto">${icon("bolt")}一键生成自洽指纹窗口</button>
    <button data-create="email-window"><span class="social-opt-ico" style="width:16px;height:16px;border-radius:4px;background:#EA4335;display:inline-flex;align-items:center;justify-content:center;flex:none">${brandIcon("gmail")}</span>创建独立邮箱窗口</button>
    <button data-create="single">${icon("plus")}创建空白自定义窗口</button>
    <button data-create="chromium">${icon("finger")}精细调节窗口指纹</button>
    <button data-create="batch">${icon("copy")}批量创建</button>
    <div class="sep"></div>
    <button data-create="table-import">${icon("import")}表格批量导入（Excel / CSV）</button>
    <button data-create="table-export">${icon("export")}导出表格（Excel / CSV）</button>
    <button data-create="import">${icon("import")}从 JSON 导入</button>
    <button data-create="export">${icon("export")}导出全部配置</button>
  `, { align: "right" });
};
pop.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-create]");
  if (!btn) return;
  closePop();
  const what = btn.dataset.create;
  if (what === "single") openProfileModal();
  if (what === "chromium-auto") openProfileModal(null, {engine: "chromium", section: "profileBasics", autoPreset: true});
  if (what === "email-window") {
    await openProfileModal(null, {engine: "chromium", section: "profileSocial", autoPreset: true});
    setSelectedSocialPlatforms(["gmail"], "gmail");
    if (!$("fName").value.trim()) {
      $("fName").value = "Gmail · 独立邮箱窗";
      updateEditorName();
    }
    $("fStartupPage").value = "custom";
    $("fStartupUrls").value = "https://mail.google.com/";
    renderStartupHint("f");
  }
  if (what === "chromium") openChromiumSettingsDraft();
  if (what === "batch") openBatchModal();
  if (what === "table-import") window.openTableImportModal?.();
  if (what === "table-export") window.openTableExportModal?.();
  if (what === "import") $("importFile").click();
  if (what === "export") exportProfiles();
});

