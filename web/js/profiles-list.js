/* Profiles list: brand marks, table/card rendering, filtering, sorting, selection & drag reorder. */
/* ---------------- 表格列 ---------------- */
function theadHtml() {
  const c = state.columns;
  const sortBtn = (key, label, width = 210) => {
    const active = state.sort === key;
    const order = state.order === "desc" ? "descending" : "ascending";
    return `<th class="sortable ${active ? "sorted" : ""}" data-sort="${key}" aria-sort="${active ? order : "none"}" style="--column-width:${width}px">
      <button type="button" class="column-sort">${label}
        ${active ? `<span class="sort" aria-hidden="true"><i class="${state.order === "desc" ? "down" : ""}"></i></span>` : ""}
      </button></th>`;
  };
  return `
    <th style="--column-width:36px"><input type="checkbox" id="selectAll" aria-label="全选"></th>
    ${sortBtn("name", "窗口名称", 355)}
    ${c.sequence ? '<th style="--column-width:42px">序号</th>' : ""}
    ${c.group ? `<th style="--column-width:98px">所属模块</th>` : ""}
    ${c.proxy ? `<th style="--column-width:168px">代理 IP</th>` : ""}
    ${c.remark ? `<th style="--column-width:120px">备注</th>` : ""}
    ${c.created ? sortBtn("created_at", "创建时间", 110) : ""}
    ${c.config ? '<th style="--column-width:190px">配置</th>' : ""}
    ${c.browser_version ? '<th style="--column-width:130px" title="上次成功启动的浏览器内核版本">上次启动版本</th>' : ""}
    ${c.last_opened ? sortBtn("last_opened", "最近打开时间", 128) : ""}
    <th class="col-actions" style="--column-width:176px">操作</th>`;
}

/* ---------------- 列表逻辑 ---------------- */
function filtered() {
  const q = state.q.trim().toLowerCase();
  let list = state.profiles;

  // 个人浏览器单独展示在列表上方，不属于指纹窗口列表
  list = list.filter((p) => !isPersonalBrowser(p));
  if (state.tab === "running") list = list.filter((p) => p.status === "running");
  else if (state.tab === "stopped") list = list.filter((p) => p.status !== "running");
  else if (state.tab === "crashed") list = list.filter((p) => p.status === "crashed" || p.status === "proxy_failed");
  else if (state.tab === "unopened") list = list.filter((p) => !p.last_opened_at);

  if (state.groupId === "__none__") list = list.filter((p) => !p.group);
  else if (state.groupId) list = list.filter((p) => p.group?.id === state.groupId);
  if (state.moduleKey === "__none__") list = list.filter((p) => profileModulesOf(p).length === 0);
  else if (state.moduleKey) list = list.filter((p) => profileModulesOf(p).includes(state.moduleKey));

  if (state.tag) list = list.filter((p) => (p.tags || []).includes(state.tag));

  if (q) {
    const match = (p) => {
      const values = {
        name: p.name,
        remark: p.remark,
        proxy: p.proxy?.exit_ip || "",
        group: moduleLabelsText(p),
      };
      const pool = state.field === "all" ? Object.values(values) : [values[state.field] || ""];
      const matches = (v) => {
        const text = String(v).toLowerCase();
        if (state.op === "equals") return text === q;
        return text.includes(q);
      };
      return state.op === "not_contains" ? !pool.some(matches) : pool.some(matches);
    };
    list = list.filter(match);
  }

  const dir = state.order === "asc" ? 1 : -1;
  const key = {
    sequence: (p) => profileSeq(p.id),
    name: (p) => p.name,
    created_at: (p) => p.created_at,
    last_opened: (p) => p.last_opened_at || "",
    open_count: (p) => p.open_count || 0,
  }[state.sort];
  if (key) {
    list = list.toSorted((a, b) => {
      const av = key(a), bv = key(b);
      if (av === bv) return 0;
      if (state.sort === "last_opened" && (!av || !bv)) return av ? -1 : 1;
      return av > bv ? dir : -dir;
    });
  }
  return list;
}

function isPersonalBrowser(p) {
  return Boolean(p && (p.is_default_browser || p.id === "pf_default_personal"));
}
function selectableProfiles(list) {
  return list.filter((p) => !isPersonalBrowser(p));
}

function statusHtml(p) {
  if (p.status !== "running" && p.hibernated_at) {
    const tabCnt = Array.isArray(p.hibernated_tabs) ? p.hibernated_tabs.length : 0;
    const label = tabCnt > 0 ? `已休眠 · ${tabCnt}页` : "已休眠";
    return `<span class="status" title="已保存标签页与 Cookie 并释放内存，点击打开自动恢复"><span class="dot-s s-ready" aria-hidden="true"></span>${esc(label)}</span>`;
  }
  const unopened = p.status === "ready" && !p.last_opened_at && !p.open_count;
  const st = unopened ? ["未打开", "s-ready"] : STATUS[p.status] || [p.status, "s-ready"];
  const pinSuffix = p.pinned_resident ? " · 常驻" : "";
  return `<span class="status"><span class="dot-s ${st[1]}" aria-hidden="true"></span>${esc(st[0] + pinSuffix)}</span>`;
}

function engineName() {
  return "Moltskin Chromium";
}

function fontsLabel(p) {
  return p.local_fonts === "restricted" ? "禁止枚举" : "站点授权";
}


