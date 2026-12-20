/* ---------------- 内嵌实时可交互浏览器视口（二进制 WebSocket 极速桥） ---------------- */
const liveViewState = {
  profileId: "",
  targetId: "",
  ws: null,
  reconnectTimer: null,
  reconnectAttempts: 0,
  hasRenderedFrame: false,
  decoding: false,
  latestBuf: null,
  deviceWidth: 1280,
  deviceHeight: 800,
  pendingMove: null,
  moveRaf: 0,
  wheelAcc: null,
  wheelRaf: 0,
  composing: false,
  tabs: [],
};

function _liveSetStatus(text, offline = false) {
  const badge = $("liveViewStatus");
  badge.classList.toggle("offline", Boolean(offline));
  badge.querySelector("span").textContent = text;
}

function _liveCoords(ev) {
  const canvas = $("liveViewCanvas");
  const rect = canvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return { x: 0, y: 0 };
  const x = Math.max(0, Math.min(liveViewState.deviceWidth, ((ev.clientX - rect.left) / rect.width) * liveViewState.deviceWidth));
  const y = Math.max(0, Math.min(liveViewState.deviceHeight, ((ev.clientY - rect.top) / rect.height) * liveViewState.deviceHeight));
  return { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10 };
}

function _liveModifiers(ev) {
  let m = 0;
  if (ev.altKey) m |= 1;
  if (ev.ctrlKey) m |= 2;
  if (ev.metaKey) m |= 4;
  if (ev.shiftKey) m |= 8;
  return m;
}

function _liveMouseButton(btn) {
  if (btn === 2) return "right";
  if (btn === 1) return "middle";
  return "left";
}

function _liveCancelPendingMove() {
  if (liveViewState.moveRaf) {
    cancelAnimationFrame(liveViewState.moveRaf);
    liveViewState.moveRaf = 0;
  }
  liveViewState.pendingMove = null;
}

function _livePostInput(events) {
  if (!liveViewState.profileId || !events.length) return;
  const ws = liveViewState.ws;
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "input", events }));
    return;
  }
  api(`/profiles/${encodeURIComponent(liveViewState.profileId)}/live/input`, {
    method: "POST",
    body: JSON.stringify({ events }),
  }).catch(() => {});
}

async function _liveControl(action, extra = {}) {
  if (!liveViewState.profileId) return;
  const ws = liveViewState.ws;
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "control", action, ...extra }));
    return;
  }
  try {
    const data = await api(`/profiles/${encodeURIComponent(liveViewState.profileId)}/live/control`, {
      method: "POST",
      body: JSON.stringify({ action, ...extra }),
    });
    _liveApplyMeta(data);
  } catch (err) {
    toast(err.message, true);
  }
}

function _isInternalWorkbenchUrl(rawUrl) {
  return /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?\/workbench\//i.test(String(rawUrl || ""));
}

function _isBlankUrl(rawUrl) {
  const s = String(rawUrl || "").trim().toLowerCase();
  return !s || s === "about:blank" || s === "chrome://newtab/" || s === "chrome://newtab";
}

function _liveSyncUrlBar(rawUrl) {
  const urlInput = $("liveUrlInput");
  const isWorkbench = _isInternalWorkbenchUrl(rawUrl);
  const isBlank = _isBlankUrl(rawUrl);
  if (rawUrl && document.activeElement !== urlInput) {
    urlInput.value = (isWorkbench || isBlank) ? "" : rawUrl;
  }
  const ico = $("liveUrlIconUse");
  if (ico && rawUrl) {
    ico.setAttribute(
      "href",
      isWorkbench ? "#i-shield" : String(rawUrl).startsWith("https://") ? "#i-lock" : "#i-globe"
    );
  }
}

function _liveApplyMeta(meta) {
  if (!meta) return;
  if (meta.target_id) liveViewState.targetId = meta.target_id;
  if (meta.viewport?.width && meta.viewport?.height) {
    liveViewState.deviceWidth = meta.viewport.width;
    liveViewState.deviceHeight = meta.viewport.height;
  }
  if (Array.isArray(meta.tabs)) {
    liveViewState.tabs = meta.tabs;
    const sig = meta.tabs.map((t) => `${t.target_id}:${t.active ? 1 : 0}:${t.title || t.url || ""}`).join("|");
    const bar = $("liveTabsBar");
    if (bar.dataset.sig !== sig) {
      bar.dataset.sig = sig;
      bar.innerHTML = meta.tabs.map((t) => {
        const isWb = _isInternalWorkbenchUrl(t.url);
        const isBlank = _isBlankUrl(t.url);
        const rawTitle = String(t.title || "").trim();
        const cleanTitle = (rawTitle && rawTitle.toLowerCase() !== "about:blank") ? rawTitle : "";
        const label = (cleanTitle || (isWb ? "Moltskin 起始页" : isBlank ? "新标签页" : t.url) || "新标签页").slice(0, 26);
        const tip = isWb ? "Moltskin 独立环境起始页" : isBlank ? "新标签页" : (t.url || cleanTitle || "");
        return `<div class="live-tab${t.active ? " active" : ""}" data-live-tab="${esc(t.target_id)}" title="${esc(tip)}">
          <svg class="i tab-ico" aria-hidden="true"><use href="${isWb ? "#i-shield" : "#i-globe"}"/></svg>
          <span>${esc(label)}</span>
          <button type="button" class="live-tab-close" data-live-close="${esc(t.target_id)}" aria-label="关闭标签页"><svg class="i" aria-hidden="true"><use href="#i-x"/></svg></button>
        </div>`;
      }).join("") + `<button type="button" class="live-tab-add" data-live-new="1" id="liveNewTabBtn" title="新建标签页" aria-label="新建标签页"><svg class="i" aria-hidden="true"><use href="#i-plus"/></svg></button>`;
    }
  }
  if (meta.url) _liveSyncUrlBar(meta.url);
}

const _liveTextDecoder = new TextDecoder("utf-8");

