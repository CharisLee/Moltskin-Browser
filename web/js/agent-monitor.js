/* Side Agent monitor: fluid aura canvas, live WS screen streams, AI cursor & right monitor dock. */
/* ---------------- 多窗口实时画面监视器 + AI 动态炫彩边框与实时鼠标轨迹 ---------------- */
const _AI_BROWSER_TOOLS = new Set([
  "launch_profile", "batch_launch_profiles", "batch_dispatch_windows", "compare_windows_snapshots",
  "navigate_page", "snapshot_page", "screenshot_page", "wait_for_page", "autofill_login",
  "type_text_human", "click_element", "scroll_page", "press_key", "warmup_profile",
  "run_browser_steps", "run_scrape", "read_verification_code",
]);

const _AI_CURSOR_SVG = `<svg class="ai-cursor-svg" viewBox="0 0 24 24" aria-hidden="true">
  <path d="M5.5 3.21V20.8c0 .45.54.67.85.35l4.86-4.86a.5.5 0 0 1 .35-.15h6.87c.45 0 .67-.53.35-.85L6.35 2.86a.5.5 0 0 0-.85.35Z" fill="#18181b" stroke="#ffffff" stroke-width="1.8" stroke-linejoin="round"/>
</svg>`;

const agentMonitorStreams = new Map(); // pid -> { ws, connecting, retryTimer, idleTimer, objUrl, vw, vh, lastCursor }
const _monHeaderDecoder = new TextDecoder("utf-8");

function isProfileAiActing(pid) {
  if (!pid) return false;
  if (agentState.awaitingConfirmPids.has(pid)) return true;
  if (agentState.streaming && agentState.turnAiPids?.has(pid)) return true;
  if (agentState.automationActivePids?.has(pid)) return true;
  for (const pids of agentMonitorActivePidsIter()) {
    if (pids.includes(pid)) return true;
  }
  const hold = agentState.aiHoldUntil.get(pid) || 0;
  return hold > Date.now();
}

function pulseProfileAiActing(pid, holdMs = 4500) {
  if (!pid || pid === "default") return;
  const dur = Math.max(0, Number(holdMs) || 0);
  if (dur <= 0) return;
  const wasActing = isProfileAiActing(pid);
  const until = Date.now() + dur;
  const prev = agentState.aiHoldUntil.get(pid) || 0;
  if (until > prev) {
    agentState.aiHoldUntil.set(pid, until);
    clearTimeout(agentState.aiHoldTimers.get(pid));
    agentState.aiHoldTimers.set(pid, setTimeout(() => {
      if ((agentState.aiHoldUntil.get(pid) || 0) <= Date.now()) {
        agentState.aiHoldUntil.delete(pid);
        if (!isProfileAiActing(pid)) agentState.activeAiLabels.delete(pid);
      }
      syncAgentMonitorChrome();
    }, dur + 40));
  }
  if (!wasActing) syncAgentMonitorChrome();
}

function stopProfileAiActing(pid) {
  if (!pid) return;
  agentState.turnAiPids?.delete(pid);
  agentState.automationActivePids?.delete(pid);
  clearTimeout(agentState.aiHoldTimers.get(pid));
  agentState.aiHoldTimers.delete(pid);
  agentState.aiHoldUntil.delete(pid);
  agentState.activeAiLabels.delete(pid);
  syncAgentMonitorChrome();
}

function syncAutomationActivePids(activeIds) {
  const next = new Set(Array.isArray(activeIds) ? activeIds.filter(Boolean) : []);
  const prev = agentState.automationActivePids || new Set();
  let changed = next.size !== prev.size;
  if (!changed) {
    for (const id of next) {
      if (!prev.has(id)) {
        changed = true;
        break;
      }
    }
  }
  agentState.automationActivePids = next;
  if (!changed) return;
  if (agentState.open && !agentState.monitorHiddenByUser) {
    syncRunningWindowsToMonitor();
  } else {
    syncAgentMonitorChrome();
  }
}

function* agentMonitorActivePidsIter() {
  for (const pids of agentState.activeAiCalls.values()) {
    yield pids;
  }
}

function hasAnyAiActing() {
  for (const [pid] of agentState.windowFrames) {
    if (isProfileAiActing(pid)) return true;
  }
  if (agentState.streaming && agentState.turnAiPids?.size > 0) return true;
  if (agentState.automationActivePids?.size > 0) return true;
  return agentState.activeAiCalls.size > 0;
}

/* 60fps Organic Fluid Breathing Edge-Wave Shader (Ego Lite Royal Cobalt Gaussian Field) */
const _FLUID_EXP_LUT = (() => {
  const lut = new Float32Array(257);
  for (let i = 0; i <= 256; i++) {
    const z = (i / 256) * 2.8;
    lut[i] = Math.exp(-(z * z));
  }
  return lut;
})();

const _fluidAuraStates = new WeakMap(); // stageEl -> { canvas, ctx, imgData, u32, w, h, ar, dist, c1, s1, c2, s2, c3, s3, active, alpha, rafId, lastTs, phaseOffset }