const BARE_BRAND_RULES = [
  [/\b(cli-)?github\b/, "b-github", "#181717"],
  [/\b(cli-)?(xhs|xiaohongshu)\b|小红书/, "b-xiaohongshu", "#FF2442"],
  [/\b(cli-)?(amz|amazon)\b|亚马逊/, "b-amazon-color", "#FF9900"],
  [/\b(cli-)?(hn|hacker\s?news|ycombinator)\b/, "b-ycombinator", "#FF6600"],
  [/\b(cli-)?(bili|bilibili)\b|b站/, "b-bilibili", "#00A1D6"],
  [/\b(cli-)?(douyin|tiktok|tiktok_shop)\b|抖音/, "b-tiktok-color", "#09090b"],
  [/\b(cli-)?(yt|youtube)\b/, "b-youtube", "#FF0000"],
  [/\b(cli-)?(ig|instagram)\b/, "b-instagram", "#E4405F"],
  [/\b(cli-)?reddit\b/, "b-reddit", "#FF4500"],
  [/\b(cli-)?linkedin\b/, "b-linkedin", "#0A66C2"],
  [/\b(cli-)?(fb|facebook)\b/, "b-facebook", "#0866FF"],
  [/\b(cli-)?discord\b/, "b-discord", "#5865F2"],
  [/\b(cli-)?telegram\b/, "b-telegram", "#26A5E4"],
  [/\b(cli-)?pinterest\b/, "b-pinterest", "#E60023"],
  [/\b(cli-)?threads\b/, "b-threads", "#09090b"],
  [/\bchatgpt\b|\bopenai\b/, "b-chatgpt", "#0d0d0d"],
  [/\bclaude\b/, "b-claude", "#D97757"],
  [/\bgemini\b/, "b-gemini-color", "#4285F4"],
  [/\bgrok\b/, "b-grok", "#09090b"],
  [/\bperplexity\b/, "b-perplexity", "#20808D"],
  [/\bdeepseek\b/, "b-deepseek", "#4D6BFE"],
  [/\bmuse\b/, "b-muse-color", "#0064E0"],
  [/\bcue\b|\bmanus\b/, "b-cue-color", "#429DFA"],
  [/\bhark\b/, "b-hark", "#18181b"],
  [/\bdoubao\b|\bxiaodou\b|豆包|小豆/, "img:/assets/brands/doubao.png", "#3b82f6"],
  [/\b(cli-x|twitter)\b|^x$|^x\s*[·\-]/, "b-x", "#09090b"],
  [/\bshopify\b/, "b-shopify", "#5E8E3E"],
  [/\bshopee\b/, "b-shopee", "#EE4D2D"],
  [/\btemu\b/, "b-temu", "#FB7701"],
  [/\bebay\b/, "b-ebay", "#0064D2"],
  [/\betsy\b/, "b-etsy", "#F1641E"],
  [/\bwalmart\b/, "b-walmart", "#0071CE"],
  [/\bgoogle\b|\bgmail\b/, "b-google", "#4285F4"],
  [/\boutlook\b/, "b-outlook", "#0078D4"],
  [/\bproton(mail)?\b/, "b-protonmail", "#6D4AFF"],
  [/\byahoo\b/, "b-yahoo", "#6001D2"],
];

function matchBareBrandSpec(input) {
  const candidates = [];
  if (typeof input === "string") {
    candidates.push(input);
  } else if (input && typeof input === "object") {
    if (input.name) candidates.push(String(input.name));
    if (Array.isArray(input.social_platforms)) candidates.push(...input.social_platforms.map(String));
    if (input.social_platform) candidates.push(...String(input.social_platform).split(","));
  }
  for (const raw of candidates) {
    const s = String(raw || "").trim();
    if (!s) continue;
    const low = s.toLowerCase();
    for (const [re, sym, color] of BARE_BRAND_RULES) {
      if (re.test(low)) return { kind: "brand", sym, color };
    }
    if (/数据采集|采集|scraper|crawler|collect|^cli[-_\s]/i.test(s)) {
      return { kind: "cli" };
    }
  }
  return null;
}

const _DARK_MONO_COLORS = new Set(["#000", "#000000", "#09090b", "#0f172a", "#111", "#111111", "#111827", "#18181b", "#1f2937", "#27272a"]);

window.bareBrandMarkHtml = function bareBrandMarkHtml(input, cls = "mem-row-ico is-bare", fallbackNeutral = true) {
  const hit = matchBareBrandSpec(input);
  if (hit?.kind === "brand") {
    if (String(hit.sym || "").startsWith("img:")) {
      return `<span class="${cls}" aria-hidden="true"><img class="brand-ico brand-ico-img" src="${hit.sym.slice(4)}" alt=""></span>`;
    }
    const monoCls = _DARK_MONO_COLORS.has(String(hit.color || "").trim().toLowerCase()) ? " is-dark-mono" : "";
    return `<span class="${cls}${monoCls}" style="color:${hit.color}" aria-hidden="true"><svg class="brand-ico"><use href="#${hit.sym}"/></svg></span>`;
  }
  if (hit?.kind === "cli") {
    return `<span class="${cls} is-dark-mono" style="color:#27272a" aria-hidden="true"><svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><polyline points="7 10 10.5 13 7 16"/><line x1="13" y1="16" x2="17" y2="16"/></svg></span>`;
  }
  if (!fallbackNeutral) return "";
  return `<span class="${cls} is-neutral-bare" aria-hidden="true"><svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="4" width="19" height="16" rx="2.5"/><path d="M2.5 9h19"/><path d="M6 6.5h.01M9 6.5h.01"/></svg></span>`;
};

function profileRowIconHtml(p) {
  const brand = window.bareBrandMarkHtml(p, "profile-row-ico", false);
  if (brand || !p.is_default_browser) return brand;
  return `<span class="profile-row-ico is-personal" aria-hidden="true"><svg class="brand-ico"><use href="#b-personal"/></svg></span>`;
}

function lastOpenedHtml(value) {
  if (!value) return '<span class="dim">从未打开</span>';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  const seconds = String(date.getSeconds()).padStart(2, "0");
  return `<time class="last-opened" datetime="${esc(value)}" title="${esc(date.toLocaleString("zh-CN"))}">${fmtTime(value)}:${seconds}</time>`;
}

function lastBrowserVersion(p) {
  return p.browser_version || (p.open_count ? "暂无版本记录" : "尚未启动");
}

