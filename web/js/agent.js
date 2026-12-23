/* Side Agent stream & boot: SSE consumer, prompt dispatch, drop zone & startup initialization. */
async function consumeAgentSSE(path, payload, botContainer) {
  if (agentState.turnAiPids) agentState.turnAiPids.clear();
  setAgentStreaming(true);
  const ctrl = new AbortController();
  agentState.abortCtrl = ctrl;
  let aborted = false;

  let reasoningEl = null;
  let textEl = null;
  let rawTextBuf = "";
  let hasVisibleOutput = false;
  const stepEls = new Map();

  const resetTextSegment = () => {
    textEl = null;
    rawTextBuf = "";
  };

  const ensureTextEl = () => {
    if (!textEl) {
      textEl = document.createElement("div");
      textEl.className = "agent-bot-text";
      botContainer.appendChild(textEl);
    }
    return textEl;
  };

  try {
    const res = await fetch("/api/v1" + path, {
      method: "POST",
      headers: {
        "Authorization": "Bearer " + TOKEN,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
      signal: ctrl.signal,
    });
    if (!res.ok) {
      let msg = `请求失败 (${res.status})`;
      try { const j = await res.json(); msg = j?.error?.message || msg; } catch (_) {}
      throw new Error(msg);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";

    const processFrame = (rawFrame) => {
      const frame = String(rawFrame || "").trim();
      if (!frame.startsWith("data:")) return;
      let ev;
      try { ev = JSON.parse(frame.slice(5).trim()); } catch (_) { return; }

      if (ev.type === "session") {
        agentState.sessionId = ev.session_id || agentState.sessionId;
        if (ev.title) {
          agentState.title = ev.title;
          syncAgentModeUI();
        }
      } else if (ev.type === "reasoning") {
        hasVisibleOutput = true;
        if (!reasoningEl) {
          reasoningEl = document.createElement("details");
          reasoningEl.className = "agent-reasoning";
          reasoningEl.open = true;
          reasoningEl.innerHTML = `<summary>思考过程</summary><pre></pre>`;
          botContainer.appendChild(reasoningEl);
        }
        reasoningEl.querySelector("pre").textContent += ev.delta || "";
        resetTextSegment();
      } else if (ev.type === "text") {
        hasVisibleOutput = true;
        if (reasoningEl) reasoningEl.open = false;
        rawTextBuf += ev.delta || "";
        ensureTextEl().innerHTML = renderAgentMarkdown(rawTextBuf);
      } else if (ev.type === "step_start") {
        hasVisibleOutput = true;
        resetTextSegment();
        markAiStepStart(ev.call_id, ev.tool, ev.profile, ev.profiles, ev.title || "");
        const step = document.createElement("div");
        step.className = "agent-step";
        step.innerHTML = `
          <span class="agent-step-ico"><svg class="agent-spin-svg" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-opacity="0.18" stroke-width="1.8"/><path d="M8 2a6 6 0 0 1 6 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg></span>
          <div class="agent-step-body">
            <strong>${esc(ev.title || ev.tool)}</strong>
            ${ev.detail ? `<small>${esc(ev.detail)}</small>` : `<small>执行中…</small>`}
          </div>`;
        botContainer.appendChild(step);
        stepEls.set(ev.call_id, step);
      } else if (ev.type === "step_done") {
        hasVisibleOutput = true;
        markAiStepDone(ev.call_id);
        const step = stepEls.get(ev.call_id);
        if (step) {
          step.className = "agent-step " + (ev.ok ? "ok" : "err");
          step.querySelector(".agent-step-ico").innerHTML = agentStepIcon(ev.ok ? "ok" : "err");
          const sub = step.querySelector("small");
          if (sub) sub.textContent = agentStepSummary(ev);
        }
        if (ev.tool === "stop_profile" && ev.profile?.id) {
          if (typeof stopProfileAiActing === "function") stopProfileAiActing(ev.profile.id);
          teardownMonitorStream(ev.profile.id);
        }
        if (Array.isArray(ev.window_frames) && ev.window_frames.length) {
          for (const wf of ev.window_frames) {
            if (wf.preview_image) upsertMonitorFrame(wf.profile, wf.preview_image);
          }
          if (ev.window_frames.length > 1) {
            agentState.userChoseSingle = false;
            agentState.monitorGrid = true;
            renderAgentMonitor();
          }
        } else if (ev.preview_image) {
          upsertMonitorFrame(ev.profile, ev.preview_image);
        }
        if (ev.cursors && typeof ev.cursors === "object") {
          for (const [cpid, cmsg] of Object.entries(ev.cursors)) {
            if (cmsg) _handleAiCursorPacket(cpid, { ...cmsg, replay: true });
          }
        }
        if (ev.card) {
          botContainer.appendChild(renderStructuredCard(ev.card));
        }
        if ((ev.tool === "schedule_calendar_post" || ev.tool === "manage_calendar_post") && ev.ok) {
          if (typeof window.loadSocialCalendar === "function") {
            window.loadSocialCalendar();
          }
          if (ev.tool === "schedule_calendar_post") {
            const calJump = document.createElement("button");
            calJump.type = "button";
            calJump.className = "btn small";
            calJump.style.marginTop = "6px";
            calJump.textContent = "前往定时发帖日历查看";
            calJump.onclick = () => {
              if (!document.getElementById("page-social-calendar")) {
                toast("请先在「扩展中心 → 工作台插件」启用社媒运营工作台", true);
                return;
              }
              if (typeof window.setWorkspaceMode === "function") window.setWorkspaceMode("social", false);
              go("social-calendar");
            };
            botContainer.appendChild(calJump);
          }
        }
        if (ev.tool === "check_proxy_purity" && ev.ok && typeof refreshProxies === "function") {
          refreshProxies().catch(() => {});
        }
        if (ev.tool === "ai_window_manage" && ev.ok) {
          if (typeof window.loadAiWebHub === "function") window.loadAiWebHub();
          refresh({ silent: true }).catch(() => {});
        }
        if (ev.tool === "create_recurring_schedule" && ev.ok && typeof refreshSchedules === "function") {
          refreshSchedules().catch(() => {});
        }
        if (["create_profile", "launch_profile", "batch_launch_profiles", "batch_dispatch_windows", "stop_profile", "assign_profile_proxy", "warmup_profile"].includes(ev.tool)) {
          refresh({ silent: true }).catch(() => {});
        }
      } else if (ev.type === "confirm_required") {
        hasVisibleOutput = true;
        resetTextSegment();
        const gateProfs = Array.isArray(ev.profiles) && ev.profiles.length ? ev.profiles : (ev.profile ? [ev.profile] : []);
        agentState.awaitingConfirmPids = new Set(gateProfs.map((p) => p?.id).filter(Boolean));
        if (Array.isArray(ev.window_frames) && ev.window_frames.length) {
          for (const wf of ev.window_frames) {
            if (wf.preview_image) upsertMonitorFrame(wf.profile, wf.preview_image);
          }
        } else {
          for (const gp of gateProfs) {
            if (gp?.id && gp.status === "running" && !agentState.windowFrames.has(gp.id)) {
              upsertMonitorFrame(gp, "");
            }
          }
        }
        if (ev.cursors && typeof ev.cursors === "object") {
          for (const [cpid, cmsg] of Object.entries(ev.cursors)) {
            if (cmsg) _handleAiCursorPacket(cpid, { ...cmsg, replay: true });
          }
        }
        syncAgentMonitorChrome();
        botContainer.appendChild(buildInteractiveConfirmCard(ev, botContainer));
      } else if (ev.type === "confirm_resolved") {
        agentState.awaitingConfirmPids.clear();
        syncAgentMonitorChrome();
      } else if (ev.type === "notice") {
        hasVisibleOutput = true;
        resetTextSegment();
        botContainer.appendChild(renderAgentNoticeEl(ev));
      } else if (ev.type === "error") {
        hasVisibleOutput = true;
        const errBox = document.createElement("div");
        errBox.className = "agent-bot-err";
        errBox.textContent = ev.message || "发生错误";
        if (ev.code === "NO_API_KEY") {
          const cfgBtn = document.createElement("button");
          cfgBtn.type = "button";
          cfgBtn.className = "btn small";
          cfgBtn.style.marginLeft = "8px";
          cfgBtn.textContent = "前往设置配置";
          cfgBtn.onclick = () => {
            go("settings");
            window.openSettingsSection?.("ai");
            setTimeout(() => $("sDeepseekKey")?.focus(), 80);
          };
          errBox.appendChild(cfgBtn);
        }
        botContainer.appendChild(errBox);
      }
      scrollAgentBottom();
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let sepIdx;
      while ((sepIdx = buf.indexOf("\n\n")) !== -1) {
        const frame = buf.slice(0, sepIdx);
        buf = buf.slice(sepIdx + 2);
        processFrame(frame);
      }
    }
    const tail = (buf + decoder.decode()).replace(/\r\n/g, "\n").trim();
    if (tail) {
      for (const part of tail.split("\n\n")) {
        processFrame(part);
      }
    }
    if (!aborted && !hasVisibleOutput) {
      const errBox = document.createElement("div");
      errBox.className = "agent-bot-err";
      errBox.textContent = "模型未返回任何内容，请检查接口地址（Base URL）、API Key 或所选模型兼容性。";
      botContainer.appendChild(errBox);
    }
  } catch (err) {
    if (err.name === "AbortError") {
      aborted = true;
    } else {
      const errBox = document.createElement("div");
      errBox.className = "agent-bot-err";
      errBox.textContent = err.message;
      botContainer.appendChild(errBox);
    }
  } finally {
    for (const [, step] of stepEls) {
      if (!step.classList.contains("ok") && !step.classList.contains("err")) {
        step.className = "agent-step err";
        const ico = step.querySelector(".agent-step-ico");
        if (ico) ico.innerHTML = agentStepIcon("err");
        const sub = step.querySelector("small");
        if (sub && (!sub.textContent || sub.textContent === "执行中…")) sub.textContent = "已中断";
      }
    }
    setAgentStreaming(false);
    clearAllAiActing(aborted ? 0 : 650);
    scrollAgentBottom();
  }
}

function syncAgentComposerInputState() {
  const inp = $("agentInput");
  const box = $("agentComposerBox");
  if (!inp || !box) return;
  const hasPayload = Boolean(
    inp.value.trim() || agentState.attachedMedia.length || agentState.attachedEndpoints.length
  );
  box.classList.toggle("has-text", hasPayload);
  if (!CSS.supports("field-sizing", "content")) {
    inp.style.height = "auto";
    inp.style.height = Math.min(152, Math.max(46, inp.scrollHeight)) + "px";
  }
}

async function sendAgentPrompt(customText) {
  if (voiceState.recording) stopVoiceDictation();
  if (agentState.streaming) return;
  let text = (typeof customText === "string" ? customText : $("agentInput").value).trim();
  const sentEndpoints = [...agentState.attachedEndpoints];
  const sentMedia = [...agentState.attachedMedia];
  if (!text && sentMedia.length) {
    const hasImg = sentMedia.some((m) => m.kind === "image");
    text = hasImg
      ? "请查看并分析附带的图片内容"
      : `请帮我把附带的 ${sentMedia.length} 个素材排入定时发帖日历`;
  } else if (!text && sentEndpoints.length) {
    text = `请帮我调用已拖入的采集接口（${sentEndpoints.map((e) => e.title || e.endpoint).join("、")}）并整理结果`;
  }
  if (!text) return;
  if (typeof customText !== "string") {
    $("agentInput").value = "";
    syncAgentComposerInputState();
  }
  if (sentEndpoints.length || sentMedia.length) {
    agentState.attachedEndpoints = [];
    agentState.attachedMedia = [];
    renderPinnedWindowChips();
  }
  agentState.awaitingConfirmPids.clear();
  $("agentWelcome").hidden = true;

  const timeline = $("agentTimeline");
  const uBubble = document.createElement("div");
  uBubble.className = "agent-msg-user";
  const mediaParts = renderAgentUserMediaHtml(sentMedia);
  if (agentState.pinnedIds.length || sentEndpoints.length || mediaParts.videoPinsHtml || mediaParts.thumbsHtml) {
    const winPinsHtml = agentState.pinnedIds.map((pid) => {
      const p = state.profiles.find((x) => x.id === pid);
      return `<span class="agent-user-pin">@ ${esc(p ? `#${profileSeq(pid)} ${p.name}` : pid)}</span>`;
    }).join("");
    const epPinsHtml = sentEndpoints.map((ep) =>
      `<span class="agent-user-pin is-endpoint">⚡ ${esc(ep.title || ep.endpoint)}</span>`
    ).join("");
    const allPins = `${winPinsHtml}${epPinsHtml}${mediaParts.videoPinsHtml}`;
    uBubble.innerHTML = `${allPins ? `<div class="agent-user-pins">${allPins}</div>` : ""}${mediaParts.thumbsHtml}<div class="agent-msg-user-text">${esc(text)}</div>`;
  } else {
    const txtDiv = document.createElement("div");
    txtDiv.className = "agent-msg-user-text";
    txtDiv.textContent = text;
    uBubble.appendChild(txtDiv);
  }
  timeline.appendChild(uBubble);
  if (!agentState.title || agentState.title === "新对话") {
    agentState.title = text.replace(/\s+/g, " ").slice(0, 22);
  }
  syncAgentModeUI();

  const botBox = document.createElement("div");
  botBox.className = "agent-msg-bot";
  timeline.appendChild(botBox);
  scrollAgentBottom();

  await consumeAgentSSE("/agent/chat", {
    message: text,
    session_id: agentState.sessionId,
    mode: agentState.mode,
    input_mode: agentState.inputMode,
    model: `${agentState.provider}::${agentState.model}`,
    pinned_profile_ids: agentState.pinnedIds,
    attached_endpoints: sentEndpoints,
    attached_media: sentMedia,
    workspace: localStorage.getItem("moltskin.ws_mode") || "base",
  }, botBox);
}

/* ---------------- 左侧拖入右侧 AI 对话（采集接口卡片 / 浏览器窗口） ---------------- */
(function initAgentDropZone() {
  const dock = $("agentDock");
  const overlay = $("agentDropOverlay");
  if (!dock || !overlay) return;
  let depth = 0;

  const isAgentDrop = (e) => {
    const types = Array.from(e.dataTransfer?.types || []);
    return types.includes("application/x-moltskin-agent-drop") || types.includes("Files");
  };

  dock.addEventListener("dragenter", (e) => {
    if (!isAgentDrop(e)) return;
    e.preventDefault();
    depth += 1;
    overlay.hidden = false;
    dock.classList.add("is-drop-active");
  });

  dock.addEventListener("dragover", (e) => {
    if (!isAgentDrop(e)) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    overlay.hidden = false;
    dock.classList.add("is-drop-active");
  });

  dock.addEventListener("dragleave", (e) => {
    if (!dock.classList.contains("is-drop-active")) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0 || !dock.contains(e.relatedTarget)) {
      depth = 0;
      overlay.hidden = true;
      dock.classList.remove("is-drop-active");
    }
  });

  dock.addEventListener("drop", async (e) => {
    depth = 0;
    overlay.hidden = true;
    dock.classList.remove("is-drop-active");
    const raw = e.dataTransfer?.getData("application/x-moltskin-agent-drop");
    if (!raw) {
      if (e.dataTransfer?.files?.length) {
        e.preventDefault();
        await uploadAgentMediaFiles(e.dataTransfer.files);
      }
      return;
    }
    e.preventDefault();
    let item;
    try { item = JSON.parse(raw); } catch { return; }
    if (!item || typeof item !== "object") return;

    if (item.type === "profile" && item.id) {
      if (!agentState.pinnedIds.includes(item.id)) {
        agentState.pinnedIds.push(item.id);
        renderPinnedWindowChips();
      }
      const p = state.profiles.find((x) => x.id === item.id);
      toast(`已引用窗口「${p ? p.name : item.id}」到 AI 对话`);
      $("agentInput")?.focus();
      return;
    }

    if (item.type === "endpoint" && item.platform && item.action) {
      const key = item.endpoint || `${item.platform}/${item.action}`;
      if (!agentState.attachedEndpoints.some((x) => (x.endpoint || `${x.platform}/${x.action}`) === key)) {
        agentState.attachedEndpoints.push({
          platform: item.platform,
          action: item.action,
          endpoint: key,
          title: item.title || key,
        });
        renderPinnedWindowChips();
      }
      toast(`已拖入采集接口「${item.title || key}」`);
      $("agentInput")?.focus();
    }
  });
})();

$("agentAttachMediaBtn")?.addEventListener("click", () => $("agentMediaInput")?.click());
$("agentMediaInput")?.addEventListener("change", (e) => {
  if (e.target.files?.length) uploadAgentMediaFiles(e.target.files);
  e.target.value = "";
});
$("agentSendBtn").onclick = () => sendAgentPrompt();
$("agentInput").addEventListener("input", (e) => {
  syncAgentComposerInputState();
  if (e.target.value.endsWith("@")) {
    openPinWindowPopover($("agentPinAddBtn"));
  }
});
$("agentInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    sendAgentPrompt();
  }
});
$("agentInput").addEventListener("paste", (e) => {
  const items = Array.from(e.clipboardData?.items || []);
  const imgFiles = items
    .filter((it) => it.kind === "file" && String(it.type || "").startsWith("image/"))
    .map((it) => it.getAsFile())
    .filter(Boolean);
  if (imgFiles.length) {
    e.preventDefault();
    uploadAgentMediaFiles(imgFiles);
  }
});
if ($("agentWelcomeHero")) {
  $("agentWelcomeHero").onclick = () => renderAgentWelcomeState(true);
}
document.querySelectorAll("[data-agent-prompt]").forEach((chip) => {
  chip.onclick = () => sendAgentPrompt(chip.dataset.agentPrompt);
});

