/* ---------------- 分组 ---------------- */
function renderGroups() {
  if (!$("groupRows")) return;
  const allGroups = state.groups || [];
  const allProfiles = state.profiles || [];
  const ungroupedProfs = allProfiles.filter((p) => !p.group);
  const groupedCnt = allProfiles.length - ungroupedProfs.length;
  const runningCnt = allProfiles.filter((p) => p.status === "running").length;
  const totalProfs = allProfiles.length;
  const groupedPct = totalProfs > 0 ? Math.min(100, (groupedCnt / totalProfs) * 100) : 0;

  if ($("groupsQuota")) {
    $("groupsQuota").innerHTML = `
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">分组总数</span><span class="quota-meta">矩阵目录</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${allGroups.length.toLocaleString("zh-CN")}</strong><span class="quota-limit">个分组</span></div></div>
        <div class="quota-track" aria-hidden="true"><span style="width:${allGroups.length ? 100 : 0}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">已归组窗口</span><span class="quota-meta">${totalProfs ? Math.round(groupedPct) + "%" : "0%"}</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${groupedCnt.toLocaleString("zh-CN")}</strong><span class="quota-limit">/ ${totalProfs.toLocaleString("zh-CN")}</span></div></div>
        <div class="quota-track" aria-hidden="true"><span style="width:${groupedPct.toFixed(1)}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">运行中环境</span><span class="quota-meta">在线活跃</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${runningCnt.toLocaleString("zh-CN")}</strong><span class="quota-limit">个实例</span></div></div>
        <div class="quota-track" aria-hidden="true"><span style="width:${totalProfs ? Math.min(100, (runningCnt / totalProfs) * 100).toFixed(1) : 0}%"></span></div>
      </div>
      <div class="quota-card">
        <div class="quota-top"><span class="quota-label">未归组窗口</span><span class="quota-meta">${ungroupedProfs.length ? "待归类" : "全部已归组"}</span></div>
        <div class="quota-main"><div class="quota-value"><strong>${ungroupedProfs.length.toLocaleString("zh-CN")}</strong><span class="quota-limit">个环境</span></div></div>
        <div class="quota-track" aria-hidden="true"><span style="width:${totalProfs ? Math.min(100, (ungroupedProfs.length / totalProfs) * 100).toFixed(1) : 0}%"></span></div>
      </div>`;
  }

  const q = ($("groupSearch")?.value || "").trim().toLowerCase();
  const rows = q ? allGroups.filter((g) => (g.name || "").toLowerCase().includes(q)) : allGroups;
  if ($("groupResultCount")) {
    $("groupResultCount").textContent = q ? `匹配 ${rows.length} / ${allGroups.length} 个分组` : `共 ${allGroups.length} 个分组`;
  }

  const renderMemberStack = (members, groupId = "__none__") => {
    if (!members.length) return `<span class="dim" style="font-size:12px">暂无窗口</span>`;
    const sorted = members.toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
    const runInGrp = sorted.filter((m) => m.status === "running").length;
    const shown = sorted.slice(0, 3);
    const chips = shown.map((m) => {
      const dotCls = m.status === "running" ? "running" : m.status === "crashed" ? "crashed" : "";
      const seq = profileSeq(m.id);
      return `<button type="button" class="group-member-chip" data-member-detail="${esc(m.id)}" title="查看窗口 #${seq} · ${esc(m.name)}">
        <span class="group-member-dot ${dotCls}" aria-hidden="true"></span>
        <span class="group-member-seq">#${seq}</span>
        <span class="group-member-name">${esc(m.name)}</span>
      </button>`;
    }).join("");
    const moreBtn = sorted.length > 3
      ? `<button type="button" class="group-member-more" data-group-open="${esc(groupId)}" title="查看全部 ${sorted.length} 个窗口">+${sorted.length - 3}</button>`
      : "";
    const runBadge = runInGrp ? `<span class="group-run-pill">${runInGrp} 运行中</span>` : "";
    return `<div class="group-members">${chips}${moreBtn}${runBadge}</div>`;
  };

  if (!allGroups.length) {
    $("groupRows").innerHTML = `<tr><td colspan="6"><div class="panel-empty-clean"><span class="empty-badge">${icon("folder")}</span><strong>还没有创建分组</strong><span>按业务线、社媒赛道或店铺团队归类浏览器环境</span></div></td></tr>`;
    return;
  }

  const groupRowsHtml = rows.map((g, i) => {
    const members = allProfiles.filter((p) => p.group?.id === g.id);
    const cnt = g.profile_count ?? members.length;
    return `<tr>
      <td class="dim mono">${String(i + 1).padStart(2, "0")}</td>
      <td><div class="group-identity"><span class="group-ico">${icon("folder")}</span><button type="button" class="group-name-btn" data-group-open="${esc(g.id)}">${esc(g.name)}</button></div></td>
      <td>${renderMemberStack(members, g.id)}</td>
      <td><span class="proxy-use-pill ${cnt ? "" : "zero"}">${cnt ? `${cnt} 窗口` : "0"}</span></td>
      <td class="muted mono nowrap" style="font-size:12px">${esc(fmtTime(g.created_at))}</td>
      <td>
        <div class="action-cell">
          <button class="btn small" type="button" data-group-members="${esc(g.id)}">管理窗口</button>
          <button class="btn small" type="button" data-group-open="${esc(g.id)}">查看</button>
          <button class="btn small" type="button" data-group-rename="${esc(g.id)}">重命名</button>
          <button class="icon-btn danger" type="button" data-group-del="${esc(g.id)}" aria-label="删除分组">${icon("trash")}</button>
        </div>
      </td>
    </tr>`;
  }).join("");

  const ungroupedHtml = !q ? `<tr class="group-ungrouped-row">
      <td class="dim mono">—</td>
      <td><div class="group-identity"><span class="group-ico dashed">${icon("folder")}</span><button type="button" class="group-name-btn muted" data-group-open="__none__">未归组环境</button></div></td>
      <td>${renderMemberStack(ungroupedProfs, "__none__")}</td>
      <td><span class="proxy-use-pill ${ungroupedProfs.length ? "" : "zero"}">${ungroupedProfs.length ? `${ungroupedProfs.length} 窗口` : "0"}</span></td>
      <td class="dim mono nowrap" style="font-size:12px">—</td>
      <td><div class="action-cell"><button class="btn small" type="button" data-group-open="__none__">查看</button></div></td>
    </tr>` : "";

  $("groupRows").innerHTML = (groupRowsHtml + ungroupedHtml) || `<tr><td colspan="6"><div class="panel-empty">没有匹配「${esc(q)}」的分组</div></td></tr>`;
}
if ($("groupSearch")) $("groupSearch").oninput = renderGroups;

if ($("newGroupBtn")) $("newGroupBtn").onclick = async () => {
  const name = await askText({ title: "新建分组", label: "分组名称" });
  if (!name || !name.trim()) return;
  try {
    await api("/groups", { method: "POST", body: JSON.stringify({ name: name.trim() }) });
    toast("分组已创建");
    await refresh();
    renderGroups();
  } catch (err) { toast(err.message, true); }
};

$("groupRows")?.addEventListener("click", async (e) => {
  const memberChip = e.target.closest("[data-member-detail]");
  const membersBtn = e.target.closest("[data-group-members]");
  const rename = e.target.closest("[data-group-rename]");
  const del = e.target.closest("[data-group-del]");
  const open = e.target.closest("[data-group-open]");
  if (memberChip) {
    openDetail(memberChip.dataset.memberDetail);
    return;
  }
  if (membersBtn) {
    openGroupMembersModal(membersBtn.dataset.groupMembers);
    return;
  }
  if (open) {
    state.groupId = open.dataset.groupOpen;
    go("windows");
    setTab("all");
    return;
  }
  if (rename) {
    const g = state.groups.find((x) => x.id === rename.dataset.groupRename);
    const name = await askText({ title: "重命名分组", label: "分组名称", value: g?.name || "" });
    if (!name || !name.trim()) return;
    try {
      await api(`/groups/${g.id}`, { method: "PATCH", body: JSON.stringify({ name: name.trim() }) });
      toast("已重命名");
      await refresh();
      renderGroups();
    } catch (err) { toast(err.message, true); }
  }
  if (del) {
    const g = state.groups.find((x) => x.id === del.dataset.groupDel);
    const ok = await askConfirm({
      title: "删除分组",
      text: `删除分组「<b>${esc(g?.name || "")}</b>」？组内环境会变成未分组。`,
      okText: "删除",
      danger: true,
    });
    if (!ok) return;
    try {
      await api(`/groups/${g.id}`, { method: "DELETE" });
      toast("已删除");
      await refresh();
      renderGroups();
    } catch (err) { toast(err.message, true); }
  }
});