function rowHtml(p, index) {
  const proxy = proxyLabel(p);
  const c = state.columns;
  const cfg = [p.chromium_version ? "Chromium " + p.chromium_version : "Chromium", chromiumConfigSummary(p),
    "字体" + fontsLabel(p), p.media_capture === "blocked" && "音视频采集已阻止",
    p.geolocation === "blocked" ? "位置已阻止" : p.geolocation === "auto" ? "代理定位拟真" : p.geolocation === "custom" ? "自定义定位" : null,
    p.webrtc_policy === "proxy" ? "WebRTC 代理保护" : p.webrtc_policy === "disabled" ? "禁用非代理UDP" : null,
    p.canvas_readback === "blocked" && "Canvas 读取受限", p.webgl_debug_info === "blocked" && "WebGL 显卡信息受限",
    p.chromium_hardware_concurrency && p.chromium_hardware_concurrency + " 核",
    p.chromium_device_memory && p.chromium_device_memory + " GiB",
    p.hardware_reporting === "limited" && "硬件读数受限", p.chromium_mute_audio && "静音", p.chromium_renderer_limit && p.chromium_renderer_limit + " 个渲染进程"].filter(Boolean).join(" · ");
  return `<tr class="${state.selected.has(p.id) ? "selected" : ""}" data-profile-id="${p.id}" draggable="true">
    <td><input type="checkbox" data-select="${p.id}" ${state.selected.has(p.id) ? "checked" : ""} aria-label="选择 ${esc(p.name)}"></td>
    <td class="profile-identity">
      <div class="cell-name">
        <div class="cell-name-top">
          ${profileRowIconHtml(p)}
          <button type="button" class="txt" data-action="detail" data-id="${p.id}" aria-haspopup="dialog" title="${esc(p.name)}">${esc(p.name)}</button>
          ${agentControlBadge(p)}
        </div>
        <span class="profile-meta">${statusHtml(p)}<span class="profile-engine" title="${esc(cfg)}" translate="no">Chromium</span>${socialRowBadges(p)}${typeof window.teamSyncRowBadge === "function" ? window.teamSyncRowBadge(p) : ""}</span>
      </div>
    </td>
    ${c.sequence ? `<td class="dim seq-cell" title="上下拖动可调整序号"><span class="row-drag-handle" aria-hidden="true">⋮⋮</span><span>${profileSeq(p.id)}</span></td>` : ""}
    ${c.group ? `<td>
      ${MODULES.length ? `<div class="group-cell" data-action="quick-module" data-id="${p.id}" title="点击设置所属模块（支持多选）">
        <div class="module-pills-wrap">${profileModulesOf(p).length
          ? profileModulesOf(p).map((k) => `<span class="group-cell-pill assigned">${icon("folder")}<span class="ellipsis">${esc(moduleLabel(k))}</span></span>`).join("")
          : `<span class="group-cell-pill"><span class="ellipsis">未选择</span></span>`}</div>
        <button type="button" class="group-edit-btn" data-action="quick-module" data-id="${p.id}" aria-label="修改所属模块" title="修改所属模块">${icon("edit")}</button>
      </div>` : `<span class="muted">—</span>`}
    </td>` : ""}
    ${c.proxy ? `<td>
      <div class="ip-cell">
        ${proxy.badgeHtml || `<span class="badge">${proxy.flag || icon("globe")}</span>`}
        <div class="stack">
          <span class="addr">${esc(proxy.text)}</span>
          ${proxy.geo ? `<span class="geo">${esc(proxy.geo)}</span>` : ""}
        </div>
        <button type="button" class="ip-edit-btn" data-action="quick-proxy" data-id="${p.id}" data-seq="${profileSeq(p.id)}" aria-label="修改代理" title="修改代理">${icon("edit")}</button>
      </div>
    </td>` : ""}
    ${c.remark ? `<td class="muted ellipsis" title="${esc(p.remark || "")}">${esc(p.remark || "—")}</td>` : ""}
    ${c.created ? `<td class="muted nowrap">${esc(fmtTime(p.created_at))}</td>` : ""}
    ${c.config ? `<td>
      <div class="cfg">
        ${icon("finger")}
        <div class="stack">
          <span title="${esc(cfg)}" style="font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(cfg)}</span>
          <span class="sub">打开 ${p.open_count || 0} 次</span>
        </div>
      </div>
    </td>` : ""}
    ${c.browser_version ? `<td class="muted nowrap">${esc(lastBrowserVersion(p))}</td>` : ""}
    ${c.last_opened ? `<td class="muted nowrap">${lastOpenedHtml(p.last_opened_at)}</td>` : ""}
    <td class="col-actions">
      <div class="action-cell">
        ${openBtn(p)}
        <button class="icon-btn" data-menu="${p.id}" aria-label="更多操作">${icon("more")}</button>
      </div>
    </td>
  </tr>`;
}

function openBtn(p) {
  const running = p.status === "running";
  const busy = state.busy.has(p.id);
  const liveBtn = running && !busy
    ? `<button type="button" class="live-btn" data-action="live-view" data-id="${p.id}" title="在 Moltskin 内嵌视口实时查看并操控（可点击、输入、扫码）"><svg class="i" aria-hidden="true"><use href="#i-window"/></svg>内嵌操控</button>`
    : "";
  return `${liveBtn}<button class="open-btn ${running ? "stop" : ""}" data-action="${running ? "stop" : "start"}" data-id="${p.id}" ${busy ? 'disabled aria-label="正在处理"' : ""}>
    ${busy ? '<span class="spinner"></span>' : (running ? "关闭" : "打开")}
  </button>`;
}

