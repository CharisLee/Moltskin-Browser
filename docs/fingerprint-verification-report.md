# Moltskin Chromium `159.0.8154.59` — Public Fingerprint Detector Verification Report

- **Tested At**: `2026-12-06 20:47:26 +08:00` (`2026-12-06T12:47:26Z`)
- **Kernel**: Moltskin Patched Chromium `159.0.8154.59` (10 orthogonal C++ subsystem patches)
- **Host & Profile Preset**: `macOS arm64` same-OS native GPU preset · `browser_timezone=Asia/Tokyo` (aligned to exit IP) · `browser_language=en-US` · `chromium_canvas_noise=True` · `chromium_audio_noise=True` · `webrtc_policy=disabled`

---

## 1. BrowserScan Live Result — `100%` Authenticity · `Bot Detection: No`

<p align="center">
  <img src="screenshots/browserscan-159.png" width="100%" alt="BrowserScan 100% fingerprint authenticity on Moltskin Chromium 159.0.8154.59">
</p>

| Check | Measured Result |
| :--- | :--- |
| **Browser Fingerprint Authenticity** | **`100%`** |
| **Bot Detection** | **`No`** |
| **Browser Version** | `Chrome 159.0.8154.59` |
| **Platform** | `Mac OS 14.6.0` |
| **IP Time Zone / Browser Time Zone** | `Asia/Tokyo` (aligned) |
| **Language** | `English (United States) (en-US)` |
| **Proxy Header Leak** | `No` |

---

## 2. CreepJS Live Result — `0% Headless` · `0% Stealth` · `Confidence: High`

<p align="center">
  <img src="screenshots/creepjs-159.png" width="100%" alt="CreepJS 0% headless and 0% stealth on Moltskin Chromium 159.0.8154.59">
</p>

| Check | Measured Result |
| :--- | :--- |
| **Headless Score** | **`0% headless`** (`52defe05`) |
| **Stealth / Tamper Detection** | **`0% stealth`** (`0c019315`) |
| **Resistance Flags** | `privacy: unknown · security: unknown · mode: unknown · extension: unknown` |
| **Window ↔ ServiceWorker Consistency** | **`confidence: high`** — `Asia/Tokyo (-540)` & `en-US` aligned in both Window & `ServiceWorkerGlobalScope` |
| **UA-CH (`userAgentData`)** | `Google Chrome 159 (159.0.8154.59)` (zero `HeadlessChrome` / blank brand leak) |
| **WebRTC Local IP Leak** | `host connection: blocked · stun connection: blocked` |
| **GPU Renderer** | Native host Metal renderer (`Google Inc. (Apple)`) |

---

## 3. 4-Layer Verification Boundary (What Moltskin Proves vs. External Factors)

- **Layers 1–3 (Verified & Reproducible in Moltskin)**:
  1. **Protocol & Kernel Coherence**: On cross-API detectors (**BrowserScan** and **CreepJS**), Moltskin Chromium `159.0.8154.59` with IP-aligned timezone and a same-OS native GPU achieves **100% authenticity**, **0% headless**, **0% stealth detection**, and **Window ↔ ServiceWorker parity** with deterministic per-profile Canvas/Audio perturbation enabled — alongside `20/20` multi-surface parity (`chromium/benchmark_fingerprint.py`) and `16/16` `rebrowser-bot-detector` zero-`Runtime.enable`-leak verification.
  2. **Behavioral Input Telemetry**: Adaptive `--mode auto` automatically applies biomechanical `human` pointer/keystroke/scroll telemetry on social and high-risk login/checkout/e-commerce domains (`6/6` in `chromium/benchmark_behavioral.py`).
  3. **Session Isolation & Safe Escalation**: Strict per-profile storage/cookie/proxy isolation, exit-IP timezone/language alignment, and fail-fast pause with diagnostic snapshots + 1-click foreground handoff whenever a site requires login or human verification (zero built-in CAPTCHA solving or bypasses).
- **Layer 4 (External Environment — Outside Any Browser Engine's Scope)**:
  - Commercial WAFs and platform risk systems (Cloudflare, Akamai, DataDome, and social/e-commerce risk engines) also score **IP reputation (residential vs. datacenter ASN), account history/warm-up age, and operational velocity**. No browser engine—open-source or commercial—can override a flagged proxy IP or an un-warmed account; real-world stability relies on pairing Moltskin's verified Layers 1–3 with clean proxies and compliant operations.