/* ---------------- 代理 ---------------- */
function renderIpPurityBadgeHtml(p, { compact = false } = {}) {
  const score = p?.purity_score;
  const ipType = p?.ip_type || "";
  if (score == null && !ipType) {
    return compact ? "" : `<span class="dim" style="font-size:11.5px">点击检测评估</span>`;
  }
  const shortTypeLabel = ipType === "datacenter" ? "机房 IP"
    : ipType === "residential" ? "原生家宽"
    : ipType === "mobile" ? "移动蜂窝"
    : ipType === "residential_isp" ? "本土宽带"
    : (p.ip_type_label || "待识别");
  const typeLabel = p.ip_type_label || shortTypeLabel;
  const typeCls = ipType === "datacenter" ? "is-dc" : (ipType === "residential" || ipType === "mobile" || ipType === "residential_isp" ? "is-res" : "is-unk");
  const numScore = Number(score);
  const scoreCls = Number.isFinite(numScore)
    ? (numScore >= 80 ? "is-good" : (numScore >= 55 ? "is-warn" : "is-bad"))
    : "";
  const usageLabel = p.usage_label || (
    Number.isFinite(numScore)
      ? (numScore >= 80 ? "真人使用为主" : (numScore >= 55 ? "真人与代理混用" : "机器 / 爬虫高频段"))
      : ""
  );
  const orgTip = p.isp_org ? `运营商：${p.isp_org}` : "";
  const tip = [typeLabel, Number.isFinite(numScore) ? `启发式估计 ${numScore}/100（仅供参考）` : "", usageLabel, orgTip, p.exit_ip ? "点击前往 Ping0 核验" : ""].filter(Boolean).join(" · ");
  const verifyHref = p.exit_ip ? `https://ping0.cc/ip/${encodeURIComponent(p.exit_ip)}` : "";

  if (compact) {
    const scorePart = Number.isFinite(numScore) ? `<span class="px-score-pill ${scoreCls}">${numScore}分</span>` : "";
    const usagePart = usageLabel ? `<span class="px-usage-tag ${scoreCls}">${esc(usageLabel)}</span>` : "";
    return verifyHref
      ? `<a class="px-purity-link" href="${verifyHref}" target="_blank" rel="noopener" title="${esc(tip)}"><span class="px-type-tag ${typeCls}">${esc(shortTypeLabel)}</span>${scorePart}${usagePart}</a>`
      : `<span class="px-purity-link" title="${esc(tip)}"><span class="px-type-tag ${typeCls}">${esc(shortTypeLabel)}</span>${scorePart}${usagePart}</span>`;
  }

  const topHtml = `<div class="px-purity-top">
    <span class="px-type-tag ${typeCls}">${esc(shortTypeLabel)}</span>
    ${Number.isFinite(numScore) ? `<span class="px-score-pill ${scoreCls}">${numScore}分</span>` : ""}
  </div>`;
  const subHtml = usageLabel ? `<span class="px-usage-line ${scoreCls}" title="${esc(tip)}">${esc(usageLabel)}</span>` : "";
  return verifyHref
    ? `<a class="px-purity-cell-link" href="${verifyHref}" target="_blank" rel="noopener" title="${esc(tip)}">${topHtml}${subHtml}</a>`
    : `<div class="px-purity-cell-link" title="${esc(tip)}">${topHtml}${subHtml}</div>`;
}

function renderProxies() {
  const list = state.proxies || [];
  const query = $("proxySearch").value.trim().toLowerCase();
  const proto = $("proxyProtoFilter")?.value || "all";
  const status = $("proxyStatusFilter").value;
  const matched = list.filter(p =>
    (proto === "all" || (p.protocol || "").toLowerCase() === proto) &&
    (status === "all" || p.status === status) &&
    (!query || [p.name, `${p.protocol}://${p.host}:${p.port}`, p.exit_ip].some(v => v?.toLowerCase().includes(query)))
  );
  $("proxyTotal").textContent = list.length;
  $("proxyAvailable").textContent = list.filter(p => p.status === "ok" || p.status === "slow").length;
  const failedCnt = list.filter(p => p.status === "failed").length;
  $("proxyFailed").textContent = failedCnt;
  const failDot = document.querySelector("#page-proxies .proxy-indicator.failed");
  if (failDot) failDot.classList.toggle("has-err", failedCnt > 0);
  $("proxyUnchecked").textContent = list.filter(p => p.status === "unchecked").length;
  const isFiltered = Boolean(query) || status !== "all" || proto !== "all";
  $("proxyResultCount").textContent = isFiltered ? `匹配 ${matched.length} 条` : `共 ${list.length} 条`;
  $("proxyEmpty").hidden = list.length > 0;
  $("proxyNoMatches").hidden = list.length === 0 || matched.length > 0;
  $("checkAllProxies").hidden = !list.length;
  $("checkAllProxies").disabled = !list.length || $("checkAllProxies").getAttribute("aria-busy") === "true";
  $("proxyRows").innerHTML = matched.map(p => {
    const endpoint = `${p.protocol}://${p.host}:${p.port}`;
    const usedCnt = Number(p.used_by || 0);
    const conflictPlats = (() => {
      const counts = {};
      (state.profiles || []).forEach((prof) => {
        if (prof.proxy_id !== p.id) return;
        String(prof.social_platform || "").split(",").map((s) => s.trim().toLowerCase()).filter((s) => s && s !== "custom").forEach((pl) => {
          counts[pl] = (counts[pl] || 0) + 1;
        });
      });
      return Object.entries(counts).filter(([, c]) => c >= 2).map(([pl]) => (SOCIAL_PLATFORMS[pl]?.label || pl));
    })();
    const riskBadge = conflictPlats.length
      ? `<span class="proxy-risk-pill" title="同平台多窗口共用此代理：${esc(conflictPlats.join(" / "))}">关联风险</span>`
      : "";
    const countryTxt = p.country ? `${flagOf(p.country)} ${countryNameZh(p.country)}` : "";
    const flagChar = p.country ? flagOf(p.country) : "";
    const protoBadge = (p.protocol || "HTTP").toUpperCase().slice(0, 4);
    const badgeHtml = `<span class="proxy-flag-badge${flagChar ? "" : " is-code"}" title="${esc(countryTxt || protoBadge)}">${flagChar || esc(protoBadge)}<span class="proxy-flag-dot ${esc(p.status || "unchecked")}"></span></span>`;
    return `<tr>
    <td class="proxy-id-cell"><div class="proxy-identity">${badgeHtml}<div class="proxy-lines"><strong title="${esc(p.name)}">${esc(p.name)}</strong>
      <span class="mono proxy-detail" title="${esc(endpoint)}">${esc(endpoint)}</span></div></div></td>
    <td class="proxy-exit-cell" data-label="出口 IP / 地区"><div class="proxy-lines"><span class="mono">${esc(p.exit_ip || "—")}</span>
      ${countryTxt ? `<span class="proxy-detail">${countryTxt}</span>` : ""}</div></td>
    <td class="proxy-purity-cell" data-label="IP 类型 / 纯净度">${renderIpPurityBadgeHtml(p)}</td>
    <td class="proxy-state-cell"><div class="proxy-lines"><div class="proxy-state-inline"><span class="proxy-status ${esc(p.status)}">${esc(PROXY_STATUS[p.status] || p.status)}</span></div>
      ${p.latency_ms != null ? `<span class="mono proxy-detail">${esc(p.latency_ms)} ms</span>` : ""}</div></td>
    <td class="proxy-use-cell" data-label="绑定环境"><span class="proxy-use-pill ${usedCnt ? "" : "zero"}">${usedCnt ? `${usedCnt} 窗口` : "0"}</span>${riskBadge}</td>
    <td class="proxy-time-cell mono" data-label="最近检测">${esc(fmtTime(p.last_checked_at))}</td>
    <td class="proxy-action-cell"><div class="action-cell">
      <button class="btn small" data-check="${p.id}">检测</button>
      <button class="icon-btn danger" data-proxy-del="${p.id}" aria-label="删除代理">${icon("trash")}</button>
    </div></td>
  </tr>`;
  }).join("");
}

$("proxySearch").oninput = renderProxies;
if ($("proxyProtoFilter")) $("proxyProtoFilter").onchange = renderProxies;
$("proxyStatusFilter").onchange = renderProxies;
$("clearProxyFilters").onclick = () => {
  $("proxySearch").value = "";
  if ($("proxyProtoFilter")) $("proxyProtoFilter").value = "all";
  $("proxyStatusFilter").value = "all";
  renderProxies();
  $("proxySearch").focus();
};

function showProxyForm(open) {
  $("proxyForm").hidden = !open;
  $("toggleProxyForm").setAttribute("aria-expanded", String(open));
  (open ? $("pName") : $("toggleProxyForm")).focus();
}
$("toggleProxyForm").onclick = () => {
  showProxyForm($("proxyForm").hidden);
};
$("emptyProxyAdd").onclick = () => showProxyForm(true);
$("cancelProxy").onclick = () => showProxyForm(false);
$("refreshProxies").onclick = async () => { await refreshProxies(); toast("已刷新"); };

