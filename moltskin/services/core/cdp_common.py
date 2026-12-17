"""Shared protocol constants, DOM JS scripts, and key/button tables for sync & async CDP."""

from __future__ import annotations

from contextlib import contextmanager
import json
import time
from pathlib import Path
from threading import Lock
from typing import Any

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_cursor_listeners: list[Any] = []
_activity_listeners: list[Any] = []

# High-level CDP generator names that represent active automation rather than
# passive panel/governor polling (list_pages_op, screenshot_op, set_download_dir_op).
AUTOMATION_ACTIVITY_OPS = frozenset({
    "click_op",
    "fill_op",
    "move_mouse_op",
    "hover_op",
    "drag_op",
    "scroll_op",
    "press_key_op",
    "navigate_op",
    "navigate_history_op",
    "new_page_op",
    "close_page_op",
    "activate_page_op",
    "handle_dialog_op",
    "download_click_op",
    "set_file_input_op",
    "wait_for_op",
    "snapshot_op",
    "evaluate_op",
    "capture_network_json_op",
    "raw_cdp_op",
})


_navigation_lock = Lock()
_active_navigations: dict[tuple[Path, str], object] = {}

SNAP_REF_PREFIX = "snap-ref:"
_snap_ref_hint_lock = Lock()
_snap_ref_hints: dict[str, str] = {}
_SNAP_REF_HINT_MAX = 512


def remember_snapshot_refs(elements: list[dict[str, Any]]) -> None:
    """Keep a tiny bounded hint map (ref -> selector/label) so high-impact publish gates keep working with snap-ref."""
    if not elements:
        return
    with _snap_ref_hint_lock:
        for el in elements:
            if not isinstance(el, dict):
                continue
            ref = str(el.get("ref") or "")
            if not ref.startswith(SNAP_REF_PREFIX):
                continue
            hint = f"{el.get('selector') or ''} {el.get('label') or ''}".strip()[:200]
            if ref in _snap_ref_hints:
                del _snap_ref_hints[ref]
            _snap_ref_hints[ref] = hint
        while len(_snap_ref_hints) > _SNAP_REF_HINT_MAX:
            _snap_ref_hints.pop(next(iter(_snap_ref_hints)))


def lookup_snapshot_ref_hint(ref: str) -> str:
    if not ref or not ref.startswith(SNAP_REF_PREFIX):
        return ""
    with _snap_ref_hint_lock:
        return _snap_ref_hints.get(ref, "")


@contextmanager
def _navigation_attempt(profile_dir: str | Path, target_id: str):
    """Only the latest navigation on a tab may cancel its pending load."""
    key = (Path(profile_dir).resolve(), target_id)
    token = object()
    with _navigation_lock:
        _active_navigations[key] = token

    def is_current() -> bool:
        with _navigation_lock:
            return _active_navigations.get(key) is token

    try:
        yield is_current
    finally:
        with _navigation_lock:
            if _active_navigations.get(key) is token:
                del _active_navigations[key]