async function _livePumpFrames() {
  if (liveViewState.decoding) return;
  liveViewState.decoding = true;
  const canvas = $("liveViewCanvas");
  const ctx = canvas.getContext("2d", { alpha: false });
  try {
    while (liveViewState.latestBuf) {
      const buf = liveViewState.latestBuf;
      liveViewState.latestBuf = null;
      if (buf.byteLength < 8) continue;
      const metaLen = new DataView(buf, 0, 4).getUint32(0, false);
      if (4 + metaLen >= buf.byteLength) continue;
      let header;
      try {
        header = JSON.parse(_liveTextDecoder.decode(new Uint8Array(buf, 4, metaLen)));
      } catch (_) {
        continue;
      }
      if (header.w > 0 && header.h > 0) {
        liveViewState.deviceWidth = header.w;
        liveViewState.deviceHeight = header.h;
      }
      if (header.url) _liveSyncUrlBar(header.url);
      const jpegSlice = new Uint8Array(buf, 4 + metaLen);
      const blob = new Blob([jpegSlice], { type: "image/jpeg" });
      if (typeof createImageBitmap === "function") {
        const bmp = await createImageBitmap(blob);
        if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
          canvas.width = bmp.width;
          canvas.height = bmp.height;
        }
        ctx.drawImage(bmp, 0, 0);
        bmp.close();
      } else {
        await new Promise((resolve) => {
          const url = URL.createObjectURL(blob);
          const img = new Image();
          img.onload = () => {
            if (canvas.width !== img.naturalWidth || canvas.height !== img.naturalHeight) {
              canvas.width = img.naturalWidth || 1280;
              canvas.height = img.naturalHeight || 800;
            }
            ctx.drawImage(img, 0, 0);
            URL.revokeObjectURL(url);
            resolve();
          };
          img.onerror = () => { URL.revokeObjectURL(url); resolve(); };
          img.src = url;
        });
      }
      liveViewState.hasRenderedFrame = true;
      $("liveEmptyState").hidden = true;
      _liveSetStatus("实时投屏中", false);
    }
  } catch (_) {
  } finally {
    liveViewState.decoding = false;
    if (liveViewState.latestBuf) _livePumpFrames();
  }
}

function _liveTeardownSocket() {
  if (liveViewState.reconnectTimer) {
    clearTimeout(liveViewState.reconnectTimer);
    liveViewState.reconnectTimer = null;
  }
  if (liveViewState.ws) {
    const old = liveViewState.ws;
    liveViewState.ws = null;
    old.onopen = old.onmessage = old.onerror = old.onclose = null;
    try { old.close(); } catch (_) {}
  }
}

async function _liveConnectStream(profileId, isReconnect = false) {
  _liveTeardownSocket();
  if (!isReconnect) {
    liveViewState.reconnectAttempts = 0;
    liveViewState.hasRenderedFrame = false;
    _liveSetStatus("正在建立投屏…", false);
    $("liveEmptyState").hidden = false;
    $("liveLoopPage")?.classList.remove("paused");
    $("liveEmptyText").textContent = "正在同步浏览器实时画面…";
    if ($("liveEmptySub")) $("liveEmptySub").textContent = "正在建立本地低延迟投屏通道";
    $("liveRetryBtn").hidden = true;
  } else {
    _liveSetStatus("正在自动重连…", false);
    $("liveLoopPage")?.classList.remove("paused");
    if ($("liveEmptySub")) $("liveEmptySub").textContent = `正在自动重连 (${liveViewState.reconnectAttempts}/5)…`;
    $("liveRetryBtn").hidden = true;
  }

  try {
    const stageEl = $("liveStage");
    const sw = Math.round(stageEl.clientWidth || 1240);
    const sh = Math.round(stageEl.clientHeight || 780);
    const sess = await api(`/profiles/${encodeURIComponent(profileId)}/live/session`, {
      method: "POST",
      body: JSON.stringify({ width: sw, height: sh }),
    });
    if (!$("liveViewMask").open || liveViewState.profileId !== profileId) return;
    _liveApplyMeta(sess);

    const ws = new WebSocket(sess.ws_url);
    ws.binaryType = "arraybuffer";
    liveViewState.ws = ws;

    ws.onopen = () => {
      liveViewState.reconnectAttempts = 0;
      _liveSetStatus("实时投屏中", false);
    };
    ws.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        liveViewState.latestBuf = ev.data;
        _livePumpFrames();
      } else if (typeof ev.data === "string") {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === "meta") _liveApplyMeta(msg);
          else if (msg.type === "cursor") {
            _applyAiCursorToLayer($("liveStageCursorLayer"), $("liveStage"), msg, "canvas", profileId);
            if (!msg.replay && typeof window._syncLiveStageAiAura === "function") window._syncLiveStageAiAura(profileId, 5200);
          }
          else if (msg.type === "activity") {
            const holdMs = Math.max(500, Math.min(8000, Number(msg.hold_ms) || 5200));
            if (typeof window._syncLiveStageAiAura === "function") window._syncLiveStageAiAura(profileId, holdMs);
          }
          else if (msg.type === "error" && msg.message) toast(msg.message, true);
        } catch (_) {}
      }
    };
    ws.onclose = () => {
      if (liveViewState.ws !== ws) return;
      liveViewState.ws = null;
      if (!$("liveViewMask").open || liveViewState.profileId !== profileId) return;
      _liveScheduleReconnect(profileId, "画面连接已波动");
    };
    ws.onerror = () => {};
  } catch (err) {
    if (!$("liveViewMask").open || liveViewState.profileId !== profileId) return;
    _liveScheduleReconnect(profileId, err.message || "无法连接后台浏览器");
  }
}

function _liveScheduleReconnect(profileId, reason) {
  liveViewState.reconnectAttempts += 1;
  if (liveViewState.reconnectAttempts <= 5) {
    const delay = Math.min(2500, 300 * liveViewState.reconnectAttempts);
    _liveSetStatus(`重连中 (${liveViewState.reconnectAttempts}/5)…`, false);
    liveViewState.reconnectTimer = setTimeout(() => {
      if ($("liveViewMask").open && liveViewState.profileId === profileId) {
        _liveConnectStream(profileId, true);
      }
    }, delay);
  } else {
    _liveSetStatus("连接已断开", true);
    $("liveEmptyState").hidden = false;
    $("liveLoopPage")?.classList.add("paused");
    $("liveEmptyText").textContent = reason || "后台浏览器已关闭或连接断开";
    if ($("liveEmptySub")) $("liveEmptySub").textContent = "请确认该浏览器窗口仍在运行后重试";
    $("liveRetryBtn").hidden = false;
  }
}

function closeLiveViewport() {
  _liveCancelPendingMove();
  _liveTeardownSocket();
  const pid = liveViewState.profileId;
  liveViewState.profileId = "";
  liveViewState.targetId = "";
  liveViewState.latestBuf = null;
  if (pid) {
    api(`/profiles/${encodeURIComponent(pid)}/live`, { method: "DELETE" }).catch(() => {});
  }
  closeModal("liveViewMask");
}

