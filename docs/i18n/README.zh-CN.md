<div align="center">

<picture>
  <img src="../logo-wordmark.svg" width="290" alt="Moltskin">
</picture>

### 面向多账号与 AI Agent 的开源指纹浏览器

<p>
  <a href="https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.16"><img src="https://img.shields.io/badge/版本-v1.0.16-2563eb?style=flat-square" alt="v1.0.16"></a>
  <img src="https://img.shields.io/badge/内核-Chromium_159.0.8154.59_(10_Orthogonal_C%2B%2B_Patches)-0f172a?style=flat-square" alt="Chromium 159.0.8154.59">
  <img src="https://img.shields.io/badge/运行平台-macOS_arm64_%7C_Windows_x64_%7C_Linux_x86__64-475569?style=flat-square" alt="运行平台">
  <a href="../../LICENSE"><img src="https://img.shields.io/badge/开源协议-MIT-16a34a?style=flat-square" alt="MIT"></a>
</p>

<p>
  <a href="../../README.md">English</a> · <strong>简体中文</strong>
</p>

<p>
  <a href="#为什么选择-moltskinv1016-核心能力一览">核心亮点</a> ·
  <a href="#下载中心v1016">桌面端下载</a> ·
  <a href="#实测效果与功能演示">实测与演示</a> ·
  <a href="#ai-agentmcp-与-playwright-接入">AI Agent / MCP</a> ·
  <a href="#验证测评与文档索引">验证与测评</a> ·
  <a href="#社区共建">社区共建与微信群</a>
</p>

</div>

---

**Moltskin** 是一款基于 10 组正交 C++ 补丁（Chromium `159`）打造的**开源防关联指纹浏览器**。每个窗口拥有物理隔离的运行环境、可定制的硬件/Canvas/WebGL/WebRTC 一致指纹、独立 Cookie 与专属代理——既是一款开箱即用的**多账号可视化桌面浏览器**，也可作为给 **Antigravity、Claude Code、Codex、Cursor、Playwright 与 `browser-use`** 直接调用的 **带环境隔离的隐身 Chromium（MCP / CDP）**。

<p align="center">
  <img src="../screenshots/product-showcase.png" width="100%" alt="Moltskin 桌面控制台与多环境浏览器工作台">
</p>

## 为什么选择 Moltskin？（`v1.0.16` 核心能力一览）

| 核心维度 | 开箱即得的能力 |
| :--- | :--- |
| **真 C++ Chromium `159` 内核（`39/39`）** | 10 组正交 C++ 子系统补丁（`0001`–`0010` + V8 控制台预览抑制）——`rebrowser-bot-detector` 0 红 0 黄、Sannysoft `31/0`、BotD `bot: false`、AreYouABot `You are human!`（`22/22` 全假）、CreepJS `0% Headless / 0% Stealth`、BrowserLeaks WebRTC `No Leak` 及合规外部 Widevine CDM。 |
| **300+ 系统出厂字体 + 每窗独立差异化** | 彻底告别“极简 50 字体异常”与“用户私装字体泄漏”（`macOS 300+129`、`Windows 92+210`、`Linux 34+21`）——BrowserScan 实测 `313–331` 个真实系统字体，每窗字体哈希互不雷同。 |
| **11,474 套双系统硬件池（无放回零撞车）** | `5,964` 套 macOS Apple Silicon（`M1`–`M5 Max`）+ `5,510` 套 Windows x64（`14` 款 Intel/NVIDIA/AMD 显卡），按真实市占权重**无放回抽取**（实测 567 macOS 与 1,000 Windows 均 `0` 撞车）。 |
| **全局随机硬件模板 + 2,000 行幂等迁移** | 一次配好“整套真机随机硬件 + 固定防关联配方”，单窗新建、批量创建与表格导入（Excel / CSV / JSON / AdsPower / BitBrowser）三路统一生效，支持 `external_id` 幂等续传。 |
| **快慢双模 AI 操控（`auto` · `fast` / `human`）** | 普通网页与表单自动 `fast` 极速（`119–152 ms`），社媒与高风控页自动切 `human` 费茨/贝塞尔轨迹；右侧 AI 支持上传图片与 `screenshot_page` 实时画面多模态看图，内置零 `Runtime.enable` MCP（`64` 工具）、`moltskin-browser` CLI，及 3 行直连 Playwright / `browser-use`。 |
| **本地优先安全与 Open-Core 插件化** | macOS Keychain / Windows DPAPI 主密钥 Fail-Closed 保护、`122–249 ms` 非阻塞启动、macOS 原生秒退（`105–206 ms`），以及可热开关的工作台插件（AI 叠号台、社媒运营、跨境电商、数据采集）。 |

