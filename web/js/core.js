const TOKEN = document.querySelector('meta[name="moltskin-token"]')?.content || "";
const PAGE_VERSION = (
  document.querySelector('meta[name="moltskin-version"]')?.content ||
  document.getElementById("brandVer")?.textContent ||
  ""
).trim().replace(/^v/i, "");
window.__MOLTSKIN_API_TOKEN__ = TOKEN;
const $ = (id) => document.getElementById(id);

let _pendingVersionReload = null;
function syncServerVersion(rawVer) {
  const serverVer = String(rawVer || "").trim().replace(/^v/i, "");
  if (!serverVer) return;
  const label = "v" + serverVer;
  const brandEl = $("brandVer");
  if (brandEl && brandEl.textContent !== label) brandEl.textContent = label;
  const updEl = $("updCurVer");
  if (updEl && updEl.textContent !== label) updEl.textContent = label;
  if (!PAGE_VERSION || serverVer === PAGE_VERSION) return;
  try {
    if (sessionStorage.getItem("moltskin.reloadedForVer") === serverVer) return;
  } catch (_) { /* ignore */ }
  const tryReload = () => {
    if (document.querySelector("dialog[open]")) return false;
    try { sessionStorage.setItem("moltskin.reloadedForVer", serverVer); } catch (_) { /* ignore */ }
    window.location.reload();
    return true;
  };
  if (!tryReload() && !_pendingVersionReload) {
    _pendingVersionReload = setInterval(() => {
      if (tryReload()) {
        clearInterval(_pendingVersionReload);
        _pendingVersionReload = null;
      }
    }, 1500);
  }
}

$("skipContent").onclick = (event) => {
  event.preventDefault();
  $("mainContent").focus();
};

const COLUMNS = [
  { key: "sequence", label: "序号" },
  { key: "daily_task", label: "今日任务", visible: 0 },
  { key: "group", label: "所属模块" },
  { key: "last_opened", label: "最近打开时间" },
  { key: "task_checked_at", label: "完成时间", visible: 0 },
  { key: "proxy", label: "代理 IP" },
  { key: "remark", label: "备注", visible: 0 },
  { key: "created", label: "创建时间", visible: 0 },
  { key: "config", label: "配置", visible: 0 },
  { key: "browser_version", label: "上次启动版本", visible: 0 },
];

const COLUMNS_STORAGE_KEY = "moltskin.columns.v3";
function loadColumns() {
  const defaults = Object.fromEntries(COLUMNS.map(({ key, visible = 1 }) => [key, visible]));
  try {
    const v3 = JSON.parse(localStorage.getItem(COLUMNS_STORAGE_KEY) || "null");
    if (v3 && typeof v3 === "object") return { ...defaults, ...v3 };
    const v2 = JSON.parse(localStorage.getItem("moltskin.columns.v2") || "null");
    if (v2 && typeof v2 === "object") return { ...defaults, ...v2, last_opened: 1 };
    return defaults;
  } catch {
    return defaults;
  }
}

const SORT_STORAGE_KEY = "moltskin.sort.v1";
const VALID_SORT_KEYS = new Set(["sequence", "name", "created_at", "last_opened", "task_checked_at", "open_count"]);
function loadSortPref() {
  try {
    const saved = JSON.parse(localStorage.getItem(SORT_STORAGE_KEY) || "null");
    if (saved && VALID_SORT_KEYS.has(saved.sort) && (saved.order === "asc" || saved.order === "desc")) {
      return { sort: saved.sort, order: saved.order };
    }
  } catch { /* ignore */ }
  return { sort: "created_at", order: "desc" };
}
function saveSortPref() {
  try {
    localStorage.setItem(SORT_STORAGE_KEY, JSON.stringify({ sort: state.sort, order: state.order }));
  } catch { /* ignore */ }
}