window._syncLiveStageAiAura = function _syncLiveStageAiAura(profileId, pulseMs = 0) {
  const stg = $("liveStage");
  if (!stg || !$("liveViewMask")?.open || liveViewState.profileId !== profileId) return;
  const pill = $("liveStageAiPill");
  const titleEl = $("liveStageAiTitle");
  const txt = $("liveStageAiText");
  const takeBtn = $("liveAiTakeoverBtn");
  const stopBtn = $("liveAiStopBtn");
  if (pulseMs > 0) {
    stg._aiAuraUntil = Math.max(stg._aiAuraUntil || 0, Date.now() + pulseMs);
  }
  const acting = (stg._aiAuraUntil || 0) > Date.now() || (typeof isProfileAiActing === "function" && isProfileAiActing(profileId));
  stg.classList.toggle("ai-acting", acting);
  if (typeof window.syncAiFluidAura === "function") window.syncAiFluidAura(stg, acting);
  if (pill) {
    pill.hidden = !acting;
    if (acting) {
      const p = (state.profiles || []).find((x) => x.id === profileId);
      if (titleEl) titleEl.textContent = p ? p.name : "Moltskin Agent";
      if (txt) txt.textContent = "Agent 正在控制";
      if (takeBtn) takeBtn.textContent = "接管";
      if (stopBtn) stopBtn.textContent = "终止任务";
    }
  }
  if (pulseMs > 0) {
    clearTimeout(stg._aiAuraTimer);
    stg._aiAuraTimer = setTimeout(() => {
      window._syncLiveStageAiAura(profileId, 0);
    }, pulseMs);
  }
};

$("liveAiTakeoverBtn")?.addEventListener("click", () => {
  const stg = $("liveStage");
  if (stg) {
    clearTimeout(stg._aiAuraTimer);
    stg._aiAuraUntil = 0;
    stg.classList.remove("ai-acting");
    if (typeof window.syncAiFluidAura === "function") window.syncAiFluidAura(stg, false);
  }
  const pill = $("liveStageAiPill");
  if (pill) pill.hidden = true;
  $("liveViewCanvas")?.focus({ preventScroll: true });
  toast("已切换为手动接管操控");
});

$("liveAiStopBtn")?.addEventListener("click", () => {
  const stopBtn = $("agentStopBtn");
  if (stopBtn && !stopBtn.hidden) stopBtn.click();
  const stg = $("liveStage");
  if (stg) {
    clearTimeout(stg._aiAuraTimer);
    stg._aiAuraUntil = 0;
    stg.classList.remove("ai-acting");
    if (typeof window.syncAiFluidAura === "function") window.syncAiFluidAura(stg, false);
  }
  const pill = $("liveStageAiPill");
  if (pill) pill.hidden = true;
});

function openLiveViewport(profileId) {
  const p = state.profiles.find((x) => x.id === profileId);
  if (!p) return toast("未找到对应窗口", true);
  if (p.status !== "running") return toast("请先启动该窗口后再打开内嵌操控", true);
  liveViewState.profileId = profileId;
  liveViewState.targetId = "";
  $("liveViewName").textContent = `#${profileSeq(profileId)} ${p.name}`;
  $("liveUrlInput").value = "";
  $("liveTabsBar").dataset.sig = "";
  $("liveTabsBar").replaceChildren();
  $("liveMinHostBtn").hidden = true;
  $("liveRestoreHostBtn").hidden = false;
  openModal("liveViewMask", $("liveViewCanvas"));
  if ($("liveStage")) $("liveStage")._aiAuraUntil = 0;
  window._syncLiveStageAiAura(profileId, 0);
  _liveConnectStream(profileId, false);
  setTimeout(() => $("liveViewCanvas").focus({ preventScroll: true }), 80);
}

