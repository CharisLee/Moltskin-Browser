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
  <a href="#与闭源指纹浏览器及原生自动化的差异">横向对比</a> ·
  <a href="#下载中心v1016">桌面端下载</a> ·
  <a href="#ai-agent-与开发者接入mcp-与-cdp">MCP / CDP（源码安装）</a> ·
  <a href="#离线测试与可复核原生验收">1 分钟自验脚本</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="../BENCHMARKS.md">实测跑分</a> ·
  <a href="#核心一可审计的-chromium-1590815459-内核补丁">Chromium 内核补丁</a> ·
  <a href="#核心二本地优先环境管理与自动化控制">本地控制与 MCP</a> ·
  <a href="../../SECURITY.md">安全说明</a> ·
  <a href="../API.md">API 文档</a> ·
  <a href="#社区共建">社区共建与微信群</a>
</p>

</div>

---

**Moltskin** 是一款基于 10 组正交 C++ 补丁（Chromium `159`）打造的**开源防关联指纹浏览器**。每个窗口拥有物理隔离的运行环境、可定制的硬件/Canvas/WebGL/WebRTC 一致指纹、独立 Cookie 与专属代理——既是一款开箱即用的**多账号可视化桌面浏览器**，也可作为给 **Claude Code、Codex、Cursor、Playwright 与 `browser-use`** 直接调用的 **带环境隔离的隐身 Chromium（MCP / CDP）**。

<p align="center">
  <img src="../screenshots/product-showcase.png" width="100%" alt="Moltskin 桌面控制台与多环境浏览器工作台">
</p>

## 为什么选择 Moltskin？（`v1.0.16` 核心能力一览）

| 核心维度 | 开箱即得的能力 |
| :--- | :--- |
| **真 C++ Chromium `159` 内核（`39/39`）** | 10 组正交 C++ 子系统补丁（`0001`–`0010`，`106` 个上游文件，`+6,175/-89` 行 diff + V8 控制台预览抑制）——`rebrowser-bot-detector` 0 红 0 黄、Sannysoft `31/0`、BotD `bot: false`、AreYouABot `You are human!`（`22/22` 全假）、CreepJS `0% Headless / 0% Stealth`、BrowserLeaks WebRTC `No Leak` 及合规外部 Widevine CDM（已随 macOS `v1.0.16` DMG 与 `v116` 内核实装 `39/39`）。 |
| **300+ 系统出厂字体 + 每窗独立差异化** | 彻底告别“极简 50 字体异常”与“用户私装字体泄漏”两端困境（`macOS 300+129`、`Windows 92+210`、`Linux 34+21`）——BrowserScan 实测 `313–331` 个真实系统字体，且每个窗口字体哈希互不雷同。 |
| **11,474 套双系统硬件池（无放回零撞车）** | `5,964` 套 macOS Apple Silicon（`M1`–`M5 Max`、15 个系统版本、17 档屏幕）+ `5,510` 套 Windows x64（`14` 款 Intel/NVIDIA/AMD 显卡、5 档 Chrome Client Hints 版本），按真实市占权重**无放回抽取**（实测 567 macOS 与 1,000 Windows 环境均 `0` 撞车）。 |
| **全局随机硬件模板 + 2,000 行幂等迁移** | 一次配好“整套真机随机硬件 + 固定防关联配方”，单窗新建、批量创建与表格导入（Excel / CSV / JSON / AdsPower / BitBrowser）三路统一生效，并支持 `external_id` 幂等续传与逐行独立事务。 |
| **快慢双模 AI 操控（`auto` · `fast` / `human`）** | 普通表单与文档自动 `fast` 极速（`119–152 ms`），社媒与高风控页自动切 `human` 费茨/贝塞尔生物特征轨迹；右侧 AI 支持上传图片与 `screenshot_page` 实时画面多模态看图，内置零 `Runtime.enable` MCP（`64` 工具）、`moltskin-browser` CLI，及 3 行直连 Playwright / `browser-use` / Stagehand。 |
| **本地优先安全与瞬时原生体验** | macOS Keychain / Windows DPAPI 主密钥采用 **Fail-Closed** 策略（绝不静默降级明文文件）；直连 IP 探测竞速与缓存非阻塞启动（`122–249 ms`，支持设置页一键关闭）；macOS 关闭最后窗口原生秒退（`105–206 ms`）。 |

### `v1.0.16` 更新亮点

- **重编 macOS `arm64` Chromium `159` 内核（`v116`，`39/39`）**：合入 V8 Inspector 控制台预览抑制补丁（`patches/v8/0001-v8-inspector-suppress-console-preview.patch`，消除 CDP 隐身下 `console.table` / `Error.stack` 预览侧信道）与跨系统 CSS `ActiveText` 对齐（`0008`），同时修复 `cdp.py` / `cdp_async.py` 默认 `userGesture=False` 与前台可见新标签页。
- **右侧 AI 多模态图片理解与浏览器实时截图看图（`#57`）**：完整支持对话附件图片上传看图与 `screenshot_page` 窗口截图直传视觉模型（覆盖 DeepSeek Flash/Reasoner、OpenAI GPT-4o/4.1/5/o4、Claude、Gemini、Qwen3.5/Qwen-VL、Doubao Seed 1.6/1.8/2.0、GLM-4V–5V、Kimi K2.5 等），SQLite 零 base64 膨胀，纯文本模型自动提示不编造，未知模型 HTTP 400/422 自动纯文本降级重试。
- **Open-Core 插件化平台与 AI 多号配额工作台（感谢 `@Yeadon8888` 提交 PR `#65` / `#66`）**：将 AI 叠号台、社媒运营、数据采集、跨境电商、AI 网页拆分为可加载工作台插件并打通 MCP / Agent / 定时任务钩子；新增真窗口停靠切换与配额面板、分栏式扩展中心与标签化设置页。
- **窗口表格全面升级、分页下拉修复与隐形默认个人浏览器（`#62`、`#68`、`#69`）**：序号列前置排序/点击直改/区间筛选、1:1 自由拖拽列宽（含纵向对齐参考线与持久化）、新增「最近打开时间」列与完整直连出口 IP 显示；修复分页栏「每页条数」下拉跳闪并持久化至 `localStorage`；新增 MCP/CLI 兜底的延迟创建默认个人浏览器（前端隐藏、不占 `profile_limit` 配额）。
- **性能、Widevine 与数据安全加固（感谢 `@xwhder` 提交 PR `#60`；`#52`、`#55`、`#58`、`#59`）**：i18n 查找缓存与高频路径资源限流、突破 500 窗口分页拉取、Widevine `auto`/环境变量状态刷新与回收站目录 fail-closed 守卫。

### 与闭源指纹浏览器及原生自动化的差异

| 对比维度 | **Moltskin（`MIT` 开源）** | 常见闭源商业指纹浏览器 | 原生 Playwright / Puppeteer / Chrome |
| :--- | :---: | :---: | :---: |
| **源码可审计与本地隐私** | 全量 MIT 源码 + 本地 SQLite WAL + 系统 Keychain/DPAPI | 闭源客户端；多依赖云端账号与同步服务 | 自动化库开源，缺少多环境隔离/凭证库/代理池 |
| **内核级防关联能力** | Chromium `159` 10 组正交 C++ 补丁（`39/39` 项探针可自验） | 闭源魔改内核或 JS 注入（外部无法审计） | 原生 Chrome（存在 `webdriver`、`Runtime.enable`、字体/WebGL 暴露） |
| **硬件池多样性与字体差异** | `11,474` 套双系统自洽硬件池（无放回）+ `300+` 出厂字体差异化 | 随厂商而异，常见预设重复或字体集偏少 | 多标签共用同一宿主机真实硬件与字体指纹 |
| **AI Agent 与 MCP 原生集成** | 内置 `64` 个 MCP 工具、`moltskin-browser` CLI 与 `auto` 快慢双模 | 以传统 RPA / REST 为主，缺少零 `Runtime.enable` MCP 底座 | 需自行拼装隐身插件与拟人输入算法 |
| **批量迁移与安全重试** | 单批最高 `2,000` 行、`external_id` 幂等防重、全局随机模板继承 | 大规模导入/团队功能常需付费套餐解锁 | 需自行编写脚本管理数据与状态 |
| **授权与使用成本** | **永久免费 · MIT 开源**（本地不限窗口数量） | 按环境数 / 坐席数按月订阅付费 | 免费自动化库 |

