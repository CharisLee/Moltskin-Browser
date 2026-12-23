# 独立验证、基准测评与平台维护范围

[English](../VERIFICATION.md) · **简体中文** · [返回中文 README](README.zh-CN.md)

本文汇总 Moltskin 的一键自验脚本、商业风控四层能力边界、全量基准测评索引、跨平台成熟度矩阵以及开发者 CI / 原生验收命令。

---

## 1. 一键独立公开验证脚本（零额外依赖）

无需轻信仓库截图，安装 `Moltskin.app` / `Moltskin.exe` 后，仅用 Python 3.10+ 标准库即可在 1 分钟内独立验证本机二进制、`39/39` 项 C++ 补丁、双窗口指纹/存储隔离、第三方检测站实时结果与本地 API 安全边界，并导出 `verify-report.md`、`verify-report.json` 与现场截图：

```bash
# 全量独立验证（自动发现本机已安装的 Moltskin Chromium，含 SannySoft / CreepJS / BrowserScan）：
python3 scripts/verify_moltskin.py

# 纯离线 10 秒快验（二进制与 C++ 能力探针 + 双窗口隔离 + 本地 API 安全边界）：
python3 scripts/verify_moltskin.py --offline

# 通过你自己的住宅/家宽代理实测外网检测站：
python3 scripts/verify_moltskin.py --proxy socks5://user:pass@host:port
```

---

## 2. 基准测评与实测报告索引

| 测评模块 | 核心实测结果 | 本地复现脚本 / 命令 | 完整报告 |
| :--- | :--- | :--- | :--- |
| **综合基准跑分套件** | Speedometer 3.1（`32.90`）、MotionMark 1.3.1（`6,081.51`）、JetStream 3.0（`438.83`）、20 项指纹表面与主线程/Worker 一致性（`20/20`）、6 项拟人行为遥测（`6/6`）、CDP 延迟与安全自检（`12/12`） | `uv run python chromium/benchmark_fingerprint.py` | [docs/BENCHMARKS.md](../BENCHMARKS.md) |
| **外部 Agent 操控对比（vs `ego-lite`）** | 25 轮表单链路（无头 `119 ms` / 可视 `152 ms`，含 `140 ms` 异步等待 `284 ms` / `328 ms` vs `~455 ms`）、4 窗口并发快照 `12 ms`，以及 10 题对抗式跨域与公网盲测（快照体积省 `2–6×`、`26,000 px` 整页完整拼接、跨域 OOPIF 点击 `25 ms`） | `python -m scripts.agent_form_bench --profile bench-eval --rounds 25` · [`scripts/agent_bench_fixture.py`](../../scripts/agent_bench_fixture.py) | [docs/AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md](../AGENT_CONTROL_BENCHMARK_VS_EGOLITE.md) |
| **公开指纹检测站观测** | BrowserScan（真实度 `100%`、`Bot Detection: No`）、CreepJS（`0% Headless / 0% Stealth`、Worker 一致）、Rebrowser（0 红 0 黄）、Sannysoft（`31/0`）、BotD（`false`）、AreYouABot（`22/22` 全假）、BrowserLeaks WebRTC（`No Leak`） | `python3 scripts/verify_moltskin.py` | [docs/fingerprint-verification-report.md](../fingerprint-verification-report.md) |
| **Chromium `159` 内核补丁覆盖** | 10 组正交 C++ 子系统补丁（`0001`–`0010`）+ V8 控制台预览抑制、`39/39` 项原生探针与上游自动化跟进 SLA | `uv run python chromium/verify_upstream.py` | [chromium/README.md](chromium-README.zh-CN.md) · [fingerprint-coverage.zh-CN.md](fingerprint-coverage.zh-CN.md) · [UPSTREAM_SLA.md](../../chromium/UPSTREAM_SLA.md) |
| **架构与安全边界** | 三层架构解耦（内核 / Agent / 插件）、22 个模块化业务域 FastAPI APIRouter、Open-Core 插件加载、Fail-Closed Keychain/DPAPI 与 AI 数据边界 | `uv run pytest -q tests/test_docs_consistency.py` | [docs/ARCHITECTURE.md](../ARCHITECTURE.md) · [SECURITY.md](../../SECURITY.md) |

---

## 3. 商业风控四层能力边界

商业 WAF 与平台风控（Cloudflare、Akamai、DataDome 及社媒/电商风控引擎）并不会只看浏览器指纹，而是综合评估以下四层信号。Moltskin 将软件层可控的前三层全部开源、量化、可独立复现，同时清晰划出第四层的外部环境边界：

