**English** · [简体中文](i18n/cli-reference.zh-CN.md)

# Moltskin CLI Command Reference

> **Site CLI observed benchmark**: `2026-12-06 20:39 +08:00` (`macOS arm64` · Moltskin Chromium `159.0.8154.59`). Full measurements and reproducible script: [platform-cli-benchmark.md](platform-cli-benchmark.md).

Installing `moltskin` (`pip install moltskin` or from source) provides three entrypoints:
- **`moltskin`**: kernel installer, standalone stealth launcher (no daemon required), local control server, and MCP server;
- **`moltskin-mcp`**: direct stdio MCP server entrypoint for Claude Code, OpenAI Codex, Cursor, and Windsurf;
- **`moltskin-browser`**: batch browser scripting (`run`), local status inspection, AI skill installation, and pluggable multi-platform site adapters.

---

## 1. Top-Level `moltskin` CLI (PyPI / Developer Entrypoint)

| Command | Description |
| :--- | :--- |
| `moltskin install [--version 159.0.8154.59] [--force]` | Download and SHA-256 verify the prebuilt patched Moltskin Chromium kernel (macOS `arm64` & Windows `x64`) |
| `moltskin kernels [--json]` | List installed and downloadable Moltskin Chromium kernels with native capability counts |
| `moltskin launch [--profile NAME] [--proxy URL] [--os auto\|macos\|windows\|linux\|android\|ios] [--headless] [--badge TEXT] [--json]` | Launch a standalone profile-isolated stealth Chromium instance without running the daemon, printing `cdp_url` and `ws_url` |
| `moltskin serve [--host 127.0.0.1] [--port 8765]` | Run the local Moltskin FastAPI control panel and REST API |
| `moltskin mcp` | Start the stdio MCP server (equivalent to `moltskin-mcp`) |
| `moltskin browser <args...>` | Forward arguments to `moltskin-browser` below |
| `moltskin version [--json]` | Print Moltskin package version, resolved Chromium kernel version, and native capability count |

Common `moltskin launch` options also include `--language <tag>`, `--timezone <IANA>`, `--window-size <WxH>`, `--url <URL>` (repeatable), `--badge-color <#RRGGBB|plain|none>`, `--kernel <version>`, `--no-install`, and `-q`/`--quiet`.

---

## 2. `moltskin-browser` Core Commands (5)

`moltskin-browser` is built for both **terminal users** and **AI Agents (Claude Code / OpenAI Codex / Google Antigravity / Cursor)**:
- **Tier 1 · Fast API path** (`~150–800 ms`): direct public JSON endpoints without launching a browser window;
- **Tier 2 · Isolated browser path**:
  - **Cold start (spawning a fresh isolated Chromium process)**: `~2.5–4.8 s`
  - **Warm profile · new page / query**: `~0.9–1.8 s`
  - **Warm profile · same-tab extraction**: `~65–250 ms`

| Command | Description | Typical Latency |
| :--- | :--- | :--- |
| `moltskin-browser status` | Check the local Moltskin service, installed Chromium kernels, and running profile windows | `~30 ms` |
| `moltskin-browser site list [--format md\|table\|json]` | List all built-in platforms / actions (12 platforms, 193 actions) and detect locally installed official CLIs (`douyin-open-cli`, `gh`) | `~20 ms` |
| `moltskin-browser site <platform> <action> [args]` | Run a built-in structured site command (supports `--profile`, `--limit`, `--format`, `--proxy`, `--kernel`) | See tables below |
| `moltskin-browser run [--profile <name>] <<'EOF' ... EOF` | Universal heredoc batch runner for any website (click, fill, scroll, `@N` snapshot refs, `wait_for_human()` handoff) | Step-dependent |
| `moltskin-browser install-skills` | Install `~/.local/bin/moltskin-browser` and symlink the agent skill into Claude / Codex / Antigravity / Cursor | `~50 ms` |

**Common output formats (`site` commands)**:
- `--format json` (default): structured JSON for compact AI token usage;
- `--format table`: aligned terminal columns for quick inspection;
- `--format md`: Markdown table ready to paste into docs or Notion.

---

## 3. Pluggable Site Commands (12 Platforms · 193 Actions)

> **Extensibility & Resilience**: Run `moltskin-browser site list` to view all 12 built-in platforms (193 actions, including Threads & Facebook). Adapters automatically fall back to generic `snapshot_page` semantic snapshots whenever an upstream page redesigns, and support zero-rebuild hot-extension via `~/.moltskin/adapters/*.py` (see [SITE_ADAPTERS.md](SITE_ADAPTERS.md)). For arbitrary websites, use `moltskin-browser run` or generic MCP primitives (`snapshot_page` + `click` / `fill` / `upload`).
>
> Platform aliases: `yt` → `youtube`, `twitter` → `x`, `ig`/`ins` → `instagram`, `li` → `linkedin`, `dy` → `douyin`, `amz` → `amazon`, `th` → `threads`, `fb`/`meta` → `facebook`, `gh` → `github`, `hackernews` → `hn`.