$("proxyForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    name: $("pName").value.trim(),
    protocol: $("pProtocol").value,
    host: $("pHost").value.trim(),
    port: Number($("pPort").value),
    username: $("pUser").value.trim() || null,
    password: $("pPass").value || null,
  };
  if (!payload.name || !payload.host || !payload.port) return toast("名称/主机/端口必填", true);
  try {
    const created = await api("/proxies", { method: "POST", body: JSON.stringify(payload) });
    $("pName").value = ""; $("pHost").value = ""; $("pPort").value = "";
    $("pUser").value = ""; $("pPass").value = "";
    showProxyForm(false);
    toast("已添加，正在检测…");
    await refreshProxies();
    try {
      const r = await api(`/proxies/${created.id}/check`, { method: "POST" });
      toast(r.status === "ok" ? `可用：${r.exit_ip} (${r.latency_ms}ms)` : `不可用：${r.error || r.status}`, r.status !== "ok");
    } catch (err) { toast(err.message, true); }
    await refreshProxies();
  } catch (err) { toast(err.message, true); }
});

$("proxyRows").addEventListener("click", async (e) => {
  const check = e.target.closest("[data-check]");
  const del = e.target.closest("[data-proxy-del]");
  if (check) {
    check.disabled = true; check.textContent = "检测中…";
    try {
      const r = await api(`/proxies/${check.dataset.check}/check`, { method: "POST" });
      toast(r.status === "ok" ? `可用：${r.exit_ip} (${r.latency_ms}ms)` : `不可用：${r.error || r.status}`, r.status !== "ok");
    } catch (err) { toast(err.message, true); }
    finally { await refreshProxies(); }
  }
  if (del) {
    const p = state.proxies.find((x) => x.id === del.dataset.proxyDel);
    const ok = await askConfirm({
      title: "删除代理",
      text: `删除「<b>${esc(p?.name || "")}</b>」？${p?.used_by ? "请先解绑正在使用它的浏览器环境。" : ""}`,
      okText: "删除", danger: true,
    });
    if (!ok) return;
    try {
      await api(`/proxies/${p.id}`, { method: "DELETE" });
      toast("已删除");
      await refreshProxies();
      await refresh();
    } catch (err) { toast(err.message, true); }
  }
});

$("checkAllProxies").onclick = async (e) => {
  const btn = e.currentTarget;
  if (!state.proxies.length) return toast("没有可检测的代理", true);
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  btn.querySelector("span").textContent = "检测中…";
  try {
    const data = await api("/proxies/check-batch", { method: "POST", body: JSON.stringify({ ids: state.proxies.map((p) => p.id) }) });
    const okCount = (data.results || data || []).filter((r) => r.status === "ok").length;
    toast(`检测完成，可用 ${okCount} 个`);
    await refreshProxies();
  } catch (err) { toast(err.message, true); }
  finally {
    btn.removeAttribute("aria-busy");
    btn.disabled = !state.proxies.length;
    btn.querySelector("span").textContent = "全部检测";
  }
};

async function refreshProxies() {
  state.proxies = await api("/proxies");
  renderProxies();
  fillSelects();
  setNavBadge("navProxies", state.proxies.length);
}

/* ---------------- 智能代理解析 / 本机直连 IP / 快捷改代理弹窗 ---------------- */
function formatProbeSummary(res, isDirect = false) {
  if (!res || res.status === "failed" || !res.exit_ip) {
    return `${isDirect ? "本机出口检测失败" : "代理连接失败"}：${res?.error || "无法连接目标节点"}`;
  }
  const loc = [countryNameZh(res.country), res.region, res.city].filter(Boolean).join(" · ");
  const tz = res.timezone ? ` · ${res.timezone}` : "";
  const ms = res.latency_ms != null ? ` · ${res.latency_ms}ms` : "";
  const pur = res.ip_type_label && res.purity_score != null
    ? ` · ${res.ip_type_label} (${res.purity_score}分 · ${res.usage_label || ""})`
    : "";
  const relayTag = !isDirect && res.via_system_proxy ? " · 经系统代理中转" : "";
  return `✓ ${isDirect ? "本机出口" : "代理可用"}：${res.exit_ip}${loc ? " · " + loc : ""}${tz}${ms}${pur}${relayTag}`;
}

function renderDirectIpHints() {
  const d = state.directIp;
  const flag = flagOf(d?.country);
  const globeIco = '<svg class="i" aria-hidden="true"><use href="#i-globe"/></svg>';
  const text = d?.exit_ip
    ? `系统网络（当前出口：${d.exit_ip}${d.country ? " · " + countryNameZh(d.country) : ""}${d.timezone ? " · " + d.timezone : ""}）`
    : "系统网络（跟随当前出口国家与公网 IP）";
  if ($("fDirectIpText")) $("fDirectIpText").textContent = text;
  if ($("qpDirectInfo")) $("qpDirectInfo").textContent = text;
  if ($("fDirectIpFlag")) $("fDirectIpFlag").innerHTML = flag || globeIco;
  if ($("qpDirectFlag")) $("qpDirectFlag").innerHTML = flag || globeIco;
  if ($("proxyPageDirectPill")) {
    $("proxyPageDirectPill").textContent = flag ? `${flag} 系统网络` : "系统网络";
  }
  if ($("proxyPageDirectIp")) {
    $("proxyPageDirectIp").textContent = d?.exit_ip
      ? `${d.exit_ip}${d.country ? " · " + countryNameZh(d.country) : ""}${d.timezone ? " · " + d.timezone : ""}`
      : "尚未检测出口 IP";
  }
  if ($("proxyPageDirectPurity")) {
    const html = d?.exit_ip ? renderIpPurityBadgeHtml(d, { compact: true }) : "";
    $("proxyPageDirectPurity").hidden = !html;
    $("proxyPageDirectPurity").innerHTML = html;
  }
  if ($("fDirectIpCard")) {
    $("fDirectIpCard").hidden = Boolean($("fProxy")?.value) || Boolean($("fCustomHost")?.value.trim());
  }
}

let directIpProbing = false;
async function probeSystemNetworkSilently({ force = false, channel = "ipinfo" } = {}) {
  if (!force && state.directIpProbeEnabled === false) return null;
  if (directIpProbing) return state.directIp;
  directIpProbing = true;
  try {
    const qs = `${force ? "refresh=true&" : ""}channel=${encodeURIComponent(channel || "ipinfo")}`;
    const res = await api(`/network/direct-ip?${qs}`);
    if (res?.disabled) {
      state.directIpProbeEnabled = false;
      state.directIp = null;
      renderDirectIpHints();
      return res;
    }
    if (res?.exit_ip) {
      state.directIpProbeEnabled = true;
      const changed = state.directIp?.exit_ip !== res.exit_ip || state.directIp?.country !== res.country;
      state.directIp = res;
      if (changed) {
        renderDirectIpHints();
        renderList();
      }
    }
    return res;
  } catch {
    return null;
  } finally {
    directIpProbing = false;
  }
}

async function loadDirectIp(channel) {
  try {
    const res = await api(`/network/direct-ip?refresh=true&channel=${encodeURIComponent(channel)}`);
    if (res?.exit_ip) {
      state.directIp = res;
      renderDirectIpHints();
      renderList();
    } else {
      toast(res?.error || "未能获取本机公网 IP", true);
    }
    return res;
  } catch (err) {
    toast(err.message, true);
    return null;
  }
}

function resetInlineCustomProxyFields() {
  for (const id of ["fProxyPaste", "fCustomHost", "fCustomPort", "fCustomUser", "fCustomPass", "fCustomProxyName"]) {
    if ($(id)) $(id).value = "";
  }
  if ($("fCustomProto")) $("fCustomProto").value = "http";
  if ($("fProxyChannel")) $("fProxyChannel").value = "ipinfo";
  if ($("fCustomProxyResult")) {
    $("fCustomProxyResult").hidden = true;
    $("fCustomProxyResult").textContent = "";
    $("fCustomProxyResult").className = "proxy-check-pill";
  }
  renderDirectIpHints();
}

function fillInlineCustomProxyFields(parsed) {
  $("fCustomProto").value = parsed.protocol || "http";
  $("fCustomHost").value = parsed.host || "";
  $("fCustomPort").value = parsed.port || "";
  $("fCustomUser").value = parsed.username || "";
  $("fCustomPass").value = parsed.password || "";
  if (parsed.name && !$("fCustomProxyName").value.trim()) $("fCustomProxyName").value = parsed.name;
  if (parsed.channel && $("fProxyChannel")) $("fProxyChannel").value = parsed.channel;
  $("fProxy").value = "";
  $("fNetworkSummary").textContent = `${(parsed.protocol || "http").toUpperCase()} · ${parsed.host}:${parsed.port}`;
  renderDirectIpHints();
}