def _mask_ws_payload(payload: bytes, key: bytes) -> bytearray:
    """Apply the repeating four-byte WebSocket mask in bounded, key-aligned blocks."""
    masked = bytearray(len(payload))
    block_size = 64 * 1024
    for offset in range(0, len(payload), block_size):
        block = payload[offset:offset + block_size]
        size = len(block)
        mask = (key * ((size + 3) // 4))[:size]
        value = int.from_bytes(block, "little") ^ int.from_bytes(mask, "little")
        masked[offset:offset + size] = value.to_bytes(size, "little")
    return masked


def register_cursor_listener(fn: Any) -> None:
    if fn not in _cursor_listeners:
        _cursor_listeners.append(fn)


def register_activity_listener(fn: Any) -> None:
    if fn not in _activity_listeners:
        _activity_listeners.append(fn)


def _emit_activity(profile_dir: str | Path, op_name: str = "") -> None:
    if not _activity_listeners:
        return
    p_str = str(profile_dir)
    op = str(op_name or "")
    for fn in list(_activity_listeners):
        try:
            fn(p_str, op)
        except Exception:
            pass


def _emit_cursor(
    profile_dir: str | Path,
    x: float,
    y: float,
    vw: float = 1280.0,
    vh: float = 800.0,
    *,
    pressed: bool = False,
) -> None:
    if not _cursor_listeners:
        return
    p_str = str(profile_dir)
    for fn in list(_cursor_listeners):
        try:
            fn(p_str, float(x), float(y), float(vw), float(vh), bool(pressed))
        except Exception:
            pass


class CDPError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status



class _InputDialogs:
    """Dialog policy for one input action and its attached page only."""

    def __init__(self, session_id: str, mode: str | None = None, prompt_text: str = ""):
        self.session_id = session_id
        self.mode = (mode or "").strip().lower()
        self.prompt_text = prompt_text
        self.handled: list[dict[str, str]] = []
        self.recovery_deadline: float | None = None
        self._reply_id: int | None = None
        self._dismissed = False
        self._input_finished = False

    def reply_for(self, event: dict[str, Any]) -> dict[str, Any] | None:
        if event.get("method") != "Page.javascriptDialogOpening" or event.get("sessionId") != self.session_id:
            return None
        dialog = event.get("params") or {}
        accept = self.mode == "accept"
        self.handled.append({
            "type": str(dialog.get("type") or ""),
            "message": str(dialog.get("message") or ""),
            "default_prompt": str(dialog.get("defaultPrompt") or ""),
            "handled": "accept" if accept else "dismiss",
        })
        return {"accept": accept, "promptText": self.prompt_text if accept else ""}

    def track_reply(self, reply_id: int) -> float | None:
        if self.mode in ("accept", "dismiss"):
            return None
        if self.recovery_deadline is None:
            # A page can open another modal synchronously when the first one closes.
            self.recovery_deadline = time.monotonic() + 0.5
        self._reply_id = reply_id
        self._dismissed = False
        return self.recovery_deadline

    def consume_recovery(self, message: dict[str, Any], input_id: int) -> bool:
        if self._reply_id is None:
            return False
        if message.get("id") == self._reply_id:
            self._dismissed = "error" not in message
            if not self._dismissed:
                raise self.unexpected_error()
        if message.get("id") == input_id:
            self._input_finished = True
        if self._input_finished and self._dismissed:
            raise self.unexpected_error()
        return True

    def unexpected_error(self) -> CDPError:
        dialog = self.handled[0]
        status = "已关闭" if self._dismissed else "关闭未获浏览器确认"
        return CDPError(
            "UNEXPECTED_DIALOG",
            f"遇到未声明的 {dialog['type']} 弹窗（{status}）。请先检查页面状态：{dialog['message'][:300]}",
            409,
        )



_SNAPSHOT_JS = """
(() => {
  // Offsets are UTF-16 positions in each source string. Never split a surrogate pair.
  const safeEnd = (text, index) => {
    const unit = text.charCodeAt(index);
    const prev = text.charCodeAt(index - 1);
    return unit >= 0xdc00 && unit <= 0xdfff && prev >= 0xd800 && prev <= 0xdbff ? index - 1 : index;
  };
  // Some pages already contain truncated UTF-16 in their DOM. Keep offsets stable.
  const cleanText = value => value.toWellFormed?.() ?? value;
  const clipText = (value, cap) => cleanText(value.slice(0, safeEnd(value, cap)));
  const viewport = __VIEWPORT_ONLY__
    ? {left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight} : null;
  const visibleRect = (el, win, clip, offsetX, offsetY) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 1 || r.height <= 1) return null;
    // Reject off-screen candidates before computing labels, selectors or the cap.
    if (clip && (r.right + offsetX <= clip.left || r.left + offsetX >= clip.right ||
                 r.bottom + offsetY <= clip.top || r.top + offsetY >= clip.bottom)) return null;
    const style = (win || window).getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) {
      return null;
    }
    return r;
  };
  // An entire table can share one sibling list across hundreds of selector paths.
  // Keep the index local to this synchronous snapshot; the DOM can change between calls.
  const siblingGroups = new WeakMap();
  const nthOfType = (el, parent) => {
    if (!parent || parent.childElementCount <= 1) return 0;
    let groups = siblingGroups.get(parent);
    if (!groups) {
      groups = new Map();
      for (const child of parent.children) {
        let positions = groups.get(child.tagName);
        if (!positions) {
          positions = new Map();
          groups.set(child.tagName, positions);
        }
        positions.set(child, positions.size + 1);
      }
      siblingGroups.set(parent, groups);
    }
    const positions = groups.get(el.tagName);
    return positions.size > 1 ? positions.get(el) : 0;
  };
  const cssPathInRoot = (el, rootNode) => {
    const scope = rootNode || document;
    const isDoc = scope.nodeType === 9;
    const stopNode = isDoc ? scope.documentElement : scope;
    if (el.id && /^[A-Za-z_][A-Za-z0-9_\\-:.]*$/.test(el.id)) {
      const byId = '#' + CSS.escape(el.id);
      try {
        if (scope.querySelectorAll(byId).length === 1) return byId;
      } catch (_) {}
    }
    for (const attr of ['data-testid', 'name', 'aria-label', 'placeholder']) {
      const v = el.getAttribute(attr);
      if (v && v.length <= 64) {
        const candidate = `${el.tagName.toLowerCase()}[${attr}="${CSS.escape(v)}"]`;
        try {
          if (scope.querySelectorAll(candidate).length === 1) return candidate;
        } catch (_) {}
      }
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== stopNode) {
      let tag = cur.tagName.toLowerCase();
      if (cur.id && /^[A-Za-z_][A-Za-z0-9_\\-:.]*$/.test(cur.id)) {
        const byId = '#' + CSS.escape(cur.id);
        try {
          if (scope.querySelectorAll(byId).length === 1) {
            parts.unshift(byId);
            break;
          }
        } catch (_) {}
      }
      const parent = cur.parentElement;
      const index = nthOfType(cur, parent || (!isDoc && cur.parentNode === scope ? scope : null));
      if (index) tag += `:nth-of-type(${index})`;
      parts.unshift(tag);
      cur = parent;
    }
    return parts.join(' > ');
  };
  const labelTextOnly = (labelEl) => {
    if (!labelEl) return '';
    const pieces = [];
    const walkText = (node) => {
      if (!node) return;
      if (node.nodeType === 3) {
        const t = (node.nodeValue || '').trim();
        if (t) pieces.push(t);
        return;
      }
      if (node.nodeType !== 1) return;
      const tname = node.tagName.toUpperCase();
      if (tname === 'INPUT' || tname === 'SELECT' || tname === 'TEXTAREA' || tname === 'OPTION' || tname === 'SCRIPT' || tname === 'STYLE') {
        return;
      }
      for (const ch of node.childNodes) walkText(ch);
    };
    walkText(labelEl);
    return pieces.join(' ').replace(/\\s+/g, ' ').trim();
  };
  const getAccessibleLabel = (el, rootNode) => {
    const ariaLabel = (el.getAttribute('aria-label') || '').trim();
    if (ariaLabel) return ariaLabel;
    const labelledBy = (el.getAttribute('aria-labelledby') || '').trim();
    if (labelledBy && rootNode) {
      const parts = labelledBy.split(/\\s+/).map((id) => {
        const target = rootNode.getElementById ? rootNode.getElementById(id) : rootNode.querySelector('#' + CSS.escape(id));
        return target ? (target.innerText || target.textContent || '').trim() : '';
      }).filter(Boolean);
      if (parts.length) return parts.join(' ');
    }
    const tag = el.tagName.toLowerCase();
    const isFormCtrl = tag === 'input' || tag === 'textarea' || tag === 'select';
    if (isFormCtrl) {
      if (el.id && rootNode && rootNode.querySelector) {
        try {
          const explicit = rootNode.querySelector(`label[for="${CSS.escape(el.id)}"]`);
          const txt = labelTextOnly(explicit);
          if (txt) return txt;
        } catch (_) {}
      }
      if (el.closest) {
        const wrap = el.closest('label');
        const txt = labelTextOnly(wrap);
        if (txt) return txt;
      }
      const ph = (el.getAttribute('placeholder') || '').trim();
      if (ph) return ph;
      const ttl = (el.getAttribute('title') || '').trim();
      if (ttl) return ttl;
      const nm = (el.getAttribute('name') || '').trim();
      if (nm) return nm;
      return '';
    }
    const txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    if (txt) return txt;
    const ttl = (el.getAttribute('title') || '').trim();
    if (ttl) return ttl;
    const img = el.querySelector && el.querySelector('img[alt]');
    if (img && img.getAttribute('alt')) return img.getAttribute('alt').trim();
    return '';
  };
  const interactiveSelector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'textarea', 'select',
    '[role="button"]', '[role="link"]', '[role="textbox"]', '[role="checkbox"]',
    '[role="radio"]', '[role="combobox"]', '[role="tab"]', '[contenteditable="true"]'
  ].join(',');
  const elements = [];
  const extraTexts = [];
  const opaqueFrames = [];
  const seenRoots = new Set();
  const fnv1a = (str) => {
    let h = 0x811c9dc5;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 0x01000193);
    }
    return (h >>> 0).toString(16).padStart(8, '0');
  };
  const currentPageKey = () => fnv1a(
    `${location.origin || ''}|${location.pathname || ''}|${location.search || ''}|${location.hash || ''}`
  );
  const nodeGuard = (el) => {
    const tag = (el && el.tagName ? el.tagName : '').toLowerCase();
    const role = ((el && el.getAttribute && el.getAttribute('role')) || '').trim().toLowerCase();
    const type = ((el && el.getAttribute && el.getAttribute('type')) || '').trim().toLowerCase();
    const name = ((el && el.getAttribute && el.getAttribute('name')) || '').trim().slice(0, 60);
    const href = ((el && el.getAttribute && el.getAttribute('href')) || '').trim().slice(0, 120);
    const ariaLabel = ((el && el.getAttribute && el.getAttribute('aria-label')) || '').trim().slice(0, 80);
    const isForm = tag === 'input' || tag === 'textarea' || tag === 'select';
    const text = isForm
      ? ''
      : ((el && (el.innerText || el.textContent)) || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
    const testid = (el && el.dataset && el.dataset.testid) ? String(el.dataset.testid).slice(0, 60) : '';
    const dis = (('disabled' in el && el.disabled) || ((el.getAttribute && el.getAttribute('aria-disabled')) || '').toLowerCase() === 'true') ? '1' : '0';
    return fnv1a(`${tag}|${role}|${type}|${name}|${href}|${ariaLabel}|${text}|${testid}|${dis}`);
  };
  const resolveOffsets = (el) => {
    let ox = 0, oy = 0;
    let doc = el && el.ownerDocument;
    let guardDepth = 0;
    while (doc && doc !== document && guardDepth++ < 8) {
      const win = doc.defaultView;
      const frame = win && win.frameElement;
      if (!frame || !frame.getBoundingClientRect) break;
      const fr = frame.getBoundingClientRect();
      const parentWin = frame.ownerDocument && frame.ownerDocument.defaultView;
      const st = parentWin && parentWin.getComputedStyle ? parentWin.getComputedStyle(frame) : null;
      ox += fr.left + (st ? parseFloat(st.borderLeftWidth || '0') || 0 : 0);
      oy += fr.top + (st ? parseFloat(st.borderTopWidth || '0') || 0 : 0);
      doc = frame.ownerDocument;
    }
    return { offsetX: ox, offsetY: oy };
  };
  const prevSnap = globalThis.__moltskinSnap;
  const snapGen = ((prevSnap && Number(prevSnap.gen)) || 0) + 1;
  const pageKey = currentPageKey();
  const snapNodes = new Map();
  globalThis.__moltskinSnap = { gen: snapGen, pageKey, currentPageKey, nodes: snapNodes, guard: nodeGuard, resolveOffsets };
  const collectRoot = (rootNode, win, prefix, offsetX, offsetY, depth, inShadow, inIframe, clip) => {
    if (!rootNode || depth > 4 || elements.length >= __MAX_ELEMENTS__ || seenRoots.has(rootNode)) return;
    seenRoots.add(rootNode);
    let nodes = [];
    try {
      nodes = Array.from(rootNode.querySelectorAll(interactiveSelector));
    } catch (_) {
      return;
    }
    if (rootNode === document && nodes.length > 1) {
      try {
        const dialogs = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], [aria-modal="true"]'))
          .filter((d) => {
            const dr = visibleRect(d, win, viewport, 0, 0);
            return Boolean(dr && dr.width >= 40 && dr.height >= 40);
          });
        if (dialogs.length) {
          const dialogRank = (el) => {
            for (let i = dialogs.length - 1; i >= 0; i--) {
              if (dialogs[i].contains(el)) return i;
            }
            return -1;
          };
          nodes = nodes
            .map((el, idx) => ({ el, idx, rank: dialogRank(el) }))
            .sort((a, b) => (b.rank - a.rank) || (a.idx - b.idx))
            .map((x) => x.el);
        }
      } catch (_) {}
    }
    for (const el of nodes) {
      if (elements.length >= __MAX_ELEMENTS__) break;
      const r = visibleRect(el, win, clip, offsetX, offsetY);
      if (!r) continue;
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute('type') || '').toLowerCase();
      const label = clipText(getAccessibleLabel(el, rootNode).replace(/\\s+/g, ' ').trim(), 120);
      const localSel = cssPathInRoot(el, rootNode);
      const fullSel = prefix ? `${prefix} >>> ${localSel}` : localSel;
      const nodeId = elements.length + 1;
      const guard = nodeGuard(el);
      snapNodes.set(nodeId, { el, guard });
      const item = {
        ref: `snap-ref:${pageKey}:${snapGen}:${nodeId}:${guard}`,
        selector: cleanText(fullSel),
        tag,
        role: cleanText(el.getAttribute('role') || ''),
        label,
        rect: {
          x: Math.round(r.x + offsetX),
          y: Math.round(r.y + offsetY),
          width: Math.round(r.width),
          height: Math.round(r.height),
        },
      };
      if (type) item.type = type;
      if ('disabled' in el && el.disabled) item.disabled = true;
      if (inShadow) item.in_shadow = true;
      if (inIframe) item.in_iframe = true;
      if (tag === 'a') item.href = cleanText(el.getAttribute('href') || '');
      if (tag === 'select') {
        const rawValue = String(el.value || '');
        item.value = clipText(rawValue, 120);
        const opts = Array.from(el.options || []).slice(0, 8).map((o) => {
          const ot = (o.textContent || '').replace(/\\s+/g, ' ').trim();
          return o.value && ot && o.value !== ot ? `${o.value}:${ot}` : (o.value || ot);
        });
        if (opts.length) item.options = opts.map(cleanText);
      } else if (tag === 'input' || tag === 'textarea') {
        const rawValue = String(el.value || '');
        const valueCap = tag === 'textarea' ? 1200 : 240;
        item.value = type === 'password' ? '***' : (rawValue.length > valueCap ? clipText(rawValue, valueCap) + '…' : cleanText(rawValue));
        if (type !== 'password' && rawValue.length > valueCap) item.value_length = rawValue.length;
        if (type === 'checkbox' || type === 'radio') item.checked = Boolean(el.checked);
      } else if (el.isContentEditable) {
        const rawEditable = String(el.innerText || '').trim();
        item.value = rawEditable.length > 1200 ? clipText(rawEditable, 1200) + '…' : cleanText(rawEditable);
        if (rawEditable.length > 1200) item.value_length = rawEditable.length;
      }
      elements.push(item);
    }
    if (elements.length >= __MAX_ELEMENTS__) return;
    // Recurse into open Shadow DOM hosts and visible same-origin iframes
    let allEls = [];
    try {
      allEls = rootNode.querySelectorAll('*');
    } catch (_) {
      return;
    }
    for (const host of allEls) {
      if (elements.length >= __MAX_ELEMENTS__) break;
      if (host.shadowRoot) {
        const hostSel = cssPathInRoot(host, rootNode);
        const nextPrefix = prefix ? `${prefix} >>> ${hostSel}` : hostSel;
        collectRoot(host.shadowRoot, win, nextPrefix, offsetX, offsetY, depth + 1, true, inIframe, clip);
      }
      if (host.tagName === 'IFRAME' || host.tagName === 'FRAME') {
        const fr = visibleRect(host, win, clip, offsetX, offsetY);
        if (!fr) continue;
        try {
          const childDoc = host.contentDocument;
          const childWin = host.contentWindow;
          if (!childDoc || !childWin) {
            if (rootNode === document) opaqueFrames.push(cssPathInRoot(host, rootNode));
            continue;
          }
          const st = (win || window).getComputedStyle(host);
          const bl = parseFloat(st.borderLeftWidth || '0') || 0;
          const bt = parseFloat(st.borderTopWidth || '0') || 0;
          const frameSel = cssPathInRoot(host, rootNode);
          const nextPrefix = prefix ? `${prefix} >>> ${frameSel}` : frameSel;
          if (__INCLUDE_TEXT__ && childDoc.body && childDoc.body.innerText) {
            const ft = childDoc.body.innerText.replace(/\\n{3,}/g, '\\n\\n').trim();
            if (ft) extraTexts.push(clipText(ft, 600));
          }
          const x = offsetX + fr.left + bl, y = offsetY + fr.top + bt;
          const childClip = clip && {
            left: Math.max(clip.left, x), right: Math.min(clip.right, x + childWin.innerWidth),
            top: Math.max(clip.top, y), bottom: Math.min(clip.bottom, y + childWin.innerHeight),
          };
          collectRoot(childDoc, childWin, nextPrefix, x, y, depth + 1, inShadow, true, childClip);
        } catch (_) {
          // Cross-origin iframe; cannot inspect DOM directly.
        }
      }
    }
  };
  collectRoot(document, window, '', 0, 0, 0, false, false, viewport);
  let bodyText = __INCLUDE_TEXT__
    ? ((document.body && document.body.innerText) || '').replace(/\\n{3,}/g, '\\n\\n').trim()
    : '';
  if (__INCLUDE_TEXT__ && __TEXT_OFFSET__ === 0) {
    try {
      const topDlg = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], [aria-modal="true"]'))
        .filter((d) => {
          const dr = visibleRect(d, window, viewport, 0, 0);
          return Boolean(dr && dr.width >= 40 && dr.height >= 40);
        })
        .pop();
      if (topDlg) {
        const dt = (topDlg.innerText || '').replace(/\\n{3,}/g, '\\n\\n').trim();
        if (dt && !bodyText.startsWith(dt.slice(0, 80))) {
          bodyText = `${dt}\\n\\n${bodyText}`;
        }
      }
    } catch (_) {}
  }
  if (__INCLUDE_TEXT__ && extraTexts.length) {
    bodyText = (bodyText ? bodyText + '\\n\\n' : '') + extraTexts.join('\\n\\n');
  }
  const boundary = (index) => safeEnd(bodyText, index);
  const start = boundary(Math.min(__TEXT_OFFSET__, bodyText.length));
  const end = boundary(Math.min(start + 4000, bodyText.length));
  const labels = __REQUESTED_FIELDS__;
  const matches = [];
  if (labels.length) {
    const folded = bodyText.toLowerCase();
    // Unicode lowercasing can expand letters (e.g. İ). Keep excerpts in the original text.
    const sourceIndex = (pos) => {
      if (bodyText.length === folded.length) return pos;
      let source = 0, normalized = 0;
      for (const ch of bodyText) {
        if (normalized >= pos) break;
        normalized += ch.toLowerCase().length;
        source += ch.length;
      }
      return source;
    };
    for (const label of labels) {
      const needle = label.toLowerCase();
      const pos = folded.indexOf(needle);
      let excerpt = null;
      if (pos !== -1) {
        const from = boundary(Math.max(0, sourceIndex(pos) - 32));
        const to = boundary(Math.min(bodyText.length, sourceIndex(pos + needle.length) + 128));
        excerpt = cleanText(bodyText.slice(from, to));
      }
      matches.push({label, excerpt});
    }
  }
  const scrollHeight = Math.max(
    (document.documentElement && document.documentElement.scrollHeight) || 0,
    (document.body && document.body.scrollHeight) || 0,
    window.innerHeight || 0
  );
  const scrollY = Math.round(window.scrollY || 0);
  const innerH = window.innerHeight || 800;
  return {
    url: location.href,
    title: cleanText(document.title || ''),
    ready_state: document.readyState,
    page_key: pageKey,
    snapshot_gen: snapGen,
    viewport: {
      width: window.innerWidth,
      height: innerH,
      scroll_x: Math.round(window.scrollX || 0),
      scroll_y: scrollY,
      scroll_height: Math.round(scrollHeight),
      more_above: scrollY > 40,
      more_below: (scrollY + innerH) < (scrollHeight - 40),
    },
    text: cleanText(bodyText.slice(start, end)),
    text_offset: start,
    next_text_offset: end < bodyText.length ? end : null,
    ...(labels.length ? {field_matches: matches} : {}),
    ...(opaqueFrames.length ? {opaque_frames: opaqueFrames} : {}),
    elements,
  };
})()
"""


def _resolve_target_iife(selector: str) -> str:
    """Return JS IIFE resolving selector (including Shadow DOM / same-origin iframe '>>>' chains) to {el, offsetX, offsetY} or null."""
    sel_json = json.dumps(selector)
    return f"""(() => {{
      const raw = {sel_json};
      const isVisibleNode = (n) => {{
        if (!n || !n.getBoundingClientRect) return false;
        const r = n.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) return false;
        if (typeof n.checkVisibility === 'function' && !n.checkVisibility({{ checkOpacity: true, checkVisibilityCSS: true }})) {{
          return false;
        }}
        return true;
      }};
      const isUnoccluded = (n) => {{
        try {{
          const r = n.getBoundingClientRect();
          const cx = r.left + r.width / 2;
          const cy = r.top + r.height / 2;
          const doc = n.ownerDocument || document;
          const rootHit = (n.getRootNode && n.getRootNode().elementFromPoint) ? n.getRootNode() : doc;
          if (rootHit !== doc && rootHit.host && doc.elementFromPoint) {{
            const topHit = doc.elementFromPoint(cx, cy);
            if (topHit && topHit !== rootHit.host && !rootHit.host.contains(topHit) && !topHit.contains(rootHit.host)) {{
              return false;
            }}
          }}
          const hit = rootHit.elementFromPoint ? rootHit.elementFromPoint(cx, cy) : null;
          if (!hit) return true;
          return hit === n || n.contains(hit) || hit.contains(n);
        }} catch (_) {{
          return true;
        }}
      }};
      const isInteractive = (n) => {{
        const t = (n.tagName || '').toLowerCase();
        if (t === 'a' || t === 'button' || t === 'label' || t === 'input' || t === 'textarea' || t === 'select') return true;
        const role = (n.getAttribute && n.getAttribute('role') || '').toLowerCase();
        return role === 'button' || role === 'link' || role === 'tab' || role === 'menuitem' || role === 'option' || role === 'checkbox' || role === 'radio';
      }};
      const searchText = (root, needle, offsetX, offsetY, depth, acc) => {{
        if (!root || depth > 4) return;
        try {{
          const candidates = Array.from(root.querySelectorAll(
            'a,button,label,input,textarea,select,[role="button"],[role="link"],[role="tab"],[role="menuitem"],[role="option"],span,div,li,p,h1,h2,h3'
          ));
          for (const n of candidates) {{
            const txt = (n.innerText || n.textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase();
            if (!txt || !txt.includes(needle)) continue;
            const vis = isVisibleNode(n);
            const unocc = vis && isUnoccluded(n);
            acc.push({{
              el: n,
              offsetX,
              offsetY,
              visTier: unocc ? 2 : (vis ? 1 : 0),
              exact: txt === needle ? 1 : 0,
              interactive: isInteractive(n) ? 1 : 0,
              len: txt.length,
              order: acc.length,
            }});
          }}
          for (const host of Array.from(root.querySelectorAll('*'))) {{
            if (host.shadowRoot) {{
              searchText(host.shadowRoot, needle, offsetX, offsetY, depth + 1, acc);
            }}
            if ((host.tagName === 'IFRAME' || host.tagName === 'FRAME') && host.contentDocument) {{
              const fr = host.getBoundingClientRect();
              searchText(host.contentDocument, needle, offsetX + fr.left, offsetY + fr.top, depth + 1, acc);
            }}
          }}
        }} catch (_) {{}}
      }};
      if (raw.startsWith('snap-ref:')) {{
        const parts = raw.split(':');
        if (parts.length !== 5) return {{ stale: true, reason: 'malformed_ref' }};
        const [, refPageKey, refGen, refIdStr, refGuard] = parts;
        const refId = Number(refIdStr);
        const snap = globalThis.__moltskinSnap;
        if (!snap || !snap.nodes || !Number.isInteger(refId) || refId <= 0) {{
          return {{ stale: true, reason: 'snapshot_missing' }};
        }}
        if (String(snap.gen) !== refGen || snap.pageKey !== refPageKey || snap.currentPageKey() !== refPageKey) {{
          return {{ stale: true, reason: 'page_or_snapshot_changed' }};
        }}
        const entry = snap.nodes.get(refId);
        const el = entry && entry.el;
        if (!el || !el.isConnected) return {{ stale: true, reason: 'node_detached' }};
        if (snap.guard(el) !== refGuard) return {{ stale: true, reason: 'node_changed' }};
        const offs = snap.resolveOffsets ? snap.resolveOffsets(el) : {{ offsetX: 0, offsetY: 0 }};
        return {{ el, offsetX: offs.offsetX || 0, offsetY: offs.offsetY || 0, fromRef: true }};
      }}
      if (raw.startsWith('text=')) {{
        let needle = raw.slice(5).trim();
        if (needle.length >= 2 && ((needle.startsWith('"') && needle.endsWith('"')) || (needle.startsWith("'") && needle.endsWith("'")))) {{
          needle = needle.slice(1, -1).trim();
        }}
        needle = needle.toLowerCase();
        if (!needle) return null;
        const matches = [];
        searchText(document, needle, 0, 0, 0, matches);
        if (!matches.length) return null;
        matches.sort((a, b) =>
          (b.visTier - a.visTier)
          || (b.exact - a.exact)
          || (a.len - b.len)
          || (b.interactive - a.interactive)
          || (b.order - a.order)
        );
        const best = matches[0];
        return {{ el: best.el, offsetX: best.offsetX, offsetY: best.offsetY }};
      }}
      if (raw.includes(' >>> ')) {{
        const parts = raw.split(' >>> ').map((s) => s.trim()).filter(Boolean);
        let root = document;
        let win = window;
        let offsetX = 0;
        let offsetY = 0;
        let el = null;
        for (let i = 0; i < parts.length; i++) {{
          if (!root || !root.querySelector) return null;
          el = root.querySelector(parts[i]);
          if (!el) return null;
          if (i < parts.length - 1) {{
            if (el.shadowRoot) {{
              root = el.shadowRoot;
            }} else if ((el.tagName === 'IFRAME' || el.tagName === 'FRAME') && el.contentDocument) {{
              const fr = el.getBoundingClientRect();
              const st = (win || window).getComputedStyle(el);
              offsetX += fr.left + (parseFloat(st.borderLeftWidth || '0') || 0);
              offsetY += fr.top + (parseFloat(st.borderTopWidth || '0') || 0);
              root = el.contentDocument;
              win = el.contentWindow || win;
            }} else {{
              return null;
            }}
          }}
        }}
        return el ? {{ el, offsetX, offsetY }} : null;
      }}
      const allDirect = Array.from(document.querySelectorAll(raw));
      if (allDirect.length === 1) return {{ el: allDirect[0], offsetX: 0, offsetY: 0 }};
      if (allDirect.length > 1) {{
        const vis = allDirect.filter(isVisibleNode);
        const unocc = vis.filter(isUnoccluded);
        if (unocc.length) {{
          const openDialogs = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], [aria-modal="true"]')).filter(isVisibleNode);
          if (openDialogs.length) {{
            const rankOf = (n) => {{
              for (let i = openDialogs.length - 1; i >= 0; i--) {{
                if (openDialogs[i].contains(n)) return i;
              }}
              return -1;
            }};
            unocc.sort((a, b) => rankOf(b) - rankOf(a));
          }}
          return {{ el: unocc[0], offsetX: 0, offsetY: 0 }};
        }}
        return {{ el: vis.length ? vis[0] : allDirect[0], offsetX: 0, offsetY: 0 }};
      }}
      return null;
    }})()"""


def _find_element_iife(selector: str) -> str:
    return f"(() => {{ const _r = {_resolve_target_iife(selector)}; return _r ? _r.el : null; }})()"


def _locate_selector_js(
    selector: str,
    *,
    scroll_into_view: bool = True,
    jitter: bool = False,
    check_occlusion: bool = True,
    check_disabled: bool = True,
    check_readonly: bool = False,
) -> str:
    scroll_stmt = (
        "el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });"
        if scroll_into_view
        else ""
    )
    jitter_flag = "true" if jitter else "false"
    occ_flag = "true" if check_occlusion else "false"
    dis_flag = "true" if check_disabled else "false"
    ro_flag = "true" if check_readonly else "false"
    re_resolve_flag = json.dumps(" >>> " in selector or selector.startswith(SNAP_REF_PREFIX))
    return f"""
(() => {{
  const resolved = {_resolve_target_iife(selector)};
  if (resolved && resolved.stale) return {{ stale: true, reason: resolved.reason || 'stale' }};
  if (!resolved || !resolved.el) return null;
  const el = resolved.el;
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || '').toLowerCase();
  if ({dis_flag}) {{
    if ((el.matches && el.matches(':disabled')) || (el.closest && el.closest('[aria-disabled="true"],[inert]'))) {{
      return {{ disabled: true }};
    }}
  }}
  if ({ro_flag} && tag !== 'select') {{
    if (el.readOnly || (el.getAttribute && el.getAttribute('aria-readonly') === 'true')) {{
      return {{ readonly: true }};
    }}
  }}
  {scroll_stmt}
  // Re-resolve frame offsets after scrollIntoView in case iframe scrolled.
  const finalResolved = {re_resolve_flag} ? {_resolve_target_iife(selector)} : resolved;
  if (finalResolved && finalResolved.stale) return {{ stale: true, reason: finalResolved.reason || 'stale' }};
  const ox = (finalResolved && finalResolved.offsetX) || 0;
  const oy = (finalResolved && finalResolved.offsetY) || 0;
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return {{ hidden: true }};
  if (typeof el.checkVisibility === 'function' && !el.checkVisibility({{ checkOpacity: true, checkVisibilityCSS: true }})) {{
    return {{ hidden: true }};
  }}
  const doc = el.ownerDocument || document;
  const rootHit = (el.getRootNode && el.getRootNode().elementFromPoint) ? el.getRootNode() : doc;
  const isHit = (tx, ty) => {{
    if (rootHit !== doc && rootHit.host && doc.elementFromPoint) {{
      const topHit = doc.elementFromPoint(tx, ty);
      if (topHit && topHit !== rootHit.host && !rootHit.host.contains(topHit) && !topHit.contains(rootHit.host)) {{
        return false;
      }}
    }}
    const hit = rootHit.elementFromPoint ? rootHit.elementFromPoint(tx, ty) : null;
    if (!hit) return true;
    if (hit === el || el.contains(hit) || hit.contains(el)) return true;
    if (el.labels && Array.from(el.labels).some((lb) => lb === hit || lb.contains(hit))) return true;
    return false;
  }};
  const centerX = r.left + r.width / 2;
  const centerY = r.top + r.height / 2;
  let localCx = centerX;
  let localCy = centerY;
  let hitVerified = false;
  if ({jitter_flag} && r.width > 4 && r.height > 4) {{
    const gauss = () => {{
      let u = 0, v = 0;
      while (u === 0) u = Math.random();
      while (v === 0) v = Math.random();
      return Math.sqrt(-2.0 * Math.log(u)) * Math.cos(2.0 * Math.PI * v);
    }};
    const padX = Math.max(1.5, Math.min(r.width * 0.16, r.width * 0.4));
    const padY = Math.max(1.5, Math.min(r.height * 0.18, r.height * 0.4));
    const isText = (tag === 'input' || tag === 'textarea')
      && !['submit','button','checkbox','radio','range','color','file'].includes(type)
      && r.width >= 110;
    const meanRx = isText ? 0.36 : (0.46 + Math.random() * 0.08);
    const meanRy = 0.47 + Math.random() * 0.07;
    const sigX = r.width * (isText ? 0.11 : 0.14);
    const sigY = r.height * 0.14;
    for (let attempt = 0; attempt < 4; attempt++) {{
      const tx = Math.max(r.left + padX, Math.min(r.right - padX, r.left + r.width * meanRx + gauss() * sigX));
      const ty = Math.max(r.top + padY, Math.min(r.bottom - padY, r.top + r.height * meanRy + gauss() * sigY));
      if (isHit(tx, ty)) {{
        localCx = Math.round(tx * 10) / 10;
        localCy = Math.round(ty * 10) / 10;
        hitVerified = true;
        break;
      }}
    }}
  }}
  if ({occ_flag} && !hitVerified) {{
    if (isHit(centerX, centerY)) {{
      localCx = centerX;
      localCy = centerY;
    }} else {{
      return {{ occluded: true }};
    }}
  }}
  const cx = Math.round((localCx + ox) * 10) / 10;
  const cy = Math.round((localCy + oy) * 10) / 10;
  let hasValue = false;
  if ('value' in el) hasValue = String(el.value || '').length > 0;
  else if (el.isContentEditable) hasValue = String(el.textContent || '').length > 0;
  const anchor = el.closest ? el.closest('a[target]') : null;
  const opensNewTab = Boolean(anchor && (anchor.getAttribute('target') || '').toLowerCase() === '_blank');
  const isCombobox = Boolean(
    (tag === 'input' || tag === 'button')
    && el.getAttribute
    && (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete') || el.getAttribute('aria-controls') || el.getAttribute('aria-owns'))
  );
  return {{
    x: cx,
    y: cy,
    left: r.left + ox,
    top: r.top + oy,
    width: r.width,
    height: r.height,
    viewport_w: window.innerWidth || 1280,
    viewport_h: window.innerHeight || 800,
    tag,
    type,
    has_value: hasValue,
    opens_new_tab: opensNewTab,
    is_combobox: isCombobox,
  }};
}})()
"""


def _select_option_js(selector: str, value: str) -> str:
    """Set <select> by option value, exact label, or case-insensitive label."""
    find_expr = _find_element_iife(selector)
    val_json = json.dumps(str(value))
    return f"""
(() => {{
  const el = {find_expr};
  if (!el || el.tagName.toLowerCase() !== 'select') return {{ matched: false }};
  const wanted = {val_json};
  const wantedLower = wanted.toLowerCase();
  const opts = Array.from(el.options || []).filter((o) => !o.disabled && !(o.closest && o.closest('optgroup[disabled]')));
  let chosen = opts.find((o) => o.value === wanted)
    || opts.find((o) => (o.textContent || '').trim() === wanted)
    || opts.find((o) => o.value.toLowerCase() === wantedLower)
    || opts.find((o) => (o.textContent || '').trim().toLowerCase() === wantedLower);
  if (chosen) {{
    el.value = chosen.value;
  }} else {{
    el.value = wanted;
  }}
  el.dispatchEvent(new Event('input', {{ bubbles: true }}));
  el.dispatchEvent(new Event('change', {{ bubbles: true }}));
  return {{ matched: Boolean(chosen), value: el.value }};
}})()
"""


def _settle_after_input_js(*, max_ms: int = 50, combobox_selector: str = "") -> str:
    """Wait 2 animation frames (capped at max_ms), or until a combobox option is visible."""
    cap = max(10, min(int(max_ms), 500))
    if combobox_selector:
        find_field = f"const field = (() => {{ const _r = {_resolve_target_iife(combobox_selector)}; return _r ? _r.el : null; }})();"
        ac_flag = "true"
    else:
        find_field = "const field = null;"
        ac_flag = "false"
    return f"""
new Promise((resolve) => {{
  let frames = 0;
  let done = false;
  const finish = () => {{ if (!done) {{ done = true; resolve(frames); }} }};
  setTimeout(finish, {cap});
  {find_field}
  const hasVisibleOption = () => {{
    if (!{ac_flag}) return true;
    const ids = (field && field.getAttribute
      ? ((field.getAttribute('aria-controls') || field.getAttribute('aria-owns') || '').split(/\\s+/).filter(Boolean))
      : []);
    const doc = (field && field.ownerDocument) || document;
    const roots = ids.length ? ids.map((id) => doc.getElementById(id)).filter(Boolean) : [doc];
    for (const root of roots) {{
      for (const opt of root.querySelectorAll('[role="option"]')) {{
        const r = opt.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0 || r.bottom <= 0 || r.top >= window.innerHeight) continue;
        if (typeof opt.checkVisibility === 'function' && !opt.checkVisibility({{ checkOpacity: true, checkVisibilityCSS: true }})) continue;
        return true;
      }}
    }}
    return false;
  }};
  const tick = () => {{
    if (done) return;
    frames += 1;
    if (frames >= 2 && hasVisibleOption()) finish();
    else requestAnimationFrame(tick);
  }};
  requestAnimationFrame(tick);
}})
"""


def _set_value_fallback_js(selector: str, value: str) -> str:
    """Fallback native value setter if trusted key events did not populate an input."""
    find_expr = _find_element_iife(selector)
    val_json = json.dumps(str(value))
    return f"""
(() => {{
  const el = {find_expr};
  if (!el) return {{ ok: false, length: 0 }};
  const win = (el.ownerDocument && el.ownerDocument.defaultView) || window;
  if ('value' in el) {{
    const proto = el.tagName === 'TEXTAREA'
      ? win.HTMLTextAreaElement.prototype
      : win.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(el, {val_json});
    else el.value = {val_json};
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    return {{ ok: String(el.value || '').length > 0, length: String(el.value || '').length }};
  }}
  if (el.isContentEditable) {{
    el.textContent = {val_json};
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    return {{ ok: String(el.textContent || '').length > 0, length: String(el.textContent || '').length }};
  }}
  return {{ ok: false, length: 0 }};
}})()
"""


def _read_input_state_js(selector: str) -> str:
    """Inspect current element value length and focus state for post-fill verification."""
    find_expr = _find_element_iife(selector)
    return f"""
(() => {{
  const el = {find_expr};
  if (!el) return null;
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || '').toLowerCase();
  const isTextLike = (tag === 'textarea' || (tag === 'input' && !['file','checkbox','radio','button','submit','reset','image'].includes(type)) || el.isContentEditable);
  let length = 0;
  if ('value' in el) length = String(el.value || '').length;
  else if (el.isContentEditable) length = String(el.textContent || '').trim().length;
  return {{ is_text_like: isTextLike, length }};
}})()
"""



def normalize_snapshot_fields(fields: list[str] | None) -> list[str]:
    if fields is None:
        return []
    if not isinstance(fields, list) or len(fields) > 12:
        raise CDPError("INVALID_SNAPSHOT_FIELDS", "requested_fields 最多可包含 12 个标签")
    normalized = {}
    for field in fields:
        if not isinstance(field, str) or not 1 <= len(field.strip()) <= 80:
            raise CDPError("INVALID_SNAPSHOT_FIELDS", "每个标签须为 1 至 80 个字符的文本")
        label = field.strip()
        normalized.setdefault(label.lower(), label)
    return list(normalized.values())



def _button_mask(button: str) -> tuple[str, int]:
    if button == "right":
        return "right", 2
    if button == "middle":
        return "middle", 4
    return "left", 1



_KEY_DEFS: dict[str, tuple[int, str, str]] = {
    "Enter": (13, "Enter", "Enter"),
    "Tab": (9, "Tab", "Tab"),
    "Escape": (27, "Escape", "Escape"),
    "Backspace": (8, "Backspace", "Backspace"),
    "Delete": (46, "Delete", "Delete"),
    "ArrowUp": (38, "ArrowUp", "ArrowUp"),
    "ArrowDown": (40, "ArrowDown", "ArrowDown"),
    "ArrowLeft": (37, "ArrowLeft", "ArrowLeft"),
    "ArrowRight": (39, "ArrowRight", "ArrowRight"),
    "Space": (32, " ", "Space"),
}


