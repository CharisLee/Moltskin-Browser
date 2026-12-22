# Chromium Upstream Maintenance & Security SLA

Custom Chromium forks carry a real long-term security risk if upstream CVE fixes fall behind. This document defines Moltskin's public Chromium tracking policy, target response SLAs, and semi-automated rebase workflow.

## 1. Tracked Release Channel

Moltskin currently tracks **Chromium Stable** (pinned with both version and verified 40-char Gitiles commit hash in [`chromium/upstream.json`](upstream.json) — currently `159.0.8154.59`, while Extended Stable is on `156.0.8078.129` — and verified by [`chromium/verify_upstream.py`](verify_upstream.py)):

- **Security minor updates (same milestone, e.g. `159.0.8154.59 -> 159.0.8154.Z`)**:
  - Published roughly every 1–2 weeks by Google with security backports and minimal Blink/Content API churn.
  - Because minor security releases rarely alter patched call sites, Moltskin's 10 orthogonal patches apply cleanly or via automatic 3-way merge (`git apply --3way`).
- **Major milestone upgrades (Stable cycle, every 4–8 weeks)**:
  - Rebase all 10 orthogonal patches onto the new Stable milestone, run native macOS/Windows/Linux builds & fingerprint verification, and publish updated desktop binaries.

## 2. Target Security Follow-up SLA

| Upstream Event | Target Rebase & Draft PR | Target Binary Release |
| --- | --- | --- |
| **Actively exploited 0-day / Critical CVE** (V8, Mojo, Skia, Sandbox escape) | **≤ 72 hours** (same-milestone security minor) | Immediately after native smoke verification |
| **Routine Stable / Extended Stable security minor** | **≤ 7 days** | Next scheduled patch release |
| **Major Chromium milestone (Extended Stable)** | **Every 8 weeks** | After full platform build & regression verification |

> **Honest status note**: Moltskin is currently in early Beta maintained by a small team. These SLAs represent our engineering targets backed by the automation below; if a release ever falls behind target, users are encouraged to check `chromium/upstream.json` before trusting high-value production accounts.

## 3. Semi-Automated Rebase Pipeline

To make single-maintainer / small-team upstream tracking sustainable without cloud disk overhead or unchecked AI edits:

1. **Zero-cost version check** ([`rebase_upstream.py check`](rebase_upstream.py)):
   - Queries Google's official Chrome VersionHistory API and Gitiles tag endpoint.
   - Exits immediately with zero LLM/token cost when `chromium/upstream.json` is already current.
2. **Pure-Git isolated rebase** (`rebase_upstream.py rebase`):
   - Protected by a cross-platform non-blocking file lock (`chromium/.rebase.lock`, using POSIX `fcntl.flock` and Windows `msvcrt.locking`) so scheduled runs never collide.
   - Enforces `core.autocrlf=false` / `core.eol=lf` on every git call so LF patches apply cleanly on Windows regardless of global git config.
   - Creates an isolated branch `moltskin-rebase-<version>` on the local Chromium checkout and applies every patch as an individual commit (`git apply` → `git apply --3way`).
3. **Strictly scoped AI conflict assistance** (`--ai-fix`, optional):
   - Only invoked on actual 3-way merge conflicts (`conflict_files`).
   - Enforces a **file-path whitelist** (blocks any edit outside `conflict_files`, such as `args.gn` or unrelated security settings) and verifies zero leftover conflict markers before committing.
4. **Human-reviewed Draft PR** (`rebase_upstream.py export --draft-pr`):
   - Exports clean patches back to `chromium/patches/`, updates `chromium/upstream.json`, pushes to `chore/chromium-rebase-<version>`, and opens a **Draft PR** against `main`.
   - Automated runs **never push directly to `main`**.

### Local Scheduling (macOS `launchd`)

Use [`chromium/schedule_rebase.sh`](schedule_rebase.sh) manually or install [`chromium/com.moltskin.chromium-rebase.plist.template`](com.moltskin.chromium-rebase.plist.template) into `~/Library/LaunchAgents/` for weekly automated checks. Keep API keys exclusively in the gitignored `.env` file.

## 4. Orthogonal Patch Architecture (Consolidated 42 → 10 Subsystem Patches)

During the `158.0.8127.88 → 159.0.8154.59` milestone upgrade (PR #1), the original 42 chronological patches (~7,800 lines) were consolidated into **10 orthogonal subsystem patches** (`0001-moltskin-switches-and-flags.patch` through `0010-cdp-and-automation-stealth.patch`) so each upstream file is touched by at most one patch, significantly reducing future rebase conflict rates. Following the `v1.0.6`–`v1.0.8` stealth & lifecycle upgrades (`0002` native macOS quit-on-last-window-close, `0003` resolved-typeface TextMetrics hashing, `0005` 5-family WebGL tables with native GPU-IPC timing parity, `Int32Array` `MAX_VIEWPORT_DIMS`, WebGL1 gating & tier-aligned WebGPU limits, `0006` full OS factory font baselines + per-profile seeded optional font differentiation, `0007` native WebRTC stats de-signature, `0008` Win11 frozen UA, dynamic iOS UA & cross-OS CSS `ActiveText`/system-color palette alignment, `0010` + `patches/v8/0001` Blink/V8 Inspector `Runtime.enable` & eager console `ObjectPreview` stealth), the current 10-patch series spans **106 unique Chromium files** with **`+6,175 / -89` diff lines** (`8,746` total patch lines, plus the companion V8 submodule patch) and **39 native capability probes**.