### `v1.0.16` 更新亮点

- **重编 macOS `arm64` Chromium `159`（`v116`，`39/39`）**：合入 V8 Inspector 控制台预览抑制补丁（消除 `console.table` / `Error.stack` 侧信道）、跨系统 CSS `ActiveText` 对齐（`0008`），并修复 `cdp.py` 默认 `userGesture=False` 与前台可见新标签页。
- **右侧 AI 多模态图片理解与浏览器实时截图看图（`#57`）**：完整支持对话附件看图与 `screenshot_page` 实时截图直传视觉模型（DeepSeek Flash/Reasoner、OpenAI、Claude、Gemini、Qwen-VL、Doubao Seed、GLM-V、Kimi K2.5 等），纯文本模型自动提示不编造，HTTP 400/422 自动纯文本降级重试。
- **Open-Core 插件化平台与 AI 多号配额工作台（感谢 `@Yeadon8888` 提交 PR `#65` / `#66`）**：垂直工作台插件化并打通 MCP / Agent / 定时任务钩子；新增真窗口停靠切换、分栏式扩展中心与标签化设置页。
- **窗口表格升级、分页下拉修复与隐形默认个人浏览器（`#62`、`#68`、`#69`）**：序号列排序/直改/区间筛选、1:1 自由拖拽列宽、新增「最近打开时间」与完整出口 IP 显示；修复分页下拉跳闪；新增 MCP/CLI 兜底的延迟默认个人浏览器（前端隐藏、不占配额）。
- **性能、Widevine 与数据安全加固（感谢 `@xwhder` 提交 PR `#60`；`#52`、`#55`、`#58`、`#59`）**：i18n 查找缓存、突破 500 窗口分页拉取、Widevine 状态刷新与回收站目录 fail-closed 守卫。

<details>
<summary><strong>展开查看：与闭源指纹浏览器及原生自动化的核心差异</strong></summary>

| 对比维度 | **Moltskin（`MIT` 开源）** | 常见闭源商业指纹浏览器 | 原生 Playwright / Puppeteer / Chrome |
| :--- | :---: | :---: | :---: |
| **源码可审计与本地隐私** | 全量 MIT 源码 + 本地 SQLite WAL + 系统 Keychain/DPAPI | 闭源客户端；多依赖云端账号与同步服务 | 自动化库开源，缺少多环境隔离/凭证库/代理池 |
| **内核级防关联能力** | Chromium `159` 10 组正交 C++ 补丁（`39/39` 项探针可自验） | 闭源魔改内核或 JS 注入（外部无法审计） | 原生 Chrome（存在 `webdriver`、`Runtime.enable`、字体/WebGL 暴露） |
| **硬件池多样性与字体差异** | `11,474` 套双系统自洽硬件池（无放回）+ `300+` 出厂字体差异化 | 随厂商而异，常见预设重复或字体集偏少 | 多标签共用同一宿主机真实硬件与字体指纹 |
| **AI Agent 与 MCP 原生集成** | 内置 `64` 个 MCP 工具、`moltskin-browser` CLI 与 `auto` 快慢双模 | 以传统 RPA / REST 为主，缺少零 `Runtime.enable` MCP 底座 | 需自行拼装隐身插件与拟人输入算法 |
| **授权与使用成本** | **永久免费 · MIT 开源**（本地不限窗口数量） | 按环境数 / 坐席数按月订阅付费 | 免费自动化库 |