function _buildFluidGeometry(st, w, h, ar) {
  const n = w * h;
  st.w = w;
  st.h = h;
  st.ar = ar;
  st.imgData = st.ctx.createImageData(w, h);
  st.u32 = new Uint32Array(st.imgData.data.buffer);
  st.dist = new Float32Array(n);
  st.c1 = new Float32Array(n);
  st.s1 = new Float32Array(n);
  st.c2 = new Float32Array(n);
  st.s2 = new Float32Array(n);
  st.c3 = new Float32Array(n);
  st.s3 = new Float32Array(n);

  const hx = 0.5 * ar;
  const hy = 0.5;
  const rc = Math.min(0.22, hx * 0.42, hy * 0.42); // Rounded inner cavity corner radius
  const ix = hx - rc;
  const iy = hy - rc;

  let idx = 0;
  for (let y = 0; y < h; y++) {
    const py = ((y + 0.5) / h) - 0.5;
    const apy = Math.abs(py);
    const qy = apy - iy;
    const qyPos = qy > 0 ? qy : 0;
    for (let x = 0; x < w; x++, idx++) {
      const px = (((x + 0.5) / w) - 0.5) * ar;
      const apx = Math.abs(px);
      const qx = apx - ix;
      const qxPos = qx > 0 ? qx : 0;
      const outside = Math.hypot(qxPos, qyPos);
      const inside = Math.min(Math.max(qx, qy), 0);
      // Signed distance inward from the outer rounded-corner frame (>= 0 near edges)
      const d = Math.max(0, rc - (outside + inside));
      st.dist[idx] = d;

      const th = Math.atan2(py, px);
      const c = Math.cos(th);
      const s = Math.sin(th);
      const c2 = c * c - s * s;
      const s2 = 2 * s * c;
      st.c1[idx] = c;
      st.s1[idx] = s;
      st.c2[idx] = c2;
      st.s2[idx] = s2;
      st.c3[idx] = c2 * c - s2 * s;
      st.s3[idx] = s2 * c + c2 * s;
    }
  }
}

