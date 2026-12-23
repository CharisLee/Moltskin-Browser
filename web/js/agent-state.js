/* Side Agent state: platform metadata, provider registry, mode UI, uploads & pinned windows. */
/* ---------------- DeepSeek 多窗口 AI 中控 Side Agent（记忆库 · 多窗监视器 · 五类交互卡片） ---------------- */
const AGENT_MODE_HINTS = {
  confirm_account: "审批模式：操作账号与最终发布前均需人工确认，可在卡片中直接改稿。",
  confirm_publish: "自动模式：开窗与写草稿自动执行，仅在最终发布前请你确认。",
  auto: "Solo模式：全程自主并发操控，实时画面同步回传，可随时中断。",
};
const AGENT_INPUT_MODE_HINTS = {
  auto: "智能操控：社媒与高风控页自动走生物特征拟人，常规页走极速直达",
  fast: "极速操控：AI 毫秒级直达点击与输入，无拟人延迟，速度最快",
  human: "生物特征：全程强制拟人贝塞尔轨迹与真人击键节奏，更稳更抗风控",
};
const AGENT_INPUT_MODE_ICONS = {
  auto: "#i-sliders",
  fast: "#i-bolt",
  human: "#i-finger",
};

const AGENT_PLATFORMS = {
  x: ["x", "#09090b"],
  twitter: ["x", "#09090b"],
  tiktok: ["tiktok", "#09090b"],
  instagram: ["instagram", "linear-gradient(135deg, #f58529, #dd2a7b 55%, #8134af)"],
  facebook: ["facebook", "#0866FF"],
  reddit: ["reddit", "#FF4500"],
  youtube: ["youtube", "#FF0000"],
  discord: ["discord", "#5865F2"],
  linkedin: ["linkedin", "#0A66C2"],
  telegram: ["telegram", "#26A5E4"],
  pinterest: ["pinterest", "#BD081C"],
  amazon: ["amazon", "#232F3E"],
  tiktok_shop: ["tiktok", "#0f172a"],
  shopify: ["shopify", "#5E8E3E"],
  shopee: ["shopee", "#EE4D2D"],
  temu: ["temu", "#FB7701"],
  ebay: ["ebay", "#0064D2"],
  etsy: ["etsy", "#F1641E"],
  walmart: ["walmart", "#0071CE"],
  chatgpt: ["chatgpt", "#10a37f"],
  claude: ["claude", "#d97757"],
  gemini: ["gemini", "linear-gradient(135deg, #3186FF, #7A5AF8 55%, #D96570)"],
  grok: ["grok", "#09090b"],
  perplexity: ["perplexity", "#20808d"],
  deepseek: ["deepseek", "#4d6bfe"],
  muse: ["muse", "#0064E0"],
  cue: ["cue", "#429DFA"],
  hark: ["hark", "#18181b"],
  doubao: ["doubao", "#3b82f6"],
  gmail: ["gmail", "#EA4335"],
  outlook: ["outlook", "#0078D4"],
  protonmail: ["protonmail", "#6D4AFF"],
  yahoo: ["yahoo", "#6001D2"],
  email: ["email", "#0284c7"],
};
const AGENT_PLATFORM_NAMES = {
  x: "X", twitter: "X", tiktok: "TikTok", instagram: "Instagram", facebook: "Facebook", reddit: "Reddit",
  youtube: "YouTube", discord: "Discord", linkedin: "LinkedIn", telegram: "Telegram", pinterest: "Pinterest",
  amazon: "Amazon", tiktok_shop: "TikTok Shop", shopify: "Shopify", shopee: "Shopee", temu: "Temu",
  ebay: "eBay", etsy: "Etsy", walmart: "Walmart",
  chatgpt: "ChatGPT", claude: "Claude", gemini: "Gemini", grok: "Grok", perplexity: "Perplexity", deepseek: "DeepSeek",
  muse: "Muse", cue: "Cue", hark: "Hark", doubao: "豆包",
  gmail: "Gmail", outlook: "Outlook", protonmail: "Proton", yahoo: "Yahoo", email: "企业邮箱",
};