</details>

> **适用场景与安全护栏**：面向合规的多区域品牌/店铺管理、代运营客户隔离、本地化 QA 与 AI Agent 独立沙盒。默认开启高危操作人工审批、**不内置任何验证码破解或绕过功能**、本地密码库完全可选、零云端遥测。详见 [SECURITY.md](../../SECURITY.md) 与 [验证与边界说明](VERIFICATION.zh-CN.md)。

---

## 下载中心（`v1.0.16`）

桌面端安装包均默认内置 Chromium `159.0.8154.59` 内核，开箱即用。

| 平台 | 安装形态 | 直链下载 | 说明与校验 |
| :--- | :--- | :--- | :--- |
| **macOS (`arm64`)** | Apple Silicon `.dmg`（`v1.0.16`） | [`Moltskin-1.0.16-macOS-arm64.dmg`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-macOS-arm64.dmg) | Developer ID 签名 + Apple 公证（**`39/39` Chromium `159` `v116` 内核** · V8 隐身、右侧 AI 看图、插件化工作台） · [`.sha256`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-macOS-arm64.dmg.sha256) |
| **Windows (`x64`)** | 安装向导 `.exe`（`v1.0.16`） | [`Moltskin-1.0.16-Setup-x64.exe`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-Setup-x64.exe) | Windows 10/11 Inno Setup 6（`38/38` Chromium `159` `v116` · Widevine CDM · `tzdata` 时区修复 · Moltskin 窗口/任务栏图标 · 内置 `skills/`） · [`SHA256SUMS.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/SHA256SUMS.txt) |
| **Windows (`x64`)** | 免安装便携 `.zip`（`v1.0.16`） | [`Moltskin-1.0.16-Windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-Windows-x64.zip) | 绿色免安装，解压至无空格英文目录运行 `Moltskin.exe`（`38/38` Chromium `159` `v116` · Widevine CDM · 内置 `skills/`） · [`SHA256SUMS.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/SHA256SUMS.txt) |
| **Linux (`x86_64`)** | Ubuntu / Debian `.deb`（`v1.0.8`） | [`Moltskin-1.0.8-Linux-x64.deb`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.deb) | 内置 Python 3.12 + Chromium `159` + AppArmor 沙盒 · [`SHA256SUMS-linux.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/SHA256SUMS-linux.txt) |
| **Linux (`x86_64`)** | 免安装便携 `.tar.gz`（`v1.0.8`） | [`Moltskin-1.0.8-Linux-x64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.tar.gz) | 绿色免安装，解压后运行 `./moltskin` · [`SHA256SUMS-linux.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/SHA256SUMS-linux.txt) |

<details>
<summary><strong>展开查看：独立 Chromium 内核下载（<code>159</code> / <code>158</code> / <code>156</code>）与从源码运行</strong></summary>

#### 独立内核包（[`chromium-kernels`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/chromium-kernels) · [`chromium/kernels_catalog.json`](../../chromium/kernels_catalog.json)）

| Chromium 内核 | 维护状态 | macOS (`arm64`) | Windows (`x64`) |
| :--- | :--- | :--- | :--- |
| **`159.0.8154.59`** | **最新稳定版 · 主力线** | [`macos-arm64-v116.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-159.0.8154.59-macos-arm64-v116.tar.gz) (`186 MB`, `39/39`) | [`windows-x64-v116.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-159.0.8154.59-windows-x64-v116.zip) (`202 MB`) |
| **`158.0.8127.88`** | 已归档 · 按需（`N-1`） | [`macos-arm64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-158.0.8127.88-macos-arm64.tar.gz) (`184 MB`) | [`windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-158.0.8127.88-windows-x64.zip) (`199 MB`) |
| **`156.0.8078.129`** | 已归档 · 按需（`ES`） | [`macos-arm64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-156.0.8078.129-macos-arm64.tar.gz) (`178 MB`) | [`windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-156.0.8078.129-windows-x64.zip) (`193 MB`) |

#### 从源码运行（macOS / Windows / Linux）