async function parseIntoInlineCustomProxy(rawText, { quiet = false } = {}) {
  const text = (rawText ?? $("fProxyPaste").value).trim();
  if (!text) {
    if (!quiet) toast("请先粘贴代理内容或 curl 命令", true);
    return null;
  }
  try {
    const parsed = await api("/proxies/parse", { method: "POST", body: JSON.stringify({ text }) });
    fillInlineCustomProxyFields(parsed);
    const pill = $("fCustomProxyResult");
    pill.hidden = false;
    pill.className = "proxy-check-pill ok";
    pill.textContent = `已识别：${parsed.protocol.toUpperCase()}://${parsed.host}:${parsed.port}` +
      (parsed.username ? ` · 账号 ${parsed.username}` : "") +
      (parsed.name ? ` · 备注「${parsed.name}」` : "");
    if (!quiet) toast("已自动解析代理参数");
    return parsed;
  } catch (err) {
    if (!quiet) toast(err.message, true);
    return null;
  }
}

$("fParseProxyBtn").onclick = () => parseIntoInlineCustomProxy();
$("fProxyPaste").addEventListener("paste", () => {
  setTimeout(() => parseIntoInlineCustomProxy($("fProxyPaste").value, { quiet: true }), 20);
});
$("fCustomHost").addEventListener("input", () => {
  if ($("fCustomHost").value.trim()) $("fProxy").value = "";
  renderDirectIpHints();
});
$("fProxy").addEventListener("change", () => {
  if ($("fProxy").value) {
    resetInlineCustomProxyFields();
    if ($("fWebrtcPolicy") && $("fWebrtcPolicy").value === "standard") {
      $("fWebrtcPolicy").value = "proxy";
    }
  }
  $("fNetworkSummary").textContent = $("fProxy").selectedOptions[0]?.text || "";
  renderDirectIpHints();
});
$("fClearCustomProxyBtn").onclick = () => {
  resetInlineCustomProxyFields();
  $("fNetworkSummary").textContent = $("fProxy").selectedOptions[0]?.text || "";
};
$("fCheckDirectIpBtn").onclick = async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.textContent = "检测中…";
  await loadDirectIp($("fProxyChannel").value);
  btn.disabled = false;
  btn.textContent = "检测本机 IP";
};
$("fTestCustomProxyBtn").onclick = async (e) => {
  const btn = e.currentTarget;
  if (!$("fCustomHost").value.trim() && $("fProxyPaste").value.trim()) {
    const ok = await parseIntoInlineCustomProxy($("fProxyPaste").value);
    if (!ok) return;
  }
  const host = $("fCustomHost").value.trim();
  const port = Number($("fCustomPort").value);
  if (!host || !port) return toast("请先粘贴代理或填写主机与端口", true);
  btn.disabled = true;
  btn.textContent = "检测中…";
  const pill = $("fCustomProxyResult");
  pill.hidden = false;
  pill.className = "proxy-check-pill";
  pill.textContent = "正在通过所选渠道检测代理连通与出口归属地…";
  try {
    const res = await api("/proxies/test", {
      method: "POST",
      body: JSON.stringify({
        protocol: $("fCustomProto").value,
        host,
        port,
        username: $("fCustomUser").value.trim() || null,
        password: $("fCustomPass").value || null,
        channel: $("fProxyChannel").value,
      }),
    });
    const ok = res.status === "ok" || res.status === "slow";
    pill.className = "proxy-check-pill " + (ok ? "ok" : "err");
    pill.textContent = formatProbeSummary(res, false);
    if (ok && res.timezone && !$("fBrowserTimezone").value) $("fBrowserTimezone").value = res.timezone;
    if (ok && res.locale && !$("fBrowserLanguage").value && [...$("fBrowserLanguage").options].some(o => o.value === res.locale)) {
      $("fBrowserLanguage").value = res.locale;
    }
  } catch (err) {
    pill.className = "proxy-check-pill err";
    pill.textContent = err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "检测代理连通";
  }
};

