<div align="center">

<picture>
  <img src="docs/logo-wordmark.svg" width="290" alt="Moltskin">
</picture>

### Open-Source Anti-Detect Fingerprint Browser for Multi-Account & AI Agents

<p>
  <a href="https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.17"><img src="https://img.shields.io/badge/Release-v1.0.17-2563eb?style=flat-square" alt="Release v1.0.17"></a>
  <img src="https://img.shields.io/badge/Chromium-159.0.8154.59_(10_Orthogonal_C%2B%2B_Patches)-0f172a?style=flat-square" alt="Chromium 159.0.8154.59">
  <img src="https://img.shields.io/badge/OS-macOS_arm64_%7C_Windows_x64_%7C_Linux_x86__64-475569?style=flat-square" alt="OS">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-16a34a?style=flat-square" alt="MIT License"></a>
</p>

<p>
  <strong>English</strong> · <a href="docs/i18n/README.zh-CN.md">简体中文</a>
</p>

<p>
  <a href="#why-moltskin--v1017-highlights">Highlights</a> ·
  <a href="#downloads-v1017">Downloads</a> ·
  <a href="#visual-proof--live-demo">Visual Proof &amp; Demo</a> ·
  <a href="#ai-agents-mcp--playwright-cdp">AI Agents &amp; MCP</a> ·
  <a href="#verification-benchmarks--docs">Benchmarks &amp; Docs</a> ·
  <a href="#community">Community &amp; WeChat Group</a>
</p>

</div>

---

**Moltskin** is an open-source **anti-detect fingerprint browser** built on 10 orthogonal C++ patches for Chromium `159`. Every profile runs in a physically isolated environment with its own hardware/Canvas/WebGL/WebRTC fingerprint, dedicated cookies, and per-profile proxy — usable both as a **visual desktop multi-account browser** and as a **profile-isolated stealth Chromium for Antigravity, Claude Code, Codex, Cursor, Playwright, and `browser-use` over MCP & CDP**.

<p align="center">
  <img src="docs/screenshots/product-showcase.png" width="100%" alt="Moltskin desktop control panel and multi-profile browser workspace">
</p>

## Why Moltskin? — `v1.0.17` Highlights

| Pillar | What Ships Out of the Box |
| :--- | :--- |
| **Patched Chromium `159` Kernel (`39/39`)** | 10 orthogonal C++ patches (`0001`–`0010` + V8 console-preview suppression) — `rebrowser-bot-detector` 0 red / 0 yellow, Sannysoft `31/0`, BotD `bot: false`, AreYouABot `You are human!` (`22/22` false), CreepJS `0% Headless / 0% Stealth`, BrowserLeaks WebRTC `No Leak`, and external Widevine CDM. |
| **300+ OS Factory Fonts + Per-Window Variation** | Blocks host user-font leaks without collapsing into tiny ~50-font buckets (`macOS 300+129`, `Windows 92+210`, `Linux 34+21`) — BrowserScan reports `313–331` natural macOS fonts with unique per-profile hashes. |
| **11,474 Coherent Hardware Pool (`0` Collisions)** | `5,964` macOS Apple Silicon (`M1`–`M5 Max`) + `5,510` Windows x64 (`14` Intel/NVIDIA/AMD GPUs) using market-share weights & **sampling without replacement** (`0` collisions across 567 macOS & 1,000 Windows profiles). |
| **Global Template + 2,000-Row Safe Migration** | Configure coherent random hardware + fixed anti-detect recipe once across Single Create, Batch Create, and Table Import (Excel / CSV / JSON / AdsPower / BitBrowser) with `external_id` idempotent retries. |
| **Dual-Mode AI Control (`auto` · `fast` / `human`)** | `119–152 ms` fast form pipeline on normal pages, automatic Fitts/Bézier biometric telemetry on social & high-risk sites; multimodal Side Agent (chat images + live `screenshot_page` vision), native zero-`Runtime.enable` MCP (`64` tools), `moltskin-browser` CLI, and 3-line Playwright / `browser-use` CDP drop-in. |
| **Local-First Security & Open-Core Plugins** | Fail-closed macOS Keychain / Windows DPAPI master keys, `122–249 ms` non-blocking startup, native macOS instant quit (`105–206 ms`), and toggleable Open-Core workbench plugins (AI Multi-Account Hub, Social Ops, E-Commerce, Scraper). |