window.syncAiFluidAura = function syncAiFluidAura(stageEl, active) {
  if (!stageEl) return;
  let st = _fluidAuraStates.get(stageEl);
  if (!st && !active) return;
  if (!st) {
    let canvas = stageEl.querySelector(":scope > canvas.ai-fluid-aura-canvas");
    if (!canvas) {
      canvas = document.createElement("canvas");
      canvas.className = "ai-fluid-aura-canvas";
      canvas.width = 160;
      canvas.height = 102;
      canvas.setAttribute("aria-hidden", "true");
      stageEl.appendChild(canvas);
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    st = {
      canvas,
      ctx,
      active: false,
      alpha: 0,
      rafId: 0,
      lastTs: 0,
      phaseOffset: Math.random() * 6.28,
      ar: 0,
    };
    _fluidAuraStates.set(stageEl, st);
  }
  st.active = Boolean(active);
  if (st.rafId) return;

  const renderFrame = (nowMs) => {
    st.rafId = 0;
    if (!stageEl.isConnected) {
      st.alpha = 0;
      return;
    }
    const dt = st.lastTs ? Math.min(0.08, (nowMs - st.lastTs) / 1000) : 0.016;
    st.lastTs = nowMs;
    if (st.active) {
      st.alpha = Math.min(1, st.alpha + dt * 2.6);
    } else {
      st.alpha = Math.max(0, st.alpha - dt * 2.3);
    }
    if (st.alpha <= 0.004 && !st.active) {
      st.ctx.clearRect(0, 0, st.canvas.width, st.canvas.height);
      st.lastTs = 0;
      return;
    }

    const cw = stageEl.clientWidth || 360;
    const ch = stageEl.clientHeight || 225;
    const ar = Math.max(0.7, Math.min(2.6, cw / Math.max(1, ch)));
    if (!st.dist || Math.abs(ar - st.ar) > 0.12) {
      _buildFluidGeometry(st, st.canvas.width, st.canvas.height, ar);
    }

    const t = (nowMs * 0.001) + st.phaseOffset;
    // Ego Lite measured 3.27s global inhale/exhale tide + 3 traveling organic perimeter lobes
    const globalBreath = 0.34 + 0.23 * Math.sin(t * 1.92);
    const p1 = -t * 1.24;
    const cp1 = Math.cos(p1), sp1 = Math.sin(p1);
    const p2 = t * 0.89 + 0.9;
    const cp2 = Math.cos(p2), sp2 = Math.sin(p2);
    const p3 = -t * 0.56 + 2.1;
    const cp3 = Math.cos(p3), sp3 = Math.sin(p3);

    const dist = st.dist;
    const c1 = st.c1, s1 = st.s1, c2 = st.c2, s2 = st.s2, c3 = st.c3, s3 = st.s3;
    const u32 = st.u32;
    const n = dist.length;
    const masterA = st.alpha;
    const maxReach = 0.255; // Cutoff beyond which Gaussian is 0

    for (let i = 0; i < n; i++) {
      const d = dist[i];
      if (d >= maxReach) {
        u32[i] = 0;
        continue;
      }
      // sin(k*th + p) = sin(k*th)*cos(p) + cos(k*th)*sin(p)
      const w2 = s2[i] * cp1 + c2[i] * sp1;
      const w3 = s3[i] * cp2 + c3[i] * sp2;
      const w1 = s1[i] * cp3 + c1[i] * sp3;
      const raw = globalBreath + 0.35 * w2 + 0.24 * w3 + 0.14 * w1;
      if (raw <= 0.025) {
        u32[i] = 0;
        continue;
      }
      const wEnv = raw > 1.08 ? 1.08 : raw;
      // Physical wave depth swells inward at crests (~9.8% of height) and recedes to 0 at troughs
      const sigma = 0.010 + 0.088 * wEnv;
      const ratio = d / sigma;
      if (ratio >= 2.75) {
        u32[i] = 0;
        continue;
      }
      const lutIdx = (ratio * (256 / 2.8)) | 0;
      const g = _FLUID_EXP_LUT[lutIdx];
      const intensity = g * Math.min(1, wEnv * 0.94) * masterA;
      const a = (intensity * 204) | 0; // Peak alpha ~0.80 matching measured (24,90,188) over #181818
      if (a <= 1) {
        u32[i] = 0;
        continue;
      }
      // Pure Ego Lite Royal Cobalt Blue: edge core rgb(22, 112, 248) -> inner mist rgb(16, 92, 224)
      const r = (16 + 8 * g) | 0;
      const gr = (90 + 24 * g) | 0;
      const b = (224 + 26 * g) | 0;
      // Little-endian ABGR packing for ImageData Uint32Array
      u32[i] = (a << 24) | (b << 16) | (gr << 8) | r;
    }
    st.ctx.putImageData(st.imgData, 0, 0);
    st.rafId = requestAnimationFrame(renderFrame);
  };

  st.rafId = requestAnimationFrame(renderFrame);
};

function _ensureCursorEl(layerEl) {
  if (!layerEl) return null;
  let cur = layerEl.querySelector(".ai-cursor");
  if (!cur) {
    cur = document.createElement("div");
    cur.className = "ai-cursor ai-anim";
    cur.innerHTML = `${_AI_CURSOR_SVG}<span class="ai-cursor-label" hidden></span>`;
    layerEl.appendChild(cur);
  }
  return cur;
}

function _stagePercentForCover(stageEl, x, y, vw, vh) {
  const sw = stageEl?.clientWidth || 0;
  const sh = stageEl?.clientHeight || 0;
  const fw = Math.max(1, Number(vw) || 1280);
  const fh = Math.max(1, Number(vh) || 800);
  if (!sw || !sh) {
    return {
      leftPct: Math.max(0, Math.min(100, (x / fw) * 100)),
      topPct: Math.max(0, Math.min(100, (y / fh) * 100)),
    };
  }
  const arStage = sw / sh;
  const arFrame = fw / fh;
  let pxX, pxY;
  if (arFrame >= arStage) {
    const rw = sh * arFrame;
    const offX = (sw - rw) * 0.5;
    pxX = offX + (x / fw) * rw;
    pxY = (y / fh) * sh;
  } else {
    const rh = sw / arFrame;
    pxX = (x / fw) * sw;
    pxY = (y / fh) * rh; // object-position: top center
  }
  return {
    leftPct: Math.max(1, Math.min(98, (pxX / sw) * 100)),
    topPct: Math.max(1, Math.min(98, (pxY / sh) * 100)),
  };
}

function _spawnClickRipple(layerEl, leftStyle, topStyle) {
  if (!layerEl) return;
  const ring = document.createElement("span");
  ring.className = "ai-click-ring ai-anim";
  ring.style.left = leftStyle;
  ring.style.top = topStyle;
  layerEl.appendChild(ring);
  setTimeout(() => ring.remove(), 520);
}

function _applyAiCursorToLayer(layerEl, stageEl, msg, mode = "cover", pid = "") {
  if (!layerEl || !stageEl || !msg) return;
  const cur = _ensureCursorEl(layerEl);
  if (!cur) return;
  let leftStyle, topStyle;
  if (mode === "canvas") {
    const canvas = $("liveViewCanvas");
    const cRect = canvas.getBoundingClientRect();
    const sRect = stageEl.getBoundingClientRect();
    if (!cRect.width || !cRect.height || !sRect.width || !sRect.height) return;
    const fw = Math.max(1, Number(msg.vw) || liveViewState.deviceWidth || 1280);
    const fh = Math.max(1, Number(msg.vh) || liveViewState.deviceHeight || 800);
    const px = (cRect.left - sRect.left) + (msg.x / fw) * cRect.width;
    const py = (cRect.top - sRect.top) + (msg.y / fh) * cRect.height;
    leftStyle = `${px.toFixed(1)}px`;
    topStyle = `${py.toFixed(1)}px`;
  } else {
    const { leftPct, topPct } = _stagePercentForCover(stageEl, msg.x, msg.y, msg.vw, msg.vh);
    leftStyle = `${leftPct.toFixed(2)}%`;
    topStyle = `${topPct.toFixed(2)}%`;
    const flipAt = stageEl.clientWidth && stageEl.clientWidth < 280 ? 52 : 74;
    cur.classList.toggle("near-right", leftPct > flipAt);
  }
  cur.style.left = leftStyle;
  cur.style.top = topStyle;
  cur.classList.add("visible");
  cur.classList.toggle("pressed", Boolean(msg.pressed));
  const lblEl = cur.querySelector(".ai-cursor-label");
  if (lblEl) {
    const lblText = (msg.label || (pid && agentState.activeAiLabels.get(pid)) || "").trim();
    if (lblText) {
      lblEl.textContent = lblText;
      lblEl.hidden = false;
    } else {
      lblEl.hidden = true;
    }
  }
  if (msg.pressed) {
    _spawnClickRipple(layerEl, leftStyle, topStyle);
  }
  clearTimeout(cur._fadeTimer);
  const armFade = () => {
    cur._fadeTimer = setTimeout(() => {
      if (pid && isProfileAiActing(pid)) {
        armFade();
        return;
      }
      cur.classList.remove("visible", "pressed");
    }, 4600);
  };
  armFade();
}

function _handleAiCursorPacket(pid, msg) {
  if (!pid || !msg) return;
  let st = agentMonitorStreams.get(pid);
  if (!st) {
    st = { ws: null, connecting: false, retryTimer: null, idleTimer: null, objUrl: "", prevObjUrl: "", vw: msg.vw || 1280, vh: msg.vh || 800, lastCursor: null };
    agentMonitorStreams.set(pid, st);
  }
  st.lastCursor = { ...msg, ts: Date.now() };
  // 0) Keep right-side monitor & fullscreen aura lit on live (non-replayed) CDP cursor packets
  if (!msg.replay) {
    pulseProfileAiActing(pid, 4500);
  }
  // 1) Update Grid cell cursor layer if visible
  const grid = $("agentMonitorGrid");
  if (grid && !grid.hidden) {
    const cell = grid.querySelector(`[data-mon-focus="${CSS.escape(pid)}"]`);
    if (cell) {
      const stageEl = cell.querySelector(".agent-monitor-stage");
      const layerEl = cell.querySelector(".ai-cursor-layer");
      _applyAiCursorToLayer(layerEl, stageEl, msg, "cover", pid);
    }
  }
  // 2) Update Single monitor cursor layer if visible and matching pid
  const single = $("agentMonitorSingle");
  if (single && !single.hidden && agentState.activeMonitorPid === pid) {
    _applyAiCursorToLayer($("agentSingleCursorLayer"), $("agentMonitorSingleStage"), msg, "cover", pid);
  }
  // 3) Update Full Live Viewport modal cursor layer if open for pid
  if ($("liveViewMask")?.open && liveViewState.profileId === pid) {
    _applyAiCursorToLayer($("liveStageCursorLayer"), $("liveStage"), msg, "canvas", pid);
    if (!msg.replay && typeof window._syncLiveStageAiAura === "function") window._syncLiveStageAiAura(pid, 5200);
  }
}

function _applyMonitorFrameUrl(pid, imgUrl) {
  const existing = agentState.windowFrames.get(pid);
  if (existing) {
    existing.preview_image = imgUrl;
  }
  const grid = $("agentMonitorGrid");
  if (grid && !grid.hidden) {
    const cell = grid.querySelector(`[data-mon-focus="${CSS.escape(pid)}"]`);
    if (cell) {
      const img = cell.querySelector("img.mon-live-img");
      const ph = cell.querySelector(".mon-stage-placeholder");
      if (img) {
        img.src = imgUrl;
        img.hidden = false;
      }
      if (ph) ph.hidden = true;
    }
  }
  if (!$("agentMonitorSingle").hidden && agentState.activeMonitorPid === pid) {
    const sImg = $("agentMonitorImg");
    sImg.src = imgUrl;
    sImg.hidden = false;
    const sPh = $("agentMonitorSingleEmpty");
    if (sPh) sPh.hidden = true;
  }
}

function _armMonitorStreamIdle(pid, ms = 45000) {
  const st = agentMonitorStreams.get(pid);
  if (!st) return;
  clearTimeout(st.idleTimer);
  st.idleTimer = setTimeout(() => {
    if (isProfileAiActing(pid)) {
      _armMonitorStreamIdle(pid, 30000);
      return;
    }
    teardownMonitorStream(pid);
  }, ms);
}

function teardownMonitorStream(pid) {
  const st = agentMonitorStreams.get(pid);
  if (!st) return;
  clearTimeout(st.retryTimer);
  clearTimeout(st.idleTimer);
  if (st.ws) {
    const w = st.ws;
    st.ws = null;
    w.onopen = w.onmessage = w.onerror = w.onclose = null;
    try { w.close(); } catch (_) {}
  }
  // Keep latest preview_image valid if it's pointing to st.objUrl until replaced
  agentMonitorStreams.delete(pid);
}

async function ensureMonitorLiveStream(pid) {
  if (!pid || pid === "default") return;
  let st = agentMonitorStreams.get(pid);
  if (st && (st.connecting || (st.ws && st.ws.readyState <= WebSocket.OPEN))) {
    _armMonitorStreamIdle(pid, 50000);
    return;
  }
  if (!st) {
    st = { ws: null, connecting: false, retryTimer: null, idleTimer: null, objUrl: "", prevObjUrl: "", vw: 1280, vh: 800, lastCursor: null };
    agentMonitorStreams.set(pid, st);
  }
  st.connecting = true;
  clearTimeout(st.retryTimer);
  try {
    const sess = await api(`/profiles/${encodeURIComponent(pid)}/live/session`, {
      method: "POST",
      body: JSON.stringify({ width: 0, height: 0, passive: true }),
    });
    const curSt = agentMonitorStreams.get(pid);
    if (!curSt) return;
    const ws = new WebSocket(sess.ws_url);
    ws.binaryType = "arraybuffer";
    curSt.ws = ws;
    curSt.connecting = false;
    _armMonitorStreamIdle(pid, 55000);

    ws.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        const buf = ev.data;
        if (buf.byteLength < 8) return;
        const metaLen = new DataView(buf, 0, 4).getUint32(0, false);
        if (4 + metaLen >= buf.byteLength) return;
        try {
          const hdr = JSON.parse(_monHeaderDecoder.decode(new Uint8Array(buf, 4, metaLen)));
          if (hdr.w > 0 && hdr.h > 0) {
            curSt.vw = hdr.w;
            curSt.vh = hdr.h;
          }
        } catch (_) {}
        const blob = new Blob([new Uint8Array(buf, 4 + metaLen)], { type: "image/jpeg" });
        const nextUrl = URL.createObjectURL(blob);
        const oldPrev = curSt.prevObjUrl;
        curSt.prevObjUrl = curSt.objUrl;
        curSt.objUrl = nextUrl;
        if (oldPrev) {
          try { URL.revokeObjectURL(oldPrev); } catch (_) {}
        }
        _applyMonitorFrameUrl(pid, nextUrl);
      } else if (typeof ev.data === "string") {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === "cursor") {
            _handleAiCursorPacket(pid, msg);
          } else if (msg.type === "activity") {
            const holdMs = Math.max(500, Math.min(8000, Number(msg.hold_ms) || 4500));
            pulseProfileAiActing(pid, holdMs);
            if ($("liveViewMask")?.open && liveViewState.profileId === pid && typeof window._syncLiveStageAiAura === "function") {
              window._syncLiveStageAiAura(pid, holdMs);
            }
          }
        } catch (_) {}
      }
    };
    ws.onclose = () => {
      if (curSt.ws === ws) curSt.ws = null;
      if (isProfileAiActing(pid)) {
        curSt.retryTimer = setTimeout(() => ensureMonitorLiveStream(pid), 450);
      }
    };
    ws.onerror = () => {};
  } catch (_) {
    const curSt = agentMonitorStreams.get(pid);
    if (!curSt) return;
    curSt.connecting = false;
    if (isProfileAiActing(pid)) {
      curSt.retryTimer = setTimeout(() => ensureMonitorLiveStream(pid), 550);
    }
  }
}

