# Moltskin Benchmark Suite

All figures below are **point-in-time single-machine observations** collected on **macOS arm64 (Apple M5 Max)** with **Moltskin Patched Chromium `159.0.8154.59`** (`31` probed C++ native capabilities) and fingerprint flags enabled (`--moltskin-hide-webdriver`, `--moltskin-canvas-noise`, `--moltskin-client-rects-noise`, `--moltskin-audio-noise`, `--moltskin-port-scan-protection`). Every script can be re-run independently on your own hardware; for a zero-dependency 1-minute check, run `python3 scripts/verify_moltskin.py`.

---

## Executive Summary (macOS arm64 · Apple M5 Max · Chromium `159.0.8154.59`)

| Category | Benchmark | Measured Result | Reproducible Command | Full Report |
| :--- | :--- | :--- | :--- | :--- |
| **Industry Web Responsiveness** | **BrowserBench Speedometer 3.1** (A/B) | **32.90** (`±1.7`) vs Baseline `32.60` (`+0.92%`, within `±1.7` measurement noise — no statistically significant overhead observed) | `uv run python chromium/benchmark_speedometer3.py` | [speedometer3-benchmark.md](speedometer3-benchmark.md) |
| **Industry Graphics / Canvas** | **BrowserBench MotionMark 1.3.1** | **6,081.51** (`@ 60fps`) across 9 Canvas/SVG/CSS scenes with Patch `0003` Canvas noise ON | `uv run python chromium/benchmark_browserbench.py --only motionmark` | [browserbench-suite-report.md](browserbench-suite-report.md) |
| **Industry JS & Wasm** | **BrowserBench JetStream 3.0** | **438.83** across 77 JS & WebAssembly workloads (`webdriver=False`) | `uv run python chromium/benchmark_browserbench.py --only jetstream` | [browserbench-suite-report.md](browserbench-suite-report.md) |
| **AI Browser Control** | **10-Task AI Control Suite** (BrowserGym / WebArena taxonomy) | **10 / 10 PASS (100.0%)** in `5.1s` (grounded snapshot, humanized `isTrusted` input, SPA `wait_for`, 3-page pagination, passive JSON interception, anti-bot gate, 5-window parallel dispatch) | `uv run python chromium/benchmark_ai_control.py` | [ai-browser-control-benchmark.md](ai-browser-control-benchmark.md) |
| **External Agent Control (Head-to-Head)** | **10-Task Adversarial CLI Suite vs `ego-lite`** (`2026-12-10`, Codex-run, same dual-origin fixture) | **2–6× smaller snapshots** (HN `7.4k` vs `44.4k` chars), faster `--fast` batch E2E (T2 `1.93s` vs `2.23s`, T6 `0.55s` vs `1.29s`, T8 `1.32s` vs `2.09s`, T10 `17.57s` vs `20.11s`), OOPIF click **`25 ms`** vs `87 ms`, intact **`26,000 px`** tiled full-page PNG vs truncated; warm single-op `10.05 ms` vs `1.91 ms` | `python3 scripts/agent_bench_fixture.py` | [AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md](AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md) |
| **Browser Latency & Concurrency** | **Loopback CDP & Patch Overhead** | Cold launch **324.7 ms**, isolated `evaluate()` **1.0 ms**, DOM `snapshot()` **2.6 ms**, Canvas patch **1.18 ms**, 5-window parallel launch **373.8 ms** | `uv run python chromium/benchmark_responsiveness.py` | [browser-responsiveness-benchmark.md](browser-responsiveness-benchmark.md) |
| **Team Synchronization** | **Window ownership and concurrent updates** | Initial run with 3,000 two-member races, 240 competing updates, 30 Chromium handoffs and 50 four-member WebDAV rounds | See test procedure | [Team concurrency report (中文)](team-sync-concurrency-report.zh-CN.md) |
| **Multi-Platform Site CLI** | **4-Tier Acquisition Speed** | Tier 1 Public API / Tier 2 Isolated-World Fetch / Tier 3 Passive Network JSON / Tier 4 DOM | See report | [platform-cli-benchmark.md](platform-cli-benchmark.md) |
| **Fingerprint Spoofing & Isolation** | **20-Surface 3-Profile Benchmark** (`US-Win-RTX3060` + Restart vs `DE-Mac-M3Pro` vs `JP-Mobile-390`) | **20 / 20 PASS (100.0%)** — covers all 10 C++ patches (`0001`–`0010`): Canvas/OffscreenCanvas/Audio/ClientRects determinism & isolation, WebGL1/2 + WebGPU (`nvidia`/`ampere` vs `apple`/`metal-3`), local fonts blocked, NYC/Berlin geolocation, 0 WebRTC LAN leaks, mobile touch emulation, Window ↔ Worker parity | `uv run python chromium/benchmark_fingerprint.py` | [fingerprint-benchmark-report.md](fingerprint-benchmark-report.md) |
| **Behavioral Biometrics** | **6-Signal Humanized Telemetry Audit** (`humanize.py` + `cdp.py`) | **6 / 6 PASS (100.0%)** — `211/211` `isTrusted=True`, `18.2` Bezier points/stroke (`21.7px` arc, speed CV `1.406`), `8/8` Gaussian click offsets (`σx=31.8px`), keystroke flight p50 `92.9ms` (CV `0.482`), `12`-tick scroll bursts | `uv run python chromium/benchmark_behavioral.py` | [behavioral-telemetry-benchmark.md](behavioral-telemetry-benchmark.md) |
| **Security Control Self-Check** | **12-Control Agentic Security Self-Check** | **12 / 12 PASS** (automated control self-check — not an independent third-party security audit) | `uv run python chromium/benchmark_security.py` | [security-benchmark-report.md](security-benchmark-report.md) |
| **Third-Party Detector Snapshot** | **BrowserScan & CreepJS** (observed `2026-12-06`) | BrowserScan **100%** (`Bot Detection: No`), CreepJS **0% headless / 0% stealth** (single-date observation; varies by IP/network) | `python3 scripts/verify_moltskin.py` | [fingerprint-verification-report.md](fingerprint-verification-report.md) |

