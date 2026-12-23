# Security Policy

Moltskin runs a local HTTP service on `127.0.0.1` and stores browser profiles and encrypted credentials on disk.

## Reporting a vulnerability

Please report security issues privately to the maintainers before opening a public issue. Do not include live cookies, proxy credentials, vault secrets, or API tokens in reports.

## Current security model & boundaries

- **Loopback-only API & Anti-DNS-Rebinding**: The FastAPI service binds to `127.0.0.1:8765`. HTTP middleware enforces a strict `Host` allowlist (`127.0.0.1`, `localhost`, `::1`, or explicit `MOLTSKIN_ALLOWED_HOSTS`, plus private LAN IP literals only on Bearer-authenticated `/api/v1/*` requests), blocks cross-site `Origin` headers, verifies Bearer tokens in constant time (`hmac.compare_digest`), and sets `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
- **Filesystem permissions**: `data/api.token` is created with mode `0600` and `data/` with mode `0700` on POSIX hosts.
- **Credentials at rest (Fernet + OS Keychain / DPAPI)**:
  - Proxy passwords, vault passwords, and 2FA TOTP secrets are encrypted at rest with Fernet (`AES-128-CBC + HMAC-SHA256`, prefix `enc:v1:`) in `moltskin/services/core/secret_store.py`.
  - When `MOLTSKIN_KEY_BACKEND=auto` (default), newly created master keys are protected using **macOS Keychain** (`security` CLI) on macOS and **Windows DPAPI** (`CryptProtectData`, current-user scope) on Windows when available, so copying `data/` alone to another machine or user account does not expose the raw Fernet key.
  - Existing installations that already have a plaintext `data/proxy.key` continue to work seamlessly (backward-compatible), and headless Linux or restricted CI environments fall back to `data/proxy.key` (`0600`). You can explicitly force `MOLTSKIN_KEY_BACKEND=file` or `os` as needed.
- **Proxy credential isolation**: Proxy passwords are kept in the local proxy bridge rather than passed directly on the Chromium command line.
- **Archive & extension safety**: Backup restore and extension extraction check for path traversal, symlinks, and archive size limits.
- **Chromium upstream security maintenance**: Moltskin pins its Chromium base version and verified commit hash in `chromium/upstream.json` and defines its public security-update SLA (72h target for actively exploited 0-days, 7d for routine security minors, 8-week Extended Stable milestones) plus its semi-automated local rebase workflow (`chromium/rebase_upstream.py`) in [`chromium/UPSTREAM_SLA.md`](chromium/UPSTREAM_SLA.md).
- **No request-signing reverse engineering**: Moltskin does not reverse-engineer, reimplement, or bundle third-party platform signing bypasses (such as `a_bogus`, `x-s`, or CAPTCHA solvers). Built-in site extractors rely solely on legitimate browser navigation, isolated-world DOM reads, and passive CDP `Network` observation of responses already received by the user's own browser session.
- **AI Agent & Prompt-Injection Isolation**:
  - **Zero shell / arbitrary JS / cookie-export / raw-vault tools**: The built-in Side Agent tool surface (`agent_tools_schema.py`) intentionally exposes **no** OS shell execution, no arbitrary `eval_js`, no cookie export, and no raw password/vault read tools.
  - **Passwords never enter the LLM context**: `autofill_login` decrypts credentials in-process and injects them directly into the browser DOM only when the active tab matches the profile's bound domain; plaintext passwords are never returned to the LLM.
  - **Localhost-only 2FA guard & mandatory human confirmation**: `get_profile_totp` is strictly blocked when the configured LLM endpoint is a remote cloud API (localhost-only), and both `autofill_login` and `get_profile_totp` are excluded from `READ_ONLY_TOOLS` so they require explicit per-profile human approval (blocking cross-profile credential pivots from untrusted pages).
  - **URL scheme & control-panel self-navigation sandbox**: All Agent navigation tools (`navigate_page`, `batch_dispatch_windows`, `run_browser_steps`) strictly allow `http://` and `https://` only — blocking `file://`, `chrome://`, `chrome-extension://`, `javascript:`, `data:`, and loopback control-panel self-navigation (`127.0.0.1:8765`).
  - **Untrusted web data boundary & isolated scraping**: `snapshot_page` outputs are explicitly tagged as untrusted web data (`_untrusted_web_content: True`), `BASE_SYSTEM_PROMPT` enforces prompt-injection immunity, and `run_scrape` defaults to a clean no-account `数据采集` window while blocking logged-in account windows unless explicitly authorized.
  - **Reproducible 12-control OWASP Agentic / AgentDojo security benchmark**: Run `uv run python chromium/benchmark_security.py` (live report in [`docs/security-benchmark-report.md`](docs/security-benchmark-report.md)).
- **Operational security best practices**:
  - Live browser profile directories (`data/profiles/`) contain active Chromium session state and cookies. Enable OS full-disk encryption (FileVault / BitLocker / LUKS) and maintain regular password-protected backups via Moltskin's portable backup tool.
  - Per-profile local proxy bridges (`proxy_bridge.py`) listen strictly on `127.0.0.1` so upstream proxy credentials never appear in Chromium CLI flags; on shared multi-user machines, run sensitive sessions under dedicated OS user accounts or isolated VMs.
  - All security controls, crypto primitives, and Chromium patches are 100% open-source and verifiable locally via `python3 scripts/verify_moltskin.py` and `uv run python chromium/benchmark_security.py`.

## Code Signing Policy

See [`CODE_SIGNING_POLICY.md`](CODE_SIGNING_POLICY.md) for our macOS Developer ID notarization and Windows Authenticode signing status & roadmap.