/* ---------------- 启动 ---------------- */
(function init() {
  $("searchShortcut").textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘ K" : "Ctrl K";
  setView(state.view);
  fillSelects();
  renderList();
  openDashboardRoute();
  if (location.hostname !== "panel.test" && window.innerWidth >= 1220 && localStorage.getItem("moltskin.agentClosed") !== "1") {
    toggleSideAgent(true, { boot: true });
  }
  Promise.all([
    refresh({ silent: true }).catch(() => {}),
    loadAgentConfig().catch(() => {}),
    location.hostname !== "panel.test" ? probeSystemNetworkSilently().catch(() => {}) : Promise.resolve(),
  ]).then(() => {
    renderAgentWelcomeState(false);
  });
  // Adaptive polling: 4s when any browser window is active (or edit modal open), 10s when idle (Issue #80).
  const scheduleDashboardPoll = () => {
    const hasRunning = Array.isArray(state.profiles) && state.profiles.some((p) => p && p.status === "running");
    const modalOpen = Boolean(state.editingId && $("profileMask").classList.contains("show"));
    const delayMs = hasRunning || modalOpen ? 4000 : 10000;
    setTimeout(async () => {
      try {
        if (!document.hidden) {
          const edited = state.editingId;
          if (edited && $("profileMask").classList.contains("show") && $("fEngine").value === "chromium") {
            await api(`/profiles/${edited}/status`).then((p) => updateEditLock(edited, p.status)).catch(() => {});
          } else if (canAutoRefresh()) {
            await pollDashboard().catch(() => {});
          }
        }
      } finally {
        scheduleDashboardPoll();
      }
    }, delayMs);
  };
  scheduleDashboardPoll();
  if (location.hostname !== "panel.test") {
    setInterval(() => {
      if (!document.hidden && canAutoRefresh() && state.directIpProbeEnabled !== false) {
        probeSystemNetworkSilently().catch(() => {});
      }
    }, 300000);
  }
})();