```bash
git clone https://github.com/yushui2022/Moltskin-Browser.git && cd Moltskin-Browser
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
uv pip install --python .venv/bin/python -e . --no-deps   # 注册 moltskin、moltskin-browser、moltskin-mcp

.venv/bin/python chromium/open_panel.py   # 启动桌面控制台与本地守护服务（或 `.venv/bin/python run.py`）
```

</details>

---

## 实测效果与功能演示

### 内核级指纹隔离（10 组 C++ 补丁 · `39/39` 项原生探针）

macOS 同宿主画像在 Chromium `159.0.8154.59` 下的公开检测站实测（完整补丁拆解见 [chromium/README.md](chromium-README.zh-CN.md) 与 [指纹覆盖清单](fingerprint-coverage.zh-CN.md)，可在本机运行 `python3 scripts/verify_moltskin.py` 独立复现）：

| BrowserScan — 真实度 `100%` · `Bot Detection: No` | CreepJS — `0% Headless` · `0% Stealth` · 主线程/Worker 一致 |
| :---: | :---: |
| <img src="../screenshots/browserscan-159.png" alt="BrowserScan 100% 实测截图"> | <img src="../screenshots/creepjs-159.png" alt="CreepJS 0% headless 0% stealth 实测截图"> |

同一宿主机并行开启两个 `local_fonts=restricted` 窗口，均达 **`100%` 真实度**，同时呈现自然的出厂+可选字体差异（`331` 字体 / `64373AF4` vs `320` 字体 / `ECF97673`）：

<p align="center">
  <img src="../screenshots/verify-issue16-fonts-comparison.png" width="100%" alt="BrowserScan 100% 多窗口字体差异化对比：331 字体 vs 320 字体">
</p>

<details>
<summary><strong>展开查看更多真机验证截图（Apple M5 全绿、按 IP 对齐时区语言、全局随机模板与 567 窗零撞车）</strong></summary>

| Apple M5 WebGL & WebGPU 全绿（BrowserScan `100%`） | 按代理 / 出口 IP 自动对齐语言与时区 |
| :---: | :---: |
| <img src="../screenshots/verify-issue15-apple-m5-browserscan.png" alt="Apple M5 WebGL 全绿实测截图"> | <img src="../screenshots/verify-issue14-ip-locale-browserscan.png" alt="按出口 IP 自动对齐时区与语言实测截图"> |

| 全局新建偏好模板（整套真机自洽随机硬件策略） | 567 个 macOS 窗口批量导入（`0` 对硬件撞车） |
| :---: | :---: |
| <img src="../screenshots/verify-issue22-settings-random-template.png" alt="全局新建偏好模板随机硬件策略"> | <img src="../screenshots/verify-issue20-567-zero-collisions.png" alt="567 窗口批量导入 0 撞车实测"> |

</details>

### 本地优先多窗口实时控制台

本地优先的 FastAPI 守护服务（`127.0.0.1` · `22 个模块化 APIRouter`），搭配 SQLite WAL 存储、Fail-Closed 系统 Keychain/DPAPI 密钥保护、进程内 `ProxyBridge` 与内嵌二进制 WebSocket 实时视口，详见[架构说明](../ARCHITECTURE.md)与[安全说明](../../SECURITY.md)：

<p align="center">
  <img src="../screenshots/live-multi-window-demo.gif" width="100%" alt="多窗口并发控制与内嵌实时视口演示">
</p>

<details>
<summary><strong>展开查看控制台主要界面截图（环境指纹配置、多窗同步器、凭证库与代理池）</strong></summary>

| 环境与指纹配置 | 多窗口同步器 |
| :---: | :---: |
| <img src="../screenshots/create-profile.png" alt="环境与指纹配置"> | <img src="../screenshots/synchronizer.png" alt="多窗口同步器"> |

| 本地加密凭证库与 2FA | 代理池与代理命令解析 |
| :---: | :---: |
| <img src="../screenshots/social-vault.png" alt="本地加密凭证库"> | <img src="../screenshots/proxies.png" alt="代理池"> |

</details>

---