function cardHtml(p) {
  const proxy = proxyLabel(p);
  return `<article class="env-card ${state.selected.has(p.id) ? "selected" : ""}">
    <div class="env-card-head">
      <input type="checkbox" data-select="${p.id}" ${state.selected.has(p.id) ? "checked" : ""} aria-label="选择 ${esc(p.name)}">
      <div class="grow">
        <button type="button" class="env-card-name" data-action="detail" data-id="${p.id}" aria-haspopup="dialog">${esc(p.name)}</button>
        <div class="env-card-sub">${engineName(p)} · <button type="button" class="card-group-link" data-action="quick-module" data-id="${p.id}" title="点击设置所属模块">${esc(moduleLabelsText(p))}</button>${(parseProfilePlatforms(p).length > 0 || p.account_username) && !p.has_account_password ? ` · <button type="button" class="cred-pending-pill" data-action="edit-credentials" data-id="${p.id}" title="点击填写该窗口的账号与密码">账号密码待输入中</button>` : ""}${(p.has_email_oauth || p.email_profile_id) && typeof formatBoundEmailBadgeLabel === "function" ? ` · <button type="button" class="mini-act" data-action="bound-email-menu" data-id="${p.id}">${esc(formatBoundEmailBadgeLabel(p))}</button>` : ""}${p.sms_phone && typeof formatBoundSmsBadgeLabel === "function" ? ` · <button type="button" class="mini-act" data-action="bound-sms-menu" data-id="${p.id}">${esc(formatBoundSmsBadgeLabel(p))}</button>` : ""}</div>
      </div>
      ${statusHtml(p)}
    </div>
    <div class="env-card-meta">
      <div><span class="k">代理</span><span class="v mono">${esc(proxy.text)}${proxy.geo ? ` · ${esc(proxy.geo)}` : ""}</span></div>
      <div><span class="k">指纹设置</span><span class="v">${esc(chromiumConfigSummary(p))}</span></div>
      <div><span class="k">打开次数</span><span class="v">${p.open_count || 0} 次</span></div>
      <div><span class="k">上次版本</span><span class="v">${esc(lastBrowserVersion(p))}</span></div>
      <div><span class="k">最近打开</span><span class="v">${lastOpenedHtml(p.last_opened_at)}</span></div>
    </div>
    ${(p.tags || []).length ? `<div class="env-card-tags">${p.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>` : ""}
    <div class="env-card-foot">
      ${openBtn(p)}
      <button class="icon-btn" data-menu="${p.id}" aria-label="更多操作">${icon("more")}</button>
    </div>
  </article>`;
}

function renderList() {
  const list = filtered();
  // 个人浏览器不参与批量操作：清理任何残留的勾选
  for (const p of state.profiles) if (isPersonalBrowser(p)) state.selected.delete(p.id);
  const totalPages = Math.max(1, Math.ceil(list.length / state.pageSize));
  if (state.pageNo > totalPages) state.pageNo = totalPages;
  const start = (state.pageNo - 1) * state.pageSize;
  const pageItems = list.slice(start, start + state.pageSize);

  const focused = document.activeElement;
  const focusedSort = focused.closest("th[data-sort]")?.dataset.sort;
  let rowControl;
  if (focused.closest("#rows, #cards")) {
    const { id, action, menu, select } = focused.dataset;
    if (id && action) rowControl = `[data-action="${CSS.escape(action)}"][data-id="${CSS.escape(id)}"]`;
    else if (menu) rowControl = `[data-menu="${CSS.escape(menu)}"]`;
    else if (select) rowControl = `[data-select="${CSS.escape(select)}"]`;
  }
  $("theadRow").innerHTML = theadHtml();
  if (focusedSort) $("theadRow").querySelector(`[data-sort="${focusedSort}"] button`)?.focus({ preventScroll: true });
  $("rows").innerHTML = pageItems.map(rowHtml).join("");
  $("cards").innerHTML = pageItems.map(cardHtml).join("");

  const tableMode = state.view === "table";
  $("profileTable").style.display = tableMode ? "" : "none";
  $("cards").style.display = tableMode ? "none" : "";
  if (rowControl) {
    const replacement = $(tableMode ? "rows" : "cards").querySelector(rowControl);
    (replacement && !replacement.disabled ? replacement : $("searchInput")).focus({ preventScroll: true });
  } else if (focused.id === "selectAll") {
    $("selectAll")?.focus({ preventScroll: true });
  }
  const empty = Boolean(state.stats) && !state.loading && list.length === 0;
  $("empty").hidden = !empty;
  if (empty) {
    const filteredOut = selectableProfiles(state.profiles).length > 0;
    const activeGrp = (filteredOut && state.groupId && state.groupId !== "__none__" && !state.search.trim() && !state.tag)
      ? (state.groups || []).find((g) => g.id === state.groupId)
      : null;
    if (activeGrp) {
      $("windowEmptyTitle").textContent = `分组「${activeGrp.name}」还没有移入窗口`;
      $("windowEmptyHint").textContent = "点击下方按钮将现有浏览器窗口勾选归入此分组，或查看全部环境。";
    } else {
      $("windowEmptyTitle").textContent = filteredOut ? "没有匹配的环境" : "还没有浏览器环境";
      $("windowEmptyHint").textContent = filteredOut
        ? "试试其他关键词，或清除当前筛选条件。" : "为第一个 Moltskin Chromium 环境命名，或一键生成自洽指纹画像。";
    }
    $("windowEmptyCreate").hidden = filteredOut;
    $("windowEmptyImport").hidden = filteredOut;
    if ($("windowEmptyAssignGroup")) {
      $("windowEmptyAssignGroup").hidden = !activeGrp;
      $("windowEmptyAssignGroup").dataset.groupId = activeGrp ? activeGrp.id : "";
    }
    $("windowEmptyReset").hidden = !filteredOut;
  }

  $("listTotal").textContent = state.loading ? "正在加载…" : `共 ${list.length} 条`;
  $("pager").innerHTML = pagerHtml(state.pageNo, totalPages, "data-page");

  const selectable = selectableProfiles(list);
  const selectedAllCount = selectable.filter((p) => state.selected.has(p.id)).length;
  $("mobileSelectLabel").hidden = tableMode || !list.length;
  for (const selectAll of [$("selectAll"), $("mobileSelectAll")]) {
    selectAll.disabled = !selectable.length;
    selectAll.checked = selectable.length > 0 && selectedAllCount === selectable.length;
    selectAll.indeterminate = selectedAllCount > 0 && selectedAllCount < selectable.length;
  }
  $("batchBar").hidden = state.selected.size === 0;
  $("selCount").textContent = state.selected.size;
  renderFilterBar();
  renderQuota();
  renderDefaultBrowserBar();
}

/* ---------------- 个人浏览器：窗口页顶部常驻条 ---------------- */
let _defaultBrowserBooted = false;

function defaultBrowserProfile() {
  return (state.profiles || []).find((p) => p.is_default_browser) || null;
}

function renderPersonalStrip(p) {
  const strip = $("personalStrip");
  if (!strip) return;
  if (!p) {
    strip.hidden = true;
    strip.replaceChildren();
    return;
  }
  const running = p.status === "running";
  const busy = state.busy.has(p.id);
  const crashed = p.status === "crashed" || p.status === "proxy_failed";
  const stateKey = busy ? "busy" : running ? "running" : crashed ? "error" : p.hibernated_at ? "sleep" : "idle";

  const direct = state.directIp || {};
  const exitIp = p.proxy ? (p.proxy.exit_ip || "") : (direct.exit_ip || "");
  const countryCode = p.proxy ? p.proxy.country : direct.country;
  const netMode = p.proxy ? (p.proxy.name || "代理") : "系统网络";
  const netValue = exitIp || (p.proxy ? `${p.proxy.host || ""}${p.proxy.port ? ":" + p.proxy.port : ""}` : "系统网络");
  const netFlag = flagOf(countryCode);
  const netTip = [netMode, countryNameZh(countryCode), exitIp].filter(Boolean).join(" · ");

  const sysLang = (navigator.languages && navigator.languages[0]) || navigator.language || "";
  let sysTz = "";
  try { sysTz = Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (_) {}
  const followSystem = !p.browser_language && !p.browser_timezone;
  const lang = p.browser_language || sysLang;
  const tz = p.browser_timezone || sysTz;

  strip.hidden = false;
  strip.dataset.state = stateKey;
  strip.innerHTML = `
    <div class="ps-identity">
      <span class="ps-avatar" aria-hidden="true"><svg class="brand-ico"><use href="#b-personal"/></svg><i class="ps-avatar-dot"></i></span>
      <div class="ps-main">
        <div class="ps-title">
          <button type="button" class="ps-name" data-action="detail" data-id="${esc(p.id)}" aria-haspopup="dialog">${esc(p.name)}</button>
          <span class="ps-info" tabindex="0" role="button" aria-label="AI 默认使用的窗口" aria-describedby="psInfoTip">${icon("info")}</span>
        </div>
      </div>
    </div>
    <dl class="ps-meta">
      <div class="ps-meta-item" title="${esc(netTip)}">
        <dt><span>网络出口</span><span class="ps-meta-ctx">${esc(netMode)}</span></dt>
        <dd>${netFlag ? `<span class="ps-flag" aria-hidden="true">${netFlag}</span>` : ""}<span class="ps-meta-v">${esc(netValue)}</span></dd>
      </div>
      <div class="ps-meta-item">
        <dt><span>语言与时区</span>${followSystem ? `<span class="ps-meta-ctx">跟随系统</span>` : ""}</dt>
        <dd><span class="ps-meta-v" translate="no">${esc([lang, tz].filter(Boolean).join(" · ") || "—")}</span></dd>
      </div>
      <div class="ps-meta-item" title="${esc(p.last_opened_at ? fmtTime(p.last_opened_at) : "")}">
        <dt><span>最近打开</span></dt>
        <dd><span class="ps-meta-v">${esc(relTime(p.last_opened_at))}</span></dd>
      </div>
    </dl>
    <div class="ps-actions action-cell">
      ${openBtn(p)}
      <button class="icon-btn" data-menu="${esc(p.id)}" aria-label="更多操作">${icon("more")}</button>
    </div>`;
}

/* ⓘ 悬浮说明：自绘气泡（桌面 WebView 不稳定显示原生 title，且父级 overflow 会裁切） */
(function initPersonalInfoTip() {
  const tip = document.createElement("div");
  tip.id = "psInfoTip";
  tip.className = "ps-tip";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  tip.innerHTML = `<strong>AI 默认使用的窗口</strong><span>外部 AI Agent（CLI / MCP）没有指定窗口时，会自动在这个窗口里操作。</span>`;
  document.body.appendChild(tip);
  const show = (anchor) => {
    tip.hidden = false;
    const r = anchor.getBoundingClientRect();
    const w = tip.offsetWidth;
    const left = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, window.innerWidth - w - 8));
    let top = r.bottom + 8;
    if (top + tip.offsetHeight > window.innerHeight - 8) top = r.top - tip.offsetHeight - 8;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  };
  const hide = () => { tip.hidden = true; };
  const strip = $("personalStrip");
  if (!strip) return;
  strip.addEventListener("mouseover", (e) => { const a = e.target.closest(".ps-info"); if (a) show(a); });
  strip.addEventListener("mouseout", (e) => { if (e.target.closest(".ps-info") && !e.relatedTarget?.closest?.(".ps-info")) hide(); });
  strip.addEventListener("focusin", (e) => { const a = e.target.closest(".ps-info"); if (a) show(a); });
  strip.addEventListener("focusout", hide);
  window.addEventListener("scroll", hide, true);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hide(); });
})();