function markAiStepStart(callId, toolName, evProfile, evProfiles, stepTitle = "") {
  if (!_AI_BROWSER_TOOLS.has(toolName)) return;
  const list = Array.isArray(evProfiles) && evProfiles.length
    ? evProfiles
    : (evProfile?.id ? [evProfile] : []);
  const pids = list.map((p) => p?.id).filter(Boolean);
  if (!pids.length) return;

  const shortLbl = String(stepTitle || "").replace(/\s*·\s*#\d+\s+.+$/, "").trim().slice(0, 18);
  agentState.monitorHiddenByUser = false;
  agentState.activeAiCalls.set(callId, pids);
  if (agentState.streaming && agentState.turnAiPids) {
    for (const pid of pids) agentState.turnAiPids.add(pid);
  }
  if (shortLbl) {
    for (const pid of pids) agentState.activeAiLabels.set(pid, shortLbl);
  }
  // Keep clean 2-up or 4-up grid by pruning idle unpinned frames if adding new AI targets exceeds 4
  for (const prof of list) {
    if (!prof?.id) continue;
    if (!agentState.windowFrames.has(prof.id) && agentState.windowFrames.size >= 4) {
      for (const [oldPid] of agentState.windowFrames) {
        if (!pids.includes(oldPid) && !isProfileAiActing(oldPid) && !agentState.pinnedIds.includes(oldPid)) {
          teardownMonitorStream(oldPid);
          agentState.windowFrames.delete(oldPid);
          break;
        }
      }
    }
    clearTimeout(agentState.aiHoldTimers.get(prof.id));
    agentState.aiHoldUntil.delete(prof.id);
    if (!agentState.windowFrames.has(prof.id)) {
      agentState.windowFrames.set(prof.id, {
        profile: prof,
        preview_image: "",
      });
    } else {
      agentState.windowFrames.get(prof.id).profile = {
        ...agentState.windowFrames.get(prof.id).profile,
        ...prof,
      };
    }
    ensureMonitorLiveStream(prof.id);
  }
  if (agentState.windowFrames.size > 1 && !agentState.userChoseSingle) {
    agentState.monitorGrid = true;
  } else if (pids.length === 1) {
    agentState.activeMonitorPid = pids[0];
  }
  if (!agentState.activeMonitorPid) agentState.activeMonitorPid = pids[0];
  renderAgentMonitor();
}

function markAiStepDone(callId, holdMs = 1150) {
  const pids = agentState.activeAiCalls.get(callId) || [];
  agentState.activeAiCalls.delete(callId);
  for (const pid of pids) {
    agentState.aiHoldUntil.set(pid, Date.now() + holdMs);
    clearTimeout(agentState.aiHoldTimers.get(pid));
    agentState.aiHoldTimers.set(pid, setTimeout(() => {
      if ((agentState.aiHoldUntil.get(pid) || 0) <= Date.now()) {
        agentState.aiHoldUntil.delete(pid);
        if (!isProfileAiActing(pid)) agentState.activeAiLabels.delete(pid);
      }
      syncAgentMonitorChrome();
    }, holdMs + 40));
    ensureMonitorLiveStream(pid);
  }
  syncAgentMonitorChrome();
}

function clearAllAiActing(holdMs = 650) {
  const touched = new Set();
  for (const pids of agentState.activeAiCalls.values()) {
    for (const pid of pids) touched.add(pid);
  }
  if (agentState.turnAiPids) {
    for (const pid of agentState.turnAiPids) touched.add(pid);
    agentState.turnAiPids.clear();
  }
  agentState.activeAiCalls.clear();
  for (const pid of touched) {
    clearTimeout(agentState.aiHoldTimers.get(pid));
    if (holdMs > 0) {
      agentState.aiHoldUntil.set(pid, Date.now() + holdMs);
      agentState.aiHoldTimers.set(pid, setTimeout(() => {
        if ((agentState.aiHoldUntil.get(pid) || 0) <= Date.now()) {
          agentState.aiHoldUntil.delete(pid);
          if (!isProfileAiActing(pid)) agentState.activeAiLabels.delete(pid);
        }
        syncAgentMonitorChrome();
      }, holdMs + 40));
    } else {
      agentState.automationActivePids?.delete(pid);
      agentState.aiHoldTimers.delete(pid);
      agentState.aiHoldUntil.delete(pid);
      if (!isProfileAiActing(pid)) agentState.activeAiLabels.delete(pid);
    }
  }
  syncAgentMonitorChrome();
}

function upsertMonitorFrame(prof, imgDataUrl) {
  if (!prof?.id) return;
  const pid = prof.id;
  const prev = agentState.windowFrames.get(pid);
  agentState.windowFrames.set(pid, {
    profile: prof || prev?.profile,
    preview_image: imgDataUrl || prev?.preview_image || "",
  });
  if (!agentState.activeMonitorPid || !agentState.windowFrames.has(agentState.activeMonitorPid)) {
    agentState.activeMonitorPid = pid;
  } else if (!agentState.monitorGrid) {
    agentState.activeMonitorPid = pid;
  }
  if (agentState.windowFrames.size > 1 && !agentState.userChoseSingle) {
    agentState.monitorGrid = true;
  }
  if (pid !== "default") {
    ensureMonitorLiveStream(pid);
  }
  renderAgentMonitor();
}

function dockWindowInRightMonitor(profileId, opts = {}) {
  const expandDock = opts.expandDock !== false;
  const silent = Boolean(opts.silent);
  const p = state.profiles.find((x) => x.id === profileId);
  if (!p) return silent ? undefined : toast("未找到对应窗口", true);
  if (p.status !== "running") return silent ? undefined : toast("请先启动该窗口", true);

  agentState.monitorHiddenByUser = false;
  if (expandDock && !agentState.open) {
    toggleSideAgent(true, { userInitiated: true });
  }
  const prev = agentState.windowFrames.get(profileId);
  agentState.windowFrames.set(profileId, {
    profile: { ...p, seq: profileSeq(profileId) },
    preview_image: prev?.preview_image || "",
  });
  agentState.activeMonitorPid = profileId;
  if (agentState.windowFrames.size > 1 && !agentState.userChoseSingle) {
    agentState.monitorGrid = true;
  } else if (agentState.windowFrames.size <= 1) {
    agentState.monitorGrid = false;
  }
  if ($("agentMonitorTabs")) $("agentMonitorTabs").dataset.sig = "";
  if ($("agentMonitorGrid")) $("agentMonitorGrid").dataset.sig = "";
  ensureMonitorLiveStream(profileId);
  renderAgentMonitor();
  // Kick off an immediate preview frame if none cached yet
  if (!prev?.preview_image) {
    api(`/agent/preview/${encodeURIComponent(profileId)}`, { method: "POST" })
      .then((res) => {
        if (res?.preview_image && agentState.windowFrames.has(profileId)) {
          upsertMonitorFrame(res.profile || { ...p, seq: profileSeq(profileId) }, res.preview_image);
        }
      })
      .catch(() => {});
  }
}

function removeWindowFromRightMonitor(profileId) {
  if (!profileId) return;
  teardownMonitorStream(profileId);
  agentState.windowFrames.delete(profileId);
  if ($("agentMonitorTabs")) $("agentMonitorTabs").dataset.sig = "";
  if ($("agentMonitorGrid")) $("agentMonitorGrid").dataset.sig = "";
  if (!agentState.windowFrames.size) {
    agentState.activeMonitorPid = "";
    agentState.monitorGrid = false;
    $("agentLiveMonitor").hidden = true;
    return;
  }
  if (!agentState.windowFrames.has(agentState.activeMonitorPid)) {
    agentState.activeMonitorPid = agentState.windowFrames.keys().next().value || "";
  }
  if (agentState.windowFrames.size === 1) {
    agentState.monitorGrid = false;
  }
  renderAgentMonitor();
}

function syncRunningWindowsToMonitor() {
  if (!Array.isArray(state.profiles) || !state.profiles.length) return;
  if (location.hostname === "panel.test") return;
  const byId = new Map(state.profiles.map((p) => [p.id, p]));
  let changed = false;

  // 1) Remove stopped windows from right monitor (unless actively controlled by AI)
  for (const [pid, item] of [...agentState.windowFrames.entries()]) {
    if (pid === "default") continue;
    const p = byId.get(pid);
    if ((!p || p.status !== "running") && !isProfileAiActing(pid)) {
      teardownMonitorStream(pid);
      agentState.windowFrames.delete(pid);
      changed = true;
    } else if (p) {
      item.profile = { ...item.profile, ...p, seq: profileSeq(pid) };
    }
  }

  // 2) Only auto-add windows when AI/automation is actively operating them (capped at 4 frames)
  if (!agentState.monitorHiddenByUser) {
    for (const p of state.profiles) {
      if (p.status === "running" && isProfileAiActing(p.id) && !agentState.windowFrames.has(p.id)) {
        if (agentState.windowFrames.size >= 4) {
          let evicted = false;
          for (const [oldPid] of agentState.windowFrames) {
            if (!isProfileAiActing(oldPid) && !agentState.pinnedIds.includes(oldPid)) {
              teardownMonitorStream(oldPid);
              agentState.windowFrames.delete(oldPid);
              evicted = true;
              break;
            }
          }
          if (!evicted) break;
        }
        agentState.windowFrames.set(p.id, {
          profile: { ...p, seq: profileSeq(p.id) },
          preview_image: "",
        });
        ensureMonitorLiveStream(p.id);
        changed = true;
      }
    }
  }

  if (!agentState.windowFrames.size) {
    $("agentLiveMonitor").hidden = true;
    return;
  }
  if (agentState.windowFrames.size === 1) {
    agentState.monitorGrid = false;
  } else if (agentState.windowFrames.size >= 2 && !agentState.userChoseSingle) {
    agentState.monitorGrid = true;
  }
  if (!agentState.activeMonitorPid || !agentState.windowFrames.has(agentState.activeMonitorPid)) {
    const firstKey = agentState.windowFrames.keys().next().value;
    if (firstKey) agentState.activeMonitorPid = firstKey;
  }
  if (changed || (!$("agentLiveMonitor").hidden && agentState.windowFrames.size)) {
    renderAgentMonitor();
  }
}

function syncAgentMonitorChrome() {
  if ($("liveViewMask")?.open && typeof liveViewState !== "undefined" && typeof window._syncLiveStageAiAura === "function") {
    window._syncLiveStageAiAura(liveViewState.profileId, 0);
  }
  const wrap = $("agentLiveMonitor");
  if (!wrap || wrap.hidden) return;
  const anyActing = hasAnyAiActing();
  const pill = $("agentLivePill");
  if (pill) {
    pill.classList.toggle("acting", anyActing);
    pill.textContent = anyActing ? "AI 操控中" : "实时";
  }
  $("agentMonitorTabs")?.querySelectorAll("[data-mon-pid]").forEach((btn) => {
    const pid = btn.dataset.monPid;
    const acting = isProfileAiActing(pid);
    const active = !agentState.monitorGrid && pid === agentState.activeMonitorPid;
    btn.classList.toggle("active", active);
    btn.classList.toggle("ai-tab", acting);
    const dot = btn.querySelector(".agent-monitor-dot");
    if (dot) {
      dot.classList.toggle("acting", acting);
      dot.classList.toggle("ai-anim", acting);
    }
  });
  const grid = $("agentMonitorGrid");
  if (grid && !grid.hidden) {
    grid.querySelectorAll("[data-mon-focus]").forEach((cell) => {
      const pid = cell.dataset.monFocus;
      const acting = isProfileAiActing(pid);
      cell.classList.toggle("ai-acting", acting);
      cell.classList.toggle("ai-anim", acting);
      const badge = cell.querySelector(".mon-ai-badge");
      if (badge) badge.hidden = !acting;
      window.syncAiFluidAura(cell.querySelector(".agent-monitor-stage"), acting);
    });
  }
  const single = $("agentMonitorSingle");
  if (single && !single.hidden) {
    const acting = isProfileAiActing(agentState.activeMonitorPid);
    single.classList.toggle("ai-acting", acting);
    single.classList.toggle("ai-anim", acting);
    window.syncAiFluidAura($("agentMonitorSingleStage"), acting);
  }
}

function renderAgentMonitor() {
  const wrap = $("agentLiveMonitor");
  if (!agentState.windowFrames.size) {
    wrap.hidden = true;
    return;
  }
  wrap.hidden = false;
  const entries = [...agentState.windowFrames.entries()];
  const multi = entries.length > 1;
  $("agentMonitorGridBtn").hidden = !multi;
  $("agentMonitorGridBtn").innerHTML = agentState.monitorGrid
    ? `${icon("square")}单窗`
    : `${icon("grid2")}同屏 ${entries.length}`;

  const tabsBox = $("agentMonitorTabs");
  const tabsSig = entries.map(([pid, it]) => `${pid}:${it.profile?.seq || ""}:${it.profile?.name || ""}`).join("|");
  if (tabsBox.dataset.sig !== tabsSig) {
    tabsBox.dataset.sig = tabsSig;
    tabsBox.innerHTML = entries.map(([pid, item]) => {
      const p = item.profile || {};
      const name = String(p.name || pid);
      const tag = `#${p.seq || "?"} ${name.length > 10 ? name.slice(0, 10) + "…" : name}`;
      return `<div class="agent-monitor-tab" data-mon-pid="${esc(pid)}" title="${esc(name)}">
        <i class="agent-monitor-dot"></i><span>${esc(tag)}</span>
        <button type="button" class="mon-tab-close" data-mon-close="${esc(pid)}" title="关闭此窗口画面" aria-label="关闭此窗口画面"><svg class="i" aria-hidden="true"><use href="#i-x"/></svg></button>
      </div>`;
    }).join("");
    tabsBox.querySelectorAll("[data-mon-pid]").forEach((btn) => {
      btn.onclick = (e) => {
        const closeBtn = e.target.closest("[data-mon-close]");
        if (closeBtn) {
          e.stopPropagation();
          removeWindowFromRightMonitor(closeBtn.dataset.monClose);
          return;
        }
        agentState.activeMonitorPid = btn.dataset.monPid;
        agentState.monitorGrid = false;
        agentState.userChoseSingle = true;
        renderAgentMonitor();
      };
    });
  }

  const grid = $("agentMonitorGrid");
  const single = $("agentMonitorSingle");
  if (agentState.monitorGrid && multi) {
    single.hidden = true;
    grid.hidden = false;
    const gridSig = entries.map(([pid, it]) => `${pid}:${it.profile?.seq || ""}:${it.profile?.name || ""}:${it.profile?.social_platform || ""}`).join("|");
    if (grid.dataset.sig !== gridSig) {
      grid.dataset.sig = gridSig;
      grid.innerHTML = entries.map(([pid, item]) => {
        const p = item.profile || {};
        const hasImg = Boolean(item.preview_image);
        return `<div class="agent-monitor-cell" data-mon-focus="${esc(pid)}">
          <div class="agent-monitor-cell-head">
            <span class="mon-seq">#${esc(p.seq || "?")}</span>
            ${monitorPlatformIcon(p)}
            <span class="mon-title" title="${esc(p.name || pid)}">${esc(p.name || pid)}</span>
            <span class="mon-ai-badge" hidden><i class="ai-anim"></i>AI</span>
            <button type="button" class="mon-open-btn" data-mon-open="${esc(pid)}" title="放大进入大屏可交互投屏" aria-label="放大操控"><svg class="i" aria-hidden="true"><use href="#i-arrow-up-right"/></svg></button>
            <button type="button" class="mon-open-btn mon-close-btn" data-mon-close="${esc(pid)}" title="关闭此画面" aria-label="关闭此画面"><svg class="i" aria-hidden="true"><use href="#i-x"/></svg></button>
          </div>
          <div class="agent-monitor-stage">
            <img class="mon-live-img" src="${hasImg ? item.preview_image : ""}" alt="${esc(p.name || pid)}" ${hasImg ? "" : "hidden"}>
            <div class="mon-stage-placeholder" ${hasImg ? "hidden" : ""}><span>正在同步窗口画面…</span></div>
            <div class="ai-cursor-layer"></div>
          </div>
        </div>`;
      }).join("");
      grid.querySelectorAll("[data-mon-focus]").forEach((cell) => {
        cell.onclick = (e) => {
          const closeBtn = e.target.closest("[data-mon-close]");
          if (closeBtn) {
            e.stopPropagation();
            removeWindowFromRightMonitor(closeBtn.dataset.monClose);
            return;
          }
          const openBtn = e.target.closest("[data-mon-open]");
          if (openBtn) {
            e.stopPropagation();
            openLiveViewport(openBtn.dataset.monOpen);
            return;
          }
          agentState.activeMonitorPid = cell.dataset.monFocus;
          agentState.monitorGrid = false;
          agentState.userChoseSingle = true;
          renderAgentMonitor();
        };
      });
    } else {
      for (const [pid, item] of entries) {
        if (item.preview_image) {
          const cell = grid.querySelector(`[data-mon-focus="${CSS.escape(pid)}"]`);
          const img = cell?.querySelector("img.mon-live-img");
          const ph = cell?.querySelector(".mon-stage-placeholder");
          if (img && img.getAttribute("src") !== item.preview_image) img.src = item.preview_image;
          if (img) img.hidden = false;
          if (ph) ph.hidden = true;
        }
      }
    }
    // Restore active/recent cursors on all visible grid cells after DOM build or update
    for (const [pid] of entries) {
      const st = agentMonitorStreams.get(pid);
      const lc = st?.lastCursor;
      if (lc && ((Date.now() - (lc.ts || 0)) < 15000 || isProfileAiActing(pid))) {
        const cell = grid.querySelector(`[data-mon-focus="${CSS.escape(pid)}"]`);
        if (cell) {
          _applyAiCursorToLayer(
            cell.querySelector(".ai-cursor-layer"),
            cell.querySelector(".agent-monitor-stage"),
            lc,
            "cover",
            pid
          );
        }
      }
    }
  } else {
    grid.hidden = true;
    single.hidden = false;
    if (!agentState.activeMonitorPid || !agentState.windowFrames.has(agentState.activeMonitorPid)) {
      agentState.activeMonitorPid = entries[0][0];
    }
    const cur = agentState.windowFrames.get(agentState.activeMonitorPid) || entries[0][1];
    const sImg = $("agentMonitorImg");
    const sPh = $("agentMonitorSingleEmpty");
    if (cur.preview_image) {
      if (sImg.getAttribute("src") !== cur.preview_image) sImg.src = cur.preview_image;
      sImg.hidden = false;
      if (sPh) sPh.hidden = true;
    } else {
      sImg.hidden = true;
      if (sPh) sPh.hidden = false;
    }
    const stSingle = agentMonitorStreams.get(agentState.activeMonitorPid);
    const lcSingle = stSingle?.lastCursor;
    if (lcSingle && ((Date.now() - (lcSingle.ts || 0)) < 15000 || isProfileAiActing(agentState.activeMonitorPid))) {
      _applyAiCursorToLayer($("agentSingleCursorLayer"), $("agentMonitorSingleStage"), lcSingle, "cover", agentState.activeMonitorPid);
    }
  }
  syncAgentMonitorChrome();
}

$("agentMonitorGridBtn").onclick = () => {
  agentState.monitorGrid = !agentState.monitorGrid;
  agentState.userChoseSingle = !agentState.monitorGrid;
  renderAgentMonitor();
};
$("agentMonitorTakeoverBtn").onclick = () => {
  const pid = agentState.activeMonitorPid;
  if (!pid || pid === "default") return toast("请先选择一个运行中的窗口", true);
  openLiveViewport(pid);
};
$("agentMonitorRefreshBtn").onclick = async () => {
  const pid = agentState.activeMonitorPid;
  if (!pid || pid === "default") return;
  try {
    const res = await api(`/agent/preview/${encodeURIComponent(pid)}`, { method: "POST" });
    if (res?.preview_image) upsertMonitorFrame(res.profile, res.preview_image);
  } catch (err) {
    toast(err.message, true);
  }
};