### 1. YouTube (`youtube` / `yt`) — 5 commands
| Command | Action | Login Required | Observed Latency (Cold / Warm Nav / Same Tab) |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site youtube search "<query>"` | Search videos (title, channel, duration, views, URL) | None | `~3.2s` / `~1.6s` / `~96ms` |
| `moltskin-browser site youtube trending` | Trending videos feed | None | `~3.2s` / `~1.5s` / `~120ms` |
| `moltskin-browser site youtube channel "@handle"` | Channel overview (name, bio, recent videos) | None | `~3.5–8s` / `~1.6s` |
| `moltskin-browser site youtube transcript "<URL or ID>"` | Video metadata and caption transcript (`json3`/XML) | None | `~3–6s` / `~1.8s` |
| `moltskin-browser site youtube comments "<URL or ID>"` | Top comments and like counts | None | `~3.5–6s` / `~2.0s` |

### 2. TikTok (`tiktok`) — 4 commands
| Command | Action | Login Required | Observed Latency (Cold / Warm) |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site tiktok profile "@handle"` | Creator profile (followers, total likes, bio, recent videos) | None | `~3.5s` / **`~109ms`** |
| `moltskin-browser site tiktok video "<URL>"` | Single video details (author, caption, likes/comments/shares) | None | `~3.5s` / `~1.5s` |
| `moltskin-browser site tiktok search "<query>"` | Search TikTok videos | Sometimes | `~3.8s` / `~1.8s` |
| `moltskin-browser site tiktok feed` | Extract For-You feed items | None | `~3.5s` / `~1.5s` |

### 3. Douyin (`douyin` / `dy`) — 4 commands
> If the official `douyin-open-cli` is installed locally, `moltskin-browser site list` detects it automatically; otherwise commands run via an isolated browser profile.

| Command | Action | Login Required | Observed Latency (Cold / Warm) |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site douyin hot` | Douyin live trending board | None | `~3.5s` / `~1.5s` |
| `moltskin-browser site douyin search "<query>"` | Search Douyin videos | Recommended | `~4.0s` / `~1.8s` |
| `moltskin-browser site douyin profile "<URL>"` | Creator page (nickname, followers/likes, bio, videos) | Recommended | `~4.0s` / `~1.8s` |
| `moltskin-browser site douyin video "<URL>"` | Single video details (author, title, likes/comments/saves) | Recommended | `~3.8s` / `~1.6s` |

### 4. X / Twitter (`x` / `twitter`) — 4 commands
| Command | Action | Login Required | Observed Latency (Cold / Warm) |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site x search "<query>"` | Search posts (author, body, likes/reposts/replies) | Sign in once | `~4.0s` / `~1.6s` |
| `moltskin-browser site x home` | Home timeline feed | Sign in once | `~3.8s` / `~1.4s` |
| `moltskin-browser site x profile "@handle"` | Account profile (bio, followers/following, recent posts) | Sign in once | `~3.8s` / `~1.5s` |
| `moltskin-browser site x thread "<post URL>"` | Extract full thread and top replies | Sign in once | `~4.0s` / `~1.6s` |

### 5. Instagram (`instagram` / `ig`) — 3 commands
| Command | Action | Login Required | Observed Latency (Cold / Warm) |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site ig profile "@handle"` | Profile overview (posts/followers/following, bio, recent media) | Sign in once | `~3.8s` / `~1.5s` |
| `moltskin-browser site ig search "<tag>"` | Browse top posts by hashtag | Sign in once | `~3.8s` / `~1.6s` |
| `moltskin-browser site ig post "<URL>"` | Extract post/Reel URL and caption | Sign in once | `~3.5s` / `~1.5s` |

### 6. LinkedIn (`linkedin` / `li`) — 3 commands
| Command | Action | Login Required | Observed Latency (Cold / Warm) |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site linkedin search "<query>"` | Combined people and company search | Sign in once | `~4.0s` / `~1.8s` |
| `moltskin-browser site linkedin jobs "<role>"` | Job listings search | Optional (more results when signed in) | `~3.8s` / `~1.6s` |
| `moltskin-browser site linkedin profile "<URL>"` | Public profile summary (name, headline, location) | Sign in once | `~3.8s` / `~1.6s` |

### 7. Amazon (`amazon` / `amz`) — 2 commands
> Uses a dedicated scout profile `cli-amazon` by default so your main seller profiles are never touched.

| Command | Action | Login Required | Observed Latency (Cold / Warm Query / Same Tab) |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site amazon search "<query>"` | Product search (ASIN, price, rating, reviews, sponsored flag) | None | **`4,577ms`** / **`1,401ms`** / **`235ms`** |
| `moltskin-browser site amazon product <ASIN>` | Product detail extraction (brand, price, rating, availability, bullets) | None | `~4.5s` / `~1.5s` |

### 8. Reddit (`reddit`) — 2 commands
| Command | Action | Login Required | Observed Latency (Cold / Warm) |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site reddit search "<query>"` | Site-wide post search | Depends on exit IP | `~3.2s` / `~1.5s` |
| `moltskin-browser site reddit hot [subreddit]` | Front page or subreddit hot posts | Depends on exit IP | `~3.0s` / `~1.4s` |

### 9. GitHub (`github` / `gh`) — 3 commands
| Command | Action | Login Required | Observed Latency |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site github repo <owner/name>` | Repository metadata (stars, forks, license, latest release, topics) | None | **`~300–600ms`** (Fast API) |
| `moltskin-browser site github search "<query>"` | Search repositories sorted by stars | None | **`~300–600ms`** (Fast API) |
| `moltskin-browser site github trending` | GitHub daily trending repositories | None | **`~2.9s`** (Cold) / `~1.1s` (Warm) |

### 10. Hacker News (`hn`) — 2 commands
| Command | Action | Login Required | Observed Latency |
| :--- | :--- | :--- | :--- |
| `moltskin-browser site hn top` | Front-page top stories (title, score, comments, URL) | None | **`~809ms`** (Fast API) |
| `moltskin-browser site hn search "<query>"` | Search historical and recent stories | None | **`~755ms`** (Fast API) |