function renderDefaultBrowserBar() {
  const p = defaultBrowserProfile();
  renderPersonalStrip(p);
  if (!p && !_defaultBrowserBooted && !state.loading) {
    _defaultBrowserBooted = true;
    api("/default-browser").then((res) => {
      if (res?.profile && typeof refresh === "function") refresh({ silent: true });
    }).catch(() => {});
  }
}

function pagerHtml(current, total, attr, pageSize = state.pageSize) {
  const pages = [];
  const push = (n) => pages.push(`<button ${attr}="${n}" class="${n === current ? "active" : ""}" aria-label="第 ${n} 页" ${n === current ? 'aria-current="page"' : ""}>${n}</button>`);
  if (total <= 7) {
    for (let i = 1; i <= total; i++) push(i);
  } else {
    push(1);
    if (current > 3) pages.push('<button disabled>…</button>');
    for (let i = Math.max(2, current - 1); i <= Math.min(total - 1, current + 1); i++) push(i);
    if (current < total - 2) pages.push('<button disabled>…</button>');
    push(total);
  }
  return `<button ${attr}="${Math.max(1, current - 1)}" ${current === 1 ? "disabled" : ""} aria-label="上一页">${icon("left")}</button>
    ${pages.join("")}
    <button ${attr}="${Math.min(total, current + 1)}" ${current === total ? "disabled" : ""} aria-label="下一页">${icon("right")}</button>
    <span class="jump">前往<input aria-label="跳转到页码" inputmode="numeric" type="number" min="1" max="${total}" value="${current}" data-jump="${attr}">页</span>
    <select class="select page-size" aria-label="每页显示条数" data-pagesize="${attr}">${[10, 20, 50, 100].map((n) =>
      `<option value="${n}" ${n === pageSize ? "selected" : ""}>${n} 条/页</option>`).join("")}</select>`;
}