/* 代理页手动表单中的智能粘贴与连通测试 */
async function parseIntoProxyPageForm(rawText, { quiet = false } = {}) {
  const text = (rawText ?? $("pSmartPaste").value).trim();
  if (!text) {
    if (!quiet) toast("请先粘贴代理内容", true);
    return null;
  }
  try {
    const parsed = await api("/proxies/parse", { method: "POST", body: JSON.stringify({ text }) });
    $("pProtocol").value = parsed.protocol || "http";
    $("pHost").value = parsed.host || "";
    $("pPort").value = parsed.port || "";
    $("pUser").value = parsed.username || "";
    $("pPass").value = parsed.password || "";
    if (parsed.name) $("pName").value = parsed.name;
    if (parsed.channel && $("pCheckChannel")) $("pCheckChannel").value = parsed.channel;
    const pill = $("pTestResult");
    if (pill) {
      pill.hidden = false;
      pill.className = "proxy-check-pill ok";
      pill.textContent = `已识别：${(parsed.protocol || "http").toUpperCase()}://${parsed.host}:${parsed.port}` +
        (parsed.username ? ` · 账号 ${parsed.username}` : "") +
        (parsed.name ? ` · 备注「${parsed.name}」` : "");
    }
    if (!quiet) toast("已识别并填入代理表单");
    return parsed;
  } catch (err) {
    if (!quiet) toast(err.message, true);
    return null;
  }
}
$("pSmartParseBtn").onclick = () => parseIntoProxyPageForm();
$("pSmartPaste").addEventListener("paste", () => {
  setTimeout(() => parseIntoProxyPageForm($("pSmartPaste").value, { quiet: true }), 20);
});
if ($("emptyProxyBulk")) $("emptyProxyBulk").onclick = () => $("bulkProxyBtn").click();
if ($("proxyPageRefreshDirect")) {
  $("proxyPageRefreshDirect").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    await loadDirectIp($("pCheckChannel")?.value || "ipinfo");
    btn.disabled = false;
  };
}
if ($("pTestInlineBtn")) {
  $("pTestInlineBtn").onclick = async (e) => {
    const btn = e.currentTarget;
    if (!$("pHost").value.trim() && $("pSmartPaste").value.trim()) {
      const ok = await parseIntoProxyPageForm($("pSmartPaste").value);
      if (!ok) return;
    }
    const host = $("pHost").value.trim();
    const port = Number($("pPort").value);
    if (!host || !port) return toast("请先粘贴代理或填写主机与端口", true);
    const pill = $("pTestResult");
    pill.hidden = false;
    pill.className = "proxy-check-pill";
    pill.textContent = "正在检测代理连通性与出口归属地…";
    btn.disabled = true;
    try {
      const res = await api("/proxies/test", {
        method: "POST",
        body: JSON.stringify({
          protocol: $("pProtocol").value,
          host,
          port,
          username: $("pUser").value.trim() || null,
          password: $("pPass").value || null,
          channel: $("pCheckChannel")?.value || "ipinfo",
        }),
      });
      const ok = res.status === "ok" || res.status === "slow";
      pill.className = "proxy-check-pill " + (ok ? "ok" : "err");
      pill.textContent = formatProbeSummary(res, false);
      if (ok && res.country && !$("pName").value.trim()) {
        $("pName").value = `${countryNameZh(res.country)} · ${res.exit_ip}`;
      }
    } catch (err) {
      pill.className = "proxy-check-pill err";
      pill.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  };
}

/* 行内快捷「修改代理」弹窗逻辑 */
let quickProxyProfileId = null;

function syncQuickProxyLayout() {
  const source = $("qpSourcePool").checked ? "pool" : "custom";
  const type = $("qpType").value;
  $("qpTypeField").hidden = source !== "custom";
  $("qpPoolField").hidden = source !== "pool";
  const isDirect = source === "pool" ? !$("qpPoolSelect").value : type === "direct";
  $("qpDirectCard").hidden = !isDirect;
  $("qpSmartWrap").hidden = source !== "custom";
  $("qpCustomInputs").hidden = !(source === "custom" && type !== "direct");
  $("qpTestBtn").querySelector("span").textContent = isDirect ? "检测本机 IP" : "检测代理";
}

let quickTagsState = { profileId: "", tags: [] };

function renderQuickTagsModalUI() {
  const curBox = $("quickTagsCurrent");
  const poolWrap = $("quickTagsPoolWrap");
  const poolBox = $("quickTagsPool");
  if (!curBox || !poolBox) return;

  if (!quickTagsState.tags.length) {
    curBox.innerHTML = '<span class="dim" style="font-size:12px">暂未添加标签</span>';
  } else {
    curBox.innerHTML = quickTagsState.tags.map((t) =>
      `<span class="qtag-chip">${esc(t)}<button type="button" class="qtag-rm" data-qtag-rm="${esc(t)}" aria-label="移除 ${esc(t)}"><svg class="i"><use href="#i-x"/></svg></button></span>`
    ).join("");
  }

  const allSet = new Set();
  (state.tags || []).forEach((it) => { if (it?.tag) allSet.add(it.tag); });
  (state.profiles || []).forEach((p) => (p.tags || []).forEach((t) => { if (t) allSet.add(t); }));
  quickTagsState.tags.forEach((t) => allSet.add(t));
  const pool = [...allSet];
  if (!pool.length) {
    if (poolWrap) poolWrap.hidden = true;
  } else {
    if (poolWrap) poolWrap.hidden = false;
    poolBox.innerHTML = pool.map((t) => {
      const on = quickTagsState.tags.includes(t);
      return `<button type="button" class="qtag-pick ${on ? "on" : ""}" data-qtag-toggle="${esc(t)}">${esc(t)}</button>`;
    }).join("");
  }
}

function addQuickTagsFromInput() {
  const inp = $("quickTagsInput");
  if (!inp) return;
  const parts = inp.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
  if (!parts.length) return;
  for (const t of parts) {
    if (!quickTagsState.tags.includes(t)) quickTagsState.tags.push(t);
  }
  inp.value = "";
  renderQuickTagsModalUI();
}

function openQuickTagsModal(profileId) {
  const p = state.profiles.find((x) => x.id === profileId);
  if (!p) return;
  quickTagsState = { profileId, tags: [...(p.tags || [])] };
  if ($("quickTagsProfileName")) {
    $("quickTagsProfileName").textContent = `#${profileSeq(profileId)} · ${p.name}`;
  }
  if ($("quickTagsInput")) $("quickTagsInput").value = "";
  renderQuickTagsModalUI();
  openModal("quickTagsMask", $("quickTagsInput"));
}

$("quickTagsAddBtn")?.addEventListener("click", addQuickTagsFromInput);
$("quickTagsInput")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    addQuickTagsFromInput();
  }
});
$("quickTagsCurrent")?.addEventListener("click", (e) => {
  const rm = e.target.closest("[data-qtag-rm]");
  if (!rm) return;
  const tag = rm.dataset.qtagRm;
  quickTagsState.tags = quickTagsState.tags.filter((t) => t !== tag);
  renderQuickTagsModalUI();
});
$("quickTagsPool")?.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-qtag-toggle]");
  if (!btn) return;
  const tag = btn.dataset.qtagToggle;
  if (quickTagsState.tags.includes(tag)) {
    quickTagsState.tags = quickTagsState.tags.filter((t) => t !== tag);
  } else {
    quickTagsState.tags.push(tag);
  }
  renderQuickTagsModalUI();
});
$("quickTagsSaveBtn")?.addEventListener("click", async (e) => {
  addQuickTagsFromInput();
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    await api(`/profiles/${encodeURIComponent(quickTagsState.profileId)}`, {
      method: "PATCH",
      body: JSON.stringify({ tags: quickTagsState.tags }),
    });
    closeModal("quickTagsMask");
    toast("标签已更新");
    await refresh({ silent: true });
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

/* ---------------- 行内快捷改分组 & 分组成员管理 ---------------- */
let quickGroupState = { profileIds: [], selectedGroupId: "", fromBatch: false };

function renderQuickGroupModalUI() {
  const listEl = $("quickGroupList");
  if (!listEl) return;
  const groups = state.groups || [];
  const allProfs = state.profiles || [];
  const ungroupedCnt = allProfs.filter((p) => !p.group).length;
  const items = [
    { id: "", name: "未分组（不归属任何分组）", cnt: ungroupedCnt, isNone: true },
    ...groups.map((g) => ({
      id: g.id,
      name: g.name,
      cnt: g.profile_count ?? allProfs.filter((p) => p.group?.id === g.id).length,
      isNone: false,
    })),
  ];
  listEl.innerHTML = items.map((item) => {
    const active = String(item.id) === String(quickGroupState.selectedGroupId);
    return `<button type="button" class="qgrp-item ${active ? "active" : ""}" role="option" aria-selected="${active}" data-qgrp-pick="${esc(item.id)}">
      <span class="qgrp-main">${icon("folder")}<span class="ellipsis">${esc(item.name)}</span></span>
      <span class="qgrp-cnt">${item.cnt} 窗口${active ? " · 当前选中" : ""}</span>
    </button>`;
  }).join("");
}

function openQuickGroupModal(ids, { fromBatch = false } = {}) {
  const cleanIds = Array.isArray(ids) ? ids.filter(Boolean) : [ids].filter(Boolean);
  if (!cleanIds.length) return;
  const first = state.profiles.find((x) => x.id === cleanIds[0]);
  const initialGroupId = cleanIds.length === 1 ? (first?.group?.id || "") : (first?.group?.id || "");
  quickGroupState = { profileIds: cleanIds, selectedGroupId: initialGroupId, fromBatch };
  if ($("quickGroupTitle")) {
    $("quickGroupTitle").textContent = cleanIds.length > 1 ? `批量移动分组（${cleanIds.length} 个窗口）` : "移动分组";
  }
  if ($("quickGroupTarget")) {
    $("quickGroupTarget").textContent = cleanIds.length === 1 && first
      ? `#${profileSeq(first.id)} · ${first.name}`
      : `已选 ${cleanIds.length} 个浏览器环境`;
  }
  if ($("quickGroupNewInput")) $("quickGroupNewInput").value = "";
  renderQuickGroupModalUI();
  openModal("quickGroupMask", (state.groups || []).length ? undefined : $("quickGroupNewInput"));
}

$("quickGroupList")?.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-qgrp-pick]");
  if (!btn) return;
  quickGroupState.selectedGroupId = btn.dataset.qgrpPick || "";
  renderQuickGroupModalUI();
});

$("quickGroupList")?.addEventListener("dblclick", (e) => {
  const btn = e.target.closest("[data-qgrp-pick]");
  if (!btn) return;
  quickGroupState.selectedGroupId = btn.dataset.qgrpPick || "";
  $("quickGroupSaveBtn")?.click();
});

async function createInlineQuickGroup() {
  const raw = ($("quickGroupNewInput")?.value || "").trim();
  if (!raw) return null;
  const existing = (state.groups || []).find((g) => (g.name || "").trim() === raw);
  if (existing) {
    quickGroupState.selectedGroupId = existing.id;
    $("quickGroupNewInput").value = "";
    renderQuickGroupModalUI();
    return existing.id;
  }
  const created = await api("/groups", { method: "POST", body: JSON.stringify({ name: raw }) });
  state.groups = [...(state.groups || []), { ...created, profile_count: 0 }];
  fillSelects();
  quickGroupState.selectedGroupId = created.id;
  $("quickGroupNewInput").value = "";
  renderQuickGroupModalUI();
  return created.id;
}

$("quickGroupCreateBtn")?.addEventListener("click", async (e) => {
  const raw = ($("quickGroupNewInput")?.value || "").trim();
  if (!raw) {
    $("quickGroupNewInput")?.focus();
    return toast("请先输入新分组名称", true);
  }
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    await createInlineQuickGroup();
    toast(`已创建并选中分组「${raw}」`);
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

$("quickGroupNewInput")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    $("quickGroupSaveBtn")?.click();
  }
});

$("quickGroupSaveBtn")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    if (($("quickGroupNewInput")?.value || "").trim()) {
      await createInlineQuickGroup();
    }
    const targetGroupId = quickGroupState.selectedGroupId || null;
    const ids = quickGroupState.profileIds;
    if (ids.length === 1 && !quickGroupState.fromBatch) {
      await api(`/profiles/${encodeURIComponent(ids[0])}`, {
        method: "PATCH",
        body: JSON.stringify({ group_id: targetGroupId }),
      });
    } else {
      const moveRes = typeof window.postProfilesBatch === "function"
        ? await window.postProfilesBatch("move", ids, { group_id: targetGroupId })
        : await api("/profiles/batch", {
            method: "POST",
            body: JSON.stringify({ action: "move", ids, group_id: targetGroupId }),
          });
      const okCnt = Number(moveRes?.ok || 0);
      const failCnt = Number(moveRes?.failed || 0);
      const firstFail = (moveRes?.results || []).find((r) => !r.ok)?.error?.message || "";
      if (quickGroupState.fromBatch) {
        for (const r of (moveRes?.results || [])) if (r.ok) state.selected.delete(r.id);
      }
      const gName = targetGroupId ? ((state.groups || []).find((g) => g.id === targetGroupId)?.name || "目标分组") : "未分组";
      closeModal("quickGroupMask");
      if (okCnt === 0) {
        toast(`移动分组未生效（0 个窗口受影响）${firstFail ? `：${firstFail}` : ""}`, true);
      } else if (failCnt > 0) {
        toast(`已移入「${gName}」${okCnt} 个，失败 ${failCnt} 个${firstFail ? `（${firstFail}）` : ""}`, true);
      } else {
        toast(targetGroupId ? `已归入分组「${gName}」（${okCnt} 个窗口）` : `已移出分组（${okCnt} 个窗口）`);
      }
      await refresh({ silent: true });
      return;
    }
    const gName = targetGroupId ? ((state.groups || []).find((g) => g.id === targetGroupId)?.name || "目标分组") : "未分组";
    closeModal("quickGroupMask");
    toast(targetGroupId ? `已归入分组「${gName}」` : "已移出分组（设为未分组）");
    await refresh({ silent: true });
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

