/* Moltskin AI Web Studio & Role Window Pages (Collect / Social Accounts).
 * Split from web/js/workspaces.js for clean vertical workspace isolation.
 */
(function () {
  "use strict";

  /* ---- 8. AI 防封稳定窗口生成与稳态体检 (AI Anti-Ban Stable Windows) ---- */
  const aiWebCheckCache = new Map();
  const aiCatalogCounts = new Map();
  let aiWindowMap = new Map();
  let activeAiCheckPid = "";

  const AI_BRAND_INK = {
    chatgpt: "#0d0d0d",
    claude: "#D97757",
    gemini: "#4285F4",
    grok: "#09090b",
    perplexity: "#20808D",
    deepseek: "#4D6BFE",
    muse: "#0064E0",
    cue: "#429DFA",
    hark: "#18181b",
    doubao: "#3b82f6",
  };

  function renderAiBrandMark(platformKey, meta, sizeClass) {
    const key = String(platformKey || meta?.icon || "").toLowerCase();
    const sym = key === "gemini" ? "gemini-color"
      : key === "muse" ? "muse-color"
      : key === "cue" ? "cue-color"
      : (meta?.icon || key || "web");
    const ink = AI_BRAND_INK[key] || "#0f172a";
    return `<span class="${sizeClass} aiw-bare-mark" style="color:${ink}">${brandIcon(sym)}</span>`;
  }

  function cleanAiWinTitle(w, meta) {
    let raw = String(w.name || "").trim();
    raw = raw.replace(/\s*·\s*(?:防封稳定窗|对话稳定窗|检索研究窗|实时洞察窗)(?=\s|$)/g, "").trim();
    return raw || meta.label || "AI 窗口";
  }

  function openAiWebCheckReport(report) {
    if (!report) return;
    activeAiCheckPid = report.profile_id || "";
    aiWebCheckCache.set(activeAiCheckPid, report);
    const seq = profileSeq(activeAiCheckPid);
    const titlePrefix = [seq ? `#${seq}` : "", report.name || report.platform_label].filter(Boolean).join(" ");
    if ($("aiWebCheckTitle")) $("aiWebCheckTitle").textContent = `${titlePrefix} · 环境检测报告`;
    if ($("awcSubMeta")) {
      const tStr = String(report.checked_at || "").slice(11, 19) || "刚刚";
      $("awcSubMeta").textContent = `${report.platform_label} · ${report.connection_mode || "独立环境"} · 检测时间 ${tStr}`;
    }
    const vBadge = $("awcVerdictBadge");
    if (vBadge) {
      if (report.verdict === "pass") { vBadge.className = "ops-badge ok"; vBadge.textContent = "五项检测全部通过"; }
      else if (report.verdict === "warn") { vBadge.className = "ops-badge warn"; vBadge.textContent = "可用（含优化建议）"; }
      else { vBadge.className = "ops-badge danger"; vBadge.textContent = "存在阻断项 · 已拦截启动"; }
    }
    const applyScoreBar = (numId, barId, val) => {
      const n = Math.max(0, Math.min(100, Number(val ?? 0)));
      if ($(numId)) $(numId).textContent = String(n);
      const bar = $(barId);
      if (bar) {
        bar.style.width = `${n}%`;
        bar.style.background = n >= 75 ? "#16a34a" : (n >= 55 ? "#d97706" : "#dc2626");
      }
    };
    const totSc = report.total_score ?? report.stability_score ?? 0;
    applyScoreBar("awcTotalScore", "awcTotalBar", totSc);
    applyScoreBar("awcIpScore", "awcIpBar", report.ip_score ?? totSc);
    applyScoreBar("awcFpScore", "awcFpBar", report.fp_score ?? totSc);
    if ($("awcTotalTier")) {
      $("awcTotalTier").textContent = report.score_label || (totSc >= 90 ? "极佳" : (totSc >= 75 ? "良好" : (totSc >= 55 ? "一般" : "高危")));
      $("awcTotalTier").style.color = totSc >= 75 ? "#16a34a" : (totSc >= 55 ? "#d97706" : "#dc2626");
    }
    const extBox = $("awcExternalLinks");
    if (extBox) {
      const links = Array.isArray(report.external_verify_links) ? report.external_verify_links : [];
      if (links.length) {
        extBox.hidden = false;
        extBox.innerHTML = `<span>第三方复核：</span>` + links.map((lk) =>
          `<a class="awc-ext-link" href="${esc(lk.url)}" target="_blank" rel="noopener noreferrer">${esc(lk.label)} ↗</a>`
        ).join("");
      } else {
        extBox.hidden = true;
      }
    }
    if ($("awcExitIp")) $("awcExitIp").textContent = report.exit_ip || "未连通";
    if ($("awcIspType")) {
      $("awcIspType").textContent = report.isp_org ? `${report.ip_type_label} · ${report.isp_org}` : (report.ip_type_label || "待识别");
      $("awcIspType").title = $("awcIspType").textContent;
    }
    if ($("awcGeoLatency")) {
      const geoPart = [report.country, report.timezone].filter(Boolean).join(" · ") || "—";
      const msPart = report.latency_ms != null ? `${report.latency_ms}ms` : "";
      $("awcGeoLatency").textContent = [geoPart, msPart].filter(Boolean).join(" · ");
    }
    const listEl = $("awcChecksList");
    if (listEl) {
      listEl.innerHTML = (report.checks || []).map((c) => {
        const cls = c.status === "pass" ? "ok" : (c.status === "warn" ? "warn" : "danger");
        const txt = c.status === "pass" ? "通过" : (c.status === "warn" ? "建议" : "拦截");
        return `<div class="pf-check-row">
          <div style="min-width:0">
            <div class="pf-check-title">${esc(c.label)}</div>
            <div class="pf-check-sub">${esc(c.detail)}</div>
          </div>
          <span class="ops-badge ${cls}" style="flex:none">${txt}</span>
        </div>`;
      }).join("");
    }
    const fixBtn = $("awcQuickFixBtn");
    if (fixBtn) {
      if (report.needs_harden) {
        fixBtn.hidden = false;
        fixBtn.dataset.fixAction = "harden";
        fixBtn.textContent = "⚡ 一键加固指纹";
      } else if (!report.has_proxy) {
        fixBtn.hidden = false;
        fixBtn.dataset.fixAction = "proxy";
        fixBtn.textContent = "绑定独立代理";
      } else {
        fixBtn.hidden = true;
      }
    }
    const openBtn = $("awcOpenWinBtn");
    if (openBtn) {
      openBtn.disabled = !report.can_open;
      openBtn.textContent = report.can_open ? "打开窗口" : "请先修复拦截项";
    }
    openModal("aiWebCheckMask");
  }

  window.loadAiWebHub = async function loadAiWebHub() {
    if (!state.profiles?.length && typeof refresh === "function") {
      await refresh({ silent: true }).catch(() => {});
    }
    const plat = $("aiWebPlatFilter")?.value || "all";
    const grade = $("aiWebGradeFilter")?.value || "all";
    try {
      const qs = new URLSearchParams({ platform: plat, grade });
      const d = await api(`/ai-web?${qs.toString()}`);
      const catalog = d.catalog || [];
      const rawWindows = d.windows || [];
      const windows = rawWindows.toSorted((a, b) => {
        const sa = Number(profileSeq(a.profile_id)) || 999999;
        const sb = Number(profileSeq(b.profile_id)) || 999999;
        return sa - sb;
      });
      aiCatalogCounts.clear();
      for (const c of catalog) aiCatalogCounts.set(c.key, Number(c.count || 0));
      aiWindowMap = new Map(windows.map((w) => [w.profile_id, w]));
      setNavBadge("navAiWebCount", d.total_count || 0);

      const gridEl = $("aiWebCatalogGrid");
      if (gridEl) {
        const allActive = plat === "all";
        const allPill = `<button class="aiw-plat-btn ${allActive ? "active" : ""}" type="button" role="tab" aria-selected="${allActive}" data-ai-filter-plat="all" style="padding:0 11px">
          <span>全部</span>
          <span class="aiw-plat-cnt">${Number(d.total_count || 0)}</span>
        </button>`;
        const platPills = catalog.map((c) => {
          const meta = SOCIAL_META[c.key] || { color: "#0f172a", icon: "web", label: c.label };
          const isAct = plat === c.key;
          return `<button class="aiw-plat-btn ${isAct ? "active" : ""}" type="button" role="tab" aria-selected="${isAct}" data-ai-filter-plat="${esc(c.key)}" title="筛选 ${esc(c.label)} 窗口">
            ${renderAiBrandMark(c.key, meta, "aiw-plat-ico")}
            <span>${esc(c.label)}</span>
            <span class="aiw-plat-cnt">${Number(c.count || 0)}</span>
          </button>`;
        }).join("");
        gridEl.innerHTML = allPill + platPills;
      }

      if ($("aiWebCountLabel")) {
        $("aiWebCountLabel").textContent = `共 ${windows.length} 个窗口`;
      }

      const rowsEl = $("aiWebRows");
      if (!rowsEl) return;
      if (!windows.length) {
        rowsEl.innerHTML = `<tr><td colspan="4">
          <div class="panel-empty-clean" style="padding:36px 20px">
            <span class="empty-badge"><svg class="i"><use href="#i-shield"/></svg></span>
            <strong>暂无匹配的 AI 窗口</strong>
            <span>点击右上角「新建防封窗口」即可创建独立 AI 防封环境</span>
          </div>
        </td></tr>`;
        return;
      }

      rowsEl.innerHTML = windows.map((w) => {
        const meta = SOCIAL_META[w.platform] || { color: "#0f172a", icon: "web", label: w.platform_label || w.platform };
        const seq = profileSeq(w.profile_id);
        const displayTitle = cleanAiWinTitle(w, meta);
        const isRunning = w.status === "running";
        const isBusy = state.busy.has(w.profile_id);
        const runBadge = isRunning
          ? '<span class="ops-badge ok">运行中</span>'
          : (w.hibernated ? '<span class="ops-badge">已休眠</span>' : "");

        const fullProf = (state.profiles || []).find((x) => x.id === w.profile_id);
        const extraBadges = [];
        if ((fullProf?.has_email_oauth || fullProf?.email_profile_id) && typeof formatBoundEmailBadgeLabel === "function") {
          extraBadges.push(`<span class="ops-badge" title="${esc(fullProf.has_email_oauth ? "已绑定 OAuth2 直连接码邮箱" : "已绑定接码邮箱窗")}">${esc(formatBoundEmailBadgeLabel(fullProf))}</span>`);
        }
        if (fullProf?.sms_phone && typeof formatBoundSmsBadgeLabel === "function") {
          extraBadges.push(`<span class="ops-badge" title="${esc(`已绑定手机 ${fullProf.sms_phone}`)}">${esc(formatBoundSmsBadgeLabel(fullProf))}</span>`);
        }

        const isDeepseek = w.platform === "deepseek";
        const subMetaText = w.proxy_id
          ? `${w.hardware_short} · ${w.browser_language} · ${w.browser_timezone}`
          : (isDeepseek
            ? `${w.hardware_short} · zh-CN · Asia/Shanghai`
            : `${w.hardware_short} · 绑代理后自动对齐出口语言与时区`);

        const fpSelect = `<select class="select aiw-fp-select" data-ai-fpmode="${esc(w.profile_id)}" aria-label="指纹模式">
          <option value="pure_native"${w.fp_mode === "pure_native" ? " selected" : ""}>纯净真机 · 防降智</option>
          <option value="isolated_persona"${w.fp_mode === "isolated_persona" ? " selected" : ""}>微噪隔离 · 防关联</option>
        </select>`;

        const cachedRep = aiWebCheckCache.get(w.profile_id);
        const effTotal = Number(cachedRep?.total_score ?? w.total_score ?? w.stability_score ?? 0);
        const effIp = Number(cachedRep?.ip_score ?? w.ip_score ?? 0);
        const effFp = Number(cachedRep?.fp_score ?? w.fp_score ?? 0);
        const scoreCls = effTotal >= 75 ? "is-good" : (effTotal >= 55 ? "is-fair" : "is-risk");
        const rowScoreHtml = `<button type="button" class="aiw-row-score ${scoreCls}" data-ai-check="${esc(w.profile_id)}" title="综合防封评分 ${effTotal}/100（IP 纯净度 ${effIp} · 指纹环境 ${effFp}）· 点击查看详细打分与第三方复核"><span class="sc-dot" aria-hidden="true"></span><b>${effTotal}分</b><span>· IP ${effIp} / 指纹 ${effFp}</span></button>`;
        let checkBadgeHtml = "";
        if (cachedRep) {
          const bCls = cachedRep.verdict === "pass" ? "ok" : (cachedRep.verdict === "warn" ? "warn" : "danger");
          const bTxt = cachedRep.verdict === "pass" ? "检测通过" : (cachedRep.verdict === "warn" ? "有建议" : "检测拦截");
          checkBadgeHtml = `<button type="button" class="ops-badge ${bCls} ai-quota-btn" data-ai-view-report="${esc(w.profile_id)}" title="点击查看最近一次环境检测报告">${bTxt}</button>`;
        }
        const hardenBtnHtml = w.needs_harden
          ? `<button type="button" class="ops-badge danger ai-quota-btn" data-ai-harden="${esc(w.profile_id)}" title="${esc((w.issues || []).join("；") || "点击一键修复 WebRTC 与同宿主真机指纹")}">⚡ 一键加固</button>`
          : "";

        const lockActive = Boolean(w.ip_lock);
        let proxyCellHtml = "";
        if (!w.proxy_id) {
          const bareLockChip = lockActive
            ? `<button type="button" class="ops-badge danger ai-quota-btn" data-ai-toggle-iplock="${esc(w.profile_id)}" data-locked="1" title="已开启禁直连保护（未绑代理将拦截启动），点击关闭">未绑代理禁开</button>`
            : (isDeepseek
              ? `<span class="ops-badge ok" title="DeepSeek 国内网络直连即可稳定使用">国内直连可用</span>`
              : `<span class="ops-badge warn" title="海外 AI 平台建议绑定美/新/日/英独立代理，防止直连暴露真实 IP">待绑代理</span>`);
          proxyCellHtml = `<div class="aiw-proxy-row">
            <button type="button" class="aiw-bind-proxy" data-ai-proxy="${esc(w.profile_id)}" data-seq="${seq}" ${isRunning ? "disabled" : ""} title="绑定独立住宅或 ISP 代理"><svg class="i" style="width:12px;height:12px" aria-hidden="true"><use href="#i-plus"/></svg><span>${isDeepseek ? "绑定代理" : "绑定独立代理"}</span></button>
            ${bareLockChip}${hardenBtnHtml}${checkBadgeHtml}
          </div>`;
        } else {
          const fl = flagOf(w.proxy_country);
          const cn = countryNameZh(w.proxy_country);
          const ipPart = w.proxy_exit_ip || (w.proxy_host ? `${w.proxy_host}:${w.proxy_port}` : w.proxy_name);
          const proxyLabel = [fl, cn, ipPart].filter(Boolean).join(" · ") || w.proxy_name || "独立代理";
          const lockPill = w.ip_drifted
            ? `<button type="button" class="ops-badge danger ai-quota-btn" data-ai-toggle-iplock="${esc(w.profile_id)}" data-locked="1" title="出口 IP 已偏离锁定值 ${esc(w.locked_exit_ip)}，点击解除锁定">IP 漂移已锁</button>`
            : `<button type="button" class="ops-badge ${lockActive ? "ok" : ""} ai-quota-btn" data-ai-toggle-iplock="${esc(w.profile_id)}" data-locked="${lockActive ? "1" : "0"}" title="${lockActive ? "出口 IP 漂移时自动拦截启动，点击解锁" : "锁定当前出口 IP，漂移时阻止启动"}"><svg class="i" style="width:10.5px;height:10.5px" aria-hidden="true"><use href="#i-lock"/></svg><span>${lockActive ? "已锁 IP" : "锁定 IP"}</span></button>`;
          const conflictPill = w.shared_ip_conflict
            ? `<span class="ops-badge warn" title="同平台其他窗口共用此出口 IP">共用 IP</span>`
            : "";
          proxyCellHtml = `<div class="aiw-proxy-row">
            <button type="button" class="aiw-proxy-pill" data-ai-proxy="${esc(w.profile_id)}" data-seq="${seq}" ${isRunning ? "disabled" : ""} title="点击更换代理：${esc(proxyLabel)}"><span>${esc(proxyLabel)}</span><svg class="i" aria-hidden="true"><use href="#i-edit"/></svg></button>
            ${lockPill}${conflictPill}${hardenBtnHtml}${checkBadgeHtml}
          </div>`;
        }

        return `<tr>
          <td>
            <div class="vault-site-cell">
              ${renderAiBrandMark(w.platform, meta, "vault-brand-ico")}
              <div class="vault-site-meta">
                <div style="display:flex;align-items:center;gap:5px;min-width:0;flex-wrap:wrap">
                  ${seq ? `<span class="home-seq">#${seq}</span>` : ""}
                  <span class="vault-site-title" title="${esc(w.name)}">${esc(displayTitle)}</span>
                  ${runBadge}${extraBadges.join("")}
                </div>
                <div class="vault-site-sub" title="${esc(subMetaText)}">${esc(subMetaText)}</div>
              </div>
            </div>
          </td>
          <td>
            <div>${fpSelect}</div>
            ${rowScoreHtml}
          </td>
          <td>${proxyCellHtml}</td>
          <td style="text-align:right"><div class="action-cell" style="justify-content:flex-end;gap:4px">
            <button class="btn small" type="button" data-ai-check="${esc(w.profile_id)}" title="检测代理连通、IP 类型与防降智指纹">检测</button>
            ${isRunning
              ? `<button class="btn small" type="button" data-ai-stop="${esc(w.profile_id)}" ${isBusy ? "disabled" : ""}>关闭</button>`
              : `<button class="btn small primary" type="button" data-ai-open="${esc(w.profile_id)}" ${isBusy ? "disabled" : ""}>打开</button>`}
            <button class="btn small" type="button" data-ai-io="${esc(w.profile_id)}" title="导入外部指纹/代理/Cookie 覆盖该窗口，或导出该环境">导入/导出</button>
            <button class="icon-btn" type="button" data-ai-fp="${esc(w.profile_id)}" title="编辑账号、接码邮箱/手机与指纹设置" aria-label="编辑窗口">${icon("sliders")}</button>
            <button class="icon-btn danger" type="button" data-ai-remove="${esc(w.profile_id)}" title="移入回收站" aria-label="移入回收站">${icon("trash")}</button>
          </div></td>
        </tr>`;
      }).join("");
    } catch (err) {
      toast("加载 AI 防封窗口失败：" + err.message, true);
    }
  };

  function syncRecommendedAiFpMode(plat) {
    if (!$("awFpMode")) return;
    const existingCnt = aiCatalogCounts.get(plat) || 0;
    $("awFpMode").value = existingCnt >= 1 ? "isolated_persona" : "pure_native";
  }

  function openAiWebAddModal(presetPlatform = "") {
    const curFilter = $("aiWebPlatFilter")?.value || "all";
    const chosen = SOCIAL_META[presetPlatform]
      ? presetPlatform
      : (curFilter !== "all" && SOCIAL_META[curFilter] ? curFilter : "claude");
    if ($("awPlatform")) {
      $("awPlatform").value = chosen;
    }
    syncRecommendedAiFpMode(chosen);
    if ($("awBindProfile")) {
      $("awBindProfile").innerHTML = profileOptionsHtml("新建独立防封稳定窗口（推荐）");
      $("awBindProfile").value = "";
    }
    if ($("awNameWrap")) $("awNameWrap").hidden = false;
    if ($("awName")) $("awName").value = "";
    if ($("awProxy")) {
      const opts = [['', '暂不绑定（稍后在行内绑定纯净住宅 IP）'], ...(state.proxies || []).map((px) => [
        px.id,
        `${px.name} · ${(px.protocol || "http").toUpperCase()}://${px.host}:${px.port}${px.exit_ip ? " (" + px.exit_ip + ")" : ""}`,
      ])];
      $("awProxy").innerHTML = opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
    }
    if ($("awIpLock")) $("awIpLock").checked = false;
    openModal("aiWebAddMask");
  }

  $("awPlatform")?.addEventListener("change", () => {
    syncRecommendedAiFpMode($("awPlatform").value);
  });

  $("awProxy")?.addEventListener("change", () => {
    if ($("awIpLock") && $("awProxy").value) $("awIpLock").checked = true;
  });

  $("awBindProfile")?.addEventListener("change", () => {
    const bindExisting = Boolean($("awBindProfile").value);
    if ($("awNameWrap")) $("awNameWrap").hidden = bindExisting;
    if ($("awSaveBtn")) $("awSaveBtn").textContent = bindExisting ? "一键加固该窗口" : "生成防封窗口";
  });

  $("aiWebRefreshBtn")?.addEventListener("click", () => window.loadAiWebHub());
  $("aiWebCheckAllBtn")?.addEventListener("click", async () => {
    const btn = $("aiWebCheckAllBtn");
    const span = btn?.querySelector("span");
    if (btn) btn.disabled = true;
    if (span) span.textContent = "检测中…";
    try {
      const plat = $("aiWebPlatFilter")?.value || "all";
      const res = await api("/ai-web/check-all", {
        method: "POST",
        body: JSON.stringify({ platform: plat }),
      });
      for (const r of (res.reports || [])) {
        aiWebCheckCache.set(r.profile_id, r);
      }
      await window.loadAiWebHub();
      toast(`已检测 ${res.checked_count} 个窗口：${res.pass_count} 通过 · ${res.warn_count} 有建议 · ${res.block_count} 拦截`);
    } catch (err) {
      toast("检测失败：" + err.message, true);
    } finally {
      if (btn) btn.disabled = false;
      if (span) span.textContent = "全部检测";
    }
  });
  $("awcRecheckBtn")?.addEventListener("click", async () => {
    if (!activeAiCheckPid) return;
    const btn = $("awcRecheckBtn");
    btn.disabled = true;
    try {
      const rep = await api(`/ai-web/${encodeURIComponent(activeAiCheckPid)}/check`, { method: "POST", body: "{}" });
      openAiWebCheckReport(rep);
      window.loadAiWebHub();
      toast("已更新检测结果");
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });
  $("awcQuickFixBtn")?.addEventListener("click", async () => {
    if (!activeAiCheckPid) return;
    const act = $("awcQuickFixBtn").dataset.fixAction;
    if (act === "harden") {
      try {
        await api(`/ai-web/${encodeURIComponent(activeAiCheckPid)}/harden`, { method: "POST", body: "{}" });
        const rep = await api(`/ai-web/${encodeURIComponent(activeAiCheckPid)}/check`, { method: "POST", body: "{}" });
        openAiWebCheckReport(rep);
        await refresh({ silent: true });
        window.loadAiWebHub();
        toast("已完成指纹与 WebRTC 防泄露加固");
      } catch (err) { toast(err.message, true); }
    } else {
      closeModal("aiWebCheckMask");
      openQuickProxyModal(activeAiCheckPid, profileSeq(activeAiCheckPid));
    }
  });
  $("awcOpenWinBtn")?.addEventListener("click", async () => {
    if (!activeAiCheckPid) return;
    closeModal("aiWebCheckMask");
    await startProfile(activeAiCheckPid);
    window.loadAiWebHub();
  });
  $("aiWebAddOpenBtn")?.addEventListener("click", () => openAiWebAddModal(""));

  function detectPlatFromEnvObj(env) {
    const g = env?.ai_guard || {};
    const direct = String(g.platform || env?.platform || env?.social_platform || "").split(",")[0].trim().toLowerCase();
    if (SOCIAL_META[direct]) return direct;
    const hay = [
      env?.name || "",
      ...(Array.isArray(env?.startup_urls) ? env.startup_urls : []),
      ...(Array.isArray(env?.cookies) ? env.cookies.slice(0, 30).map((c) => c?.domain || "") : []),
    ].join(" ").toLowerCase();
    if (/claude|anthropic/.test(hay)) return "claude";
    if (/chatgpt|openai/.test(hay)) return "chatgpt";
    if (/gemini/.test(hay)) return "gemini";
    if (/grok|x\.ai/.test(hay)) return "grok";
    if (/perplexity/.test(hay)) return "perplexity";
    if (/deepseek/.test(hay)) return "deepseek";
    return "";
  }

  function switchAiIoTab(tab) {
    const isImp = tab !== "export";
    if ($("aiIoTabImport")) {
      $("aiIoTabImport").classList.toggle("active", isImp);
      $("aiIoTabImport").setAttribute("aria-selected", String(isImp));
    }
    if ($("aiIoTabExport")) {
      $("aiIoTabExport").classList.toggle("active", !isImp);
      $("aiIoTabExport").setAttribute("aria-selected", String(!isImp));
    }
    if ($("aiIoImportPane")) $("aiIoImportPane").hidden = !isImp;
    if ($("aiIoExportPane")) $("aiIoExportPane").hidden = isImp;
    if ($("aiIoImportFoot")) $("aiIoImportFoot").hidden = !isImp;
    if ($("aiIoExportFoot")) $("aiIoExportFoot").hidden = isImp;
  }

  function renderAiAutoParsePreview() {
    const box = $("awiParsePreview");
    if (!box) return;
    const raw = ($("awiJsonText")?.value || "").trim();
    const targetId = ($("aiIoTargetId")?.value || "").trim();
    const overwrite = ($("awiConflictMode")?.value || "overwrite") === "overwrite";

    if (!raw) {
      if ($("awiFallbackPlatWrap")) $("awiFallbackPlatWrap").hidden = true;
      const targetHint = targetId && aiWindowMap.get(targetId)
        ? `当前指定窗口：#${profileSeq(targetId)} ${aiWindowMap.get(targetId).name}（粘贴后将默认以导入指纹覆盖此窗口）`
        : "等待粘贴或选择文件后自动解析环境参数…";
      box.innerHTML = `<span class="muted">${esc(targetHint)}</span>`;
      return;
    }

    let envs = [];
    let formatLabel = "";
    let needPlatSelect = false;

    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        if (parsed.length && parsed[0] && typeof parsed[0] === "object" && "domain" in parsed[0] && "value" in parsed[0]) {
          formatLabel = "浏览器 Cookie JSON";
          envs = [{ cookies: parsed }];
        } else {
          formatLabel = "环境配置列表";
          envs = parsed.filter((x) => x && typeof x === "object");
        }
      } else if (parsed && typeof parsed === "object") {
        if (Array.isArray(parsed.environments)) {
          formatLabel = "AI 防封完整环境包";
          envs = parsed.environments;
        } else if (Array.isArray(parsed.profiles)) {
          formatLabel = "基础环境指纹包 (moltskin-profiles.json)";
          envs = parsed.profiles;
        } else if (Array.isArray(parsed.cookies) && !parsed.name) {
          formatLabel = "浏览器 Cookie 包";
          envs = [{ cookies: parsed.cookies }];
        } else if (parsed.name || parsed.chromium_platform) {
          formatLabel = "单窗口指纹配置";
          envs = [parsed];
        }
      }
    } catch (_) {
      const netscapeLines = raw.split(/\r?\n/).filter((l) => l.trim() && !l.trim().startsWith("#") && l.split("\t").length >= 6);
      if (netscapeLines.length) {
        formatLabel = "Netscape Cookie 文本";
        envs = [{ cookies: netscapeLines.map((l) => ({ domain: l.split("\t")[0], value: "1" })) }];
      } else {
        box.innerHTML = `<span style="color:var(--danger)">解析失败：内容不是有效的环境 JSON 或 Cookie 格式，请检查粘贴是否完整。</span>`;
        return;
      }
    }

    if (!envs.length) {
      box.innerHTML = `<span style="color:var(--danger)">未在内容中识别到有效的环境或 Cookie 条目。</span>`;
      return;
    }

    const summaries = envs.map((env) => {
      let plat = detectPlatFromEnvObj(env);
      if (!plat) {
        if (targetId && aiWindowMap.get(targetId)) {
          plat = aiWindowMap.get(targetId).platform;
        } else {
          needPlatSelect = true;
          plat = $("awiFallbackPlat")?.value || "claude";
        }
      }
      const pLabel = SOCIAL_META[plat]?.label || plat;
      const hw = (env?.ai_guard?.hardware_label || String(env?.chromium_webgl || "").split("|")[0] || env?.chromium_platform || "").trim();
      const hasFp = Boolean(env?.chromium_platform || env?.chromium_user_agent || env?.chromium_webgl);
      const px = env?.proxy;
      const pxTxt = px?.host ? `含代理 ${px.exit_ip || px.host}${env?.ai_guard?.ip_lock ? " (已锁 IP)" : ""}` : "未带代理";
      const ckCnt = Array.isArray(env?.cookies) ? env.cookies.length : 0;

      let targetDesc = "另建新窗口";
      if (targetId && envs.length === 1 && aiWindowMap.get(targetId)) {
        const tw = aiWindowMap.get(targetId);
        targetDesc = `直接覆盖 #${profileSeq(targetId)} ${tw.name}（以导入为准）`;
      } else if (overwrite) {
        const allWins = [...aiWindowMap.values()];
        const matchWin = (env?.name && allWins.find((w) => w.name.toLowerCase() === String(env.name).toLowerCase()))
          || allWins.find((w) => w.platform === plat);
        targetDesc = matchWin
          ? `覆盖本机现有 #${profileSeq(matchWin.profile_id)} ${matchWin.name}（以导入指纹为准）`
          : `本机尚无 ${pLabel} 窗口，将自动新建`;
      }
      return { pLabel, hw: hasFp ? (hw || "含完整指纹") : "仅 Cookie（保留目标窗指纹）", pxTxt, ckCnt, targetDesc };
    });

    if ($("awiFallbackPlatWrap")) $("awiFallbackPlatWrap").hidden = !needPlatSelect;

    if (summaries.length === 1) {
      const s = summaries[0];
      box.innerHTML = `<div style="color:var(--text);font-weight:600;margin-bottom:2px">✓ 已自动解析：${esc(formatLabel)} · ${esc(s.pLabel)}</div>
        <div>指纹画像：${esc(s.hw)} · ${esc(s.pxTxt)} · 登录 Cookie：${s.ckCnt} 条</div>
        <div style="color:var(--accent);font-weight:540">执行动作：${esc(s.targetDesc)}</div>`;
    } else {
      const platList = [...new Set(summaries.map((s) => s.pLabel))].join("、");
      const totalCk = summaries.reduce((acc, s) => acc + s.ckCnt, 0);
      box.innerHTML = `<div style="color:var(--text);font-weight:600;margin-bottom:2px">✓ 已自动解析：${esc(formatLabel)}（共 ${summaries.length} 个环境：${esc(platList)}）</div>
        <div>累计包含 ${totalCk} 条登录 Cookie · ${overwrite ? "本机已有同名/同平台窗口将以导入指纹为准直接覆盖" : "将全部另建为新窗口"}</div>`;
    }
  }

  function openAiIoModal(singleProfileId = "", defaultTab = "import") {
    if ($("aiIoTargetId")) $("aiIoTargetId").value = singleProfileId || "";
    const targetWin = singleProfileId ? aiWindowMap.get(singleProfileId) : null;
    if ($("aiWebIoTitle")) {
      const seq = singleProfileId ? profileSeq(singleProfileId) : "";
      $("aiWebIoTitle").textContent = targetWin
        ? `导入 / 导出环境 · ${seq ? "#" + seq + " " : ""}${targetWin.name}`
        : "导入 / 导出 AI 防封环境";
    }

    // Populate Export scope dropdown
    if ($("aweScopeSelect")) {
      const curPlat = $("aiWebPlatFilter")?.value || "all";
      const pName = curPlat === "all" ? "全部 AI 平台" : (SOCIAL_META[curPlat]?.label || curPlat);
      const opts = [];
      if (aiWindowMap.size > 0) {
        opts.push(`<option value="__all__">当前列表 ${esc(pName)}（共 ${aiWindowMap.size} 个窗口）</option>`);
      }
      for (const w of aiWindowMap.values()) {
        const seq = profileSeq(w.profile_id);
        opts.push(`<option value="${esc(w.profile_id)}">${esc(`${seq ? "#" + seq + " " : ""}${w.name}`)}</option>`);
      }
      $("aweScopeSelect").innerHTML = opts.join("") || `<option value="">暂无可导出的窗口</option>`;
      $("aweScopeSelect").value = (singleProfileId && aiWindowMap.has(singleProfileId)) ? singleProfileId : "__all__";
    }

    // Reset Import inputs
    const curPlat = targetWin?.platform || $("aiWebPlatFilter")?.value || "all";
    if ($("awiFallbackPlat")) {
      $("awiFallbackPlat").value = curPlat !== "all" && SOCIAL_META[curPlat] ? curPlat : "claude";
    }
    if ($("awiFileInput")) $("awiFileInput").value = "";
    if ($("awiFileName")) $("awiFileName").textContent = "支持粘贴或上传，自动解析识别";
    if ($("awiJsonText")) $("awiJsonText").value = "";
    if ($("awiConflictMode")) $("awiConflictMode").value = "overwrite";
    if ($("awiAdaptOs")) $("awiAdaptOs").checked = false;
    renderAiAutoParsePreview();

    switchAiIoTab(defaultTab);
    openModal("aiWebIoMask");
  }

  document.querySelectorAll("[data-ai-io-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchAiIoTab(btn.dataset.aiIoTab));
  });

  $("aiWebIoOpenBtn")?.addEventListener("click", () => openAiIoModal("", "import"));
  $("awiJsonText")?.addEventListener("input", renderAiAutoParsePreview);
  $("awiConflictMode")?.addEventListener("change", renderAiAutoParsePreview);
  $("awiFallbackPlat")?.addEventListener("change", renderAiAutoParsePreview);

  async function fetchAiExportBundle() {
    const scope = ($("aweScopeSelect")?.value || "__all__").trim();
    const isSingle = scope && scope !== "__all__";
    const curPlat = $("aiWebPlatFilter")?.value || "all";
    return await api("/ai-web/export", {
      method: "POST",
      body: JSON.stringify({
        profile_ids: isSingle ? [scope] : null,
        platform: isSingle ? "all" : curPlat,
        include_proxy_secret: Boolean($("aweIncludeProxy")?.checked),
        include_cookies: Boolean($("aweIncludeCookies")?.checked),
      }),
    });
  }

  $("aweCopyBtn")?.addEventListener("click", async () => {
    const btn = $("aweCopyBtn");
    btn.disabled = true;
    try {
      const bundle = await fetchAiExportBundle();
      await navigator.clipboard.writeText(JSON.stringify(bundle, null, 2));
      closeModal("aiWebIoMask");
      toast(`已复制 ${bundle.count} 个 AI 环境配置码，可在另一台设备点「导入/导出」直接粘贴覆盖`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("aweDownloadBtn")?.addEventListener("click", async () => {
    const btn = $("aweDownloadBtn");
    btn.disabled = true;
    try {
      const bundle = await fetchAiExportBundle();
      const scope = ($("aweScopeSelect")?.value || "__all__").trim();
      const w = scope !== "__all__" ? aiWindowMap.get(scope) : null;
      const slug = w ? String(w.platform || "ai") : (($("aiWebPlatFilter")?.value || "all") === "all" ? "all" : $("aiWebPlatFilter").value);
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `moltskin-ai-env-${slug}-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
      closeModal("aiWebIoMask");
      toast(`已导出 ${bundle.count} 个 AI 防封环境包`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("awiChooseFileBtn")?.addEventListener("click", () => $("awiFileInput")?.click());
  $("awiFileInput")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const txt = await file.text();
      if ($("awiJsonText")) $("awiJsonText").value = txt;
      if ($("awiFileName")) $("awiFileName").textContent = `已读取：${file.name}`;
      renderAiAutoParsePreview();
    } catch (err) {
      toast("读取文件失败：" + err.message, true);
    }
  });

  $("awiSubmitBtn")?.addEventListener("click", async () => {
    const rawText = ($("awiJsonText")?.value || "").trim();
    if (!rawText) return toast("请先选择文件或粘贴环境配置内容", true);
    const overwrite = ($("awiConflictMode")?.value || "overwrite") === "overwrite";
    const targetId = overwrite ? (($("aiIoTargetId")?.value || "").trim()) : "";
    const btn = $("awiSubmitBtn");
    btn.disabled = true;
    try {
      const res = await api("/ai-web/import", {
        method: "POST",
        body: JSON.stringify({
          text: rawText,
          platform: $("awiFallbackPlat")?.value || "claude",
          overwrite_existing: overwrite,
          target_profile_id: targetId,
          adapt_cross_os: Boolean($("awiAdaptOs")?.checked),
        }),
      });
      closeModal("aiWebIoMask");
      await refresh({ silent: true });
      await window.loadAiWebHub();
      const actParts = [];
      if (res.updated > 0) actParts.push(`覆盖更新 ${res.updated} 个现有窗口`);
      if (res.created > 0) actParts.push(`新建 ${res.created} 个窗口`);
      const ckPart = res.cookies_restored > 0 ? `（同步恢复 ${res.cookies_restored} 条登录 Cookie）` : "";
      toast(`导入完成：${actParts.join("、") || "已应用"}${ckPart}`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });
  $("aiWebPlatFilter")?.addEventListener("change", () => window.loadAiWebHub());
  $("aiWebGradeFilter")?.addEventListener("change", () => window.loadAiWebHub());

  $("awSaveBtn")?.addEventListener("click", async () => {
    const btn = $("awSaveBtn");
    btn.disabled = true;
    try {
      const created = await api("/ai-web", {
        method: "POST",
        body: JSON.stringify({
          platform: $("awPlatform").value,
          fp_mode: $("awFpMode").value,
          profile_id: $("awBindProfile").value,
          name: $("awName").value.trim(),
          proxy_id: $("awProxy").value,
          ip_lock: Boolean($("awIpLock")?.checked),
        }),
      });
      closeModal("aiWebAddMask");
      await refresh({ silent: true });
      await window.loadAiWebHub();
      toast(`已生成防封稳定环境：${created.name || created.platform}`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("page-ai-web-hub")?.addEventListener("change", async (e) => {
    const fpSel = e.target.closest("[data-ai-fpmode]");
    if (!fpSel) return;
    try {
      await api(`/ai-web/${fpSel.dataset.aiFpmode}`, {
        method: "PATCH",
        body: JSON.stringify({ fp_mode: fpSel.value }),
      });
      toast(fpSel.value === "pure_native" ? "已切换为纯净真机稳态（零噪点防降智）" : "已切换为多号微噪防关联模式");
      window.loadAiWebHub();
    } catch (err) {
      toast(err.message, true);
      window.loadAiWebHub();
    }
  });

  $("page-ai-web-hub")?.addEventListener("click", async (e) => {
    const viewRepBtn = e.target.closest("[data-ai-view-report]");
    if (viewRepBtn) {
      const cached = aiWebCheckCache.get(viewRepBtn.dataset.aiViewReport);
      if (cached) openAiWebCheckReport(cached);
      return;
    }
    const checkBtn = e.target.closest("[data-ai-check]");
    if (checkBtn) {
      const pid = checkBtn.dataset.aiCheck;
      const orig = checkBtn.textContent;
      checkBtn.disabled = true;
      checkBtn.textContent = "检测中…";
      try {
        const rep = await api(`/ai-web/${encodeURIComponent(pid)}/check`, { method: "POST", body: "{}" });
        openAiWebCheckReport(rep);
        window.loadAiWebHub();
      } catch (err) {
        toast("检测失败：" + err.message, true);
      } finally {
        checkBtn.disabled = false;
        checkBtn.textContent = orig;
      }
      return;
    }
    const filterPill = e.target.closest("[data-ai-filter-plat]");
    if (filterPill) {
      const nextPlat = filterPill.dataset.aiFilterPlat || "all";
      if ($("aiWebPlatFilter")) $("aiWebPlatFilter").value = nextPlat;
      window.loadAiWebHub();
      return;
    }

    const lockBtn = e.target.closest("[data-ai-toggle-iplock]");
    if (lockBtn) {
      const nextLock = lockBtn.dataset.locked !== "1";
      try {
        await api(`/ai-web/${lockBtn.dataset.aiToggleIplock}`, {
          method: "PATCH",
          body: JSON.stringify({ ip_lock: nextLock }),
        });
        toast(nextLock ? "已开启固定 IP 防跳锁（未绑代理或跳 IP 时阻止启动）" : "已关闭固定 IP 锁");
        window.loadAiWebHub();
      } catch (err) { toast(err.message, true); }
      return;
    }

    const hardenBtn = e.target.closest("[data-ai-harden]");
    if (hardenBtn) {
      hardenBtn.disabled = true;
      try {
        await api(`/ai-web/${hardenBtn.dataset.aiHarden}/harden`, { method: "POST", body: "{}" });
        await refresh({ silent: true });
        await window.loadAiWebHub();
        toast("已完成同宿主真机指纹、WebRTC 防泄露与时区对齐加固");
      } catch (err) {
        toast(err.message, true);
      } finally {
        hardenBtn.disabled = false;
      }
      return;
    }

    const ioBtn = e.target.closest("[data-ai-io]");
    if (ioBtn) {
      openAiIoModal(ioBtn.dataset.aiIo, "import");
      return;
    }

    const fpBtn = e.target.closest("[data-ai-fp]");
    if (fpBtn) {
      openProfileModal(fpBtn.dataset.aiFp, { section: "profileSocial" });
      return;
    }

    const openBtn = e.target.closest("[data-ai-open]");
    if (openBtn) {
      const pid = openBtn.dataset.aiOpen;
      const w = aiWindowMap.get(pid);
      if (w && !w.proxy_id && w.platform !== "deepseek" && !w.ip_lock) {
        const pLabel = SOCIAL_META[w.platform]?.label || w.platform_label || "海外 AI";
        const ok = await askConfirm({
          title: `${pLabel} 窗口尚未绑定独立代理`,
          text: `当前未绑定独立代理 IP，打开后将走本机系统网络（若本机已开启全局代理可继续；若为国内网络直连，极易触发 ${esc(pLabel)} 地区风控或封号）。确定仍直接打开吗？`,
          okText: "仍直接打开",
        });
        if (!ok) return;
      }
      await startProfile(pid);
      window.loadAiWebHub();
      return;
    }

    const stopBtn = e.target.closest("[data-ai-stop]");
    if (stopBtn) {
      await stopProfile(stopBtn.dataset.aiStop);
      window.loadAiWebHub();
      return;
    }

    const proxyBtn = e.target.closest("[data-ai-proxy]");
    if (proxyBtn) {
      openQuickProxyModal(proxyBtn.dataset.aiProxy, proxyBtn.dataset.seq || "");
      return;
    }

    const rmBtn = e.target.closest("[data-ai-remove]");
    if (rmBtn) {
      await trashProfile(rmBtn.dataset.aiRemove);
      await window.loadAiWebHub();
    }
  });


  if (state.page && state.page !== "windows" && state.page !== "home") {
    go(state.page);
  }

  if (typeof window.registerPageHooks === "function") {
    window.registerPageHooks("ai-web-hub", {
      open() { window.loadAiWebHub?.(); },
      onRefresh() { window.loadAiWebHub?.(); },
    });
    if ($("page-ai-web-hub")?.classList.contains("active")) {
      window.syncWorkspaceModeForPage?.("ai-web-hub");
      window.loadAiWebHub?.();
    }
  }
})();