const COL_WIDTH_STORAGE_KEY = "moltskin.colWidths.v1";
const COL_WIDTH_SPEC = {
  name: { def: 256, min: 180, max: 720 },
  sequence: { def: 54, min: 46, max: 120 },
  daily_task: { def: 68, min: 56, max: 110 },
  group: { def: 128, min: 88, max: 320 },
  last_opened: { def: 160, min: 110, max: 260 },
  task_checked_at: { def: 122, min: 92, max: 200 },
  proxy: { def: 230, min: 140, max: 420 },
  remark: { def: 156, min: 80, max: 480 },
  created_at: { def: 118, min: 92, max: 220 },
  config: { def: 196, min: 120, max: 460 },
  browser_version: { def: 130, min: 92, max: 240 },
  actions: { def: 114, min: 110, max: 280 },
};
function loadColWidths() {
  const out = {};
  try {
    const saved = JSON.parse(localStorage.getItem(COL_WIDTH_STORAGE_KEY) || "null");
    if (saved && typeof saved === "object") {
      for (const [k, spec] of Object.entries(COL_WIDTH_SPEC)) {
        const v = Number(saved[k]);
        if (Number.isFinite(v) && v >= spec.min && v <= spec.max) out[k] = Math.round(v);
      }
    }
  } catch { /* ignore */ }
  return out;
}
function saveColWidths() {
  try {
    if (Object.keys(state.colWidths || {}).length) {
      localStorage.setItem(COL_WIDTH_STORAGE_KEY, JSON.stringify(state.colWidths));
    } else {
      localStorage.removeItem(COL_WIDTH_STORAGE_KEY);
    }
  } catch { /* ignore */ }
}
function colWidthPx(key) {
  const spec = COL_WIDTH_SPEC[key];
  if (!spec) return 120;
  const custom = Number(state.colWidths?.[key]);
  if (Number.isFinite(custom)) return Math.max(spec.min, Math.min(spec.max, Math.round(custom)));
  return spec.def;
}

const phoneLayout = matchMedia("(max-width: 650px)");
function viewPreferenceKey() {
  return phoneLayout.matches ? "moltskin.mobileView" : "moltskin.view";
}
function preferredView() {
  const saved = localStorage.getItem(viewPreferenceKey());
  return saved === "grid" || saved === "table" ? saved : (phoneLayout.matches ? "grid" : "table");
}