### What's New in `v1.0.17`

- **Built-In System-Proxy Relay Chaining & Saved-Credential Retest (`PR #83` co-authored with `@Yeadon8888`)**: Automatically tunnels through the OS system proxy (`HTTP` / `HTTPS` / `SOCKS5`) when overseas proxies reject direct connections — no TUN mode or extra plugins needed. Adds **Settings → Connect Proxy via System Proxy** (`auto` / `always` / `off`) + **Test System Proxy**, unified AI quota probe routing, `MOLTSKIN_SOCKS5_PREPROXY_PORT` compatibility, and saved-credential quick-proxy retesting.
- **Multiple Custom OpenAI/Anthropic-Compatible Side Agent Providers (`#71`)**: Add, name, switch, and delete multiple custom AI gateways right from Settings & the Side Agent composer, with improved non-SSE JSON, stream-error, reasoning-field, and `/v1` gateway handling.
- **AI Accounts Tab Reuse & Auto Platform Startup URLs (`PR #82` by `@Yeadon8888`)**: Selecting Muse or other platforms auto-fills startup URLs, switches accounts by reusing existing tabs without duplicate pages, and lists newly created profiles first.
- **Security, Backup, Vault & Polling Hardening (`#72`, `#73`, `#75`, `#76`, `#77`, `#78`, `#80`)**: In-process OS keyring caching, pending cookie dedup/expiry reconciliation, clean full-backup replacement + restore/launch concurrency lock, multi-account Vault keys, strict plugin API prefix guards, and adaptive low-CPU panel polling.
- **Built on Chromium `159` `v116` (`39/39`)**: Carries forward V8 console-preview stealth, multimodal Side Agent vision (`#57`), Open-Core workbench plugins, and draggable Windows table upgrades from `v1.0.16`.

<details>
<summary><strong>How Moltskin Compares (vs. Closed-Source Anti-Detect Browsers &amp; Stock Playwright)</strong></summary>

| Capability | **Moltskin (`MIT`)** | Closed-Source Anti-Detect Browsers | Stock Playwright / Puppeteer / Chrome |
| :--- | :---: | :---: | :---: |
| **Auditable Source & 100% Local Data** | Full MIT source + local SQLite WAL & OS Keychain/DPAPI | Proprietary binaries; cloud-first sync & telemetry | Open-source automation, no profile vault/proxy suite |
| **Kernel-Level Anti-Detect Patching** | 10 orthogonal C++ patches on Chromium `159` (`39/39` probes) | Closed kernel forks or JS overrides (unverifiable) | Stock Chrome (`webdriver`, `Runtime.enable`, font/WebGL leaks) |
| **Hardware Pool & Font Differentiation** | `11,474` dual-OS coherent pool (no-replacement) + `300+` seeded fonts | Varies by vendor; often opaque or repetitive presets | Single host machine fingerprint across all tabs |
| **AI Agent & MCP Control** | Built-in `64`-tool MCP, `moltskin-browser` CLI & `auto` fast/human engine | Limited REST/RPA; no native zero-`Runtime.enable` MCP | Requires custom stealth plugins & manual humanization |
| **Licensing & Cost** | **Free & MIT Open-Source** (unlimited local profiles) | Per-profile / per-seat monthly SaaS subscription | Free automation library |

</details>