let groupMembersState = { groupId: "", groupName: "", selectedIds: new Set(), search: "" };

function updateGroupMembersSummary() {
  if ($("groupMembersSummary")) {
    $("groupMembersSummary").textContent = `已勾选 ${groupMembersState.selectedIds.size} / ${(state.profiles || []).length} 个窗口归入「${groupMembersState.groupName}」`;
  }
}

function renderGroupMembersModalUI() {
  const box = $("groupMembersList");
  if (!box) return;
  const q = (groupMembersState.search || "").trim().toLowerCase();
  const sorted = (state.profiles || []).toSorted((a, b) => profileSeq(a.id) - profileSeq(b.id));
  const visible = q
    ? sorted.filter((p) => [p.name, p.account_username, p.remark, p.group?.name].some((v) => String(v || "").toLowerCase().includes(q)))
    : sorted;
  if (!visible.length) {
    box.innerHTML = `<div class="panel-empty-clean" style="padding:24px 12px"><span>${sorted.length ? "没有匹配的浏览器窗口" : "还没有创建浏览器窗口"}</span></div>`;
  } else {
    box.innerHTML = visible.map((p) => {
      const checked = groupMembersState.selectedIds.has(p.id);
      const otherGrp = p.group && p.group.id !== groupMembersState.groupId ? p.group.name : "";
      const curNote = p.group?.id === groupMembersState.groupId
        ? `<span class="tag" style="margin:0">已在当前组</span>`
        : otherGrp
          ? `<span class="tag" style="margin:0">原属：${esc(otherGrp)}</span>`
          : `<span class="dim" style="font-size:11.5px">未分组</span>`;
      return `<label class="gmem-row">
        <input type="checkbox" data-gmem-id="${esc(p.id)}" ${checked ? "checked" : ""}>
        <span class="mono dim" style="font-size:11.5px">#${profileSeq(p.id)}</span>
        <span style="font-weight:550;flex:1;min-width:0" class="ellipsis">${esc(p.name)}${p.account_username ? ` <span class="muted" style="font-weight:400">(${esc(p.account_username)})</span>` : ""}</span>
        ${curNote}
      </label>`;
    }).join("");
  }
  updateGroupMembersSummary();
}

function openGroupMembersModal(groupId) {
  const grp = (state.groups || []).find((g) => g.id === groupId);
  if (!grp) return;
  const inGrp = (state.profiles || []).filter((p) => p.group?.id === groupId).map((p) => p.id);
  groupMembersState = {
    groupId,
    groupName: grp.name,
    selectedIds: new Set(inGrp),
    search: "",
  };
  if ($("groupMembersTitle")) $("groupMembersTitle").textContent = `管理分组成员 · ${grp.name}`;
  if ($("groupMembersSearch")) $("groupMembersSearch").value = "";
  renderGroupMembersModalUI();
  openModal("groupMembersMask", $("groupMembersSearch"));
}

$("windowEmptyAssignGroup")?.addEventListener("click", (e) => {
  const gid = e.currentTarget.dataset.groupId || state.groupId;
  if (gid && gid !== "__none__") openGroupMembersModal(gid);
});

$("groupMembersSearch")?.addEventListener("input", (e) => {
  groupMembersState.search = e.target.value;
  renderGroupMembersModalUI();
});

$("groupMembersList")?.addEventListener("change", (e) => {
  const cb = e.target.closest("[data-gmem-id]");
  if (!cb) return;
  if (cb.checked) groupMembersState.selectedIds.add(cb.dataset.gmemId);
  else groupMembersState.selectedIds.delete(cb.dataset.gmemId);
  updateGroupMembersSummary();
});

$("gmemSelectUngrouped")?.addEventListener("click", () => {
  for (const p of state.profiles || []) {
    if (!p.group || p.group.id === groupMembersState.groupId) groupMembersState.selectedIds.add(p.id);
  }
  renderGroupMembersModalUI();
});

$("gmemSelectAll")?.addEventListener("click", () => {
  for (const p of state.profiles || []) groupMembersState.selectedIds.add(p.id);
  renderGroupMembersModalUI();
});

$("gmemClearAll")?.addEventListener("click", () => {
  groupMembersState.selectedIds.clear();
  renderGroupMembersModalUI();
});

$("groupMembersSaveBtn")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    const res = await api(`/groups/${encodeURIComponent(groupMembersState.groupId)}/members`, {
      method: "PUT",
      body: JSON.stringify({ profile_ids: [...groupMembersState.selectedIds] }),
    });
    closeModal("groupMembersMask");
    toast(`已更新分组「${groupMembersState.groupName}」（共 ${res.profile_count} 个窗口）`);
    await refresh({ silent: true });
    if (state.page === "groups") renderGroups();
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

function openQuickProxyModal(profileId, seqLabel = "") {
  const p = state.profiles.find((x) => x.id === profileId);
  if (!p) return;
  if (p.status === "running") {
    return toast("请先关闭该浏览器窗口再修改代理", true);
  }
  quickProxyProfileId = profileId;
  const idx = seqLabel || profileSeq(profileId);
  $("quickProxyTitle").textContent = `修改代理（序号：${idx} · ${p.name}）`;

  // Populate pool dropdown
  const poolOpts = [["", "直连模式（不使用代理）"], ...state.proxies.map((px) => [
    px.id,
    `${px.name} · ${px.protocol.toUpperCase()}://${px.host}:${px.port}${px.exit_ip ? " (" + px.exit_ip + ")" : ""}`,
  ])];
  updateOptions($("qpPoolSelect"), poolOpts, p.proxy?.id || "");

  $("qpPasteText").value = "";
  $("qpCheckStatus").hidden = true;
  $("qpCheckStatus").textContent = "";
  $("qpCheckStatus").className = "proxy-check-pill";
  $("qpChannel").value = "ipinfo";

  if (p.proxy?.id) {
    const saved = state.proxies.find((x) => x.id === p.proxy.id) || p.proxy;
    // Retest through the saved record. Custom fields deliberately never contain a stored password.
    const reuse = saved.has_password && $("qpPoolSelect").value === saved.id;
    $(reuse ? "qpSourcePool" : "qpSourceCustom").checked = true;
    $("qpType").value = saved.protocol || "http";
    $("qpHost").value = saved.host || "";
    $("qpPort").value = saved.port || "";
    $("qpUser").value = saved.username || "";
    $("qpPass").value = "";
    $("qpName").value = saved.name || "";
  } else {
    $("qpSourceCustom").checked = true;
    $("qpType").value = "direct";
    $("qpHost").value = "";
    $("qpPort").value = "";
    $("qpUser").value = "";
    $("qpPass").value = "";
    $("qpName").value = "";
  }
  renderDirectIpHints();
  syncQuickProxyLayout();
  openModal("quickProxyMask", $("qpSourcePool").checked ? $("qpPoolSelect") : $("qpPasteText"));
}

$("qpSourceCustom").onchange = $("qpSourcePool").onchange = syncQuickProxyLayout;
$("qpType").onchange = syncQuickProxyLayout;
$("qpPoolSelect").onchange = syncQuickProxyLayout;

async function parseQuickProxyPaste(rawText, { quiet = false } = {}) {
  const text = (rawText ?? $("qpPasteText").value).trim();
  if (!text) {
    if (!quiet) toast("请先粘贴代理内容或 curl 命令", true);
    return null;
  }
  try {
    const parsed = await api("/proxies/parse", { method: "POST", body: JSON.stringify({ text }) });
    $("qpSourceCustom").checked = true;
    $("qpType").value = parsed.protocol || "http";
    $("qpHost").value = parsed.host || "";
    $("qpPort").value = parsed.port || "";
    $("qpUser").value = parsed.username || "";
    $("qpPass").value = parsed.password || "";
    $("qpName").value = parsed.name || "";
    if (parsed.channel) $("qpChannel").value = parsed.channel;
    syncQuickProxyLayout();
    const status = $("qpCheckStatus");
    status.hidden = false;
    status.className = "proxy-check-pill ok";
    status.textContent = `已解析：${parsed.protocol.toUpperCase()} · ${parsed.host}:${parsed.port}` +
      (parsed.username ? ` · 账号 ${parsed.username}` : "") +
      (parsed.name ? ` · 备注「${parsed.name}」` : "");
    if (!quiet) toast("已识别代理信息");
    return parsed;
  } catch (err) {
    if (!quiet) toast(err.message, true);
    return null;
  }
}

