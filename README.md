<div align="center">

<picture>
  <img src="docs/logo-wordmark.svg" width="290" alt="Moltskin">
</picture>

### Open-Source Anti-Detect Fingerprint Browser for Multi-Account & AI Agents

<p>
  <a href="https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.16"><img src="https://img.shields.io/badge/Release-v1.0.16-2563eb?style=flat-square" alt="Release v1.0.16"></a>
  <img src="https://img.shields.io/badge/Chromium-159.0.8154.59_(10_Orthogonal_C%2B%2B_Patches)-0f172a?style=flat-square" alt="Chromium 159.0.8154.59">
  <img src="https://img.shields.io/badge/OS-macOS_arm64_%7C_Windows_x64_%7C_Linux_x86__64-475569?style=flat-square" alt="OS">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-16a34a?style=flat-square" alt="MIT License"></a>
</p>

<p>
  <strong>English</strong> · <a href="docs/i18n/README.zh-CN.md">简体中文</a>
</p>

<p>
  <a href="#why-moltskin--v1016-highlights">Highlights</a> ·
  <a href="#how-moltskin-compares">Comparison</a> ·
  <a href="#downloads-v1016">Desktop Downloads</a> ·
  <a href="#mcp--cdp-for-ai-agents--developers">MCP / CDP (Source)</a> ·
  <a href="#verification--reproducible-acceptance">Self-Verify (1 min)</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="docs/BENCHMARKS.md">Benchmarks</a> ·
  <a href="#core-1-patched-chromium-1590815459-kernel">Chromium Patches</a> ·
  <a href="#core-2-local-first-control-plane--automation">Local Control &amp; MCP</a> ·
  <a href="SECURITY.md">Security</a> ·
  <a href="docs/API.md">API Reference</a> ·
  <a href="#community">Community &amp; WeChat Group</a>
</p>

</div>

---

**Moltskin** is an open-source **anti-detect fingerprint browser** built on 10 orthogonal C++ patches for Chromium `159`. Every profile runs in a physically isolated environment with its own hardware/Canvas/WebGL/WebRTC fingerprint, dedicated cookies, and per-profile proxy — usable both as a **visual desktop multi-account browser** and as a **profile-isolated stealth Chromium for Claude Code, Codex, Cursor, Playwright, and `browser-use` over MCP & CDP**.

<p align="center">
  <img src="docs/screenshots/product-showcase.png" width="100%" alt="Moltskin desktop control panel and multi-profile browser workspace">
</p>

## Why Moltskin? — `v1.0.16` Highlights

| Pillar | What Ships Out of the Box |
| :--- | :--- |
| **Patched Chromium `159` Kernel (`39/39`)** | 10 orthogonal C++ patches (`0001`–`0010`, `106` upstream files, `+6,175/-89` diff lines + V8 console-preview suppression) — `rebrowser-bot-detector` 0 red / 0 yellow, Sannysoft `31/0`, BotD `bot: false`, AreYouABot `You are human!` (`22/22` false), CreepJS `0% Headless / 0% Stealth`, BrowserLeaks WebRTC `No Leak`, and compliant external Widevine CDM (`39/39` live in shipped macOS `v1.0.16` DMG & `v116` kernel). |
| **300+ OS Factory Fonts + Per-Window Variation** | Blocks host user-font leaks *without* collapsing into suspicious ~50-font minimal buckets (`macOS 300+129`, `Windows 92+210`, `Linux 34+21`) — real-world BrowserScan reports `313–331` authentic macOS fonts with unique per-profile hashes. |
| **11,474 Coherent Hardware Pool (`0` Collisions)** | `5,964` macOS Apple Silicon (`M1`–`M5 Max`, 15 OS builds, 17 displays) + `5,510` Windows x64 (`14` Intel/NVIDIA/AMD GPUs, 5 Chrome Client Hint versions) using market-share weights & **sampling without replacement** (`0` collisions across 567 macOS & 1,000 Windows profiles). |
| **Global Template + 2,000-Row Safe Migration** | Configure coherent random hardware + fixed anti-detect recipe once across Single Create, Batch Create, and Table Import (Excel / CSV / JSON / AdsPower / BitBrowser) with `external_id` idempotent retries and per-row transactions. |
| **Dual-Mode AI Control (`auto` · `fast` / `human`)** | `119–152 ms` fast form pipeline on normal pages, automatic Fitts/Bézier biometric telemetry on social & high-risk sites; multimodal Side Agent (chat images + live `screenshot_page` vision), native zero-`Runtime.enable` MCP (`64` tools), `moltskin-browser` CLI, and 3-line CDP drop-in for Playwright / `browser-use` / Stagehand. |
| **Local-First Security & Instant Native UX** | Fail-closed macOS Keychain / Windows DPAPI master keys (never silently downgrades to plaintext), `122–249 ms` non-blocking direct-IP startup (`direct_ip_probe_enabled` toggle), and native macOS instant quit on last window close (`105–206 ms`). |

### What's New in `v1.0.16`

- **Rebuilt macOS `arm64` Chromium `159` Kernel (`v116`, `39/39`)**: Bundles the new V8 Inspector console-preview suppression patch (`patches/v8/0001-v8-inspector-suppress-console-preview.patch`, suppressing `console.table` / `Error.stack` side channels under CDP stealth) and cross-OS CSS `ActiveText` alignment (`0008`), plus `cdp.py` / `cdp_async.py` `userGesture=False` & visible `new_page` fixes.
- **Multimodal Side Agent Vision (`#57`)**: Supports both uploaded chat images and live `screenshot_page` browser screenshots for vision-capable models (OpenAI, DeepSeek Flash/Reasoner, Claude, Gemini, Qwen3.5/Qwen-VL, Doubao Seed 1.6/1.8/2.0, GLM-4V–5V, Kimi K2.5, etc.), with zero SQLite base64 bloat, honest text-only fallback, and automatic HTTP 400/422 retry.
- **Open-Core Plugin Platform & AI Multi-Account Hub (`PR #65`, `PR #66` by `@Yeadon8888`)**: Modularized vertical workbenches into loadable plugins with unified MCP/Agent/scheduler hooks, docked true-window AI multi-account switching, tabbed Settings, and split Extensions Center.
- **Windows Table Upgrade, Pager Fix & Lazy Personal Browser (`#62`, `#68`, `#69`)**: Sequence sort/inline edit/range filter, 1:1 draggable column resizing, promoted Last Opened & full monospace exit IP, `#pager` select flash fix + `localStorage` page-size persistence, and zero-setup hidden Personal Browser fallback for MCP/CLI (excluded from `profile_limit`).
- **Performance, Widevine & Data-Safety Fixes (`PR #60` by `@xwhder`; `#52`, `#55`, `#58`, `#59`)**: Memoized i18n lookups, >500 profile pagination, Widevine `auto`/env status refresh, and fail-closed recycle restore guards.

### How Moltskin Compares

| Capability | **Moltskin (`MIT`)** | Closed-Source Anti-Detect Browsers | Stock Playwright / Puppeteer / Chrome |
| :--- | :---: | :---: | :---: |
| **Auditable Source & 100% Local Data** | Full MIT source + local SQLite WAL & OS Keychain/DPAPI | Proprietary binaries; cloud-first sync & telemetry | Open-source automation, no profile vault/proxy suite |
| **Kernel-Level Anti-Detect Patching** | 10 orthogonal C++ patches on Chromium `159` (`39/39` probes) | Closed kernel forks or JS overrides (unverifiable) | Stock Chrome (`webdriver`, `Runtime.enable`, font/WebGL leaks) |
| **Hardware Pool & Font Differentiation** | `11,474` dual-OS coherent pool (no-replacement) + `300+` seeded fonts | Varies by vendor; often opaque or repetitive presets | Single host machine fingerprint across all tabs |
| **AI Agent & MCP Control** | Built-in `64`-tool MCP, `moltskin-browser` CLI & `auto` fast/human engine | Limited REST/RPA; no native zero-`Runtime.enable` MCP | Requires custom stealth plugins & manual humanization |
| **Bulk Migration & Idempotency** | Up to `2,000` rows/batch, `external_id` safe retry, global random template | Often gated behind paid team/enterprise tiers | DIY scripting required |
| **Licensing & Cost** | **Free & MIT Open-Source** (unlimited local profiles) | Per-profile / per-seat monthly SaaS subscription | Free automation library |

