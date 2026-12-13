(function initSalesWorkspace() {
  const CHANNEL_LABELS = {
    linkedin: "LinkedIn",
    x: "X / Twitter",
    instagram: "Instagram",
    tiktok: "TikTok",
    douyin: "抖音",
    youtube: "YouTube",
    whatsapp: "WhatsApp",
    email: "邮件",
    xiaohongshu: "小红书",
    website: "独立站",
    other: "其他",
  };
  const STAGE_LABELS = {
    new: "新线索",
    to_contact: "待联系",
    chatting: "跟进中",
    quoted: "已报价",
    negotiating: "深度谈判",
    won: "已成交",
    lost: "暂搁置",
  };
  const STAGE_OPTIONS = [
    ["to_contact", "待联系"],
    ["chatting", "跟进中"],
    ["quoted", "已报价"],
    ["negotiating", "深度谈判"],
    ["won", "已成交"],
    ["lost", "暂搁置"],
  ];
  const TIER_STYLES = {
    S: "background:#fef3c7;color:#92400e;border-color:#f59e0b",
    A: "background:#dbeafe;color:#1e40af;border-color:#93c5fd",
    B: "background:#f3f4f6;color:#374151;border-color:#d1d5db",
    C: "background:#fafafa;color:#6b7280;border-color:#e5e7eb",
  };
  const KIND_LABELS = {
    dm: "私信",
    email: "邮件",
    quote: "报价",
    call: "语音",
    note: "备忘",
    window_open: "打开指纹窗",
    stage_change: "状态变更",
  };

  const salesState = {
    allItems: [],
    items: [],
    discoveryJobs: [],
    summary: {},
    stageGroup: "",
    jobFilter: "",
    selectedIds: new Set(),
    activeLeadId: "",
    activeLead: null,
    overviewRev: 0,
    detailRev: 0,
  };

  function safeHttpUrl(url) {
    const clean = String(url || "").trim();
    if (!clean) return "";
    try {
      const parsed = new URL(clean);
      return (parsed.protocol === "http:" || parsed.protocol === "https:") ? parsed.href : "";
    } catch (_) {
      return "";
    }
  }

  function collapseText(text, limit = 240) {
    return String(text || "").replace(/\s+/g, " ").trim().slice(0, limit);
  }

  function fmtShortTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16);
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    const mi = String(d.getMinutes()).padStart(2, "0");
    return `${mm}-${dd} ${hh}:${mi}`;
  }

  function fmtFollowers(n) {
    const num = Number(n || 0);
    if (!num) return "";
    if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M 粉`;
    if (num >= 1000) return `${(num / 1000).toFixed(1)}K 粉`;
    return `${num} 粉`;
  }

  function findProfile(pid) {
    return (state.profiles || []).find((p) => p.id === pid) || null;
  }

  function isSalesProfile(p) {
    const mods = Array.isArray(p?.modules) ? p.modules : [];
    return mods.includes("sales");
  }

  function buildProfileOptionsHtml(emptyLabel) {
    const profiles = [...(state.profiles || [])];
    const salesProfs = profiles.filter(isSalesProfile);
    const otherProfs = profiles.filter((p) => !isSalesProfile(p));
    const opt = (p) => {
      const seq = profileSeq(p.id);
      const run = p.status === "running" ? " · 运行中" : "";
      return `<option value="${esc(p.id)}">#${seq} ${esc(p.name)}${run}</option>`;
    };
    let html = `<option value="">${esc(emptyLabel)}</option>`;
    if (salesProfs.length && otherProfs.length) {
      html += `<optgroup label="销售与获客窗口">${salesProfs.map(opt).join("")}</optgroup>`;
      html += `<optgroup label="其他窗口">${otherProfs.map(opt).join("")}</optgroup>`;
    } else {
      html += [...salesProfs, ...otherProfs].map(opt).join("");
    }
    return html;
  }

  function populateProfileSelects() {
    const specs = [
      ["salesProfileFilter", "全部窗口"],
      ["salesBatchProfile", "批量分配窗口…"],
      ["sdProfileSelect", "未绑定窗口"],
      ["slProfileBind", "暂不绑定"],
      ["salesScraperProfileSelect", "保留原采集窗口"],
    ];
    for (const [id, label] of specs) {
      const sel = $(id);
      if (!sel) continue;
      const cur = sel.value;
      sel.innerHTML = buildProfileOptionsHtml(label);
      if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
    }
  }

  function populateJobFilter() {
    const sel = $("salesJobFilter");
    if (!sel) return;
    const cur = salesState.jobFilter || sel.value || "";
    const opts = [
      `<option value="">全部来源任务</option>`,
      ...(salesState.discoveryJobs || []).map(
        (j) => `<option value="${esc(j.id)}">${esc(j.name)} (${j.lead_count})</option>`
      ),
      `<option value="__manual__">手工录入 / 导入</option>`,
    ];
    sel.innerHTML = opts.join("");
    if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
    else if (cur && cur !== "__manual__") {
      salesState.jobFilter = "";
      sel.value = "";
    }
  }

  function syncJobBanner() {
    const banner = $("salesJobBanner");
    if (!banner) return;
    const jid = salesState.jobFilter;
    if (!jid || jid === "__manual__") {
      banner.hidden = true;
      return;
    }
    const job = (salesState.discoveryJobs || []).find((j) => j.id === jid);
    const title = job ? job.name : jid;
    $("salesJobBannerText").textContent = `当前仅显示开发任务「${title}」沉淀的客户（${salesState.items.length} 位）`;
    banner.hidden = false;
  }

  function syncBatchBar() {
    const validIds = new Set(salesState.items.map((it) => it.id));
    for (const id of [...salesState.selectedIds]) {
      if (!validIds.has(id)) salesState.selectedIds.delete(id);
    }
    const count = salesState.selectedIds.size;
    const bar = $("salesBatchBar");
    if (bar) bar.hidden = count === 0;
    if ($("salesBatchCount")) $("salesBatchCount").textContent = `已勾选 ${count} 位`;
    const checkAll = $("salesCheckAll");
    if (checkAll) {
      checkAll.checked = count > 0 && count === salesState.items.length;
      checkAll.indeterminate = count > 0 && count < salesState.items.length;
    }
  }

  function leadSourceLabel(it) {
    if (it.discovery_item_type === "post_author" || it.source_type === "post_author") return ["post_author", "发帖人"];
    if (it.discovery_item_type === "comment" || it.source_type === "comment") return ["comment", "评论者"];
    if (it.source_type === "csv") return ["csv", "CSV 导入"];
    if (it.source_type === "scraper") return ["scraper", "采集导入"];
    if (it.source_type === "window_capture") return ["window", "窗口建档"];
    return ["manual", "手工录入"];
  }

  function leadExcerptAndReason(it) {
    const rawExcerpt = it.discovery_excerpt || it.last_message_snippet || "";
    const reason = it.discovery_reason || (it.signal_reasons || [])[0] || "";
    if (rawExcerpt) return { excerpt: collapseText(rawExcerpt, 220), reason: collapseText(reason, 140) };
    // Strip legacy multi-line formatted note prefix for readability in table rows.
    const cleanNote = String(it.notes || "")
      .replace(/^【[^】]+】[^\n]*\n?/, "")
      .replace(/^(原帖内容|评论原文)[ \t　]*/m, "")
      .replace(/\n来源[ \t　]+https?:\/\/\S+/g, "");
    return { excerpt: collapseText(cleanNote, 220), reason: collapseText(reason, 140) };
  }

  function rowHtml(it) {
    const [roleKind, roleLabel] = leadSourceLabel(it);
    const { excerpt, reason } = leadExcerptAndReason(it);
    const checked = salesState.selectedIds.has(it.id);
    const active = salesState.activeLeadId === it.id && !$("salesDetailDrawer").hidden;
    const prof = findProfile(it.profile_id);
    const winLabel = it.profile_id ? `#${profileSeq(it.profile_id)} ${it.profile_name || prof?.name || ""}` : "";
    const running = (prof?.status || it.profile_status) === "running";
    const postUrl = safeHttpUrl(it.discovery_post_url);
    const stageVal = it.stage === "new" ? "to_contact" : it.stage;
    const stageOpts = STAGE_OPTIONS.map(
      ([v, lbl]) => `<option value="${v}"${stageVal === v ? " selected" : ""}>${lbl}</option>`
    ).join("");
    const tierOpts = ["S", "A", "B", "C"].map(
      (t) => `<option value="${t}"${it.intent_tier === t ? " selected" : ""}>${t} 级</option>`
    ).join("");
    const rowCls = [active ? "is-active" : "", checked ? "is-selected" : ""].filter(Boolean).join(" ");
    const meta = (typeof SOCIAL_META !== "undefined" && Object.hasOwn(SOCIAL_META, it.channel)) ? SOCIAL_META[it.channel] : null;
    const chanLabel = CHANNEL_LABELS[it.channel] || it.channel || "";
    const platBadge = meta && typeof brandIcon === "function"
      ? `<span class="sales-plat-badge" style="background:${meta.color}" title="${esc(chanLabel)}" aria-label="${esc(chanLabel)}">${brandIcon(meta.icon)}</span>`
      : `<span class="sales-plat-badge is-generic" title="${esc(chanLabel)}" aria-label="${esc(chanLabel)}">${esc((chanLabel || "?").slice(0, 1))}</span>`;
    const handle = String(it.social_handle || "").trim();
    const extraSub = [it.company, it.role_title, it.email, it.whatsapp, fmtFollowers(it.followers_count)].filter(Boolean).join(" · ");
    const copyVal = handle || String(it.name || "").trim();
    const tierKey = ["S", "A", "B", "C"].includes(it.intent_tier) ? it.intent_tier : "B";

    return `<tr data-lead-row="${esc(it.id)}"${rowCls ? ` class="${rowCls}"` : ""}>
      <td class="col-check"><input type="checkbox" data-lead-check="${esc(it.id)}"${checked ? " checked" : ""} aria-label="勾选 ${esc(it.name)}"></td>
      <td class="col-lead">
        <div class="sales-lead-cell">
          ${platBadge}
          <div class="sales-lead-info">
            <div class="sales-lead-name">
              <strong translate="no" dir="auto" title="${esc(it.name)}">${esc(it.name)}</strong>
              ${!handle && copyVal ? `<button type="button" class="sales-copy-btn sales-copy-ico" data-copy-text="${esc(copyVal)}" title="复制用户名 ${esc(copyVal)}" aria-label="复制用户名 ${esc(copyVal)}"><svg class="i" aria-hidden="true"><use href="#i-copy"/></svg></button>` : ""}
            </div>
            ${handle ? `<div class="sales-lead-sub">
              <button type="button" class="sales-copy-btn" data-copy-text="${esc(handle)}" title="点击复制 ${esc(handle)}" aria-label="复制用户名 ${esc(handle)}">
                <span class="ellipsis" translate="no">${esc(handle)}</span>
                <svg class="i" aria-hidden="true"><use href="#i-copy"/></svg>
              </button>
              ${extraSub ? `<span class="sales-sub-extra ellipsis" translate="no" title="${esc(extraSub)}">· ${esc(extraSub)}</span>` : ""}
            </div>` : (extraSub || chanLabel ? `<div class="sales-lead-sub"><span class="ellipsis" translate="no" title="${esc(extraSub || chanLabel)}">${esc(extraSub || chanLabel)}</span></div>` : "")}
          </div>
        </div>
      </td>
      <td class="col-source">
        <div class="sales-source-cell">
          <div class="sales-source-tags">
            <span class="sales-role-tag" data-kind="${esc(roleKind)}">${esc(roleLabel)}</span>
            ${it.discovery_intent ? `<span class="sales-intent-tag">${esc(it.discovery_intent)}</span>` : ""}
          </div>
          ${it.discovery_job_id
            ? `<button type="button" class="sales-job-chip" data-filter-job="${esc(it.discovery_job_id)}" title="筛选该任务全部客户" translate="no"><svg class="i" aria-hidden="true"><use href="#i-search"/></svg><span>${esc(it.discovery_job_name || it.discovery_job_id)}</span></button>`
            : `<span class="sales-job-none">手动来源</span>`}
        </div>
      </td>
      <td class="col-evidence">
        <div class="sales-evidence-cell">
          <p class="sales-excerpt" translate="no" dir="auto" title="${esc(excerpt)}">${esc(excerpt || "暂无摘录")}</p>
          ${reason ? `<p class="sales-reason" title="${esc(reason)}">${esc(reason)}</p>` : ""}
        </div>
      </td>
      <td class="col-stage">
        <div class="sales-inline-controls">
          <label class="sales-pill-select" data-stage="${esc(stageVal)}">
            <select data-inline-stage="${esc(it.id)}" aria-label="修改跟进状态">${stageOpts}</select>
            <svg class="i" aria-hidden="true"><use href="#i-chev"/></svg>
          </label>
          <label class="sales-tier-select" data-tier="${esc(tierKey)}" title="客户评级">
            <select data-inline-tier="${esc(it.id)}" aria-label="修改客户评级">${tierOpts}</select>
          </label>
        </div>
      </td>
      <td class="col-window">
        <div class="sales-win-cell">
          ${winLabel
            ? `<span class="sales-win-badge" data-running="${running}" title="${esc(winLabel)}${running ? " · 运行中" : ""}"><svg class="i" aria-hidden="true"><use href="#i-window"/></svg><span class="sales-win-name" translate="no">${esc(winLabel)}</span>${running ? `<span class="sales-win-live">运行中</span>` : ""}</span>`
            : `<span class="sales-win-none">未绑定窗口</span>`}
          ${it.conflict_count > 0 ? `<span class="sales-conflict-tag" title="跨窗口重复记录">撞号 (${it.conflict_count})</span>` : ""}
        </div>
      </td>
      <td class="col-time sales-time-cell">${esc(fmtShortTime(it.updated_at || it.created_at))}</td>
      <td class="col-actions">
        <div class="sales-row-actions">
          <button type="button" class="sales-act-contact" data-open-target="profile" data-open-lead="${esc(it.id)}" title="在关联指纹窗口中打开客户主页或会话"><span>去联系</span><svg class="i" aria-hidden="true"><use href="#i-arrow-up-right"/></svg></button>
          ${postUrl ? `<button type="button" class="sales-act-icon" data-open-target="post" data-open-lead="${esc(it.id)}" title="在关联指纹窗口中看原帖" aria-label="看原帖"><svg class="i" aria-hidden="true"><use href="#i-eye"/></svg></button>` : `<span class="sales-act-spacer" aria-hidden="true"></span>`}
          <button type="button" class="sales-act-icon" data-open-detail="${esc(it.id)}" title="客户详情" aria-label="详情"><svg class="i" aria-hidden="true"><use href="#i-panel-open"/></svg></button>
        </div>
      </td>
    </tr>`;
  }

  function applyFilters() {
    const result = filterSalesLeads(salesState.allItems, {
      query: $("salesSearchInput")?.value || "",
      channel: $("salesChannelFilter")?.value || "",
      profile: $("salesProfileFilter")?.value || "",
      jobId: salesState.jobFilter || "",
      tier: $("salesTierFilter")?.value || "",
      stageGroup: salesState.stageGroup || "",
    });
    salesState.items = result.items;

    const counts = result.counts;
    if ($("stCntAll")) $("stCntAll").textContent = String(counts.all);
    if ($("stCntPending")) $("stCntPending").textContent = String(counts.pending);
    if ($("stCntChatting")) $("stCntChatting").textContent = String(counts.chatting);
    if ($("stCntQuoted")) $("stCntQuoted").textContent = String(counts.quoted);
    if ($("stCntWon")) $("stCntWon").textContent = String(counts.won);
    if ($("stCntLost")) $("stCntLost").textContent = String(counts.lost);

    for (const b of $("salesStageBar").querySelectorAll("[data-stage-group]")) {
      const on = (b.dataset.stageGroup || "") === salesState.stageGroup;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", String(on));
    }

    const conflicts = Number(salesState.summary?.conflict_leads || 0);
    const cHint = $("salesConflictHint");
    if (cHint) {
      cHint.hidden = !conflicts;
      if (conflicts) cHint.textContent = `跨窗口重复 ${conflicts} 条`;
    }

    syncJobBanner();
    renderTable();
  }

  function renderTable() {
    const body = $("salesTableBody");
    const wrap = $("salesTableWrap");
    const empty = $("salesEmptyState");
    const items = salesState.items;
    if (!items.length) {
      body.replaceChildren();
      wrap.hidden = true;
      empty.hidden = false;
      const hasAny = salesState.allItems.length > 0;
      $("salesEmptyTitle").textContent = hasAny ? "当前筛选条件下没有匹配的客户" : "客户表里还没有潜在客户";
      $("salesEmptySub").textContent = hasAny
        ? "试试清空搜索关键词或切换来源任务、状态筛选。"
        : "先去「客户开发」派多指纹窗口自动找客，或手动录入 / 导入 CSV 客户表。";
      $("salesEmptyDiscoveryBtn").hidden = hasAny;
      $("salesEmptyNewBtn").hidden = hasAny;
      $("salesEmptyImportBtn").hidden = hasAny;
      $("salesEmptyResetBtn").hidden = !hasAny;
      syncBatchBar();
      return;
    }
    wrap.hidden = false;
    empty.hidden = true;
    body.innerHTML = items.map(rowHtml).join("");
    syncBatchBar();
  }

  function resetAllFilters() {
    salesState.stageGroup = "";
    salesState.jobFilter = "";
    for (const id of ["salesSearchInput", "salesJobFilter", "salesChannelFilter", "salesProfileFilter", "salesTierFilter"]) {
      if ($(id)) $(id).value = "";
    }
    applyFilters();
  }

  /* ==================== Slide-over Detail Drawer ==================== */
  function closeDetailDrawer() {
    $("salesDetailDrawer").hidden = true;
    $("salesDrawerBackdrop").hidden = true;
    salesState.activeLeadId = "";
    salesState.activeLead = null;
    for (const tr of $("salesTableBody").querySelectorAll("tr.is-active")) tr.classList.remove("is-active");
  }

  function renderDetailDrawer(lead) {
    salesState.activeLeadId = lead.id;
    salesState.activeLead = lead;
    populateProfileSelects();

    $("sdName").textContent = lead.name;
    $("sdTierBadge").textContent = `${lead.intent_tier} 级`;
    $("sdTierBadge").setAttribute("style", `margin:0;font-size:10.5px;${TIER_STYLES[lead.intent_tier] || TIER_STYLES.B}`);
    $("sdChannelBadge").textContent = CHANNEL_LABELS[lead.channel] || lead.channel;
    $("sdMetaLine").textContent = [lead.social_handle, lead.company, lead.role_title, fmtFollowers(lead.followers_count)].filter(Boolean).join(" · ") || "潜在客户";

    const postUrl = safeHttpUrl(lead.discovery_post_url);
    $("sdOpenPostBtn").hidden = !postUrl;
    const hasProfile = Boolean(findProfile(lead.profile_id));
    $("sdOpenProfileBtn").querySelector("span").textContent = hasProfile ? "在指纹窗打开主页" : "绑定窗口后打开";

    const cw = $("sdConflictWarn");
    if (lead.conflicts && lead.conflicts.length) {
      cw.hidden = false;
      const hitStr = lead.conflicts.map((c) => `「${c.name}」(${c.profile_name || "未绑窗"})`).join("、");
      cw.textContent = `跨窗口防撞号提醒：该客户已在 ${hitStr} 存在记录，联系前请注意避免多号重复触达。`;
    } else {
      cw.hidden = true;
    }

    const discBox = $("sdDiscoveryBox");
    const hasDisc = Boolean(lead.discovery_job_id || lead.discovery_excerpt || postUrl || lead.discovery_reason);
    discBox.hidden = !hasDisc;
    if (hasDisc) {
      const [, roleLabel] = leadSourceLabel(lead);
      $("sdDiscRole").textContent = roleLabel;
      $("sdDiscIntent").textContent = lead.discovery_intent || STAGE_LABELS[lead.stage] || "潜在意向";
      $("sdDiscIntent").hidden = !lead.discovery_intent;
      $("sdDiscJob").textContent = lead.discovery_job_name ? `来自任务：${lead.discovery_job_name}` : "";
      $("sdDiscGoJobBtn").hidden = !lead.discovery_job_id;
      $("sdDiscReason").textContent = lead.discovery_reason || "";
      $("sdDiscReason").hidden = !lead.discovery_reason;
      const excerpt = lead.discovery_excerpt || leadExcerptAndReason(lead).excerpt;
      $("sdDiscExcerpt").textContent = excerpt;
      $("sdDiscExcerpt").hidden = !excerpt;
      const links = [];
      if (postUrl) links.push(`<a href="${esc(postUrl)}" target="_blank" rel="noopener noreferrer">原帖链接 ↗</a>`);
      const profUrl = safeHttpUrl(lead.profile_url || lead.conversation_url);
      if (profUrl && profUrl !== postUrl) links.push(`<a href="${esc(profUrl)}" target="_blank" rel="noopener noreferrer">客户主页 ↗</a>`);
      $("sdDiscLinks").innerHTML = links.join("");
      $("sdDiscLinks").hidden = !links.length;
    }

    $("sdStageSelect").value = lead.stage || "to_contact";
    $("sdTierSelect").value = lead.intent_tier || "A";
    $("sdProfileSelect").value = lead.profile_id || "";
    $("sdNameInput").value = lead.name || "";
    $("sdCompanyInput").value = lead.company || "";
    $("sdRoleInput").value = lead.role_title || "";
    $("sdFollowersInput").value = lead.followers_count ? String(lead.followers_count) : "";
    $("sdEmailInput").value = lead.email || "";
    $("sdWhatsappInput").value = lead.whatsapp || lead.phone || "";
    $("sdEstValueInput").value = lead.estimated_value ? String(lead.estimated_value) : "";
    $("sdConvUrlInput").value = lead.conversation_url || lead.profile_url || "";
    $("sdNotesInput").value = lead.notes || "";
    const dueIso = lead.next_followup_at || "";
    if (dueIso) {
      const dt = new Date(dueIso);
      $("sdDueInput").value = Number.isNaN(dt.getTime()) ? "" : new Date(dt.getTime() - dt.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    } else {
      $("sdDueInput").value = "";
    }

    const acts = lead.activities || [];
    $("sdTimelineCount").textContent = String(acts.length);
    const tl = $("sdTimeline");
    if (!acts.length) {
      tl.innerHTML = `<div class="muted" style="font-size:12px">暂无跟进备忘</div>`;
    } else {
      tl.innerHTML = acts.map((a) => {
        const cleanBody = a.meta?.source === "sales_post_author" || a.meta?.source === "sales_comment"
          ? collapseText(a.content, 300)
          : a.content;
        return `<div class="sales-note-item">
          <div class="sales-note-meta">
            <span>${esc(KIND_LABELS[a.kind] || a.kind)}</span>
            <time>${esc(fmtShortTime(a.created_at))}</time>
          </div>
          <p class="sales-note-body" translate="no" dir="auto">${esc(cleanBody)}</p>
        </div>`;
      }).join("");
    }

    $("salesDetailDrawer").hidden = false;
    $("salesDrawerBackdrop").hidden = false;
    for (const tr of $("salesTableBody").querySelectorAll("tr")) {
      tr.classList.toggle("is-active", tr.dataset.leadRow === lead.id);
    }
  }

  async function openDetailDrawer(leadId) {
    if (!leadId) return;
    const rev = ++salesState.detailRev;
    try {
      const lead = await api(`/sales-ops/leads/${encodeURIComponent(leadId)}`);
      if (rev !== salesState.detailRev) return;
      renderDetailDrawer(lead);
    } catch (err) {
      if (rev === salesState.detailRev) toast(err.message, true);
    }
  }

  /* ==================== Open Real Desktop Fingerprint Window ==================== */
  async function openLeadInWindow(leadId, target = "profile") {
    const item = salesState.allItems.find((it) => it.id === leadId) || (salesState.activeLead?.id === leadId ? salesState.activeLead : null);
    if (!item?.profile_id || !findProfile(item.profile_id)) {
      toast("该客户尚未绑定指纹窗口，请先在详情中选择一个销售窗口", true);
      await openDetailDrawer(leadId);
      $("sdProfileSelect")?.focus();
      return;
    }
    try {
      const res = await api(`/sales-ops/leads/${encodeURIComponent(leadId)}/open-chat`, {
        method: "POST",
        body: JSON.stringify({ profile_id: item.profile_id, target }),
      });
      if (res.navigation?.warning) toast(res.navigation.warning, true);
      else toast(`已在指纹窗口「${res.profile_name}」打开${target === "post" ? "原帖" : "客户主页"}`);
      if (typeof refresh === "function") refresh({ silent: true });
      if (salesState.activeLeadId === leadId && !$("salesDetailDrawer").hidden) {
        openDetailDrawer(leadId);
      }
    } catch (err) {
      toast(err.message, true);
    }
  }

  /* ==================== Overview Load & Public Handoffs ==================== */
  async function loadSalesHub() {
    const rev = ++salesState.overviewRev;
    try {
      const data = await api("/sales-ops/overview?view=inbox");
      if (rev !== salesState.overviewRev) return;
      salesState.allItems = data.items || [];
      salesState.discoveryJobs = data.discovery_jobs || [];
      salesState.summary = data.summary || {};
      populateProfileSelects();
      populateJobFilter();
      applyFilters();
      if (salesState.activeLeadId && !$("salesDetailDrawer").hidden) {
        const stillExists = salesState.allItems.some((it) => it.id === salesState.activeLeadId);
        if (!stillExists) closeDetailDrawer();
      }
    } catch (err) {
      if (rev === salesState.overviewRev) toast(err.message, true);
    }
  }

  window.loadSalesHub = loadSalesHub;
  window.clearSalesJobFilterIf = (jobId) => {
    if (!jobId || salesState.jobFilter !== jobId) return;
    salesState.jobFilter = "";
    if ($("salesJobFilter")) $("salesJobFilter").value = "";
    syncJobBanner();
  };
  window.openCommentCustomer = async (leadId) => {
    go("sales-hub");
    salesState.stageGroup = "";
    salesState.jobFilter = "";
    for (const id of ["salesSearchInput", "salesJobFilter", "salesChannelFilter", "salesProfileFilter", "salesTierFilter"]) {
      if ($(id)) $(id).value = "";
    }
    await loadSalesHub();
    if (leadId) await openDetailDrawer(leadId);
  };
  window.openLeadTableForJob = async (jobId) => {
    go("sales-hub");
    salesState.stageGroup = "";
    salesState.jobFilter = jobId || "";
    for (const id of ["salesSearchInput", "salesChannelFilter", "salesProfileFilter", "salesTierFilter"]) {
      if ($(id)) $(id).value = "";
    }
    await loadSalesHub();
  };
  // Compatibility alias for callers expecting the previous handoff function name.
  window.openOutreachForLeads = async (leadIds = []) => {
    go("sales-hub");
    await loadSalesHub();
    if (leadIds?.length === 1) await openDetailDrawer(leadIds[0]);
  };

  /* ==================== Event Bindings ==================== */
  $("salesGoDiscoveryBtn")?.addEventListener("click", () => go("sales-comments"));
  $("salesEmptyDiscoveryBtn")?.addEventListener("click", () => go("sales-comments"));

  $("salesRefreshBtn")?.addEventListener("click", () => loadSalesHub());
  $("salesStageBar")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-stage-group]");
    if (!btn) return;
    salesState.stageGroup = btn.dataset.stageGroup || "";
    applyFilters();
  });

  let searchTimer = null;
  $("salesSearchInput")?.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(applyFilters, 140);
  });
  $("salesJobFilter")?.addEventListener("change", (e) => {
    salesState.jobFilter = e.target.value || "";
    applyFilters();
  });
  for (const id of ["salesChannelFilter", "salesProfileFilter", "salesTierFilter"]) {
    $(id)?.addEventListener("change", applyFilters);
  }
  $("salesJobBannerClear")?.addEventListener("click", () => {
    salesState.jobFilter = "";
    if ($("salesJobFilter")) $("salesJobFilter").value = "";
    applyFilters();
  });
  $("salesJobBannerOpen")?.addEventListener("click", () => {
    const jid = salesState.jobFilter;
    if (jid && jid !== "__manual__" && window.salesComments?.openJob) window.salesComments.openJob(jid);
    else go("sales-comments");
  });
  $("salesEmptyResetBtn")?.addEventListener("click", resetAllFilters);

  // Table row interactions: checkboxes, inline stage/tier edits, open window, filter by job, detail drawer.
  $("salesCheckAll")?.addEventListener("change", (e) => {
    if (e.target.checked) {
      for (const it of salesState.items) salesState.selectedIds.add(it.id);
    } else {
      salesState.selectedIds.clear();
    }
    renderTable();
  });

  $("salesTableBody")?.addEventListener("change", async (e) => {
    const chk = e.target.closest("[data-lead-check]");
    if (chk) {
      const id = chk.dataset.leadCheck;
      if (chk.checked) salesState.selectedIds.add(id);
      else salesState.selectedIds.delete(id);
      chk.closest("tr")?.classList.toggle("is-selected", chk.checked);
      syncBatchBar();
      return;
    }
    const stageSel = e.target.closest("[data-inline-stage]");
    if (stageSel) {
      const id = stageSel.dataset.inlineStage;
      const stage = stageSel.value;
      const stageWrap = stageSel.closest(".sales-pill-select");
      if (stageWrap) stageWrap.dataset.stage = stage;
      try {
        const updated = await api(`/sales-ops/leads/${encodeURIComponent(id)}`, {
          method: "PATCH",
          body: JSON.stringify({ stage }),
        });
        const idx = salesState.allItems.findIndex((it) => it.id === id);
        if (idx >= 0) salesState.allItems[idx] = { ...salesState.allItems[idx], ...updated };
        applyFilters();
        if (salesState.activeLeadId === id && !$("salesDetailDrawer").hidden) renderDetailDrawer(updated);
      } catch (err) {
        toast(err.message, true);
        loadSalesHub();
      }
      return;
    }
    const tierSel = e.target.closest("[data-inline-tier]");
    if (tierSel) {
      const id = tierSel.dataset.inlineTier;
      const intent_tier = tierSel.value;
      const tierWrap = tierSel.closest(".sales-tier-select");
      if (tierWrap) tierWrap.dataset.tier = intent_tier;
      try {
        const updated = await api(`/sales-ops/leads/${encodeURIComponent(id)}`, {
          method: "PATCH",
          body: JSON.stringify({ intent_tier }),
        });
        const idx = salesState.allItems.findIndex((it) => it.id === id);
        if (idx >= 0) salesState.allItems[idx] = { ...salesState.allItems[idx], ...updated };
        if (salesState.activeLeadId === id && !$("salesDetailDrawer").hidden) renderDetailDrawer(updated);
      } catch (err) {
        toast(err.message, true);
        loadSalesHub();
      }
    }
  });

  async function copyLeadHandle(text, btn) {
    if (!text) return;
    let ok = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (_) {}
    if (!ok) {
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.cssText = "position:fixed;opacity:0;pointer-events:none";
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand("copy");
        ta.remove();
      } catch (_) {}
    }
    if (!ok) {
      toast("复制失败，请手动复制", true);
      return;
    }
    if (btn) {
      const use = btn.querySelector("use");
      btn.classList.add("is-copied");
      if (use) use.setAttribute("href", "#i-check");
      clearTimeout(btn._copyTimer);
      btn._copyTimer = setTimeout(() => {
        btn.classList.remove("is-copied");
        if (use) use.setAttribute("href", "#i-copy");
      }, 1300);
    }
    toast(`已复制 ${text}`);
  }

  $("salesTableBody")?.addEventListener("click", (e) => {
    if (e.target.closest("input, select, option, .sales-pill-select, .sales-tier-select")) return;
    const copyBtn = e.target.closest("[data-copy-text]");
    if (copyBtn) {
      e.stopPropagation();
      copyLeadHandle(copyBtn.dataset.copyText || "", copyBtn);
      return;
    }
    const jobBtn = e.target.closest("[data-filter-job]");
    if (jobBtn) {
      salesState.jobFilter = jobBtn.dataset.filterJob || "";
      if ($("salesJobFilter")) $("salesJobFilter").value = salesState.jobFilter;
      applyFilters();
      return;
    }
    const openBtn = e.target.closest("[data-open-lead]");
    if (openBtn) {
      openLeadInWindow(openBtn.dataset.openLead, openBtn.dataset.openTarget || "profile");
      return;
    }
    const detailBtn = e.target.closest("[data-open-detail]");
    if (detailBtn) {
      openDetailDrawer(detailBtn.dataset.openDetail);
      return;
    }
    const row = e.target.closest("[data-lead-row]");
    if (row && window.getSelection().isCollapsed) {
      openDetailDrawer(row.dataset.leadRow);
    }
  });

  // Batch actions
  $("salesBatchStage")?.addEventListener("change", async (e) => {
    const stage = e.target.value;
    e.target.value = "";
    if (!stage || !salesState.selectedIds.size) return;
    try {
      const res = await api("/sales-ops/leads/batch", {
        method: "POST",
        body: JSON.stringify({ action: "update", lead_ids: [...salesState.selectedIds], stage }),
      });
      toast(`已批量更新 ${res.updated} 位客户状态`);
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });

  $("salesBatchProfile")?.addEventListener("change", async (e) => {
    const profile_id = e.target.value;
    e.target.value = "";
    if (!profile_id || !salesState.selectedIds.size) return;
    try {
      const res = await api("/sales-ops/leads/batch", {
        method: "POST",
        body: JSON.stringify({ action: "update", lead_ids: [...salesState.selectedIds], profile_id }),
      });
      toast(`已为 ${res.updated} 位客户分配指纹窗口`);
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });

  function buildExportUrl(selectedOnly = false) {
    const params = new URLSearchParams();
    if (selectedOnly && salesState.selectedIds.size) {
      params.set("ids", [...salesState.selectedIds].join(","));
    } else if (salesState.items.length < salesState.allItems.length) {
      // Export the exact currently visible filtered rows (including stage groups and manual-only filter).
      params.set("ids", salesState.items.map((it) => it.id).join(","));
    }
    const qs = params.toString();
    return `/api/v1/sales-ops/export-csv${qs ? `?${qs}` : ""}`;
  }

  async function downloadCsv(selectedOnly = false) {
    if (selectedOnly && !salesState.selectedIds.size) return toast("请先勾选要导出的客户", true);
    if (!selectedOnly && !salesState.items.length) return toast("当前列表没有可导出的客户", true);
    try {
      const res = await fetch(buildExportUrl(selectedOnly), {
        headers: { Authorization: "Bearer " + TOKEN },
      });
      if (!res.ok) throw new Error(`导出失败 (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `moltskin-sales-leads-${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      toast("已导出 CSV");
    } catch (err) { toast(err.message, true); }
  }

  $("salesBatchExportBtn")?.addEventListener("click", () => downloadCsv(true));

  $("salesBatchDeleteBtn")?.addEventListener("click", async () => {
    const ids = [...salesState.selectedIds];
    if (!ids.length) return;
    if (!window.confirm(`确定删除已勾选的 ${ids.length} 位客户记录吗？`)) return;
    try {
      const res = await api("/sales-ops/leads/batch", {
        method: "POST",
        body: JSON.stringify({ action: "delete", lead_ids: ids }),
      });
      salesState.selectedIds.clear();
      if (ids.includes(salesState.activeLeadId)) closeDetailDrawer();
      toast(`已删除 ${res.deleted} 位客户`);
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });

  $("salesBatchClearBtn")?.addEventListener("click", () => {
    salesState.selectedIds.clear();
    renderTable();
  });

  // Slide-over drawer events
  $("sdCloseBtn")?.addEventListener("click", closeDetailDrawer);
  $("salesDrawerBackdrop")?.addEventListener("click", closeDetailDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("salesDetailDrawer").hidden && !document.querySelector("dialog[open]")) {
      closeDetailDrawer();
    }
  });
  $("sdOpenPostBtn")?.addEventListener("click", () => {
    if (salesState.activeLeadId) openLeadInWindow(salesState.activeLeadId, "post");
  });
  $("sdOpenProfileBtn")?.addEventListener("click", () => {
    if (salesState.activeLeadId) openLeadInWindow(salesState.activeLeadId, "profile");
  });
  $("sdDiscGoJobBtn")?.addEventListener("click", () => {
    const jid = salesState.activeLead?.discovery_job_id;
    closeDetailDrawer();
    if (jid && window.salesComments?.openJob) window.salesComments.openJob(jid);
    else go("sales-comments");
  });

  $("sdProfileForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = salesState.activeLeadId;
    if (!id) return;
    const dueRaw = $("sdDueInput").value;
    const dueIso = dueRaw ? new Date(dueRaw).toISOString() : "";
    const urlVal = $("sdConvUrlInput").value.trim();
    const payload = {
      stage: $("sdStageSelect").value,
      intent_tier: $("sdTierSelect").value,
      profile_id: $("sdProfileSelect").value,
      name: $("sdNameInput").value.trim(),
      company: $("sdCompanyInput").value.trim(),
      role_title: $("sdRoleInput").value.trim(),
      followers_count: Number($("sdFollowersInput").value || 0),
      email: $("sdEmailInput").value.trim(),
      whatsapp: $("sdWhatsappInput").value.trim(),
      estimated_value: Number($("sdEstValueInput").value || 0),
      conversation_url: urlVal,
      profile_url: urlVal || salesState.activeLead?.profile_url || "",
      next_followup_at: dueIso,
      notes: $("sdNotesInput").value.trim(),
    };
    try {
      const updated = await api(`/sales-ops/leads/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      toast("客户资料已保存");
      await loadSalesHub();
      if (salesState.activeLeadId === id) renderDetailDrawer(updated);
    } catch (err) { toast(err.message, true); }
  });

  $("sdDeleteBtn")?.addEventListener("click", async () => {
    const lead = salesState.activeLead;
    if (!lead) return;
    if (!window.confirm(`确定删除客户「${lead.name}」吗？`)) return;
    try {
      await api(`/sales-ops/leads/${encodeURIComponent(lead.id)}`, { method: "DELETE" });
      salesState.selectedIds.delete(lead.id);
      closeDetailDrawer();
      toast("已删除客户");
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });

  $("sdNoteForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = salesState.activeLeadId;
    const content = $("sdNoteInput").value.trim();
    if (!id || !content) return;
    $("sdNoteAddBtn").disabled = true;
    try {
      const updated = await api(`/sales-ops/leads/${encodeURIComponent(id)}/activities`, {
        method: "POST",
        body: JSON.stringify({ kind: "note", direction: "internal", content }),
      });
      $("sdNoteInput").value = "";
      renderDetailDrawer(updated);
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
    finally { $("sdNoteAddBtn").disabled = false; }
  });

  // Import / Export / Manual Entry / Scraper Import
  function closeIoMenu() {
    const m = $("salesIoMenu");
    if (m) m.open = false;
  }
  document.addEventListener("click", (e) => {
    const m = $("salesIoMenu");
    if (m?.open && !m.contains(e.target)) m.open = false;
  });

  function openCreateModal() {
    populateProfileSelects();
    $("salesCreateForm")?.reset();
    if ($("slSnippet")) $("slSnippet").required = false;
    if ($("salesSmartConflictWarn")) $("salesSmartConflictWarn").hidden = true;
    openModal("salesCreateMask", $("slName"));
  }
  $("salesNewLeadBtn")?.addEventListener("click", openCreateModal);
  $("salesEmptyNewBtn")?.addEventListener("click", openCreateModal);
  $("slInbound")?.addEventListener("change", () => {
    if ($("slSnippet")) $("slSnippet").required = $("slInbound").checked;
  });

  $("salesSmartParseBtn")?.addEventListener("click", async () => {
    const text = ($("salesSmartText")?.value || "").trim();
    if (!text) return toast("请先粘贴客户简介或询盘文本", true);
    try {
      const res = await api("/sales-ops/parse-text", { method: "POST", body: JSON.stringify({ text }) });
      if (res.name) $("slName").value = res.name;
      if (res.channel) $("slChannel").value = res.channel;
      if (res.company) $("slCompany").value = res.company;
      if (res.role_title) $("slRole").value = res.role_title;
      if (res.email) $("slEmail").value = res.email;
      if (res.intent_tier) $("slTier").value = res.intent_tier;
      if (res.estimated_value) $("slEstValue").value = String(res.estimated_value);
      if (res.profile_url || res.conversation_url) $("slConvUrl").value = res.conversation_url || res.profile_url;
      if (!$("slSnippet").value) $("slSnippet").value = (res.last_message_snippet || res.notes || text).slice(0, 1000);
      const cw = $("salesSmartConflictWarn");
      if (cw) {
        if (res.conflicts && res.conflicts.length) {
          cw.hidden = false;
          cw.textContent = `客户表中已存在相似记录：${res.conflicts.map((c) => c.name).join("、")}`;
        } else {
          cw.hidden = true;
        }
      }
      toast("已自动识别并填入字段");
    } catch (err) { toast(err.message, true); }
  });

  $("salesCreateForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const url = $("slConvUrl").value.trim();
    const inbound = $("slInbound").checked;
    const payload = {
      name: $("slName").value.trim(),
      channel: $("slChannel").value,
      company: $("slCompany").value.trim(),
      role_title: $("slRole").value.trim(),
      email: $("slEmail").value.trim(),
      profile_id: $("slProfileBind").value,
      intent_tier: $("slTier").value,
      estimated_value: Number($("slEstValue").value || 0),
      profile_url: url,
      conversation_url: url,
      stage: inbound ? "chatting" : "to_contact",
      last_message_snippet: $("slSnippet").value.trim(),
      notes: $("slSnippet").value.trim(),
      inbound,
      source_type: "manual",
    };
    try {
      const created = await api("/sales-ops/leads", { method: "POST", body: JSON.stringify(payload) });
      closeModal("salesCreateMask");
      toast(`已录入客户「${created.name}」`);
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });

  function triggerCsvImport() {
    closeIoMenu();
    const inp = $("salesCsvFileInput");
    if (inp) {
      inp.value = "";
      inp.click();
    }
  }
  $("salesImportCsvBtn")?.addEventListener("click", triggerCsvImport);
  $("salesEmptyImportBtn")?.addEventListener("click", triggerCsvImport);

  $("salesCsvFileInput")?.addEventListener("change", async (e) => {
    const file = e.target?.files?.[0];
    if (!file) return;
    e.target.value = "";
    const fd = new FormData();
    fd.append("file", file);
    try {
      const resp = await fetch("/api/v1/sales-ops/import-csv", {
        method: "POST",
        headers: { Authorization: "Bearer " + TOKEN },
        body: fd,
      });
      let body = null;
      try { body = await resp.json(); } catch (_) {}
      if (!resp.ok || (body && body.error)) throw new Error(body?.error?.message || `导入失败 (${resp.status})`);
      const d = body?.data || {};
      $("scCsvTotal").textContent = String(d.total ?? "—");
      $("scCsvAdded").textContent = String(d.created || 0);
      $("scCsvDup").textContent = String(d.skipped_duplicate || 0);
      $("scCsvEmpty").textContent = String(d.skipped_empty || 0);
      $("scCsvErrors").textContent = String(d.invalid || 0) +
        (d.invalid_lines?.length ? " (#" + d.invalid_lines.join(", #") + ")" : "");
      $("scCsvRemaining").textContent = String(d.remaining || 0);
      $("scCsvSimilar").textContent = String(d.similar_phone || 0);
      openModal("salesCsvReport");
      await loadSalesHub();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("salesExportCsvBtn")?.addEventListener("click", () => {
    closeIoMenu();
    downloadCsv(false);
  });

  $("salesImportScraperBtn")?.addEventListener("click", async () => {
    closeIoMenu();
    populateProfileSelects();
    try {
      const data = await api("/sales-ops/overview?view=import");
      const jobs = data.scraper_jobs || [];
      const sel = $("salesScraperJobSelect");
      if (!jobs.length) {
        toast("暂无可导入的数据采集任务", true);
        return;
      }
      sel.innerHTML = jobs.map(
        (j) => `<option value="${esc(j.id)}">${esc(j.name || j.platform || j.id)} (${j.total_items || 0} 条)</option>`
      ).join("");
      openModal("salesScraperMask", sel);
    } catch (err) { toast(err.message, true); }
  });

  $("salesScraperConfirmBtn")?.addEventListener("click", async () => {
    const job_id = $("salesScraperJobSelect")?.value || "";
    if (!job_id) return toast("请选择采集任务", true);
    try {
      const res = await api("/sales-ops/import-scraper", {
        method: "POST",
        body: JSON.stringify({
          job_id,
          profile_id: $("salesScraperProfileSelect")?.value || "",
          min_followers: Number($("salesScraperMinFollowers")?.value || 0),
          default_tier: $("salesScraperDefaultTier")?.value || "",
          only_with_contact: Boolean($("salesScraperOnlyContact")?.checked),
        }),
      });
      closeModal("salesScraperMask");
      toast(`已导入 ${res.created || 0} 位客户（跳过重复 ${res.skipped_duplicate || 0}）`);
      await loadSalesHub();
    } catch (err) { toast(err.message, true); }
  });

  if (state.page === "sales-hub") loadSalesHub();
})();