function agentAvatar(p, small = false) {
  if (typeof window.bareBrandMarkHtml === "function") {
    return window.bareBrandMarkHtml(p, `mem-row-ico is-bare${small ? " sm" : ""}`, true);
  }
  return `<span class="agent-avatar neutral${small ? " sm" : ""}" aria-hidden="true">${icon("window")}</span>`;
}

function monitorPlatformIcon(p) {
  if (typeof window.bareBrandMarkHtml === "function") {
    return window.bareBrandMarkHtml(p, "mem-row-ico is-bare", false);
  }
  return "";
}

function agentProfileMain(p) {
  const plat = parseProfilePlatforms(p).map((k) => AGENT_PLATFORM_NAMES[k]).filter(Boolean).join(" / ");
  const subParts = [];
  if (p?.account_username) subParts.push(`<span class="mono">${esc(p.account_username)}</span>`);
  if (plat) subParts.push(`<span>${esc(plat)}</span>`);
  if (p?.proxy) subParts.push(`<span>${esc(p.proxy)}</span>`);
  const sub = subParts.join('<i class="agent-prof-dot"></i>');
  return `<div class="agent-prof-main">
    <div class="agent-prof-line">
      <span class="agent-prof-seq">#${esc(p?.seq ?? "?")}</span>
      <strong>${esc(p?.name || p?.id || "未知窗口")}</strong>
      ${p?.has_memory || p?.persona_brief ? `<span class="agent-mem-chip" title="${esc(p?.persona_brief || "已保存窗口记忆")}">已设记忆</span>` : ""}
    </div>
    ${sub ? `<div class="agent-prof-sub">${sub}</div>` : ""}
  </div>`;
}

function agentProfileState(p) {
  const on = p?.status === "running";
  return `<span class="agent-prof-state${on ? " on" : ""}">${on ? "运行中" : "未打开"}</span>`;
}

function agentStepIcon(stateName) {
  if (stateName === "ok") return icon("check");
  if (stateName === "err") return icon("x");
  return "";
}

function agentResolvedHtml(ok, text) {
  return `<span class="agent-resolved ${ok ? "ok" : "no"}">${icon(ok ? "check" : "x")}${esc(text)}</span>`;
}