## AI Agent、MCP 与 Playwright 接入

让 **Google Antigravity、Claude Code、OpenAI Codex（GPT）、Cursor、Playwright、`browser-use` 与 Stagehand** 直接驱动 Moltskin 隔离窗口，默认启用 `--mode auto`（常规网页极速直达，社媒/高风控页自动生物特征拟人）：

- **1. 一键安装 Skill 与批处理 CLI（`moltskin-browser`，推荐）**：在控制台 **设置 → 外部 AI Agent 接入** 一键安装（或运行 `uv run python -m moltskin.browser_cli install-skills`），详见 [SKILL.md](../../skills/moltskin-browser/SKILL.md)、[CLI 命令大全](cli-reference.zh-CN.md) 与 [站点适配器说明](../SITE_ADAPTERS.md)。
- **2. 原生 MCP 服务（`moltskin-mcp`）**：零 `Runtime.enable` 隔离世界操控（`claude mcp add moltskin -- /path/to/Moltskin-Browser/.venv/bin/moltskin-mcp`）。
- **3. 3 行代码接入 Playwright / `browser-use` / Stagehand**：完整示例见 [`playwright_stealth.py`](../../examples/playwright_stealth.py)、[`browser_use_stealth.py`](../../examples/browser_use_stealth.py) 与 [`stagehand_stealth.ts`](../../examples/stagehand_stealth.ts)：
  ```python
  from moltskin import launch_browser

  with launch_browser(profile="us-demo-1", proxy="socks5://user:pass@host:port") as browser:
      print(browser.cdp_url)   # 直接接入 Playwright / browser-use / Stagehand / CDP
  ```

<details>
<summary><strong>展开查看 Codex / Cursor / Claude Desktop 配置与 64 个内置 MCP 工具</strong></summary>

```toml
# OpenAI Codex CLI（~/.codex/config.toml）
[mcp_servers.moltskin]
command = "/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp"
```

```json
// Cursor / Claude Desktop（mcp.json）
{ "mcpServers": { "moltskin": { "command": "/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp" } } }
```

| 能力域 | 工具列表 |
| :--- | :--- |
| **环境与指纹生命周期（13）** | `list_profiles`、`get_profile`、`create_profile`、`update_profile`、`trash_profile`、`batch_profiles`、`launch_profile`、`stop_profile`、`profile_status`、`verify_profile`、`run_self_test`、`reset_fingerprint`、`engine_info` |
| **代理与 GeoIP（8）** | `parse_proxy_text`、`test_proxy`、`get_direct_ip`、`assign_profile_proxy`、`align_profile_proxy`、`list_proxies`、`create_proxy`、`check_proxy` |
| **CDP 页面操控（16）** | `list_pages`、`new_page`、`close_page`、`navigate_page`、`navigate_history`、`wait_for_page`、`snapshot_page`、`move_mouse`、`click_page`、`hover_page`、`drag_page`、`scroll_page`、`fill_page`、`press_key`、`evaluate_page`、`screenshot_page` |
| **凭证、同步器与书签（7）** | `get_profile_totp`、`autofill_profile_login`、`paste_as_human`、`arrange_windows`、`broadcast_windows`、`warmup_profile`、`manage_bookmarks` |
| **登录态、扩展与定时调度（13）** | `get_cookies`、`set_cookies`、`copy_cookies`、`sync_profile_state`、`list_extensions`、`set_profile_extensions`、`list_schedules`、`create_schedule`、`run_schedule`、`list_groups`、`create_group`、`list_tags`、`stats` |

</details>

---

## 验证、测评与文档索引

零额外依赖 1 分钟自验本机安装包（`python3 scripts/verify_moltskin.py`，加 `--offline` 10 秒离线快验），更多详细测评、补丁清单与架构文档已拆分归档如下：