---

## 4-Layer Risk Boundary: What Moltskin Verifies vs. External Environment

Commercial risk systems (Cloudflare Bot Management, Akamai Bot Manager, DataDome, and social/e-commerce anti-fraud models) evaluate four layers together. Rather than marketing unverifiable *"100% bypass"* claims, Moltskin makes every software-controllable layer **open, measurable, and independently reproducible** on your own hardware and proxy:

- **Layers 1–3 — Controlled & Quantitatively Verified by Moltskin**:
  1. **Protocol & Kernel Coherence**: Genuine BoringSSL Chromium `159` / `158` / `156 ES` TLS/HTTP/2/HTTP/3 stack, **20/20** C++ fingerprint coherence (`0001`–`0010`), cross-restart determinism, Main-Window ↔ Worker/ServiceWorker parity, and `16/16` `rebrowser-bot-detector` zero-`Runtime.enable`-leak stealth.
  2. **Behavioral Input Telemetry**: Adaptive `--mode auto` engages full biomechanical `human` telemetry on social & high-risk login/payment/e-commerce pages (**6/6** audit: `isTrusted=True`, Fitts's law + cubic Bézier trajectories, velocity modulation, 2D Gaussian click dispersion, bigram typing cadence, inertial scroll bursts).
  3. **Session Isolation & Risk Escalation**: Strict per-profile `user_data_dir`, cookie, and proxy isolation, exit-IP timezone/language alignment, and fail-fast pause with diagnostic task-tab snapshots + 1-click foreground human handoff on login walls or verification gates (zero built-in CAPTCHA solving or bypasses).
- **Layer 4 — External Deployment & Account Assets (Outside Any Browser Engine's Scope)**:
  - Residential/ISP IP purity, ASN reputation, and geographic alignment between proxy exit and profile locale/timezone.
  - Account history, warm-up age, and cross-account operational separation.
  - Real-time platform-specific WAF policies and CAPTCHA challenges — no browser engine (open-source or commercial) can override flagged IPs or un-warmed accounts on its own.