const FALLBACK_AGENT_PROVIDERS = [
  { id: "deepseek", name: "DeepSeek", default_base_url: "https://api.deepseek.com", base_url: "https://api.deepseek.com", key_placeholder: "sk-…", has_api_key: false, masked_key: "", selected_model: "deepseek-chat", models: [{ id: "deepseek-chat", label: "DeepSeek V4.1 Flash" }, { id: "deepseek-reasoner", label: "DeepSeek R1" }] },
  { id: "openai", name: "OpenAI", default_base_url: "https://api.openai.com/v1", base_url: "https://api.openai.com/v1", key_placeholder: "sk-proj-…", has_api_key: false, masked_key: "", selected_model: "gpt-4.1", models: [{ id: "gpt-4.1", label: "GPT-4.1" }, { id: "gpt-4.1-mini", label: "GPT-4.1 Mini" }, { id: "gpt-4o", label: "GPT-4o" }, { id: "o4-mini", label: "o4-mini" }] },
  { id: "anthropic", name: "Anthropic Claude", default_base_url: "https://api.anthropic.com/v1", base_url: "https://api.anthropic.com/v1", key_placeholder: "sk-ant-…", has_api_key: false, masked_key: "", selected_model: "claude-sonnet-4-20250514", models: [{ id: "claude-sonnet-4-20250514", label: "Claude Sonnet 4" }, { id: "claude-3-7-sonnet-latest", label: "Claude 3.7 Sonnet" }, { id: "claude-3-5-haiku-latest", label: "Claude 3.5 Haiku" }] },
  { id: "gemini", name: "Google Gemini", default_base_url: "https://generativelanguage.googleapis.com/v1beta/openai", base_url: "https://generativelanguage.googleapis.com/v1beta/openai", key_placeholder: "AIzaSy…", has_api_key: false, masked_key: "", selected_model: "gemini-2.5-flash", models: [{ id: "gemini-2.5-flash", label: "Gemini 2.5 Flash" }, { id: "gemini-2.5-pro", label: "Gemini 2.5 Pro" }] },
  { id: "qwen", name: "通义千问 (百炼)", default_base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", key_placeholder: "sk-…", has_api_key: false, masked_key: "", selected_model: "qwen-plus", models: [{ id: "qwen-plus", label: "Qwen-Plus" }, { id: "qwen-max", label: "Qwen-Max" }, { id: "qwen-vl-max", label: "Qwen-VL-Max (视觉)" }, { id: "qwen3-235b-a22b", label: "Qwen3-235B" }] },
  { id: "volcengine", name: "火山方舟 (豆包)", default_base_url: "https://ark.cn-beijing.volces.com/api/v3", base_url: "https://ark.cn-beijing.volces.com/api/v3", key_placeholder: "API Key…", has_api_key: false, masked_key: "", selected_model: "doubao-seed-1-6-250615", models: [{ id: "doubao-seed-1-6-250615", label: "Doubao Seed 1.6" }, { id: "doubao-1-5-pro-32k-250115", label: "Doubao 1.5 Pro" }] },
  { id: "moonshot", name: "Moonshot (Kimi)", default_base_url: "https://api.moonshot.cn/v1", base_url: "https://api.moonshot.cn/v1", key_placeholder: "sk-…", has_api_key: false, masked_key: "", selected_model: "kimi-k2-0711-preview", models: [{ id: "kimi-k2-0711-preview", label: "Kimi K2" }, { id: "kimi-latest", label: "Kimi Latest (视觉)" }, { id: "moonshot-v1-128k", label: "Moonshot v1 128K" }] },
  { id: "openrouter", name: "OpenRouter", default_base_url: "https://openrouter.ai/api/v1", base_url: "https://openrouter.ai/api/v1", key_placeholder: "sk-or-v1-…", has_api_key: false, masked_key: "", selected_model: "anthropic/claude-sonnet-4", models: [{ id: "anthropic/claude-sonnet-4", label: "Claude Sonnet 4 · OR" }, { id: "openai/gpt-4.1", label: "GPT-4.1 · OR" }, { id: "google/gemini-2.5-pro", label: "Gemini 2.5 Pro · OR" }, { id: "deepseek/deepseek-chat-v3-0324", label: "DeepSeek V3 · OR" }] },
  { id: "custom", name: "自定义兼容接口", default_base_url: "https://api.openai.com/v1", base_url: "https://api.openai.com/v1", key_placeholder: "sk-…（本地 Ollama 可填 local）", has_api_key: false, masked_key: "", selected_model: "gpt-4o-mini", models: [{ id: "gpt-4o-mini", label: "gpt-4o-mini (示例)" }] },
];

const agentState = {
  open: false,
  wide: false,
  _wideInit: false,
  monitorHiddenByUser: false,
  sessionId: "",
  title: "新对话",
  mode: "confirm_account",
  inputMode: "auto",
  provider: "deepseek",
  providerName: "DeepSeek",
  baseUrl: "https://api.deepseek.com",
  model: "deepseek-chat",
  modelLabel: "DeepSeek V4.1 Flash",
  supportsVision: "no",
  hasApiKey: false,
  maskedKey: "",
  providers: FALLBACK_AGENT_PROVIDERS.map((p) => ({ ...p, models: p.models.map((m) => ({ ...m })) })),
  streaming: false,
  abortCtrl: null,
  pinnedIds: [],
  attachedEndpoints: [],
  attachedMedia: [],
  windowFrames: new Map(), // profile_id -> { profile, preview_image }
  activeMonitorPid: "",
  monitorGrid: false,
  userChoseSingle: false,
  activeAiCalls: new Map(), // call_id -> string[] (profile_ids)
  turnAiPids: new Set(),    // profile_ids touched during the current streaming AI turn
  automationActivePids: new Set(), // profile_ids with live backend CDP/agent automation
  activeAiLabels: new Map(), // profile_id -> concise action label string
  aiHoldUntil: new Map(),   // profile_id -> timestamp ms
  aiHoldTimers: new Map(),  // profile_id -> timeout id
  awaitingConfirmPids: new Set(),
};

function getAgentProviders() {
  return Array.isArray(agentState.providers) && agentState.providers.length
    ? agentState.providers
    : FALLBACK_AGENT_PROVIDERS;
}

function findAgentProvider(providerId) {
  const list = getAgentProviders();
  return list.find((p) => p.id === providerId) || list[0];
}

function isCustomAgentProvider(prov) {
  if (!prov) return false;
  const pid = typeof prov === "string" ? prov : String(prov.id || "");
  if (typeof prov === "object" && prov.is_custom) return true;
  return pid === "custom" || pid.startsWith("custom_");
}

function renderComposerModelSelect() {
  const sel = $("agentModelSelect");
  if (!sel) return;
  const list = getAgentProviders();
  const visibleProviders = list.filter((p) => p.has_api_key || p.id === agentState.provider);
  const groupsHtml = visibleProviders.map((p) => {
    const models = Array.isArray(p.models) ? [...p.models] : [];
    if (p.id === agentState.provider && agentState.model && !models.some((m) => m.id === agentState.model)) {
      models.unshift({ id: agentState.model, label: agentState.modelLabel || agentState.model });
    }
    const opts = models.map((m) => `<option value="${esc(p.id + "::" + m.id)}">${esc(m.label || m.id)}</option>`).join("");
    return `<optgroup label="${esc(p.name)}">${opts}</optgroup>`;
  }).join("");
  const moreHtml = `<optgroup label="更多模型接口"><option value="__configure_new__">+ 配置其他模型 API…</option></optgroup>`;
  sel.innerHTML = groupsHtml + moreHtml;
  const targetVal = `${agentState.provider}::${agentState.model}`;
  if ([...sel.options].some((o) => o.value === targetVal)) {
    sel.value = targetVal;
  }
  sel.title = sel.options[sel.selectedIndex]?.text || "";
}

function syncProviderFormScope(scope, providerId, preferredModel = "") {
  const isSettings = scope === "settings";
  const provSel = $(isSettings ? "sAgentProvider" : "agentQuickProvider");
  const modSel = $(isSettings ? "sDeepseekModel" : "agentQuickModel");
  const customWrap = $(isSettings ? "sAgentCustomModelWrap" : "agentQuickCustomModelWrap");
  const customInput = $(isSettings ? "sAgentCustomModel" : "agentQuickCustomModel");
  const baseInput = $(isSettings ? "sAgentBaseUrl" : "agentQuickBaseUrl");
  const keyInput = $(isSettings ? "sDeepseekKey" : "agentQuickKey");
  if (!provSel || !modSel) return;

  const list = getAgentProviders();
  const prov = findAgentProvider(providerId || agentState.provider);
  provSel.innerHTML = list.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}${p.has_api_key ? " · 已配" : ""}</option>`).join("");
  provSel.value = prov.id;

  const presetModels = Array.isArray(prov.models) ? prov.models : [];
  const activeMod = preferredModel || (prov.id === agentState.provider ? agentState.model : prov.selected_model) || (presetModels[0]?.id || "");
  modSel.innerHTML = presetModels.map((m) => `<option value="${esc(m.id)}">${esc(m.label || m.id)}</option>`).join("")
    + `<option value="__custom__">自定义模型 ID…</option>`;

  const isCustomProv = isCustomAgentProvider(prov);
  const inPreset = presetModels.some((m) => m.id === activeMod);
  const hasFetched = Number(prov.fetched_count || 0) > 0;
  const useCustom = (isCustomProv && !hasFetched) || (Boolean(activeMod) && !inPreset);
  modSel.value = useCustom && !inPreset ? "__custom__" : (inPreset ? activeMod : (presetModels[0]?.id || "__custom__"));
  if (customWrap && customInput) {
    const showCustom = (isCustomProv && !hasFetched) || modSel.value === "__custom__";
    customWrap.hidden = !showCustom;
    if (showCustom && activeMod && (!inPreset || isCustomProv)) {
      customInput.value = activeMod;
    } else if (!showCustom) {
      customInput.value = "";
    }
  }
  if (isSettings) {
    const nameWrap = $("sAgentCustomNameWrap");
    const nameInput = $("sAgentCustomName");
    const protoWrap = $("sAgentCustomProtoWrap");
    const protoSel = $("sAgentCustomProtocol");
    const delBtn = $("sDeleteCustomProviderBtn");
    if (nameWrap) nameWrap.hidden = !isCustomProv;
    if (nameInput && isCustomProv) nameInput.value = prov.name || "";
    if (protoWrap) protoWrap.hidden = !isCustomProv;
    if (protoSel && isCustomProv) protoSel.value = prov.protocol === "anthropic" ? "anthropic" : "openai";
    if (delBtn) {
      delBtn.hidden = !prov.deletable;
      delBtn.dataset.armed = "0";
      delBtn.textContent = "删除此接口";
    }
  }
  if (baseInput) {
    baseInput.placeholder = prov.default_base_url || "https://api.openai.com/v1";
    baseInput.value = prov.base_url || prov.default_base_url || "";
  }
  if (keyInput) {
    keyInput.value = "";
    keyInput.placeholder = prov.has_api_key
      ? `已存 ${prov.masked_key}（留空保持不变）`
      : (prov.key_placeholder || "sk-…");
  }
  if (!isSettings && $("agentKeySavedTag")) {
    $("agentKeySavedTag").textContent = prov.has_api_key ? `已连接 · ${prov.masked_key}` : "未配置";
    $("agentKeySavedTag").className = "agent-pill " + (prov.has_api_key ? "ok" : "warn");
  }
  if (isSettings && $("sAgentKeyBadge")) {
    $("sAgentKeyBadge").textContent = prov.has_api_key
      ? `${prov.name} · ${prov.masked_key}`
      : `${prov.name} · 未配置`;
    $("sAgentKeyBadge").className = "agent-pill " + (prov.has_api_key ? "ok" : "warn");
  }
}

function applyAgentConfigPayload(cfg) {
  if (!cfg || typeof cfg !== "object") return;
  if (Array.isArray(cfg.providers) && cfg.providers.length) {
    agentState.providers = cfg.providers;
  }
  agentState.provider = cfg.provider || "deepseek";
  agentState.providerName = cfg.provider_name || findAgentProvider(agentState.provider).name;
  agentState.baseUrl = cfg.base_url || findAgentProvider(agentState.provider).base_url || "";
  agentState.hasApiKey = Boolean(cfg.has_api_key);
  agentState.maskedKey = cfg.masked_key || "";
  agentState.model = cfg.model || "deepseek-chat";
  agentState.modelLabel = cfg.model_label || agentState.model;
  agentState.supportsVision = cfg.supports_vision || "unknown";
  agentState.mode = cfg.mode || "confirm_account";
  agentState.inputMode = cfg.input_mode || "auto";
  syncProviderFormScope("quick", agentState.provider, agentState.model);
  syncProviderFormScope("settings", agentState.provider, agentState.model);
  syncAgentModeUI();
}

const _WELCOME_LINES = [
  { match: (h) => h >= 5 && h < 9, text: "晨光初起，窗已推开" },
  { match: (h) => h >= 9 && h < 12, text: "早安，窗外已是万里" },
  { match: (h) => h >= 12 && h < 14, text: "此刻，从哪一扇窗开始" },
  { match: (h) => h >= 14 && h < 18, text: "午后好，风正顺，宜远行" },
  { match: (h) => h >= 18 && h < 22, text: "暮色四合，彼岸正值白昼" },
  { match: (h) => h >= 22 || h < 5, text: "夜深了，余下的交给我" },
  { match: () => false, text: "隐于无形，千窗同往" },
  { match: () => false, text: "尺幅之内，山海同频" },
];
let _welcomeLineOffset = 0;



function renderAgentWelcomeState(advance = false) {
  const wrap = $("agentWelcome");
  const titleEl = $("agentWelcomeTitle");
  if (!wrap || !titleEl) return;

  const hour = new Date().getHours();
  const lines = _WELCOME_LINES;
  let baseIdx = lines.findIndex((item) => item.match(hour));
  if (baseIdx < 0) baseIdx = 1;
  if (advance) _welcomeLineOffset = (_welcomeLineOffset + 1) % lines.length;
  const chosen = lines[(baseIdx + _welcomeLineOffset) % lines.length].text;

  if (advance) {
    wrap.classList.add("fading");
    setTimeout(() => {
      titleEl.textContent = chosen;
      wrap.classList.remove("fading");
    }, 150);
  } else {
    titleEl.textContent = chosen;
  }
}

function syncAgentModeUI() {
  if ($("agentModeSelect")) {
    $("agentModeSelect").value = agentState.mode;
  }
  if ($("agentModeWrap")) {
    $("agentModeWrap").title = AGENT_MODE_HINTS[agentState.mode] || "安全执行模式";
  }
  const inMode = ["auto", "fast", "human"].includes(agentState.inputMode) ? agentState.inputMode : "auto";
  if ($("agentInputModeSelect")) {
    $("agentInputModeSelect").value = inMode;
  }
  if ($("agentInputModeWrap")) {
    $("agentInputModeWrap").dataset.inputMode = inMode;
    $("agentInputModeWrap").title = AGENT_INPUT_MODE_HINTS[inMode] || "操控模式";
  }
  if ($("agentInputModeIcon")) {
    $("agentInputModeIcon").setAttribute("href", AGENT_INPUT_MODE_ICONS[inMode] || "#i-sliders");
  }
  if ($("agentModeHint")) $("agentModeHint").textContent = AGENT_MODE_HINTS[agentState.mode] || "";
  if ($("sAgentDefaultMode")) {
    $("sAgentDefaultMode").value = agentState.mode;
    document.querySelectorAll("#sAgentModeCards .ai-mode-card").forEach((c) => {
      const on = c.getAttribute("data-ai-mode") === agentState.mode;
      c.classList.toggle("active", on);
      c.setAttribute("aria-checked", on ? "true" : "false");
    });
  }
  renderComposerModelSelect();
  if ($("agentTitleText")) {
    const hasTurns = Boolean($("agentTimeline")?.children.length);
    const realTitle = agentState.title && agentState.title !== "新对话" ? agentState.title : "";
    $("agentTitleText").textContent = realTitle;
    $("agentTitleText").hidden = !(hasTurns && realTitle);
  }
  const activeProv = findAgentProvider(agentState.provider);
  const matchedLabel = (activeProv.models || []).find((m) => m.id === agentState.model)?.label;
  agentState.modelLabel = matchedLabel || agentState.modelLabel || agentState.model || "DeepSeek V4.1 Flash";
  if ($("agentQuickProvider")?.value === agentState.provider && $("agentKeySavedTag")) {
    $("agentKeySavedTag").textContent = agentState.hasApiKey ? `已连接 · ${agentState.maskedKey}` : "未配置";
    $("agentKeySavedTag").className = "agent-pill " + (agentState.hasApiKey ? "ok" : "warn");
  }
  if ($("sAgentProvider")?.value === agentState.provider && $("sAgentKeyBadge")) {
    $("sAgentKeyBadge").textContent = agentState.hasApiKey
      ? `${agentState.providerName} · ${agentState.maskedKey}`
      : `${agentState.providerName} · 未配置`;
    $("sAgentKeyBadge").className = "agent-pill " + (agentState.hasApiKey ? "ok" : "warn");
  }
  renderAgentWelcomeState(false);
}

function agentMediaPreviewUrl(u) {
  if (!u) return "";
  const s = String(u);
  if (s.startsWith("/api/v1/social-ops/media/") || s.startsWith("/api/v1/social-ops/evidence/")) {
    return `${s}${s.includes("?") ? "&" : "?"}token=${encodeURIComponent(TOKEN)}`;
  }
  return "";
}

function renderAgentUserMediaHtml(mediaList) {
  const items = Array.isArray(mediaList) ? mediaList : [];
  if (!items.length) return { thumbsHtml: "", videoPinsHtml: "" };
  const imgThumbs = [];
  const videoPins = [];
  for (const m of items) {
    if (!m || typeof m !== "object") continue;
    const fname = m.filename || "media";
    if (m.kind === "image" && m.url) {
      const src = agentMediaPreviewUrl(m.url);
      if (src) {
        imgThumbs.push(
          `<a class="agent-user-img-thumb" href="${esc(src)}" target="_blank" rel="noopener noreferrer" title="${esc(fname)}"><img src="${esc(src)}" alt="${esc(fname)}" loading="lazy"></a>`
        );
        continue;
      }
    }
    videoPins.push(`<span class="agent-user-pin is-media">${m.kind === "video" ? "🎬" : "🖼"} ${esc(fname)}</span>`);
  }
  return {
    thumbsHtml: imgThumbs.length ? `<div class="agent-user-media">${imgThumbs.join("")}</div>` : "",
    videoPinsHtml: videoPins.join(""),
  };
}

function renderAgentNoticeEl(ev) {
  const box = document.createElement("div");
  box.className = "agent-bot-notice" + (ev?.level === "warn" ? " is-warn" : "");
  const txt = document.createElement("span");
  txt.textContent = ev?.message || "";
  box.appendChild(txt);
  if (ev?.code === "VISION_UNSUPPORTED") {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn small";
    btn.textContent = "切换视觉模型";
    btn.onclick = () => {
      go("settings");
      window.openSettingsSection?.("ai");
      setTimeout(() => {
        const provEl = $("sAgentProvider");
        if (provEl) {
          provEl.scrollIntoView({ block: "center", behavior: "smooth" });
          provEl.focus();
        }
      }, 100);
    };
    box.appendChild(btn);
  }
  return box;
}

async function uploadAgentMediaFiles(fileList) {
  const files = [...(fileList || [])];
  if (!files.length) return;
  let okCnt = 0;
  let imgCnt = 0;
  for (const file of files) {
    try {
      const safeName = file.name && file.name.includes(".")
        ? file.name
        : `pasted-${Date.now()}.${(file.type || "image/png").split("/")[1]?.replace("jpeg", "jpg") || "png"}`;
      const res = await fetch(`/api/v1/social-ops/media?filename=${encodeURIComponent(safeName)}`, {
        method: "POST",
        headers: {
          Authorization: "Bearer " + TOKEN,
          "Content-Type": file.type || "application/octet-stream",
        },
        body: file,
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body?.error?.message || "素材上传失败");
      const asset = body.data;
      if (asset?.url && !agentState.attachedMedia.some((m) => m.url === asset.url)) {
        const kind = asset.kind || (file.type?.startsWith("video/") ? "video" : "image");
        agentState.attachedMedia.push({
          id: asset.id || "",
          url: asset.url,
          filename: asset.filename || safeName,
          kind,
        });
        okCnt += 1;
        if (kind === "image") imgCnt += 1;
      }
    } catch (err) {
      toast(err.message || "素材上传失败", true);
    }
  }
  if (okCnt) {
    renderPinnedWindowChips();
    if (imgCnt > 0 && agentState.supportsVision === "no") {
      toast(`已添加 ${okCnt} 个附件（当前模型不支持直接看图，可切换视觉模型或仅作发帖素材）`);
    } else if (imgCnt > 0) {
      toast(`已添加 ${okCnt} 个附件，可直接让 AI 看图分析或排入发帖`);
    } else {
      toast(`已添加 ${okCnt} 个素材到 AI 对话，可直接交代排入定时发帖日历`);
    }
    $("agentInput")?.focus();
  }
}

function renderPinnedWindowChips() {
  const box = $("agentPinnedChips");
  const addBtn = $("agentPinAddBtn");
  if (!box) return;
  const totalCount = agentState.pinnedIds.length + agentState.attachedEndpoints.length + agentState.attachedMedia.length;
  if (addBtn) addBtn.classList.toggle("compact", totalCount > 0);
  const winChips = agentState.pinnedIds.map((pid) => {
    const p = state.profiles.find((x) => x.id === pid);
    const seq = p ? `#${profileSeq(pid)}` : "";
    const name = p ? p.name : pid;
    const full = seq ? `${seq} ${name}` : name;
    return `<span class="agent-pin-chip" title="${esc(full)}">${agentAvatar(p || { name: pid }, true)}${seq ? `<em class="pin-seq">${esc(seq)}</em>` : ""}<span class="pin-name">${esc(name)}</span><button type="button" data-unpin="${esc(pid)}" aria-label="移除绑定"><svg class="i" aria-hidden="true"><use href="#i-x"/></svg></button></span>`;
  }).join("");
  const epChips = agentState.attachedEndpoints.map((ep) => {
    const key = ep.endpoint || `${ep.platform}/${ep.action}`;
    return `<span class="agent-pin-chip is-endpoint" title="${esc(ep.title)} (${esc(key)})"><span class="pin-ep-ico" aria-hidden="true">⚡</span><span class="pin-name">${esc(ep.title || key)}</span><button type="button" data-unpin-ep="${esc(key)}" aria-label="移除接口"><svg class="i" aria-hidden="true"><use href="#i-x"/></svg></button></span>`;
  }).join("");
  const mediaChips = agentState.attachedMedia.map((m) => {
    const thumb = m.kind === "image" ? agentMediaPreviewUrl(m.url) : "";
    const lead = thumb
      ? `<img class="agent-chip-thumb" src="${esc(thumb)}" alt="">`
      : `<span class="pin-ep-ico" aria-hidden="true">${m.kind === "video" ? "🎬" : "🖼"}</span>`;
    return `<span class="agent-pin-chip is-media" title="${esc(m.filename)}">${lead}<span class="pin-name">${esc(m.filename)}</span><button type="button" data-unpin-media="${esc(m.url)}" aria-label="移除素材"><svg class="i" aria-hidden="true"><use href="#i-x"/></svg></button></span>`;
  }).join("");
  box.innerHTML = winChips + epChips + mediaChips;
  box.querySelectorAll("[data-unpin]").forEach((btn) => {
    btn.onclick = () => {
      agentState.pinnedIds = agentState.pinnedIds.filter((x) => x !== btn.dataset.unpin);
      renderPinnedWindowChips();
    };
  });
  box.querySelectorAll("[data-unpin-ep]").forEach((btn) => {
    btn.onclick = () => {
      const k = btn.dataset.unpinEp;
      agentState.attachedEndpoints = agentState.attachedEndpoints.filter((x) => (x.endpoint || `${x.platform}/${x.action}`) !== k);
      renderPinnedWindowChips();
    };
  });
  box.querySelectorAll("[data-unpin-media]").forEach((btn) => {
    btn.onclick = () => {
      const u = btn.dataset.unpinMedia;
      agentState.attachedMedia = agentState.attachedMedia.filter((x) => x.url !== u);
      renderPinnedWindowChips();
    };
  });
  if (typeof syncAgentComposerInputState === "function") syncAgentComposerInputState();
}