(() => {
  const canvas = $("liveViewCanvas");
  const ime = $("liveImeProxy");
  const focusInput = () => {
    if (document.activeElement === $("liveUrlInput")) $("liveUrlInput").blur();
    canvas.focus({ preventScroll: true });
  };

  $("liveViewCloseBtn").onclick = closeLiveViewport;
  $("liveViewMask").addEventListener("cancel", (e) => {
    e.preventDefault();
    closeLiveViewport();
  });
  $("liveRetryBtn").onclick = () => {
    if (liveViewState.profileId) _liveConnectStream(liveViewState.profileId, false);
  };
  const fitToStage = () => {
    const stageEl = $("liveStage");
    const sw = Math.round(stageEl.clientWidth || 1240);
    const sh = Math.round(stageEl.clientHeight || 780);
    if (sw >= 400 && sh >= 300) _liveControl("fit_viewport", { width: sw, height: sh });
  };
  $("liveFitBtn").onclick = fitToStage;
  if (typeof ResizeObserver === "function") {
    let resizeTimer = null;
    new ResizeObserver(() => {
      if (!$("liveViewMask").open || !liveViewState.profileId) return;
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        const stageEl = $("liveStage");
        const sw = Math.round(stageEl.clientWidth || 0);
        const sh = Math.round(stageEl.clientHeight || 0);
        if (sw >= 400 && sh >= 300 && (Math.abs(sw - liveViewState.deviceWidth) > 16 || Math.abs(sh - liveViewState.deviceHeight) > 16)) {
          fitToStage();
        }
      }, 260);
    }).observe($("liveStage"));
  }
  $("liveTabsBar").addEventListener("click", (e) => {
    const closeBtn = e.target.closest("[data-live-close]");
    if (closeBtn) {
      e.stopPropagation();
      _liveControl("close_tab", { target_id: closeBtn.dataset.liveClose });
      return;
    }
    if (e.target.closest("[data-live-new]")) {
      _liveControl("new_tab", { url: "https://www.google.com" });
      return;
    }
    const tabEl = e.target.closest("[data-live-tab]");
    if (tabEl) {
      _liveControl("switch_tab", { target_id: tabEl.dataset.liveTab });
    }
  });
  $("liveBackBtn").onclick = () => _liveControl("back");
  $("liveFwdBtn").onclick = () => _liveControl("forward");
  $("liveReloadBtn").onclick = () => _liveControl("reload");
  $("liveMinHostBtn").onclick = () => {
    _liveControl("minimize_window");
    $("liveMinHostBtn").hidden = true;
    $("liveRestoreHostBtn").hidden = false;
    toast("已收起外部桌面窗口");
  };
  $("liveRestoreHostBtn").onclick = () => {
    _liveControl("restore_window");
    $("liveRestoreHostBtn").hidden = true;
    $("liveMinHostBtn").hidden = false;
    toast("已恢复显示外部桌面窗口");
  };
  $("liveGoBtn").onclick = () => _liveControl("navigate", { url: $("liveUrlInput").value });
  $("liveUrlInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      if (e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      _liveControl("navigate", { url: $("liveUrlInput").value });
      focusInput();
    }
  });
  $("livePasteBtn").onclick = () => {
    const text = prompt("输入或粘贴要发送到当前焦点输入框的文本（支持中文、密码、验证码）：");
    if (text) {
      _livePostInput([{ kind: "insertText", text }]);
      focusInput();
    }
  };

  canvas.addEventListener("contextmenu", (e) => e.preventDefault());
  canvas.addEventListener("mousedown", (e) => {
    e.preventDefault();
    focusInput();
    _liveCancelPendingMove();
    const { x, y } = _liveCoords(e);
    const btn = _liveMouseButton(e.button);
    const mods = _liveModifiers(e);
    _livePostInput([
      { kind: "mouse", type: "mouseMoved", x, y, button: "none", buttons: 0, modifiers: mods },
      { kind: "mouse", type: "mousePressed", x, y, button: btn, buttons: e.buttons || 1, clickCount: e.detail || 1, modifiers: mods },
    ]);
  });
  canvas.addEventListener("mouseup", (e) => {
    _liveCancelPendingMove();
    const { x, y } = _liveCoords(e);
    _livePostInput([{
      kind: "mouse",
      type: "mouseReleased",
      x, y,
      button: _liveMouseButton(e.button),
      buttons: e.buttons || 0,
      clickCount: e.detail || 1,
      modifiers: _liveModifiers(e),
    }]);
  });
  canvas.addEventListener("mousemove", (e) => {
    if (!liveViewState.profileId) return;
    const { x, y } = _liveCoords(e);
    liveViewState.pendingMove = {
      kind: "mouse",
      type: "mouseMoved",
      x, y,
      button: e.buttons & 1 ? "left" : "none",
      buttons: e.buttons || 0,
      modifiers: _liveModifiers(e),
    };
    if (!liveViewState.moveRaf) {
      liveViewState.moveRaf = requestAnimationFrame(() => {
        liveViewState.moveRaf = 0;
        const mv = liveViewState.pendingMove;
        liveViewState.pendingMove = null;
        if (mv) _livePostInput([mv]);
      });
    }
  });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    const { x, y } = _liveCoords(e);
    if (!liveViewState.wheelAcc) {
      liveViewState.wheelAcc = { x, y, deltaX: 0, deltaY: 0, modifiers: _liveModifiers(e) };
    }
    liveViewState.wheelAcc.x = x;
    liveViewState.wheelAcc.y = y;
    liveViewState.wheelAcc.deltaX += e.deltaX;
    liveViewState.wheelAcc.deltaY += e.deltaY;
    if (!liveViewState.wheelRaf) {
      liveViewState.wheelRaf = requestAnimationFrame(() => {
        liveViewState.wheelRaf = 0;
        const w = liveViewState.wheelAcc;
        liveViewState.wheelAcc = null;
        if (w) _livePostInput([{ kind: "wheel", ...w }]);
      });
    }
  }, { passive: false });

  ime.addEventListener("compositionstart", () => { liveViewState.composing = true; });
  ime.addEventListener("compositionend", (e) => {
    liveViewState.composing = false;
    const text = e.data || ime.value;
    ime.value = "";
    if (text) _livePostInput([{ kind: "insertText", text }]);
  });
  ime.addEventListener("paste", (e) => {
    const text = e.clipboardData?.getData("text");
    if (text) {
      e.preventDefault();
      _livePostInput([{ kind: "insertText", text }]);
    }
  });
  const handleKeyDown = (e) => {
    if (liveViewState.composing || e.isComposing) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "v") return;
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      const vk = e.keyCode || e.which;
      const mods = _liveModifiers(e);
      _livePostInput([
        {
          kind: "key",
          type: "rawKeyDown",
          key: e.key,
          code: e.code,
          windowsVirtualKeyCode: vk,
          modifiers: mods,
        },
        {
          kind: "key",
          type: "char",
          key: e.key,
          code: e.code,
          text: e.key,
          unmodifiedText: e.key,
          windowsVirtualKeyCode: vk,
          modifiers: mods,
        },
      ]);
      return;
    }
    if (["Backspace", "Enter", "Tab", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Delete", "Home", "End"].includes(e.key)) {
      e.preventDefault();
      _livePostInput([{
        kind: "key",
        type: "rawKeyDown",
        key: e.key,
        code: e.code,
        windowsVirtualKeyCode: e.keyCode || e.which,
        modifiers: _liveModifiers(e),
      }]);
      if (e.key === "Enter") {
        _livePostInput([{ kind: "key", type: "char", text: "\r", key: "Enter", windowsVirtualKeyCode: 13 }]);
      }
    }
  };
  const handleKeyUp = (e) => {
    if (liveViewState.composing || e.isComposing) return;
    _livePostInput([{
      kind: "key",
      type: "keyUp",
      key: e.key,
      code: e.code,
      windowsVirtualKeyCode: e.keyCode || e.which,
      modifiers: _liveModifiers(e),
    }]);
  };
  const _isLiveKeyTarget = (e) => {
    if (!$("liveViewMask").open || !liveViewState.profileId) return false;
    const active = document.activeElement;
    if (active && (active === $("liveUrlInput") || ((active.tagName === "INPUT" || active.tagName === "TEXTAREA") && active !== ime))) return false;
    return true;
  };
  document.addEventListener("keydown", (e) => { if (_isLiveKeyTarget(e)) handleKeyDown(e); });
  document.addEventListener("keyup", (e) => { if (_isLiveKeyTarget(e)) handleKeyUp(e); });
  canvas.addEventListener("click", focusInput);
})();