/* Open-Core installed extensions manifest (parsed from CSP-safe meta tag) */
window.MOLTSKIN_EXTENSIONS = (() => {
  try {
    const raw = document.querySelector('meta[name="moltskin-extensions"]')?.content || "[]";
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch (_) {
    return [];
  }
})();

/* Pluggable page lifecycle registry for optional workspace extensions */
const _pageHooks = new Map();
window.registerPageHooks = function registerPageHooks(pageId, hooks) {
  if (!pageId || !hooks) return;
  _pageHooks.set(pageId, hooks);
};
window.notifyPageRefresh = function notifyPageRefresh(pageId) {
  const hook = _pageHooks.get(pageId);
  if (hook && typeof hook.onRefresh === "function") hook.onRefresh();
};

/* 所属模块：窗口属于哪个业务模块（可选，支持多选）；由已启用的工作台插件动态注册 */
const MODULES = [];
for (const ext of window.MOLTSKIN_EXTENSIONS) {
  for (const mod of ext.profile_modules || []) {
    if (mod?.key && !MODULES.some((m) => m.key === mod.key)) {
      MODULES.push({ key: mod.key, label: mod.label || mod.key, hint: mod.hint || "" });
    }
  }
}
function profileModulesOf(p) {
  if (!p) return [];
  const raw = Array.isArray(p.modules) ? p.modules : String(p.module || "").split(",");
  const set = new Set(raw.map((x) => String(x || "").trim().toLowerCase()).filter(Boolean));
  return MODULES.map((m) => m.key).filter((k) => set.has(k));
}
function hiddenProfileModulesOf(p) {
  if (!p) return [];
  const raw = Array.isArray(p.modules) ? p.modules : String(p.module || "").split(",");
  const known = new Set(MODULES.map((m) => m.key));
  const seen = new Set();
  const hidden = [];
  for (const item of raw) {
    const key = String(item || "").trim().toLowerCase();
    if (key && !known.has(key) && !seen.has(key)) {
      seen.add(key);
      hidden.push(key);
    }
  }
  return hidden;
}
function moduleLabelsText(input) {
  const keys = Array.isArray(input)
    ? input
    : typeof input === "object" && input !== null
      ? profileModulesOf(input)
      : String(input || "").split(",").map((x) => x.trim()).filter(Boolean);
  const labels = keys.map((k) => MODULES.find((m) => m.key === k)?.label).filter(Boolean);
  return labels.length ? labels.join("、") : "未选择";
}
const moduleLabel = (key) => MODULES.find((m) => m.key === key)?.label || moduleLabelsText(key);
/** 新建窗口时默认选中当前所在工作台对应的模块（基础环境不预选，必须手动选）。 */
function defaultNewWindowModule() {
  const ws = localStorage.getItem("moltskin.ws_mode") || "base";
  return MODULES.some((m) => m.key === ws) ? ws : "";
}

const PAGE_SIZE_STORAGE_KEY = "moltskin.pageSize.v1";
const VALID_PAGE_SIZES = new Set([10, 20, 50, 100]);
function loadPageSizePref() {
  try {
    const n = Number(localStorage.getItem(PAGE_SIZE_STORAGE_KEY));
    if (VALID_PAGE_SIZES.has(n)) return n;
  } catch { /* ignore */ }
  return 10;
}
function savePageSizePref(size) {
  try {
    if (VALID_PAGE_SIZES.has(Number(size))) {
      localStorage.setItem(PAGE_SIZE_STORAGE_KEY, String(Number(size)));
    }
  } catch { /* ignore */ }
}

const _initSortPref = loadSortPref();
const state = {
  page: "windows",
  profiles: [], proxies: [], groups: [], stats: null, tags: [], engine: null,
  extensions: [], schedules: [],
  tab: "all", q: "", field: "all", op: "contains", groupId: "", moduleKey: "", tag: "",
  taskStatus: "all", taskDate: "all",
  sort: _initSortPref.sort, order: _initSortPref.order,
  pageNo: 1, pageSize: loadPageSizePref(),
  view: preferredView(),
  columns: loadColumns(),
  colWidths: loadColWidths(),
  selected: new Set(), busy: new Set(),
  logs: { page: 1, pageSize: 20, action: "", total: 0 },
  loading: true, sig: "",
  editingId: null,
};

const STATUS = {
  ready: ["已关闭", "s-ready"],
  running: ["运行中", "s-running"],
  crashed: ["异常", "s-crashed"],
  draft: ["未配置", "s-draft"],
  proxy_failed: ["代理异常", "s-crashed"],
};

const PROXY_STATUS = {
  ok: "可用",
  slow: "较慢",
  failed: "不可用",
  unchecked: "未检测",
};

const ACTION_LABEL = {
  "profile.create": "创建环境",
  "profile.update": "修改环境",
  "profile.delete": "删除环境",
  "profile.trash": "移入回收站",
  "profile.restore": "从回收站恢复",
  "profile.purge": "永久删除环境",
  "trash.purge_batch": "批量清理回收站",
  "profile.table_import": "表格批量导入窗口",
  "profile.table_export": "导出窗口表格",
  "sync.config_update": "更新团队协作配置",
  "sync.push": "推送窗口到团队云盘",
  "sync.pull": "从团队云盘拉取窗口",
  "sync.all": "团队双向同步",
  "sync.unlock": "释放团队占用锁",
  "sync.bundle_export": "导出加密迁移包",
  "sync.bundle_import": "导入加密迁移包",
  "profile.duplicate": "复制环境",
  "profile.reset_fingerprint": "重置指纹",
  "profile.randomize_chromium": "生成自洽画像",
  "profile.launch": "打开环境",
  "profile.stop": "关闭环境",
  "profile.proxy_assign": "分配代理",
  "profile.move": "调整窗口序号",
  "profile.daily_check_batch": "批量标记今日任务",
  "profile.daily_check_clear_today": "清空今日任务打勾",
  "profile.batch_update": "批量修改环境",
  "session.start": "会话开始",
  "session.stop": "会话结束",
  "session.crashed": "会话异常",
  "session.orphan": "清理残留",
  "proxy.create": "添加代理",
  "proxy.update": "修改代理",
  "proxy.delete": "删除代理",
  "proxy.check": "检测代理",
  "group.create": "新建分组",
  "group.update": "重命名分组",
  "group.delete": "删除分组",
  "agent.tool": "AI 中控执行",
  "agent.chat": "AI 对话指令",
  "windows.arrange": "排列运行窗口",
  "profile.randomize": "随机生成指纹",
  "profile.reset_fingerprint": "重置指纹画像",
  "profile.autofill": "生物特征填表",
  "session.reap": "回收退出会话",
  "extension.install": "安装扩展",
  "extension.delete": "卸载扩展",
  "plugin.toggle": "切换应用插件状态",
  "plugin.load_dir": "加载本地应用插件",
  "plugin.unload_dir": "卸载本地应用插件",
  "schedule.create": "创建定时任务",
  "schedule.run": "执行定时任务",
  "cookie.warmup": "Cookie 预热养号",
  "sync.start": "开启多窗口同步",
  "sync.stop": "关闭多窗口同步",
  "settings.update": "更新系统设置",
  "vault.create": "新增保险箱凭证",
  "vault.update": "更新保险箱凭证",
  "vault.delete": "删除保险箱凭证",
  "vault.reveal": "查看/复制密码",
  "vault.autofill": "保险箱一键填入",
  "vault.import": "同步窗口凭证",
  "ai_web.create": "生成 AI 防封窗口",
  "profiles.clear_cache": "清理窗口缓存",
  "memory.hibernate": "休眠释放内存",
  "memory.pin": "窗口常驻锁定",
  "social.calendar_create": "新建社媒排期",
  "social.timeslice_run": "时间片轮转执行",
};

function actionLabel(action) {
  return ACTION_LABEL[action] || action;
}

/* ---------------- utils ---------------- */
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[ch]);
}
function icon(name, cls = "") {
  return `<svg class="i ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}
function fmtTime(value) {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function relTime(value) {
  if (!value) return "从未打开";
  const d = new Date(value).getTime();
  if (Number.isNaN(d)) return "—";
  const diff = Date.now() - d;
  if (diff < 60e3) return "刚刚";
  if (diff < 3600e3) return `${Math.floor(diff / 60e3)} 分钟前`;
  if (diff < 86400e3) return `${Math.floor(diff / 3600e3)} 小时前`;
  if (diff < 7 * 86400e3) return `${Math.floor(diff / 86400e3)} 天前`;
  return fmtTime(value);
}
function flagOf(code) {
  if (!code || code.length !== 2) return "";
  const base = 127397;
  return String.fromCodePoint(...[...code.toUpperCase()].map((c) => base + c.charCodeAt(0)));
}
function countryNameZh(code) {
  if (!code || !/^[A-Za-z]{2}$/.test(code)) return code || "";
  const upper = code.toUpperCase();
  try {
    const zh = new Intl.DisplayNames(["zh-CN"], { type: "region" }).of(upper);
    return zh && zh !== upper ? `${zh}(${upper})` : upper;
  } catch {
    return upper;
  }
}
function proxyLabel(p) {
  const globeIco = '<svg class="i" aria-hidden="true"><use href="#i-globe"/></svg>';
  if (!p?.proxy) {
    if (state.directIp?.exit_ip) {
      const flag = flagOf(state.directIp.country);
      const countryText = countryNameZh(state.directIp.country);
      const geo = [countryText, state.directIp.exit_ip].filter(Boolean).join(" · ");
      const tip = ["系统网络", countryText, state.directIp.exit_ip].filter(Boolean).join(" · ");
      return {
        text: "系统网络",
        geo,
        directIp: state.directIp.exit_ip,
        directCountry: countryText,
        flag,
        badgeHtml: `<span class="badge badge-direct" title="${esc(tip)}">${flag || globeIco}</span>`,
      };
    }
    return {
      text: "系统网络",
      geo: "",
      flag: "",
      badgeHtml: `<span class="badge badge-direct" title="系统网络">${globeIco}</span>`,
    };
  }
  const protoShort = (p.proxy.protocol || "http").toLowerCase() === "socks5" ? "S5" : "代";
  if (!p.proxy.exit_ip) {
    return {
      text: p.proxy.name || "未检测",
      geo: p.proxy.host ? `${(p.proxy.protocol || "http").toUpperCase()} · ${p.proxy.host}:${p.proxy.port}` : "",
      flag: "",
      badgeHtml: `<span class="badge badge-proxy" title="代理模式">${esc(protoShort)}</span>`,
    };
  }
  const countryText = countryNameZh(p.proxy.country);
  const pFlag = flagOf(p.proxy.country);
  return {
    text: p.proxy.exit_ip,
    geo: [countryText, p.proxy.latency_ms != null ? `${p.proxy.latency_ms}ms` : ""].filter(Boolean).join(" · "),
    flag: pFlag,
    badgeHtml: `<span class="badge badge-proxy${pFlag ? " has-flag" : ""}" title="${esc(p.proxy.name || "代理模式")}">${pFlag || esc(protoShort)}</span>`,
  };
}
/* Stable per-profile sequence number (custom sort_order, fallback creation order), shared by table, AI agent and dialogs. */
let _profileSeqCacheList = null;
let _profileSeqCacheLen = -1;
let _profileSeqCacheMap = null;
function invalidateProfileSeqCache() {
  _profileSeqCacheList = null;
  _profileSeqCacheLen = -1;
  _profileSeqCacheMap = null;
}
function orderedProfilesList(list = state.profiles) {
  return (list || []).toSorted((a, b) => {
    const ao = Number(a.sort_order || 0);
    const bo = Number(b.sort_order || 0);
    return (ao > 0 ? 0 : 1) - (bo > 0 ? 0 : 1)
      || ao - bo
      || String(a.created_at || "").localeCompare(String(b.created_at || ""))
      || String(a.id).localeCompare(String(b.id));
  });
}
function profileSeq(profileId) {
  const list = state.profiles || [];
  if (list !== _profileSeqCacheList || list.length !== _profileSeqCacheLen || !_profileSeqCacheMap) {
    const ordered = orderedProfilesList(list.filter((x) => !(x && x.id === "pf_default_personal")));
    _profileSeqCacheMap = new Map(ordered.map((x, idx) => [x.id, idx + 1]));
    _profileSeqCacheList = list;
    _profileSeqCacheLen = list.length;
  }
  return _profileSeqCacheMap.get(profileId) ?? "";
}

let toastTimer;
function toast(msg, isErr = false) {
  const el = $("toast");
  (document.activeElement?.closest("dialog[open]") || document.body).append(el);
  el.textContent = msg;
  el.className = "toast show" + (isErr ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = "toast"; }, 2400);
}

/* ---------------- api ---------------- */
async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  if (!headers.has("Authorization")) headers.set("Authorization", "Bearer " + TOKEN);
  if (options.body instanceof FormData) {
    // The browser generates the multipart boundary together with the body.
    headers.delete("Content-Type");
  } else if (!headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch("/api/v1" + path, {
    ...options,
    headers,
  });
  syncServerVersion(res.headers?.get?.("X-Moltskin-Version"));
  let body = null;
  try { body = await res.json(); } catch (_) { /* 空响应 */ }
  if (!res.ok || (body && body.error)) {
    const msg = body?.error?.message || `请求失败 (${res.status})`;
    const error = new Error(msg);
    error.code = body?.error?.code;
    throw error;
  }
  return body?.data;
}

/* ---------------- 弹层 ---------------- */
const pop = $("pop");
let popAnchor = null;
function closePop() {
  if (pop.contains(document.activeElement)) popAnchor?.focus({ preventScroll: true });
  pop.classList.remove("show");
  pop.replaceChildren();
  popAnchor = null;
}
function openPop(anchor, html, { align = "left" } = {}) {
  if (popAnchor === anchor) { closePop(); return; }
  pop.innerHTML = html;
  pop.classList.add("show");
  const r = anchor.getBoundingClientRect();
  const width = pop.offsetWidth;
  const isRtl = document.documentElement.dir === "rtl";
  const effAlign = isRtl ? (align === "right" ? "left" : "right") : align;
  let left = effAlign === "right" ? r.right - width : r.left;
  left = Math.max(8, Math.min(left, window.innerWidth - width - 8));
  let top = r.bottom + 6;
  if (top + pop.offsetHeight > window.innerHeight - 8) top = Math.max(8, r.top - pop.offsetHeight - 6);
  pop.style.left = left + "px";
  pop.style.top = top + "px";
  popAnchor = anchor;
  pop.querySelector('button:not(:disabled), input:not(:disabled)')?.focus({ preventScroll: true });
}
document.addEventListener("click", (e) => {
  if (!pop.classList.contains("show")) return;
  if (pop.contains(e.target)) return;
  if (popAnchor && popAnchor.contains(e.target)) return;
  closePop();
});
window.addEventListener("resize", closePop);
document.addEventListener("scroll", (e) => {
  if (pop.classList.contains("show") && !pop.contains(e.target)) closePop();
}, true);

/* ---------------- 弹窗 ---------------- */
function openModal(id, initialFocus = null) {
  const dialog = $(id);
  if (dialog.open) return;
  dialog.classList.add("show");
  dialog.showModal();
  const first = initialFocus || dialog.querySelector("[data-initial-focus]")
    || dialog.querySelector("input:enabled:not([type=hidden]), select:enabled, textarea:enabled, button.primary");
  first?.focus();
}
function closeModal(id, result = null) {
  const dialog = $(id);
  if (!dialog.open) return;
  if (id === "bulkProxyMask") {
    if (bulkProxyDraft?.saving) return;
    bulkProxyDraft = null;
    $("bulkProxyFile").value = "";
    $("bulkProxyText").value = "";
    $("bulkProxyRows").replaceChildren();
    $("bulkProxyPreview").hidden = true;
    $("bulkProxyResult").textContent = "";
  }
  if (id === "profileMask") {
    const onClose = profileForm?.onClose;
    profileForm = null;
    clearPlatformPreview();
    if (typeof onClose === "function") {
      try { onClose(); } catch (_) {}
    }
  }
  if (id === "cookieMask") {
    cookieImportTarget = null;
    $("cookieFile").value = "";
    $("cookieText").value = "";
  }
  dialog.close();
  dialog.classList.remove("show");
  if (id === "launchMask") {
    const row = $(state.view === "table" ? "rows" : "cards");
    const profile = CSS.escape(dialog.dataset.profileId);
    const button = row.querySelector(`.open-btn[data-id="${profile}"]:enabled`)
      || row.querySelector(`[data-action="detail"][data-id="${profile}"]`) || $("searchInput");
    button.focus({ preventScroll: true });
  }
  if (dialog.contains($("toast"))) (document.activeElement?.closest("dialog[open]") || document.body).append($("toast"));
  if (id === "confirmMask") {
    confirmResolve?.(result === true);
    confirmResolve = null;
  } else if (id === "promptMask") {
    promptResolve?.(result);
    promptResolve = null;
  } else if (id === "chooseMask") {
    chooseResolve?.(result);
    chooseResolve = null;
  }
}
document.querySelectorAll(".mask").forEach((mask) => {
  mask.addEventListener("cancel", (e) => { e.preventDefault(); closeModal(mask.id); });
  mask.addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    const items = [...mask.querySelectorAll("button:enabled, input:enabled, select:enabled, textarea:enabled, summary, a[href]")]
      .filter(el => el.tabIndex >= 0 && el.checkVisibility() && !el.closest("[hidden]"));
    const edge = e.shiftKey ? items[0] : items.at(-1);
    if (edge && edge === document.activeElement) {
      e.preventDefault();
      (e.shiftKey ? items.at(-1) : items[0]).focus();
    }
  });
  mask.querySelectorAll("[data-close]").forEach((el) => {
    el.addEventListener("click", () => closeModal(el.dataset.close));
  });
  mask.addEventListener("click", (e) => { if (e.target === mask) closeModal(mask.id); });
});

function bindDialogLightDismissFallback(dialog) {
  if (!dialog || "closedBy" in HTMLDialogElement.prototype) return;
  const outside = (e) => {
    const r = dialog.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  let pressedOutside = false;
  dialog.addEventListener("pointerdown", (e) => { pressedOutside = outside(e); });
  dialog.addEventListener("pointerup", (e) => { if (pressedOutside && outside(e)) dialog.close(); });
}

let promptResolve = null;
function askText({ title, label, value = "", hint = "" }) {
  $("promptTitle").textContent = title;
  $("promptLabel").textContent = label;
  $("promptInput").value = value;
  $("promptHint").textContent = hint;
  $("promptHintWrap").style.display = hint ? "" : "none";
  openModal("promptMask", $("promptInput"));
  $("promptInput").select();
  const { promise, resolve } = Promise.withResolvers();
  promptResolve = resolve;
  return promise;
}
$("promptOk").onclick = () => {
  const v = $("promptInput").value;
  closeModal("promptMask", v);
};
$("promptInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    $("promptOk").click();
  }
});

let chooseResolve = null;
let chooseIsMulti = false;
function askChoose({ title, label, options, value = "", values = null, multi = false, extra = false, extraLabel = "" }) {
  chooseIsMulti = Boolean(multi);
  $("chooseTitle").textContent = title;
  $("chooseLabel").textContent = label;
  const sel = $("chooseSelect");
  const multiBox = $("chooseMulti");
  if (chooseIsMulti && multiBox) {
    const selectedSet = new Set(Array.isArray(values) ? values.map(String) : String(value || "").split(",").map((x) => x.trim()).filter(Boolean));
    sel.hidden = true;
    multiBox.hidden = false;
    multiBox.innerHTML = options.map((o) => {
      const checked = selectedSet.has(String(o.value));
      return `<label class="choose-multi-item">
        <input type="checkbox" value="${esc(o.value)}" ${checked ? "checked" : ""}>
        <span class="choose-multi-text">
          <strong>${esc(o.title || o.label)}</strong>
          ${o.hint ? `<small>${esc(o.hint)}</small>` : ""}
        </span>
      </label>`;
    }).join("");
  } else {
    if (multiBox) { multiBox.hidden = true; multiBox.replaceChildren(); }
    sel.hidden = false;
    sel.innerHTML = options.map((o) =>
      `<option value="${esc(o.value)}" ${String(o.value) === String(value) ? "selected" : ""}>${esc(o.label)}</option>`).join("");
  }
  $("chooseExtra").style.display = extra ? "" : "none";
  if (extra) $("chooseExtra").querySelector("label").textContent = extraLabel;
  $("chooseInput").value = "";
  openModal("chooseMask");
  const { promise, resolve } = Promise.withResolvers();
  chooseResolve = resolve;
  return promise;
}
$("chooseOk").onclick = () => {
  const extraVal = $("chooseInput").value.trim();
  if (chooseIsMulti) {
    const vals = [...$("chooseMulti").querySelectorAll('input[type="checkbox"]:checked')].map((el) => el.value);
    closeModal("chooseMask", { value: vals.join(","), values: vals, extra: extraVal });
    return;
  }
  const value = $("chooseSelect").value;
  closeModal("chooseMask", { value, values: value ? [value] : [], extra: extraVal });
};

let confirmResolve = null;
function askConfirm({ title, text, okText = "确定", danger = false }) {
  $("confirmTitle").textContent = title;
  $("confirmText").innerHTML = text;
  const ok = $("confirmOk");
  ok.textContent = okText;
  ok.className = "btn " + (danger ? "danger" : "primary");
  openModal("confirmMask", $("confirmMask").querySelector(".foot [data-close]"));
  const { promise, resolve } = Promise.withResolvers();
  confirmResolve = resolve;
  return promise;
}
$("confirmOk").onclick = () => closeModal("confirmMask", true);

/* ---------------- 路由 ---------------- */
const mobileNav = $("mobileNavDrawer");
const desktopNav = document.querySelector(".side");
const navFoot = desktopNav.querySelector(".side-foot");
function placeNavigation() {
  const drawerWasOpen = mobileNav.open;
  if (drawerWasOpen) mobileNav.close();
  (phoneLayout.matches ? mobileNav : desktopNav).append($("nav"), navFoot);
  if (drawerWasOpen && !phoneLayout.matches) desktopNav.querySelector('[aria-current="page"]')?.focus();
}
placeNavigation();
$("mobileNavBtn").onclick = () => {
  closePop();
  mobileNav.showModal();
  $("mobileNavBtn").setAttribute("aria-expanded", "true");
};
if (!("commandForElement" in HTMLButtonElement.prototype)) {
  $("mobileNavClose").onclick = () => mobileNav.close();
}
mobileNav.addEventListener("close", () => $("mobileNavBtn").setAttribute("aria-expanded", "false"));
bindDialogLightDismissFallback(mobileNav);
phoneLayout.addEventListener("change", () => {
  placeNavigation();
  setView(preferredView());
});

function setNavBadge(id, val) {
  const el = $(id);
  if (!el) return;
  const n = Number(val) || 0;
  el.textContent = String(n);
  el.hidden = n <= 0;
}
function setTrashBadge(val) {
  const n = Number(val) || 0;
  document.querySelectorAll(".nav-trash-count").forEach((el) => {
    el.textContent = String(n);
    el.hidden = n <= 0;
  });
}
if ($("sideCmdBtn")) {
  $("sideCmdBtn").onclick = () => {
    go("windows");
    $("searchInput").focus();
  };
}

function go(page) {
  if (["ecommerce-listings", "ecommerce-profit", "ecommerce-voc"].includes(page)) page = "ecommerce-hub";
  if (!page || page === "home" || !document.getElementById("page-" + page)) page = "windows";
  const fromDrawer = mobileNav.open;
  if (fromDrawer) mobileNav.close();
  state.page = page;
  const pageTitles = { windows: "浏览器窗口", trash: "回收站", proxies: "代理 IP", vault: "密码保险箱", extensions: "扩展中心", schedules: "定时任务", logs: "操作日志", settings: "设置", help: "使用帮助" };
  document.title = "Moltskin";
  document.querySelectorAll(".page").forEach((p) => p.classList.toggle("active", p.dataset.page === page));
  document.querySelectorAll(".nav-item").forEach((n) => {
    const active = n.dataset.page === page;
    n.classList.toggle("active", active);
    if (active) n.setAttribute("aria-current", "page"); else n.removeAttribute("aria-current");
  });
  closePop();
  if (page === "logs") loadLogs();
  if (page === "trash" && typeof window.loadTrash === "function") window.loadTrash();
  if (page === "proxies") renderProxies();
  if (page === "settings") { loadSettings(); if (typeof window.loadTeamSync === "function") window.loadTeamSync(); }
  if (page === "extensions") { renderExtensions(); loadExtensions(); }
  if (page === "vault" && typeof window.loadVault === "function") { window.loadVault(); }
  if (page === "schedules") { renderSchedules(); loadSchedules(); }
  if (typeof window.syncWorkspaceModeForPage === "function") window.syncWorkspaceModeForPage(page);
  if (page === "memory-pool" && typeof window.loadMemoryPool === "function") window.loadMemoryPool();
  for (const [hookPage, hook] of _pageHooks.entries()) {
    if (hookPage === page) hook.open?.();
    else hook.leave?.();
  }
  if (location.hash !== "#/" + page) history.replaceState(null, "", "#/" + page);
  if (fromDrawer) {
    const title = $("page-" + page).querySelector("h1");
    title.tabIndex = -1;
    title.focus({ preventScroll: true });
  }
}
const chromiumDraftRoutes = new Map([
  ["windows/new/chromium", "profileFingerprint"],
  ["windows/new/chromium/browser", "profileBrowser"],
  ["windows/new/chromium/hardware", "profileHardware"],
]);
function openDashboardRoute() {
  const route = location.hash.slice(2);
  if (chromiumDraftRoutes.has(route)) {
    go("windows");
    const section = chromiumDraftRoutes.get(route);
    if (!document.querySelector("dialog[open]")) openChromiumSettingsDraft(section);
    else if ($("profileMask").open && !state.editingId && $("fEngine").value === "chromium") showEditorSection(section);
    return;
  }
  go(route === "social-analytics" ? "social-accounts" : (route || "windows"));  // retired page: old bookmarks land on the account windows
}
window.downloadAuthedFile = async function downloadAuthedFile(urlPath, filename, okMsg) {
  try {
    const res = await fetch(urlPath, { headers: { Authorization: "Bearer " + TOKEN } });
    if (!res.ok) throw new Error("导出失败");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
    if (okMsg) toast(okMsg);
  } catch (err) {
    toast(err.message, true);
  }
};

window.addEventListener("hashchange", openDashboardRoute);
document.querySelectorAll(".nav-item").forEach((n) => {
  const label = n.querySelector("span").textContent.trim();
  n.setAttribute("aria-label", label);
  n.title = label;
  n.addEventListener("click", (e) => {
    e.preventDefault();
    go(n.dataset.page);
  });
});
document.querySelectorAll("[data-goto]").forEach((el) => {
  el.addEventListener("click", () => {
    if (el.dataset.filter) setTab(el.dataset.filter);
    go(el.dataset.goto);
  });
});

