/* Moltskin Cross-Border E-Commerce Workbench.
 * Split from web/js/workspaces.js for clean vertical workspace isolation.
 */
(function () {
  "use strict";

  /* ---------------- 6. 跨境电商工作台（我的跨境店铺 · 代理 IP 检测 · 导入 Cookie 免登录） ---------------- */
  let ecomDash = null;
  let ecomVocTab = "voc";
  let activeWarningListingId = "";

  const LOCAL_FEE_PRESETS = {
    "Amazon": { platform_fee_pct: 15.0, fulfillment_fee: 5.40, affiliate_or_ad_pct: 12.0, return_rate_pct: 4.5, note: "含 15% 类目佣金 + FBA 尾程派送费 + 12% PPC 广告 TACoS" },
    "TikTok Shop": { platform_fee_pct: 6.0, fulfillment_fee: 4.80, affiliate_or_ad_pct: 18.0, return_rate_pct: 5.0, note: "含 6% 小店佣金 + FBT 尾程 + 15% 达人佣金 + 3% 投流" },
    "Shopify": { platform_fee_pct: 3.4, fulfillment_fee: 7.50, affiliate_or_ad_pct: 25.0, return_rate_pct: 3.0, note: "含 Stripe/PayPal 费率 + 国际专线运费 + Meta/Google CPA" },
    "Temu": { platform_fee_pct: 0.0, fulfillment_fee: 3.90, affiliate_or_ad_pct: 5.0, return_rate_pct: 4.0, note: "半托管核价模型：本土仓尾程 + 活动促销预留" },
    "Shopee": { platform_fee_pct: 8.0, fulfillment_fee: 2.20, affiliate_or_ad_pct: 10.0, return_rate_pct: 3.5, note: "含佣金 + 免运活动服务费 + 站内搜索广告预留" },
    "Walmart": { platform_fee_pct: 15.0, fulfillment_fee: 5.10, affiliate_or_ad_pct: 10.0, return_rate_pct: 4.0, note: "含 15% 类目佣金 + WFS 仓配费 + 站内广告预留" },
  };

  function storeHealthBadge(st, guarded) {
    if (st === "ip_conflict") return `<span class="ops-badge danger">防关联拦截 / IP 风险</span>`;
    if (st === "urgent_action") return `<span class="ops-badge danger">紧急履约 / 绩效告警</span>`;
    if (st === "risk_warning") return `<span class="ops-badge warn">库存 / 差评预警</span>`;
    return guarded
      ? `<span class="ops-badge ok">已锁固定 IP</span>`
      : `<span class="ops-badge warn">未开启保护</span>`;
  }

  function profitStageBadge(stage) {
    const map = {
      evaluating: ["测算评估中", ""],
      sampling: ["立项打样中", "accent"],
      launched: ["已上架在售", "ok"],
      dropped: ["已淘汰", "warn"],
    };
    const [label, cls] = map[stage] || [stage, ""];
    return `<span class="ops-badge ${cls}">${esc(label)}</span>`;
  }

  function affStageBadge(stage) {
    const map = {
      outreach: ["建联洽谈中", ""],
      shipped: ["样品在途", "warn"],
      delivered: ["已签收催片", "accent"],
      posted: ["已发片挂车", "ok"],
      converting: ["持续爆单", "ok"],
    };
    const [label, cls] = map[stage] || [stage, ""];
    return `<span class="ops-badge ${cls}">${esc(label)}</span>`;
  }

  function recomputeLiveProfitCard() {
    if (!$("pfSalePrice")) return;
    const fx = Math.max(0.01, Number($("pfFxRate").value) || 7.2);
    const sale = Math.max(0, Number($("pfSalePrice").value) || 0);
    const cogsCny = Math.max(0, Number($("pfCogsCny").value) || 0);
    const legCny = Math.max(0, Number($("pfFirstLegCny").value) || 0);
    const fba = Math.max(0, Number($("pfFulfillment").value) || 0);
    const platPct = Math.max(0, Number($("pfPlatFeePct").value) || 0);
    const adPct = Math.max(0, Number($("pfAdPct").value) || 0);
    const retPct = Math.max(0, Number($("pfReturnPct").value) || 0);
    const other = Math.max(0, Number($("pfOtherCost").value) || 0);

    const landedUsd = (cogsCny + legCny) / fx;
    const fixedUsd = landedUsd + fba + other;
    const platUsd = sale * (platPct / 100);
    const adUsd = sale * (adPct / 100);
    const retUsd = sale * (retPct / 100);
    const totalCost = fixedUsd + platUsd + adUsd + retUsd;
    const netUsd = sale - totalCost;
    const netCny = netUsd * fx;
    const margin = sale > 0 ? (netUsd / sale) * 100 : 0;
    const roi = landedUsd > 0 ? (netUsd / landedUsd) * 100 : 0;
    const keepRatio = 1 - (platPct + adPct + retPct) / 100;
    const bePrice = keepRatio > 0.02 ? fixedUsd / keepRatio : 0;
    const preAdRatio = sale > 0 ? (sale - fixedUsd - platUsd - retUsd) / sale : 0;
    const beRoas = preAdRatio > 0.02 ? 1 / preAdRatio : 0;
    const maxCpa = Math.max(0, sale - fixedUsd - platUsd - retUsd);

    $("pfHeroWrap").classList.toggle("loss", netUsd < 0);
    $("pfNetUsd").textContent = `${netUsd < 0 ? "-" : ""}$${Math.abs(netUsd).toFixed(2)}`;
    $("pfNetCny").textContent = `≈ ${netCny < 0 ? "-" : ""}¥${Math.abs(netCny).toFixed(2)} / 单`;
    $("pfMarginPct").textContent = `${margin.toFixed(1)}%`;
    $("pfRoiPct").textContent = `${roi.toFixed(1)}%`;
    $("pfBreakevenPrice").textContent = `$${bePrice.toFixed(2)}`;
    $("pfBreakevenRoas").textContent = beRoas > 0 ? `${beRoas.toFixed(2)}x ($${maxCpa.toFixed(2)})` : "亏损不可投";
    $("pfCostBreakdown").textContent =
      `成本拆解：头程到岸 $${landedUsd.toFixed(2)} + 尾程 $${fba.toFixed(2)} + 平台佣金 $${platUsd.toFixed(2)} + 营销佣金 $${adUsd.toFixed(2)} + 退货损耗 $${retUsd.toFixed(2)}`;

    const badge = $("pfVerdictBadge");
    if (margin >= 20) { badge.className = "ops-badge ok"; badge.textContent = "高毛利推荐立项"; }
    else if (margin >= 10) { badge.className = "ops-badge warn"; badge.textContent = "薄利需控投流"; }
    else { badge.className = "ops-badge danger"; badge.textContent = netUsd < 0 ? "单品亏损预警" : "利润过薄慎入"; }
  }

  let ecomTotpTimer = null;
  let activePreflightPid = "";

  function formatTotpSpaced(code) {
    const s = String(code || "").trim();
    return s.length === 6 ? `${s.slice(0, 3)} ${s.slice(3)}` : s;
  }

  function ensureEcomTotpTicker() {
    if (ecomTotpTimer) return;
    ecomTotpTimer = setInterval(async () => {
      if (state.page !== "ecommerce-hub") return;
      const pills = document.querySelectorAll("#ecomStoresRows [data-ec-copy-totp]");
      if (!pills.length) return;
      for (const el of pills) {
        let rem = Number(el.dataset.remain || 0) - 1;
        if (rem <= 0) {
          const pid = el.dataset.ecCopyTotp;
          const plat = el.dataset.plat || "";
          el.dataset.remain = "30";
          try {
            const fresh = await api(`/profiles/${encodeURIComponent(pid)}/totp?platform=${encodeURIComponent(plat)}`);
            if (fresh?.code) {
              el.dataset.code = fresh.code;
              rem = Number(fresh.remaining_seconds || 30);
              const codeSpan = el.querySelector(".ecom-totp-val");
              if (codeSpan) codeSpan.textContent = formatTotpSpaced(fresh.code);
            }
          } catch { /* ignore transient error */ }
        }
        el.dataset.remain = String(Math.max(0, rem));
        el.classList.toggle("is-expiring", rem <= 5);
        const secSpan = el.querySelector(".ecom-totp-sec");
        if (secSpan) secSpan.textContent = `${Math.max(0, rem)}s`;
      }
    }, 1000);
  }

  function openEcomPreflightReport(report) {
    if (!report) return;
    activePreflightPid = report.profile_id || "";
    const meta = SOCIAL_META[report.platform_slug || "amazon"] || SOCIAL_META.amazon;
    const ico = $("epfBrandIco");
    if (ico) {
      ico.style.background = meta.color;
      ico.innerHTML = brandIcon(meta.icon);
    }
    if ($("ecomPreflightTitle")) $("ecomPreflightTitle").textContent = `${report.store_name || report.platform} · 代理 IP 检测报告`;
    if ($("epfSubMeta")) $("epfSubMeta").textContent = `${report.platform} · ${report.region || "US"} 站 · 检测时间 ${String(report.checked_at || "").slice(11, 19) || "刚刚"}`;

    const vBadge = $("epfVerdictBadge");
    if (vBadge) {
      if (report.verdict === "pass") { vBadge.className = "ops-badge ok"; vBadge.textContent = "五项检测全部正常"; }
      else if (report.verdict === "warn") { vBadge.className = "ops-badge warn"; vBadge.textContent = "检测通过（含风险提示）"; }
      else { vBadge.className = "ops-badge danger"; vBadge.textContent = "未绑代理或 IP 异常 · 禁止打开"; }
    }

    if ($("epfExitIp")) $("epfExitIp").textContent = report.exit_ip || "未连通";
    if ($("epfIspType")) {
      $("epfIspType").textContent = report.isp_org ? `${report.ip_type_label} · ${report.isp_org}` : (report.ip_type_label || "未识别");
      $("epfIspType").title = $("epfIspType").textContent;
    }
    if ($("epfGeoLatency")) {
      const geoPart = [report.country, report.timezone].filter(Boolean).join(" · ") || "—";
      const msPart = report.latency_ms != null ? `${report.latency_ms}ms` : "";
      $("epfGeoLatency").textContent = [geoPart, msPart].filter(Boolean).join(" · ");
    }

    const listEl = $("epfChecksList");
    if (listEl) {
      listEl.innerHTML = (report.checks || []).map((c) => {
        const cls = c.status === "pass" ? "ok" : (c.status === "warn" ? "warn" : "danger");
        const txt = c.status === "pass" ? "通过" : (c.status === "warn" ? "提示" : "阻断");
        return `<div class="pf-check-row">
          <div style="min-width:0">
            <div class="pf-check-title">${esc(c.label)}</div>
            <div class="pf-check-sub">${esc(c.detail)}</div>
          </div>
          <span class="ops-badge ${cls}" style="flex:none">${txt}</span>
        </div>`;
      }).join("");
    }

    const openBtn = $("epfOpenStoreBtn");
    if (openBtn) {
      openBtn.disabled = !report.can_open;
      openBtn.textContent = report.can_open ? "安全打开店铺" : "请先修复阻断项";
    }
    openModal("ecomPreflightMask");
  }

  async function launchStoreWithRoleGuard(profileId) {
    const st = (ecomDash?.stores || []).find((x) => x.profile_id === profileId);
    if (st && st.account_role === "master") {
      const ok = await askConfirm({
        title: "法人主账号防误触确认",
        text: `店铺「<b>${esc(st.store_name)}</b>」已标记为法人主账号。<br>确认当前独享代理环境无误并继续打开窗口吗？`,
        okText: "确认安全打开",
      });
      if (!ok) return;
    }
    await startProfile(profileId);
    window.loadEcommerceHub();
  }

  function shortTzName(tz) {
    const s = String(tz || "").trim();
    if (!s) return "跟随代理";
    return s.includes("/") ? s.split("/").pop().replace(/_/g, " ") : s;
  }

  function renderEcomSecurityStrip(allStores) {
    const strip = $("ecomSecurityStrip");
    if (!strip) return;
    const total = allStores.length;
    const lockedSafe = allStores.filter((x) => x.isolation_state === "locked_safe").length;
    const noProxy = allStores.filter((x) => !x.proxy_id).length;
    const conflicts = allStores.filter((x) => x.isolation_state === "ip_conflict" || x.isolation_state === "ip_drift").length;
    const gated = allStores.filter((x) => x.preflight_gate !== false).length;
    const totpReady = allStores.filter((x) => x.has_totp).length;
    const totalCookies = allStores.reduce((acc, x) => acc + Number(x.cookie_count || 0), 0);

    const ipSub = conflicts > 0
      ? `⛔ ${conflicts} 家店铺撞 IP 或 IP 变动`
      : (noProxy > 0 ? `${noProxy} 家未绑代理（禁止本机直连打开）` : "全部店铺已绑定独立固定 IP");
    strip.innerHTML = `
      <div class="ecom-posture-card">
        <div class="ecom-posture-top">
          <span class="ecom-posture-k"><svg class="i" style="width:13px;height:13px;flex:none" aria-hidden="true"><use href="#i-lock"/></svg><span>固定代理 IP</span></span>
          <button class="ecom-posture-act" type="button" data-ec-goto="ecommerce-preflight">测 IP 绑定 →</button>
        </div>
        <div class="ecom-posture-v">${lockedSafe} / ${total} 家已绑代理 IP</div>
        <div class="ecom-posture-sub" title="${esc(ipSub)}">${esc(ipSub)}</div>
      </div>
      <div class="ecom-posture-card">
        <div class="ecom-posture-top">
          <span class="ecom-posture-k"><svg class="i" style="width:13px;height:13px;flex:none" aria-hidden="true"><use href="#i-shield"/></svg><span>打开前先测 IP</span></span>
          <button class="ecom-posture-act" type="button" data-ec-preview-gate="1">查看效果</button>
        </div>
        <div class="ecom-posture-v">${gated} / ${total} 家开启安全起始页</div>
        <div class="ecom-posture-sub">先看 IP 通不通，再进卖家后台</div>
      </div>
      <div class="ecom-posture-card">
        <div class="ecom-posture-top">
          <span class="ecom-posture-k"><svg class="i" style="width:13px;height:13px;flex:none" aria-hidden="true"><use href="#i-cookie"/></svg><span>2FA 与老店免登录</span></span>
          <button class="ecom-posture-act" type="button" data-ec-goto="ecommerce-migration">导入 Cookie →</button>
        </div>
        <div class="ecom-posture-v">${totpReady} 家 2FA · ${totalCookies} 条 Cookie</div>
        <div class="ecom-posture-sub">自动刷新验证码 · 导入 Cookie 免密</div>
      </div>`;
  }

  function renderEcommercePreflightPage() {
    if (!ecomDash) return;
    const stores = ecomDash.stores || [];
    if ($("epPickExistingProxy")) {
      const curVal = $("epPickExistingProxy").value;
      const opts = [["", "不选（使用下方粘贴的新代理串测试）"], ...(state.proxies || []).map((px) => [
        px.id,
        `${px.name} · ${(px.protocol || "http").toUpperCase()}://${px.host}:${px.port}${px.exit_ip ? " (" + px.exit_ip + ")" : ""}`,
      ])];
      $("epPickExistingProxy").innerHTML = opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
      if (curVal && opts.some(([v]) => v === curVal)) $("epPickExistingProxy").value = curVal;
    }
    if ($("epMatrixCount")) $("epMatrixCount").textContent = `共 ${stores.length} 家店铺`;
    const listEl = $("epStoreMatrixList");
    if (!listEl) return;
    if (!stores.length) {
      listEl.innerHTML = `<div class="panel-empty-clean" style="padding:28px 16px"><strong>暂无跨境店铺</strong><span>先在「我的跨境店铺」创建店铺窗口，即可在此测试和查看各店代理状态</span></div>`;
      return;
    }
    listEl.innerHTML = stores.map((st) => {
      const slug = st.platform_slug || "amazon";
      const meta = SOCIAL_META[slug] || SOCIAL_META.amazon;
      const seq = profileSeq(st.profile_id);
      const lpf = st.last_preflight || {};
      const checks = Array.isArray(lpf.checks) && lpf.checks.length ? lpf.checks : [
        { label: "代理连通", status: st.proxy_id ? "pass" : "block" },
        { label: "多店防撞 IP", status: st.isolation_state === "ip_conflict" ? "block" : "pass" },
        { label: "固定 IP 锁", status: st.bound_exit_ip ? "pass" : "warn" },
        { label: "宽带 / 机房", status: lpf.ip_type === "datacenter" ? "warn" : (st.proxy_id ? "pass" : "warn") },
        { label: "时区/WebRTC", status: st.webrtc_policy === "proxy" ? "pass" : "warn" },
      ];
      const pillsHtml = checks.map((c) => {
        const cls = c.status === "pass" ? "ok" : (c.status === "warn" ? "warn" : "danger");
        const sym = c.status === "pass" ? "✓" : (c.status === "warn" ? "!" : "✕");
        return `<span class="ops-badge ${cls}" title="${esc(c.detail || c.label)}">${sym} ${esc(c.label)}</span>`;
      }).join("");
      return `<div class="ecom-matrix-row">
        <div class="ecom-matrix-top">
          <div style="display:flex;align-items:center;gap:8px;min-width:0">
            ${typeof window.bareBrandMarkHtml === "function" ? window.bareBrandMarkHtml(slug || st.platform, "vault-brand-ico aiw-bare-mark") : ""}
            <strong style="font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${seq ? `#${seq} ` : ""}${esc(st.store_name)}</strong>
            <span class="muted" style="font-size:11.5px;white-space:nowrap">${esc(st.platform)} · ${esc(st.region || "US")}站</span>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex:none">
            <label style="display:inline-flex;align-items:center;gap:5px;font-size:11.5px;color:var(--muted);cursor:pointer" title="打开店铺窗口前先显示本地代理 IP 检测页">
              <span>打开前先测 IP</span>
              <input class="mem-switch" type="checkbox" data-ep-toggle-gate="${esc(st.profile_id)}" ${st.preflight_gate !== false ? "checked" : ""}>
            </label>
            <button class="btn small" type="button" data-ep-single-probe="${esc(st.profile_id)}">测 IP 详情</button>
          </div>
        </div>
        <div class="ecom-matrix-pills">${pillsHtml}</div>
      </div>`;
    }).join("");
  }

  function renderEcommerceMigrationPage() {
    if (!ecomDash) return;
    const stores = ecomDash.stores || [];
    if ($("emTargetStore")) {
      const prev = $("emTargetStore").value;
      $("emTargetStore").innerHTML = stores.length
        ? stores.map((st) => {
            const seq = profileSeq(st.profile_id);
            return `<option value="${esc(st.profile_id)}">${seq ? `#${seq} ` : ""}${esc(st.store_name)}（当前 ${st.cookie_count || 0} 条 Cookie）</option>`;
          }).join("")
        : `<option value="">请先创建跨境店铺窗口</option>`;
      if (prev && stores.some((s) => s.profile_id === prev)) $("emTargetStore").value = prev;
    }

    if ($("emStoreCount")) $("emStoreCount").textContent = `共 ${stores.length} 家店铺`;
    const patrolEl = $("emPatrolStoreList");
    if (!patrolEl) return;
    if (!stores.length) {
      patrolEl.innerHTML = `<div class="panel-empty-clean" style="padding:28px 16px"><strong>暂无跨境店铺</strong><span>创建店铺窗口后，可在此查看各店已存 Cookie 数量与卖家后台书签</span></div>`;
      return;
    }
    patrolEl.innerHTML = stores.map((st) => {
      const slug = st.platform_slug || "amazon";
      const meta = SOCIAL_META[slug] || SOCIAL_META.amazon;
      const seq = profileSeq(st.profile_id);
      const ckCount = Number(st.cookie_count || 0);
      const bms = (st.seller_bookmarks || []).slice(0, 4);
      const bmPills = bms.map((b) => `<span class="ops-badge" title="${esc(b.url)}">${esc(b.title)}</span>`).join("");
      return `<div class="ecom-matrix-row">
        <div class="ecom-matrix-top">
          <div style="display:flex;align-items:center;gap:8px;min-width:0">
            ${typeof window.bareBrandMarkHtml === "function" ? window.bareBrandMarkHtml(slug || st.platform, "vault-brand-ico aiw-bare-mark") : ""}
            <div style="min-width:0">
              <div style="font-size:13px;font-weight:600;color:var(--text)">${seq ? `#${seq} ` : ""}${esc(st.store_name)}</div>
              <div class="muted" style="font-size:11px">已存 ${ckCount} 条 Cookie · 内置 ${bms.length} 个卖家后台书签</div>
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex:none">
            ${ckCount > 0
              ? `<button class="btn small" type="button" data-em-export-one="${esc(st.profile_id)}">导出备份</button>`
              : `<button class="btn small" type="button" data-em-pick-store="${esc(st.profile_id)}">填入导入</button>`}
            <button class="btn small primary" type="button" data-em-open-store="${esc(st.profile_id)}">打开店铺</button>
          </div>
        </div>
        <div class="ecom-matrix-pills">${bmPills}</div>
      </div>`;
    }).join("");
  }

  function openGatePreviewModal(preferPid = "") {
    const stores = ecomDash?.stores || [];
    const sel = $("egpStoreSelect");
    if (sel) {
      sel.innerHTML = stores.length
        ? stores.map((st) => `<option value="${esc(st.profile_id)}">#${profileSeq(st.profile_id)} ${esc(st.store_name)}</option>`).join("")
        : `<option value="">示例：Amazon · US 北美旗舰店</option>`;
      if (preferPid && stores.some((x) => x.profile_id === preferPid)) sel.value = preferPid;
    }
    renderGatePreviewContent();
    openModal("ecomGatePreviewMask");
  }

  function renderGatePreviewContent() {
    const stores = ecomDash?.stores || [];
    const pid = $("egpStoreSelect")?.value || "";
    const st = stores.find((x) => x.profile_id === pid) || {
      store_name: "Amazon · US 店",
      platform: "Amazon",
      platform_slug: "amazon",
      region: "US",
      proxy_id: "",
      proxy_exit_ip: "",
      bound_exit_ip: "",
      browser_timezone: "America/New_York",
      seller_bookmarks: [{ title: "Seller Central 卖家后台" }, { title: "Brand Registry 品牌备案" }, { title: "Amazon Ads 广告中心" }, { title: "17TRACK 国际物流查询" }],
    };
    const meta = SOCIAL_META[st.platform_slug || "amazon"] || SOCIAL_META.amazon;
    const hasPx = Boolean(st.proxy_id);
    const ipShow = st.proxy_exit_ip || st.bound_exit_ip || (hasPx ? "已绑独立代理" : "尚未绑定代理 IP（已禁止直接打开）");
    const box = $("egpMockBody");
    if (!box) return;
    box.innerHTML = `
      <div class="ecom-gate-mock-top">
        <span>Moltskin Browser · 开店前代理 IP 安全起始页</span>
        <span style="opacity:.85">确认 IP 正常再进卖家后台</span>
      </div>
      <div class="ecom-gate-mock-body">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <div style="display:flex;align-items:center;gap:9px">
            ${typeof window.bareBrandMarkHtml === "function" ? window.bareBrandMarkHtml(st.platform_slug || st.platform || "amazon", "vault-brand-ico aiw-bare-mark") : ""}
            <div>
              <div style="font-size:13.5px;font-weight:640;color:#0f172a">${esc(st.store_name)} · 打开前代理 IP 检测</div>
              <div style="font-size:11.5px;color:#64748b">${esc(st.platform)} · ${esc(st.region || "US")} 站 · 检测通过前不会连接卖家后台，防止代理掉线暴露本机 IP</div>
            </div>
          </div>
          <span class="ops-badge ${hasPx ? "ok" : "danger"}">${hasPx ? "✓ 代理 IP 检测正常" : "⛔ 未绑代理 IP · 已禁止跳转"}</span>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
          <div class="pf-check-row" style="padding:8px 10px"><div><div class="pf-check-title">固定代理 IP 核对</div><div class="pf-check-sub">${esc(ipShow)}</div></div><span class="ops-badge ${hasPx ? "ok" : "danger"}">${hasPx ? "一致" : "未绑"}</span></div>
          <div class="pf-check-row" style="padding:8px 10px"><div><div class="pf-check-title">代理国家与站点对齐</div><div class="pf-check-sub">目标站点 ${esc(st.region || "US")} 站</div></div><span class="ops-badge ${hasPx ? "ok" : "warn"}">${hasPx ? "一致" : "待检"}</span></div>
          <div class="pf-check-row" style="padding:8px 10px"><div><div class="pf-check-title">宽带 / 机房 IP 识别</div><div class="pf-check-sub">自动提示 AWS / Vultr 等机房 IP</div></div><span class="ops-badge ok">实时识别</span></div>
          <div class="pf-check-row" style="padding:8px 10px"><div><div class="pf-check-title">时区 · 语言 · WebRTC</div><div class="pf-check-sub">WebRTC 锁代理 · ${esc(st.browser_timezone || "America/New_York")}</div></div><span class="ops-badge ok">已保护</span></div>
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding-top:4px;border-top:1px solid #e2e8f0">
          <div style="display:flex;gap:5px;flex-wrap:wrap">${(st.seller_bookmarks || []).slice(0, 3).map((b) => `<span class="ops-badge">${esc(b.title)}</span>`).join("")}</div>
          <span class="ops-badge ${hasPx ? "ok" : "danger"}" style="height:26px;padding:0 10px">${hasPx ? `检测正常 · 进入 ${esc(st.platform)} 卖家后台 ↗` : "⛔ 代理异常已拦截，保护店铺安全"}</span>
        </div>
      </div>`;
  }

  let editingEcomCredPid = "";
  let editingEcomCredPlat = "";
  function openEcomCredQuickModal(pid, platSlug = "amazon") {
    const st = (ecomDash?.stores || []).find((x) => x.profile_id === pid);
    if (!st) return;
    editingEcomCredPid = pid;
    editingEcomCredPlat = platSlug || st.platform_slug || "amazon";
    const meta = SOCIAL_META[editingEcomCredPlat] || SOCIAL_META.amazon;
    if ($("ecCredBrandIco")) {
      $("ecCredBrandIco").style.background = meta.color;
      $("ecCredBrandIco").innerHTML = brandIcon(meta.icon);
    }
    if ($("ecomCredTitle")) $("ecomCredTitle").textContent = `${st.store_name} · 卖家账密与 2FA`;
    if ($("ecCredRole")) $("ecCredRole").value = st.account_role === "master" ? "master" : "sub";
    if ($("ecCredUser")) $("ecCredUser").value = st.cred_username || "";
    if ($("ecCredPass")) {
      $("ecCredPass").value = "";
      $("ecCredPass").placeholder = st.has_password ? "已加密保存卖家密码（留空保持不变）" : "输入卖家后台登录密码";
    }
    if ($("ecCredTotp")) {
      $("ecCredTotp").value = "";
      $("ecCredTotp").placeholder = st.has_totp ? "已绑定 2FA 密钥（留空保持不变，可右侧解绑）" : "粘贴 Base32 密钥或 otpauth:// 链接";
    }
    if ($("ecCredClearTotpBtn")) $("ecCredClearTotpBtn").hidden = !st.has_totp;
    const prevBox = $("ecCredTotpPreviewBox");
    if (prevBox) {
      if (st.has_totp && st.totp_code) {
        prevBox.hidden = false;
        $("ecCredTotpLiveCode").textContent = `${formatTotpSpaced(st.totp_code)} · ${st.totp_remaining || 30}s`;
      } else {
        prevBox.hidden = true;
      }
    }
    openModal("ecomCredMask");
  }

  function renderEcommerceHub() {
    if (!ecomDash) return;
    ensureEcomTotpTicker();
    const s = ecomDash.summary || {};
    const allStores = ecomDash.stores || [];

    // Sidebar badge
    setNavBadge("navEcomCount", s.total_stores || allStores.length || 0);

    // 1. Quick-Create Brand Strip
    const catalog = ecomDash.catalog || [
      { key: "amazon", label: "Amazon", platform: "Amazon", count: 0 },
      { key: "tiktok_shop", label: "TikTok Shop", platform: "TikTok Shop", count: 0 },
      { key: "shopify", label: "Shopify", platform: "Shopify", count: 0 },
      { key: "temu", label: "Temu", platform: "Temu", count: 0 },
      { key: "shopee", label: "Shopee", platform: "Shopee", count: 0 },
      { key: "walmart", label: "Walmart", platform: "Walmart", count: 0 },
      { key: "ebay", label: "eBay", platform: "eBay", count: 0 },
      { key: "etsy", label: "Etsy", platform: "Etsy", count: 0 },
    ];
    const catGrid = $("ecomCatalogGrid");
    if (catGrid) {
      catGrid.innerHTML = catalog.map((c) => {
        const meta = SOCIAL_META[c.key] || { color: "#0f172a", icon: "web", label: c.label };
        return `<button class="aiw-plat-btn" type="button" data-ec-quick-create="${esc(c.platform || c.label)}" title="一键新建 ${esc(c.label)} 店铺窗口（默认打开前先测 IP 并内置卖家书签栏）">
          ${typeof window.bareBrandMarkHtml === "function" ? window.bareBrandMarkHtml(c.key || c.label, "aiw-plat-ico aiw-bare-mark") : ""}
          <span>${esc(c.label)}</span>
          ${c.count > 0 ? `<span class="aiw-plat-cnt">${c.count}</span>` : ""}
          <svg class="i aiw-plat-plus" aria-hidden="true"><use href="#i-plus"/></svg>
        </button>`;
      }).join("");
    }

    // 1.5 Live Anti-Association Security Posture Strip
    renderEcomSecurityStrip(allStores);
    renderEcommercePreflightPage();
    renderEcommerceMigrationPage();

    // 2. Store Isolation Table
    const hFilter = $("ecomHealthFilter")?.value || "all";
    let stores = allStores;
    if (hFilter === "locked_safe") {
      stores = stores.filter((x) => x.isolation_state === "locked_safe");
    } else if (hFilter === "no_proxy") {
      stores = stores.filter((x) => x.isolation_state === "no_proxy");
    } else if (hFilter === "ip_conflict") {
      stores = stores.filter((x) => x.isolation_state === "ip_conflict" || x.isolation_state === "ip_drift");
    }
    if ($("ecomStoresCount")) $("ecomStoresCount").textContent = `共 ${stores.length} 家店铺`;
    if ($("ecomExportCsvBtn")) $("ecomExportCsvBtn").hidden = allStores.length === 0;

    if ($("ecomStoresRows")) {
      if (!stores.length) {
        $("ecomStoresRows").innerHTML = `<tr><td colspan="4">
          <div class="panel-empty-clean" style="padding:36px 20px">
            <span class="empty-badge"><svg class="i"><use href="#i-shield"/></svg></span>
            <strong>当前暂无纳管的跨境店铺</strong>
            <span>点击上方平台按钮一键创建防关联卖家后台窗口，或点击右上角「新建 / 绑定店铺」</span>
          </div>
        </td></tr>`;
      } else {
        $("ecomStoresRows").innerHTML = stores.map((st) => {
          const slug = st.platform_slug || "amazon";
          const meta = SOCIAL_META[slug] || { color: "#232F3E", icon: "web", label: st.platform };
          const seq = profileSeq(st.profile_id);
          const isRunning = st.profile_status === "running";
          const isBusy = state.busy.has(st.profile_id);
          const runBadge = isRunning
            ? '<span class="ops-badge ok">运行中</span>'
            : (st.hibernated ? '<span class="ops-badge">已休眠</span>' : "");
          const roleBadge = st.account_role === "master"
            ? '<span class="ops-badge warn" title="法人主账号：打开前将二次确认防误触">主号</span>'
            : "";
          const tzShort = shortTzName(st.browser_timezone);
          const gateTxt = st.preflight_gate !== false ? " · 打开先测IP" : "";
          const ckTxt = st.cookie_count > 0 ? ` · ${st.cookie_count} Cookie` : "";
          const nameHasPlat = String(st.store_name || "").toLowerCase().includes(String(st.platform || "").toLowerCase());
          const subLine = `${nameHasPlat ? "" : st.platform + " · "}${st.region || "US"}站 · ${tzShort}${gateTxt}${ckTxt}`;

          // Column 2: Seller Credentials & Live 6-Digit 2FA Ticker + Autofill
          const hasCred = Boolean(st.cred_username || st.has_password || st.has_totp);
          let credHtml = "";
          if (st.has_totp && st.totp_code) {
            const rem = Number(st.totp_remaining || 30);
            credHtml = `<div class="aiw-proxy-row">
              <button type="button" class="ecom-totp-pill${rem <= 5 ? " is-expiring" : ""}" data-ec-copy-totp="${esc(st.profile_id)}" data-plat="${esc(slug)}" data-code="${esc(st.totp_code)}" data-remain="${rem}" title="点击复制实时 6 位 2FA 验证码${st.cred_username ? "（账号：" + esc(st.cred_username) + "）" : ""}">
                <span class="ecom-totp-val">${esc(formatTotpSpaced(st.totp_code))}</span>
                <span class="ecom-totp-sec">${rem}s</span>
              </button>
              ${isRunning ? `<button type="button" class="ops-badge accent ai-quota-btn" data-ec-autofill="${esc(st.profile_id)}" data-plat="${esc(slug)}" title="向运行中的卖家登录页自动填入账号、密码与实时 2FA">填入</button>` : ""}
              <button type="button" class="icon-btn" style="width:24px;height:24px" data-ec-cred="${esc(st.profile_id)}" data-plat="${esc(slug)}" title="编辑卖家账号与 2FA 密钥" aria-label="编辑卖家账号与 2FA">${icon("edit")}</button>
            </div>`;
          } else if (hasCred) {
            credHtml = `<div class="aiw-proxy-row">
              <button type="button" class="aiw-proxy-pill" data-ec-cred="${esc(st.profile_id)}" data-plat="${esc(slug)}" title="点击补充 2FA 密钥或修改卖家密码">
                <span>${esc(st.cred_username || "已存卖家密码")}</span>
                <svg class="i" aria-hidden="true"><use href="#i-edit"/></svg>
              </button>
              ${isRunning ? `<button type="button" class="ops-badge accent ai-quota-btn" data-ec-autofill="${esc(st.profile_id)}" data-plat="${esc(slug)}" title="向运行中的卖家登录页自动填入账号密码">填入</button>` : ""}
            </div>`;
          } else {
            credHtml = `<button type="button" class="aiw-bind-proxy" data-ec-cred="${esc(st.profile_id)}" data-plat="${esc(slug)}" title="保存卖家后台账号密码与 2FA 密钥（支持行内自动刷新 6 位验证码与一键填入）">
              <svg class="i" style="width:12px;height:12px" aria-hidden="true"><use href="#i-plus"/></svg><span>配置账号 / 2FA</span>
            </button>`;
          }

          // Column 3: Dedicated Proxy, ISP Type & Anti-Association Protection
          const note = (st.guard_notes && st.guard_notes[0]) || "";
          const guardOn = Boolean(st.store_guard_enabled);
          const lpf = st.last_preflight || {};
          const probeBtn = `<button type="button" class="ops-badge ai-quota-btn" data-ec-preflight="${esc(st.profile_id)}" title="测试当前店铺代理 IP 通不通、是不是机房 IP、有没有与其他店铺撞 IP"><svg class="i" style="width:10.5px;height:10.5px" aria-hidden="true"><use href="#i-bolt"/></svg><span>测 IP</span></button>`;
          let proxyCellHtml = "";
          if (!st.proxy_id) {
            const gateChip = guardOn
              ? `<button type="button" class="ops-badge warn ai-quota-btn" data-ec-guard="${esc(st.profile_id)}" data-enabled="1" title="防关联保护已开启：未绑定代理 IP 时禁止用本机网络直接打开，点击可关闭">未绑代理禁开</button>`
              : `<button type="button" class="ops-badge ai-quota-btn" data-ec-guard="${esc(st.profile_id)}" data-enabled="0" title="点击开启未绑代理禁开保护">开启保护</button>`;
            proxyCellHtml = `<div class="aiw-proxy-row">
              <button type="button" class="aiw-bind-proxy" data-ec-proxy="${esc(st.profile_id)}" data-seq="${seq}" ${isRunning ? "disabled" : ""} title="为该店铺绑定独立的静态住宅或本土宽带代理 IP">
                <svg class="i" style="width:12px;height:12px" aria-hidden="true"><use href="#i-plus"/></svg><span>绑定代理 IP</span>
              </button>
              ${gateChip}${probeBtn}
            </div>`;
          } else {
            const fl = flagOf(st.proxy_country);
            const cn = countryNameZh(st.proxy_country);
            const ipPart = st.proxy_exit_ip || (st.proxy_host ? `${st.proxy_host}:${st.proxy_port}` : st.proxy_name);
            const msPart = st.proxy_latency_ms != null ? `${st.proxy_latency_ms}ms` : "";
            const proxyLabel = [fl, cn, ipPart, msPart].filter(Boolean).join(" · ") || st.proxy_name || "独立代理";
            let gatePill = "";
            if (st.isolation_state === "ip_conflict") {
              gatePill = `<span class="ops-badge danger" title="${esc(note || "检测到与同平台其他店铺共用同一个代理 IP，已禁止打开")}">撞 IP 已拦截</span>`;
            } else if (st.isolation_state === "ip_drift") {
              gatePill = `<button type="button" class="ops-badge danger ai-quota-btn" data-ec-guard="${esc(st.profile_id)}" data-enabled="1" title="${esc(note || "当前出口 IP 与锁定的固定 IP 不一致，点击解除重新校准")}">IP 变动已拦</button>`;
            } else if (guardOn) {
              gatePill = `<button type="button" class="ops-badge ok ai-quota-btn" data-ec-guard="${esc(st.profile_id)}" data-enabled="1" title="已锁定固定出口 IP ${esc(st.bound_exit_ip || st.proxy_exit_ip || "")}，点击解除"><svg class="i" style="width:10.5px;height:10.5px" aria-hidden="true"><use href="#i-lock"/></svg><span>已锁固定 IP</span></button>`;
            } else {
              gatePill = `<button type="button" class="ops-badge ai-quota-btn" data-ec-guard="${esc(st.profile_id)}" data-enabled="0" title="点击开启防关联保护并锁定当前固定 IP"><svg class="i" style="width:10.5px;height:10.5px" aria-hidden="true"><use href="#i-lock"/></svg><span>锁固定 IP</span></button>`;
            }
            const dcWarn = lpf.ip_type === "datacenter"
              ? `<span class="ops-badge warn" title="上次检测识别为云服务器机房 IP (${esc(lpf.isp_org || "")})，高风控平台建议使用静态住宅宽带">机房IP</span>`
              : "";
            proxyCellHtml = `<div class="aiw-proxy-row">
              <button type="button" class="aiw-proxy-pill" data-ec-proxy="${esc(st.profile_id)}" data-seq="${seq}" ${isRunning ? "disabled" : ""} title="点击更换代理：${esc(proxyLabel)}"><span>${esc(proxyLabel)}</span><svg class="i" aria-hidden="true"><use href="#i-edit"/></svg></button>
              ${gatePill}${dcWarn}${probeBtn}
            </div>`;
          }

          return `<tr>
            <td>
              <div class="vault-site-cell">
                ${typeof window.bareBrandMarkHtml === "function" ? window.bareBrandMarkHtml(st.platform_slug || st.platform || st.store_name, "vault-brand-ico aiw-bare-mark") : ""}
                <div class="vault-site-meta">
                  <div style="display:flex;align-items:center;gap:5px;min-width:0">
                    ${seq ? `<span class="home-seq">#${seq}</span>` : ""}
                    <span class="vault-site-title" title="${esc(st.store_name)}">${esc(st.store_name)}</span>
                    ${roleBadge}${runBadge}
                  </div>
                  <div class="vault-site-sub" title="${esc(subLine)}">${esc(subLine)}</div>
                </div>
              </div>
            </td>
            <td>${credHtml}</td>
            <td>${proxyCellHtml}</td>
            <td style="text-align:right"><div class="action-cell" style="justify-content:flex-end;gap:4px">
              ${isRunning
                ? `<button class="btn small" type="button" data-ec-stop="${esc(st.profile_id)}" ${isBusy ? "disabled" : ""}>关闭</button>`
                : `<button class="btn small primary" type="button" data-ec-open="${esc(st.profile_id)}" ${isBusy ? "disabled" : ""}>打开</button>`}
              <button class="icon-btn" type="button" data-ec-edit="${esc(st.profile_id)}" title="编辑店铺站点、主子账号与打开前测 IP 开关" aria-label="编辑店铺配置">${icon("sliders")}</button>
              <button class="icon-btn danger" type="button" data-ec-del="${esc(st.id)}" title="从店铺列表移出（保留原浏览器窗口）" aria-label="移出店铺">${icon("trash")}</button>
            </div></td>
          </tr>`;
        }).join("");
      }
    }
  }

  window.loadEcommerceHub = async function loadEcommerceHub() {
    try {
      if (!state.profiles?.length && typeof refresh === "function") {
        await refresh({ silent: true }).catch(() => {});
      }
      const plat = $("ecomPlatFilter")?.value || "all";
      ecomDash = await api(`/ecommerce-ops/dashboard?platform=${encodeURIComponent(plat)}`);
      renderEcommerceHub();
    } catch (err) {
      toast(err.message, true);
    }
  };

  // Store Hub Listeners
  $("ecomPlatFilter")?.addEventListener("change", () => window.loadEcommerceHub());
  $("ecomHealthFilter")?.addEventListener("change", renderEcommerceHub);
  $("ecomRefreshBtn")?.addEventListener("click", () => window.loadEcommerceHub());
  $("ecomPreflightAllBtn")?.addEventListener("click", async () => {
    const btn = $("ecomPreflightAllBtn");
    if (btn) btn.disabled = true;
    try {
      toast("正在逐个测试所有店铺的代理 IP 与防关联状态…");
      const res = await api("/ecommerce-ops/stores/preflight-all", { method: "POST", body: "{}" });
      await refresh({ silent: true });
      await window.loadEcommerceHub();
      toast(`已检测 ${res.checked_count} 家店铺 IP：${res.pass_count} 正常 · ${res.warn_count} 提示 · ${res.block_count} 未绑/异常`, res.block_count > 0);
    } catch (err) {
      toast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  });
  $("epfRecheckBtn")?.addEventListener("click", async () => {
    if (!activePreflightPid) return;
    const btn = $("epfRecheckBtn");
    btn.disabled = true;
    try {
      const rep = await api(`/ecommerce-ops/stores/${encodeURIComponent(activePreflightPid)}/preflight`, { method: "POST", body: "{}" });
      openEcomPreflightReport(rep);
      await refresh({ silent: true });
      await window.loadEcommerceHub();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });
  $("epfOpenStoreBtn")?.addEventListener("click", async () => {
    if (!activePreflightPid) return;
    closeModal("ecomPreflightMask");
    await launchStoreWithRoleGuard(activePreflightPid);
  });
  $("ecomExportCsvBtn")?.addEventListener("click", () => {
    downloadAuthedFile("/api/v1/ecommerce-ops/stores/export.csv", `moltskin-ecommerce-stores-${new Date().toISOString().slice(0, 10)}.csv`, "已导出防关联店铺台账 CSV");
  });

  const ECOM_SELLER_URLS = {
    "Amazon": "https://sellercentral.amazon.com/",
    "TikTok Shop": "https://seller-us.tiktok.com/",
    "Shopify": "https://admin.shopify.com/",
    "Temu": "https://seller.temu.com/",
    "Shopee": "https://seller.shopee.com/",
    "Walmart": "https://seller.walmart.com/",
    "eBay": "https://www.ebay.com/sh/ovw",
    "Etsy": "https://www.etsy.com/your/shops/me/dashboard",
  };

  function openEcomStoreEditor(prefillPid = "", presetPlat = "Amazon") {
    $("esProfile").innerHTML = profileOptionsHtml("新建独立防关联店铺窗口（推荐）");
    $("esProfile").value = prefillPid || "";
    const curPid = $("esProfile").value;
    const existing = curPid ? (ecomDash?.stores || []).find((x) => x.profile_id === curPid) : null;
    const prof = curPid ? (state.profiles || []).find((x) => x.id === curPid) : null;
    const plat = existing?.platform || presetPlat || "Amazon";
    $("esPlatform").value = plat;
    $("esName").value = existing?.store_name || (prof ? prof.name : "");
    const reg = existing?.region || prof?.proxy?.country || "US";
    $("esRegion").value = Array.from($("esRegion").options).some((o) => o.value === reg) ? reg : "US";
    if ($("esAccountRole")) $("esAccountRole").value = existing?.account_role === "master" ? "master" : "sub";
    $("esSellerUrl").value = existing?.seller_url || "";
    $("esSellerUrl").placeholder = ECOM_SELLER_URLS[plat] || "https://sellercentral.amazon.com/";
    if ($("esProxy")) {
      const opts = [["", "暂不绑定（可在列表行内一键绑定独享代理）"], ...(state.proxies || []).map((px) => [
        px.id,
        `${px.name} · ${(px.protocol || "http").toUpperCase()}://${px.host}:${px.port}${px.exit_ip ? " (" + px.exit_ip + ")" : ""}`,
      ])];
      $("esProxy").innerHTML = opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
      $("esProxy").value = existing?.proxy_id || prof?.proxy_id || "";
    }
    if ($("esGuardEnabled")) $("esGuardEnabled").checked = existing ? Boolean(existing.store_guard_enabled) : true;
    if ($("esPreflightGate")) $("esPreflightGate").checked = existing ? Boolean(existing.preflight_gate !== false) : true;
    if ($("ecomStoreModalTitle")) $("ecomStoreModalTitle").textContent = existing ? "编辑跨境店铺配置" : "新建 / 绑定跨境店铺";
    if ($("esSaveBtn")) $("esSaveBtn").textContent = existing ? "保存店铺配置" : (curPid ? "绑定并开启防关联保护" : "创建店铺窗口");
    openModal("ecomStoreMask");
  }

  $("ecomUpsertStoreBtn")?.addEventListener("click", () => openEcomStoreEditor(""));
  $("esPlatform")?.addEventListener("change", () => {
    $("esSellerUrl").placeholder = ECOM_SELLER_URLS[$("esPlatform").value] || "https://sellercentral.amazon.com/";
  });
  $("esProfile")?.addEventListener("change", () => {
    const curPid = $("esProfile").value;
    const p = (state.profiles || []).find((x) => x.id === curPid);
    if (p && !$("esName").value) $("esName").value = p.name;
    if (p?.proxy_id && $("esProxy")) $("esProxy").value = p.proxy_id;
    if ($("esSaveBtn")) $("esSaveBtn").textContent = curPid ? "绑定并开启防关联保护" : "创建店铺窗口";
  });

  $("ecomStoreForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = $("esSaveBtn");
    if (saveBtn) saveBtn.disabled = true;
    try {
      const created = await api("/ecommerce-ops/stores", {
        method: "POST",
        body: JSON.stringify({
          profile_id: $("esProfile").value,
          platform: $("esPlatform").value,
          store_name: $("esName").value.trim(),
          region: $("esRegion").value || "US",
          account_role: $("esAccountRole")?.value || "sub",
          proxy_id: $("esProxy")?.value || "",
          seller_url: $("esSellerUrl").value.trim(),
          store_guard_enabled: Boolean($("esGuardEnabled")?.checked),
          preflight_gate: Boolean($("esPreflightGate")?.checked),
        }),
      });
      closeModal("ecomStoreMask");
      await refresh({ silent: true });
      await window.loadEcommerceHub();
      toast(`已就绪防关联跨境店铺：${created.store_name || $("esPlatform").value}`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  });

  $("page-ecommerce-hub")?.addEventListener("click", async (e) => {
    const quickBtn = e.target.closest("[data-ec-quick-create]");
    if (quickBtn) {
      const plat = quickBtn.dataset.ecQuickCreate;
      quickBtn.disabled = true;
      try {
        const created = await api("/ecommerce-ops/stores", {
          method: "POST",
          body: JSON.stringify({ platform: plat, region: "US", store_guard_enabled: true, preflight_gate: true }),
        });
        await refresh({ silent: true });
        await window.loadEcommerceHub();
        toast(`已创建防关联店铺窗口：${created.store_name || plat}`);
      } catch (err) {
        toast(err.message, true);
      } finally {
        quickBtn.disabled = false;
      }
      return;
    }

    const copyTotpBtn = e.target.closest("[data-ec-copy-totp]");
    if (copyTotpBtn) {
      const code = copyTotpBtn.dataset.code || "";
      if (code) {
        await navigator.clipboard.writeText(code).catch(() => {});
        toast(`已复制 6 位 2FA 验证码：${code}`);
      }
      return;
    }

    const autofillBtn = e.target.closest("[data-ec-autofill]");
    if (autofillBtn) {
      autofillBtn.disabled = true;
      try {
        const res = await api(`/profiles/${encodeURIComponent(autofillBtn.dataset.ecAutofill)}/autofill`, {
          method: "POST",
          body: JSON.stringify({ platform: autofillBtn.dataset.plat || "", submit: false }),
        });
        toast(`已自动填入卖家登录框（${(res.filled_fields || []).join(" / ") || "账密/2FA"}）`);
      } catch (err) {
        toast(err.message, true);
      } finally {
        autofillBtn.disabled = false;
      }
      return;
    }

    const pfBtn = e.target.closest("[data-ec-preflight]");
    if (pfBtn) {
      pfBtn.disabled = true;
      try {
        const rep = await api(`/ecommerce-ops/stores/${encodeURIComponent(pfBtn.dataset.ecPreflight)}/preflight`, {
          method: "POST",
          body: "{}",
        });
        openEcomPreflightReport(rep);
        await refresh({ silent: true });
        await window.loadEcommerceHub();
      } catch (err) {
        toast(err.message, true);
      } finally {
        pfBtn.disabled = false;
      }
      return;
    }

    const gotoBtn = e.target.closest("[data-ec-goto]");
    if (gotoBtn) {
      go(gotoBtn.dataset.ecGoto);
      return;
    }

    const prevGateBtn = e.target.closest("[data-ec-preview-gate]");
    if (prevGateBtn) {
      openGatePreviewModal();
      return;
    }

    const credBtn = e.target.closest("[data-ec-cred]");
    if (credBtn) {
      openEcomCredQuickModal(credBtn.dataset.ecCred, credBtn.dataset.plat || "");
      setTimeout(() => ($("ecCredUser")?.value ? $("ecCredTotp") : $("ecCredUser"))?.focus(), 60);
      return;
    }

    const proxyBtn = e.target.closest("[data-ec-proxy]");
    if (proxyBtn) {
      openQuickProxyModal(proxyBtn.dataset.ecProxy, proxyBtn.dataset.seq || "");
      return;
    }

    const guardBtn = e.target.closest("[data-ec-guard]");
    if (guardBtn) {
      const nextOn = guardBtn.dataset.enabled !== "1";
      try {
        const res = await api(`/ecommerce-ops/profiles/${guardBtn.dataset.ecGuard}/store-guard`, {
          method: "POST",
          body: JSON.stringify({ store_guard_enabled: nextOn, lock_current_ip: true }),
        });
        toast(nextOn
          ? `已开启防关联保护${res.bound_exit_ip ? `（已锁定固定 IP ${res.bound_exit_ip}）` : ""}`
          : "已关闭防关联保护");
        await refresh({ silent: true });
        await window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
      return;
    }

    const openBtn = e.target.closest("[data-ec-open]");
    if (openBtn) {
      await launchStoreWithRoleGuard(openBtn.dataset.ecOpen);
      return;
    }

    const stopBtn = e.target.closest("[data-ec-stop]");
    if (stopBtn) {
      await stopProfile(stopBtn.dataset.ecStop);
      window.loadEcommerceHub();
      return;
    }

    const editBtn = e.target.closest("[data-ec-edit]");
    if (editBtn) {
      openEcomStoreEditor(editBtn.dataset.ecEdit);
      return;
    }

    const delBtn = e.target.closest("[data-ec-del]");
    if (delBtn) {
      try {
        await api(`/ecommerce-ops/stores/${delBtn.dataset.ecDel}`, { method: "DELETE" });
        await refresh({ silent: true });
        await window.loadEcommerceHub();
        toast("已从防关联店铺台账移出（原指纹窗口已保留）");
      } catch (err) { toast(err.message, true); }
    }
  });

  // Seller Credentials & Live 2FA Quick Modal Handlers
  $("ecCredTotp")?.addEventListener("input", async () => {
    const raw = $("ecCredTotp").value.trim();
    const box = $("ecCredTotpPreviewBox");
    if (!raw || !box) { if (box) box.hidden = true; return; }
    try {
      const gen = await api("/totp/generate", { method: "POST", body: JSON.stringify({ secret: raw }) });
      box.hidden = false;
      $("ecCredTotpLiveCode").textContent = `${formatTotpSpaced(gen.code)} · ${gen.remaining_seconds}s`;
    } catch {
      box.hidden = true;
    }
  });
  $("ecCredClearTotpBtn")?.addEventListener("click", async () => {
    if (!editingEcomCredPid) return;
    try {
      await api(`/profiles/${encodeURIComponent(editingEcomCredPid)}`, { method: "PATCH", body: JSON.stringify({ totp_secret: "" }) });
      $("ecCredTotp").value = "";
      $("ecCredTotp").placeholder = "粘贴 Base32 密钥或 otpauth:// 链接";
      $("ecCredClearTotpBtn").hidden = true;
      if ($("ecCredTotpPreviewBox")) $("ecCredTotpPreviewBox").hidden = true;
      await refresh({ silent: true });
      await window.loadEcommerceHub();
      toast("已解绑该店铺的 2FA 密钥");
    } catch (err) { toast(err.message, true); }
  });
  $("ecomCredForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!editingEcomCredPid) return;
    const saveBtn = $("ecCredSaveBtn");
    if (saveBtn) saveBtn.disabled = true;
    try {
      const patchBody = { account_username: $("ecCredUser").value.trim() };
      const pw = $("ecCredPass").value;
      if (pw) patchBody.account_password = pw;
      const totp = $("ecCredTotp").value.trim();
      if (totp) patchBody.totp_secret = totp;
      await api(`/profiles/${encodeURIComponent(editingEcomCredPid)}`, {
        method: "PATCH",
        body: JSON.stringify(patchBody),
      });
      await api("/ecommerce-ops/stores", {
        method: "POST",
        body: JSON.stringify({
          profile_id: editingEcomCredPid,
          account_role: $("ecCredRole")?.value || "sub",
        }),
      });
      closeModal("ecomCredMask");
      await refresh({ silent: true });
      await window.loadEcommerceHub();
      toast("已保存卖家账密与 2FA 配置");
    } catch (err) {
      toast(err.message, true);
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  });

  // Security Gate Preview Modal Handlers
  $("egpStoreSelect")?.addEventListener("change", renderGatePreviewContent);
  $("egpGoBindProxyBtn")?.addEventListener("click", () => {
    closeModal("ecomGatePreviewMask");
    go("ecommerce-preflight");
  });

  // Page 2: Proxy Purity Probe & Pre-Flight Gate Matrix Handlers
  $("epPreviewGateTopBtn")?.addEventListener("click", () => openGatePreviewModal());
  $("epRunAllMatrixBtn")?.addEventListener("click", async () => {
    const btn = $("epRunAllMatrixBtn");
    if (btn) btn.disabled = true;
    try {
      toast("正在逐个测试所有店铺的代理 IP 与防关联状态…");
      const res = await api("/ecommerce-ops/stores/preflight-all", { method: "POST", body: "{}" });
      await refresh({ silent: true });
      await window.loadEcommerceHub();
      toast(`全部店铺 IP 检测完成：${res.pass_count} 正常 · ${res.warn_count} 提示 · ${res.block_count} 未绑/异常`, res.block_count > 0);
    } catch (err) { toast(err.message, true); }
    finally { if (btn) btn.disabled = false; }
  });

  let lastProbedProxyPayload = null;
  $("epRunProbeBtn")?.addEventListener("click", async () => {
    const btn = $("epRunProbeBtn");
    const proxyId = $("epPickExistingProxy")?.value || "";
    const text = $("epProbeInput")?.value.trim() || "";
    if (!proxyId && !text) return toast("请先选择代理池节点，或在输入框粘贴代理串", true);
    btn.disabled = true;
    try {
      const reqPayload = text ? { text } : { proxy_id: proxyId };
      const res = await api("/ecommerce-ops/proxy-probe", { method: "POST", body: JSON.stringify(reqPayload) });
      lastProbedProxyPayload = reqPayload;
      const pr = res.probe || {};
      const ok = pr.status === "ok" || pr.status === "slow";
      const stores = ecomDash?.stores || [];
      const storeOpts = stores.map((st) => `<option value="${esc(st.profile_id)}">#${profileSeq(st.profile_id)} ${esc(st.store_name)} (${esc(st.platform)})</option>`).join("");
      const ispCls = pr.ip_type === "datacenter" ? "warn" : (ok ? "ok" : "danger");
      const colBadge = res.has_collision
        ? `<span class="ops-badge danger">⛔ 与现有店铺撞 IP：${esc(res.colliding_stores.map((c) => c.store_name).join("、"))}</span>`
        : `<span class="ops-badge ok">✓ 未与现有店铺撞 IP</span>`;
      const wrap = $("epProbeResultWrap");
      if (wrap) {
        wrap.hidden = false;
        wrap.innerHTML = `<div class="ecom-probe-box">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
            <strong style="font-size:13.5px;font-variant-numeric:tabular-nums">${ok ? `实测出口：${esc(pr.exit_ip)}` : `探测失败：${esc(pr.error || "连接超时")}`}</strong>
            <div style="display:flex;gap:5px;flex-wrap:wrap">
              ${ok ? `<span class="ops-badge ${ispCls}">${esc(pr.ip_type_label || "网络正常")}${pr.isp_org ? " · " + esc(pr.isp_org.slice(0, 26)) : ""}</span>` : `<span class="ops-badge danger">连接不可用</span>`}
              ${ok ? colBadge : ""}
            </div>
          </div>
          ${ok ? `<div class="muted" style="font-size:12px">地区：${esc([pr.country, pr.region, pr.city].filter(Boolean).join(" · ") || "未知")} · 时区：${esc(pr.timezone || "自动")} · 延迟：${pr.latency_ms ?? "—"} ms</div>` : ""}
          ${stores.length && ok ? `<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding-top:6px;border-top:1px solid var(--border)">
            <select class="select" id="epBindTargetStore" style="flex:1;min-width:170px;height:31px;font-size:12px">${storeOpts}</select>
            <button class="btn small primary" type="button" id="epBindNowBtn" ${res.has_collision ? "disabled" : ""}>一键入库并绑定锁死 IP</button>
          </div>` : ""}
        </div>`;
      }
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("page-ecommerce-preflight")?.addEventListener("click", async (e) => {
    if (e.target.closest("#epBindNowBtn")) {
      const btn = e.target.closest("#epBindNowBtn");
      const targetPid = $("epBindTargetStore")?.value || "";
      if (!targetPid || !lastProbedProxyPayload) return;
      btn.disabled = true;
      try {
        const rep = await api(`/ecommerce-ops/stores/${encodeURIComponent(targetPid)}/bind-proxy`, {
          method: "POST",
          body: JSON.stringify(lastProbedProxyPayload),
        });
        await refresh({ silent: true });
        await window.loadEcommerceHub();
        toast(`已成功绑定独享代理并锁定白名单 IP：${rep.exit_ip || ""}`);
      } catch (err) { toast(err.message, true); }
      finally { btn.disabled = false; }
      return;
    }
    const singleBtn = e.target.closest("[data-ep-single-probe]");
    if (singleBtn) {
      singleBtn.disabled = true;
      try {
        const rep = await api(`/ecommerce-ops/stores/${encodeURIComponent(singleBtn.dataset.epSingleProbe)}/preflight`, { method: "POST", body: "{}" });
        openEcomPreflightReport(rep);
        await refresh({ silent: true });
        await window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
      finally { singleBtn.disabled = false; }
    }
  });

  $("page-ecommerce-preflight")?.addEventListener("change", async (e) => {
    const sw = e.target.closest("[data-ep-toggle-gate]");
    if (!sw) return;
    try {
      await api("/ecommerce-ops/stores", {
        method: "POST",
        body: JSON.stringify({ profile_id: sw.dataset.epToggleGate, preflight_gate: Boolean(sw.checked) }),
      });
      await window.loadEcommerceHub();
      toast(sw.checked ? "已开启「打开前先测 IP」保护" : "已关闭「打开前先测 IP」（点打开将直达卖家后台）");
    } catch (err) { toast(err.message, true); }
  });

  // Page 3: Old Store Cookie Migration & Read-Only AI Patrol Handlers
  $("emBackHubBtn")?.addEventListener("click", () => go("ecommerce-hub"));
  $("emImportCookieBtn")?.addEventListener("click", async () => {
    const pid = $("emTargetStore")?.value || "";
    const text = $("emCookieText")?.value.trim() || "";
    const mode = $("emCookieMode")?.value || "merge";
    if (!pid) return toast("请先选择目标跨境店铺窗口", true);
    if (!text) return toast("请先粘贴 JSON 或 Netscape 格式的店铺 Cookie", true);
    const btn = $("emImportCookieBtn");
    btn.disabled = true;
    try {
      const res = await api(`/profiles/${encodeURIComponent(pid)}/cookies`, {
        method: "PUT",
        body: JSON.stringify({ text, mode }),
      });
      $("emCookieText").value = "";
      await refresh({ silent: true });
      await window.loadEcommerceHub();
      toast(`已成功免重登写入 ${res.applied ?? res.parsed ?? 0} 条卖家 Cookie`);
    } catch (err) { toast(err.message, true); }
    finally { btn.disabled = false; }
  });
  $("emExportJsonBtn")?.addEventListener("click", () => {
    const pid = $("emTargetStore")?.value || "";
    if (!pid) return toast("请先选择要导出备份的店铺", true);
    downloadAuthedFile(`/api/v1/profiles/${encodeURIComponent(pid)}/cookies/export?format=json`, `store-cookies-${pid}.json`, "已导出店铺登录态 Cookie JSON 备份");
  });
  $("emClearCookieBtn")?.addEventListener("click", async () => {
    const pid = $("emTargetStore")?.value || "";
    if (!pid) return toast("请先选择目标店铺", true);
    const ok = await askConfirm({ title: "清空店铺沙箱 Cookie", text: "确定清空该店铺窗口内的全部登录 Cookie 吗？清空后需重新登录或导入备份。", okText: "确认清空", danger: true });
    if (!ok) return;
    try {
      await api(`/profiles/${encodeURIComponent(pid)}/cookies`, { method: "DELETE" });
      await refresh({ silent: true });
      await window.loadEcommerceHub();
      toast("已清空该店铺沙箱 Cookie");
    } catch (err) { toast(err.message, true); }
  });

  $("page-ecommerce-migration")?.addEventListener("click", async (e) => {
    const pickBtn = e.target.closest("[data-em-pick-store]");
    if (pickBtn) {
      if ($("emTargetStore")) $("emTargetStore").value = pickBtn.dataset.emPickStore;
      $("emCookieText")?.focus();
      return;
    }
    const expBtn = e.target.closest("[data-em-export-one]");
    if (expBtn) {
      const pid = expBtn.dataset.emExportOne;
      downloadAuthedFile(`/api/v1/profiles/${encodeURIComponent(pid)}/cookies/export?format=json`, `store-cookies-${pid}.json`, "已导出店铺 Cookie JSON 备份");
      return;
    }
    const openBtn = e.target.closest("[data-em-open-store]");
    if (openBtn) {
      await launchStoreWithRoleGuard(openBtn.dataset.emOpenStore);
    }
  });

  // Listing Anti-Hijack & Warning Letter Listeners
  $("ecomAddListingBtn")?.addEventListener("click", () => {
    $("ecomListingForm").reset();
    const nonGuarded = [...(state.profiles || [])]
      .filter((p) => !p.store_guard_enabled)
      .sort((a, b) => profileSeq(a.id) - profileSeq(b.id));
    $("elScoutProfile").innerHTML = `<option value="">不指定（公用买家侦察）</option>` +
      nonGuarded.map((p) => `<option value="${esc(p.id)}">#${profileSeq(p.id)} ${esc(p.name)}</option>`).join("");
    openModal("ecomListingMask");
  });

  $("ecomListingForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/ecommerce-ops/listings", {
        method: "POST",
        body: JSON.stringify({
          platform: $("elPlatform").value,
          sku_or_asin: $("elAsin").value.trim(),
          product_title: $("elTitle").value.trim(),
          scout_profile_id: $("elScoutProfile").value || null,
          product_url: $("elUrl").value.trim(),
          our_price: Number($("elOurPrice").value) || 0,
          buybox_price: Number($("elBuyboxPrice").value) || 0,
          seller_count: Number($("elSellerCount").value) || 1,
          hijacker_names: $("elHijackers").value.trim(),
          bsr_rank: Number($("elBsr").value) || 0,
          rating: Number($("elRating").value) || 4.8,
        }),
      });
      closeModal("ecomListingMask");
      toast("已加入防跟卖与购物车监控");
      window.loadEcommerceHub();
    } catch (err) { toast(err.message, true); }
  });

  async function loadHijackLetterModal(itemId) {
    activeWarningListingId = itemId;
    try {
      const brand = $("elBrandInput")?.value.trim() || "PrimeGear";
      const res = await api(`/ecommerce-ops/listings/${encodeURIComponent(itemId)}/warning-letter`, {
        method: "POST",
        body: JSON.stringify({ brand_name: brand }),
      });
      $("elChecklistBox").innerHTML = (res.checklist || []).map((c) => `<div>${esc(c)}</div>`).join("");
      $("elLetterText").value = res.letter || "";
      openModal("ecomLetterMask");
    } catch (err) { toast(err.message, true); }
  }

  $("elRegenLetterBtn")?.addEventListener("click", () => {
    if (activeWarningListingId) loadHijackLetterModal(activeWarningListingId);
  });
  $("elCopyLetterBtn")?.addEventListener("click", async () => {
    await navigator.clipboard.writeText($("elLetterText").value || "");
    toast("已复制英文 Cease & Desist 警告信全文");
  });

  $("page-ecommerce-listings")?.addEventListener("click", async (e) => {
    const letterBtn = e.target.closest("[data-ec-letter]");
    if (letterBtn) {
      await loadHijackLetterModal(letterBtn.dataset.ecLetter);
      return;
    }
    const revBtn = e.target.closest("[data-ec-scrape-rev]");
    if (revBtn) {
      try {
        const job = await api(`/ecommerce-ops/listings/${revBtn.dataset.ecScrapeRev}/scrape-reviews`, { method: "POST" });
        toast(`已派发差评痛点采集任务「${job.name}」，可前往数据采集工作台执行`);
      } catch (err) { toast(err.message, true); }
      return;
    }
    const delLst = e.target.closest("[data-ec-del-listing]");
    if (delLst) {
      try {
        await api(`/ecommerce-ops/listings/${delLst.dataset.ecDelListing}`, { method: "DELETE" });
        toast("已移除防跟卖监控条目");
        window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
    }
  });

  // Profit & Unit Economics Calculator Listeners
  $("pfPlatform")?.addEventListener("change", () => {
    const p = LOCAL_FEE_PRESETS[$("pfPlatform").value];
    if (p) {
      $("pfPlatFeePct").value = p.platform_fee_pct;
      $("pfFulfillment").value = p.fulfillment_fee;
      $("pfAdPct").value = p.affiliate_or_ad_pct;
      $("pfReturnPct").value = p.return_rate_pct;
      if ($("profitPresetHint")) $("profitPresetHint").textContent = p.note;
    }
    recomputeLiveProfitCard();
  });
  $("profitCalcInputs")?.addEventListener("input", recomputeLiveProfitCard);
  $("pfFilterStage")?.addEventListener("change", renderEcommerceHub);

  $("pfSaveModelBtn")?.addEventListener("click", async () => {
    const skuName = $("pfSkuName").value.trim() || `${$("pfPlatform").value} 选品测算`;
    try {
      await api("/ecommerce-ops/profit-models", {
        method: "POST",
        body: JSON.stringify({
          sku_name: skuName,
          platform: $("pfPlatform").value,
          fx_rate: Number($("pfFxRate").value) || 7.2,
          sale_price: Number($("pfSalePrice").value) || 0,
          cogs_cny: Number($("pfCogsCny").value) || 0,
          first_leg_cny: Number($("pfFirstLegCny").value) || 0,
          fulfillment_fee: Number($("pfFulfillment").value) || 0,
          platform_fee_pct: Number($("pfPlatFeePct").value) || 0,
          affiliate_or_ad_pct: Number($("pfAdPct").value) || 0,
          return_rate_pct: Number($("pfReturnPct").value) || 0,
          other_cost: Number($("pfOtherCost").value) || 0,
          stage: $("pfStage").value,
        }),
      });
      $("pfSkuName").value = "";
      toast(`已将「${skuName}」保存至选品测算立项表`);
      window.loadEcommerceHub();
    } catch (err) { toast(err.message, true); }
  });

  $("page-ecommerce-profit")?.addEventListener("click", async (e) => {
    const stgBtn = e.target.closest("[data-pf-stage]");
    if (stgBtn) {
      try {
        await api(`/ecommerce-ops/profit-models/${stgBtn.dataset.pfStage}`, {
          method: "PATCH",
          body: JSON.stringify({ stage: stgBtn.dataset.next }),
        });
        window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const delBtn = e.target.closest("[data-pf-del]");
    if (delBtn) {
      try {
        await api(`/ecommerce-ops/profit-models/${delBtn.dataset.pfDel}`, { method: "DELETE" });
        window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
    }
  });

  // VOC & Affiliate Seeding Listeners
  $("ecomVocTabs")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-evoc-tab]");
    if (!btn) return;
    ecomVocTab = btn.dataset.evocTab;
    document.querySelectorAll("#ecomVocTabs button").forEach((b) => b.classList.toggle("active", b === btn));
    renderEcommerceHub();
  });
  $("ecomVocStatusFilter")?.addEventListener("change", renderEcommerceHub);
  $("ecomAffStageFilter")?.addEventListener("change", renderEcommerceHub);

  $("ecomAddVocBtn")?.addEventListener("click", () => {
    $("ecomVocForm").reset();
    $("evProfile").innerHTML = profileOptionsHtml("不指定特定店铺窗口");
    openModal("ecomVocMask");
  });
  $("ecomVocForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/ecommerce-ops/voc", {
        method: "POST",
        body: JSON.stringify({
          profile_id: $("evProfile").value || null,
          ticket_type: $("evType").value,
          order_or_asin: $("evOrderAsin").value.trim(),
          buyer_handle: $("evBuyer").value.trim(),
          rating: Number($("evRating").value) || 1,
          content: $("evContent").value.trim(),
        }),
      });
      closeModal("ecomVocMask");
      ecomVocTab = "voc";
      document.querySelectorAll("#ecomVocTabs button").forEach((b) => b.classList.toggle("active", b.dataset.evocTab === "voc"));
      toast("已生成平台合规售后回复草稿并入库");
      window.loadEcommerceHub();
    } catch (err) { toast(err.message, true); }
  });

  $("ecomAddAffBtn")?.addEventListener("click", () => {
    $("ecomAffForm").reset();
    openModal("ecomAffMask");
  });
  $("ecomAffForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/ecommerce-ops/affiliates", {
        method: "POST",
        body: JSON.stringify({
          platform: $("eaPlatform").value,
          creator_handle: $("eaCreator").value.trim(),
          product_sku: $("eaSku").value.trim(),
          commission_pct: Number($("eaCommission").value) || 15,
          sample_tracking_no: $("eaTracking").value.trim(),
          stage: $("eaStage").value,
          orders_driven: Number($("eaOrders").value) || 0,
          gmv_driven: Number($("eaGmv").value) || 0,
        }),
      });
      closeModal("ecomAffMask");
      ecomVocTab = "affiliates";
      document.querySelectorAll("#ecomVocTabs button").forEach((b) => b.classList.toggle("active", b.dataset.evocTab === "affiliates"));
      toast("已登记达人寄样履约记录");
      window.loadEcommerceHub();
    } catch (err) { toast(err.message, true); }
  });

  $("page-ecommerce-voc")?.addEventListener("click", async (e) => {
    const cp = e.target.closest("[data-voc-copy]");
    if (cp) {
      const item = (ecomDash?.voc_tickets || []).find((x) => x.id === cp.dataset.vocCopy);
      if (item?.compliant_reply) {
        await navigator.clipboard.writeText(item.compliant_reply);
        toast("已复制平台合规售后回复草稿");
      }
      return;
    }
    const op = e.target.closest("[data-voc-open]");
    if (op) {
      await startProfile(op.dataset.vocOpen);
      return;
    }
    const resBtn = e.target.closest("[data-voc-resolve]");
    if (resBtn) {
      try {
        await api(`/ecommerce-ops/voc/${resBtn.dataset.vocResolve}`, {
          method: "PATCH",
          body: JSON.stringify({ status: "resolved" }),
        });
        window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const delVoc = e.target.closest("[data-voc-del]");
    if (delVoc) {
      try {
        await api(`/ecommerce-ops/voc/${delVoc.dataset.vocDel}`, { method: "DELETE" });
        window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const affNext = e.target.closest("[data-aff-next]");
    if (affNext) {
      try {
        await api(`/ecommerce-ops/affiliates/${affNext.dataset.affNext}`, {
          method: "PATCH",
          body: JSON.stringify({ stage: affNext.dataset.stage }),
        });
        window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const affDel = e.target.closest("[data-aff-del]");
    if (affDel) {
      try {
        await api(`/ecommerce-ops/affiliates/${affDel.dataset.affDel}`, { method: "DELETE" });
        window.loadEcommerceHub();
      } catch (err) { toast(err.message, true); }
    }
  });

  if (typeof window.registerPageHooks === "function") {
    const ecomPages = ["ecommerce-hub", "ecommerce-preflight", "ecommerce-migration"];
    const ecomHook = {
      open() {
        window.loadEcommerceHub?.();
      },
      onRefresh() {
        window.loadEcommerceHub?.();
      },
    };
    for (const pg of ecomPages) {
      window.registerPageHooks(pg, ecomHook);
    }
    const activePage = ecomPages.find((pg) => $(`page-${pg}`)?.classList.contains("active"));
    if (activePage) {
      window.syncWorkspaceModeForPage?.(activePage);
      window.loadEcommerceHub?.();
    }
  }

})();