function renderQuota() {
  const s = state.stats;
  if (!s) return;
  const pxList = state.proxies || [];
  const pxTotal = pxList.length || s.proxies_total || 0;
  const pxAvail = pxList.filter((x) => x.status === "available").length || pxTotal;
  const latencies = pxList.map((x) => Number(x.latency_ms)).filter((n) => n > 0);
  const avgMs = latencies.length ? Math.round(latencies.reduce((a, b) => a + b, 0) / latencies.length) : 0;
  const countries = new Set(pxList.map((x) => x.country).filter(Boolean)).size;
  const runCnt = Number(s.profiles_running) || 0;
  const maxConc = Math.max(1, Number(s.max_concurrent ?? 10));
  const profCap = Number(s.profile_limit ?? 200);
  const profUsed = Number(s.profiles_total) || 0;
  const profPct = profCap > 0 ? Math.min(100, (profUsed / profCap) * 100) : 0;
  const dayCap = Number(s.daily_open_limit ?? 20000);
  const dayUsed = Number(s.today_opened) || 0;
  const dayPct = dayCap > 0 ? Math.min(100, (dayUsed / dayCap) * 100) : 0;

  const slotCount = 10;
  const activeSlots = Math.min(slotCount, Math.round((runCnt / maxConc) * slotCount));
  const slotsHtml = Array.from({ length: slotCount }, (_, i) => `<i class="${i < activeSlots ? "on" : ""}"></i>`).join("");
  const directMeta = state.directIp?.country
    ? `${flagOf(state.directIp.country)} 系统网络(${state.directIp.country})`
    : "系统网络";
  const proxyMeta = pxTotal > 0
    ? [countries ? `${countries} 国出口` : "", avgMs ? `${avgMs}ms` : ""].filter(Boolean).join(" · ") || `${pxTotal} 节点`
    : directMeta;
  const pxPct = pxTotal > 0 ? Math.min(100, (pxAvail / pxTotal) * 100) : 0;

  if ($("quota")) $("quota").innerHTML = `
    <div class="quota-card">
      <div class="quota-top"><span class="quota-label">环境配额</span><a class="quota-gear" href="#/settings" title="调整上限" aria-label="调整上限">${icon("gear")}</a></div>
      <div class="quota-main"><div class="quota-value"><strong>${profUsed.toLocaleString("zh-CN")}</strong><span class="quota-limit">/ ${profCap <= 0 ? "不限" : profCap.toLocaleString("zh-CN")}</span></div><span class="quota-meta">余量 ${Math.max(0, profCap - profUsed)}</span></div>
      <div class="quota-track" aria-hidden="true"><span style="width:${Math.max(profUsed > 0 ? 4 : 0, profPct).toFixed(1)}%"></span></div>
    </div>
    <div class="quota-card">
      <div class="quota-top"><span class="quota-label">并发实例</span><span class="quota-meta">${Math.round((runCnt / maxConc) * 100)}% 负载</span></div>
      <div class="quota-main"><div class="quota-value"><strong>${runCnt.toLocaleString("zh-CN")}</strong><span class="quota-limit">/ ${maxConc.toLocaleString("zh-CN")}</span></div><span class="quota-meta">独立进程</span></div>
      <div class="quota-slots" aria-hidden="true">${slotsHtml}</div>
    </div>
    <div class="quota-card">
      <div class="quota-top"><span class="quota-label">代理通道</span><span class="quota-meta">${esc(proxyMeta)}</span></div>
      <div class="quota-main"><div class="quota-value"><strong>${pxAvail.toLocaleString("zh-CN")}</strong><span class="quota-limit">/ ${pxTotal.toLocaleString("zh-CN")} 可用</span></div></div>
      <div class="quota-track" aria-hidden="true"><span style="width:${pxPct.toFixed(1)}%"></span></div>
    </div>
    <div class="quota-card">
      <div class="quota-top"><span class="quota-label">今日启动</span><span class="quota-meta">${dayCap > 0 ? (dayPct < 1 && dayUsed > 0 ? "< 1%" : Math.round(dayPct) + "%") : "不限"}</span></div>
      <div class="quota-main"><div class="quota-value"><strong>${dayUsed.toLocaleString("zh-CN")}</strong><span class="quota-limit">/ ${dayCap <= 0 ? "不限" : dayCap.toLocaleString("zh-CN")}</span></div></div>
      <div class="quota-track" aria-hidden="true"><span style="width:${Math.max(dayUsed > 0 ? 3 : 0, dayPct).toFixed(1)}%"></span></div>
    </div>`;
  const fpProfiles = state.profiles.filter((p) => !isPersonalBrowser(p));
  const hasPersonal = fpProfiles.length !== state.profiles.length;
  setNavBadge("navWindows", Math.max(0, (s.profiles_total || 0) - (hasPersonal ? 1 : 0)));
  setNavBadge("navProxies", pxTotal);
  setTrashBadge((s.trashed_total || 0) + (s.pending_cleanup_total || 0));
  $("tabAll").textContent = fpProfiles.length;
  $("tabRunning").textContent = fpProfiles.filter((p) => p.status === "running").length;
  $("tabStopped").textContent = fpProfiles.filter((p) => p.status !== "running").length;
  $("tabCrashed").textContent = fpProfiles.filter((p) => p.status === "crashed" || p.status === "proxy_failed").length;
  $("tabUnopened").textContent = fpProfiles.filter((p) => !p.last_opened_at).length;
}