/* ---------------- Password Vault Controller ---------------- */
(() => {
  let vaultItems = [];
  let totpTimer = null;

  function syncVaultProfileSelects() {
    const profiles = (state && state.profiles) || [];
    const filterSel = $("vaultProfileFilter");
    const formSel = $("vProfileId");
    if (filterSel) {
      const prev = filterSel.value;
      filterSel.innerHTML = '<option value="">全部窗口</option>' +
        profiles.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
      filterSel.value = prev;
    }
    if (formSel) {
      const prev = formSel.value;
      formSel.innerHTML = '<option value="">不绑定特定窗口</option>' +
        profiles.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
      formSel.value = prev;
    }
  }

  const VAULT_EXTRA_BRANDS = {
    twitter: { label: "X", icon: "x", color: "#09090b", url: "https://x.com/i/flow/login" },
    google: { label: "Google", icon: "google", color: "#4285F4", url: "https://accounts.google.com/" },
    gmail: { label: "Google", icon: "google", color: "#4285F4", url: "https://mail.google.com/" },
    github: { label: "GitHub", icon: "github", color: "#18181b", url: "https://github.com/login" },
  };
  const VAULT_DOMAIN_MAP = [
    ["walmart.", "walmart"],
    ["x.com", "x"],
    ["twitter.com", "x"],
    ["tiktok.com", "tiktok"],
    ["instagram.com", "instagram"],
    ["facebook.com", "facebook"],
    ["reddit.com", "reddit"],
    ["youtube.com", "youtube"],
    ["discord.com", "discord"],
    ["linkedin.com", "linkedin"],
    ["telegram.org", "telegram"],
    ["pinterest.com", "pinterest"],
    ["amazon.", "amazon"],
    ["shopify.com", "shopify"],
    ["shopee.", "shopee"],
    ["temu.com", "temu"],
    ["ebay.", "ebay"],
    ["etsy.com", "etsy"],
    ["chatgpt.com", "chatgpt"],
    ["openai.com", "chatgpt"],
    ["claude.ai", "claude"],
    ["gemini.google.com", "gemini"],
    ["grok.com", "grok"],
    ["perplexity.ai", "perplexity"],
    ["deepseek.com", "deepseek"],
    ["muse.ai", "muse"],
    ["meta.ai", "muse"],
    ["cue.im", "cue"],
    ["manus.im", "cue"],
    ["hark.com", "hark"],
    ["doubao.com", "doubao"],
    ["mail.google.com", "gmail"],
    ["outlook.live.com", "outlook"],
    ["outlook.office.com", "outlook"],
    ["proton.me", "protonmail"],
    ["mail.yahoo.com", "yahoo"],
    ["mail.163.com", "email"],
    ["mail.qq.com", "email"],
    ["github.com", "github"],
    ["google.com", "google"],
  ];

  const revealedVaultPws = new Map();

  function resolveVaultBrandKey(it) {
    const raw = String(it?.platform || "").trim().toLowerCase().replace(/\s+/g, "_");
    if (raw && (SOCIAL_META[raw] || VAULT_EXTRA_BRANDS[raw])) return raw === "twitter" ? "x" : raw;
    for (const [k, m] of Object.entries(SOCIAL_META)) {
      if (m.label.toLowerCase() === raw) return k;
    }
    const urlLow = String(it?.site_url || "").toLowerCase();
    for (const [frag, key] of VAULT_DOMAIN_MAP) {
      if (urlLow.includes(frag)) return key;
    }
    return "custom";
  }

  function resolveVaultBrandMeta(it) {
    const k = resolveVaultBrandKey(it);
    return SOCIAL_META[k] || VAULT_EXTRA_BRANDS[k] || SOCIAL_META.custom;
  }

  function cleanVaultTitle(it, brandMeta) {
    let t = String(it.title || "").trim();
    const pname = String(it.profile_name || "").trim();
    if (pname && t.startsWith(pname + " · ")) {
      t = t.slice((pname + " · ").length).trim();
    }
    return t || brandMeta.label || "未命名凭证";
  }

  function cleanVaultUrlDisplay(rawUrl) {
    if (!rawUrl) return "";
    try {
      const u = new URL(rawUrl);
      const path = u.pathname && u.pathname !== "/" ? u.pathname : "";
      return (u.host + path).slice(0, 38);
    } catch (_) {
      return String(rawUrl).replace(/^https?:\/\//i, "").replace(/\/$/, "").slice(0, 38);
    }
  }

  function syncVaultPlatSelect(allItems) {
    const sel = $("vaultPlatFilter");
    if (!sel) return;
    const prev = sel.value;
    const seen = new Map();
    for (const it of (allItems || [])) {
      const key = resolveVaultBrandKey(it);
      if (key === "custom" && !it.platform) continue;
      const meta = SOCIAL_META[key] || VAULT_EXTRA_BRANDS[key];
      const label = meta && key !== "custom" ? meta.label : (it.platform || "其他站点");
      const val = key !== "custom" ? key : String(it.platform).toLowerCase();
      if (!seen.has(val)) seen.set(val, label);
    }
    sel.innerHTML = '<option value="">全部平台</option>' +
      [...seen.entries()].map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
    if ([...seen.keys()].includes(prev)) sel.value = prev;
  }

  function renderVault() {
    const rowsEl = $("vaultRows");
    const emptyEl = $("vaultEmpty");
    const countEl = $("vaultCount");
    const tableWrap = rowsEl?.closest("table");
    if (!rowsEl) return;

    const platPick = ($("vaultPlatFilter")?.value || "").trim().toLowerCase();
    const filtered = platPick
      ? vaultItems.filter((it) => resolveVaultBrandKey(it) === platPick || String(it.platform || "").toLowerCase() === platPick)
      : vaultItems;

    setNavBadge("navVault", vaultItems.length);
    if (countEl) countEl.textContent = `共 ${filtered.length} 条`;
    if (!filtered.length) {
      rowsEl.replaceChildren();
      if (tableWrap) tableWrap.style.display = "none";
      if (emptyEl) emptyEl.style.display = "";
      return;
    }
    if (tableWrap) tableWrap.style.display = "";
    if (emptyEl) emptyEl.style.display = "none";

    rowsEl.innerHTML = filtered.map((it) => {
      const brand = resolveVaultBrandMeta(it);
      const displayTitle = cleanVaultTitle(it, brand);
      const subParts = [];
      const hostShort = cleanVaultUrlDisplay(it.site_url);
      if (hostShort) subParts.push(hostShort);
      if (it.notes) subParts.push(it.notes);
      const subLine = subParts.join(" · ") || (it.platform || "本地加密凭证");

      const userHtml = it.username
        ? `<button type="button" class="vault-copy-user" data-v-copy-user="${esc(it.username)}" title="点击复制账号：${esc(it.username)}"><span>${esc(it.username)}</span><svg class="i" aria-hidden="true"><use href="#i-copy"/></svg></button>`
        : `<span class="dim" style="font-size:12px">未填账号</span>`;

      let pwHtml = `<button type="button" class="cred-pending-pill" data-v-edit="${esc(it.id)}" title="点击设置密码">待设密码</button>`;
      if (it.has_password) {
        const plain = revealedVaultPws.get(it.id);
        const isShown = typeof plain === "string";
        pwHtml = `<span class="vault-pw-box">
          <span class="vault-pw-val${isShown ? " revealed" : ""}" title="${isShown ? esc(plain) : "已加密保存"}">${isShown ? esc(plain) : "••••••••"}</span>
          <button type="button" class="vault-mini-btn" data-v-peek-pw="${esc(it.id)}" title="${isShown ? "隐藏密码" : "查看明文密码"}" aria-label="${isShown ? "隐藏密码" : "查看明文密码"}"><svg class="i"><use href="#i-${isShown ? "eye-off" : "eye"}"/></svg></button>
          <button type="button" class="vault-mini-btn" data-v-copy-pw="${esc(it.id)}" title="复制密码" aria-label="复制密码"><svg class="i"><use href="#i-copy"/></svg></button>
        </span>`;
      }

      const totpHtml = it.has_totp && it.totp_code
        ? `<button type="button" class="vault-totp-btn${it.totp_remaining <= 5 ? " expiring" : ""}" data-v-copy-totp="${esc(it.totp_code)}" title="点击复制 6 位 2FA 动态码"><span>${esc(it.totp_code.slice(0, 3) + " " + it.totp_code.slice(3))}</span><span class="vault-totp-sec">${it.totp_remaining}s</span></button>`
        : "";

      const seq = it.profile_id ? profileSeq(it.profile_id) : "";
      const winTitleTip = it.profile_name ? `${seq ? `#${seq} ` : ""}${it.profile_name}` : "";
      const winHtml = it.profile_name
        ? `<button type="button" class="vault-win-pill" data-v-jump-win="${esc(it.profile_id)}" title="点击查看绑定窗口：${esc(winTitleTip)}"><span class="vault-win-dot ${it.profile_status === "running" ? "running" : ""}"></span><span>${esc(it.profile_name)}</span></button>`
        : `<span class="dim" style="font-size:12px">未绑定</span>`;

      const isRunning = it.profile_id && it.profile_status === "running";
      const quickActBtn = isRunning
        ? `<button type="button" class="btn small primary" data-v-autofill="${esc(it.id)}" title="向运行中的窗口自动填入账号密码">填入</button>`
        : (it.profile_id ? `<button type="button" class="btn small" data-v-open-win="${esc(it.profile_id)}" title="启动绑定的浏览器窗口">打开</button>` : "");

      return `<tr>
        <td>
          <div class="vault-site-cell">
            ${typeof window.bareBrandMarkHtml === "function" ? window.bareBrandMarkHtml(it.platform || it.site_url || displayTitle, "vault-brand-ico aiw-bare-mark") : `<span class="vault-brand-ico" style="background:${brand.color}">${brandIcon(brand.icon)}</span>`}
            <div class="vault-site-meta">
              <div class="vault-site-title" title="${esc(it.title)}">${esc(displayTitle)}</div>
              <div class="vault-site-sub" title="${esc(it.site_url || subLine)}">${esc(subLine)}</div>
            </div>
          </div>
        </td>
        <td>
          <div class="vault-cred-stack">
            ${userHtml}
            <div class="vault-secret-line">${pwHtml}${totpHtml}</div>
          </div>
        </td>
        <td>${winHtml}</td>
        <td style="text-align:right"><div class="action-cell" style="justify-content:flex-end;gap:4px">
          ${quickActBtn}
          <button type="button" class="icon-btn" data-v-edit="${esc(it.id)}" title="编辑凭证" aria-label="编辑凭证">${icon("edit")}</button>
          <button type="button" class="icon-btn danger" data-v-del="${esc(it.id)}" title="删除凭证" aria-label="删除凭证">${icon("trash")}</button>
        </div></td>
      </tr>`;
    }).join("");
  }

  async function loadVault() {
    syncVaultProfileSelects();
    const q = encodeURIComponent(($("vaultSearch")?.value || "").trim());
    const pid = encodeURIComponent($("vaultProfileFilter")?.value || "");
    try {
      const data = await api(`/vault?q=${q}&profile_id=${pid}`);
      vaultItems = Array.isArray(data) ? data : [];
      syncVaultPlatSelect(vaultItems);
      renderVault();
      if (totpTimer) clearInterval(totpTimer);
      if (state.page === "vault" && vaultItems.some((x) => x.has_totp)) {
        totpTimer = setInterval(() => {
          if (state.page !== "vault") {
            clearInterval(totpTimer);
            totpTimer = null;
            revealedVaultPws.clear();
            return;
          }
          let needReload = false;
          vaultItems.forEach((x) => {
            if (x.has_totp) {
              x.totp_remaining = Math.max(0, (x.totp_remaining || 0) - 1);
              if (x.totp_remaining === 0) needReload = true;
            }
          });
          if (needReload) loadVault(); else renderVault();
        }, 1000);
      }
    } catch (err) {
      toast(err.message || "加载保险箱失败", true);
    }
  }

  let vaultEditState = { id: "", hasPassword: false, revealedPassword: null, dirty: false, seq: 0 };

  function openVaultModal(item = null) {
    syncVaultProfileSelects();
    vaultEditState = {
      id: item ? String(item.id || "") : "",
      hasPassword: Boolean(item && item.has_password),
      revealedPassword: null,
      dirty: false,
      seq: vaultEditState.seq + 1,
    };
    $("vaultModalTitle").textContent = item ? "编辑凭证" : "新增凭证";
    $("vId").value = item ? item.id : "";
    $("vTitle").value = item ? item.title : "";
    $("vPlatform").value = item ? item.platform : "";
    $("vSiteUrl").value = item ? item.site_url : "";
    $("vUsername").value = item ? item.username : "";
    $("vPassword").type = "password";
    $("vPassword").value = "";
    $("vPassword").placeholder = item && item.has_password ? "已加密保存，留空保持原密码不变" : "输入密码或点击右侧生成";
    const toggleBtn = $("vTogglePwBtn");
    if (toggleBtn) toggleBtn.disabled = false;
    const eyeUse = toggleBtn?.querySelector("use");
    if (eyeUse) eyeUse.setAttribute("href", "#i-eye");
    $("vTotp").value = "";
    $("vTotp").placeholder = item && item.has_totp ? "已配置 2FA，留空保持不变" : "Base32 密钥（可选）";
    $("vProfileId").value = item ? item.profile_id : "";
    $("vNotes").value = item ? item.notes : "";
    openModal("vaultModal");
  }

  window.loadVault = loadVault;
  if (state.page === "vault") loadVault();

  // E-commerce Anti-Association Proxy Conflict Live Warning + Safe Cache Cleanup
  function updateProxyConflictBanner() {
    const banner = $("fProxyConflictWarn");
    if (!banner) return;
    const proxyId = $("fProxy")?.value || "";
    const rawPlats = String($("fSocialPlatform")?.value || "").split(",").map((s) => s.trim().toLowerCase()).filter((s) => s && s !== "custom");
    if (!proxyId || !rawPlats.length) {
      banner.hidden = true;
      return;
    }
    const editingId = (typeof profileForm !== "undefined" && profileForm?.editingId) || "";
    const selectedProxy = (state.proxies || []).find((x) => x.id === proxyId);
    const targetIp = (selectedProxy?.exit_ip || "").trim();
    const hits = [];
    for (const prof of (state.profiles || [])) {
      if (editingId && prof.id === editingId) continue;
      if (!prof.proxy_id) continue;
      const otherProxy = (state.proxies || []).find((x) => x.id === prof.proxy_id);
      const sameNet = prof.proxy_id === proxyId || (targetIp && (otherProxy?.exit_ip || "").trim() === targetIp);
      if (!sameNet) continue;
      const otherPlats = String(prof.social_platform || "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean);
      const overlap = rawPlats.filter((pl) => otherPlats.includes(pl));
      if (overlap.length) {
        hits.push(`${prof.name}（${overlap.map((pl) => SOCIAL_PLATFORMS[pl]?.label || pl).join("/")}）`);
      }
    }
    if (!hits.length) {
      banner.hidden = true;
      return;
    }
    banner.textContent = `同平台 IP 关联风险：该代理与 ${hits.slice(0, 3).join("、")} 共用同一出口 IP，跨境电商店铺同 IP 登录容易触发关联风控。`;
    banner.hidden = false;
  }
  $("fProxy")?.addEventListener("change", updateProxyConflictBanner);
  $("fSocialPlatformsGrid")?.addEventListener("click", () => setTimeout(updateProxyConflictBanner, 40));

  $("clearCacheBtn")?.addEventListener("click", async () => {
    const btn = $("clearCacheBtn");
    btn.disabled = true;
    try {
      const res = await api("/profiles/clear-cache", { method: "POST", body: "{}" });
      toast(`已清理 ${res.cleaned_profiles || 0} 个已关闭窗口缓存，释放 ${res.freed_mb ?? 0} MB（登录态已完整保留）`);
    } catch (err) {
      toast(err.message || "清理缓存失败", true);
    } finally {
      btn.disabled = false;
    }
  });

  $("vaultAddBtn")?.addEventListener("click", () => openVaultModal(null));
  $("vaultEmptyAddBtn")?.addEventListener("click", () => openVaultModal(null));
  $("vaultRefreshBtn")?.addEventListener("click", () => loadVault());
  $("vaultSearch")?.addEventListener("input", () => loadVault());
  $("vaultPlatFilter")?.addEventListener("change", () => renderVault());
  $("vaultProfileFilter")?.addEventListener("change", () => loadVault());
  $("vaultModalClose")?.addEventListener("click", () => closeModal("vaultModal"));
  $("vaultCancelBtn")?.addEventListener("click", () => closeModal("vaultModal"));

  $("vPlatform")?.addEventListener("change", () => {
    const val = $("vPlatform").value.trim().toLowerCase().replace(/\s+/g, "_");
    const hit = SOCIAL_META[val] || VAULT_EXTRA_BRANDS[val]
      || Object.values(SOCIAL_META).find((m) => m.label.toLowerCase() === val);
    if (hit && hit.url && $("vSiteUrl") && !$("vSiteUrl").value.trim()) {
      $("vSiteUrl").value = hit.url;
    }
  });

  $("vaultModal")?.addEventListener("close", () => {
    vaultEditState.seq += 1;
    vaultEditState.revealedPassword = null;
    vaultEditState.dirty = false;
    const inp = $("vPassword");
    if (inp) {
      inp.value = "";
      inp.type = "password";
    }
    const btn = $("vTogglePwBtn");
    if (btn) btn.disabled = false;
    const useEl = btn?.querySelector("use");
    if (useEl) useEl.setAttribute("href", "#i-eye");
  });

  $("vPassword")?.addEventListener("input", () => {
    vaultEditState.dirty = true;
  });

  $("vTogglePwBtn")?.addEventListener("click", async () => {
    const btn = $("vTogglePwBtn");
    const inp = $("vPassword");
    if (!btn || !inp) return;
    const useEl = btn.querySelector("use");
    const show = inp.type === "password";
    if (!show) {
      if (!vaultEditState.dirty && vaultEditState.revealedPassword !== null) {
        inp.value = "";
      }
      inp.type = "password";
      if (useEl) useEl.setAttribute("href", "#i-eye");
      return;
    }
    const id = ($("vId")?.value || "").trim();
    if (id && vaultEditState.id === id && vaultEditState.hasPassword && !vaultEditState.dirty && !inp.value) {
      if (vaultEditState.revealedPassword === null) {
        const seq = ++vaultEditState.seq;
        btn.disabled = true;
        try {
          const res = await api(`/vault/${encodeURIComponent(id)}/reveal`, { method: "POST" });
          if (
            seq !== vaultEditState.seq
            || ($("vId")?.value || "").trim() !== id
            || !$("vaultModal")?.open
            || vaultEditState.dirty
          ) {
            return;
          }
          vaultEditState.revealedPassword = String(res?.password ?? "");
        } catch (err) {
          if (seq === vaultEditState.seq) toast(err.message || "读取密码失败", true);
          return;
        } finally {
          if (seq === vaultEditState.seq) btn.disabled = false;
        }
      }
      inp.value = vaultEditState.revealedPassword;
    }
    inp.type = "text";
    if (useEl) useEl.setAttribute("href", "#i-eye-off");
  });

  $("vGenPwBtn")?.addEventListener("click", async () => {
    const seq = vaultEditState.seq;
    try {
      const res = await api("/vault/generate-password");
      if (seq !== vaultEditState.seq || !$("vaultModal")?.open) return;
      if (res?.password) {
        $("vPassword").type = "text";
        $("vPassword").value = res.password;
        vaultEditState.dirty = true;
        const useEl = $("vTogglePwBtn")?.querySelector("use");
        if (useEl) useEl.setAttribute("href", "#i-eye-off");
        toast("已生成强密码");
      }
    } catch (err) {
      if (seq === vaultEditState.seq) toast(err.message, true);
    }
  });

  async function importFromProfiles() {
    try {
      const res = await api("/vault/import-from-profiles", { method: "POST" });
      toast(`已同步 ${res.imported || 0} 条凭证（跳过 ${res.skipped || 0} 条重复）`);
      loadVault();
    } catch (err) { toast(err.message, true); }
  }
  $("vaultImportProfilesBtn")?.addEventListener("click", importFromProfiles);
  $("vaultEmptyImportBtn")?.addEventListener("click", importFromProfiles);

  $("vaultImportCsvBtn")?.addEventListener("click", () => {
    const inp = $("vaultCsvFileInput");
    if (inp) { inp.value = ""; inp.click(); }
  });
  $("vaultCsvFileInput")?.addEventListener("change", async (e) => {
    const file = e.target?.files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const boundPid = $("vaultProfileFilter")?.value || "";
    try {
      if (!boundPid) {
        const previewFd = new FormData();
        previewFd.append("file", file);
        previewFd.append("dry_run", "1");
        const prev = await api("/vault/import-csv", { method: "POST", body: previewFd });
        if (prev?.has_external_id_column) {
          const extra = [];
          if (prev.unmatched) extra.push(`未匹配 ${prev.unmatched} 条`);
          if (prev.ambiguous) extra.push(`歧义跳过 ${prev.ambiguous} 条`);
          const ok = await askConfirm({
            title: "按外部编号批量导入密码 CSV",
            text: `检测到外部编号列：将匹配 <b>${prev.matched_profile_count || 0}</b> 个环境，预计新增 <b>${prev.created || 0}</b> 条、更新 <b>${prev.updated || 0}</b> 条、跳过 ${prev.skipped || 0} 条${extra.length ? `（${extra.join("，")}）` : ""}。明文 CSV 仅在本机加密写入保险箱。`,
            okText: "确认导入",
          });
          if (!ok) return;
          if (prev.match_revision) fd.append("match_revision", prev.match_revision);
        }
      }
      if (($("vaultProfileFilter")?.value || "") !== boundPid) {
        toast("窗口筛选已变化，请重新选择 CSV 文件", true);
        return;
      }
      if (boundPid) fd.append("profile_id", boundPid);
      const res = await api("/vault/import-csv", { method: "POST", body: fd });
      let msg = `已导入 ${res.created || 0} 条密码（更新 ${res.updated || 0} 条，跳过 ${res.skipped || 0} 条`;
      if (res.matched_profile_count) msg += `，匹配 ${res.matched_profile_count} 个环境`;
      if (res.unmatched) msg += `，未匹配 ${res.unmatched} 条`;
      if (res.ambiguous) msg += `，歧义 ${res.ambiguous} 条`;
      msg += "）";
      toast(msg);
      loadVault();
    } catch (err) { toast(err.message, true); }
  });

  $("vaultForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("vId").value.trim();
    const payload = {
      title: $("vTitle").value.trim(),
      platform: $("vPlatform").value.trim(),
      site_url: $("vSiteUrl").value.trim(),
      username: $("vUsername").value.trim(),
      profile_id: $("vProfileId").value,
      notes: $("vNotes").value.trim(),
    };
    const pw = $("vPassword").value;
    if (pw && (!id || vaultEditState.dirty)) payload.password = pw;
    const totp = $("vTotp").value.trim();
    if (totp) payload.totp_secret = totp;
    try {
      if (id) {
        await api(`/vault/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
        toast("凭证已更新");
      } else {
        await api("/vault", { method: "POST", body: JSON.stringify(payload) });
        toast("凭证已加密保存");
      }
      closeModal("vaultModal");
      loadVault();
    } catch (err) { toast(err.message, true); }
  });

  $("vaultRows")?.addEventListener("click", async (e) => {
    const uBtn = e.target.closest("[data-v-copy-user]");
    if (uBtn) {
      await navigator.clipboard.writeText(uBtn.dataset.vCopyUser);
      toast("已复制账号");
      return;
    }
    const tBtn = e.target.closest("[data-v-copy-totp]");
    if (tBtn) {
      await navigator.clipboard.writeText(tBtn.dataset.vCopyTotp);
      toast("已复制 6 位验证码");
      return;
    }
    const peekBtn = e.target.closest("[data-v-peek-pw]");
    if (peekBtn) {
      const id = peekBtn.dataset.vPeekPw;
      if (revealedVaultPws.has(id)) {
        revealedVaultPws.delete(id);
        renderVault();
        return;
      }
      try {
        const res = await api(`/vault/${id}/reveal`, { method: "POST" });
        revealedVaultPws.set(id, res.password || "");
        renderVault();
        setTimeout(() => {
          if (revealedVaultPws.has(id)) {
            revealedVaultPws.delete(id);
            if (state.page === "vault") renderVault();
          }
        }, 15000);
      } catch (err) { toast(err.message, true); }
      return;
    }
    const pwBtn = e.target.closest("[data-v-copy-pw]");
    if (pwBtn) {
      try {
        const id = pwBtn.dataset.vCopyPw;
        const cached = revealedVaultPws.get(id);
        const pw = typeof cached === "string"
          ? cached
          : ((await api(`/vault/${id}/reveal`, { method: "POST" })).password || "");
        await navigator.clipboard.writeText(pw);
        toast("密码已复制到剪贴板");
      } catch (err) { toast(err.message, true); }
      return;
    }
    const openWinBtn = e.target.closest("[data-v-open-win]");
    if (openWinBtn) {
      await startProfile(openWinBtn.dataset.vOpenWin);
      loadVault();
      return;
    }
    const jumpWinBtn = e.target.closest("[data-v-jump-win]");
    if (jumpWinBtn && jumpWinBtn.dataset.vJumpWin) {
      openProfileModal(jumpWinBtn.dataset.vJumpWin, { section: "profileSocial" });
      return;
    }
    const fillBtn = e.target.closest("[data-v-autofill]");
    if (fillBtn) {
      try {
        const res = await api(`/vault/${fillBtn.dataset.vAutofill}/autofill`, { method: "POST", body: "{}" });
        const filled = (res.filled_fields || []).join(", ");
        toast(filled ? `已填入：${filled}` : "当前页面未检测到登录输入框");
      } catch (err) { toast(err.message, true); }
      return;
    }
    const editBtn = e.target.closest("[data-v-edit]");
    if (editBtn) {
      const item = vaultItems.find((x) => x.id === editBtn.dataset.vEdit);
      if (item) openVaultModal(item);
      return;
    }
    const delBtn = e.target.closest("[data-v-del]");
    if (delBtn) {
      try {
        await api(`/vault/${delBtn.dataset.vDel}`, { method: "DELETE" });
        toast("已删除凭证");
        loadVault();
      } catch (err) { toast(err.message, true); }
    }
  });
})();

