/* ---------------- 表格批量导入（Excel / CSV / 粘贴）与表格导出 ---------------- */
(() => {
  const tiState = {
    step: 1,
    file: null,
    mapping: null,
    preview: null,
    excluded: new Set(),
    result: null,
    busy: false,
  };

  function _authHeaders() {
    const tok = window.__MOLTSKIN_API_TOKEN__ || (typeof TOKEN === "string" ? TOKEN : "");
    return tok ? { Authorization: "Bearer " + tok } : {};
  }

  async function _authedDownload(url, fallbackName) {
    const res = await fetch(url, { headers: _authHeaders() });
    if (!res.ok) {
      let msg = `请求失败 (${res.status})`;
      try {
        const j = await res.json();
        msg = j?.error?.message || j?.detail?.message || j?.detail || msg;
      } catch { /* ignore */ }
      throw new Error(msg);
    }
    const blob = await res.blob();
    let filename = fallbackName;
    const disp = res.headers.get("content-disposition") || "";
    const mUtf8 = disp.match(/filename\*=UTF-8''([^;]+)/i);
    const mPlain = disp.match(/filename="([^"]+)"/i);
    if (mUtf8) {
      try { filename = decodeURIComponent(mUtf8[1]); } catch { /* ignore */ }
    } else if (mPlain) {
      filename = mPlain[1];
    }
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 2500);
  }

  async function _postTableForm(path, formData) {
    const res = await fetch("/api/v1" + path, {
      method: "POST",
      headers: _authHeaders(),
      body: formData,
    });
    const text = await res.text();
    let payload = null;
    try { payload = text ? JSON.parse(text) : null; } catch { payload = null; }
    if (!res.ok) {
      const msg = payload?.error?.message || payload?.detail?.message || payload?.detail || `操作失败 (${res.status})`;
      throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    }
    return payload?.data ?? payload;
  }

  function _populateModuleSelect() {
    const sel = $("tiDefaultModule");
    if (!sel) return;
    const prev = sel.value;
    const mods = Array.isArray(typeof MODULES !== "undefined" ? MODULES : null) ? MODULES : [];
    sel.innerHTML = `<option value="">不指定（按表格列）</option>` +
      mods.map((m) => `<option value="${esc(m.key)}">${esc(m.label || m.key)}</option>`).join("");
    if (prev && mods.some((m) => m.key === prev)) sel.value = prev;
  }

  function _populatePlatformSelect() {
    const sel = $("tiDefaultPlatform");
    if (!sel) return;
    const prev = sel.value;
    const meta = typeof SOCIAL_META === "object" && SOCIAL_META ? SOCIAL_META : null;
    const entries = meta
      ? Object.entries(meta).map(([k, v]) => [k, v?.label || k])
      : [
          ["tiktok", "TikTok"], ["instagram", "Instagram"], ["youtube", "YouTube"],
          ["facebook", "Facebook"], ["x", "X (Twitter)"], ["linkedin", "LinkedIn"],
          ["reddit", "Reddit"], ["amazon", "Amazon"], ["shopify", "Shopify"],
          ["outlook", "Outlook"], ["gmail", "Gmail"],
        ];
    sel.innerHTML = `<option value="">不指定（按表格列）</option>` +
      entries.map(([k, label]) => `<option value="${esc(k)}">${esc(label)}</option>`).join("");
    if (prev && entries.some(([k]) => k === prev)) sel.value = prev;
  }

  function _populateGroupSelect() {
    const sel = $("tiDefaultGroup");
    if (!sel) return;
    const prev = sel.value;
    const groups = Array.isArray(state?.groups) ? state.groups : [];
    sel.innerHTML = `<option value="">不指定（按表格列自动建组）</option>` +
      groups.map((g) => `<option value="${esc(g.id)}">${esc(g.name)}</option>`).join("");
    if (prev && groups.some((g) => g.id === prev)) sel.value = prev;
  }

  function _setStep(step) {
    tiState.step = step;
    if ($("tiStep1")) $("tiStep1").hidden = step !== 1;
    if ($("tiStep2")) $("tiStep2").hidden = step !== 2;
    if ($("tiStep3")) $("tiStep3").hidden = step !== 3;

    if ($("tiCancelBtn")) $("tiCancelBtn").hidden = step === 3;
    if ($("tiBackStep1Btn")) $("tiBackStep1Btn").hidden = step !== 2;
    if ($("tiNextPreviewBtn")) $("tiNextPreviewBtn").hidden = step !== 1;
    if ($("tiCommitBtn")) $("tiCommitBtn").hidden = step !== 2;
    if ($("tiFinishBtn")) $("tiFinishBtn").hidden = step !== 3;

    document.querySelectorAll("#tiSteps [data-ti-step]").forEach((el) => {
      const n = Number(el.dataset.tiStep);
      el.classList.toggle("active", n === step);
      el.classList.toggle("done", n < step);
    });
  }

  function _showError(id, msg) {
    const el = $(id);
    if (!el) return;
    el.textContent = msg || "";
    el.hidden = !msg;
  }

  function _updateDropzoneUI() {
    const file = tiState.file;
    if ($("tiDropTitle")) {
      $("tiDropTitle").textContent = file
        ? `已选文件：${file.name}`
        : "点击选择或将 .xlsx / .csv / .txt / .json 文件拖到此处";
    }
    if ($("tiDropSub")) {
      if (file) {
        const kb = Math.max(1, Math.round(file.size / 1024));
        $("tiDropSub").textContent = `文件大小：${kb >= 1024 ? (kb / 1024).toFixed(2) + " MB" : kb + " KB"}`;
      } else {
        $("tiDropSub").textContent = "兼容比特浏览器 / AdsPower 导出的 Excel、CSV、JSON 与 AdsPower 文本 (.txt)，自动识别编码与字段，最大 20 MB";
      }
    }
    if ($("tiClearFileBtn")) $("tiClearFileBtn").hidden = !file;
  }

  function _buildFormData(includeMapping) {
    const fd = new FormData();
    if (tiState.file) {
      fd.append("file", tiState.file, tiState.file.name);
      fd.append("filename", tiState.file.name);
    }
    const pasted = ($("tiPasteArea")?.value || "").trim();
    if (!tiState.file && pasted) {
      fd.append("pasted_text", pasted);
    }
    if (includeMapping && tiState.mapping) {
      fd.append("mapping", JSON.stringify(tiState.mapping));
    }
    fd.append("reuse_proxy", $("tiReuseProxy")?.checked ? "true" : "false");
    fd.append("sync_vault", $("tiSyncVault")?.checked ? "true" : "false");
    fd.append("randomize_fingerprint", $("tiRandFp")?.checked ? "true" : "false");
    const plat = $("tiDefaultPlatform")?.value || "";
    if (plat) fd.append("default_platform", plat);
    const mod = $("tiDefaultModule")?.value || "";
    if (mod) fd.append("default_modules", JSON.stringify([mod]));
    const gid = $("tiDefaultGroup")?.value || "";
    if (gid) fd.append("default_group_id", gid);
    return fd;
  }

  function _selectedImportCount() {
    const rows = tiState.preview?.rows || [];
    return rows.filter((r) => r.status !== "error" && !tiState.excluded.has(r.row_num)).length;
  }

  function _updateCommitButton() {
    const btn = $("tiCommitBtn");
    if (!btn) return;
    const count = _selectedImportCount();
    btn.disabled = tiState.busy || count === 0;
    btn.textContent = tiState.busy ? "正在批量导入…" : `开始批量导入（${count} 条）`;
  }

  function _renderStep2() {
    const data = tiState.preview;
    if (!data) return;
    const s = data.summary || {};

    if ($("tiSummaryBar")) {
      const pills = [];
      const src = data.detected_source;
      if (src && src.id && src.id !== "generic") {
        pills.push(`<span class="ti-pill ok">自动识别：${esc(src.label || src.id)}</span>`);
      }
      pills.push(
        `<span class="ti-pill">共 ${s.total_rows || 0} 行</span>`,
        `<span class="ti-pill ok">可导入 ${s.valid_rows || 0} 行</span>`,
      );
      if (s.duplicate_rows) pills.push(`<span class="ti-pill warn">幂等跳过 ${s.duplicate_rows} 行</span>`);
      if (s.warning_rows) pills.push(`<span class="ti-pill warn">提示 ${s.warning_rows} 行</span>`);
      if (s.direct_proxy_warning_rows) pills.push(`<span class="ti-pill warn">将变直连 ${s.direct_proxy_warning_rows} 行</span>`);
      if (s.error_rows) pills.push(`<span class="ti-pill err">异常 ${s.error_rows} 行（自动跳过）</span>`);
      if (s.proxies_to_create) pills.push(`<span class="ti-pill">新建代理 ${s.proxies_to_create}</span>`);
      if (s.proxies_to_reuse) pills.push(`<span class="ti-pill">复用代理 ${s.proxies_to_reuse}</span>`);
      if (s.cookies_rows) pills.push(`<span class="ti-pill ok">含 Cookie ${s.cookies_rows} 行</span>`);
      if (s.email_oauth_rows) pills.push(`<span class="ti-pill ok">OAuth2 邮箱 ${s.email_oauth_rows} 行</span>`);
      if (s.groups_to_create) pills.push(`<span class="ti-pill">自动建组 ${s.groups_to_create}</span>`);
      $("tiSummaryBar").innerHTML = pills.join("");
    }

    const limitWarn = $("tiLimitWarn");
    if (limitWarn) {
      if (s.exceeds_limit) {
        limitWarn.textContent = `当前剩余环境额度为 ${s.remaining_capacity}（上限 ${s.profile_limit}），超出部分将跳过；你可以先在「设置」调高上限或取消勾选部分行。`;
        limitWarn.hidden = false;
      } else {
        limitWarn.hidden = true;
      }
    }

    const directProxyWarn = $("tiDirectProxyWarn");
    if (directProxyWarn) {
      if (s.direct_proxy_warning_rows) {
        directProxyWarn.textContent = `高危提醒：有 ${s.direct_proxy_warning_rows} 个环境在原导出文件中仅包含代理编号（proxyid）而缺少主机与端口，导入后将变为系统直连；请导入后先重新绑定代理 IP 再打开窗口，避免暴露真实 IP。`;
        directProxyWarn.hidden = false;
      } else {
        directProxyWarn.hidden = true;
      }
    }

    // Column mapper
    const cols = data.columns || [];
    const fields = data.fields || [];
    const mapping = data.mapping || {};
    const mappedCount = Object.values(mapping).filter((v) => v !== null && v !== undefined).length;
    if ($("tiMapperTitle")) {
      $("tiMapperTitle").textContent = `列映射设置（已自动匹配 ${mappedCount} / ${cols.length} 列）`;
    }
    if ($("tiPresetBar")) {
      const bar = $("tiPresetBar");
      const presets = [];
      if (cols.length >= 7) {
        presets.push({
          id: "social_oauth_7",
          label: "7段：社媒 + Outlook OAuth2",
          map: {
            account_username: 0, account_password: 1, email_otp_address: 2,
            email_password: 3, email_oauth_refresh_token: 4, email_oauth_client_id: 5,
            email_recovery_address: 6,
          },
        });
      }
      if (cols.length >= 6) {
        presets.push({
          id: "social_oauth_6",
          label: "6段：社媒 + Outlook OAuth2",
          map: {
            account_username: 0, account_password: 1, email_otp_address: 2,
            email_password: 3, email_oauth_refresh_token: 4, email_oauth_client_id: 5,
          },
        });
      }
      if (cols.length >= 4) {
        presets.push({
          id: "mail_oauth_4",
          label: "4段：Outlook OAuth2",
          map: {
            email_otp_address: 0, email_password: 1,
            email_oauth_refresh_token: 2, email_oauth_client_id: 3,
          },
        });
        presets.push({
          id: "social_mail_4",
          label: "4段：账号|密码|邮箱|邮箱密码",
          map: {
            account_username: 0, account_password: 1,
            email_otp_address: 2, email_password: 3,
          },
        });
      }
      if (presets.length) {
        bar.hidden = false;
        bar.innerHTML = `<span class="ti-preset-label">快捷映射：</span>` +
          presets.map((pr) => `<button type="button" class="ti-preset-btn" data-ti-preset="${esc(pr.id)}">${esc(pr.label)}</button>`).join("") +
          `<button type="button" class="ti-preset-btn" data-ti-preset="auto">恢复自动识别</button>`;
        bar.querySelectorAll("[data-ti-preset]").forEach((btn) => {
          btn.onclick = () => {
            const pid = btn.dataset.tiPreset;
            tiState.excluded.clear();
            if (pid === "auto") {
              tiState.mapping = null;
              _runPreview(false);
              return;
            }
            const picked = presets.find((x) => x.id === pid);
            if (!picked) return;
            const nextMap = {};
            fields.forEach((f) => { nextMap[f.key] = null; });
            Object.assign(nextMap, picked.map);
            tiState.mapping = nextMap;
            _runPreview(true);
          };
        });
      } else {
        bar.hidden = true;
        bar.innerHTML = "";
      }
    }
    if ($("tiMapperGrid")) {
      const colOpts = `<option value="">— 不导入 —</option>` + cols.map((c) => {
        const sample = c.sample ? ` (${c.sample})` : "";
        return `<option value="${c.index}">${esc(c.header + sample)}</option>`;
      }).join("");
      $("tiMapperGrid").innerHTML = fields.map((f) => {
        const cur = mapping[f.key];
        return `<label class="ti-map-item">
          <span>${esc(f.label)}</span>
          <select class="select" data-ti-map="${esc(f.key)}">${colOpts}</select>
        </label>`;
      }).join("");
      $("tiMapperGrid").querySelectorAll("[data-ti-map]").forEach((sel) => {
        const val = mapping[sel.dataset.tiMap];
        sel.value = val === null || val === undefined ? "" : String(val);
        sel.onchange = () => {
          tiState.mapping = { ...(tiState.mapping || mapping) };
          tiState.mapping[sel.dataset.tiMap] = sel.value === "" ? null : Number(sel.value);
          tiState.excluded.clear();
          _runPreview(true);
        };
      });
    }

    // Preview table rows
    const rows = data.rows || [];
    const validRows = rows.filter((r) => r.status !== "error");
    const selectAll = $("tiSelectAllRows");
    if (selectAll) {
      const checkedValid = validRows.filter((r) => !tiState.excluded.has(r.row_num)).length;
      selectAll.disabled = !validRows.length;
      selectAll.checked = validRows.length > 0 && checkedValid === validRows.length;
      selectAll.indeterminate = checkedValid > 0 && checkedValid < validRows.length;
    }

    if ($("tiPreviewRows")) {
      $("tiPreviewRows").innerHTML = rows.map((r) => {
        const isErr = r.status === "error";
        const checked = !isErr && !tiState.excluded.has(r.row_num);
        const stBadge = isErr
          ? `<span class="ti-badge err">错误</span>`
          : r.duplicate_external_id
            ? `<span class="ti-badge neutral">已存在</span>`
            : r.status === "warning"
              ? `<span class="ti-badge warn">提示</span>`
              : `<span class="ti-badge ok">就绪</span>`;

        const metaParts = [];
        if (r.external_id) metaParts.push(`外部ID: ${r.external_id}`);
        if (r.group_name) metaParts.push(`分组: ${r.group_name}`);
        if (r.modules?.length) metaParts.push(`模块: ${moduleLabelsText(r.modules)}`);
        if (r.tags?.length) metaParts.push(`标签: ${r.tags.slice(0, 3).join(", ")}`);

        const credBadges = [];
        if (r.social_platform) credBadges.push(`<span class="ti-badge neutral">${esc(r.social_platform)}</span>`);
        if (r.has_password) credBadges.push(`<span class="ti-badge neutral">密码 ••••</span>`);
        if (r.has_totp) credBadges.push(`<span class="ti-badge neutral">2FA</span>`);
        if (r.has_email_oauth) {
          const tip = r.email_otp_address ? `OAuth2 直连接码 · ${r.email_otp_address}` : "OAuth2 直连接码";
          credBadges.push(`<span class="ti-badge ok" title="${esc(tip)}">OAuth2 邮箱</span>`);
        } else if (r.email_otp_address) {
          credBadges.push(`<span class="ti-badge neutral" title="${esc(r.email_otp_address)}">邮箱</span>`);
        }
        if (r.cookie_count) credBadges.push(`<span class="ti-badge neutral">Cookie ${r.cookie_count}</span>`);

        let proxyHtml = `<span class="muted">直连</span>`;
        if (r.proxy_summary) {
          const pxTag = r.proxy_action === "reuse"
            ? `<span class="ti-badge neutral">复用</span>`
            : `<span class="ti-badge ok">新建</span>`;
          proxyHtml = `<div><code style="font-size:11.5px">${esc(r.proxy_summary)}</code></div><div style="margin-top:2px">${pxTag}</div>`;
        } else if (r.direct_ip_warning) {
          proxyHtml = `<div><span class="ti-badge warn">将变直连</span></div><div class="ti-cell-sub" style="color:#b45309">仅含 proxyid: ${esc(r.proxy_ref_id || "")}</div>`;
        }

        const noteLines = [
          ...(r.errors || []).map((e) => `<div style="color:#dc2626">${esc(e)}</div>`),
          ...(r.warnings || []).map((w) => `<div style="color:#b45309">${esc(w)}</div>`),
        ];
        if (!noteLines.length && r.remark) {
          noteLines.push(`<div class="muted">${esc(r.remark.slice(0, 50))}</div>`);
        }

        return `<tr class="${isErr ? "ti-row-err" : ""}">
          <td style="text-align:center">
            <input type="checkbox" data-ti-row="${r.row_num}" ${checked ? "checked" : ""} ${isErr ? "disabled" : ""} aria-label="选择第 ${r.row_num} 行">
          </td>
          <td class="muted">${r.row_num}</td>
          <td>${stBadge}</td>
          <td>
            <strong>${esc(r.name)}</strong>
            ${metaParts.length ? `<div class="ti-cell-sub">${esc(metaParts.join(" · "))}</div>` : ""}
          </td>
          <td>
            <div>${r.account_username ? esc(r.account_username) : '<span class="muted">—</span>'}</div>
            ${credBadges.length ? `<div class="ti-cell-tags">${credBadges.join("")}</div>` : ""}
          </td>
          <td>${proxyHtml}</td>
          <td>${noteLines.length ? noteLines.join("") : '<span class="muted">—</span>'}</td>
        </tr>`;
      }).join("");
    }
    _updateCommitButton();
  }

  async function _runPreview(keepMapping = false) {
    if (tiState.busy) return;
    _showError("tiStep1Error", "");
    _showError("tiStep2Error", "");
    const pasted = ($("tiPasteArea")?.value || "").trim();
    if (!tiState.file && !pasted) {
      _showError("tiStep1Error", "请先选择 .xlsx / .csv / .txt / .json 文件，或在下方粘贴表格、JSON 或 AdsPower 导出文本。");
      return;
    }
    tiState.busy = true;
    if ($("tiNextPreviewBtn")) {
      $("tiNextPreviewBtn").disabled = true;
      $("tiNextPreviewBtn").textContent = "正在解析…";
    }
    try {
      const fd = _buildFormData(keepMapping);
      const data = await _postTableForm("/import/table/preview", fd);
      tiState.preview = data;
      tiState.mapping = { ...(data.mapping || {}) };
      if (!keepMapping) tiState.excluded.clear();
      _setStep(2);
      _renderStep2();
    } catch (err) {
      _showError(tiState.step === 2 ? "tiStep2Error" : "tiStep1Error", err.message);
    } finally {
      tiState.busy = false;
      if ($("tiNextPreviewBtn")) {
        $("tiNextPreviewBtn").disabled = false;
        $("tiNextPreviewBtn").textContent = "下一步：解析并预览";
      }
      _updateCommitButton();
    }
  }

  async function _runCommit() {
    if (tiState.busy) return;
    _showError("tiStep2Error", "");
    if (_selectedImportCount() === 0) {
      _showError("tiStep2Error", "没有勾选可导入的有效行。");
      return;
    }
    tiState.busy = true;
    _updateCommitButton();
    try {
      const fd = _buildFormData(true);
      fd.append("excluded_rows", JSON.stringify([...tiState.excluded]));
      const res = await _postTableForm("/import/table/commit", fd);
      tiState.result = res;
      _renderStep3(res);
      _setStep(3);
      let importMsg = `已批量导入 ${res.created || 0} 个浏览器窗口`;
      if (res.skipped_duplicates) importMsg += `，幂等跳过 ${res.skipped_duplicates} 个已存在环境`;
      if (typeof res.hardware_collision_pairs === "number" && (res.created || 0) > 0) {
        importMsg += `，本批硬件画像碰撞 ${res.hardware_collision_pairs} 对`;
        if (res.hardware_pool_exhausted) importMsg += "（组合池已用尽）";
      }
      toast(importMsg);
      await Promise.all([
        typeof refresh === "function" ? refresh({ silent: true }) : Promise.resolve(),
        typeof refreshProxies === "function" ? refreshProxies() : Promise.resolve(),
      ]);
      const localRoot = ($("tiLocalRootDir")?.value || "").trim();
      if (localRoot && typeof window.runBatchLocalDirImport === "function") {
        await _runStep3LocalDirSync(localRoot, res);
      }
    } catch (err) {
      _showError("tiStep2Error", err.message);
    } finally {
      tiState.busy = false;
      _updateCommitButton();
    }
  }

  function _renderStep3(res) {
    const cards = [
      { label: "成功创建窗口", val: res.created || 0, cls: "ok" },
      ...(res.skipped_duplicates ? [{ label: "幂等跳过重复", val: res.skipped_duplicates, cls: "" }] : []),
      { label: "新建代理 IP", val: res.proxies_created || 0, cls: "" },
      { label: "复用已有代理", val: res.proxies_reused || 0, cls: "" },
      { label: "自动新建分组", val: res.groups_created || 0, cls: "" },
      { label: "同步密码保险箱", val: res.vault_synced || 0, cls: "" },
      ...(res.email_oauth_bound ? [{ label: "绑定 OAuth2 邮箱", val: res.email_oauth_bound, cls: "ok" }] : []),
      { label: "写入 Cookie 窗口", val: res.cookies_imported || 0, cls: "" },
      ...(res.cookies_backfilled ? [{ label: "补写缺失 Cookie", val: res.cookies_backfilled, cls: "ok" }] : []),
      ...(typeof res.hardware_collision_pairs === "number"
        ? [{
            label: res.hardware_pool_exhausted ? "硬件画像碰撞（池已用尽）" : "本批硬件画像碰撞",
            val: `${res.hardware_collision_pairs} 对`,
            cls: (res.hardware_collision_pairs > 0 || res.hardware_pool_exhausted) ? "warn" : "ok",
          }]
        : []),
      { label: "失败 / 异常行", val: res.failed_count || 0, cls: (res.failed_count || 0) > 0 ? "err" : "" },
    ];
    if ($("tiResultGrid")) {
      $("tiResultGrid").innerHTML = cards.map((c) => `
        <div class="ti-stat-card ${c.cls}">
          <div class="ti-stat-label">${esc(c.label)}</div>
          <div class="ti-stat-val">${c.val}</div>
        </div>
      `).join("");
    }
    const newPx = Array.isArray(res.created_proxy_ids) ? res.created_proxy_ids : [];
    const chkBtn = $("tiCheckNewProxiesBtn");
    if (chkBtn) {
      chkBtn.hidden = !newPx.length;
      chkBtn.disabled = false;
      chkBtn.textContent = `批量检测新导入代理 IP (${newPx.length})`;
    }
    if ($("tiProxyCheckStatus")) $("tiProxyCheckStatus").textContent = "";

    const failed = Array.isArray(res.failed) ? res.failed : [];
    const cookieFailedCnt = Number(res.cookie_failed_count || 0);
    const retryCookieBtn = $("tiRetryCookiesBtn");
    if (retryCookieBtn) {
      retryCookieBtn.hidden = cookieFailedCnt <= 0;
      retryCookieBtn.disabled = false;
      retryCookieBtn.textContent = `一键补写失败 Cookie (${cookieFailedCnt})`;
    }
    if ($("tiDownloadFailedBtn")) $("tiDownloadFailedBtn").hidden = !failed.length;
    if ($("tiFailedWrap")) $("tiFailedWrap").hidden = !failed.length;
    if ($("tiFailedRows")) {
      $("tiFailedRows").innerHTML = failed.map((f) => `
        <tr>
          <td class="muted">${esc(String(f.row_num || ""))}</td>
          <td>${esc(f.name || "")}</td>
          <td style="color:#dc2626">${esc(f.reason || "")}</td>
        </tr>
      `).join("");
    }
  }

  async function _retryFailedCookies() {
    if (tiState.busy) return;
    const btn = $("tiRetryCookiesBtn");
    tiState.busy = true;
    if (btn) { btn.disabled = true; btn.textContent = "正在补写 Cookie…"; }
    try {
      const fd = _buildFormData(true);
      fd.append("excluded_rows", JSON.stringify([...tiState.excluded]));
      const previous = tiState.result;
      const targets = (previous?.cookie_failed_rows || []).map(({ row_num, profile_id, batch_id }) =>
        ({ row_num, profile_id, batch_id }));
      if (!targets.length || targets.some((row) => !row.batch_id || !row.profile_id)) {
        throw new Error("缺少原始补写记录，请核对导入结果");
      }
      fd.append("backfill_missing_cookies", "1");
      fd.append("retry_cookie_rows", JSON.stringify(targets));
      const res = await _postTableForm("/import/table/commit", fd);
      const failed = (previous.failed || []).filter((row) => row.code !== "COOKIE_WRITE_FAILED")
        .concat(res.cookie_failed_rows || []);
      tiState.result = {
        ...previous,
        failed, failed_count: failed.length,
        cookie_failed_rows: res.cookie_failed_rows,
        cookie_failed_count: res.cookie_failed_count,
        cookies_imported: (previous.cookies_imported || 0) + (res.cookies_imported || 0),
        cookies_backfilled: (previous.cookies_backfilled || 0) + (res.cookies_backfilled || 0),
        cookie_backfilled_rows: (previous.cookie_backfilled_rows || []).concat(res.cookie_backfilled_rows || []),
      };
      _renderStep3(tiState.result);
      const bf = Number(res.cookies_backfilled || 0);
      const cf = Number(res.cookie_failed_count || 0);
      toast(
        cf > 0 ? `已补写 ${bf} 个窗口的 Cookie，仍有 ${cf} 个失败` : `已补写 ${bf} 个窗口的 Cookie`,
        cf > 0
      );
      if (typeof refresh === "function") await refresh({ silent: true });
    } catch (err) {
      toast(err.message, true);
    } finally {
      tiState.busy = false;
      if (btn && !btn.hidden) {
        btn.disabled = false;
        btn.textContent = "一键补写失败 Cookie (" + tiState.result.cookie_failed_count + ")";
      }
    }
  }

  async function _checkNewlyImportedProxies() {
    const ids = tiState.result?.created_proxy_ids || [];
    if (!ids.length) return;
    const btn = $("tiCheckNewProxiesBtn");
    const statusEl = $("tiProxyCheckStatus");
    if (btn) btn.disabled = true;
    let done = 0;
    let ok = 0;
    let fail = 0;
    const queue = [...ids];
    const worker = async () => {
      while (queue.length) {
        const id = queue.shift();
        try {
          const data = await api(`/proxies/${encodeURIComponent(id)}/check`, { method: "POST" });
          if (data?.status === "ok" || data?.status === "slow") ok += 1;
          else fail += 1;
        } catch {
          fail += 1;
        } finally {
          done += 1;
          if (statusEl) statusEl.textContent = `正在检测代理连通性与出口地区… ${done} / ${ids.length}`;
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(4, ids.length) }, () => worker()));
    if (statusEl) statusEl.textContent = `代理检测完成：可用 ${ok} 个，异常 ${fail} 个。`;
    if (btn) btn.disabled = false;
    await Promise.all([
      typeof refreshProxies === "function" ? refreshProxies() : Promise.resolve(),
      typeof refresh === "function" ? refresh({ silent: true }) : Promise.resolve(),
    ]);
  }

  function _downloadFailedCsv() {
    const failed = tiState.result?.failed || [];
    if (!failed.length) return;
    const escCsv = (val) => {
      let s = String(val ?? "");
      if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
      return `"${s.replace(/"/g, '""')}"`;
    };
    const lines = [
      ["行号", "外部编号", "窗口名称", "失败原因"].map(escCsv).join(","),
      ...failed.map((f) => [f.row_num, f.external_id || "", f.name, f.reason].map(escCsv).join(",")),
    ];
    const blob = new Blob(["\ufeff" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "moltskin-import-failed.csv";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2500);
  }

  let _tiBatchStop = false;
  let _tiBatchReportRows = [];
  function _renderTiBatchDetails(scan, errors) {
    const det = $("tiBatchLocalDetails");
    const listEl = $("tiBatchLocalDetailsList");
    const titleEl = $("tiBatchLocalDetailsTitle");
    const expBtn = $("tiBatchLocalExportBtn");
    const rows = [];
    const html = [];
    for (const e of (errors || [])) {
      rows.push(["失败", e.folder_name || "", e.profile_name || "", e.profile_id || "", e.reason || "", e.source_dir || ""]);
      html.push(`<div><span style="color:#dc2626">[失败]</span> ${esc(e.folder_name || e.profile_name)} — ${esc(e.reason)}</div>`);
    }
    for (const u of (scan?.unsupported_dirs || [])) {
      rows.push(["不支持内核", u.folder_name, "", "", u.reason, u.source_dir]);
      html.push(`<div><span style="color:#7c3aed">[不支持内核]</span> ${esc(u.folder_name)} — ${esc(u.reason)}</div>`);
    }
    for (const a of (scan?.ambiguous || [])) {
      rows.push(["歧义跳过", a.folder_name, "", "", a.reason, a.source_dir]);
      html.push(`<div><span style="color:#d97706">[歧义]</span> ${esc(a.folder_name)} — ${esc(a.reason)}</div>`);
    }
    for (const u of (scan?.unmatched_dirs || [])) {
      rows.push(["未匹配", u.folder_name, "", "", "未匹配到本次导入环境", u.source_dir]);
      html.push(`<div><span>[未匹配]</span> ${esc(u.folder_name)}</div>`);
    }
    _tiBatchReportRows = rows;
    if (expBtn) expBtn.hidden = rows.length === 0;
    if (!det || !listEl || !titleEl) return;
    if (!html.length) {
      det.hidden = true;
      return;
    }
    titleEl.textContent = `查看未匹配 / 歧义 / 失败明细（${html.length} 条）`;
    listEl.innerHTML = html.slice(0, 300).join("") + (html.length > 300 ? `<div>…仅展示前 300 条，请导出 CSV 查看全部。</div>` : "");
    det.hidden = false;
  }

  async function _runStep3LocalDirSync(rootDir, commitRes) {
    const wrap = $("tiBatchLocalWrap");
    const statusEl = $("tiBatchLocalStatus");
    const barEl = $("tiBatchLocalProgress");
    const stopBtn = $("tiBatchLocalStopBtn");
    if (!wrap) return;
    wrap.hidden = false;
    _tiBatchReportRows = [];
    if ($("tiBatchLocalDetails")) { $("tiBatchLocalDetails").hidden = true; $("tiBatchLocalDetails").open = false; }
    if ($("tiBatchLocalExportBtn")) $("tiBatchLocalExportBtn").hidden = true;
    if (barEl) barEl.style.width = "0%";
    if (statusEl) statusEl.textContent = "正在扫描本地浏览器缓存总目录并匹配刚导入的环境…";
    _tiBatchStop = false;
    const targetIds = [
      ...((commitRes.created_profiles || []).map((p) => p.id)),
      ...((commitRes.skipped_duplicate_rows || []).map((p) => p.existing_profile_id)),
    ].filter(Boolean);
    const parts = [];
    if ($("tiLocalPartStorage")?.checked) parts.push("storage");
    if ($("tiLocalPartBookmarks")?.checked) parts.push("bookmarks");
    if ($("tiLocalPartHistory")?.checked) parts.push("history");
    if (!parts.length) {
      if (statusEl) statusEl.textContent = "未勾选任何本地目录导入项，已跳过目录补录。";
      return;
    }
    if (!targetIds.length) {
      if (statusEl) statusEl.textContent = "本次无新增或匹配的已有窗口，已跳过本地目录补录。";
      return;
    }
    try {
      const scan = await api("/import-local-dir/batch-scan", {
        method: "POST",
        body: JSON.stringify({ root_dir: rootDir, profile_ids: targetIds }),
      });
      const allMatched = scan.matched || [];
      const isCovered = (m) => parts.every((p) => (m.last_imported_parts || []).includes(p));
      const skippedDone = allMatched.filter((m) => isCovered(m)).length;
      const matched = allMatched.filter((m) => !m.target_running && !isCovered(m));
      const s = scan.summary || {};
      if (!matched.length) {
        if (barEl) barEl.style.width = "100%";
        if (statusEl) statusEl.textContent = skippedDone
          ? `本地目录均已导入完成（幂等跳过 ${skippedDone} 个，未匹配 ${s.unmatched_count || 0} 个${s.unsupported_count ? `，不支持内核 ${s.unsupported_count} 个` : ""}）。`
          : `未匹配到可导入的子目录（共扫描 ${s.total_dirs || 0} 个，未匹配 ${s.unmatched_count || 0}，歧义 ${s.ambiguous_count || 0}${s.unsupported_count ? `，不支持内核 ${s.unsupported_count}` : ""}）。`;
        _renderTiBatchDetails(scan, []);
        return;
      }
      if (stopBtn) stopBtn.hidden = false;
      const runRes = await window.runBatchLocalDirImport(matched, parts, {
        force: false,
        shouldStop: () => _tiBatchStop,
        onProgress: ({ done, total, current, succeeded, failed }) => {
          const pct = total ? Math.round((done * 100) / total) : 100;
          if (barEl) barEl.style.width = `${pct}%`;
          if (statusEl) statusEl.textContent = `正在同步本地目录 ${done} / ${total}（成功 ${succeeded} · 失败 ${failed}）：${current?.profile_name || ""}`;
        },
      });
      const suffix = runRes.stopped ? "（已手动停止，重跑将自动跳过已完成项）" : "";
      if (statusEl) {
        statusEl.textContent = `本地目录同步完成：成功 ${runRes.succeeded}，失败 ${runRes.failed}${skippedDone ? `，已导入跳过 ${skippedDone}` : ""}，未匹配 ${s.unmatched_count || 0}${s.ambiguous_count ? `，歧义跳过 ${s.ambiguous_count}` : ""}${s.unsupported_count ? `，不支持内核 ${s.unsupported_count}` : ""}。${suffix}`;
      }
      _renderTiBatchDetails(scan, runRes.errors);
      toast(`本地目录一步同步完成：成功 ${runRes.succeeded}，失败 ${runRes.failed}`, runRes.failed > 0);
    } catch (err) {
      if (statusEl) statusEl.textContent = `本地目录同步失败：${err?.message || err}`;
      toast(err?.message || "本地目录同步失败", true);
    } finally {
      if (stopBtn) stopBtn.hidden = true;
    }
  }

  window.openTableImportModal = function openTableImportModal() {
    tiState.file = null;
    tiState.mapping = null;
    tiState.preview = null;
    tiState.excluded.clear();
    tiState.result = null;
    tiState.busy = false;
    _tiBatchStop = false;
    if ($("tiFileInput")) $("tiFileInput").value = "";
    if ($("tiPasteArea")) $("tiPasteArea").value = "";
    if ($("tiLocalRootDir")) $("tiLocalRootDir").value = "";
    if ($("tiClearLocalRootBtn")) $("tiClearLocalRootBtn").hidden = true;
    if ($("tiLocalPartStorage")) $("tiLocalPartStorage").checked = true;
    if ($("tiLocalPartBookmarks")) $("tiLocalPartBookmarks").checked = true;
    if ($("tiLocalPartHistory")) $("tiLocalPartHistory").checked = true;
    if ($("tiBatchLocalWrap")) $("tiBatchLocalWrap").hidden = true;
    if ($("tiReuseProxy")) $("tiReuseProxy").checked = true;
    if ($("tiSyncVault")) $("tiSyncVault").checked = true;
    if ($("tiRandFp")) $("tiRandFp").checked = true;
    _populatePlatformSelect();
    if ($("tiDefaultPlatform")) $("tiDefaultPlatform").value = "";
    _populateModuleSelect();
    if ($("tiDefaultModule")) {
      const defMod = typeof defaultNewWindowModule === "function" ? defaultNewWindowModule() : "";
      $("tiDefaultModule").value = defMod || "";
    }
    _populateGroupSelect();
    _updateDropzoneUI();
    _showError("tiStep1Error", "");
    _showError("tiStep2Error", "");
    _setStep(1);
    openModal("tableImportMask");
  };

  window.openTableExportModal = function openTableExportModal() {
    const selCount = state?.selected?.size || 0;
    const selOpt = $("teScopeSelectedOpt");
    const scopeEl = $("teScope");
    if (selOpt) {
      selOpt.textContent = `当前已选窗口（${selCount} 个）`;
      selOpt.disabled = selCount === 0;
    }
    if (scopeEl) scopeEl.value = selCount > 0 ? "selected" : "all";
    if ($("teFormat")) $("teFormat").value = "xlsx";
    if ($("teIncludeSecrets")) $("teIncludeSecrets").checked = false;
    openModal("tableExportMask");
  };

  // Wire Step 1 controls
  const dropZone = $("tiDropZone");
  const fileInput = $("tiFileInput");
  if (dropZone && fileInput) {
    dropZone.onclick = (e) => {
      if (e.target.closest("#tiClearFileBtn")) return;
      fileInput.click();
    };
    dropZone.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    };
    dropZone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropZone.classList.add("dragover");
    });
    dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragover"));
    dropZone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropZone.classList.remove("dragover");
      const f = e.dataTransfer?.files?.[0];
      if (f) {
        tiState.file = f;
        _updateDropzoneUI();
        _showError("tiStep1Error", "");
      }
    });
    fileInput.addEventListener("change", () => {
      const f = fileInput.files?.[0] || null;
      tiState.file = f;
      _updateDropzoneUI();
      _showError("tiStep1Error", "");
    });
  }

  if ($("tiClearFileBtn")) {
    $("tiClearFileBtn").onclick = (e) => {
      e.stopPropagation();
      tiState.file = null;
      if (fileInput) fileInput.value = "";
      _updateDropzoneUI();
    };
  }

  if ($("tiTplXlsxBtn")) {
    $("tiTplXlsxBtn").onclick = async () => {
      try {
        await _authedDownload("/api/v1/import/table/template?format=xlsx", "moltskin-batch-import-template.xlsx");
        toast("已下载 Excel 导入模板");
      } catch (err) { toast(err.message, true); }
    };
  }
  if ($("tiTplCsvBtn")) {
    $("tiTplCsvBtn").onclick = async () => {
      try {
        await _authedDownload("/api/v1/import/table/template?format=csv", "moltskin-batch-import-template.csv");
        toast("已下载 CSV 导入模板");
      } catch (err) { toast(err.message, true); }
    };
  }

  if ($("tiNextPreviewBtn")) $("tiNextPreviewBtn").onclick = () => _runPreview(false);
  if ($("tiBackStep1Btn")) $("tiBackStep1Btn").onclick = () => _setStep(1);
  if ($("tiCommitBtn")) $("tiCommitBtn").onclick = _runCommit;
  if ($("tiFinishBtn")) $("tiFinishBtn").onclick = () => closeModal("tableImportMask");
  if ($("tiBatchLocalStopBtn")) $("tiBatchLocalStopBtn").onclick = () => { _tiBatchStop = true; };
  if ($("tiBatchLocalExportBtn")) {
    $("tiBatchLocalExportBtn").onclick = () => {
      if (typeof window.downloadBatchImportCsv === "function" && _tiBatchReportRows.length) {
        window.downloadBatchImportCsv("moltskin-onestep-import-issues.csv", ["状态", "子目录名", "窗口名称", "环境ID", "说明", "源路径"], _tiBatchReportRows);
      }
    };
  }
  if ($("tiLocalRootDir")) {
    $("tiLocalRootDir").addEventListener("input", () => {
      if ($("tiClearLocalRootBtn")) $("tiClearLocalRootBtn").hidden = !$("tiLocalRootDir").value.trim();
    });
  }
  if ($("tiClearLocalRootBtn")) {
    $("tiClearLocalRootBtn").onclick = () => {
      if ($("tiLocalRootDir")) $("tiLocalRootDir").value = "";
      $("tiClearLocalRootBtn").hidden = true;
    };
  }
  if ($("tiPickLocalRootBtn")) {
    $("tiPickLocalRootBtn").onclick = async () => {
      const btn = $("tiPickLocalRootBtn");
      btn.disabled = true;
      try {
        const res = await api("/system/pick-directory", {
          method: "POST",
          body: JSON.stringify({ prompt: "选择本地浏览器缓存总目录（如 cache、browser_profiles 或 cwd_global/source/cache）" }),
        });
        if (res && res.path && $("tiLocalRootDir")) {
          $("tiLocalRootDir").value = res.path;
          if ($("tiClearLocalRootBtn")) $("tiClearLocalRootBtn").hidden = false;
        } else if (res && res.supported === false) {
          toast("当前系统环境不支持弹窗选择文件夹，请直接粘贴总目录路径", true);
        }
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    };
  }
  if ($("tiRetryCookiesBtn")) $("tiRetryCookiesBtn").onclick = _retryFailedCookies;
  if ($("tiCheckNewProxiesBtn")) $("tiCheckNewProxiesBtn").onclick = _checkNewlyImportedProxies;
  if ($("tiDownloadFailedBtn")) $("tiDownloadFailedBtn").onclick = _downloadFailedCsv;

  if ($("tiSelectAllRows")) {
    $("tiSelectAllRows").onchange = (e) => {
      const rows = (tiState.preview?.rows || []).filter((r) => r.status !== "error");
      if (e.target.checked) rows.forEach((r) => tiState.excluded.delete(r.row_num));
      else rows.forEach((r) => tiState.excluded.add(r.row_num));
      _renderStep2();
    };
  }
  if ($("tiPreviewRows")) {
    $("tiPreviewRows").addEventListener("change", (e) => {
      const cb = e.target.closest("[data-ti-row]");
      if (!cb) return;
      const num = Number(cb.dataset.tiRow);
      if (cb.checked) tiState.excluded.delete(num);
      else tiState.excluded.add(num);
      _renderStep2();
    });
  }

  // Wire Export Modal
  if ($("teExportGoBtn")) {
    $("teExportGoBtn").onclick = async () => {
      const btn = $("teExportGoBtn");
      const fmt = $("teFormat")?.value || "xlsx";
      const scope = $("teScope")?.value || "all";
      const includeSecrets = Boolean($("teIncludeSecrets")?.checked);
      const params = new URLSearchParams({ format: fmt, include_secrets: includeSecrets ? "true" : "false" });
      if (scope === "selected" && state?.selected?.size) {
        params.set("ids", [...state.selected].join(","));
      }
      btn.disabled = true;
      try {
        await _authedDownload(
          `/api/v1/export/table?${params.toString()}`,
          fmt === "csv" ? "moltskin-profiles.csv" : "moltskin-profiles.xlsx",
        );
        closeModal("tableExportMask");
        toast(fmt === "csv" ? "已导出 CSV 表格" : "已导出 Excel 表格");
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    };
  }
})();
