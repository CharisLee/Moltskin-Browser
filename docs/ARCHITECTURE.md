# Moltskin Architecture & Module Boundaries

Moltskin is organized into **three explicit layers** so external contributors can work on the **fingerprint browser core** without wading through optional vertical workspaces, and vertical features can evolve independently without destabilizing the browser kernel.

```
┌─────────────────────────────────────────────────────────────────────────┐
│  Layer 3 — Optional Vertical Workspaces (Pluggable Domain Modules)      │
│  social_ops/ · ecommerce_ops/ · scraper_ops/ · sales_ops/               │
│  ai_web_ops.py                                                          │
│  web/partials/pages/{social,ecommerce,scraper-*,ai-web,sales}.html      │
├─────────────────────────────────────────────────────────────────────────┤
│  Layer 2 — Automation, CLI & AI Agent Runtime                           │
│  mcp_server.py · browser_cli.py · site_cli.py · data_export.py          │
│  agent.py + agent_providers.py · agent_memory.py · agent_tools_schema.py│
│  agent_usage.py · web/partials/agent-dock.html                          │
├─────────────────────────────────────────────────────────────────────────┤
│  Layer 1 — Core Fingerprint Browser Engine (The Foundation)             │
│  chromium/ (10 orthogonal C++ patches, 159 / 158 / 156 ES kernels)      │
│  platforms/ (macOS · Windows · Linux native adapters)                   │
│  moltskin/services/core/:                                               │
│    db.py · launcher.py · kernel_manager.py · window_manager.py          │
│    cdp_common.py + cdp_ops/ ← cdp.py (sync) & cdp_async.py (asyncio)    │
│    proxy_checker.py · vault.py · memory_governor.py · web_templates.py  │
│  web/index.html + web/partials/ + web/js/ + web/styles/ + web/i18n.js   │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 1. Layer 1: Core Fingerprint Browser Engine

If you only want to contribute to **Chromium C++ fingerprint patches, proxy routing, kernel management, or stealth CDP**, you only need to touch Layer 1:

- **`chromium/`**: 10 orthogonal C++ subsystem patches (`0001`–`0010`), upstream version pin (`upstream.json`), multi-kernel catalog (`kernels_catalog.json`), and OS packagers (`build_windows.py`, `windows_bundle.py`, `build_linux.py`, `macos_bundle.py`).
- **`platforms/`**: OS-specific process management, screen/GPU detection, and Chromium binary discovery (`darwin.py`, `windows.py`, `linux.py`).
- `moltskin/services/core/cdp_common.py` holds shared protocol constants and helpers. `moltskin/services/core/cdp_ops/` defines the operations shared by the synchronous `cdp.py` and asynchronous `cdp_async.py` transports.
- `moltskin/services/core/web_templates.py` expands local `@include` directives and adds version stamps to scripts and styles referenced by `web/index.html`.

## 2. Layer 2: Automation, CLI & AI Agent Runtime

- **External Agent Integration**: `moltskin/browser_cli.py`, `moltskin/site_cli.py`, and `moltskin/services/core/mcp_server.py` expose the core browser engine to Claude Code, Codex, Antigravity, Cursor, and any MCP client.
- **Built-in Side Agent (modularized)**:
  - `agent_providers.py`: LLM provider catalog, encrypted API key vault, model discovery, voice transcription.
  - `agent_memory.py`: Per-window memory & persisted conversation thread CRUD.
  - `agent_tools_schema.py`: Declarative function-calling tool schemas & read-only tool allowlist.
  - `moltskin/services/core/agent_tools/` handles tool dispatch, confirmation, draft overrides and collection helpers.
  - `agent_usage.py`: SQLite token usage metering and daily summaries.
  - `agent.py`: Streaming orchestrator & scoped context assembly.

## 3. Layer 3: Optional Vertical Workspaces

The core packages `social_ops/`, `ecommerce_ops/`, `scraper_ops/` and `sales_ops/` and the module `ai_web_ops.py` use dedicated FastAPI routers in `moltskin/services/routers/` and page templates in `web/partials/pages/`.

### Sales and inquiries

`moltskin/services/routers/sales_ops.py` and `moltskin/services/routers/sales_comments.py` serve the API documented in [Sales & Inquiries](API.md#sales--inquiries-experimental). The implementation lives in `moltskin/services/core/sales_ops/`.

| Module | Responsibility |
| --- | --- |
| `store.py` | Creates the sales tables on first use through `_ensure_tables` using sessions from `db.py`. Owns leads, activity history, duplicate checks and candidate lists. |
| `intake.py` | Parses inquiries and imports CSV files or collection jobs. |
| `comment_sources.py`, `comment_dom.py` | Validate selected sources and read author/text pairs in a single comment container. Existing tabs are read in place. |
| `comment_data.py`, `comment_intent.py` | Normalize the author, post and comment separately. Classify comments with local rules or the configured model. |
| `comment_jobs.py`, `comment_store.py` | Schedule work, checkpoint input and persist decisions, customers and internal notes. The service lifespan pauses interrupted jobs on startup. |
| `radar.py` | Provides search presets and extracts candidates. |
| `assist.py` | Previews conversations, prepares replies and records confirmed actions. |
| `terminal.py` | Dispatches sales window commands. |

The inbox uses the overview row for customer fields, conflict warnings and time-sensitive follow-up status. The selected lead's activity list can be reused while `updated_at` is unchanged. Each activity write must update its parent lead in the same transaction.

## 4. Frontend Modular Structure (Zero-Build)

| File / Directory | Role |
| :--- | :--- |
| `web/index.html` | Entry shell composing domain partials via `@include` |
| `web/partials/svg-sprites.html` | Inline SVG icon symbol sheet |
| `web/partials/sidebar.html` | Left workspace switcher & unified bottom navigation |
| `web/partials/pages/*.html` | Per-domain page markup (`core`, `settings`, `social`, `ecommerce`, `scraper-*`, `ai-web`, `memory-pool`) |
| `web/partials/modals-*.html` | Core and workspace modal dialogs |
| `web/i18n.js` | Loads `/i18n/<lang>.json` on demand. A language change updates the page. Later DOM changes update affected nodes only. |
| `web/js/i18n-patterns.js` | Dynamic regex translation rules |
| `web/js/appearance-usage.js` | Theme/accent/font controller & SVG usage charts |
| `web/js/workspaces.js` | Workspace switcher, smart memory pool & social calendar/radar/warmup |
| `web/partials/pages/sales.html` | Sales desk, radar and first contact queue |
| `web/js/sales-state.js` | Inbox filters and in-memory drafts scoped to a lead and window |
| `web/js/ws-sales.js` | Sales page events, data loading and the embedded live view |
| `web/js/sales-comments.js` | Comment task editor, progress, result filters, evidence review and customer links |
| `web/styles/sales.css` | Sales workspace layout |
| `web/js/ws-scraper.js` | Scraper Hub & 14-Platform CLI Acquisition Marketplace |
| `web/js/ws-ecommerce.js` | Cross-Border E-Commerce Workbench |
| `web/js/ws-ai-web.js` | AI Web Studio & role window pages (`采集窗口` / `社媒账号窗口`) |
| `web/js/*.js` | Core domain controllers (`core`, `profiles`, `proxies`, `settings`, `social-suite`, `agent`, `live-view`) |

The desktop release scripts run `scripts/verify_panel_assets.py` against the staged `web` directory before packaging. `tests/test_panel_assets.py` checks the assembled page, static route allowlists, load order and responses. The dashboard still runs directly from the source files.