> **Project Stage, Intended Use & Built-In Safeguards (`Beta`)**: Moltskin is designed for **authorized multi-region brand/store management, agency client workspace isolation, localization QA, privacy isolation, and sandboxed AI agent workflows**. It ships with **default human-approval gates** before publish/submit actions, **zero built-in CAPTCHA solving or bypasses**, **optional** local credential storage (you can keep using 1Password / hardware keys), and **zero cloud telemetry**. Users are responsible for complying with local laws and target platform Terms of Service. Moltskin has not yet undergone an independent third-party security audit; see [chromium/fingerprint-coverage.md](chromium/fingerprint-coverage.md), [chromium/UPSTREAM_SLA.md](chromium/UPSTREAM_SLA.md), and [SECURITY.md](SECURITY.md).

## MCP & CDP for AI Agents & Developers

> **Recommended install for `v1.0.16`**: Use the [Desktop App installers below](#downloads-v1016) or [install from source](#option-4-run-from-source-macos--windows--linux). *(The standalone PyPI package is currently paused at `1.0.4`.)*

Use Moltskin directly as a **profile-isolated stealth Chromium backend** for coding agents and browser automation from a local source checkout (first run auto-downloads & SHA-256 verifies the prebuilt Chromium `159` kernel; no desktop UI required for CDP):

- **Auto Dual-Mode Agent Control (`--mode auto` · `fast` / `human`)**: Shared across both the built-in Side Agent and external Agents (`moltskin-browser` CLI / MCP / SDK) — runs normal tasks & forms in **`fast` mode** (`119 ms` headless / `152 ms` headed 25-round form median; `284 ms` / `328 ms` with `140 ms` async wait vs `~455 ms` on `ego-browser 0.6.4.33`; 4-window parallel snapshot `12 ms`) while automatically engaging **`human` biometric trajectories & keystroke cadence** on social media and high-risk commerce/payment/login pages. See the [reproducible benchmark](#reproducible-external-ai-agent-control-benchmark-moltskin-browser-vs-ego-lite).
- **Install from Source (registers `moltskin`, `moltskin-browser` & `moltskin-mcp`)**:
  ```bash
  git clone https://github.com/yushui2022/Moltskin-Browser.git
  cd Moltskin-Browser
  uv venv .venv --python 3.12
  uv pip install --python .venv/bin/python -r requirements.txt
  uv pip install --python .venv/bin/python -e . --no-deps
  ```
- **Claude Code / Codex / Cursor via MCP** *(isolated cookies, per-profile proxy & zero-`Runtime.enable` page control)*:
  ```bash
  claude mcp add moltskin -- "$(pwd)/.venv/bin/moltskin-mcp"
  # Or point Codex (~/.codex/config.toml) / Cursor (mcp.json) at `/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp`
  ```
- **Playwright / `browser-use` / Stagehand via CDP** *(3 lines, zero daemon required)*:
  ```python
  from moltskin import launch_browser

  with launch_browser(profile="us-demo-1", proxy="socks5://user:pass@host:port") as browser:
      print(browser.cdp_url)   # Plug straight into Playwright, browser-use, Stagehand, or CDP
  ```
  > **Stealth Note**: Patch `0010` includes Blink/V8 Inspector `Runtime.enable` stealth (suppressing `Error.prepareStackTrace` side-effect leaks during `Runtime.enable` console replay, `console.*(new Error())`, and exception serialization) for stock Playwright / Puppeteer / `browser-use` clients on freshly built `159` kernels. For zero-`Runtime.enable` automation even without attaching a V8 debugger session, use Moltskin's own [`moltskin-browser` CLI](#1-one-click-skill--batch-cli-moltskin-browser--recommended) or [`moltskin-mcp`](#2-mcp-server-moltskin-mcp), which operate via `Page.createIsolatedWorld`.

> Looking for the visual multi-account desktop workspace, proxy pool, and built-in AI Control Center? Download the desktop app right below.

## Downloads (`v1.0.16`)

Desktop builds ship with Chromium `159.0.8154.59` bundled out of the box across **macOS Apple Silicon (`arm64`)**, **Windows (`x64`)**, and **Linux (`x86_64`)**.

### Desktop App (`v1.0.16` · Chromium `159.0.8154.59` Built-In)

| Platform | Package | Direct Download | Notes & Checksums |
| :--- | :--- | :--- | :--- |
| **macOS (`arm64`)** | Apple Silicon `.dmg` (`v1.0.16`) | [`Moltskin-1.0.16-macOS-arm64.dmg`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-macOS-arm64.dmg) | Pure Open-Core · Developer ID signed & Apple-notarized (**rebuilt `39/39` Chromium `159` `v116` kernel** · V8 console-preview suppression, cross-OS CSS `ActiveText`, multimodal Side Agent vision + `screenshot_page`, Open-Core plugins & table/pager upgrades) · [`.sha256`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-macOS-arm64.dmg.sha256) |
| **Windows (`x64`)** | Installer `.exe` (`v1.0.15`) | [`Moltskin-1.0.15-Setup-x64.exe`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/Moltskin-1.0.15-Setup-x64.exe) | Windows 10/11 Inno Setup 6 installer (`38/38` C++ capabilities · Widevine CDM · Windows `tzdata` timezone fix · Moltskin window/taskbar icon · kernel `v115` · `v1.0.16` Windows build pending) · [`SHA256SUMS.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/SHA256SUMS.txt) |
| **Windows (`x64`)** | Portable `.zip` (`v1.0.15`) | [`Moltskin-1.0.15-Windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/Moltskin-1.0.15-Windows-x64.zip) | Extract to ASCII path & run `Moltskin.exe` (`38/38` C++ capabilities · Widevine CDM · Windows `tzdata` timezone fix · Moltskin window/taskbar icon · kernel `v115` · `v1.0.16` Windows build pending) · [`SHA256SUMS.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/SHA256SUMS.txt) |
| **Linux (`x86_64`)** | Ubuntu / Debian `.deb` (`v1.0.8`) | [`Moltskin-1.0.8-Linux-x64.deb`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.deb) | Self-contained CPython 3.12 + Chromium `159` + AppArmor sandbox (`v1.0.16` pending Linux rebuild) · [`SHA256SUMS-linux.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/SHA256SUMS-linux.txt) |
| **Linux (`x86_64`)** | Portable `.tar.gz` (`v1.0.8`) | [`Moltskin-1.0.8-Linux-x64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.tar.gz) | Extract & run `./moltskin` (`v1.0.16` pending Linux rebuild) · [`SHA256SUMS-linux.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/SHA256SUMS-linux.txt) |

### Standalone Chromium Kernels ([`chromium-kernels`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/chromium-kernels))

**Current Stable `159` is the single actively maintained primary kernel line** (built & updated for macOS arm64 and Windows x64). Older `158` / `156` milestones remain archived for one-click download in **Settings → Kernel Manager** on an **on-demand / archived** basis rather than rebuilt on every release (manifest: [`chromium/kernels_catalog.json`](chromium/kernels_catalog.json)):

| Chromium Kernel | Maintenance Status | macOS (`arm64`) | Windows (`x64`) |
| :--- | :--- | :--- | :--- |
| **`159.0.8154.59`** | **Current Stable · Primary Active Line** *(Default)* | [`macos-arm64-v116.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-159.0.8154.59-macos-arm64-v116.tar.gz) (`186 MB`, `39/39`) | [`windows-x64-v115.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-159.0.8154.59-windows-x64-v115.zip) (`202 MB`) |
| **`158.0.8127.88`** | **Archived · On-Demand Only** *(N-1)* | [`macos-arm64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-158.0.8127.88-macos-arm64.tar.gz) (`184 MB`) | [`windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-158.0.8127.88-windows-x64.zip) (`199 MB`) |
| **`156.0.8078.129`** | **Archived · On-Demand Only** *(ES)* | [`macos-arm64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-156.0.8078.129-macos-arm64.tar.gz) (`178 MB`) | [`windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-156.0.8078.129-windows-x64.zip) (`193 MB`) |

### Platform Maturity & Verification Matrix

| Platform | Current Release Status | Kernel & Distribution | Verification Scope |
| :--- | :--- | :--- | :--- |
| **macOS (`arm64`)** | **Beta (`v1.0.16`)** | Primary 10-patch Chromium `159` (`v116` + V8 stealth; `158`/`156` archived) · Developer ID signed & Apple-notarized `.dmg` | Local native compile + `39/39` C++ capability probe + live mature-site audit (`rebrowser` 0 red/0 yellow, Sannysoft `31/0`, BotD `false`, AreYouABot `You are human!`, CreepJS `0% headless / 0% stealth`, BrowserLeaks WebRTC `No Leak`) + 4-path Playwright `connect_over_cdp` audit + multimodal Side Agent & UI Playwright `58/58` on [v1.0.16](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.16) |
| **Windows (`x64`)** | **Beta (`v1.0.15`)** | Primary 10-patch Chromium `159` (`158`/`156` archived) · Inno Setup `.exe` & Portable `.zip` (unsigned; Azure Trusted Signing ready) | Rebuilt Windows `159` kernel (`v115`) + `38/38` C++ capability probe + Widevine CDM + `tzdata` timezone fix + Moltskin window/taskbar icon published to [`v1.0.15`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.15) with `SHA256SUMS.txt` |
| **Linux (`x86_64`)** | **Beta (`v1.0.8`)** | Primary 10-patch Chromium `159.0.8154.59` · Ubuntu/Debian `.deb` & Portable `.tar.gz` (plus source build via `chromium/build_linux.py`) | Native Ubuntu 24.04 x86_64 compile + `37/37` C++ capability probe + real desktop & Xvfb verification published to [`v1.0.8`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.8) with `SHA256SUMS-linux.txt` |

### Core vs. Experimental Scope

To keep maintenance sustainable and reliability high, Moltskin explicitly separates **Core** capabilities from **Experimental / Community** extensions:

| Tier | Scope | Support Policy |
| :--- | :--- | :--- |
| **Core (First-Class)** | 10-patch Chromium `159` (primary line; `158`/`156` archived on demand), isolated profiles/proxies/cookies/vault, fail-closed updater & portable backups, Scoped API Tokens + Per-Profile ACL, and the **15 Core MCP/CLI browser primitives** (`list/create/launch/stop_profile`, `assign_profile_proxy`, `navigate/snapshot/click/fill/hover/scroll/press_key/upload/screenshot/wait_for_page`). | Actively maintained, regression-tested, priority bug fixes. |
| **Experimental / Community** | Site-specific DOM adapters (`moltskin/site_adapters/` for X/TikTok/IG/etc.), vertical workspaces (Social Ops, E-Commerce, Scraper), pluggable Open-Core extensions (`extensions_loader.py`), and extra high-level MCP wrappers. | Best-effort, no SLA; AI Agents can drive any site directly via generic `snapshot_page` + `click`/`fill`/`upload` without depending on site DOM adapters. PRs welcome. |
| **Docs & Signing** | Official docs maintained in **English** & **简体中文**; Windows Authenticode signing guide & CI hooks ready in [docs/windows-code-signing.md](docs/windows-code-signing.md). | Prevents stale translation drift and prepares SmartScreen-free Windows releases. |

---

## Core 1: Patched Chromium `159.0.8154.59` Kernel

Every profile launches in an isolated OS process with its own `user_data_dir`, backed by **10 orthogonal C++ subsystem patches (`0001`–`0010`)** pinned to upstream Chromium `159.0.8154.59` (`feb46ee808abee961e9321277b70b55697d3f8ad`, verifiable via `chromium/verify_upstream.py`). Each upstream Chromium source file is touched by at most one patch.

| Patch | Subsystem | C++ Implementation Scope |
| :--- | :--- | :--- |
| `0001` | **Switches & Shared Flags** | Centralizes Moltskin CLI switches, renderer process propagation, and shared `moltskin_*.h` headers across `chrome/`, `content/`, and `blink/`. |
| `0002` | **OS Shell & Workbench UI** | Native macOS dual-app Dock badges, instant macOS process quit when closing the last profile window (`105–206 ms`), panel shortcut URL handling, and workbench toolbar button integration. |
| `0003` | **Canvas & ClientRects** | Deterministic `±1` edge-aware pixel perturbation across 2D, OffscreenCanvas, and Blob export paths (preserving solid fills) plus `float32` fractional `ClientRects`/`TextMetrics` perturbation. |
| `0004` | **WebAudio** | Deterministic sub-audible perturbation across `OfflineAudioContext`, `decodeAudioData`, `AnalyserNode`, and destination channel count while keeping silent frames at exact zero. |
| `0005` | **WebGL1/2 & WebGPU** | Generation-split WebGL1/2 hardware profiles (`macos-apple` M1–M5 families, `windows-intel`, `windows-nvidia`, `windows-amd` across 14 mainstream GPUs, `linux-mesa`), family-specific extension allowlists, WebGPU `adapter.info`, and Windows-only symbol-preserving D3D11 HLSL `WEBGL_debug_shaders` output. |
| `0006` | **Font Filtering** | Multi-OS factory baseline + deterministic per-profile optional font differentiation (`macOS 300+129`, `Windows 92+210`, `Linux 34+21`) in Blink and the browser font access manager, blocking host user-installed font leaks while preserving natural `313–331` macOS font counts and unique per-window font hashes. |
| `0007` | **Geolocation, WebRTC & Network** | Per-profile GeoIP coordinate jitter; WebRTC IPv4 virtual `srflx` synthesis synchronized across `onicecandidate`, multi-`m=` SDP, and `getStats()` with native `"I"`+8-char base62 stat IDs, desktop `network-cost` (`10`/`50`) & `network_type` (`ethernet`/`wifi`), and seed-derived RFC 5245 priorities + IPv6 relay enforcement; media capture policy and loopback port-scan protection. |
| `0008` | **Navigator, UA-CH & Screen** | Desktop hardware/screen presets, high-entropy `Sec-CH-UA` metadata alignment (removing `kUACHOverrideBlank` and `HeadlessChrome`), `hardwareConcurrency`/`deviceMemory`/quota consistency, and mobile viewport/touch emulation. |
| `0009` | **Locale, Timezone & Speech** | Per-window `Accept-Language`, Blink/ICU locale, per-profile Windows ICU `TZ` override, and default `SpeechSynthesis` voice alignment. |
| `0010` | **CDP & Automation Stealth** | 551-line, 7-file Blink/Content patch disabling `EnableAutomationControlled` (`navigator.webdriver === false` in Window & Workers) and providing side-effect-free `Error` mirroring in Blink/V8 Inspector so `Runtime.enable` console replay, live `console.*(new Error())`, and exception/promise reporting trigger zero `Error.prepareStackTrace`, `stack`, or prototype `name` getter leaks for stock Playwright/Puppeteer/browser-use clients. Moltskin's native `moltskin-browser` CLI / MCP additionally avoids `Runtime.enable` entirely via `Page.createIsolatedWorld`. |

> **Host-OS & Mobile Fidelity Note**: Same-host OS presets (`macOS` on macOS, `Windows` on Windows, `Linux` on Linux) are enabled by default and recommended whenever consistency matters, because GPU rasterization and font glyph metrics run on the host OS. Cross-OS presets align JS/HTTP Client Hints, WebGL parameters, and CSS font visibility as a compatibility layer. Mobile/iOS presets emulate viewport, UA-CH, and touch events on Chromium Blink + BoringSSL — they are intended for mobile layout/touch workflows and do **not** replicate native Safari/WebKit TLS or JS engine characteristics. Details: [chromium/README.md](chromium/README.md) · [chromium/fingerprint-coverage.md](chromium/fingerprint-coverage.md).

### Observed Public Detector Snapshot (`2026-12-06`, macOS arm64, Chromium `159.0.8154.59`)

Point-in-time observation on a same-OS macOS profile with IP-aligned timezone (`Asia/Tokyo`) + Canvas/Audio noise enabled — reproduce independently on your own machine and proxy via `python3 scripts/verify_moltskin.py` (full report: [docs/fingerprint-verification-report.md](docs/fingerprint-verification-report.md)):

| BrowserScan — `100%` Authenticity · `Bot Detection: No` | CreepJS — `0% Headless` · `0% Stealth` · `Worker Parity` |
| :---: | :---: |
| <img src="docs/screenshots/browserscan-159.png" alt="BrowserScan 100% on Moltskin Chromium 159"> | <img src="docs/screenshots/creepjs-159.png" alt="CreepJS 0% headless 0% stealth on Moltskin Chromium 159"> |

#### Multi-Window Font Differentiation (`v1.0.9` · Patch `0006` Live BrowserScan Verification)

Two simultaneous macOS profiles with `local_fonts=restricted` both reach **`100%` Authenticity** while exposing distinct, natural stock+optional font subsets (`331` fonts / hash `64373AF4` vs. `320` fonts / hash `ECF97673`) and blocking private host-installed fonts:

<p align="center">
  <img src="docs/screenshots/verify-issue16-fonts-comparison.png" width="100%" alt="BrowserScan 100% multi-window font differentiation: 331 fonts vs 320 fonts with distinct hashes">
</p>

<details>
<summary><strong>More Live Verification Evidence (v1.0.9 Hardware Pool, Global Random Template, Zero-Collision Batch &amp; WebGL/Locale Alignment)</strong></summary>

| Apple M5 WebGL & WebGPU All-Green (`BrowserScan 100%`) | Automatic Exit-IP Language & Timezone Alignment |
| :---: | :---: |
| <img src="docs/screenshots/verify-issue15-apple-m5-browserscan.png" alt="Apple M5 WebGL all-green on BrowserScan"> | <img src="docs/screenshots/verify-issue14-ip-locale-browserscan.png" alt="Automatic exit-IP locale and timezone alignment"> |

| Global Profile Defaults (Coherent Random Hardware Strategy) | 567-Profile Bulk Import (`0` Hardware Collisions) |
| :---: | :---: |
| <img src="docs/screenshots/verify-issue22-settings-random-template.png" alt="Global profile defaults with coherent random hardware strategy"> | <img src="docs/screenshots/verify-issue20-567-zero-collisions.png" alt="567 macOS profiles created with 0 hardware collisions"> |

</details>

#### Commercial Risk Control: 4-Layer Boundary & Reproducible Verification

Commercial WAFs and platform risk engines (Cloudflare, Akamai, DataDome, social & e-commerce anti-fraud models) do not evaluate a browser fingerprint alone — they score four distinct layers. Instead of marketing unverifiable *"100% bypass"* claims, Moltskin makes every software-controllable layer **open, auditable, and reproducible** on your own hardware:

| Risk Evaluation Layer | Owner | What Moltskin Ships & Quantitatively Verifies |
| :--- | :---: | :--- |
| **1. Protocol & Kernel Coherence**<br/>TLS/JA3/H2/H3, cross-API & Worker fingerprint, CDP leak suppression | **Browser Kernel** | Genuine Chromium `159` BoringSSL stack + 10 C++ patches (`0001`–`0010`), `39/39` native capability probes, `20/20` multi-surface & Window ↔ Worker parity (`benchmark_fingerprint.py`), and `16/16` `rebrowser-bot-detector` zero-`Runtime.enable`-leak stealth. |
| **2. Input & Behavioral Telemetry**<br/>`isTrusted` events, pointer dynamics, typing rhythm, scroll cadence | **Control Engine** | Adaptive `--mode auto` automatically engages biomechanical `human` telemetry on social & high-risk login/checkout/e-commerce domains (`6/6` behavioral audit in `benchmark_behavioral.py`: Fitts's law + cubic Bézier arcs, 2D Gaussian hitbox dispersion, bigram cadence, inertial scrolling). |
| **3. Session Isolation & Risk Escalation**<br/>Profile boundaries, cooldowns, safe failure handling | **Control Plane** | Isolated `user_data_dir`, Cookie, and proxy stacks per window with exit-IP timezone/language alignment; fail-fast pause on login walls, rate limits, or CAPTCHAs with diagnostic tab snapshots and 1-click foreground human handoff (zero built-in CAPTCHA solving or bypasses). |
| **4. IP Reputation & Account Trust**<br/>Residential IP purity, ASN score, account age, real-time platform rules | **User Environment** | Outside any browser engine's scope (open-source or commercial). Clean residential/ISP proxies, healthy account warm-up, and compliant operational cadence determine real-world stability alongside Layers 1–3. |

---

## Core 2: Local-First Control Plane & Automation

All profile metadata, encrypted credentials, Cookies, and optional AI session histories remain on your local machine (`SQLite WAL` under `data/`).

```mermaid
flowchart TB
    subgraph UI["Desktop Control Panel (Zero-Build Web UI)"]
        direction LR
        Panel["Profile, Proxy & Cookie Manager<br/>Vault · TOTP · Window Synchronizer"]
        Viewport["Embedded WebSocket Screencast<br/>2x2 Grid & Interactive Takeover"]
        AgentUI["Optional Multi-Window LLM Assistant<br/>Approval / Auto / Solo Modes"]
    end

    subgraph Core["Local Daemon · FastAPI on 127.0.0.1 (22 Modular APIRouters)"]
        direction LR
        Security["Host Allowlist · Origin Check<br/>Constant-Time Bearer Auth"]
        CDP["Python CDP Layer (cdp.py)<br/>Isolated World · Input Simulation"]
        Proxy["In-Process ProxyBridge (127.0.0.1)<br/>Fernet + Keychain / DPAPI Secrets"]
    end

    subgraph Kernel["Isolated Browser Processes · Moltskin Chromium (159.0.8154.59)"]
        direction LR
        P1["Profile 1 · Isolated user_data_dir"]
        P2["Profile 2 · Isolated user_data_dir"]
        P3["Profile N · Isolated user_data_dir"]
    end

    UI <-->|"HTTP / SSE / Binary WS"| Core
    Core <-->|"Private DevToolsActivePort (127.0.0.1)"| Kernel
```

### Key Architectural Details (C++ vs Python Boundaries)

- **Python CDP Control Layer (`moltskin/services/core/cdp.py`)**: Connects to each profile's local `DevToolsActivePort` without calling `Runtime.enable`, `Debugger.enable`, or `Console.enable`; runs DOM snapshots in `Page.createIsolatedWorld` and dispatches native Chromium `isTrusted: true` mouse, wheel, and keyboard events via CDP's `Input` domain (segmented trajectories and inter-key delays are computed in Python `humanize.py`, keeping the C++ patch surface minimal, while all network traffic uses Chromium 159's native BoringSSL / HTTP/2 / HTTP/3 QUIC TLS stack).
- **Local `ProxyBridge` & Fail-Closed OS Key Protection (`secret_store.py`)**: Proxy passwords, vault passwords, and TOTP secrets are encrypted with `Fernet`, with master keys stored via **macOS Keychain** or **Windows DPAPI** (`MOLTSKIN_KEY_BACKEND=auto`). When macOS Keychain is locked or access is denied, Moltskin **fails closed** with an actionable prompt instead of silently downgrading to a plaintext key file. Upstream proxy authentication runs through an in-process `127.0.0.1` loopback bridge so proxy passwords never appear in Chromium CLI arguments.
- **Fast Non-Blocking Startup & 2,000-Row Idempotent Migration (`geoip.py`, `table_import.py`, `profile_defaults.py`)**: Direct-IP timezone/language alignment races parallel GeoIP providers with stale-while-revalidate (`122–249 ms`, or disable completely via `direct_ip_probe_enabled` in Settings for zero-wait offline launches). Bulk migration supports up to `2,000` profiles per batch (Excel / CSV / JSON / AdsPower / BitBrowser) with per-row `BEGIN IMMEDIATE` transactions, `external_id` unique-index idempotent retries, and global template inheritance (`manual` / `random_auto` / `random_macos` / `random_windows`).
- **Loopback API Hardening & Strict CSP (`security.py`, `main.py`)**: Enforces a loopback `Host` allowlist (anti-DNS-rebinding), blocks cross-site `Origin` headers, verifies Bearer tokens with `hmac.compare_digest` (readable by same-user local processes, standard for local desktop daemons), and serves the modularized panel `/` with `Content-Security-Policy: script-src 'self'` (zero inline scripts), `X-Frame-Options: DENY`, and `Cache-Control: no-store`.
- **AI Control Center Data Boundary**: Local-first applies to browser profiles, cookies, vault storage, and execution. When you configure a **remote cloud LLM API** (DeepSeek / OpenAI / Claude), chat context and page snapshots are sent to that user-configured provider; raw 6-digit TOTP codes are blocked from cloud LLM tool responses and injected locally only into domain-verified login tabs (`autofill_login` enforces a strict hostname allowlist), with prompt-injection boundaries in the system prompt. For 100% offline inference, point the AI Control Center to a local model (e.g., Ollama / LM Studio on `127.0.0.1`).
- **Background Screencast Viewport (`live_view.py`)**: Streams JPEG frames and forwards mouse/wheel/keyboard/IME events over a local binary WebSocket so multiple windows can be monitored or controlled inside the panel without pulling OS windows to the foreground.

<p align="center">
  <img src="docs/screenshots/live-multi-window-demo.gif" width="100%" alt="Multi-window control and live embedded viewport demo">
</p>

### Built-In Workspace Modules *(Experimental)*

> **Maintenance Note**: Vertical workspaces (Social Ops, E-Commerce, Scraper) are classified as **Experimental / Community-Maintained**. Core maintenance prioritizes the patched Chromium `159` kernel, profile/proxy/credential isolation, generic Agent/MCP browser primitives, and the Open-Core extension loader.

Beyond core profile and kernel management, the local panel includes modular workspaces:
- **Open-Core Extension Loader ([Architecture](docs/ARCHITECTURE.md#open-core-extension-mechanism))**: Mounts external FastAPI routers, lifespan hooks, sidebar groups, page partials, and scoped `/ext/{id}/` CSS/JS assets cleanly via `<app_root>/extensions/`, `MOLTSKIN_EXTENSION_DIRS`, or Python `moltskin.extensions` entry points without modifying core files.
- **Bulk Table Import & Global Profile Templates**: One-click migration of up to `2,000` profiles from Excel, CSV, JSON, AdsPower, or BitBrowser with `external_id` deduplication, plus a global default template supporting coherent zero-collision random hardware across Single Create, Batch Create, and Table Import.
- **Proxy Pool & Parser**: Parses standard proxy strings and vendor `curl` snippets (Decodo, Oxylabs, Bright Data, etc.), checks latency/exit IP, and aligns profile timezone/locale to the proxy exit.
- **Local Credential Vault & TOTP**: Encrypted per-profile credentials, 6-digit TOTP generation, and optional form autofill.
- **Window Tiling & Synchronizer**: Grid/horizontal/cascade window arrangement and master-to-follower click/scroll/URL broadcast.
- **Optional Multi-Window LLM Orchestrator**: Works with OpenAI-compatible APIs (DeepSeek, OpenAI, Claude-compatible gateways, local models) with per-window SQLite memory isolation and configurable human-approval gates.
- **Cookies, Extensions, Schedules & Memory Pool**: Cookie import/export/copy, local extension packaging, scheduled tasks, and idle-window hibernation.

<details>
<summary><strong>Screenshots of Built-In Panel Views</strong></summary>

| Profile Configuration & Presets | Multi-Window Synchronizer |
| :---: | :---: |
| <img src="docs/screenshots/create-profile.png" alt="Profile configuration"> | <img src="docs/screenshots/synchronizer.png" alt="Window synchronizer"> |

| Local Credential Vault & TOTP | Proxy Pool & Vendor Command Parser |
| :---: | :---: |
| <img src="docs/screenshots/social-vault.png" alt="Credential vault"> | <img src="docs/screenshots/proxies.png" alt="Proxy pool"> |

</details>

---

## External AI Agents (`Antigravity` · `Claude Code` · `Codex / GPT` · `Cursor`), MCP & Python SDK

Moltskin works seamlessly with both **external coding agents** and **built-in multi-window AI models (Claude, GPT, DeepSeek, or any OpenAI-compatible API)**:

### 1. One-Click Skill & Batch CLI (`moltskin-browser`) — Recommended

Drive isolated Moltskin profiles directly from **Google Antigravity**, **Claude Code**, **OpenAI Codex (GPT)**, or **Cursor** via [`moltskin-browser`](moltskin/browser_cli.py) and [`skills/moltskin-browser/SKILL.md`](skills/moltskin-browser/SKILL.md):

- **One-click install in Desktop UI**: Open **Settings → External AI Agent Integration** to install `~/.local/bin/moltskin-browser` and register the `moltskin-browser` skill for Antigravity, Claude Code, Codex (GPT), and Cursor.
- **Or install via CLI**:
  ```bash
  uv run python -m moltskin.browser_cli install-skills
  ```
- **Experimental / Community-Maintained Site CLI Adapters (`moltskin-browser site`, new adapters paused — PRs welcome)**: Existing adapters (GitHub, HN, Reddit, YouTube, Amazon, X, TikTok, Instagram, LinkedIn, Douyin, Facebook, Threads) are **experimental and community-maintained** with no SLA. Because AI Agents can drive any website directly via generic `snapshot_page` + `click` / `fill` / `upload` primitives, we have paused adding new DOM adapters; existing ones automatically fall back to generic page snapshots on DOM changes and support hot-patching via `~/.moltskin/adapters/*.py` (see [Site Adapters & Resilience](docs/SITE_ADAPTERS.md) & [CLI Command Reference](docs/cli-reference.md)):
  ```bash
  moltskin-browser site youtube search "AI agent" --limit 5 --format table
  moltskin-browser site hn top --limit 8 --format table
  moltskin-browser site amazon product B09B8V1LZ3
  moltskin-browser site list --format md
  ```
- **Auto Dual-Mode Input (`auto` · `fast` · `human`) — Fast on Normal Tasks, Biometric on Social & High-Risk Sites**: Both the dashboard Side Agent and external Agents (`moltskin-browser`, `moltskin-mcp`, Python SDK, HTTP API) share the same underlying CDP input engine (`input_ops.py` + `input_mode.py`). Under the default `--mode auto`, normal web tasks, docs, forms, and local QA automatically run in low-latency **`fast` mode** (direct CDP events preserving `mousemove → mousedown → mouseup → click` ordering, hover-popup dialog safety, and zero artificial pauses), while social media platforms (X, TikTok, Instagram, Xiaohongshu, Douyin, YouTube, LinkedIn, Reddit, etc.) and high-risk commerce/payment/login pages (Amazon, Shopee, Shopify, PayPal, Stripe, `/login`, `/checkout`, `/2fa`) automatically engage **`human` biometric mode** (Fitts/Bézier mouse trajectories, Gaussian hitbox jitter, digraph typing cadence, inertial wheel scrolling, and randomized pacing). Override anytime via `--fast`, `--human`, `--mode auto|fast|human`, or `set_input_mode(...)` inside a script.
- **Token-efficient batch execution**: Run multi-step navigation, compact `@N` / `loc=` snapshots (`scope="viewport"` for long pages), event-driven `wait_for(..., state="visible|attached|hidden")`, and `wait_for_human()` 2FA handoffs in a single heredoc without conflicting with Moltskin's built-in AI Control Center:
  ```bash
  # Default --mode auto: fast on normal pages, biometric on social/high-risk platforms
  moltskin-browser run <<'EOF'
  use_profile("YouTube · Channel")
  open_or_reuse_tab("https://www.youtube.com")
  log(snapshot_text(scope="viewport", max_elements=12))
  EOF

  # Force maximum speed everywhere (disables both pacing & biometric delays):
  moltskin-browser run --fast -p "qa-sandbox" -c 'open_or_reuse_tab("https://example.com"); log(snapshot_text())'
  ```
- **Live Agent Badges in Console**: Calls automatically identify the active agent (`Antigravity`, `Claude`, `Codex`, `Cursor`) and display its live icon badge beside each managed window in the Moltskin dashboard.

### 2. MCP Server (`moltskin-mcp`)

Connect **Google Antigravity**, **Claude Code**, **OpenAI Codex (GPT)**, **Cursor**, or **Claude Desktop** directly via your local source install (`.venv/bin/moltskin-mcp`, after `uv pip install -e . --no-deps`) or [`mcp_server.py`](moltskin/services/core/mcp_server.py):

```bash
# Claude Code (auto-discovers running Moltskin port & api.token)
claude mcp add moltskin -- /path/to/Moltskin-Browser/.venv/bin/moltskin-mcp
```

<details>
<summary><strong>Codex / Cursor / Claude Desktop Configuration &amp; Built-In MCP Tools (64)</strong></summary>

> **Token-Budget Tip**: `moltskin-mcp` registers all 64 structured tools for plug-and-play MCP clients. For long multi-step coding-agent sessions where context window budget matters, prefer the [`moltskin-browser` CLI](#1-one-click-skill--batch-cli-moltskin-browser--recommended) (heredoc batch scripts + compact `@N` snapshots, zero upfront MCP tool-schema overhead).

#### OpenAI Codex (`~/.codex/config.toml`)
```toml
[mcp_servers.moltskin]
command = "/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp"
```

#### Cursor / Claude Desktop (`mcp.json`)
```json
{
  "mcpServers": {
    "moltskin": {
      "command": "/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp"
    }
  }
}
```

| Domain | Tools |
| :--- | :--- |
| **Profiles & Fingerprints (13)** | `list_profiles`, `get_profile`, `create_profile`, `update_profile`, `trash_profile`, `batch_profiles`, `launch_profile`, `stop_profile`, `profile_status`, `verify_profile`, `run_self_test`, `reset_fingerprint`, `engine_info` |
| **Proxy & GeoIP (8)** | `parse_proxy_text`, `test_proxy`, `get_direct_ip`, `assign_profile_proxy`, `align_profile_proxy`, `list_proxies`, `create_proxy`, `check_proxy` |
| **Page Control via CDP (16)** | `list_pages`, `new_page`, `close_page`, `navigate_page`, `navigate_history`, `wait_for_page`, `snapshot_page`, `move_mouse`, `click_page`, `hover_page`, `drag_page`, `scroll_page`, `fill_page`, `press_key`, `evaluate_page`, `screenshot_page` |
| **Credentials, Sync & Bookmarks (7)** | `get_profile_totp`, `autofill_profile_login`, `paste_as_human`, `arrange_windows`, `broadcast_windows`, `warmup_profile`, `manage_bookmarks` |
| **State, Extensions & Schedules (13)** | `get_cookies`, `set_cookies`, `copy_cookies`, `sync_profile_state`, `list_extensions`, `set_profile_extensions`, `list_schedules`, `create_schedule`, `run_schedule`, `list_groups`, `create_group`, `list_tags`, `stats` |

</details>

### 3. Drop-In Stealth Backend for Playwright, `browser-use` & Stagehand (3 Lines)

Keep your existing Python or TypeScript automation code — just swap in Moltskin's patched, proxy-isolated Chromium kernel via `client.cdp_session()` (`GET /api/v1/profiles/{id}/cdp`), with zero impact on `moltskin-browser` CLI or MCP:

```python
# Playwright (Python) — see examples/playwright_stealth.py
with client.cdp_session(profile["id"]) as cdp_url:
    browser = p.chromium.connect_over_cdp(cdp_url)
    page = browser.contexts[0].pages[0]
```

```python
# browser-use — see examples/browser_use_stealth.py
with client.cdp_session(profile["id"]) as cdp_url:
    browser = Browser(config=BrowserConfig(cdp_url=cdp_url))
    agent = Agent(task="Summarize top 3 HN posts", llm=llm, browser=browser)
```

> Also works with **Stagehand (TypeScript)** via `localBrowserLaunchOptions: { cdpUrl }` — see [`examples/stagehand_stealth.ts`](examples/stagehand_stealth.ts). Patch `0010` suppresses `Runtime.enable` `Error.prepareStackTrace` probes in the Blink/V8 Inspector for Playwright / `browser-use` / Stagehand clients; for strict zero-`Runtime.enable` sessions, Moltskin's native Isolated-World `moltskin-browser` CLI and MCP tools above never send `Runtime.enable` at all.

### Python SDK Example

```python
from moltskin.client import MoltskinClient

with MoltskinClient() as client:
    profile = client.create_profile(
        "qa-profile-01",
        os_family="macos",
        proxy_text='curl -U "user:<YOUR_PROXY_PASSWORD>" -x "proxy.example.com:10001" "https://ipinfo.io/json"',
    )
    client.launch(profile["id"])
    client.navigate_page(profile["id"], "https://example.com/")
    print(client.snapshot_page(profile["id"])["title"])
    client.stop(profile["id"])
```

---

## Maintained for Production & Automated Upstream Sync

- **Real-World Backing**: Initiated and actively maintained by the **Tech Lead at Socialydia** (a leading social media operations company), battle-tested in real multi-account operations rather than a weekend toy fork.
- **Automated Upstream Sync & Fast Incremental Builds**: Most open-source Chromium forks die from falling behind upstream security patches. Moltskin solves this structurally with:
  - **10 Orthogonal C++ Patches** (at most 1 patch per upstream file) — minimizing rebase friction across Chromium milestones;
  - **Automated Upstream Rebase Pipeline** ([`chromium/rebase_upstream.py`](chromium/rebase_upstream.py) + [`chromium/schedule_rebase.sh`](chromium/schedule_rebase.sh)) — automatically pulls new Chromium stable/security releases, replays patches, runs **fast incremental Ninja rebuilds** (reusing the compiled object tree so point-release updates build in minutes rather than hours), and runs the `39/39` C++ capability probe;
  - **Live Multi-Milestone Kernel Catalog** ([`chromium/kernels_catalog.json`](chromium/kernels_catalog.json)) — actively ships **Chromium `159` (Stable), `158` (Previous Stable), and `156` (Extended Stable)** with one-click switching in Settings.

---

## Quick Start

### Option 1: macOS Apple Silicon `.dmg` (`v1.0.16`, Apple-Notarized)
1. Download [`Moltskin-1.0.16-macOS-arm64.dmg`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-macOS-arm64.dmg) and its `.sha256` from [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.16).
2. Open the disk image and drag **`Moltskin`** into **`Applications`**.
3. Launch **`Moltskin`** from Applications (UI language can be switched under **Settings → Interface Language**).

### Option 2: Windows 10 / 11 x64 (`v1.0.15`, Installer `.exe` or Portable `.zip`)
1. Download [`Moltskin-1.0.15-Setup-x64.exe`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/Moltskin-1.0.15-Setup-x64.exe) (installer) or [`Moltskin-1.0.15-Windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/Moltskin-1.0.15-Windows-x64.zip) (portable) from [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.15) (rebuilt Chromium `159.0.8154.59` kernel with Widevine CDM support and Moltskin-branded window icons; `158` & `156` kernels can be switched in **Settings → Kernel Manager**).
2. Run the installer, or extract the `.zip` to an ASCII path without spaces and launch **`Moltskin.exe`** (keep your `data\` folder when upgrading).

### Option 3: Linux x86_64 (`v1.0.8`, Ubuntu/Debian `.deb` or Portable `.tar.gz`)
1. Download [`Moltskin-1.0.8-Linux-x64.deb`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.deb) (recommended for Ubuntu 22.04/24.04 & Debian) or [`Moltskin-1.0.8-Linux-x64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.tar.gz) (portable) from [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.8).
2. Install & launch:
   ```bash
   sudo apt install ./Moltskin-1.0.8-Linux-x64.deb
   moltskin
   ```
   *(The `.deb` automatically installs the desktop application menu icon and Ubuntu 24.04 AppArmor `userns` sandbox profile.)*

### Option 4: Run from Source (macOS / Windows / Linux)

```bash
git clone https://github.com/yushui2022/Moltskin-Browser.git
cd Moltskin-Browser

uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
# Optional: register `moltskin`, `moltskin-browser`, and `moltskin-mcp` CLI entry points:
uv pip install --python .venv/bin/python -e . --no-deps

# Point to your compiled Moltskin Chromium binary (see chromium/README.md):
export MOLTSKIN_CHROMIUM_BINARY="/path/to/Moltskin Browser.app"

# Launch the desktop panel + local daemon:
.venv/bin/python chromium/open_panel.py

# Or start the local HTTP/WebSocket service directly on http://127.0.0.1:8765:
.venv/bin/python run.py
```

---

## Verification & Reproducible Acceptance

### Independent One-Command Self-Verification (Zero Extra Dependencies)

Don't trust screenshots — verify your own installed `Moltskin.app` / `Moltskin.exe` in ~60 seconds using only Python 3.10+ stdlib (no Playwright or `pip install` required):

```bash
# Auto-detect installed Moltskin Chromium, probe 38 C++ capabilities, run dual-profile
# isolation + live Bot.SannySoft / CreepJS / BrowserScan + local API boundary checks,
# and emit verify-report.md + verify-report.json + raw screenshots:
python3 scripts/verify_moltskin.py

# Fast ~10s offline-only verification (binary probe + dual-profile isolation + API boundary):
python3 scripts/verify_moltskin.py --offline

# Test live detectors through your own residential/ISP proxy:
python3 scripts/verify_moltskin.py --proxy socks5://user:pass@host:port
```

### Reproducible External AI Agent Control Benchmark (`moltskin-browser` vs `ego-lite`)

#### 1. Repeatable 25-Round Form & Control Pipeline Benchmark (`2026-12-12`)

Measured on the same macOS arm64 machine against `ego-browser 0.6.4.33` (Chromium `158`) using the repeatable loopback fixture ([`scripts/agent_form_bench.py`](scripts/agent_form_bench.py) — full protocol in [docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md](docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md)). Each round navigates, snapshots, fills two fields, selects a `<select>` option, toggles a checkbox, clicks save, verifies `1|Case|Oslo|de|true` (catching missed inputs or duplicate clicks), then clicks a `140 ms` async details trigger and waits for the result.

> **Auto Dual-Mode Fairness Note**: Moltskin defaults to **`--mode auto`** — automatically using **`fast`** on normal forms/docs/localhost and **`human`** biometrics on social & high-risk platforms. Below shows Moltskin in `fast` mode alongside `ego-browser 0.6.4.33` and Moltskin's intentionally unaccelerated `human` biometric reference. Note that the two tools run different Chromium builds (`159` vs. `158`) and window modes; `ego-browser` remains slightly faster on isolated single-step typing/select calls, while Moltskin leads on end-to-end batch pipelines, viewport snapshots, event-driven waits, and multi-window parallelism.

| Benchmark Metric (25-Round Median unless noted) | Moltskin (`fast`) | `ego-browser 0.6.4.33` | Notes |
| :--- | :---: | :---: | :--- |
| **Form fill + select + save + verify (Headless)** | **`119 ms`** | — | Preserves `mousemove → mousedown → mouseup → click` order & hover-alert safety |
| **Full form + `140 ms` async wait (Headless)** | **`284 ms`** | `~455 ms` | ~38% faster than `ego-browser` on this fixture |
| **Form fill + select + save + verify (Headed)** | **`152 ms`** | — | Visible desktop window |
| **Full form + `140 ms` async wait (Headed)** | **`328 ms`** (`P95: 372 ms`) | `~455 ms` | ~28% faster than `ego-browser` in visible window |
| **Cross-process CLI attach + snapshot (15 rounds)** | **`175 ms`** | `360 ms` | ~2.0× faster per standalone CLI turn |
| **4-window parallel snapshot (12 rounds)** | **`12 ms`** | — | Per-window isolation verified across 4 concurrent tabs |
| **Per-action process ownership check (100 runs)** | **`0.017 ms`** (`psutil`) | — | Live PID verification on every action (keeps `ps` fallback) |
| **Removed/replaced `@ref` fail-fast** | **`48 ms`** | — | Prevents silent ref renumbering & accidental mis-clicks |
| **3,001-button page bottom viewport snapshot (12 rounds)** | **`8.5 ms`** | — | `scope="viewport"` filters visible controls before `max_elements` truncation |
| **Tab closed during `wait_for`** | **`~140 ms`** error | — | Fails fast with explicit error instead of waiting to timeout or switching tabs |
| **Biometric `human` mode reference (`--paced`, 5 rounds)** | `~5.7 s` | N/A | Intentionally preserves realistic Fitts/Bézier & digraph timings on social/high-risk sites |

Reproduce locally against any running Moltskin profile:

```bash
python -m scripts.agent_form_bench --profile bench-eval --rounds 25
python -m scripts.agent_form_bench --profile bench-eval --rounds 5 --paced
```

#### 2. 10-Task Adversarial Cross-Origin & Open-Web Observations (`2026-12-10`)

Single-machine head-to-head observations (macOS arm64, independently executed by Codex CLI across the same 10-task dual-origin fixture — **pure browser automation quality & speed only**, excluding anti-detect fingerprints, proxies, and Moltskin's `site` API shortcuts). Full protocol & local test server: [docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md](docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md) · [scripts/agent_bench_fixture.py](scripts/agent_bench_fixture.py).

| Scenario | Moltskin (`human` · Biometric) | Moltskin (`--fast`) | `ego-lite` (`0.6.4.33`) | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Multi-control form (`httpbin.org/forms/post`)** | `11.23 s` CLI (`605` snapshot chars) | **`1.93 s`** CLI (`605` chars) | `2.23 s` CLI (`1,395` chars) | Accessible `<label>` names on all controls; 2.3× more compact snapshot |
| **Long page snapshot (`news.ycombinator.com`)** | **`7,385` chars** (`4.42 s` E2E) | **`7,385` chars** (**`3.52 s`** E2E) | `36,685` / `44,429` chars (`3.67 s` E2E) | 5–6× lower snapshot context footprint; 2,000-row table snapshot: `13.6 ms` |
| **Rich text + Drag & Drop + Canvas hit** | `5.40 s` (1st-try `HIT`) | **`0.55 s`** (1st-try `HIT`) | `1.29 s` (needed scroll-settle retry) | `contenteditable` replace + pointer drag + `<canvas>` coordinate click |
| **3-tab rapid switching & state isolation** | `6.35 s` | **`1.32 s`** | `2.09 s` | Zero cross-tab input leakage or stale ref collision |
| **Cross-origin OOPIF `<iframe>` (`@N` fill / click)** | `1.61 s` / `0.83 s` | `24 ms` / **`25 ms`** | **`12 ms`** / `87 ms` | Zero JS injected into child frame (`DOM.getFrameOwner` + AX tree) |
| **Unexpected bare `alert()` / `confirm()` recovery** | `523 ms` (`UNEXPECTED_DIALOG`) | `67 ms` (`UNEXPECTED_DIALOG`) | **`60 ms`** (keeps dialog open) | Auto-dismisses unexpected dialogs; tab readable again in `15–37 ms` |
| **Slow navigation timeout -> read original page** | `23.5 ms` | `23.5 ms` | **`13.3 ms`** | Sends `Page.stopLoading` on timeout to avoid blocking subsequent calls |
| **26,000 px full-page PNG screenshot** | `445 ms` (**intact middle & bottom**) | `445 ms` (**intact middle & bottom**) | `322 ms` (truncated mid-page) | `4096×4096` compositor tile stitching without scrolling |
| **Open-web E2E task (`books.toscrape.com`)** | `28.37 s` wall (`5.81 s` CLI) | **`17.57 s`** wall (`3.89 s` CLI) | `20.11 s` wall (**`3.51 s`** CLI) | Both 100% accurate on book list, price, stock & UPC |
| **Warm single-op snapshot micro-latency** | `10.05 ms` | `10.05 ms` | **`1.91 ms`** | Short-lived loopback CDP vs persistent Node daemon |

**Known remaining gaps vs `ego-lite`**: (1) warm single-op micro-latency (`~10 ms` vs `~2 ms`, amortized in heredoc batches), (2) multi-level nested cross-origin iframes (direct OOPIFs supported), and (3) native Chromium window floating AI cursor label + click-to-takeover (`TaskSpace` UX).

### Developer CI & Native Acceptance Suite

```bash
# Offline lint, byte-compile & unit tests (matches GitHub Actions CI):
uv tool run ruff check --select E9,F chromium moltskin tests
uv run python -m compileall -q chromium moltskin tests
MOLTSKIN_CHROMIUM_BINARY=/nonexistent uv run pytest -q

# Native Chromium acceptance suite + build-manifest.json & JUnit evidence bundle:
uv run python chromium/run_native_acceptance.py \
  --binary "/path/to/Moltskin Browser.app/Contents/MacOS/Chromium" \
  --evidence-dir data/native-evidence \
  --min-capabilities 35 --min-tests 100
```

---

## Repository Layout

```text
Moltskin/
├── chromium/                 # Pinned Chromium 159.0.8154.59 build, rebase, SLA & native acceptance scripts
│   └── patches/              # 0001..0010 (10 orthogonal C++ subsystem patches, 105 Chromium files, +6,034/-89 diff lines)
├── moltskin/
│   ├── _chromium/            # Namespaced standalone kernel catalog & helpers shipped inside Python packages
│   ├── _platforms/           # Host OS process, window & directory-lock adapters (macOS / Windows / Linux)
│   ├── services/core/        # FastAPI core, ProxyBridge, Fernet/OS secret store, Sans-I/O cdp_ops, Python CDP & MCP server (64 tools)
│   ├── services/routers/     # 22 modular FastAPI domain APIRouters
│   └── client.py             # Python SDK client
├── packages/js/              # Zero-dependency Node.js / TypeScript SDK & CLI
├── release/                  # macOS notarized DMG packager & Windows launcher/Inno Setup scripts
├── web/                      # Zero-build panel UI (index.html), 20-language i18n & start page
└── tests/                    # Offline unit/API/security tests & native Chromium regression tests
```

## Community

Moltskin warmly welcomes contributors and collaborative development via [GitHub Issues](https://github.com/yushui2022/Moltskin-Browser/issues) and Pull Requests — the project is gradually transitioning toward **community-driven development and maintenance**.

Welcome to join the **Moltskin Browser WeChat Group (`Moltskin浏览器开发群`)** to discuss fingerprint configurations, multi-account / AI agent workflows, development, and feedback (valid through **Dec 26, 2026**; if the QR code has expired, please open a [GitHub Issue](https://github.com/yushui2022/Moltskin-Browser/issues) for the latest invite):

<p align="center">
  <img src="docs/wechat-group-qr.png" width="240" alt="Moltskin Browser WeChat Group QR Code">
</p>

> **Community Guidelines**: The WeChat group is strictly for open-source technical discussion (Chromium patches, fingerprint isolation, MCP/Agent integration, and bug reports). Buying/selling accounts, advertising proxies/VPNs, peddling paid third-party repacks, or discussing abusive/unlawful usage is strictly prohibited and will result in immediate removal. Official maintainers never solicit fees via private messages.

Thanks to the [LINUX DO](https://linux.do) community for open-source discussion and feedback.

---

## License

MIT License — see [LICENSE](LICENSE), [NOTICE](NOTICE), and [TRADEMARK.md](TRADEMARK.md).

---

## Disclaimer & Compliance Notice

1. **Technical Neutrality & Lawful Use**: Moltskin is a free, MIT-licensed open-source project built for browser privacy engineering research, multi-environment QA testing, and compliant AI/automation workflows.
2. **Regulatory Compliance & No Network Services**: Do not use this software in violation of applicable local laws or regulations (including unauthorized use within Mainland China or against systems operating within Mainland China). Moltskin is a local browser environment manager and **does not include or provide any VPN, proxy, or network circumvention service**.
3. **No Warranty & User Responsibility**: Provided `"AS IS"` without warranty of any kind. Users are solely responsible for complying with applicable laws and third-party terms of service.
4. **Trademark Isolation & Unofficial Commercial Distributions**: The **MIT License** applies to the source code only and **does not grant rights to the `Moltskin` name, logo, or official endorsement** (see [TRADEMARK.md](TRADEMARK.md)). Third parties who commercially use, modify, repackage, or monetize derivatives must use their own brand name and icon, clearly disclose that their distribution is unofficial, and assume sole legal, security, and support responsibility — such third-party activities have **no affiliation** with this project or its maintainers.
5. **Official Release Channel & Binary Verification**: The sole official open-source distribution channel is [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases). Official macOS builds are Apple Developer ID signed & notarized, and desktop releases ship with `SHA-256` checksums. Do not trust unsigned, checksum-mismatched, or paid third-party repacks; maintainers do not provide support or warranty for unofficial builds.