> **Intended Use & Built-In Safeguards**: Built for authorized multi-region store/brand ops, agency client isolation, localization QA, privacy isolation, and sandboxed AI agents. Ships with default human-approval gates, zero built-in CAPTCHA bypasses, optional local vault, and zero cloud telemetry. See [SECURITY.md](SECURITY.md) & [docs/VERIFICATION.md](docs/VERIFICATION.md).

---

## Downloads (`v1.0.17`)

Desktop builds ship with Chromium `159.0.8154.59` bundled out of the box.

| Platform | Package | Direct Download | Notes & Checksums |
| :--- | :--- | :--- | :--- |
| **macOS (`arm64`)** | Apple Silicon `.dmg` (`v1.0.17`) | [`Moltskin-1.0.17-macOS-arm64.dmg`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.17/Moltskin-1.0.17-macOS-arm64.dmg) | Developer ID signed & Apple-notarized (**`39/39` Chromium `159` `v116` kernel** · system-proxy relay chaining, multi-custom AI providers, security & polling hardening) · [`.sha256`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.17/Moltskin-1.0.17-macOS-arm64.dmg.sha256) |
| **Windows (`x64`)** | Installer `.exe` (`v1.0.16`) | [`Moltskin-1.0.16-Setup-x64.exe`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-Setup-x64.exe) | Windows 10/11 Inno Setup 6 (`38/38` Chromium `159` `v116` · Widevine CDM · `tzdata` fix · Moltskin window/taskbar icon · bundled skills) · [`SHA256SUMS.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/SHA256SUMS.txt) |
| **Windows (`x64`)** | Portable `.zip` (`v1.0.16`) | [`Moltskin-1.0.16-Windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-Windows-x64.zip) | Portable archive — extract to ASCII path & run `Moltskin.exe` (`38/38` Chromium `159` `v116` · Widevine CDM · bundled skills) · [`SHA256SUMS.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/SHA256SUMS.txt) |
| **Linux (`x86_64`)** | Ubuntu / Debian `.deb` (`v1.0.8`) | [`Moltskin-1.0.8-Linux-x64.deb`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.deb) | Self-contained Python 3.12 + Chromium `159` + AppArmor sandbox · [`SHA256SUMS-linux.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/SHA256SUMS-linux.txt) |
| **Linux (`x86_64`)** | Portable `.tar.gz` (`v1.0.8`) | [`Moltskin-1.0.8-Linux-x64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.tar.gz) | Portable archive — extract & run `./moltskin` · [`SHA256SUMS-linux.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/SHA256SUMS-linux.txt) |

<details>
<summary><strong>Standalone Chromium Kernels (<code>159</code> / <code>158</code> / <code>156</code>) &amp; Run from Source</strong></summary>

#### Standalone Kernels ([`chromium-kernels`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/chromium-kernels) · [`chromium/kernels_catalog.json`](chromium/kernels_catalog.json))

| Chromium Kernel | Status | macOS (`arm64`) | Windows (`x64`) |
| :--- | :--- | :--- | :--- |
| **`159.0.8154.59`** | **Current Stable · Primary** | [`macos-arm64-v116.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-159.0.8154.59-macos-arm64-v116.tar.gz) (`186 MB`, `39/39`) | [`windows-x64-v116.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-159.0.8154.59-windows-x64-v116.zip) (`202 MB`) |
| **`158.0.8127.88`** | Archived · On-Demand (`N-1`) | [`macos-arm64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-158.0.8127.88-macos-arm64.tar.gz) (`184 MB`) | [`windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-158.0.8127.88-windows-x64.zip) (`199 MB`) |
| **`156.0.8078.129`** | Archived · On-Demand (`ES`) | [`macos-arm64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-156.0.8078.129-macos-arm64.tar.gz) (`178 MB`) | [`windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-156.0.8078.129-windows-x64.zip) (`193 MB`) |

#### Run from Source (macOS / Windows / Linux)

