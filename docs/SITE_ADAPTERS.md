# Site CLI Adapters — Resilience, Support Tiers & Hot-Patching

Moltskin intentionally separates its **Core Runtime** from its **Optional Vertical Site Adapters**:

- **Core (First-Party SLA)**: Patched Chromium kernels (`159` / `158` / `156`), per-profile fingerprint & proxy isolation, desktop workbench, and the generic **MCP / CDP / AI Agent** control plane (`snapshot_page`, `click`, `type`, `navigate`).
- **Site Adapters (Optional Pluggable Layer)**: The built-in 12-platform / 193-action CLI shortcuts (`moltskin-browser site <platform> <action>`). Because social platforms frequently change DOM structures and frontend fields, Moltskin is designed so **adapter drift never breaks the core browser** and can be mitigated in three ways:

---

## 1. Two-Tier Support Model

Every built-in platform declares an explicit `support_tier` in `list_site_directory()` and `run_site_action()`:

| Tier | Platforms | Execution Basis | Maintenance Expectation |
| :--- | :--- | :--- | :--- |
| **Tier 1 (`stable`)** | `github`, `hn`, `reddit`, `youtube`, `amazon` | Public APIs, RSS/oEmbed, unsigned JSON, or low-churn DOM | Actively maintained; high stability |
| **Tier 2 (`community`)** | `x`, `tiktok`, `instagram`, `linkedin`, `douyin`, `facebook`, `threads` | Real isolated Chromium session (browser-native signing & cookies) + passive CDP network JSON + DOM + generic fallback | Modular & community-extensible; hot-patchable via `~/.moltskin/adapters/*.py` without app rebuild |

> **Why Moltskin does not break on signature updates**: Unlike pure HTTP reverse-engineered scrapers (which break whenever platform request-signing parameters rotate), Moltskin executes Tier 2 actions inside a **real isolated Chromium browser session**. The browser itself computes native signatures and carries real cookies/fingerprints; only page extraction depends on frontend structure.

---

## 2. Five-Layer Execution & Automatic DOM-Drift Fallback

When `run_site_action()` runs, it cascades through five layers:

1. **Layer 0 — Hot-Loaded Custom Adapter (`~/.moltskin/adapters/*.py`)**: User or community override takes immediate precedence.
2. **Layer 1 — Fast Public API**: Direct sub-second HTTP JSON/RSS when no custom profile/proxy is bound.
3. **Layer 1B — Isolated `window.fetch`**: Proxy-safe allowlisted JSON fetch inside the isolated browser world.
4. **Layer 2A — Passive CDP Network JSON**: Captures structured XHR/Fetch responses without touching DOM selectors.
5. **Layer 2B → 2C — Isolated DOM Extractor + Automatic Generic Snapshot Fallback**: If the vertical DOM selector returns `0` structured items (and the page is not behind a login wall), Moltskin automatically falls back to `_extract_generic_fallback_snapshot()`, returning:
   - `fallback_used: true`
   - `fallback_reason: "dom_extractor_empty"`
   - `fallback_snapshot`: `{ url, title, headings, links, text_excerpt }`

This ensures AI Agents receive usable structured page content even on the day a social platform ships a breaking DOM redesign.

---

## 3. Hot-Patching or Adding an Adapter Without Rebuilding Moltskin

Drop any `.py` file into `~/.moltskin/adapters/` (or set `MOLTSKIN_ADAPTERS_DIR`) exposing an `ADAPTER` dict. It is auto-loaded on the next CLI or API call and can either **add a new platform** or **hot-patch an existing platform action**:

```python
# ~/.moltskin/adapters/custom_site.py
def run(session, action, *, query="", limit=8, **kwargs):
    session.use_profile("cli-custom", create=True)
    url = f"https://example.com/search?q={query}"
    session.open_or_reuse_tab(url, wait=True)
    res = session.js("({ title: document.title, url: location.href })", isolated=True)
    return {
        "url": url,
        "items": [{"title": (res or {}).get("title", ""), "url": url}],
        "count": 1,
    }

ADAPTER = {
    "platform": "example",
    "label": "Example Site (Local Adapter)",
    "actions": ("search",),
    "run": run,
    "examples": ['moltskin-browser site example search "desk setup"'],
}
```