function renderFilterBar() {
  const chips = [];
  if (state.moduleKey) {
    const name = state.moduleKey === "__none__" ? "未选择" : moduleLabel(state.moduleKey);
    chips.push(`<span class="chip">所属模块：${esc(name)}<button data-clear="module" aria-label="清除所属模块筛选">${icon("x")}</button></span>`);
  }
  if (state.groupId) {
    const name = state.groupId === "__none__" ? "未分组" : (state.groups.find((g) => g.id === state.groupId)?.name || "分组");
    chips.push(`<span class="chip">分组：${esc(name)}<button data-clear="group" aria-label="清除分组筛选">${icon("x")}</button></span>`);
  }
  if (state.tag) {
    chips.push(`<span class="chip">标签：${esc(state.tag)}<button data-clear="tag" aria-label="清除标签筛选">${icon("x")}</button></span>`);
  }
  if (state.q) {
    chips.push(`<span class="chip">${state.op === "not_contains" ? "排除" : "关键词"}：${esc(state.q)}<button data-clear="q" aria-label="清除关键词">${icon("x")}</button></span>`);
  }
  $("filterChips").innerHTML = chips.length
    ? chips.join("") + `<button class="btn small ghost" data-clear="all">清除全部</button>`
    : "";
}

function setTab(tab) {
  state.tab = tab;
  state.pageNo = 1;
  document.querySelectorAll("#tabs button").forEach((button) => {
    const active = button.dataset.tab === tab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  renderList();
}

$("tabs").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-tab]");
  if (btn) setTab(btn.dataset.tab);
});
$("windowEmptyReset").onclick = () => {
  state.groupId = "";
  state.moduleKey = "";
  state.tag = "";
  state.q = "";
  $("searchInput").value = "";
  setTab("all");
};
$("filterChips").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-clear]");
  if (!btn) return;
  const what = btn.dataset.clear;
  if (what === "group" || what === "all") state.groupId = "";
  if (what === "module" || what === "all") state.moduleKey = "";
  if (what === "tag" || what === "all") state.tag = "";
  if (what === "q" || what === "all") { state.q = ""; $("searchInput").value = ""; }
  state.pageNo = 1;
  renderList();
});

let searchTimer;
$("searchInput").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.q = e.target.value;
    state.pageNo = 1;
    renderList();
  }, 160);
});
$("searchField").addEventListener("change", (e) => { state.field = e.target.value; state.pageNo = 1; renderList(); });
$("searchOp").addEventListener("change", (e) => { state.op = e.target.value; state.pageNo = 1; renderList(); });

$("mobileFilterBtn").onclick = (e) => {
  const expanded = $("filterBar").classList.toggle("filters-expanded");
  e.currentTarget.setAttribute("aria-expanded", String(expanded));
};
$("viewTable").onclick = () => setView("table", true);
$("viewGrid").onclick = () => setView("grid", true);
function setView(view, remember = false) {
  state.view = view;
  if (remember) localStorage.setItem(viewPreferenceKey(), view);
  $("viewTable").classList.toggle("active", view === "table");
  $("viewGrid").classList.toggle("active", view === "grid");
  $("viewTable").setAttribute("aria-pressed", view === "table");
  $("viewGrid").setAttribute("aria-pressed", view === "grid");
  $("columnsBtn").disabled = view === "grid";
  renderList();
}

$("columnsBtn").onclick = (e) => {
  const html = `<div class="pop-title">显示的列</div>` + COLUMNS.map((c) =>
    `<label class="opt"><input type="checkbox" data-col="${c.key}" ${state.columns[c.key] ? "checked" : ""}>${c.label}</label>`).join("");
  openPop(e.currentTarget, html, { align: "right" });
};

if ($("groupFilterBtn")) $("groupFilterBtn").hidden = MODULES.length === 0;
$("groupFilterBtn").onclick = (e) => {
  const count = (key) => state.profiles.filter((p) => (key === "__none__" ? profileModulesOf(p).length === 0 : profileModulesOf(p).includes(key))).length;
  const items = [
    `<button data-module-pick="">全部模块</button>`,
    '<div class="sep"></div>',
    ...MODULES.map((m) => `<button data-module-pick="${m.key}">
      <span style="flex:1">${esc(m.label)}</span><span class="dim">${count(m.key)}</span></button>`),
    `<button data-module-pick="__none__"><span style="flex:1">未选择</span><span class="dim">${count("__none__")}</span></button>`,
  ];
  openPop(e.currentTarget, `<div class="scroll-list">${items.join("")}</div>`, { align: "right" });
};

if ($("tagFilterBtn")) $("tagFilterBtn").onclick = (e) => {
  const items = [
    `<button data-tag-pick="">全部标签</button>`,
    state.tags.length ? '<div class="sep"></div>' : "",
    ...state.tags.map((t) => `<button data-tag-pick="${esc(t.tag)}">
      <span style="flex:1">${esc(t.tag)}</span><span class="dim">${t.count}</span></button>`),
  ];
  openPop(e.currentTarget, `<div class="scroll-list">${items.join("")}</div>`, { align: "right" });
};

pop.addEventListener("click", async (e) => {
  const m = e.target.closest("[data-module-pick]");
  const t = e.target.closest("[data-tag-pick]");
  if (m) {
    state.moduleKey = m.dataset.modulePick;
    state.pageNo = 1;
    closePop();
    renderList();
  }
  if (t) {
    state.tag = t.dataset.tagPick;
    state.pageNo = 1;
    closePop();
    renderList();
  }
});
pop.addEventListener("change", (e) => {
  const box = e.target.closest("[data-col]");
  if (!box) return;
  state.columns[box.dataset.col] = box.checked ? 1 : 0;
  localStorage.setItem("moltskin.columns.v2", JSON.stringify(state.columns));
  renderList();
});