```bash
git clone https://github.com/yushui2022/Moltskin-Browser.git && cd Moltskin-Browser
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
uv pip install --python .venv/bin/python -e . --no-deps   # registers moltskin, moltskin-browser, moltskin-mcp

.venv/bin/python chromium/open_panel.py   # Desktop panel + local daemon (or `.venv/bin/python run.py`)
```

</details>

---

## Visual Proof & Live Demo

### Kernel-Level Fingerprint Isolation (`10` C++ Patches · `39/39` Probes)

Same-OS macOS profile on Chromium `159.0.8154.59` — full C++ patch breakdown in [chromium/README.md](chromium/README.md) and [chromium/fingerprint-coverage.md](chromium/fingerprint-coverage.md), reproducible on your own machine via `python3 scripts/verify_moltskin.py`:

| BrowserScan — `100%` Authenticity · `Bot Detection: No` | CreepJS — `0% Headless` · `0% Stealth` · `Worker Parity` |
| :---: | :---: |
| <img src="docs/screenshots/browserscan-159.png" alt="BrowserScan 100% on Moltskin Chromium 159"> | <img src="docs/screenshots/creepjs-159.png" alt="CreepJS 0% headless 0% stealth on Moltskin Chromium 159"> |

Two simultaneous macOS profiles (`local_fonts=restricted`) both hit **`100%` Authenticity** while exposing distinct factory+optional font subsets (`331` fonts / hash `64373AF4` vs. `320` fonts / hash `ECF97673`):

<p align="center">
  <img src="docs/screenshots/verify-issue16-fonts-comparison.png" width="100%" alt="BrowserScan 100% multi-window font differentiation: 331 fonts vs 320 fonts with distinct hashes">
</p>

<details>
<summary><strong>More Live Verification Screenshots (Apple M5 WebGL, IP-Locale Alignment, Random Hardware Template &amp; 567-Window Zero Collisions)</strong></summary>

| Apple M5 WebGL & WebGPU All-Green (`BrowserScan 100%`) | Automatic Exit-IP Language & Timezone Alignment |
| :---: | :---: |
| <img src="docs/screenshots/verify-issue15-apple-m5-browserscan.png" alt="Apple M5 WebGL all-green on BrowserScan"> | <img src="docs/screenshots/verify-issue14-ip-locale-browserscan.png" alt="Automatic exit-IP locale and timezone alignment"> |

| Global Profile Defaults (Coherent Random Hardware Strategy) | 567-Profile Bulk Import (`0` Hardware Collisions) |
| :---: | :---: |
| <img src="docs/screenshots/verify-issue22-settings-random-template.png" alt="Global profile defaults with coherent random hardware strategy"> | <img src="docs/screenshots/verify-issue20-567-zero-collisions.png" alt="567 macOS profiles created with 0 hardware collisions"> |

</details>

### Multi-Window Live Control Plane

Local-first FastAPI daemon on `127.0.0.1` (`22 Modular APIRouters`) with SQLite WAL storage, fail-closed OS Keychain/DPAPI secrets, in-process `ProxyBridge`, and embedded binary WebSocket viewports — see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) & [SECURITY.md](SECURITY.md):

<p align="center">
  <img src="docs/screenshots/live-multi-window-demo.gif" width="100%" alt="Multi-window control and live embedded viewport demo">
</p>

<details>
<summary><strong>Screenshots of Built-In Panel Views (Profile Presets, Synchronizer, Credential Vault &amp; Proxy Pool)</strong></summary>

| Profile Configuration & Presets | Multi-Window Synchronizer |
| :---: | :---: |
| <img src="docs/screenshots/create-profile.png" alt="Profile configuration"> | <img src="docs/screenshots/synchronizer.png" alt="Window synchronizer"> |

| Local Credential Vault & TOTP | Proxy Pool & Vendor Command Parser |
| :---: | :---: |
| <img src="docs/screenshots/social-vault.png" alt="Credential vault"> | <img src="docs/screenshots/proxies.png" alt="Proxy pool"> |