$("qpParseBtn").onclick = () => parseQuickProxyPaste();
$("qpPasteText").addEventListener("paste", () => {
  setTimeout(() => parseQuickProxyPaste($("qpPasteText").value, { quiet: true }), 20);
});

$("qpRefreshDirectBtn").onclick = async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.textContent = "检测中…";
  const res = await loadDirectIp($("qpChannel").value);
  if (res) {
    const status = $("qpCheckStatus");
    status.hidden = false;
    status.className = "proxy-check-pill " + (res.exit_ip ? "ok" : "err");
    status.textContent = formatProbeSummary(res, true);
  }
  btn.disabled = false;
  btn.textContent = "刷新本机 IP";
};

$("qpTestBtn").onclick = async () => {
  const btn = $("qpTestBtn");
  const source = $("qpSourcePool").checked ? "pool" : "custom";
  const channel = $("qpChannel").value;
  const status = $("qpCheckStatus");

  if ((source === "custom" && $("qpType").value === "direct" && !$("qpPasteText").value.trim()) ||
      (source === "pool" && !$("qpPoolSelect").value)) {
    btn.disabled = true;
    const res = await loadDirectIp(channel);
    status.hidden = false;
    status.className = "proxy-check-pill " + (res?.exit_ip ? "ok" : "err");
    status.textContent = formatProbeSummary(res, true);
    btn.disabled = false;
    return;
  }

  btn.disabled = true;
  status.hidden = false;
  status.className = "proxy-check-pill";
  status.textContent = "正在检测代理出口 IP 与归属地…";
  try {
    let res;
    if (source === "pool") {
      const pid = $("qpPoolSelect").value;
      res = await api(`/proxies/${pid}/check?channel=${encodeURIComponent(channel)}`, { method: "POST" });
      await refreshProxies();
      await refresh({ silent: true });
    } else {
      if (!$("qpHost").value.trim() && $("qpPasteText").value.trim()) {
        const parsed = await parseQuickProxyPaste($("qpPasteText").value);
        if (!parsed) return;
      }
      const host = $("qpHost").value.trim();
      const port = Number($("qpPort").value);
      if (!host || !port) throw new Error("请先粘贴代理内容或填写主机与端口");
      res = await api("/proxies/test", {
        method: "POST",
        body: JSON.stringify({
          protocol: $("qpType").value,
          host,
          port,
          username: $("qpUser").value.trim() || null,
          password: $("qpPass").value || null,
          channel,
        }),
      });
    }
    const ok = res.status === "ok" || res.status === "slow";
    status.className = "proxy-check-pill " + (ok ? "ok" : "err");
    status.textContent = formatProbeSummary(res, false);
  } catch (err) {
    status.className = "proxy-check-pill err";
    status.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
};

$("qpConfirmBtn").onclick = async () => {
  if (!quickProxyProfileId) return;
  const btn = $("qpConfirmBtn");
  const source = $("qpSourcePool").checked ? "pool" : "custom";
  const channel = $("qpChannel").value;
  let body;

  if (source === "pool") {
    body = { mode: "pool", proxy_id: $("qpPoolSelect").value || null, channel };
  } else {
    if ($("qpType").value === "direct" && $("qpPasteText").value.trim()) {
      const parsed = await parseQuickProxyPaste($("qpPasteText").value);
      if (!parsed) return;
    }
    if ($("qpType").value === "direct") {
      body = { mode: "direct", channel };
    } else {
      const host = $("qpHost").value.trim();
      const port = Number($("qpPort").value);
      if (!host || !port) return toast("请填写代理主机和端口", true);
      body = {
        mode: "custom",
        name: $("qpName").value.trim() || null,
        protocol: $("qpType").value,
        host,
        port,
        username: $("qpUser").value.trim() || null,
        password: $("qpPass").value || null,
        channel,
        auto_check: true,
      };
    }
  }

  btn.disabled = true;
  btn.textContent = "保存中…";
  try {
    const res = await api(`/profiles/${quickProxyProfileId}/proxy`, {
      method: "PUT",
      body: JSON.stringify(body),
    });
    closeModal("quickProxyMask");
    await refreshProxies();
    await refresh();
    if (res?.check) {
      const ok = res.check.status === "ok" || res.check.status === "slow";
      toast(ok ? `代理已生效：${res.check.exit_ip} (${countryNameZh(res.check.country)})` : `代理已绑定，但检测未通过：${res.check.error || res.check.status}`, !ok);
    } else {
      toast(body.mode === "direct" || !body.proxy_id ? "已切换为直连模式（跟随本机 IP）" : "代理已更新");
    }
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "确定";
  }
};

/* ---------------- 批量导入代理 ---------------- */
class ProxyImportError extends Error {}

function canonicalProxyHost(input) {
  if (!/^[\x21-\x7e]+$/.test(input)) throw new ProxyImportError("请输入 IP 地址或 ASCII 域名");
  const host = input.toLowerCase();
  if (/^\[[a-f\d:.]+\]$/i.test(host)) {
    try { return new URL(`http://${host}/`).hostname; }
    catch { throw new ProxyImportError("IPv6 地址无效"); }
  }
  const dns = host.replace(/\.$/, "");
  const labels = dns.split(".");
  if (dns.length > 253 || labels.some(label => !/^[a-z\d](?:[a-z\d-]{0,61}[a-z\d])?$/.test(label))) {
    throw new ProxyImportError("主机名或 IP 地址无效");
  }
  if (/^(?:\d+|0x[\da-f]*)$/.test(labels.at(-1)) &&
      (labels.length !== 4 || labels.some(part => !/^(?:0|[1-9]\d{0,2})$/.test(part) || Number(part) > 255))) {
    throw new ProxyImportError("IPv4 地址无效");
  }
  return dns;
}

function splitProxyColumns(line) {
  // Only the delimiter after the first field determines the format. A password
  // can contain other delimiters, or the same delimiter inside CSV quotes.
  const delimited = line.match(/^(?:"(?:[^"]|"")*"|[^,;"\s]+)[ \t]*([,;])/);
  if (!delimited) return line.split(/\s+/);
  const separator = delimited[1];
  const cell = separator === ","
    ? /(?:[ \t]*"((?:[^"]|"")*)"[ \t]*|([^",]*)),/y
    : /(?:[ \t]*"((?:[^"]|"")*)"[ \t]*|([^";]*));/y;
  const terminated = line + separator;
  const fields = [];
  while (cell.lastIndex < terminated.length) {
    const match = cell.exec(terminated);
    if (!match) throw new ProxyImportError("CSV 引号格式错误");
    fields.push(match[1] === undefined ? match[2].trim() : match[1].replace(/""/g, '"'));
  }
  return fields;
}