$("pager").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-page]");
  if (!btn || btn.disabled) return;
  state.pageNo = Number(btn.dataset.page);
  renderList();
});
$("pager").addEventListener("change", (e) => {
  const size = e.target.closest("[data-pagesize]");
  if (size) { state.pageSize = Number(size.value); state.pageNo = 1; renderList(); }
  const jump = e.target.closest("[data-jump]");
  if (jump) {
    const list = filtered();
    const total = Math.max(1, Math.ceil(list.length / state.pageSize));
    state.pageNo = Math.min(total, Math.max(1, Number(jump.value) || 1));
    renderList();
  }
});
$("logPager").addEventListener("change", (e) => {
  const size = e.target.closest("[data-pagesize]");
  if (size) { state.logs.pageSize = Number(size.value); state.logs.page = 1; loadLogs(); }
  const jump = e.target.closest("[data-jump]");
  if (jump) {
    const total = Math.max(1, Math.ceil(state.logs.total / state.logs.pageSize));
    state.logs.page = Math.min(total, Math.max(1, Number(jump.value) || 1));
    loadLogs();
  }
});

/* 表头排序 */
$("profileTable").addEventListener("click", (e) => {
  const th = e.target.closest("th[data-sort]");
  if (!th) return;
  const key = th.dataset.sort;
  if (state.sort === key) state.order = state.order === "desc" ? "asc" : "desc";
  else { state.sort = key; state.order = key === "name" ? "asc" : "desc"; }
  state.pageNo = 1;
  renderList();
});

/* 选择 */
function onSelectChange(e) {
  const el = e.target.closest("[data-select]");
  if (!el) return;
  if (el.checked) state.selected.add(el.dataset.select);
  else state.selected.delete(el.dataset.select);
  renderList();
}
$("rows").addEventListener("change", onSelectChange);
$("cards").addEventListener("change", onSelectChange);
function selectAllFiltered(e) {
  const list = selectableProfiles(filtered());
  list.forEach((p) => e.target.checked ? state.selected.add(p.id) : state.selected.delete(p.id));
  renderList();
}
$("mobileSelectAll").addEventListener("change", selectAllFiltered);
$("profileTable").addEventListener("change", (e) => {
  if (e.target.id === "selectAll") selectAllFiltered(e);
});


/* ---------------- 拖拽上下调整窗口序号 ---------------- */
(function initProfileRowDragReorder() {
  const tbody = $("rows");
  if (!tbody) return;
  let dragId = null;
  let dragBlocked = false;
  let dropTargetId = null;
  let dropAfter = false;

  const clearDragMarks = () => {
    tbody.querySelectorAll("tr.is-dragging, tr.drag-over-top, tr.drag-over-bottom").forEach((tr) => {
      tr.classList.remove("is-dragging", "drag-over-top", "drag-over-bottom");
    });
  };

  tbody.addEventListener("pointerdown", (e) => {
    dragBlocked = Boolean(e.target.closest("input, button, a, select, textarea, .group-cell"));
  });

  tbody.addEventListener("dragstart", (e) => {
    const tr = e.target.closest("tr[data-profile-id]");
    if (!tr || dragBlocked) {
      e.preventDefault();
      return;
    }
    dragId = tr.dataset.profileId;
    dropTargetId = null;
    tr.classList.add("is-dragging");
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "copyMove";
      e.dataTransfer.setData("text/plain", dragId);
      e.dataTransfer.setData("application/x-moltskin-agent-drop", JSON.stringify({ type: "profile", id: dragId }));
    }
  });

  tbody.addEventListener("dragover", (e) => {
    if (!dragId) return;
    const tr = e.target.closest("tr[data-profile-id]");
    if (!tr || tr.dataset.profileId === dragId) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
    const rect = tr.getBoundingClientRect();
    const after = e.clientY > rect.top + rect.height / 2;
    if (dropTargetId === tr.dataset.profileId && dropAfter === after) return;
    tbody.querySelectorAll("tr.drag-over-top, tr.drag-over-bottom").forEach((row) => {
      row.classList.remove("drag-over-top", "drag-over-bottom");
    });
    dropTargetId = tr.dataset.profileId;
    dropAfter = after;
    tr.classList.add(after ? "drag-over-bottom" : "drag-over-top");
  });

  tbody.addEventListener("dragend", () => {
    dragId = null;
    dropTargetId = null;
    dragBlocked = false;
    clearDragMarks();
  });

  tbody.addEventListener("drop", async (e) => {
    if (!dragId) return;
    e.preventDefault();
    const tr = e.target.closest("tr[data-profile-id]");
    const targetId = tr?.dataset.profileId || dropTargetId;
    const srcId = dragId;
    const after = tr ? (e.clientY > tr.getBoundingClientRect().top + tr.getBoundingClientRect().height / 2) : dropAfter;
    dragId = null;
    dropTargetId = null;
    clearDragMarks();
    if (!targetId || srcId === targetId) return;

    const visibleIds = [...tbody.querySelectorAll("tr[data-profile-id]")].map((r) => r.dataset.profileId);
    const fromIdx = visibleIds.indexOf(srcId);
    if (fromIdx < 0) return;
    const nextVisible = visibleIds.filter((id) => id !== srcId);
    let toIdx = nextVisible.indexOf(targetId);
    if (toIdx < 0) return;
    if (after) toIdx += 1;
    nextVisible.splice(toIdx, 0, srcId);
    if (nextVisible.every((id, i) => id === visibleIds[i])) return;

    // Optimistic local sort_order update matching backend slot replacement
    const globalOrder = orderedProfilesList().map((p) => p.id);
    const visSet = new Set(nextVisible);
    let vi = 0;
    const newGlobal = globalOrder.map((id) => (visSet.has(id) ? nextVisible[vi++] : id));
    const orderMap = new Map(newGlobal.map((id, i) => [id, i + 1]));
    for (const p of state.profiles) {
      if (orderMap.has(p.id)) p.sort_order = orderMap.get(p.id);
    }
    invalidateProfileSeqCache();
    state.sort = "sequence";
    state.order = "asc";
    renderList();

    try {
      await api("/profiles/reorder", { method: "POST", body: JSON.stringify({ ids: nextVisible }) });
      toast("窗口序号已更新");
      await refresh({ silent: true });
    } catch (err) {
      toast(err.message || "调整序号失败", true);
      await refresh({ silent: true });
    }
  });
})();