function openPinWindowPopover(anchor) {
  if (!state.profiles.length) return toast("当前还没有创建浏览器窗口", true);
  const ordered = state.profiles.toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
  const itemsHtml = `<div class="pop-title">引用窗口至当前对话</div><div class="scroll-list">` +
    ordered.map((p) => {
      const checked = agentState.pinnedIds.includes(p.id) ? "checked" : "";
      const st = p.status === "running" ? `<small style="margin-left:auto;font-size:10.5px;color:#15803d;font-weight:550">运行中</small>` : "";
      return `<label class="opt" style="gap:7px"><input type="checkbox" data-pin-opt="${esc(p.id)}" ${checked}>${agentAvatar(p, true)}<span style="color:#64748b;font-size:11.5px;font-variant-numeric:tabular-nums">#${profileSeq(p.id)}</span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(p.name)}</span>${st}</label>`;
    }).join("") + `</div>`;
  openPop(anchor, itemsHtml);
  pop.querySelectorAll("[data-pin-opt]").forEach((cb) => {
    cb.onchange = () => {
      const pid = cb.dataset.pinOpt;
      if (cb.checked && !agentState.pinnedIds.includes(pid)) agentState.pinnedIds.push(pid);
      else if (!cb.checked) agentState.pinnedIds = agentState.pinnedIds.filter((x) => x !== pid);
      renderPinnedWindowChips();
    };
  });
}

$("agentPinAddBtn").onclick = (e) => openPinWindowPopover(e.currentTarget);

