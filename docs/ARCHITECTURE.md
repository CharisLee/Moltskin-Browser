# Moltskin Architecture & Module Boundaries

Moltskin is organized into **three explicit layers** so external contributors can work on the **fingerprint browser core** without wading through optional vertical workspaces, and vertical features can evolve independently without destabilizing the browser kernel.

```
┌─────────────────────────────────────────────────────────────────────────┐
│  Layer 3 — Optional Vertical Workspaces (Pluggable Domain Modules)      │
│  social_ops/ · ecommerce_ops/ · scraper_ops/ · ai_web_ops.py            │
│  + Open-Core Extensions (extensions_loader.py → external plugins)       │
│  web/partials/pages/{social,ecommerce,scraper-*,ai-web}.html            │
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

The optional vertical workbenches (`ai_accounts`, `ai_web`, `ecommerce`, `scraper`, `social`) mount as toggleable Open-Core built-in plugins under `moltskin/plugins/<name>/` (each bundling its own FastAPI router, HTML/JS partials, MCP tools, AI Agent tools, and optional scheduler hooks), while shared media/credential/safety-guard core services stay in `moltskin/services/routers/`.

### Open-Core Extension & Loadable Plugin Mechanism

`moltskin/services/core/extensions_loader.py` lets built-in optional workspaces (under `moltskin/plugins/<name>/`), local drop-in plugins, or commercial vertical workspaces (such as Moltskin Sales Pro) mount cleanly onto the MIT core without coupling into core source files:

- **Discovery (4 tiers)**:
  1. `<app_root>/extensions/<name>/moltskin_extension.py` (private / commercial drop-in extensions, gitignored)
  2. `MOLTSKIN_EXTENSION_DIRS` environment variable and user-loaded plugin directories persisted via `POST /api/v1/plugins/load`
  3. Built-in open-source loadable plugins under `moltskin/plugins/<name>/moltskin_extension.py` (e.g. `moltskin/plugins/ai_accounts/moltskin_extension.py` — Multi-Account AI & Quota Hub)
  4. Installed Python entry points (`moltskin.extensions`)
  Set `MOLTSKIN_DISABLE_EXTENSIONS=1` to run strictly in core-only mode.
- **Backend mounting & runtime toggle**: Extensions return a `MoltskinExtension` descriptor declaring FastAPI `routers`, optional `api_prefixes` (for scoped token ACL), `on_startup` / `on_shutdown` lifespan hooks, and an optional `web_dir`. Routers are mounted with a runtime active gate so plugins can be enabled/disabled or loaded from a local folder via `/api/v1/plugins` in the **Extensions** panel without restarting the daemon.
- **Frontend mounting**: `moltskin/services/core/web_templates.py` expands `<!-- @extensions styles|sprites|sidebar|pages|modals|scripts -->` slots, injects CSP-safe workspace metadata via `<meta name="moltskin-extensions">`, and serves extension CSS/JS strictly under `/ext/{ext_id}/(styles|js)/...`.

### AI accounts and quotas

The [AI accounts dashboard](screenshots/ai-accounts.png) opens at `#/ai-accounts` when the plugin is enabled. The list and gauge show the same remaining percentage. An unknown percentage displays as a dash. When several usage limits apply, the dashboard shows the most restrictive window and its reset time. The details drawer retains the individual meters.

Filtering and reversible quota sorting operate on the current workspace snapshot. Smart switch checks eligible accounts across the selected provider, including accounts outside the current search. It keeps the current account if it is already the best choice. Opening an embedded session or a separate window is an explicit action unless automatic launch is enabled in plugin settings.

## 4. Frontend Modular Structure (Zero-Build)

| File / Directory | Role |
| :--- | :--- |
| `web/index.html` | Entry shell composing domain partials via `@include` |
| `web/partials/svg-sprites.html` | Inline SVG icon symbol sheet |
| `web/partials/sidebar.html` | Left workspace switcher & unified bottom navigation |
| `web/partials/pages/*.html` | Core page markup (`core`, `settings`, `memory-pool`) |
| `web/partials/modals-core.html` | Core modal dialogs (plugin dialogs live in `moltskin/plugins/*/web/partials/modals.html`) |
| `web/i18n.js` | Loads `/i18n/<lang>.json` on demand. A language change updates the page. Later DOM changes update affected nodes only. |
| `web/js/i18n-patterns.js` | Dynamic regex translation rules |
| `web/js/appearance-usage.js` | Theme/accent/font controller & SVG usage charts |
| `web/js/workspaces.js` | Workspace switcher, dynamic extension mode loader & smart memory pool |
| `moltskin/plugins/ecommerce/web/js/ws-ecommerce.js` | Cross-Border E-Commerce Workbench (built-in plugin) |
| `moltskin/plugins/scraper/web/js/ws-scraper.js` | Scraper Hub & 14-Platform CLI Acquisition Marketplace (built-in plugin) |
| `moltskin/plugins/social/web/js/ws-social.js` | Social Calendar, Radar & 7/14-Day Auto-Warmup Workbench (built-in plugin) |
| `moltskin/plugins/ai_web/web/js/ws-ai-web.js` | AI Web Anti-Ban Workbench (built-in plugin) |
| `web/js/*.js` | Core domain controllers (`core`, `profiles`, `proxies`, `settings`, `social-suite`, `agent`, `live-view`) |

The desktop release scripts run `scripts/verify_panel_assets.py` against the staged `web` directory before packaging. `tests/test_panel_assets.py` checks the assembled page, static route allowlists, load order and responses. The dashboard still runs directly from the source files.
