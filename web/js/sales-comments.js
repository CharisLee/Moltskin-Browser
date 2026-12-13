/* Sales workspace — all comment collection and lead writes happen in the local service. */
(() => {
  "use strict";
  const root = $("page-sales-comments");
  if (!root) return;
  const base = "/sales-ops/comments";
  const status = { running: "进行中", paused: "已暂停", completed: "已完成", failed: "需重试", queued: "等待中" };
  const names = { linkedin: "LinkedIn", douyin: "抖音", tiktok: "TikTok", instagram: "Instagram", youtube: "YouTube" };
  const sourceKinds = { url: "帖子 / 视频 / 主页", keyword: "关键词找作品", tab: "已打开的评论区", import: "粘贴 / 导入文件", scraper: "已有采集任务" };
  const scopeLabels = { both: "发帖人 + 评论区", authors: "仅发帖人", comments: "仅评论区" };
  const paceLabels = { careful: "稳健拟人", standard: "标准平衡", fast: "快速扫描" };
  const scalePresets = {
    quick: { target_leads: 10, post_limit: 20, per_post: 30 },
    standard: { target_leads: 20, post_limit: 40, per_post: 30 },
    deep: { target_leads: 50, post_limit: 80, per_post: 40 },
    exhaustive: { target_leads: 0, post_limit: 100, per_post: 50 },
  };
  const engines = { local: "本地规则", manual: "人工核实" };
  const sourceList = $("cmInputs");
  const pageSize = 40;
  let job = null, history = [], modelReady = false, maxParallel = 8, editing = false, creating = false;
  let entryMode = "auto";
  let autoSelectionInit = false;
  let showAllWindows = false;
  const selectedWindows = new Map();
  let tab = "accepted", page = 1, items = [], evidence = null;
  let session = 0, refreshId = 0, timer, searchTimer;
  const profileName = id => {
    const p = state.profiles?.find(item => item.id === id);
    return p ? `#${profileSeq(id)} ${p.name}` : id;
  };
  const isSalesModuleProfile = p => typeof profileModulesOf === "function" && profileModulesOf(p).includes("sales");
  function inferPlatform(p) {
    const plats = String(p.social_platform || "").toLowerCase();
    for (const key of ["douyin", "linkedin", "instagram", "youtube", "tiktok"]) {
      if (plats.split(",").map(s => s.trim()).includes(key)) return key;
    }
    const hay = `${p.name || ""} ${p.group_name || ""} ${p.notes || ""} ${(p.tags || []).join(" ")}`.toLowerCase();
    if (/douyin|抖音/.test(hay)) return "douyin";
    if (/linkedin|领英/.test(hay)) return "linkedin";
    if (/instagram|\bins\b/.test(hay)) return "instagram";
    if (/youtube|油管|\byt\b/.test(hay)) return "youtube";
    return "tiktok";
  }
  function discoveryTier(p) {
    const hay = `${p.name || ""} ${p.group_name || ""} ${p.notes || ""} ${(p.tags || []).join(" ")}`.toLowerCase();
    if (/tiktok|douyin|抖音|linkedin|领英|instagram|youtube|油管/.test(hay)) return 0;
    if (p.group_id === "grp_preset_ai_web" ||
        /deepseek|perplexity|grok|chatgpt|claude|gemini|gmail|邮箱|接码|amazon|shopify|shopee|poco|静默巡检|cli-hn|cli-bilibili|cli-amazon|cli-xhs|discord|telegram|reddit|pinterest|facebook|^x\s*·/.test(hay)) {
      return 2;
    }
    return 1;
  }
  const options = choices => Object.entries(choices)
    .map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("");
  const post = (url, data = {}) => api(url, { method: "POST", body: JSON.stringify(data) });
  const selected = (row, name) => row.querySelector("." + name);
  const error = (message = "") => {
    $("cmError").hidden = !message;
    $("cmError").textContent = message;
    if (message) $("cmError").scrollIntoView({ block: "nearest" });
  };
  const line = (value, title = value) => `<span class="cm-clip" title="${esc(title)}" translate="no">${esc(value)}</span>`;
  function link(url, label) {
    return /^https?:\/\//i.test(url) ? `<a href="${esc(url)}" rel="noopener noreferrer" target="_blank">${esc(label)}${icon("arrow-up-right")}</a>` : "";
  }

  function eligibleProfiles() {
    return (state.profiles || []).filter(p => !p.store_guard_enabled)
      .toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
  }

  function sortedDiscoveryProfiles() {
    const all = eligibleProfiles();
    const list = showAllWindows ? all : all.filter(isSalesModuleProfile);
    return list.toSorted((a, b) => {
      const sd = Number(isSalesModuleProfile(b)) - Number(isSalesModuleProfile(a));
      if (sd !== 0) return sd;
      const td = discoveryTier(a) - discoveryTier(b);
      if (td !== 0) return td;
      const pd = Number(Boolean(b.proxy_id)) - Number(Boolean(a.proxy_id));
      if (pd !== 0) return pd;
      const rd = Number(b.status === "running") - Number(a.status === "running");
      if (rd !== 0) return rd;
      return profileSeq(a.id) - profileSeq(b.id);
    });
  }

  function updateSelectedWinSummary(profiles, allCount) {
    const count = selectedWindows.size;
    const total = profiles.length;
    $("cmSelectedWinCount").textContent = !total
      ? (allCount ? "暂无「销售与获客」窗口" : "暂无可用窗口")
      : count ? `已选 ${count} 个窗口并行开发` : "请勾选 1 至 " + Math.min(maxParallel, total) + " 个窗口";
    $("cmSelectAllWin").hidden = !total;
    if (total) {
      $("cmSelectAllWin").textContent = count >= Math.min(maxParallel, total) ? "取消全选" : "全选";
    }
    const toggleBtn = $("cmToggleAllWin");
    if (toggleBtn) {
      const salesCount = eligibleProfiles().filter(isSalesModuleProfile).length;
      toggleBtn.hidden = !allCount || (salesCount === allCount && !showAllWindows);
      toggleBtn.textContent = showAllWindows ? "仅看销售与获客" : `显示全部窗口 (${allCount})`;
    }
  }

  function renderAutoWindows() {
    const box = $("cmAutoWindows");
    if (!box) return;
    const allEligible = eligibleProfiles();
    const profiles = sortedDiscoveryProfiles();
    for (const id of [...selectedWindows.keys()]) {
      if (!profiles.some(p => p.id === id)) selectedWindows.delete(id);
    }
    if (!autoSelectionInit && !selectedWindows.size && profiles.length) {
      const salesList = profiles.filter(isSalesModuleProfile);
      const tier0 = profiles.filter(p => discoveryTier(p) === 0);
      const tier1 = profiles.filter(p => discoveryTier(p) === 1);
      const pool = salesList.length ? salesList : (tier0.length ? tier0 : tier1);
      for (const p of pool.slice(0, Math.min(3, maxParallel))) {
        selectedWindows.set(p.id, inferPlatform(p));
      }
      autoSelectionInit = true;
    }
    if (!profiles.length) {
      if (!showAllWindows && allEligible.length) {
        box.innerHTML = `<div class="cm-win-empty">
          <span>还没有勾选「销售与获客」模块的窗口。在基础环境新建或编辑窗口时勾选「销售与获客」，即可显示在这里。</span>
          <div class="cm-line">
            <button type="button" class="btn small primary" data-cm-create-sales-win="1">创建获客窗口</button>
            <button type="button" class="btn small" data-cm-show-all-win="1">临时显示全部窗口</button>
          </div>
        </div>`;
      } else {
        box.innerHTML = `<div class="cm-win-empty">
          <span>还没有可用于社媒开发浏览的指纹窗口，请先创建窗口或改用导入模式。</span>
          <div class="cm-line">
            <button type="button" class="btn small primary" data-cm-create-sales-win="1">创建获客窗口</button>
            <button type="button" class="btn small" data-cm-goto-manual="1">去指定链接 / 导入</button>
          </div>
        </div>`;
      }
      updateSelectedWinSummary(profiles, allEligible.length);
      return;
    }
    box.innerHTML = profiles.map(p => {
      const checked = selectedWindows.has(p.id);
      const running = p.status === "running";
      const hasProxy = Boolean(p.proxy_id);
      const stateText = running ? (hasProxy ? "运行中 · 已绑代理" : "运行中") : (hasProxy ? "未启动 · 已绑代理" : "未启动");
      return `<div class="cm-win-card" data-win-id="${esc(p.id)}" data-selected="${checked}">
        <input type="checkbox" aria-label="${esc(profileName(p.id))}" ${checked ? "checked" : ""}>
        <div class="cm-win-info">
          <span class="cm-win-name" title="${esc(profileName(p.id))}" translate="no">${esc(profileName(p.id))}</span>
          <span class="cm-win-state" data-running="${running}">${stateText}</span>
        </div>
        <select class="select cm-win-platform" aria-label="${esc(profileName(p.id))} 目标平台">${options(names)}</select>
      </div>`;
    }).join("");
    for (const card of box.querySelectorAll(".cm-win-card")) {
      const pid = card.dataset.winId;
      const p = profiles.find(x => x.id === pid);
      const sel = card.querySelector(".cm-win-platform");
      sel.value = selectedWindows.get(pid) || (p ? inferPlatform(p) : "tiktok");
    }
    updateSelectedWinSummary(profiles, allEligible.length);
  }

  function syncProfiles() {
    const profiles = eligibleProfiles();
    const list = `<option value="">${profiles.length ? "选择浏览器窗口" : "暂无可用窗口"}</option>` +
      profiles.map(p => `<option value="${esc(p.id)}">${esc(profileName(p.id))}${p.status === "running" ? " · 运行中" : ""}</option>`).join("");
    for (const select of sourceList.querySelectorAll(".cm-profile")) {
      if (select._options === list) continue;
      const current = select.value;
      select.innerHTML = select._options = list;
      if (profiles.some(p => p.id === current)) select.value = current;
      else if (current) selected(select.closest(".cm-source"), "cm-tab").replaceChildren();
    }
    renderAutoWindows();
  }

  async function readTabs(row) {
    const pid = selected(row, "cm-profile").value, select = selected(row, "cm-tab");
    select.innerHTML = `<option value="">${pid ? "正在读取…" : "请先选择窗口"}</option>`;
    if (!pid) return;
    const request = select._request = Symbol();
    try {
      const pages = await api(base + "/tabs?profile_id=" + encodeURIComponent(pid));
      if (request !== select._request || pid !== selected(row, "cm-profile").value) return;
      select.innerHTML = `<option value="">${pages.length ? "选择原帖或视频" : "请在所选窗口打开作品"}</option>` +
        pages.map(p => `<option value="${esc(p.target_id)}" data-url="${esc(p.url)}">${esc(p.title)}</option>`).join("");
    } catch (e) {
      if (request === select._request) select.innerHTML = `<option value="">${esc(e.message)}</option>`;
    }
  }

  async function configure(row) {
    const kind = selected(row, "cm-kind").value;
    for (const field of row.querySelectorAll("[data-cm-for]")) field.hidden = !field.dataset.cmFor.split(" ").includes(kind);
    if (kind === "tab") await readTabs(row);
    if (kind === "scraper") {
      const select = selected(row, "cm-scraper");
      select.innerHTML = '<option value="">读取采集任务…</option>';
      try {
        const data = await api("/sales-ops/overview?view=import");
        const jobs = data.scraper_jobs.filter(j => j.record_count);
        select.innerHTML = `<option value="">${jobs.length ? "选择包含评论的采集任务" : "没有可用的采集记录"}</option>` +
          jobs.map(j => `<option value="${esc(j.id)}">${esc(j.name)} · ${j.record_count} 条</option>`).join("");
      } catch (e) {
        select.innerHTML = `<option value="">${esc(e.message)}</option>`;
      }
    }
  }

  function addSource() {
    if (sourceList.children.length >= 48) return toast("单个任务最多 48 个来源", true);
    const row = document.createElement("div");
    row.className = "cm-source";
    row.innerHTML = `
      <div class="cm-line">
        <select class="select cm-kind" aria-label="来源类型">${options(sourceKinds)}</select>
        <select class="select cm-platform" aria-label="来源平台" data-cm-for="keyword import">${options(names)}</select>
        <select class="select cm-profile" aria-label="采集窗口" data-cm-for="url keyword tab"></select>
        <button type="button" class="btn icon small ghost cm-remove" title="移除来源" aria-label="移除来源">${icon("x")}</button>
      </div>
      <div data-cm-for="url">
        <textarea class="input cm-urls" aria-label="帖子、视频或主页链接" rows="2" placeholder="粘贴帖子、视频或主页链接，每行一个"></textarea>
        <small class="cm-note">LinkedIn · 抖音 · TikTok · Instagram · YouTube</small>
      </div>
      <input class="input cm-query" data-cm-for="keyword" aria-label="产品关键词" placeholder="例如 custom gift boxes" maxlength="160">
      <div class="cm-line" data-cm-for="tab">
        <select class="select cm-tab" aria-label="选择标签页"></select>
        <button class="btn icon cm-reload" type="button" aria-label="重新读取标签页">${icon("refresh")}</button>
      </div>
      <p class="cm-note" data-cm-for="tab">仅读取这个标签页中已加载的评论，不滚动或切换页面。</p>
      <div data-cm-for="import" class="cm-import">
        <textarea class="input cm-content" aria-label="评论内容" rows="3" placeholder="每行一条，用户名和评论用 | 或制表符分隔&#10;@alex | How much for 500 units?"></textarea>
        <small class="cm-note">CSV · <span>评论用户</span> (author), <span>评论原文</span> (text), <span>用户主页</span> (profile_url), <span>原帖</span> (post_url)</small>
        <div class="cm-line">
          <label class="btn small">${icon("import")}选择 CSV / JSON<input type="file" class="cm-file" accept=".csv,.json,.tsv,.txt" hidden></label>
          <input class="input cm-original" aria-label="原帖链接" placeholder="原帖链接（文件内已包含时留空）" maxlength="2048">
        </div>
        <input class="input cm-context" aria-label="原帖摘要" placeholder="原帖摘要（选填，帮助 AI 理解评论）" maxlength="600">
      </div>
      <select class="select cm-scraper" data-cm-for="scraper" aria-label="评论采集任务"></select>
    `;
    sourceList.append(row);
    syncProfiles();
    configure(row);
    selected(row, "cm-kind").onchange = () => configure(row);
    selected(row, "cm-profile").onchange = () => { if (selected(row, "cm-kind").value === "tab") readTabs(row); };
    selected(row, "cm-reload").onclick = () => readTabs(row);
    selected(row, "cm-remove").onclick = () => row.remove();
    selected(row, "cm-file").onchange = async e => {
      const file = e.target.files[0];
      if (!file) return;
      try {
        if (file.size > 5 * 1024 * 1024) throw new Error("请选择不超过 5 MB 的文件");
        const content = await file.text();
        if (content.includes("\uFFFD")) throw new Error("请将文件另存为 UTF-8 编码后导入");
        selected(row, "cm-content").value = content;
        row.dataset.title = file.name.slice(0, 120);
      } catch (err) { toast(err.message, true); }
      finally { e.target.value = ""; }
    };
    return row;
  }

  function parseSource(row) {
    const get = k => selected(row, "cm-" + k).value.trim();
    const kind = get("kind"), channel = get("platform"), profile_id = get("profile");
    if (kind === "import") {
      const content = get("content");
      if (!content) throw new Error("请粘贴评论或选择文件");
      return [{ kind, channel, content, context: get("context"), url: get("original"), title: row.dataset.title || "" }];
    }
    if (kind === "scraper") {
      if (!get("scraper")) throw new Error("请选择含有评论的采集任务");
      return [{ kind, job_id: get("scraper") }];
    }
    if (!profile_id) throw new Error("请为每个网页来源选择浏览器窗口");
    if (kind === "keyword") {
      if (!get("query")) throw new Error("请填写产品关键词");
      return [{ kind, profile_id, channel, query: get("query") }];
    }
    if (kind === "tab") {
      const option = selected(row, "cm-tab").selectedOptions[0];
      if (!option?.value) throw new Error("请选择要读取的标签页");
      return [{ kind, profile_id, target_id: option.value, title: option.textContent, url: option.dataset.url }];
    }
    if (!get("urls")) throw new Error("请填写作品或主页链接");
    return [...new Set(get("urls").split(/\r?\n/).map(s => s.trim()).filter(Boolean))]
      .map(url => ({ kind, profile_id, url }));
  }

  function syncEntryMode() {
    for (const button of $("cmEntryMode").children) {
      const active = button.dataset.cmEntry === entryMode;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    }
    for (const node of $("cmForm").querySelectorAll("[data-cm-entry-only]")) {
      node.hidden = node.dataset.cmEntryOnly !== entryMode;
    }
  }

  function modeHelp() {
    $("cmModelNote").textContent = $("cmMode").value === "ai"
      ? modelReady ? "AI 将自动拆解搜索词并同时判断发帖人与评论区买家，按当前 API 配置计费。"
        : "尚未检测到模型配置，请先在 AI 中控设置模型和 API Key，或切换本地规则。"
      : "本地规则仅按显性采购/询价词匹配，识别下游商家画像建议开启 AI 模型。不会调用模型 API。";
  }

  function compose() {
    if (!editing) scroll.scrollTop = 0;
    editing = true;
    stopRefresh();
    error();
    $("cmWorkspace").hidden = $("cmNew").hidden = true;
    $("cmStart").hidden = false;
    $("cmCancel").hidden = !job;
    if (!sourceList.childElementCount) {
      $("cmForm").reset();
      $("cmMode").value = modelReady ? "ai" : "local";
      $("cmBrief").value = "";
      autoSelectionInit = false;
      selectedWindows.clear();
      addSource();
    }
    syncEntryMode();
    syncProfiles();
    modeHelp();
    renderHistory();
  }

  $("cmEntryMode").onclick = e => {
    const btn = e.target.closest("[data-cm-entry]");
    if (!btn || btn.dataset.cmEntry === entryMode) return;
    entryMode = btn.dataset.cmEntry;
    error();
    syncEntryMode();
  };
  async function openSalesWindowModal() {
    await openProfileModal();
    if (typeof renderModuleCheckboxes === "function") {
      renderModuleCheckboxes("fModule", ["sales"]);
    }
  }

  $("cmAutoWindows").onclick = e => {
    if (e.target.closest("[data-cm-create-sales-win]")) {
      openSalesWindowModal();
      return;
    }
    if (e.target.closest("[data-cm-show-all-win]")) {
      showAllWindows = true;
      autoSelectionInit = false;
      renderAutoWindows();
      return;
    }
    if (e.target.closest("[data-cm-goto-manual]")) {
      entryMode = "manual";
      syncEntryMode();
      return;
    }
    if (e.target.closest("select")) return;
    const card = e.target.closest(".cm-win-card");
    if (!card) return;
    const pid = card.dataset.winId;
    const cb = card.querySelector('input[type="checkbox"]');
    const sel = card.querySelector(".cm-win-platform");
    const want = e.target === cb ? cb.checked : !selectedWindows.has(pid);
    if (want) {
      if (selectedWindows.size >= maxParallel) {
        cb.checked = false;
        return toast(`单次最多同时勾选 ${maxParallel} 个窗口`, true);
      }
      selectedWindows.set(pid, sel.value);
    } else {
      selectedWindows.delete(pid);
    }
    cb.checked = want;
    card.dataset.selected = String(want);
    updateSelectedWinSummary(sortedDiscoveryProfiles(), eligibleProfiles().length);
  };
  $("cmToggleAllWin").onclick = () => {
    showAllWindows = !showAllWindows;
    autoSelectionInit = false;
    renderAutoWindows();
  };
  $("cmAutoWindows").onchange = e => {
    const sel = e.target.closest(".cm-win-platform");
    if (!sel) return;
    const card = sel.closest(".cm-win-card");
    const pid = card.dataset.winId;
    if (selectedWindows.has(pid)) selectedWindows.set(pid, sel.value);
  };
  $("cmSelectAllWin").onclick = () => {
    const profiles = sortedDiscoveryProfiles();
    const limit = Math.min(maxParallel, profiles.length);
    if (selectedWindows.size >= limit) {
      selectedWindows.clear();
    } else {
      selectedWindows.clear();
      const nonOther = profiles.filter(p => isSalesModuleProfile(p) || discoveryTier(p) < 2);
      const pool = nonOther.length ? nonOther : profiles;
      for (const p of pool.slice(0, limit)) {
        const card = $("cmAutoWindows").querySelector(`[data-win-id="${CSS.escape(p.id)}"]`);
        const ch = card?.querySelector(".cm-win-platform")?.value || inferPlatform(p);
        selectedWindows.set(p.id, ch);
      }
    }
    renderAutoWindows();
  };
  $("cmWindow").onclick = $("cmWindowManual").onclick = () => openSalesWindowModal();
  $("cmMode").onchange = modeHelp;
  $("cmAdd").onclick = () => addSource()?.querySelector("select")?.focus();
  $("cmNew").onclick = compose;
  $("cmCancel").onclick = () => selectJob(job.id);
  $("cmForm").onsubmit = async e => {
    e.preventDefault();
    if (creating) return;
    error();
    creating = $("cmRun").disabled = true;
    try {
      let payload;
      const brief = $("cmBrief").value.trim();
      const name = $("cmName").value.trim();
      const mode = $("cmMode").value;
      const scope = $("cmScope").value;
      const pace = $("cmPace").value;
      if (entryMode === "auto") {
        const seed_queries = $("cmSeedQueries").value.trim();
        if (!brief && !seed_queries) throw new Error("请先填写产品和目标客户，AI 才能为你自动搜索开发");
        if (!selectedWindows.size) throw new Error("请至少勾选 1 个执行窗口");
        const sources = [...selectedWindows.entries()].map(([profile_id, channel]) => ({
          kind: "auto", profile_id, channel,
        }));
        const preset = scalePresets[$("cmScale").value] || scalePresets.standard;
        payload = {
          name, brief, mode, scope, pace, seed_queries,
          parallel: Math.min(maxParallel, Math.max(1, sources.length)),
          per_post: preset.per_post,
          post_limit: preset.post_limit,
          target_leads: preset.target_leads,
          sources,
        };
      } else {
        const sources = [...sourceList.children].flatMap(parseSource);
        if (!sources.length || sources.length > 48) throw new Error("每次可添加 1 至 48 个来源，多个链接按行计数");
        payload = {
          name, brief, mode, scope, pace,
          parallel: Number($("cmParallel").value),
          per_post: Number($("cmPerPost").value),
          post_limit: Number($("cmPostLimit").value),
          target_leads: 0,
          sources,
        };
      }
      const result = await post(base + "/jobs", payload);
      sourceList.replaceChildren();
      autoSelectionInit = false;
      // The POST may finish after the user switches workspaces. Remember the
      // task now, and let refresh() wait for the page to be visible again.
      history = [result, ...history.filter(h => h.id !== result.id)];
      selectJob(result.id, result);
    } catch (err) { error(err.message); }
    finally { creating = $("cmRun").disabled = false; }
  };

  const controls = { running: ["pause", "暂停"], paused: ["resume", "继续"], failed: ["retry", "重试失败来源"] };

  function renderTaskBar() {
    const bar = $("cmTaskBar");
    if (!bar) return;
    if (!history.length) {
      bar.hidden = true;
      bar.replaceChildren();
      return;
    }
    bar.hidden = false;
    // Show running tasks first, then most recent tasks (up to 7 quick tabs).
    const running = history.filter(h => h.status === "running");
    const others = history.filter(h => h.status !== "running");
    const visible = [...running, ...others].slice(0, 7);
    if (!editing && job && !visible.some(h => h.id === job.id)) visible[visible.length - 1] = job;
    const tabs = visible.map(item => {
      const active = !editing && job?.id === item.id;
      const accepted = item.summary?.accepted ?? item.accepted ?? 0;
      const meta = item.status === "running" ? "进行中"
        : item.status === "failed" ? "需重试"
        : item.status === "paused" ? "已暂停"
        : accepted ? `${accepted} 位` : "已完成";
      return `<button type="button" class="cm-task-tab" data-cm-task="${esc(item.id)}" aria-pressed="${active}" title="${esc(item.name)}">
        <span class="cm-task-dot" data-status="${esc(item.status)}"></span>
        <span class="cm-task-name-txt" translate="no">${esc(item.name)}</span>
        <span class="cm-task-meta">${esc(meta)}</span>
      </button>`;
    }).join("");
    bar.innerHTML = `<button type="button" class="cm-task-tab cm-task-tab-new" data-cm-task="__new__" aria-pressed="${editing}">
      <svg class="i" aria-hidden="true"><use href="#i-plus"/></svg><span>新建任务</span>
    </button><span class="cm-task-tab-sep" aria-hidden="true"></span>${tabs}`;
  }

  function renderHistory() {
    $("cmHistory").hidden = history.length <= 1;
    $("cmHistory").innerHTML = '<option disabled value="">历史任务</option>' + history.map(item =>
      `<option translate="no" value="${esc(item.id)}">${esc(fmtTime(item.created_at))} · ${esc(item.name)}</option>`).join("");
    $("cmHistory").value = editing ? "" : job?.id || "";
    renderTaskBar();
  }

  $("cmTaskBar")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-cm-task]");
    if (!btn) return;
    const id = btn.dataset.cmTask;
    if (id === "__new__") {
      if (!editing) compose();
      return;
    }
    if (editing || job?.id !== id) selectJob(id);
  });

  // Compact source summary. Respect a deliberate toggle even while the task is polling.
  let sourceChoice = null;
  const scroll = root.querySelector(".scroll");
  const results = root.querySelector(".cm-results");
  // Account for wrapped filters and translated controls above the sticky table header.
  new ResizeObserver(([entry]) => {
    results.style.setProperty("--cm-tools-height", entry.target.offsetHeight + "px");
  }).observe(root.querySelector(".cm-tools"));
  const drafts = new Map();
  const intents = ["发帖求购", "潜在商家", "询价", "订单咨询", "定制需求", "批量采购", "询起订量", "购买渠道", "交付咨询", "其他购买需求", "人工确认"];

  function paint(id, markup) {
    const node = $(id);
    if (node._rendered !== markup) node.innerHTML = node._rendered = markup;
  }

  function platform(channel) {
    const meta = Object.hasOwn(SOCIAL_META, channel) && SOCIAL_META[channel];
    return meta ? `<span aria-hidden="true" class="cm-brand" style="background:${meta.color}">${brandIcon(meta.icon)}</span>` : "";
  }

  function sourceTag(r) {
    const isAuthor = r.item_type === "post_author";
    return `<span class="cm-source-tag" data-kind="${isAuthor ? "post_author" : "comment"}">${isAuthor ? "发帖人" : "评论区"}</span>`;
  }

  function author(r) {
    const handle = r.handle && r.handle !== r.name ? ` · ${esc(r.handle)}` : "";
    const kind = r.item_type === "post_author" ? "发帖人" : "评论区";
    return `<div class="cm-author">
      ${platform(r.channel)}
      <div class="cm-author-body"><span class="cm-clip cm-author-name" title="${esc(r.name)}" translate="no">${esc(r.name)}</span><small><span>${esc(names[r.channel] || r.channel)}</span><span class="cm-source-tag" data-kind="${r.item_type === "post_author" ? "post_author" : "comment"}">${kind}</span><span class="cm-clip" translate="no">${handle}</span></small></div>
    </div>`;
  }

  function badge(r) {
    const tone = r.state === "accepted" ? "accepted" : r.state;
    return `<span class="cm-badge" data-tone="${esc(tone)}">${esc(r.intent)}</span>`;
  }

  function renderSources() {
    const rows = job.sources;
    const expanded = sourceChoice ?? false;
    $("cmToggleSources").setAttribute("aria-expanded", String(expanded));
    $("cmSourceCount").textContent = `${rows.filter(s => s.status === "completed").length} / ${rows.length}`;
    paint("cmPlatforms", [...new Set(rows.map(s => s.channel))].map(platform).join(""));
    $("cmProgress").hidden = !expanded;
    if (!expanded) return;
    paint("cmProgress", rows.map(s => {
      const discover = ["profile", "keyword"].includes(s.kind);
      const isPaused = job.status === "paused" && s.status === "queued";
      const desc = isPaused ? "已暂停" : s.status === "running" && !s.total ? "读取中" : status[s.status];
      const label = s.kind === "scraper" ? "采集任务" : names[s.channel] || "导入";
      const count = discover ? `${s.seen} 个作品` : s.total ? `${s.analyzed} / ${s.total}` : s.duplicates ? "全部重复" : "";
      const title = s.kind === "import" && s.url ? s.url : s.title;
      const progress = s.status === "completed" ? 100 : s.total ? Math.floor(s.analyzed / s.total * 100) : 0;
      return `<div class="cm-progress" data-status="${s.status}">
        <span class="cm-platform-name">${platform(s.channel)}<span>${esc(label)}</span></span>
        ${s.kind === "keyword" ? `<span class="cm-clip"><span>关键词</span> · <span translate="no">${esc(title)}</span></span>` :
          s.kind === "import" && /^导入 \d+ 条评论$/.test(title) ? `<span>${s.seen} 条评论</span>` : line(title)}
        ${s.profile_id ? line(profileName(s.profile_id)) : `<span>${s.kind === "scraper" ? "已有记录" : "本地导入"}</span>`}
        <progress max="100" value="${progress}" aria-label="${esc(title)}"></progress>
        <span class="cm-count">${count}</span><span class="cm-status">${desc}</span>
        ${s.error ? `<span class="cm-why"><span>${esc(s.error)}</span>${s.profile_id ? `<button type="button" class="cm-link-btn cm-open-win" data-cm-open-win="${esc(s.profile_id)}" data-cm-open-url="${esc(s.url || "")}">${icon("window")}<span>打开窗口登录</span></button>` : ""}${link(s.url, "查看来源")}</span>` : ""}
      </div>`;
    }).join(""));
  }
  async function openWindowForLogin(btn) {
    if (!btn || btn.disabled) return;
    const pid = btn.dataset.cmOpenWin;
    const url = btn.dataset.cmOpenUrl || "";
    btn.disabled = true;
    try {
      await api(`/profiles/${encodeURIComponent(pid)}/launch`, { method: "POST", body: JSON.stringify({ background: false }) });
      if (/^https:\/\//i.test(url)) {
        try {
          await api(`/profiles/${encodeURIComponent(pid)}/pages`, { method: "POST", body: JSON.stringify({ url }) });
        } catch (_) {}
      }
      toast("已唤起窗口，登录或完成验证后点「重试失败来源」即可继续");
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  }
  $("cmProgress").onclick = e => openWindowForLogin(e.target.closest(".cm-open-win"));
  $("cmToggleSources").onclick = () => {
    sourceChoice = $("cmProgress").hidden;
    renderSources();
  };

  /* ---------- AI 找客现场：窗口实况 · 搜索计划 · AI 动态 · 转化漏斗 ---------- */
  const stageText = { searching: "搜索中", scroll: "浏览中", opening: "打开帖子", reading: "读取中", judging: "AI 判定", cooldown: "拟人停顿" };
  const feedIcons = {
    plan: "brain", search: "search", found: "list", open: "window", read: "eye", judge: "brain",
    lead: "check", goal: "bolt", done: "check", error: "x", control: "clock",
  };
  let live = null, lastEventId = 0, frameTimer = 0;
  const frames = new Map();
  const framesInflight = new Set();
  const isRunning = () => Boolean(job) && (job.status === "running" || (job.sources || []).some(s => s.status === "running"));
  const clock = iso => {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString([], { hour12: false });
  };

  function windowCaption(w) {
    const cur = w.current;
    if (cur) {
      const where = names[cur.channel] || cur.channel || "";
      if (cur.kind === "keyword" || cur.kind === "profile") {
        if (cur.stage === "cooldown") return "拟人停顿，准备下一组搜索词";
        const what = cur.kind === "keyword" ? `「${cur.title}」` : "主页作品";
        return `正在 ${where} 搜索${what}` + (cur.found ? ` · 已找到 ${cur.found} 个帖子` : "");
      }
      if (cur.stage === "judging") return "AI 正在判定读到的发帖人和评论";
      if (cur.stage === "cooldown") return "拟人停顿中，准备打开下一帖";
      if (cur.stage === "opening") return `正在打开 ${where} 帖子`;
      return "正在读取发帖人与评论区" + (cur.found ? ` · 已读到 ${cur.found} 条` : "");
    }
    if (w.last_error && job.status !== "completed") return w.last_error.error || "此窗口需要处理";
    if (job.status === "running") return "排队中，等待下一个搜索任务";
    if (job.status === "paused") return "任务已暂停";
    return "任务已结束，窗口空闲";
  }

  function renderLiveWindows() {
    const box = $("cmLiveWindows");
    const wins = live?.windows || [];
    if (!wins.length) {
      box.dataset.key = "";
      paint("cmLiveWindows", `<div class="cm-live-empty">${icon("window")}<span>${
        job.status === "running" && live === null ? "正在连接任务现场…" : "本任务使用导入数据，没有派出浏览器窗口，直接查看下方线索即可"
      }</span></div>`);
      return;
    }
    const key = wins.map(w => w.profile_id).join("|");
    if (box.dataset.key !== key) {
      box.dataset.key = key;
      box._rendered = null;
      box.innerHTML = wins.map(w => `<article class="cm-tile" data-pid="${esc(w.profile_id)}">
        <header><span class="cm-tile-brand"></span><span class="cm-tile-name cm-clip" translate="no"></span><span class="cm-stage"></span></header>
        <button type="button" class="cm-screen" data-cm-focus="${esc(w.profile_id)}" title="在前台打开这个窗口">
          <img alt="" hidden><span class="cm-screen-empty"></span><span class="cm-rec" hidden>LIVE</span>
          <span class="cm-caption"></span>
        </button>
        <footer><span class="cm-tile-stats cm-clip"></span><span class="cm-tile-act"></span></footer>
      </article>`).join("");
    }
    for (const w of wins) {
      const tile = box.querySelector(`[data-pid="${CSS.escape(w.profile_id)}"]`);
      if (!tile) continue;
      const cur = w.current;
      const err = !cur && w.last_error && job.status !== "completed" ? w.last_error : null;
      const prof = state.profiles?.find(p => p.id === w.profile_id);
      tile.dataset.state = cur ? (cur.stage || "busy") : err ? "error" : "idle";
      tile.querySelector(".cm-tile-brand").innerHTML = platform(cur?.channel || err?.channel || "");
      tile.querySelector(".cm-tile-name").textContent = profileName(w.profile_id);
      tile.querySelector(".cm-stage").textContent = cur ? (stageText[cur.stage] || "运行中") :
        err ? "需处理" : job.status === "running" ? "排队" : "空闲";
      tile.querySelector(".cm-caption").textContent = windowCaption(w);
      const statsHtml = [
        w.queries ? `搜索词 ${w.queries}` : "", w.posts ? `已读 ${w.posts_done}/${w.posts} 帖` : "", `录入 ${w.leads} 位`,
      ].filter(Boolean).map(t => `<span>${esc(t)}</span>`).join("<i> · </i>");
      const statsEl = tile.querySelector(".cm-tile-stats");
      if (statsEl.dataset.html !== statsHtml) {
        statsEl.dataset.html = statsHtml;
        statsEl.innerHTML = statsHtml;
      }
      tile.querySelector(".cm-tile-act").innerHTML = err
        ? `<button type="button" class="cm-link-btn cm-open-win" data-cm-open-win="${esc(w.profile_id)}" data-cm-open-url="${esc(err.url || "")}">${icon("window")}<span>打开窗口登录</span></button>`
        : "";
      const shot = frames.get(w.profile_id);
      const img = tile.querySelector("img");
      const empty = tile.querySelector(".cm-screen-empty");
      if (shot?.image) {
        if (img.getAttribute("src") !== shot.image) img.src = shot.image;
        img.hidden = false;
        empty.textContent = "";
      } else {
        img.hidden = true;
        empty.textContent = prof?.status === "running" ? "正在连接窗口画面…" : "窗口未启动，轮到它时会自动在后台打开";
      }
      tile.querySelector(".cm-rec").hidden = !(cur && shot?.live && isRunning());
    }
  }

  function renderPlan() {
    const planned = Array.isArray(job.planned_queries) ? job.planned_queries : [];
    const rows = live?.plan?.length ? live.plan : planned.map(q => ({
      query: q.query, channel: q.channel, profile_id: "", status: "queued", posts: 0, posts_done: 0, leads: 0, found: 0,
    }));
    $("cmPlan").hidden = !rows.length;
    if (!rows.length) return paint("cmQueries", "");
    paint("cmQueries", rows.map((r, i) => {
      const st = r.status === "running" ? "进行中" : r.status === "failed" ? "失败" :
        r.status === "completed" ? (r.found || r.posts ? "已完成" : "已跳过") : job.status === "paused" ? "已暂停" : "排队";
      const parts = r.status === "failed" ? [r.error || ""] : [
        r.posts ? `找到 ${r.posts} 帖` : r.status === "running" && r.found ? `已找到 ${r.found} 帖` : "",
        r.posts ? `已读 ${r.posts_done}/${r.posts}` : "", r.leads ? `线索 ${r.leads}` : "",
      ].filter(Boolean);
      const detail = parts.join(" · ");
      return `<div class="cm-plan-row" data-status="${esc(r.status)}">
        <span class="cm-plan-idx">${i + 1}</span>${platform(r.channel)}
        <span class="cm-plan-q cm-clip" translate="no" title="${esc(r.query)}">${esc(r.query)}</span>
        <span class="cm-plan-win cm-clip" translate="no">${r.profile_id ? esc(profileName(r.profile_id)) : ""}</span>
        <span class="cm-plan-detail cm-clip" title="${esc(detail)}">${parts.map(t => `<span>${esc(t)}</span>`).join("<i> · </i>")}</span>
        <span class="cm-plan-state">${st}</span>
      </div>`;
    }).join(""));
  }

  function feedItem(ev) {
    const who = ev.profile_id ? profileName(ev.profile_id) : "";
    const act = ev.kind === "lead" && ev.meta?.lead_id
      ? `<button type="button" class="cm-link-btn" data-cm-lead="${esc(ev.meta.lead_id)}">档案</button>` : "";
    return `<li data-kind="${esc(ev.kind)}"><span class="cm-feed-ico">${icon(feedIcons[ev.kind] || "clock")}</span>
      <div><p>${esc(ev.message)}</p><small>${esc(clock(ev.created_at))}${who ? ` · <span translate="no">${esc(who)}</span>` : ""}</small></div>${act}</li>`;
  }

  function renderFeed(events, reset) {
    const list = $("cmFeed");
    if (reset) list.innerHTML = "";
    if (events.length) {
      list.querySelector(".cm-feed-empty")?.remove();
      list.insertAdjacentHTML("afterbegin", events.slice().reverse().map(feedItem).join(""));
      while (list.children.length > 80) list.lastElementChild.remove();
    }
    if (!list.children.length) {
      list.innerHTML = `<li class="cm-feed-empty">${job.status === "running" ? "AI 正在启动，每一步动作都会实时出现在这里" : "这个任务没有记录过程动态"}</li>`;
    }
  }

  function funnelStep(key, label, value, sub, active) {
    return `<div class="cm-fstep cm-fstep-${key}"${active ? ' data-active="true"' : ""}>
      <span class="cm-fstep-label">${label}</span><strong>${value}</strong><small>${sub}</small></div>`;
  }

  function renderFunnel() {
    const s = job.summary;
    const f = live?.funnel;
    const stages = new Set((live?.windows || []).map(w => w.current?.kind === "keyword" ? "search" : w.current?.stage).filter(Boolean));
    const queries = f ? f.queries : (job.planned_queries || []).length;
    const steps = [
      queries ? funnelStep("queries", "搜索词", queries, "AI 拆词", stages.has("search")) : "",
      f?.posts ? funnelStep("posts", "浏览帖子", `${f.posts_done}/${f.posts}`, "窗口逐帖阅读", stages.has("reading") || stages.has("opening")) : "",
      funnelStep("items", "读到线索", f ? f.items : s.total, f?.authors ? `发帖人 ${f.authors}` : "发帖人 + 评论", false),
      funnelStep("analyzed", "AI 判定", s.analyzed, `待核实 ${s.review}`, stages.has("judging")),
      funnelStep("leads", "入客户表", s.accepted, `新录入 ${s.created} 位`, false),
      funnelStep("outreach", "待联系", f ? f.outreach : "–", "在客户表中跟进", false),
    ].filter(Boolean);
    paint("cmStats", `<div class="cm-sr" role="status"><span>已分析 ${s.analyzed} 条评论</span>
      <span>新录入 ${s.created} 人</span> <span>追加 ${s.appended} 条原评</span> <span>待核实</span> ${s.review}</div>
      <div class="cm-funnel" aria-hidden="true">${steps.join("")}</div>`);
  }

  function renderLive() {
    if (!job) return;
    renderFunnel();
    renderPlan();
    renderLiveWindows();
    const pill = $("cmLiveState");
    const running = isRunning();
    pill.dataset.live = String(running);
    pill.textContent = running ? "实时" : job.status === "paused" ? "已暂停" : job.status === "failed" ? "需处理" : "已结束";
    const count = live?.funnel?.leads ?? ((job.summary?.created || 0) + (job.summary?.appended || 0));
    $("cmOutreachCount").textContent = count;
    $("cmGoOutreach").disabled = !count;
  }

  async function refreshLive(id) {
    const jid = job.id;
    try {
      const data = await api(`${base}/jobs/${jid}/live?after=${lastEventId}`);
      if (id !== refreshId || job?.id !== jid) return;
      const reset = live === null;
      live = data;
      if (data.events.length) lastEventId = data.events[data.events.length - 1].id;
      renderFeed(data.events, reset);
    } catch (_) {
      if (id !== refreshId || job?.id !== jid) return;
      if (live === null) {
        live = false;
        renderFeed([], true);
      }
    }
    renderLive();
    scheduleFrames();
  }

  function liveInView() {
    const r = $("cmLive").getBoundingClientRect();
    const v = scroll.getBoundingClientRect();
    return r.bottom > v.top && r.top < v.bottom;
  }

  function scheduleFrames() {
    clearTimeout(frameTimer);
    if (!job || editing || state.page !== "sales-comments" || document.hidden || !live) return;
    const running = isRunning();
    if (liveInView()) {
      for (const w of live.windows || []) {
        if (!running && frames.has(w.profile_id)) continue;
        const prof = state.profiles?.find(p => p.id === w.profile_id);
        if (!w.current && prof && prof.status !== "running") continue;
        captureFrame(w.profile_id);
      }
    }
    if (running) frameTimer = setTimeout(scheduleFrames, 2400);
  }

  async function captureFrame(pid) {
    if (framesInflight.has(pid) || !job) return;
    framesInflight.add(pid);
    const jid = job.id;
    try {
      const res = await post(`${base}/jobs/${jid}/frames/${encodeURIComponent(pid)}`);
      if (job?.id !== jid) return;
      if (res.image) frames.set(pid, { image: res.image, live: res.live });
      else if (!res.running) frames.delete(pid);
      renderLiveWindows();
    } catch (_) {
      /* The window may be busy or closing; try again on the next tick. */
    } finally {
      framesInflight.delete(pid);
    }
  }

  async function focusWindow(pid) {
    const tid = live?.windows?.find(w => w.profile_id === pid)?.current?.target_id;
    try {
      await api(`/profiles/${encodeURIComponent(pid)}/launch`, { method: "POST", body: JSON.stringify({ background: false }) });
      if (tid) {
        await api(`/profiles/${encodeURIComponent(pid)}/pages/activate`, { method: "POST", body: JSON.stringify({ target_id: tid }) }).catch(() => {});
      }
    } catch (err) { toast(err.message, true); }
  }

  $("cmLiveWindows").onclick = e => {
    const login = e.target.closest(".cm-open-win");
    if (login) return openWindowForLogin(login);
    const screen = e.target.closest("[data-cm-focus]");
    if (screen) focusWindow(screen.dataset.cmFocus);
  };
  $("cmFeed").onclick = e => {
    const b = e.target.closest("[data-cm-lead]");
    if (b) window.openCommentCustomer(b.dataset.cmLead);
  };
  $("cmGoOutreach").onclick = () => {
    if (job?.id && typeof window.openLeadTableForJob === "function") {
      window.openLeadTableForJob(job.id, job.name);
    } else {
      window.openOutreachForLeads?.(live?.outreach_lead_ids || []);
    }
  };
  scroll.addEventListener("scroll", () => {
    if (live && !frameTimer && liveInView()) scheduleFrames();
  }, { passive: true });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) scheduleFrames(); });

  function renderJob() {
    const s = job.summary;
    const saving = job.status === "paused" && job.sources.some(row => row.status === "running");
    $("cmTitle").textContent = job.name;
    $("cmTitle").title = job.brief || job.name;
    $("cmStatus").hidden = $("cmToggleSources").hidden = false;
    $("cmStatus").dataset.status = job.status;
    $("cmStatus").textContent = saving ? "正在保存当前批次" : status[job.status];
    const dupes = s.duplicates + s.known;
    const mode = job.mode === "ai" ? "AI 判断" : "本地规则";
    const scopeTxt = scopeLabels[job.scope] || scopeLabels.both;
    const paceTxt = paceLabels[job.pace] || "";
    const goalTxt = job.target_leads ? `目标 ${job.target_leads} 位客户` : "";
    paint("cmMeta", `<span>${icon(job.mode === "ai" ? "brain" : "sliders")}<span>${mode}</span></span>
      <span>${esc(scopeTxt)}</span>
      <span>并行 ${job.parallel} 窗</span>
      ${paceTxt ? `<span>${esc(paceTxt)}</span>` : ""}
      ${goalTxt ? `<span>${esc(goalTxt)}</span>` : ""}
      <time>${esc(fmtTime(job.created_at))}</time>
      ${dupes ? `<span>重复 ${dupes} 条</span>` : ""}`);
    const control = controls[job.status];
    $("cmAction").hidden = !control;
    if (control) $("cmAction").textContent = control[1];
    renderSources();
    renderLive();
    const hIdx = history.findIndex(h => h.id === job.id);
    if (hIdx >= 0) history[hIdx] = { ...history[hIdx], status: job.status, summary: job.summary };
    renderTaskBar();
    for (const button of $("cmTabs").children) {
      button.querySelector("b").textContent = s[button.dataset.cmState];
    }
    syncTab();
  }

  function syncTab() {
    for (const button of $("cmTabs").children) {
      const active = tab === button.dataset.cmState;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    }
    $("cmIntent").hidden = tab !== "accepted";
  }

  function renderItems(result) {
    items = result.items;
    const accepted = tab === "accepted";
    const action = accepted ? "详情" : tab === "review" ? "核实" : "查看";
    const columns = ["潜在客户", "原帖 / 评论内容", "意向类型", accepted ? "录入理由" : "判断理由", "证据"];
    const rows = items.map((r, i) => `
      <tr data-cm-row="${i}">
        <td>${author(r)}</td>
        <td><span class="cm-quote" translate="no" dir="auto">${esc(r.text)}</span></td>
        <td>${badge(r)}</td>
        <td><span class="cm-explain">${esc(r.reason)}</span></td>
        <td><button type="button" class="cm-evidence-btn" data-cm-evidence="${i}" aria-label="${esc(r.name)} · ${action}"><span>${action}</span>${r.count > 1 ? `<b>×${r.count}</b>` : ""}${icon("right")}</button></td>
      </tr>`).join("");
    const filtered = hasFilters();
    const empty = filtered ? "当前筛选没有匹配的线索" :
      job.status === "running" ? "正在多窗口自动搜索并筛选潜在客户，结果会陆续显示" :
      job.status === "failed" ? "此分类暂无结果，请查看上方的来源提示" :
      accepted ? "还没有明确的潜在客户，可到「待核实」查看其他线索" :
      tab === "review" ? "没有需要核实的线索" : "没有已忽略的记录";
    paint("cmTable", `<table aria-label="本次客户开发结果">
      <colgroup><col><col><col><col><col></colgroup>
      <thead><tr>${columns.map(c => `<th scope="col">${c}</th>`).join("")}</tr></thead><tbody>${rows}</tbody>
      </table>${rows ? "" : `<div class="cm-empty">${icon(filtered ? "search" : "list")}<span>${empty}</span></div>`}`);
    $("cmTable").setAttribute("aria-busy", "false");
    if (evidence) markCurrentRow();
    $("cmFiltered").hidden = !filtered;
    paint("cmMatches", `<span>${accepted ? "客户表" : "线索数"}</span> <strong>${result.total}</strong>`);
    $("cmExport").disabled = !result.total;
    paint("cmHint", accepted ? "本次命中的潜在客户已自动同步到客户表。点「详情」核对原帖或原评，导出时每条证据一行。" :
      "这些线索未自动录入。点开详情，可填写理由并确认录入。");
    $("cmPager").hidden = result.total <= pageSize;
    $("cmPrev").disabled = page <= 1;
    $("cmNext").disabled = page * pageSize >= result.total;
    $("cmRange").textContent = `${page} / ${Math.max(1, Math.ceil(result.total / pageSize))}`;
  }

  function filters() {
    return new URLSearchParams({
      state: tab, q: $("cmSearch").value.trim(), channel: $("cmChannel").value,
      item_type: $("cmItemType").value,
      intent: tab === "accepted" ? $("cmIntent").value : "",
    });
  }

  function hasFilters() {
    return $("cmSearch").value.trim() || $("cmChannel").value || $("cmItemType").value || (tab === "accepted" && $("cmIntent").value);
  }

  function stopRefresh() {
    refreshId++;
    clearTimeout(timer);
    clearTimeout(searchTimer);
    clearTimeout(frameTimer);
    frameTimer = 0;
  }

  function pendingResults() {
    $("cmTable").setAttribute("aria-busy", "true");
    $("cmExport").disabled = $("cmNext").disabled = $("cmPrev").disabled = true;
  }

  async function refresh(initial) {
    stopRefresh();
    if (!job || editing || state.page !== "sales-comments") return;
    const id = refreshId;
    const path = base + "/jobs/" + job.id;
    try {
      const latest = initial || await api(path);
      if (id !== refreshId) return;
      if (job.status !== "failed" && latest.status === "failed") sourceChoice = null;
      job = latest;
      renderJob();
      const [result] = await Promise.all([
        api(`${path}/items?${filters()}&page=${page}&limit=${pageSize}`),
        refreshLive(id),
      ]);
      if (id !== refreshId) return;
      if (page > 1 && !result.items.length) {
        page = Math.max(1, Math.ceil(result.total / pageSize));
        return refresh(job);
      }
      error();
      renderItems(result);
      if (job.status === "running" || job.sources.some(s => s.status === "running")) {
        timer = setTimeout(() => refresh(), 1500);
      }
    } catch (err) {
      if (id !== refreshId) return;
      if ($("cmTable").getAttribute("aria-busy") === "true") {
        paint("cmTable", "");
        $("cmTable").setAttribute("aria-busy", "false");
        $("cmFiltered").hidden = $("cmPager").hidden = true;
      }
      error(err.message);
    }
  }

  function clearFilters() {
    $("cmChannel").value = $("cmIntent").value = $("cmItemType").value = $("cmSearch").value = "";
  }

  function selectJob(jid, initial) {
    const target = initial || history.find(h => h.id === jid);
    if (!target) return;
    if (job?.id !== target.id) drafts.clear();
    editing = false;
    job = target;
    tab = "accepted";
    page = 1;
    sourceChoice = null;
    scroll.scrollTop = 0;
    clearFilters();
    error();
    syncTab();
    $("cmStart").hidden = true;
    $("cmWorkspace").hidden = $("cmNew").hidden = false;
    $("cmAction").hidden = $("cmToggleSources").hidden = $("cmStatus").hidden = true;
    $("cmTitle").textContent = target.name;
    live = null;
    lastEventId = 0;
    frames.clear();
    $("cmLiveWindows").dataset.key = "";
    $("cmFeed").innerHTML = "";
    $("cmPlan").hidden = true;
    $("cmGoOutreach").disabled = true;
    $("cmOutreachCount").textContent = "0";
    for (const id of ["cmMeta", "cmQueries", "cmProgress", "cmStats", "cmHint", "cmLiveWindows"]) paint(id, "");
    for (const button of $("cmTabs").children) button.querySelector("b").textContent = "–";
    $("cmPager").hidden = $("cmFiltered").hidden = true;
    paint("cmTable", '<div class="cm-empty">正在加载结果…</div>');
    pendingResults();
    renderHistory();
    refresh(initial);
  }

  function changePage(target = 1) {
    page = target;
    if (results.getBoundingClientRect().top < scroll.getBoundingClientRect().top) {
      results.scrollIntoView({ block: "start" });
    }
    pendingResults();
    // Filtering a settled task only needs its result endpoint.
    refresh(job.status === "completed" && job.summary ? job : null);
  }
  $("cmHistory").onchange = e => selectJob(e.target.value);
  $("cmRefresh").onclick = () => refresh();
  $("cmPrev").onclick = () => changePage(page - 1);
  $("cmNext").onclick = () => changePage(page + 1);
  $("cmChannel").innerHTML = '<option value="">全部平台</option>' + options(names);
  $("cmIntent").innerHTML = '<option value="">全部意向</option>' + options(Object.fromEntries(intents.map(v => [v, v])));
  $("cmChannel").onchange = $("cmIntent").onchange = $("cmItemType").onchange = () => changePage();
  $("cmReset").onclick = () => {
    clearFilters();
    changePage();
    $("cmSearch").focus({ preventScroll: true });
  };
  $("cmSearch").oninput = () => {
    stopRefresh();
    pendingResults();
    searchTimer = setTimeout(() => changePage(), 200);
  };
  $("cmTabs").onclick = e => {
    const current = e.target.closest("[data-cm-state]");
    if (!current || current.dataset.cmState === tab) return;
    tab = current.dataset.cmState;
    syncTab();
    changePage();
  };
  $("cmAction").onclick = async () => {
    const control = controls[job.status];
    if (!control) return;
    const id = job.id;
    stopRefresh();
    $("cmAction").disabled = true;
    try {
      const result = await post(`${base}/jobs/${id}/${control[0]}`);
      if (id === job.id) refresh(result);
    } catch (err) { toast(err.message, true); refresh(); }
    finally { $("cmAction").disabled = false; }
  };
  $("cmExport").onclick = async () => {
    const name = `${job.id}-${tab}.csv`;
    try {
      const res = await fetch(`/api/v1${base}/jobs/${job.id}/export.csv?${filters()}`, { headers: { Authorization: "Bearer " + TOKEN } });
      if (!res.ok) throw new Error("导出失败，请检查任务状态");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await res.blob());
      a.download = name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    } catch (err) { toast(err.message, true); }
  };

  function evidenceBlock(r) {
    const isAuthor = r.item_type === "post_author";
    const meta = [r.posted_at, r.profile_id && profileName(r.profile_id), engines[r.engine] || r.engine]
      .filter(Boolean).map(value => `<span>${esc(value)}</span>`).join("");
    const links = link(r.source_url, isAuthor ? "查看原帖" : "原帖") + link(r.comment_url, "评论链接");
    return `<article data-cm-id="${r.id}">
      <div class="cm-between">
        <div class="cm-line">${badge(r)}${sourceTag(r)}</div>
        <button class="btn ghost small cm-copy" type="button">${icon("copy")}<span>${isAuthor ? "复制原文" : "复制原评"}</span></button>
      </div>
      <blockquote translate="no" dir="auto">${esc(r.text)}</blockquote>
      <div class="cm-caption">${r.state === "accepted" ? "录入理由" : "判断理由"}</div>
      <p class="cm-decision">${esc(r.reason)}</p>
      ${r.context && !isAuthor ? `<div class="cm-caption">原帖摘要</div><p translate="no" dir="auto">${esc(r.context)}</p>` : ""}
      <div class="cm-proof-meta cm-note">${meta}</div>
      ${links ? `<div class="cm-line cm-proof-links">${links}</div>` : ""}
    </article>`;
  }

  $("cmThread").onclick = async e => {
    const button = e.target.closest(".cm-copy");
    if (!button) return;
    try {
      await navigator.clipboard.writeText(button.closest("article").querySelector("blockquote").textContent);
      toast("已复制原评");
    } catch (_) { toast("复制失败", true); }
  };

  async function moreEvidence() {
    const ctx = evidence;
    $("cmMoreEvidence").disabled = true;
    try {
      const result = await api(`${base}/jobs/${ctx.jid}/items?lead_id=${encodeURIComponent(ctx.item.lead_id)}&page=${ctx.page}&limit=20`);
      if (evidence !== ctx) return;
      // A search match can be older than all 20 comments on the first page.
      // Keep it at the top and skip it when its own page arrives.
      const fresh = result.items.filter(r => !ctx.shown.has(r.id));
      fresh.forEach(r => ctx.shown.add(r.id));
      $("cmThread").insertAdjacentHTML("beforeend", fresh.map(evidenceBlock).join(""));
      $("cmMoreEvidence").hidden = ctx.page * 20 >= result.total || ctx.shown.size >= result.total;
      ctx.page++;
    } catch (err) {
      if (evidence === ctx) {
        $("cmMoreEvidence").hidden = false;
        toast(err.message, true);
      }
    } finally {
      if (evidence === ctx) $("cmMoreEvidence").disabled = false;
    }
  }

  function markCurrentRow() {
    const table = $("cmTable");
    table.querySelector("[aria-current]")?.removeAttribute("aria-current");
    if (!evidence) return;
    // A newer comment can replace a customer's representative row during polling.
    const { item } = evidence;
    const index = items.findIndex(r => item.lead_id ? r.lead_id === item.lead_id : r.id === item.id);
    table.querySelector(`[data-cm-row="${index}"]`)?.setAttribute("aria-current", "true");
  }

  function showEvidence(index, rows) {
    const item = rows[index];
    if (!item) return;
    const accepted = item.state === "accepted";
    // Use a stable page while the running task refreshes the table behind this panel.
    evidence = { item, rows, index, jid: job.id, page: 1, shown: new Set([item.id]) };
    markCurrentRow();
    $("cmPosition").textContent = `${index + 1} / ${rows.length}`;
    $("cmPrevResult").disabled = index === 0;
    $("cmNextResult").disabled = index === rows.length - 1;
    $("cmPerson").innerHTML = author(item) + link(item.profile_url, "用户主页") +
      (item.author_id ? `<span class="cm-id cm-note" translate="no">ID ${esc(item.author_id)}</span>` : "");
    $("cmThread").innerHTML = evidenceBlock(item);
    $("cmReason").value = drafts.get(item.id) || "";
    $("cmLead").hidden = !accepted;
    $("cmMoreEvidence").hidden = true;
    $("cmIgnore").hidden = item.state !== "review";
    $("cmOverride").hidden = $("cmConfirm").hidden = accepted;
    openModal("cmEvidence", $("cmEvidence").querySelector(".x"));
    $("cmEvidence").querySelector(".body").scrollTop = 0;
    if (accepted && (item.count > 1 || hasFilters())) moreEvidence();
  }

  $("cmTable").onclick = e => {
    const row = e.target.closest("[data-cm-row]");
    if (!row || $("cmTable").getAttribute("aria-busy") === "true") return;
    if (!e.target.closest("button") && !window.getSelection().isCollapsed) return;
    showEvidence(Number(row.dataset.cmRow), items);
  };
  $("cmReason").oninput = () => {
    if (!evidence) return;
    const value = $("cmReason").value;
    if (value) drafts.set(evidence.item.id, value);
    else drafts.delete(evidence.item.id);
  };
  $("cmPrevResult").onclick = () => showEvidence(evidence.index - 1, evidence.rows);
  $("cmNextResult").onclick = () => showEvidence(evidence.index + 1, evidence.rows);
  $("cmEvidence").addEventListener("keydown", e => {
    if (e.target.matches("textarea,input") || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const next = (e.key === "ArrowRight") !== (document.dir === "rtl");
    $(next ? "cmNextResult" : "cmPrevResult").click();
  });
  $("cmEvidence").addEventListener("close", () => {
    if ($("cmEvidence").open) return;
    evidence = null;
    markCurrentRow();
  });
  $("cmMoreEvidence").onclick = moreEvidence;
  $("cmLead").onclick = () => {
    const lead = evidence.item.lead_id;
    closeModal("cmEvidence");
    window.openCommentCustomer(lead);
  };
  async function review(action) {
    const ctx = evidence;
    const reason = $("cmReason").value.trim();
    if (action === "accept" && !reason) {
      $("cmReason").focus();
      return toast("请填写确认录入的理由", true);
    }
    $("cmIgnore").disabled = $("cmConfirm").disabled = true;
    try {
      const result = await post(`${base}/jobs/${ctx.jid}/items/${ctx.item.id}/review`, { action, reason });
      drafts.delete(ctx.item.id);
      if (evidence === ctx) closeModal("cmEvidence");
      toast(action === "ignore" ? "已忽略该评论" :
        ({ created: "已录入客户表", appended: "已追加到原客户档案", known: "该原评已在客户档案中" })[result.effect]);
      if (ctx.jid === job.id) refresh();
    } catch (err) { toast(err.message, true); }
    finally { $("cmIgnore").disabled = $("cmConfirm").disabled = false; }
  }
  $("cmIgnore").onclick = () => review("ignore");
  $("cmConfirm").onclick = () => review("accept");

  window.salesComments = {
    syncProfiles,
    async open(opts = {}) {
      const revision = ++session;
      try {
        const data = await api(base + "/jobs");
        if (session !== revision) return;
        history = data.jobs;
        modelReady = data.model_ready;
        maxParallel = Number(data.max_parallel || 8);
        renderHistory();
        if (opts?.mode === "setup") compose();
        else if (opts?.jobId && history.some(h => h.id === opts.jobId)) selectJob(opts.jobId);
        else if (editing || !history.length) compose();
        else if (job && history.some(h => h.id === job.id)) refresh();
        else selectJob(history[0].id);
      } catch (err) {
        if (session === revision) error(err.message);
      }
    },
    openSetup() {
      go("sales-comments");
      this.open({ mode: "setup" });
    },
    openJob(jobId) {
      go("sales-comments");
      this.open({ jobId });
    },
    leave() {
      session++;
      stopRefresh();
      if ($("cmEvidence").open) closeModal("cmEvidence");
    },
  };
  // A deep link may have been resolved before this deferred module loaded.
  if (state.page === "sales-comments") window.salesComments.open();
})();