</details>

---

## AI Agents, MCP & Playwright CDP

Drive isolated Moltskin windows from **Google Antigravity**, **Claude Code**, **OpenAI Codex (GPT)**, **Cursor**, **Playwright**, **`browser-use`**, or **Stagehand** with adaptive `--mode auto` (`fast` on normal pages, biometric `human` input on social & high-risk sites):

- **1. One-Click Skill & Batch CLI (`moltskin-browser`, Recommended)**: Open **Settings → External AI Agent Integration** (or run `uv run python -m moltskin.browser_cli install-skills`) to install the [`moltskin-browser`](skills/moltskin-browser/SKILL.md) skill and heredoc batch CLI. See [CLI Reference](docs/cli-reference.md) & [Site Adapters](docs/SITE_ADAPTERS.md).
- **2. Native MCP Server (`moltskin-mcp`)**: Zero-`Runtime.enable` Isolated World control (`claude mcp add moltskin -- /path/to/Moltskin-Browser/.venv/bin/moltskin-mcp`).
- **3. 3-Line Stealth CDP Drop-In**: Plug straight into Playwright ([`examples/playwright_stealth.py`](examples/playwright_stealth.py)), `browser-use` ([`examples/browser_use_stealth.py`](examples/browser_use_stealth.py)), or Stagehand ([`examples/stagehand_stealth.ts`](examples/stagehand_stealth.ts)):
  ```python
  from moltskin import launch_browser

  with launch_browser(profile="us-demo-1", proxy="socks5://user:pass@host:port") as browser:
      print(browser.cdp_url)   # Connect via Playwright, browser-use, Stagehand, or raw CDP
  ```

<details>
<summary><strong>Codex / Cursor / Claude Desktop MCP Config &amp; Built-In MCP Tools (64)</strong></summary>

```toml
# OpenAI Codex (~/.codex/config.toml)
[mcp_servers.moltskin]
command = "/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp"
```

```json
// Cursor / Claude Desktop (mcp.json)
{ "mcpServers": { "moltskin": { "command": "/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp" } } }
```

| Domain | Tools |
| :--- | :--- |
| **Profiles & Fingerprints (13)** | `list_profiles`, `get_profile`, `create_profile`, `update_profile`, `trash_profile`, `batch_profiles`, `launch_profile`, `stop_profile`, `profile_status`, `verify_profile`, `run_self_test`, `reset_fingerprint`, `engine_info` |
| **Proxy & GeoIP (8)** | `parse_proxy_text`, `test_proxy`, `get_direct_ip`, `assign_profile_proxy`, `align_profile_proxy`, `list_proxies`, `create_proxy`, `check_proxy` |
| **Page Control via CDP (16)** | `list_pages`, `new_page`, `close_page`, `navigate_page`, `navigate_history`, `wait_for_page`, `snapshot_page`, `move_mouse`, `click_page`, `hover_page`, `drag_page`, `scroll_page`, `fill_page`, `press_key`, `evaluate_page`, `screenshot_page` |
| **Credentials, Sync & Bookmarks (7)** | `get_profile_totp`, `autofill_profile_login`, `paste_as_human`, `arrange_windows`, `broadcast_windows`, `warmup_profile`, `manage_bookmarks` |
| **State, Extensions & Schedules (13)** | `get_cookies`, `set_cookies`, `copy_cookies`, `sync_profile_state`, `list_extensions`, `set_profile_extensions`, `list_schedules`, `create_schedule`, `run_schedule`, `list_groups`, `create_group`, `list_tags`, `stats` |

</details>

---

## Verification, Benchmarks & Docs

Verify your local install in ~60s with zero extra dependencies (`python3 scripts/verify_moltskin.py`, or `--offline` for 10s), or browse the dedicated reports & technical guides:

| Topic | What's Inside | Document |
| :--- | :--- | :--- |
| **Self-Verify, Risk Control & CI** | 1-min `verify_moltskin.py`, 4-layer commercial risk boundary, platform maturity & native acceptance suite | [docs/VERIFICATION.md](docs/VERIFICATION.md) |
| **Full Benchmark Suite** | Speedometer 3.1 (`32.90`), MotionMark (`6,081`), JetStream (`438.8`), 20-surface fingerprint (`20/20`) & behavioral telemetry (`6/6`) | [docs/BENCHMARKS.md](docs/BENCHMARKS.md) |
| **Agent Control vs. `ego-lite`** | 25-round form speed (`119–152 ms` / `284–328 ms` async) & 10-task adversarial cross-origin CLI benchmark | [docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md](docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md) |
| **Detector Verification Report** | BrowserScan (`100%`), CreepJS (`0% headless / 0% stealth`) & reproducible verification logs | [docs/fingerprint-verification-report.md](docs/fingerprint-verification-report.md) |
| **Chromium `159` C++ Kernel** | 10 orthogonal C++ patches (`0001`–`0010`), `39/39` capability coverage, build scripts & upstream rebase SLA | [chromium/README.md](chromium/README.md) · [Coverage](chromium/fingerprint-coverage.md) · [SLA](chromium/UPSTREAM_SLA.md) |
| **Architecture, API & Security** | 3-layer core/agent/plugin architecture (`22 modular FastAPI domain APIRouters`), Open-Core extensions, REST API & security model | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [API](docs/API.md) · [CLI](docs/cli-reference.md) · [SECURITY.md](SECURITY.md) |

---

## Community

Moltskin warmly welcomes contributors and collaborative development via [GitHub Issues](https://github.com/yushui2022/Moltskin-Browser/issues) and Pull Requests — the project is gradually transitioning toward **community-driven development and maintenance**.

Welcome to join the **Moltskin Browser WeChat Group (`Moltskin浏览器开发群`)** to discuss fingerprint configurations, multi-account / AI agent workflows, development, and feedback (valid through **Dec 26, 2026**; if the QR code has expired, please open a [GitHub Issue](https://github.com/yushui2022/Moltskin-Browser/issues) for the latest invite):

<p align="center">
  <img src="docs/wechat-group-qr.png" width="240" alt="Moltskin Browser WeChat Group QR Code">
</p>

> **Community Guidelines**: Strictly for open-source technical discussion (Chromium patches, fingerprint isolation, MCP/Agent integration, and bug reports). Buying/selling accounts, advertising proxies/VPNs, peddling paid third-party repacks, or discussing abusive/unlawful usage is strictly prohibited and will result in immediate removal. Official maintainers never solicit fees via private messages.

Thanks to the [LINUX DO](https://linux.do) community for open-source discussion and feedback.

---

## License & Compliance Notice

MIT License — see [LICENSE](LICENSE), [NOTICE](NOTICE), and [TRADEMARK.md](TRADEMARK.md).

1. **Technical Neutrality & Lawful Use**: Free MIT open-source software for browser privacy research, multi-environment QA, and compliant AI/automation workflows.
2. **Regulatory Compliance & No Network Services**: Do not use in violation of applicable local laws (including unauthorized use within Mainland China). Moltskin is a local browser manager and **provides no VPN, proxy, or network circumvention service**.
3. **No Warranty**: Provided `"AS IS"`; users are solely responsible for complying with laws and third-party Terms of Service.
4. **Trademark Isolation**: The MIT License covers source code only and **does not grant rights to the `Moltskin` name, logo, or official endorsement** ([TRADEMARK.md](TRADEMARK.md)). Third-party commercial derivatives must rebrand and disclose they are unofficial.
5. **Official Channel**: The sole official distribution channel is [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases) (Apple-notarized macOS builds + `SHA-256` checksums).
