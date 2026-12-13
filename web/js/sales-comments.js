/* Sales workspace — all comment collection and lead writes happen in the local service. */
(() => {
  "use strict";
  const root = $("page-sales-comments");
  if (!root) return;
  const base = "/sales-ops/comments";
  const status = { running: "进行中", paused: "已暂停", completed: "已完成", failed: "需重试", queued: "等待中" };
  const names = { linkedin: "LinkedIn", douyin: "抖音", tiktok: "TikTok", instagram: "Instagram", youtube: "YouTube" };
  const sourceKinds = { url: "帖子 / 视频 / 主页", keyword: "关键词找作品", tab: "已打开的评论区", import: "粘贴 / 导入文件", scraper: "已有采集任务" };
  const engines = { local: "本地规则", manual: "人工核实" };
  const sourceList = $("cmInputs");
  const pageSize = 40;
  let job = null, history = [], modelReady = false, editing = false, creating = false;
  let tab = "accepted", page = 1, items = [], evidence = null;
  let session = 0, refreshId = 0, timer, searchTimer;
  const profileName = id => {
    const p = state.profiles?.find(item => item.id === id);
    return p ? `#${profileSeq(id)} ${p.name}` : id;
  };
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

  function syncProfiles() {
    const profiles = (state.profiles || []).filter(p => !p.store_guard_enabled)
      .toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
    const list = `<option value="">${profiles.length ? "选择浏览器窗口" : "暂无可用窗口"}</option>` +
      profiles.map(p => `<option value="${esc(p.id)}">${esc(profileName(p.id))}${p.status === "running" ? " · 运行中" : ""}</option>`).join("");
    for (const select of sourceList.querySelectorAll(".cm-profile")) {
      if (select._options === list) continue;
      const current = select.value;
      select.innerHTML = select._options = list;
      if (profiles.some(p => p.id === current)) select.value = current;
      else if (current) selected(select.closest(".cm-source"), "cm-tab").replaceChildren();
    }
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
    if (sourceList.children.length >= 24) return toast("单个任务最多 24 个来源", true);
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

  function modeHelp() {
    $("cmModelNote").textContent = $("cmMode").value === "ai"
      ? modelReady ? "模型将收到产品描述、原帖摘要和评论正文，按当前 API 配置计费。"
        : "尚未检测到模型配置，请先在 AI 中控设置模型和 API Key，或选择本地规则。"
      : "本地规则只按评论关键词判断，无法按产品范围筛选。不会调用模型 API。";
  }

  function compose() {
    editing = true;
    stopRefresh();
    error();
    $("cmWorkspace").hidden = $("cmNew").hidden = true;
    $("cmStart").hidden = false;
    $("cmCancel").hidden = !job;
    if (!sourceList.childElementCount) {
      $("cmForm").reset();
      $("cmMode").value = modelReady ? "ai" : "local";
      $("cmBrief").value = job?.brief || "";
      addSource();
    }
    syncProfiles();
    modeHelp();
  }

  $("cmWindow").onclick = () => openProfileModal();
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
      const sources = [...sourceList.children].flatMap(parseSource);
      if (!sources.length || sources.length > 24) throw new Error("每次可添加 1 至 24 个来源，多个链接按行计数");
      const result = await post(base + "/jobs", {
        name: $("cmName").value.trim(), brief: $("cmBrief").value.trim(), mode: $("cmMode").value,
        parallel: Number($("cmParallel").value), per_post: Number($("cmPerPost").value),
        post_limit: Number($("cmPostLimit").value), sources,
      });
      sourceList.replaceChildren();
      // The POST may finish after the user switches workspaces. Remember the
      // task now, and let refresh() wait for the page to be visible again.
      history = [result, ...history.filter(h => h.id !== result.id)];
      selectJob(result.id, result);
    } catch (err) { error(err.message); }
    finally { creating = $("cmRun").disabled = false; }
  };

  const controls = { running: ["pause", "暂停"], paused: ["resume", "继续"], failed: ["retry", "重试失败来源"] };

  function renderHistory() {
    $("cmHistory").hidden = !history.length;
    $("cmHistory").innerHTML = '<option disabled value="">历史任务</option>' + history.map(item =>
      `<option value="${esc(item.id)}">${esc(fmtTime(item.created_at))} · ${esc(item.name)}</option>`).join("");
    $("cmHistory").value = job?.id || "";
  }

  function renderJob() {
    const summary = job.summary;
    const active = job.sources.filter(row => row.status === "running").length;
    $("cmTitle").textContent = job.name;
    $("cmTitle").title = job.brief || job.name;
    const phase = job.status === "paused" && active ? "正在保存当前批次" : status[job.status];
    $("cmMeta").textContent = [phase, job.mode === "ai" ? "AI 判断" : "本地规则", `并发上限 ${job.parallel}`,
      fmtTime(job.created_at)].join("  ·  ");
    const control = controls[job.status];
    $("cmAction").hidden = !control;
    if (control) $("cmAction").textContent = control[1];
    const sources = job.sources.map(s => {
      const discover = ["profile", "keyword"].includes(s.kind);
      const isPaused = job.status === "paused" && s.status === "queued";
      const desc = isPaused ? "已暂停" : s.status === "running" && !s.total ? "读取中" : status[s.status];
      const label = s.kind === "scraper" ? "采集任务" : names[s.channel] || "导入";
      const count = discover ? `${s.seen} 个作品` : s.total ? `${s.analyzed} / ${s.total}` : s.duplicates ? "全部重复" : "";
      const title = s.kind === "import" && s.url ? s.url : s.title;
      const progress = s.status === "completed" ? 100 : s.total ? Math.floor(s.analyzed / s.total * 100) : 0;
      return `<div class="cm-progress" data-status="${s.status}">
        <span class="cm-platform-name">${esc(label)}</span>
        ${s.kind === "keyword" ? `<span class="cm-clip"><span>关键词</span> · <span translate="no">${esc(title)}</span></span>` :
          s.kind === "import" && /^导入 \d+ 条评论$/.test(title) ? `<span>${s.seen} 条评论</span>` : line(title)}
        ${s.profile_id ? line(profileName(s.profile_id)) : `<span>${s.kind === "scraper" ? "已有记录" : "本地导入"}</span>`}
        <progress max="100" value="${progress}" aria-label="${esc(title)}"></progress>
        <span class="cm-count">${count}</span><span class="cm-status">${desc}</span>
        ${s.error ? `<span class="cm-why">${esc(s.error)} ${link(s.url, "查看来源")}</span>` : ""}
      </div>`;
    }).join("");
    const box = $("cmProgress");
    if (box._rendered !== sources) box.innerHTML = box._rendered = sources;
    const notice = [
      `已分析 ${summary.analyzed} 条评论`,
      `<strong>新录入 ${summary.created} 人</strong>`, `追加 ${summary.appended} 条原评`,
      summary.duplicates + summary.known ? `重复 ${summary.duplicates + summary.known} 条` : "",
    ].filter(Boolean);
    const stats = notice.map(s => `<span>${s}</span>`).join("") + '<span class="cm-no-send">只录入，不发送消息</span>';
    if ($("cmStats")._rendered !== stats) $("cmStats").innerHTML = $("cmStats")._rendered = stats;
    for (const button of $("cmTabs").children) {
      button.querySelector("b").textContent = summary[button.dataset.cmState];
      button.setAttribute("aria-pressed", String(tab === button.dataset.cmState));
    }
  }

  function renderItems(result) {
    items = result.items;
    const accepted = tab === "accepted";
    const action = accepted ? "原评" : tab === "review" ? "核实" : "查看";
    const columns = ["评论用户", "评论原文", "意向类型", accepted ? "录入理由" : "判断理由", "来源"];
    const rows = items.map((r, i) => `
      <tr>
        <td><div class="cm-author">${line(r.name)}<small>${esc(names[r.channel] || r.channel)}${r.handle && r.handle !== r.name ? " · " + esc(r.handle) : ""}</small></div></td>
        <td><span class="cm-quote" translate="no">${esc(r.text)}</span></td>
        <td><span class="cm-badge" data-tone="${tab}">${esc(r.intent)}</span></td>
        <td><span class="cm-explain">${esc(r.reason)}</span></td>
        <td><button type="button" class="cm-text" data-cm-evidence="${i}" aria-label="${esc(r.name)} · ${action}"><span>${action}</span>${r.count > 1 ? ` ×${r.count}` : ""} ${icon("right")}</button></td>
      </tr>`).join("");
    const empty = $("cmSearch").value || $("cmChannel").value ? "当前筛选没有匹配的评论" :
      job.status === "running" ? "正在读取和判断评论，结果会陆续显示" :
      job.status === "failed" ? "此分类暂无结果，请查看上方的来源提示" :
      accepted ? "还没有明确的购买需求，可到「待核实」查看其他评论" :
      tab === "review" ? "没有需要核实的评论" : "没有已忽略的评论";
    const table = `<table aria-label="本次找客结果">
      <colgroup><col><col><col><col><col></colgroup>
      <thead><tr>${columns.map(c => `<th scope="col">${c}</th>`).join("")}</tr></thead><tbody>${rows}</tbody>
      </table>${rows ? "" : `<div class="cm-empty">${empty}</div>`}`;
    if ($("cmTable")._rendered !== table) $("cmTable").innerHTML = $("cmTable")._rendered = table;
    $("cmExport").disabled = !result.total;
    $("cmHint").textContent = accepted ? "本次命中的客户均在原客户表中。点「原评」核对来源，导出时每条评论一行。" :
      "这些评论未自动录入。点开原评，可填写理由并确认录入。";
    $("cmPager").hidden = result.total <= pageSize;
    $("cmPrev").disabled = page <= 1;
    $("cmNext").disabled = page * pageSize >= result.total;
    $("cmRange").textContent = `${page} / ${Math.max(1, Math.ceil(result.total / pageSize))}`;
  }

  function filters() {
    return new URLSearchParams({ state: tab, q: $("cmSearch").value.trim(), channel: $("cmChannel").value });
  }

  function stopRefresh() {
    refreshId++;
    clearTimeout(timer);
    clearTimeout(searchTimer);
  }

  async function refresh(initial) {
    stopRefresh();
    if (!job || editing || state.page !== "sales-comments") return;
    const id = refreshId;
    const path = base + "/jobs/" + job.id;
    try {
      const latest = initial || await api(path);
      if (id !== refreshId) return;
      job = latest;
      renderJob();
      const result = await api(`${path}/items?${filters()}&page=${page}&limit=${pageSize}`);
      if (id !== refreshId) return;
      if (page > 1 && !result.items.length) {
        page = Math.max(1, Math.ceil(result.total / pageSize));
        return refresh();
      }
      error();
      renderItems(result);
      if (job.status === "running" || job.sources.some(s => s.status === "running")) {
        timer = setTimeout(() => refresh(), 1500);
      }
    } catch (err) {
      if (id === refreshId) error(err.message);
    }
  }

  function selectJob(jid, initial) {
    const target = initial || history.find(h => h.id === jid);
    if (!target) return;
    editing = false;
    job = target;
    tab = "accepted";
    page = 1;
    $("cmChannel").value = $("cmSearch").value = "";
    $("cmStart").hidden = true;
    $("cmWorkspace").hidden = $("cmNew").hidden = false;
    $("cmAction").hidden = true;
    $("cmTitle").textContent = target.name;
    for (const id of ["cmMeta", "cmProgress", "cmStats", "cmTable", "cmHint"]) {
      $(id).replaceChildren();
      $(id)._rendered = null;
    }
    $("cmPager").hidden = $("cmExport").disabled = true;
    renderHistory();
    refresh(initial);
  }

  function resetPage() {
    page = 1;
    refresh();
  }
  $("cmHistory").onchange = e => selectJob(e.target.value);
  $("cmRefresh").onclick = () => refresh();
  $("cmPrev").onclick = () => { if (page > 1) { page--; refresh(); } };
  $("cmNext").onclick = () => { page++; refresh(); };
  $("cmChannel").innerHTML = '<option value="">全部平台</option>' + options(names);
  $("cmChannel").onchange = resetPage;
  $("cmSearch").oninput = () => {
    stopRefresh();
    searchTimer = setTimeout(resetPage, 240);
  };
  $("cmTabs").onclick = e => {
    const current = e.target.closest("[data-cm-state]");
    if (!current) return;
    tab = current.dataset.cmState;
    resetPage();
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
    const meta = [names[r.channel] || r.channel, r.posted_at, r.profile_id && profileName(r.profile_id),
      engines[r.engine] || r.engine, r.author_id && "ID " + r.author_id].filter(Boolean);
    return `<article>
      <div class="cm-note" translate="no">${esc(meta.join(" · "))}</div>
      ${r.context ? `<p class="cm-note" translate="no">${esc(r.context)}</p>` : ""}
      <blockquote translate="no">${esc(r.text)}</blockquote>
      <div><span class="cm-badge" data-tone="${r.state}">${esc(r.intent)}</span> ${esc(r.reason)}</div>
      <div class="cm-line">${link(r.profile_url, "用户主页")}${link(r.source_url, "原帖")}${link(r.comment_url, "评论链接")}</div>
    </article>`;
  }

  async function moreEvidence() {
    const ctx = evidence;
    $("cmMoreEvidence").disabled = true;
    try {
      const result = await api(`${base}/jobs/${ctx.jid}/items?lead_id=${encodeURIComponent(ctx.item.lead_id)}&page=${ctx.page}&limit=20`);
      if (evidence !== ctx) return;
      if (ctx.page === 1) $("cmThread").replaceChildren();
      $("cmThread").insertAdjacentHTML("beforeend", result.items.map(evidenceBlock).join(""));
      $("cmMoreEvidence").hidden = ctx.page * 20 >= result.total;
      ctx.page++;
    } catch (err) { toast(err.message, true); }
    finally { $("cmMoreEvidence").disabled = false; }
  }

  $("cmTable").onclick = e => {
    const button = e.target.closest("[data-cm-evidence]");
    if (!button) return;
    const item = items[Number(button.dataset.cmEvidence)];
    const accepted = item.state === "accepted";
    evidence = { item, jid: job.id, page: 1 };
    $("cmPerson").textContent = [item.name, item.handle !== item.name && item.handle].filter(Boolean).join(" · ");
    $("cmThread").innerHTML = evidenceBlock(item);
    $("cmReason").value = "";
    $("cmLead").hidden = !accepted;
    $("cmMoreEvidence").hidden = true;
    $("cmIgnore").hidden = item.state !== "review";
    $("cmOverride").hidden = $("cmConfirm").hidden = accepted;
    openModal("cmEvidence", $("cmEvidence").querySelector(".x"));
    $("cmEvidence").querySelector(".body").scrollTop = 0;
    if (accepted) moreEvidence();
  };
  $("cmEvidence").addEventListener("close", () => { evidence = null; });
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
    async open() {
      const revision = ++session;
      try {
        const data = await api(base + "/jobs");
        if (session !== revision) return;
        history = data.jobs;
        modelReady = data.model_ready;
        renderHistory();
        if (editing || !history.length) compose();
        else if (job && history.some(h => h.id === job.id)) refresh();
        else selectJob(history[0].id);
      } catch (err) {
        if (session === revision) error(err.message);
      }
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