function parseProxyLine(line) {
  let protocol = "http", host, port, username = "", password = "";
  if (/^[a-z][a-z\d+.-]*:\/\//i.test(line)) {
    const url = line.match(/^([a-z][a-z\d+.-]*):\/\/(?:([^@\s/?#\\]*)@)?(\[[^\]]+\]|[^:@\s/?#\\]+):(\d+)\/?$/i);
    if (!url) throw new ProxyImportError("代理网址格式错误，需要主机和端口");
    [, protocol, , host, port] = url;
    if (url[2] !== undefined) {
      const [user, ...rest] = url[2].split(":");
      if (!user) throw new ProxyImportError("代理网址缺少用户名");
      try {
        username = decodeURIComponent(user);
        password = decodeURIComponent(rest.join(":"));
      } catch { throw new ProxyImportError("用户名或密码的百分号编码无效"); }
    }
  } else {
    const compact = line.match(/^(\[[^\]]+\]|[^\[\]:\s,;]+):([^:\s,;]+)(?::([^:]*):(.*))?$/);
    if (compact) {
      [, host, port, username = "", password = ""] = compact;
    } else {
      const fields = splitProxyColumns(line);
      const header = fields.map(field => field.toLowerCase());
      if (header[0] === "protocol") header.shift();
      if (header[0] === "host" && header[1] === "port" &&
          (header.length === 2 || (header.length === 4 && header[2] === "username" && header[3] === "password"))) return null;
      if (/^(http|https|socks5)$/i.test(fields[0])) protocol = fields.shift();
      if (fields.length !== 2 && fields.length !== 4) {
        throw new ProxyImportError("需要主机、端口；账号和密码请成对提供");
      }
      [host, port, username = "", password = ""] = fields;
    }
  }
  protocol = protocol.toLowerCase();
  if (!["http", "https", "socks5"].includes(protocol)) throw new ProxyImportError("仅支持 HTTP、HTTPS、SOCKS5");
  host = canonicalProxyHost(host);
  if (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
    throw new ProxyImportError("端口必须是 1–65535 的整数");
  }
  if (password && !username) throw new ProxyImportError("填写密码时也需要用户名");
  if ([username, password].some(part => /[\x00-\x1f\x7f-\x9f\uD800-\uDFFF]/u.test(part)) ||
      (protocol !== "socks5" && username.includes(":"))) {
    throw new ProxyImportError("用户名或密码含有无效字符");
  }
  return { protocol, host, port: Number(port), username: username || null, password };
}

function parseProxyImport(text, existing = []) {
  const key = proxy => JSON.stringify([proxy.protocol.toLowerCase(), proxy.host, Number(proxy.port)]);
  const known = new Set();
  for (const proxy of existing) {
    // A legacy record may store an IPv6 literal without URL brackets.
    const host = proxy.host.includes(":") && !proxy.host.startsWith("[") ? `[${proxy.host}]` : proxy.host;
    try { known.add(key({ ...proxy, host: canonicalProxyHost(host.trim()) })); }
    catch { /* Malformed legacy rows cannot match a valid endpoint. */ }
  }
  const seen = new Map();
  const rows = [];
  text.split(/\r\n|\r|\n/).forEach((raw, index) => {
    const value = raw.trim();
    if (!value || value.startsWith("#")) return;
    const line = index + 1;
    try {
      const item = parseProxyLine(value);
      if (!item) return;
      const endpoint = key(item);
      if (known.has(endpoint) || seen.has(endpoint)) {
        const reason = known.has(endpoint) ? "代理池中已存在" : `与第 ${seen.get(endpoint)} 行重复`;
        rows.push({ line, status: "duplicate", item: { protocol: item.protocol, host: item.host, port: item.port }, reason });
      } else {
        seen.set(endpoint, line);
        rows.push({ line, status: "valid", item });
      }
    } catch (error) {
      const reason = error instanceof ProxyImportError ? error.message : "代理格式无效";
      rows.push({ line, status: "invalid", reason });
    }
  });
  return rows;
}

let bulkProxyDraft = null;

function renderBulkProxyImport() {
  const draft = bulkProxyDraft;
  if (!draft) return;
  const rows = parseProxyImport($("bulkProxyText").value, [...state.proxies, ...draft.added]);
  for (const row of rows) {
    const issue = draft.serverIssues.get(row.line);
    if (issue) Object.assign(row, {status: issue.status, reason: issue.reason});
  }
  draft.rows = rows;
  const valid = rows.filter(row => row.status === "valid").length;
  const duplicate = rows.filter(row => row.status === "duplicate").length;
  const invalid = rows.length - valid - duplicate;
  $("bulkProxyPreview").hidden = !rows.length;
  $("bulkProxyCounts").innerHTML = `<span class="valid">可导入 ${valid} 条</span><span class="duplicate">重复 ${duplicate} 条</span><span class="invalid">无效 ${invalid} 条</span>`
    + (valid > 500 ? '<span class="invalid">请分批导入，每次最多 500 条</span>' : "");
  const labels = {valid: "有效", duplicate: "重复", invalid: "无效"};
  $("bulkProxyRows").innerHTML = rows.slice(0, draft.visible).map(row => {
    const endpoint = row.item ? `${row.item.protocol}://${row.item.host}:${row.item.port}` : "";
    const edit = row.status === "invalid" ? `<button type="button" data-line="${row.line}" aria-label="修改第 ${row.line} 行">修改</button>` : "";
    const address = endpoint ? `<code>${esc(endpoint)}</code>` : "";
    const reason = row.reason ? `<small>${esc(row.reason)}</small>` : "";
    return `<div class="preview-row" role="listitem"><span class="row-line">第 ${row.line} 行</span><span class="row-status ${row.status}">${labels[row.status]}</span>${edit}<span class="row-detail">${address}${reason}</span></div>`;
  }).join("");
  $("bulkProxyMore").hidden = rows.length <= draft.visible;
  $("bulkProxyChoose").disabled = draft.reading || draft.saving;
  $("bulkProxyFile").disabled = draft.reading || draft.saving;
  $("bulkProxyText").readOnly = draft.saving;
  $("bulkProxyMask").querySelectorAll("[data-close]").forEach(btn => { btn.disabled = draft.saving; });
  const submit = $("confirmBulkProxy");
  submit.disabled = !valid || valid > 500 || draft.reading || draft.saving;
  submit.textContent = draft.saving ? "正在导入…" : valid ? `导入 ${valid} 条有效代理` : "导入";
}

$("bulkProxyBtn").onclick = () => {
  bulkProxyDraft = {rows: [], added: [], serverIssues: new Map(), visible: 50, reading: false, saving: false};
  renderBulkProxyImport();
  openModal("bulkProxyMask", $("bulkProxyText"));
};
$("bulkProxyMore").onclick = () => {
  bulkProxyDraft.visible += 50;
  renderBulkProxyImport();
};
$("bulkProxyRows").onclick = event => {
  const edit = event.target.closest("button[data-line]");
  if (!edit || bulkProxyDraft?.saving) return;
  const textarea = $("bulkProxyText");
  const lines = textarea.value.split("\n");
  const index = Number(edit.dataset.line) - 1;
  const start = lines.slice(0, index).reduce((offset, line) => offset + line.length + 1, 0);
  textarea.focus();
  textarea.setSelectionRange(start, start + lines[index].length);
};
$("bulkProxyText").oninput = () => {
  bulkProxyDraft.serverIssues.clear();
  bulkProxyDraft.visible = 50;
  $("bulkProxyResult").textContent = "";
  renderBulkProxyImport();
};
$("bulkProxyChoose").onclick = () => $("bulkProxyFile").click();
$("bulkProxyFile").onchange = async () => {
  const draft = bulkProxyDraft;
  const file = $("bulkProxyFile").files[0];
  if (!draft || !file || draft.saving || draft.reading) return;
  $("bulkProxyFile").value = "";
  if (file.size > 2 * 1024 * 1024) {
    $("bulkProxyResult").textContent = "文件超过 2 MiB，请拆分后再选择。";
    return;
  }
  draft.reading = true;
  renderBulkProxyImport();
  try {
    const text = new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());
    if (bulkProxyDraft !== draft) return;
    if (!text.trim()) {
      $("bulkProxyResult").textContent = "文件中没有代理记录。";
      return;
    }
    const input = $("bulkProxyText");
    input.value += (input.value && !input.value.endsWith("\n") ? "\n" : "") + text;
    draft.serverIssues.clear();
    $("bulkProxyResult").textContent = `已读取 ${file.name}，请核对预览后导入。`;
  } catch {
    if (bulkProxyDraft === draft) $("bulkProxyResult").textContent = "无法读取文件，请选择 UTF-8 编码的文本文件。";
  } finally {
    draft.reading = false;
    if (bulkProxyDraft === draft) renderBulkProxyImport();
  }
};
$("confirmBulkProxy").onclick = async () => {
  const draft = bulkProxyDraft;
  if (!draft || draft.reading || draft.saving) return;
  renderBulkProxyImport();
  const valid = draft.rows.filter(row => row.status === "valid");
  if (!valid.length || valid.length > 500) return;
  const skippedInPreview = draft.rows.length - valid.length;
  const needsCorrection = draft.rows.some(row => row.status === "invalid");
  draft.saving = true;
  renderBulkProxyImport();
  try {
    const result = await api("/proxies/bulk", {
      method: "POST",
      body: JSON.stringify({proxies: valid.map(({line, item}) => ({...item, line}))}),
    });
    const skipped = new Map(result.skipped.map(row => [row.line, row]));
    for (const {line, item} of valid) {
      if (skipped.has(line)) {
        const issue = skipped.get(line);
        draft.serverIssues.set(line, {status: issue.status === "duplicate" ? "duplicate" : "invalid", reason: issue.reason});
      } else {
        draft.added.push({protocol: item.protocol, host: item.host, port: item.port});
      }
    }
    const totalSkipped = skippedInPreview + skipped.size;
    const summary = `已导入 ${result.created} 条代理` + (totalSkipped ? `，跳过 ${totalSkipped} 条` : "");
    let refreshError = false;
    try { await refreshProxies(); } catch { refreshError = true; }
    draft.saving = false;
    if (needsCorrection || skipped.size || refreshError) {
      $("bulkProxyResult").textContent = summary + (refreshError ? "。代理列表刷新失败，请稍后刷新。" : "。");
    } else {
      closeModal("bulkProxyMask");
      toast(summary);
    }
  } catch (err) {
    $("bulkProxyResult").textContent = err.message;
  } finally {
    draft.saving = false;
    if (bulkProxyDraft === draft) renderBulkProxyImport();
  }
};