| 商业风控评估层 | 归属层 | Moltskin 已实现并可量化复现的能力 |
| :--- | :---: | :--- |
| **1. 协议栈与内核一致性**<br/>TLS/JA3/H2/H3、跨 API 与 Worker 指纹、CDP 隐身 | **浏览器内核** | 真 Chromium `159` BoringSSL 协议栈 + 10 组 C++ 补丁（`0001`–`0010`）+ V8 控制台预览抑制，`39/39` 原生探针、`20/20` 多表面与主线程/Worker 一致性测试（`benchmark_fingerprint.py`），以及 `rebrowser-bot-detector` 零 `Runtime.enable` 泄漏隐身。 |
| **2. 输入与行为遥测**<br/>`isTrusted` 事件、鼠标动力学、击键节律、惯性滚动 | **操控引擎** | 默认 `--mode auto` 在社媒与高风控登录/支付/电商页自动切换生物特征 `human` 操控（`benchmark_behavioral.py` `6/6` 通过：费茨定律 + 三次贝塞尔曲线、二维高斯热区偏移、双字母组击键节律与惯性滚轮）。 |
| **3. 环境隔离与风控接管**<br/>独立沙箱、熔断保护、人工接管闭环 | **控制台编排** | 窗口级独立 `user_data_dir`、Cookie 与代理隔离，代理出口时区/语言自动对齐；触发登录墙、限流或人机验证时立即停机熔断，留存任务页现场截图并一键唤起前台交由人工处理（不内置任何验证码破解或绕过机制）。 |
| **4. IP 声誉与账号权重**<br/>住宅 IP 纯净度、ASN 评分、养号周期、平台实时策略 | **外部部署资产** | 任何开源或商业浏览器内核均无法替脏 IP 或未养号的新账号兜底；真实业务的长期稳定性取决于洁净代理、合规操作节奏与前三层能力的共同配合。 |

---

## 4. 平台成熟度与核心 / 实验边界

### 平台成熟度矩阵

| 平台 | 当前发布状态 | 内核与分发形态 | 当前验证范围 |
| :--- | :--- | :--- | :--- |
| **macOS (`arm64`)** | **Beta（`v1.0.16`）** | 主力 10 组补丁 Chromium `159`（`v116` + V8 隐身；`158`/`156` 归档）· Developer ID 签名与 Apple 公证 `.dmg` | 本机真机编译 + `39/39` C++ 能力探针 + 成熟检测站真网实测（Rebrowser 0 红 0 黄、Sannysoft `31/0`、BotD `false`、AreYouABot `You are human!`、CreepJS `0% headless / 0% stealth`、BrowserLeaks WebRTC `No Leak`）+ 4 路 Playwright 操控验证 + 右侧 AI 多模态实测与 Playwright UI `58/58` 已随 [v1.0.16](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.16) 发布 |
| **Windows (`x64`)** | **Beta（`v1.0.15`）** | 主力 10 组补丁 Chromium `159`（`158`/`156` 归档）· Inno Setup `.exe` 与便携 `.zip`（未签名，已备好 Azure Trusted Signing 钩子，详见 [docs/windows-code-signing.md](../windows-code-signing.md)） | 重编 Windows `159` 内核（`v115`）、`38/38` C++ 能力探针、Widevine CDM、`tzdata` 时区修复与 Moltskin 窗口/任务栏图标已随 [`v1.0.15`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.15) 发布（附 `SHA256SUMS.txt`） |
| **Linux (`x86_64`)** | **Beta（`v1.0.8`）** | 主力 10 组补丁 Chromium `159.0.8154.59` · Ubuntu/Debian `.deb` 与免安装 `.tar.gz`（亦支持通过 `chromium/build_linux.py` 源码编译） | Ubuntu 24.04 x86_64 真机编译 + `37/37` C++ 能力探针 + 真实桌面与 Xvfb 验收已随 [`v1.0.8`](https://github.com/yushui2022/Moltskin-Browser/releases/tag/v1.0.8) 发布（附 `SHA256SUMS-linux.txt`） |

### 核心能力 vs. 实验扩展边界

| 层级 | 包含范围 | 维护承诺 |
| :--- | :--- | :--- |
| **Core（主力维护）** | 10 组 C++ 补丁 Chromium `159` 主线（`158`/`156` 按需归档）、环境/代理/Cookie/凭证物理隔离、Fail-Closed 更新器与便携口令备份、Scoped Token + 每环境 ACL，以及 **15 个核心 MCP/CLI 浏览器原语**（`list/create/launch/stop_profile`、`assign_profile_proxy`、`navigate/snapshot/click/fill/hover/scroll/press_key/upload/screenshot/wait_for_page`）。 | 持续维护、回归测试覆盖、优先修复 Bug。 |
| **Experimental / 社区共建** | 针对特定站点的 DOM 适配器（`moltskin/site_adapters/`：X/TikTok/IG 等）、垂直工作台（社媒运营、跨境电商、数据采集）、Open-Core 扩展挂载机制（`extensions_loader.py`）及上层业务封装工具。 | 尽力而为、不承诺 SLA；AI Agent 可直接通过通用 `snapshot_page` + `click`/`fill`/`upload` 驱动任意网站，欢迎社区 PR。 |

### 生产维护与自动化上游跟进

- **真实生产背景**：由头部社媒运营公司 **Socialydia** 技术负责人发起并长期维护，服务真实多账号业务场景。
- **自动化上游同步**：基于 10 组正交 C++ 补丁（每个上游源文件最多只被 1 个补丁修改），配合 [`chromium/rebase_upstream.py`](../../chromium/rebase_upstream.py) 与 [`chromium/schedule_rebase.sh`](../../chromium/schedule_rebase.sh) 实现快速增量 Ninja 重编与多版本内核目录切换（[`chromium/kernels_catalog.json`](../../chromium/kernels_catalog.json)）。

---

## 5. 开发者 CI 与全量原生验收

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