> **当前阶段、适用场景与内置安全护栏（Beta）**：Moltskin 面向**合规的多区域品牌/店铺管理、代运营机构客户账号物理隔离、本地化 QA 测试、隐私防追踪浏览以及 AI Agent 独立沙盒研发**。产品默认开启**高危发布/提交人工审批拦截**、**不内置任何 CAPTCHA 破解或绕过功能**、本地密码库/2FA 为**完全可选模块**（高价值账号可继续使用 1Password / 硬件密钥），且**零云端同步与零遥测上报**。请在使用时遵守所在地法律法规及目标平台服务条款。本项目尚未经过独立第三方安全审计，详见 [chromium/fingerprint-coverage.md](fingerprint-coverage.zh-CN.md)、[chromium/UPSTREAM_SLA.md](../../chromium/UPSTREAM_SLA.md) 与 [SECURITY.md](../../SECURITY.md)。

## AI Agent 与开发者接入（MCP 与 CDP）

> **`v1.0.16` 推荐安装方式**：优先下载[下方桌面客户端安装包](#下载中心v1016)，或按[方式四从源码安装](#方式四从源码运行macos--windows--linux)。*（独立 PyPI 包目前暂停在 `1.0.4`。）*

开发者也可以从本地源码安装，把 Moltskin 当作**带环境隔离的隐身 Chromium 底座**接入 Coding Agent 或自动化脚本（首次运行自动拉取并做 SHA-256 校验，CDP 模式无需桌面端或后台服务）：

- **快慢双模自适应 AI 操控（`--mode auto` · `fast` / `human`）**：内置右侧 AI 与外部 Agent（`moltskin-browser` CLI / MCP / SDK）共用同一套底层引擎——常规网页、文档与表单自动走 **`fast` 极速模式**（25 轮实测中位数：无头表单 `119 ms` / 可视窗口 `152 ms`，含 `140 ms` 异步等待全程 `284 ms` / `328 ms` vs `ego-browser 0.6.4.33` `~455 ms`；4 窗口并发快照 `12 ms`），遇到社媒与高风控电商/支付/登录页自动切换 **`human` 生物特征轨迹与拟人击键**；随时可用 `--fast` / `--human` 显式覆盖。详见[可复现表单对比实测](#外部-ai-agent-操控对比实测moltskin-browser-vs-ego-lite可一键复现)。
- **从源码安装（同时注册 `moltskin`、`moltskin-browser` 与 `moltskin-mcp` 命令）**：
  ```bash
  git clone https://github.com/yushui2022/Moltskin-Browser.git
  cd Moltskin-Browser
  uv venv .venv --python 3.12
  uv pip install --python .venv/bin/python -r requirements.txt
  uv pip install --python .venv/bin/python -e . --no-deps
  ```
- **给 Claude Code / Codex / Cursor 接入隐身 MCP 浏览器** *(独立 Cookie、专属代理与零 `Runtime.enable` 隔离世界操控)*：
  ```bash
  claude mcp add moltskin -- "$(pwd)/.venv/bin/moltskin-mcp"
  # Codex (~/.codex/config.toml) 与 Cursor (mcp.json) 同样填写 `/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp`
  ```
- **3 行 CDP 直连 Playwright / `browser-use` / Stagehand** *(免桌面、免 daemon)*：
  ```python
  from moltskin import launch_browser

  with launch_browser(profile="us-demo-1", proxy="socks5://user:pass@host:port") as browser:
      print(browser.cdp_url)   # 直接接入 Playwright / browser-use / Stagehand / CDP
  ```

> 如果需要可视化多账号管理、代理池与内置 AI 中控，请直接下载下方桌面安装包。

## 下载中心（`v1.0.16`）

桌面安装包默认内置 Chromium `159.0.8154.59` 内核，开箱即用；**macOS Apple Silicon (`arm64`)** 已升级至 [`v1.0.16`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.16)（纯净开源版 · 重编 `39/39` `v116` 原生 C++ 内核 · V8 控制台预览抑制、右侧 AI 多模态看图、插件化工作台、窗口表格与分页全面升级），**Windows (`x64`)** 保留 [`v1.0.15`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.15)（`v1.0.16` 待 Windows 端重编出包），**Linux (`x86_64`)** 保留 [`v1.0.8`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.8) 直链。

### 桌面客户端（`v1.0.16` · 内置 Chromium `159.0.8154.59`）

| 平台 | 安装形态 | 直链下载 | 说明与校验 |
| :--- | :--- | :--- | :--- |
| **macOS (`arm64`)** | Apple Silicon `.dmg`（`v1.0.16`） | [`Moltskin-1.0.16-macOS-arm64.dmg`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-macOS-arm64.dmg) | 纯净开源版 · Developer ID 签名 + Apple 公证（**重编 `39/39` Chromium `159` `v116` 内核** · V8 控制台预览抑制、跨系统 CSS `ActiveText`、右侧 AI 多模态与 `screenshot_page` 看图、插件化工作台、表格/分页升级） · [`.sha256`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-macOS-arm64.dmg.sha256) |
| **Windows (`x64`)** | 安装向导 `.exe`（`v1.0.15`） | [`Moltskin-1.0.15-Setup-x64.exe`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/Moltskin-1.0.15-Setup-x64.exe) | Windows 10/11 Inno Setup 6 安装包（`38/38` 项 C++ 能力 · 含 Widevine CDM、Windows `tzdata` 时区修复与 Moltskin 窗口/任务栏图标 · 内核 `v115` · `v1.0.16` 待 Windows 端出包） · [`SHA256SUMS.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/SHA256SUMS.txt) |
| **Windows (`x64`)** | 免安装便携 `.zip`（`v1.0.15`） | [`Moltskin-1.0.15-Windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/Moltskin-1.0.15-Windows-x64.zip) | 解压至无空格英文目录运行 `Moltskin.exe`（`38/38` 项 C++ 能力 · 含 Widevine CDM、Windows `tzdata` 时区修复与 Moltskin 窗口/任务栏图标 · 内核 `v115` · `v1.0.16` 待 Windows 端出包） · [`SHA256SUMS.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/SHA256SUMS.txt) |
| **Linux (`x86_64`)** | Ubuntu / Debian `.deb`（`v1.0.8`） | [`Moltskin-1.0.8-Linux-x64.deb`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.deb) | 内置 Python 3.12 + Chromium `159` + AppArmor 沙盒规则（`v1.0.16` 待 Linux 端重编出包） · [`SHA256SUMS-linux.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/SHA256SUMS-linux.txt) |
| **Linux (`x86_64`)** | 免安装便携 `.tar.gz`（`v1.0.8`） | [`Moltskin-1.0.8-Linux-x64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.tar.gz) | 解压后运行 `./moltskin`（`v1.0.16` 待 Linux 端重编出包） · [`SHA256SUMS-linux.txt`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/SHA256SUMS-linux.txt) |

### 独立 Chromium 内核（[`chromium-kernels`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/chromium-kernels)）

**当前主力仅维护 Current Stable `159` 一条线**（macOS arm64 与 Windows x64 同步更新）；`158` / `156` 标记为**归档按需维护**，不再每次发版三代齐发，仍可在 **设置 → 内核管理** 中按需下载切换（清单文件：[`chromium/kernels_catalog.json`](../../chromium/kernels_catalog.json)）：

| Chromium 内核 | 维护状态 | macOS (`arm64`) | Windows (`x64`) |
| :--- | :--- | :--- | :--- |
| **`159.0.8154.59`** | **最新稳定版 · 主力维护线** *(默认)* | [`macos-arm64-v116.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-159.0.8154.59-macos-arm64-v116.tar.gz) (`186 MB`, `39/39`) | [`windows-x64-v115.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-159.0.8154.59-windows-x64-v115.zip) (`202 MB`) |
| **`158.0.8127.88`** | **已归档 · 按需维护** *(N-1)* | [`macos-arm64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-158.0.8127.88-macos-arm64.tar.gz) (`184 MB`) | [`windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-158.0.8127.88-windows-x64.zip) (`199 MB`) |
| **`156.0.8078.129`** | **已归档 · 按需维护** *(ES)* | [`macos-arm64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-156.0.8078.129-macos-arm64.tar.gz) (`178 MB`) | [`windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/chromium-kernels/moltskin-kernel-156.0.8078.129-windows-x64.zip) (`193 MB`) |

### 平台成熟度与验证范围

| 平台 | 当前发布状态 | 内核与分发形态 | 当前验证范围 |
| :--- | :--- | :--- | :--- |
| **macOS (`arm64`)** | **Beta（`v1.0.16`）** | 主力 10 组补丁 Chromium `159`（`v116` + V8 隐身；`158`/`156` 归档）· Developer ID 签名与 Apple 公证 `.dmg` | 本机真机编译 + `39/39` C++ 能力探针 + 成熟检测站真网实测（Rebrowser 0 红 0 黄、Sannysoft `31/0`、BotD `false`、AreYouABot `You are human!`、CreepJS `0% headless / 0% stealth`、BrowserLeaks WebRTC `No Leak`）+ 4 路 Playwright 操控验证 + 右侧 AI 多模态实测与 Playwright UI `58/58` 已随 [v1.0.16](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.16) 发布 |
| **Windows (`x64`)** | **Beta（`v1.0.15`）** | 主力 10 组补丁 Chromium `159`（`158`/`156` 归档）· Inno Setup `.exe` 与便携 `.zip`（未签名，已备好 Azure Trusted Signing 钩子） | 重编 Windows `159` 内核（`v115`）、`38/38` C++ 能力探针、Widevine CDM、`tzdata` 时区修复与 Moltskin 窗口/任务栏图标已随 [`v1.0.15`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.15) 发布（附 `SHA256SUMS.txt`） |
| **Linux (`x86_64`)** | **Beta（`v1.0.8`）** | 主力 10 组补丁 Chromium `159.0.8154.59` · Ubuntu/Debian `.deb` 与免安装 `.tar.gz`（亦支持通过 `chromium/build_linux.py` 源码编译） | Ubuntu 24.04 x86_64 真机编译 + `37/37` C++ 能力探针 + 真实桌面与 Xvfb 验收已随 [`v1.0.8`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.8) 发布（附 `SHA256SUMS-linux.txt`） |

### 核心能力 vs. 实验扩展边界

为保证核心底座稳定可控、避免外围适配拖垮维护节奏，项目明确区分 **Core 核心能力** 与 **Experimental 实验扩展**：

| 层级 | 包含范围 | 维护承诺 |
| :--- | :--- | :--- |
| **Core（主力维护）** | 10 组 C++ 补丁 Chromium `159` 主线（`158`/`156` 按需归档）、环境/代理/Cookie/凭证物理隔离、Fail-Closed 更新器与便携口令备份、Scoped Token + 每环境 ACL，以及 **15 个核心 MCP/CLI 浏览器原语**（`list/create/launch/stop_profile`、`assign_profile_proxy`、`navigate/snapshot/click/fill/hover/scroll/press_key/upload/screenshot/wait_for_page`）。 | 持续维护、回归测试覆盖、优先修复 Bug。 |
| **Experimental / 社区共建** | 针对特定站点的 DOM 适配器（`moltskin/site_adapters/`：X/TikTok/IG 等）、垂直工作台（社媒运营、跨境电商、数据采集）、Open-Core 扩展挂载机制（`extensions_loader.py`）及上层业务封装工具。 | 尽力而为、不承诺 SLA；AI Agent 可直接通过通用 `snapshot_page` + `click`/`fill`/`upload` 驱动任意网站，不依赖脆弱的站点 DOM 适配器，欢迎社区 PR。 |
| **文档与签名** | 官方文档聚焦维护 **English** 与 **简体中文**；Windows Authenticode 代码签名脚本与接入指南已就绪，详见 [docs/windows-code-signing.md](../windows-code-signing.md)。 | 消除多语文档漂移，推进 Windows 端零 SmartScreen 拦截发布。 |

---

## 核心一：可审计的 Chromium `159.0.8154.59` 内核补丁

每个环境运行在独立的系统进程与 `user_data_dir` 中，内核锁定上游 Chromium `159.0.8154.59`（`feb46ee808abee961e9321277b70b55697d3f8ad`，可通过 `chromium/verify_upstream.py` 核验）。原 42 个按时间叠加的历史补丁已按子系统合并为 **10 组正交 C++ 补丁（`0001`–`0010`）**，每个上游源文件最多只被 1 个补丁修改：

| 补丁编号 | 子系统 | C++ 实现范围 |
| :--- | :--- | :--- |
| `0001` | **核心开关与共享头文件** | 统一管理 Moltskin 命令行参数、渲染进程透传以及 `chrome/`、`content/`、`blink/` 共享的 `moltskin_*.h` 头文件。 |
| `0002` | **系统外壳与工作台工具栏** | 原生 macOS 双应用 Dock 角标、关闭最后一个环境窗口时原生瞬时退出进程（`105–206 ms`，第 38 项能力）、面板快捷链接处理与工作台工具栏按钮集成。 |
| `0003` | **Canvas 与 ClientRects** | 2D / OffscreenCanvas / Blob 导出链路一致的边缘感知单通道 `±1` 确定性微扰（纯色块保持原样），以及 `float32` 亚像素 `ClientRects`/`TextMetrics` 微扰。 |
| `0004` | **WebAudio** | 覆盖 `OfflineAudioContext`、`decodeAudioData`、`AnalyserNode` 与输出声道数的确定性微扰（静音帧保持精确零值）。 |
| `0005` | **WebGL1/2 与 WebGPU** | 按芯片代际与 GPU 家族拆分实测 WebGL1/2 参数表与扩展白名单（`macos-apple` M1–M5 代际、`windows-intel`/`windows-nvidia`/`windows-amd` 14 款主流显卡、`linux-mesa`）、同步 WebGPU `adapter.info`，并仅对 Windows 家族输出保留符号结构的 D3D11 HLSL `WEBGL_debug_shaders`。 |
| `0006` | **字体过滤** | 在 Blink 与浏览器字体访问管理器层实施多系统出厂完整字体白名单 + 按环境种子确定性扩展可选字体（`macOS 300+129`、`Windows 92+210`、`Linux 34+21`），彻底屏蔽宿主私装字体同时保留自然的 `313–331` 个系统字体与逐窗独立哈希。 |
| `0007` | **定位、WebRTC 与网络防护** | 按代理出口注入经纬度微抖动；WebRTC IPv4 虚拟 `srflx` 候选同步覆盖 `onicecandidate`、多 `m=` 段 SDP 与 `getStats()`，采用 Chromium 原生 `"I"+8位` Base62 统计 ID、桌面级 `network-cost`（`10`/`50`）与 `network_type`（`ethernet`/`wifi`）及按种子派生的 RFC 5245 优先级并管控 IPv6 中继；媒体采集策略与本地回环端口扫描防护。 |
| `0008` | **Navigator、UA-CH 与屏幕** | 桌面硬件与屏幕参数预设、高熵 `Sec-CH-UA` 头对齐（移除 `kUACHOverrideBlank` 与 `HeadlessChrome`）、`hardwareConcurrency`/`deviceMemory`/配额一致化，以及移动视口与触控仿真。 |
| `0009` | **语言、时区与语音** | 按窗口同步 `Accept-Language`、Blink/ICU 区域、Windows 进程级 ICU `TZ` 覆盖与默认 `SpeechSynthesis` 语音对齐。 |
| `0010` | **CDP 与自动化隐身** | 551 行、7 个文件的 Blink/Content 补丁：关闭 `AutomationControlled`（主线程与 Worker 读取 `navigator.webdriver` 为 `false`），并在 Blink/V8 Inspector 层提供零副作用 `Error` 镜像序列化，使 `Runtime.enable` 缓冲重放、实时 `console.*(new Error())` 与异常/Promise 上报均不触发 `Error.prepareStackTrace`、`stack` 或原型链 `name` getter 泄漏（标准 Playwright / Puppeteer / `browser-use` 直连即享内核级隐身，同时保留原生 `moltskin-browser` CLI / MCP 的零 `Runtime.enable` 隔离世界路径）。 |

> **同宿主画像说明**：默认推荐同宿主原生系统画像（macOS 宿主用 macOS 画像、Windows 宿主用 Windows 画像），此时底层图形光栅化与字形度量与系统一致。跨系统预设属于接口层兼容对齐，不替换宿主图形驱动与字体文件。详见 [chromium/README.md](chromium-README.zh-CN.md) · [chromium/fingerprint-coverage.md](fingerprint-coverage.zh-CN.md)。

### 公开指纹检测站实测观测值（`2026-12-06` · macOS arm64 · Chromium `159.0.8154.59`）

以下为特定日期、特定宿主硬件（macOS 同宿主画像 + 出口 IP 时区对齐 + Canvas/Audio 微扰）下的实测观测值，支持通过 `python3 scripts/verify_moltskin.py` 在你的本机与代理上独立复现（完整报告见 [docs/fingerprint-verification-report.md](../fingerprint-verification-report.md)）：

| BrowserScan — 真实度 `100%` · `Bot Detection: No` | CreepJS — `0% Headless` · `0% Stealth` · 主线程/Worker 一致 |
| :---: | :---: |
| <img src="../screenshots/browserscan-159.png" alt="BrowserScan 100% 实测截图"> | <img src="../screenshots/creepjs-159.png" alt="CreepJS 0% headless 0% stealth 实测截图"> |

#### 多窗口字体差异化实测（`v1.0.9` · 补丁 `0006` BrowserScan 现场截图）

同一宿主机上并行开启两个 `local_fonts=restricted` macOS 窗口，均达到 **`100%` 真实度**，同时各自呈现自然的出厂+可选字体差异（`331` 字体 / 哈希 `64373AF4` vs `320` 字体 / 哈希 `ECF97673`）并屏蔽本机私装字体：

<p align="center">
  <img src="../screenshots/verify-issue16-fonts-comparison.png" width="100%" alt="BrowserScan 100% 多窗口字体差异化对比：331 字体 vs 320 字体">
</p>

<details>
<summary><strong>展开查看更多 v1.0.9 真机验证截图（Apple M5 全绿、按 IP 对齐时区语言、全局随机模板与 567 窗零撞车）</strong></summary>

| Apple M5 WebGL & WebGPU 全绿（BrowserScan `100%`） | 按代理 / 出口 IP 自动对齐语言与时区 |
| :---: | :---: |
| <img src="../screenshots/verify-issue15-apple-m5-browserscan.png" alt="Apple M5 WebGL 全绿实测截图"> | <img src="../screenshots/verify-issue14-ip-locale-browserscan.png" alt="按出口 IP 自动对齐时区与语言实测截图"> |

| 全局新建偏好模板（整套真机自洽随机硬件策略） | 567 个 macOS 窗口批量导入（`0` 对硬件撞车） |
| :---: | :---: |
| <img src="../screenshots/verify-issue22-settings-random-template.png" alt="全局新建偏好模板随机硬件策略"> | <img src="../screenshots/verify-issue20-567-zero-collisions.png" alt="567 窗口批量导入 0 撞车实测"> |

</details>

#### 商业风控四层能力边界：Moltskin 可验证交付 vs. 外部资产层

商业 WAF 与平台风控（Cloudflare、Akamai、DataDome 及社媒/电商风控引擎）并不会只看浏览器指纹，而是综合评估以下四层信号。相比闭源产品常见的“100% 过风控”口号，Moltskin 的工程原则是**把软件层能掌控的前三层全部开源、量化、可独立复现，同时清晰划出第四层的行业共性边界**：

| 商业风控评估层 | 归属层 | Moltskin 已实现并可量化复现的能力 |
| :--- | :---: | :--- |
| **1. 协议栈与内核一致性**<br/>TLS/JA3/H2/H3、跨 API 与 Worker 指纹、CDP 隐身 | **浏览器内核** | 真 Chromium `159` BoringSSL 协议栈 + 10 组 C++ 补丁（`0001`–`0010`），`39/39` 原生探针、`20/20` 多表面与主线程/Worker 一致性测试（`benchmark_fingerprint.py`），以及 `rebrowser-bot-detector` `16/16` 零 `Runtime.enable` 泄漏隐身。 |
| **2. 输入与行为遥测**<br/>`isTrusted` 事件、鼠标动力学、击键节律、惯性滚动 | **操控引擎** | 默认 `--mode auto` 在社媒与高风控登录/支付/电商页自动切换生物特征 `human` 操控（`benchmark_behavioral.py` `6/6` 通过：费茨定律 + 三次贝塞尔曲线、二维高斯热区偏移、双字母组击键节律与惯性滚轮）。 |
| **3. 环境隔离与风控接管**<br/>独立沙箱、熔断保护、人工接管闭环 | **控制台编排** | 窗口级独立 `user_data_dir`、Cookie 与代理隔离，代理出口时区/语言自动对齐；触发登录墙、限流或人机验证时立即停机熔断，留存任务页现场截图并一键唤起前台交由人工处理（不内置任何验证码破解或绕过机制）。 |
| **4. IP 声誉与账号权重**<br/>住宅 IP 纯净度、ASN 评分、养号周期、平台实时策略 | **外部部署资产** | 任何开源或商业浏览器内核均无法替脏 IP 或未养号的新账号兜底；真实业务的长期稳定性取决于洁净代理、合规操作节奏与前三层能力的共同配合。 |

---

## 核心二：本地优先环境管理与自动化控制

所有环境配置、加密凭证、Cookie 与可选的 AI 会话记录均保存在本机 `data/` 目录（`SQLite WAL`）。

```mermaid
flowchart TB
    subgraph UI["桌面端控制台（零构建 Web UI）"]
        direction LR
        Panel["环境、代理与 Cookie 管理<br/>本地凭证库 · TOTP · 多窗同步"]
        Viewport["内嵌 WebSocket 实时视口<br/>2x2 预览墙与交互接管"]
        AgentUI["可选多窗口 LLM 助手<br/>审批 / 自动 / Solo 三档模式"]
    end

    subgraph Core["本地守护服务 · FastAPI 127.0.0.1（22 个模块化 APIRouter）"]
        direction LR
        Security["Host 白名单 · Origin 校验<br/>恒定时间 Bearer Token 鉴权"]
        CDP["Python CDP 控制层 (cdp.py)<br/>Isolated World · 分段输入模拟"]
        Proxy["进程内 ProxyBridge (127.0.0.1)<br/>Fernet + Keychain / DPAPI 密钥保护"]
    end

    subgraph Kernel["隔离浏览器进程 · Moltskin Chromium (159.0.8154.59)"]
        direction LR
        P1["环境 1 · 独立 user_data_dir"]
        P2["环境 2 · 独立 user_data_dir"]
        P3["环境 N · 独立 user_data_dir"]
    end

    UI <-->|"HTTP / SSE / Binary WS"| Core
    Core <-->|"本地私有 DevToolsActivePort (127.0.0.1)"| Kernel
```

### 关键工程边界（C++ 内核 vs Python 控制层）

- **Python CDP 控制层（`moltskin/services/core/cdp.py`）**：通过各环境的本地 `DevToolsActivePort` 连接，避免调用 `Runtime.enable`、`Debugger.enable` 和 `Console.enable`；DOM 快照在 `Page.createIsolatedWorld` 中执行，鼠标移动、滚动和逐字按键通过 CDP `Input` 域派发 Chromium 原生 `isTrusted: true` 事件（轨迹插值与按键延时实现于 Python 层 `humanize.py` 以保持 C++ 补丁面精简，同时全部网络请求均走真 Chromium 159 原生 BoringSSL / HTTP/2 / HTTP/3 QUIC TLS 栈）。
- **本地认证桥 `ProxyBridge` 与 Fail-Closed 系统密钥保护（`secret_store.py`）**：代理密码、凭证库密码与 TOTP 密钥均使用 `Fernet` 加密落盘，主密钥在 macOS 上默认托管于 **Keychain**、在 Windows 上默认托管于 **DPAPI**（`MOLTSKIN_KEY_BACKEND=auto`）。当 macOS 钥匙串锁定或授权被拒绝时，系统严格执行 **Fail-Closed** 报错提示，绝不静默降级为明文密钥文件。运行时通过进程内 `127.0.0.1` 回环桥完成上游代理认证，代理密码不出现在 Chromium 命令行参数中。
- **非阻塞极速启动与 2,000 行幂等批量迁移（`geoip.py`、`table_import.py`、`profile_defaults.py`）**：直连出口 IP 时区/语言自动对齐采用多源并行竞速 + 后台过期刷新（`122–249 ms`），并可在设置中一键关闭 `direct_ip_probe_enabled` 实现离线/内网零等待秒开；表格导入支持单批最高 `2,000` 行（Excel / CSV / JSON / AdsPower / BitBrowser），采用逐行 `BEGIN IMMEDIATE` 独立事务、`external_id` 唯一索引安全续传，以及全局新建偏好模板（`manual` / `random_auto` / `random_macos` / `random_windows`）。
- **本地 API 安全边界与严格 CSP（`security.py`、`main.py`）**：强制校验回环 `Host` 白名单（防御 DNS Rebinding）、拦截跨站 `Origin`、使用 `hmac.compare_digest` 比对 Bearer Token（按本地桌面服务常规边界对同系统用户进程可见）；主控台 `/` 已完成零内联脚本模块化拆分并启用 `Content-Security-Policy: script-src 'self'`、`X-Frame-Options: DENY` 与 `Cache-Control: no-store`。
- **AI 中控数据流边界说明**：「本地优先」指环境配置、Cookie、凭证库与浏览器执行均在本地完成；当你为可选的 AI 中控配置**云端 LLM 接口**（DeepSeek / OpenAI / Claude）时，对话上下文与网页快照会发送至你指定的模型服务商。系统已内置三重防护：① 禁止向云端模型返回明文 6 位 TOTP 动态码；② `autofill_login` 强制校验当前页面域名白名单防止钓鱼页误填；③ System Prompt 明确将网页内容限定为不可信数据以防御 Prompt Injection。如需 100% 离线推理，可将接口指向本机 `127.0.0.1` 的 Ollama / LM Studio。
- **后台实时视口中继（`live_view.py`）**：通过本地二进制 WebSocket 转发页面帧和鼠标/滚轮/键盘/输入法事件，可在控制台内查看或接管多个窗口，减少频繁切换外部窗口的干扰。

<p align="center">
  <img src="../screenshots/live-multi-window-demo.gif" width="100%" alt="多窗口并发控制与内嵌实时视口演示">
</p>

### 内置工作台模块（Experimental · 实验扩展）

> 社媒运营、跨境电商、数据采集等垂直工作台属于 **Experimental / 社区共建模块**。核心团队优先保障浏览器内核、隔离底座、通用 Agent 原语与 Open-Core 扩展机制的稳定性。

在环境与内核管理之上，控制台内置了以下常用模块：
- **Open-Core 扩展加载机制（[架构说明](../ARCHITECTURE.md#open-core-extension-mechanism)）**：支持通过 `<app_root>/extensions/`、`MOLTSKIN_EXTENSION_DIRS` 或 Python `moltskin.extensions` Entry Point 动态挂载外部 FastAPI 路由、生命周期钩子、工作台导航、页面片段及隔离静态资源 `/ext/{id}/`，无需改动主仓核心代码。
- **表格批量迁移与全局默认模板**：支持从 Excel / CSV / JSON / AdsPower / BitBrowser 一次性迁移最多 `2,000` 个环境并按 `external_id` 幂等防重；全局默认模板支持“整套真机随机硬件 + 固定防关联配方”跨新建/批量/导入全链路复用。
- **代理池与命令解析**：支持常规代理格式及主流代理商 `curl` 命令直接粘贴解析、测速探针与按出口 IP 对齐时区/语言。
- **本地凭证库与 2FA**：按环境加密存储账密、生成 6 位 TOTP 动态码与表单自动填充。
- **窗口排列与同步器**：网格/横向/层叠窗口排布，以及主控到从控窗口的点击、滚动与跳转广播。
- **可选多窗口 LLM 助手**：支持任意 OpenAI-compatible 接口（DeepSeek、OpenAI、Claude 兼容网关、本地模型），按窗口分表保存上下文记忆，并支持关键操作人工审批确认。
- **Cookie、扩展、定时任务与内存休眠**：Cookie 导入/导出/跨环境复制、本地扩展管理、定时任务以及空闲窗口休眠释放内存。

<details>
<summary><strong>展开查看控制台主要界面截图</strong></summary>

| 环境与指纹配置 | 多窗口同步器 |
| :---: | :---: |
| <img src="../screenshots/create-profile.png" alt="环境与指纹配置"> | <img src="../screenshots/synchronizer.png" alt="多窗口同步器"> |

| 本地加密凭证库与 2FA | 代理池与代理命令解析 |
| :---: | :---: |
| <img src="../screenshots/social-vault.png" alt="本地加密凭证库"> | <img src="../screenshots/proxies.png" alt="代理池"> |

</details>

---

## 接入外部 AI Agent（`Antigravity` · `Claude` · `GPT / Codex` · `Cursor`）、MCP 与 Python SDK

Moltskin 同时支持**外部 AI Coding Agent 直接驱动隔离浏览器**，以及**控制台内置多窗口 AI 中控**（自由切换 **Claude**、**OpenAI GPT**、**DeepSeek** 或任意 OpenAI-compatible 网关）：

### 1. 一键安装 Skill 与批处理 CLI（`moltskin-browser`，推荐）

通过 [`moltskin-browser`](../../moltskin/browser_cli.py) 与 [`skills/moltskin-browser/SKILL.md`](../../skills/moltskin-browser/SKILL.md)，让 **Google Antigravity**、**Claude Code**、**OpenAI Codex（GPT）**、**Cursor** 直接操控你的隔离指纹窗口与独立登录态：

- **界面一键安装**：打开控制台 **设置 → 外部 AI Agent 接入**，一键安装 `~/.local/bin/moltskin-browser` 并自动写入 Antigravity、Claude Code、Codex（GPT）与 Cursor 的 Skill 目录。
- **或命令行安装**：
  ```bash
  uv run python -m moltskin.browser_cli install-skills
  ```
- **Experimental / 社区维护站点适配器（`moltskin-browser site`，暂停新增 · 欢迎 PR）**：现有站点适配器（GitHub / HN / Reddit / YouTube / Amazon / X / TikTok / Instagram / LinkedIn / 抖音 / Facebook / Threads）均标记为 **Experimental / 社区共建（不承诺 SLA）**。在 AI Agent 时代，通用 `snapshot_page` + `click` / `fill` / `upload` 原语已可直接驱动任意网站，我们不再继续手写脆弱的站点 DOM 适配器；现有适配器在页面改版时自动回退通用语义快照，并支持通过 `~/.moltskin/adapters/*.py` 热修复（详见 [站点适配器与容错架构](../SITE_ADAPTERS.md) 与 [CLI 命令大全](cli-reference.zh-CN.md)）：
  ```bash
  moltskin-browser site youtube search "AI agent" --limit 5 --format table
  moltskin-browser site hn top --limit 8 --format table
  moltskin-browser site amazon product B09B8V1LZ3
  moltskin-browser site list --format md
  ```
- **快慢双模自适应输入（`auto` · `fast` · `human`）—— 常规任务极速、社媒/高风控自动生物特征**：控制台右侧内置 AI 与外部 Agent（`moltskin-browser` CLI、`moltskin-mcp`、Python SDK、HTTP API）共用同一套底层 CDP 指针与击键引擎（`input_ops.py` + `input_mode.py`）。默认开启 **`--mode auto`**：访问普通网页、文档、表单、GitHub 或本地回环页面时自动走 **`fast` 高速直达模式**（零步间人为停顿，同时保留 `mousemove → mousedown → mouseup → click` 顺序与悬停弹窗拦截安全）；进入**社媒平台**（X / TikTok / Instagram / 小红书 / 抖音 / YouTube / LinkedIn / Reddit / B站 等）或**高风控电商/支付/登录页**（Amazon / Shopee / Shopify / PayPal / Stripe 及 `/login`、`/checkout`、`/2fa`）时自动无缝切换为 **`human` 生物特征拟人模式**（费茨定律 + 三次贝塞尔曲线、高斯热区偏移、双字母组击键节奏、惯性滚轮与随机停顿）。随时可通过 `--fast`、`--human`、`--mode auto|fast|human` 或脚本内 `set_input_mode(...)` 显式覆盖。
- **高省 Token 批量操控**：单次 heredoc 即可串行完成开窗复用、紧凑 `@N` / `loc=` DOM 快照（长页支持 `scope="viewport"` 视口优先裁剪）、事件驱动等待（`wait_for(..., state="visible|attached|hidden")`）与 `wait_for_human()` 人工接管（2FA/登录），与内置 AI 中控互不冲突：
  ```bash
  # 默认 --mode auto：普通页面极速直达，社媒/高风控页自动生物特征拟人
  moltskin-browser run <<'EOF'
  use_profile("YouTube · 频道主号")
  open_or_reuse_tab("https://www.youtube.com")
  log(snapshot_text(scope="viewport", max_elements=12))
  EOF

  # 强制全程极速（同时关闭步间停顿与拟人延迟，适合批量采集与本地 QA）：
  moltskin-browser run --fast -p "qa-sandbox" -c 'open_or_reuse_tab("https://example.com"); log(snapshot_text())'
  ```
- **控制台实时 Agent 接管标识**：自动识别调用方身份（Antigravity / Claude / Codex / Cursor），在运行中的窗口名称旁实时显示对应官方图标与接管状态。

### 2. MCP 服务（`moltskin-mcp`）

通过标准 MCP 协议将 **Google Antigravity、Claude Code、OpenAI Codex（GPT）、Cursor、Claude Desktop** 接入本地源码安装的 `.venv/bin/moltskin-mcp`（执行 `uv pip install -e . --no-deps` 后生成）或本地 [`mcp_server.py`](../../moltskin/services/core/mcp_server.py)：

```bash
# Claude Code 一行接入（自动读取本地运行端口与 api.token）
claude mcp add moltskin -- /path/to/Moltskin-Browser/.venv/bin/moltskin-mcp
```

<details>
<summary><strong>展开查看 Codex / Cursor / Claude Desktop 配置与 64 个内置 MCP 工具</strong></summary>

#### OpenAI Codex CLI（`~/.codex/config.toml`）
```toml
[mcp_servers.moltskin]
command = "/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp"
```

#### Cursor / Claude Desktop（`mcp.json`）
```json
{
  "mcpServers": {
    "moltskin": {
      "command": "/path/to/Moltskin-Browser/.venv/bin/moltskin-mcp"
    }
  }
}
```

| 能力域 | 工具列表 |
| :--- | :--- |
| **环境与指纹生命周期（13）** | `list_profiles`、`get_profile`、`create_profile`、`update_profile`、`trash_profile`、`batch_profiles`、`launch_profile`、`stop_profile`、`profile_status`、`verify_profile`、`run_self_test`、`reset_fingerprint`、`engine_info` |
| **代理与 GeoIP（8）** | `parse_proxy_text`、`test_proxy`、`get_direct_ip`、`assign_profile_proxy`、`align_profile_proxy`、`list_proxies`、`create_proxy`、`check_proxy` |
| **CDP 页面操控（16）** | `list_pages`、`new_page`、`close_page`、`navigate_page`、`navigate_history`、`wait_for_page`、`snapshot_page`、`move_mouse`、`click_page`、`hover_page`、`drag_page`、`scroll_page`、`fill_page`、`press_key`、`evaluate_page`、`screenshot_page` |
| **凭证、同步器与书签（7）** | `get_profile_totp`、`autofill_profile_login`、`paste_as_human`、`arrange_windows`、`broadcast_windows`、`warmup_profile`、`manage_bookmarks` |
| **登录态、扩展与定时调度（13）** | `get_cookies`、`set_cookies`、`copy_cookies`、`sync_profile_state`、`list_extensions`、`set_profile_extensions`、`list_schedules`、`create_schedule`、`run_schedule`、`list_groups`、`create_group`、`list_tags`、`stats` |

</details>

### 3. 3 行代码接入 Playwright / `browser-use` / Stagehand（隐身内核底座）

现有 Python / TypeScript 自动化与 AI Agent 脚本**一行业务逻辑都不用改**，通过 `client.cdp_session()`（底层调用 `GET /api/v1/profiles/{id}/cdp`）直接接管 Moltskin 的定制防检测隔离内核，与自带 `moltskin-browser` CLI 和 MCP 完全解耦、互不影响：

```python
# Playwright（Python）— 完整示例见 examples/playwright_stealth.py
with client.cdp_session(profile["id"]) as cdp_url:
    browser = p.chromium.connect_over_cdp(cdp_url)
    page = browser.contexts[0].pages[0]
```

```python
# browser-use — 完整示例见 examples/browser_use_stealth.py
with client.cdp_session(profile["id"]) as cdp_url:
    browser = Browser(config=BrowserConfig(cdp_url=cdp_url))
    agent = Agent(task="Summarize top 3 HN posts", llm=llm, browser=browser)
```

> 同样支持 **Stagehand（TypeScript）** 直接传入 `localBrowserLaunchOptions: { cdpUrl }`（完整示例见 [`examples/stagehand_stealth.ts`](../../examples/stagehand_stealth.ts)）。补丁 `0010` 已在内核 Blink/V8 Inspector 层抑制 Playwright / `browser-use` / Stagehand 附着 `Runtime.enable` 时的 `Error.prepareStackTrace` 探针泄漏；若需要彻底不发 `Runtime.enable` 的零附着模式，仍可无缝使用上方的 Moltskin 原生 Isolated World CLI 或 MCP。

### Python SDK 示例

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

## 真实生产背景与自动化上游跟进

- **项目背景与长期维护**：本项目由头部社媒运营公司 **Socialydia** 的技术负责人主导发起并长期维护，脱胎于真实多账号生产业务需求，并非一次性玩具或“野鸡魔改”。
- **解决 Chromium Fork「跟不上上游安全更新」的行业痛点**：历史上不少开源指纹浏览器因手动合并补丁和全量编译成本过高而停更，Moltskin 从工程架构上将跟进成本降到最低：
  - **10 组正交 C++ 补丁**（每个上游文件最多仅被 1 个补丁修改），大幅降低跨大版本 Rebase 冲突；
  - **自动化拉取与快速增量编译管线**（[`chromium/rebase_upstream.py`](../../chromium/rebase_upstream.py) + [`chromium/schedule_rebase.sh`](../../chromium/schedule_rebase.sh)）：支持定时自动拉取上游最新 Chromium 稳定版与安全补丁、自动重放补丁、基于本地编译缓存做 **Ninja 快速增量编译**（小版本安全更新数分钟即可完成构建），并自动跑完 `39/39` 项 C++ 能力探针验收；
  - **多版本内核仓库在线切换**（[`chromium/kernels_catalog.json`](../../chromium/kernels_catalog.json)）：当前已同步维护 **Chromium `159`（Stable）、`158`（Previous Stable）与 `156`（Extended Stable）** 三大主线内核，可在控制台内一键下载切换。

---

## 快速开始

### 方式一：macOS Apple Silicon `.dmg`（`v1.0.16`，Developer ID 签名与 Apple 公证）
1. 从 [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.16) 下载 [`Moltskin-1.0.16-macOS-arm64.dmg`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.16/Moltskin-1.0.16-macOS-arm64.dmg)（同页附带 `.sha256`）。
2. 打开镜像，将 **`Moltskin`** 拖入 **`Applications`**。
3. 在「应用程序」中启动 **`Moltskin`**（可在「设置 → 外观与语言」切换 20 种界面语言）。

### 方式二：Windows 10 / 11 x64（`v1.0.15`，安装向导 `.exe` 或便携 `.zip`）
1. 从 [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.15) 下载 [`Moltskin-1.0.15-Setup-x64.exe`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/Moltskin-1.0.15-Setup-x64.exe)（安装版）或 [`Moltskin-1.0.15-Windows-x64.zip`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.15/Moltskin-1.0.15-Windows-x64.zip)（免安装便携版，默认内置重编 Chromium `159.0.8154.59` 内核、Widevine CDM 支持与 Moltskin 窗口图标，可在 **设置 → 内核管理** 一键切换 `158` / `156`）。
2. 直接运行安装向导，或解压 `.zip` 至无中文和空格的可写目录后运行 **`Moltskin.exe`**（升级时保留 `data\` 目录可继承环境）。

### 方式三：Linux x86_64（`v1.0.8`，Ubuntu/Debian `.deb` 或便携 `.tar.gz`）
1. 从 [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.8) 下载 [`Moltskin-1.0.8-Linux-x64.deb`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.deb)（Ubuntu 22.04/24.04 与 Debian 桌面端首选）或 [`Moltskin-1.0.8-Linux-x64.tar.gz`](https://github.com/yushui2022/Moltskin-Browser/releases/download/v1.0.8/Moltskin-1.0.8-Linux-x64.tar.gz)（免安装便携包）。
2. 安装并启动：
   ```bash
   sudo apt install ./Moltskin-1.0.8-Linux-x64.deb
   moltskin
   ```
   *（`.deb` 会自动安装桌面应用菜单图标及 Ubuntu 24.04 所需的 `/etc/apparmor.d/moltskin` 沙盒规则。）*

### 方式四：从源码运行（macOS / Windows / Linux）

```bash
git clone https://github.com/yushui2022/Moltskin-Browser.git
cd Moltskin-Browser

uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
# 可选：注册 `moltskin`、`moltskin-browser` 与 `moltskin-mcp` CLI 命令：
uv pip install --python .venv/bin/python -e . --no-deps

# 指向你编译好的 Moltskin Chromium（编译指南见 chromium/README.md）：
export MOLTSKIN_CHROMIUM_BINARY="/path/to/Moltskin Browser.app"

# 启动桌面控制台与本地守护服务：
.venv/bin/python chromium/open_panel.py

# 或直接启动本地 HTTP/WebSocket 服务（http://127.0.0.1:8765）：
.venv/bin/python run.py
```

---

## 离线测试与可复核原生验收

### 一键独立公开验证脚本（零额外依赖，“你可以自己验”）

无需轻信仓库截图，安装 `Moltskin.app` / `Moltskin.exe` 后，仅用 Python 3.10+ 标准库即可在 1 分钟内独立验证本机二进制、38 项 C++ 补丁、双窗口指纹/存储隔离、第三方检测站实时结果与本地 API 安全边界，并导出 `verify-report.md`、`verify-report.json` 与现场截图：

```bash
# 全量独立验证（自动发现本机已安装的 Moltskin Chromium，含 SannySoft / CreepJS / BrowserScan）：
python3 scripts/verify_moltskin.py

# 纯离线 10 秒快验（二进制与 38 项 C++ 探针 + 双窗口隔离 + 本地 API 安全边界）：
python3 scripts/verify_moltskin.py --offline

# 通过你自己的住宅/家宽代理实测外网检测站：
python3 scripts/verify_moltskin.py --proxy socks5://user:pass@host:port
```

### 外部 AI Agent 操控对比实测（`moltskin-browser` vs `ego-lite`，可一键复现）

#### 1. 可复现 25 轮表单与操控链路测速（`2026-12-12`）

基于同一台 macOS arm64 机器、同一套回环测试页（[`scripts/agent_form_bench.py`](../../scripts/agent_form_bench.py)，完整方案见 [docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md](../AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md)），对标 `ego-browser 0.6.4.33`（Chromium `158`）。每轮依次完成：导航 → 快照 → 填 2 个文本框 → 选 `<select>` 下拉框 → 勾选复选框 → 点击保存 → 核对回执 `1|Case|Oslo|de|true`（确保不漏填、不重复提交）→ 点击触发 `140 ms` 异步详情并等待结果呈现。

> **双模式与公平说明**：Moltskin 现已默认启用 **`--mode auto`**（普通表单/文档/本地页自动走 `fast`，社媒与高风控平台自动走 `human` 生物特征）。下表列出 Moltskin **`fast` 模式**（无头 / 可视窗口）、`ego-browser 0.6.4.33` 以及刻意保留完整拟人节律的 `human` 参考数据。两边内核版本（`159` vs `158`）与窗口模式存在客观差异；孤立单步填字/选下拉 `ego-browser` 略快，而 Moltskin 在端到端批处理表单、视口快照、事件等待与多窗口并发上明显领先。

| 测试指标（未注明默认 25 轮中位数） | Moltskin（`fast`） | `ego-browser 0.6.4.33` | 说明 |
| :--- | :---: | :---: | :--- |
| **表单填写 + 下拉 + 勾选 + 保存校验（无头）** | **`119 ms`** | — | 完整保留 `mousemove → mousedown → mouseup → click` 与悬停弹窗安全 |
| **表单 + `140 ms` 异步等待全程（无头）** | **`284 ms`** | `~455 ms` | 同页较 `ego-browser` 快约 38% |
| **表单填写 + 下拉 + 勾选 + 保存校验（可视窗口）** | **`152 ms`** | — | 真实可见桌面窗口 |
| **表单 + `140 ms` 异步等待全程（可视窗口）** | **`328 ms`**（`P95: 372 ms`） | `~455 ms` | 可视窗口下仍较 `ego-browser` 快约 28% |
| **独立 CLI 冷启动接回原标签读快照（15 轮）** | **`175 ms`** | `360 ms` | 快约 2 倍，适合外部 Agent 多轮短命令调用 |
| **4 窗口并发读快照（12 轮）** | **`12 ms`** | — | 4 窗口并行读取且逐窗标记核对零串台 |
| **单步进程归属安全校验（100 次）** | **`0.017 ms`**（`psutil`） | — | 每步实时核验 PID 归属（保留 `ps` 回退） |
| **按钮消失/替换后的失效 `@ref` 拦截** | **`48 ms`** | — | 绝不静默重排编号或误点替换按钮 |
| **3,001 个按钮长页滚到底取视口控件（12 轮）** | **`8.5 ms`** | — | `scope="viewport"` 先按视口过滤再截断上限 |
| **`wait_for` 等待期间标签页被关闭** | **`~140 ms`** 报错 | — | 立即返回明确错误，不傻等超时或误跟其他标签页 |
| **生物特征 `human` 模式参考（`--paced`，5 轮）** | `~5.7 s` | N/A | 刻意不压缩，用于在社媒与高风控页保持真实人类轨迹与击键节奏 |

本地一键复现（针对任意已创建的 Moltskin 测试环境）：

```bash
python -m scripts.agent_form_bench --profile bench-eval --rounds 25
python -m scripts.agent_form_bench --profile bench-eval --rounds 5 --paced
```

#### 2. 10 题对抗式跨域与公网实测观测值（`2026-12-10`）

单机同环境实测观测值（macOS arm64 · 由 Codex CLI 基于同一双源本地夹具独立跑完 10 题对抗测试，**仅比拼纯网页操控质量与速度**，不含指纹伪装、代理隔离与 `site` 捷径 API）。完整评测协议与本地测试夹具见 [docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md](../AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md) · [scripts/agent_bench_fixture.py](../../scripts/agent_bench_fixture.py)。

| 测试场景 | Moltskin（`human` 拟人） | Moltskin（`--fast` 极速） | `ego-lite`（`0.6.4.33`） | 实测说明 |
| :--- | :--- | :--- | :--- | :--- |
| **多控件表单（`httpbin.org/forms/post`）** | `11.23 s` CLI（`605` 快照字符） | **`1.93 s`** CLI（`605` 字符） | `2.23 s` CLI（`1,395` 字符） | 原生带 `<label>` 可访问命名，快照字符省 2.3 倍 |
| **长页快照与滚动（Hacker News）** | **`7,385` 字符**（`4.42 s`） | **`7,385` 字符**（**`3.52 s`**） | `36,685` / `44,429` 字符（`3.67 s`） | 快照体积小 5–6 倍；2,000 行大表快照仅 `13.6 ms` |
| **富文本替换 + 拖拽 + Canvas 坐标点击** | `5.40 s`（一次 `HIT`） | **`0.55 s`**（一次 `HIT`） | `1.29 s`（需补滚动稳定校验） | `contenteditable` 全替换 + 指针拖拽 + `<canvas>` 命中 |
| **三标签并发快速切换与状态保持** | `6.35 s` | **`1.32 s`** | `2.09 s` | 跨标签零串台、零输入丢失 |
| **跨域 OOPIF `<iframe>`（`@N` 填入 / 点击）** | `1.61 s` / `0.83 s` | `24 ms` / **`25 ms`** | **`12 ms`** / `87 ms` | 零子帧 JS 注入（`DOM.getFrameOwner` + 原生无障碍树） |
| **未声明意外 `alert()` / `confirm()` 恢复** | `523 ms`（`UNEXPECTED_DIALOG`） | `67 ms`（`UNEXPECTED_DIALOG`） | **`60 ms`**（保留弹窗待处理） | 自动安全解除阻塞，随后 `15–37 ms` 立即可读页 |
| **慢加载导航超时 -> 直接读回原页** | `23.5 ms` | `23.5 ms` | **`13.3 ms`** | 超时主动发 `Page.stopLoading`，不阻塞后续快照 |
| **26,000 px 超长整页 PNG 截图** | `445 ms`（**中段与底部全完整**） | `445 ms`（**中段与底部全完整**） | `322 ms`（中段与底部截断） | `4096×4096` 无滚动瓦片拼接 |
| **公开书店端到端盲测（`books.toscrape.com`）** | `28.37 s` 墙钟（`5.81 s` CLI） | **`17.57 s`** 墙钟（`3.89 s` CLI） | `20.11 s` 墙钟（**`3.51 s`** CLI） | 双方书名、价格、库存与 UPC 准确率均 100% |
| **暖态单次快照微延迟** | `10.05 ms` | `10.05 ms` | **`1.91 ms`** | 短连接本地 CDP vs 常驻 Node 守护进程 |

**当前仍落后于 `ego-lite` 的已知点**：（1）高频单步微延迟（`~10 ms` vs `~2 ms`，批量脚本中被摊薄）；（2）多层跨域套跨域 iframe（当前已支持常见直接嵌入 OOPIF）；（3）原生浏览器窗口内的浮动 AI 光标标签与用户鼠标点击即时抢占接管。

### 开发者 CI 与全量原生验收

```bash
# 离线 Lint、字节码编译与回归测试（与 GitHub Actions CI 一致）：
uv tool run ruff check --select E9,F chromium moltskin tests
uv run python -m compileall -q chromium moltskin tests
MOLTSKIN_CHROMIUM_BINARY=/nonexistent uv run pytest -q

# 针对指定 Chromium 二进制运行全套原生测试并生成 build-manifest.json 与 JUnit 证据包：
uv run python chromium/run_native_acceptance.py \
  --binary "/path/to/Moltskin Browser.app/Contents/MacOS/Chromium" \
  --evidence-dir data/native-evidence \
  --min-capabilities 35 --min-tests 100
```

---

## 目录结构

```text
Moltskin/
├── chromium/                 # Chromium 159.0.8154.59 构建、上游 Rebase、SLA 与原生验收脚本
│   └── patches/              # 0001..0010 共 10 组正交 C++ 子系统补丁（105 个 Chromium 文件，+6,034/-89 行 diff）
├── moltskin/
│   ├── _chromium/            # 打包随 Python 安装包分发的命名空间化内核目录与校验工具
│   ├── _platforms/           # 跨平台进程、窗口与目录锁适配层（macOS / Windows / Linux）
│   ├── services/core/        # FastAPI 核心服务、ProxyBridge、Fernet/系统密钥库、Sans-I/O cdp_ops、Python CDP 与 MCP（64 工具）
│   ├── services/routers/     # 22 个模块化业务域 FastAPI APIRouter
│   └── client.py             # Python SDK 客户端
├── packages/js/              # 零依赖 Node.js / TypeScript SDK 与 CLI
├── release/                  # macOS 公证 DMG 打包脚本与 Windows 启动器 / Inno Setup 脚本
├── web/                      # 零构建控制台前端（index.html）、20 语言 i18n 与起始页
└── tests/                    # 离线单元/API/安全边界测试与原生 Chromium 回归测试
```

## 社区共建

本项目热烈欢迎大家通过 [GitHub Issues](https://github.com/yushui2022/Moltskin-Browser/issues) 和 Pull Request 共同协作开发，后续也将逐步转向**由社区共同开发与维护**。

欢迎扫码加入 **Moltskin 浏览器微信交流群（Moltskin浏览器开发群）**，一起交流指纹配置、多账号防关联经验、AI Agent 自动化玩法与源码共建（二维码 **2026 年 12 月 26 日前有效**；如已过期，请在 [GitHub Issues](https://github.com/yushui2022/Moltskin-Browser/issues) 留言获取最新入群码）：

<p align="center">
  <img src="../wechat-group-qr.png" width="240" alt="Moltskin 浏览器微信交流群二维码">
</p>

> **群规与合规提示**：交流群仅限开源技术讨论（Chromium 内核补丁、指纹隔离、MCP/Agent 接入、Bug 反馈与 PR 协作）。**严禁**群内推销代理/VPN、买卖账号、兜售第三方付费打包版或讨论灰黑产违规用途，违者直接移出；本项目免费开源，官方维护者不会私聊收费或售卖任何账号与节点。

感谢 [LINUX DO](https://linux.do) 社区的开源分享精神与讨论反馈。

---

## 开源协议

MIT License — 详见 [LICENSE](../../LICENSE)、[NOTICE](../../NOTICE) 与 [TRADEMARK.md](../../TRADEMARK.md)。

---

## 免责与合规声明

1. **技术中立与合法用途**：本项目为完全免费的 MIT 开源软件，用于浏览器内核隐私保护研究、多环境 QA 测试以及合法合规的 AI / 自动化工作流探索。
2. **合规限制与无网络服务**：严禁在违反使用者所在地法律法规的场景下使用本项目（包括在中国大陆地区违规使用或针对中国大陆境内系统实施未授权访问）。本软件仅为本地浏览器环境管理工具，**不包含、亦不提供任何 VPN、代理或跨境联网服务**。
3. **按原样提供与责任自负**：本软件按“原样（AS IS）”提供，不作任何明示或暗示担保；使用者需自行承担全部合规义务、第三方平台条款遵守与法律责任。
4. **商标隔离与第三方商业化免责**：**MIT 协议仅授权源代码，不授予 `Moltskin` 名称、Logo 或官方背书权**（详见 [TRADEMARK.md](../../TRADEMARK.md)）。任何第三方基于本源码进行的商业化、二次包装、魔改分发或售卖行为，均**必须更名换标并显著标明为非官方衍生版本**，且由该第三方自行承担全部法律、安全与售后责任，与本项目及作者无任何关联。
5. **官方唯一渠道与安装包验真**：本项目唯一官方开源发布地址为 [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases)。官方 macOS 安装包均具备 Apple Developer ID 签名与公证，各平台发行包均附 `SHA-256` 校验值。请勿轻信无官方签名、校验不符或第三方付费打包的魔改版本，维护者不对任何非官方版本提供技术支持或安全担保。