| 目录主题 | 包含内容 | 文档入口 |
| :--- | :--- | :--- |
| **一键自验、风控边界与 CI 验收** | `verify_moltskin.py` 自验脚本、商业风控四层边界、平台成熟度与全量原生验收命令 | [VERIFICATION.zh-CN.md](VERIFICATION.zh-CN.md) |
| **全量基准跑分套件** | Speedometer 3.1（`32.90`）、MotionMark（`6,081`）、JetStream（`438.8`）、20 项指纹表面（`20/20`）与拟人遥测（`6/6`） | [docs/BENCHMARKS.md](../BENCHMARKS.md) |
| **Agent 操控对比（vs `ego-lite`）** | 25 轮表单链路测速（`119–152 ms` / 异步 `284–328 ms`）与 10 题对抗式跨域盲测 | [docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md](../AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md) |
| **公开指纹检测站报告** | BrowserScan（`100%`）、CreepJS（`0% headless / 0% stealth`）及可复现测试日志 | [docs/fingerprint-verification-report.md](../fingerprint-verification-report.md) |
| **Chromium `159` 内核补丁** | 10 组正交 C++ 补丁（`0001`–`0010`）、`39/39` 项能力覆盖、编译脚本与上游跟进 SLA | [chromium/README.md](chromium-README.zh-CN.md) · [指纹覆盖](fingerprint-coverage.zh-CN.md) · [SLA](../../chromium/UPSTREAM_SLA.md) |
| **架构、插件、API 与安全** | 三层架构解耦（`22 个模块化业务域 FastAPI APIRouter`）、Open-Core 插件加载、REST API 与安全边界 | [docs/ARCHITECTURE.md](../ARCHITECTURE.md) · [API](../API.md) · [CLI](cli-reference.zh-CN.md) · [SECURITY.md](../../SECURITY.md) |

---

## 社区共建

本项目热烈欢迎大家通过 [GitHub Issues](https://github.com/yushui2022/Moltskin-Browser/issues) 和 Pull Request 共同协作开发，后续也将逐步转向**由社区共同开发与维护**。

欢迎扫码加入 **Moltskin 浏览器微信交流群（Moltskin浏览器开发群）**，一起交流指纹配置、多账号防关联经验、AI Agent 自动化玩法与源码共建（二维码 **2026 年 12 月 26 日前有效**；如已过期，请在 [GitHub Issues](https://github.com/yushui2022/Moltskin-Browser/issues) 留言获取最新入群码）：

<p align="center">
  <img src="../wechat-group-qr.png" width="240" alt="Moltskin 浏览器微信交流群二维码">
</p>

> **群规与合规提示**：交流群仅限开源技术讨论（Chromium 内核补丁、指纹隔离、MCP/Agent 接入、Bug 反馈与 PR 协作）。**严禁**群内推销代理/VPN、买卖账号、兜售第三方付费打包版或讨论灰黑产违规用途，违者直接移出；本项目免费开源，官方维护者不会私聊收费或售卖任何账号与节点。

感谢 [LINUX DO](https://linux.do) 社区的开源分享精神与讨论反馈。

---

## 开源协议与合规声明

MIT License — 详见 [LICENSE](../../LICENSE)、[NOTICE](../../NOTICE) 与 [TRADEMARK.md](../../TRADEMARK.md)。

1. **技术中立与合法用途**：免费 MIT 开源软件，用于浏览器隐私保护研究、多环境 QA 测试及合法合规的 AI / 自动化工作流探索。
2. **合规限制与无网络服务**：严禁在违反所在地法律法规的场景下使用（包括中国大陆地区违规使用）。本软件仅为本地浏览器环境管理工具，**不包含、亦不提供任何 VPN、代理或跨境联网服务**。
3. **按原样提供与责任自负**：按“原样（AS IS）”提供，使用者需自行承担合规义务、第三方平台条款遵守与法律责任。
4. **商标隔离**：**MIT 协议仅授权源代码，不授予 `Moltskin` 名称、Logo 或官方背书权**（[TRADEMARK.md](../../TRADEMARK.md)）。第三方商业化或二次打包分发必须更名换标并显著标明为非官方版本。
5. **官方唯一渠道**：唯一官方开源发布地址为 [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases)（macOS 安装包具备 Apple 公证，各平台均附 `SHA-256` 校验值）。
