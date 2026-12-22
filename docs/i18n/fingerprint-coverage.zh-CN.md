[English](../../chromium/fingerprint-coverage.md) · **简体中文**

# Moltskin Chromium 指纹能力对照

当前锁定版本为 Chromium `159.0.8154.59`（10 个正交 C++ 子系统补丁 `0001..0010`，由原 42 个增量补丁合并，共改动 106 个 Chromium 文件、`+6,175 / -89` 行 diff / `8,746` 行补丁总长，并附带 V8 子仓补丁 `patches/v8/0001-v8-inspector-suppress-console-preview.patch`）。`159.0.8154.59` 预编译内核已发布至 **macOS `arm64`**（`v1.0.15` / `v115` 内核已实装全部 **39 项**原生能力探针，含 `moltskin-widevine-cdm-path` 与 300+ 系统出厂字体白名单）与 **Windows `x64`**（`v1.0.12` / `chromium-kernels`）；全部 **39 项**原生能力探针（含 `moltskin-widevine-cdm-path`、`moltskin-quit-on-last-window-close`、`moltskin-font-filter-profiles`、`moltskin-webgpu-limits`、`moltskin-webgl-gpu-families`、`moltskin-webrtc-native-stats`、`moltskin-runtime-enable-stealth` 与 `moltskin-profile-badge`）已在 macOS `arm64` 真机验证并在源码补丁中就绪；Linux `x86-64` 可通过 [`chromium/build_linux.py`](../../chromium/build_linux.py) 从源码构建（历史 `158.0.8127.88` 曾在 Ubuntu `x86-64` 验证双环境隔离及 Canvas 2D / WebGL 读取限制，Linux `159` 真机验证持续补齐中）。

Chromium 环境可按窗口选择运行平台、架构、屏幕尺寸、像素比和 WebGL 显卡型号，不再固定报告本机操作系统或 GPU。Canvas 2D 与 WebGL 像素噪声、AudioContext 指纹噪声可按环境开启，面板还可以分别限制 Canvas 2D 读取、WebGL 显卡调试信息、本机字体枚举、音视频采集和网站定位。[锁定版本](../../chromium/upstream.json) · [上游安全 SLA](../../chromium/UPSTREAM_SLA.md) · [Chromium 启动器](../../moltskin/services/core/chromium.py)

## 面板预览与正常窗口

面板的「本地兼容性预览」在临时离线页面读取所选系统、平台版本和处理器架构。「打开」会启动该环境自己的 Chromium 进程。正常窗口现在也可以选择「运行平台与架构」，内核通过 `--moltskin-platform=windows:10.0.0:x86_64` 同步 `navigator.platform`、User-Agent、`navigator.userAgentData` 的高熵值，以及 HTTP `Sec-CH-UA-Platform`、`Sec-CH-UA-Platform-Version`、`Sec-CH-UA-Arch`、`Sec-CH-UA-Bitness` 请求头。实测 Windows、macOS 和 Linux 三种预设的 JS 读数与请求头一致。[平台设置回归](../../tests/test_chromium_platform_settings.py) · [离线预览](../../moltskin/services/core/platform_preview.py) · [正常窗口启动器](../../moltskin/services/core/launcher.py)

下表按正常窗口填写。`chromium/launch_preview.py` 是额外的原生命令行启动工具，面板的两个按钮均有各自的服务端入口。[命令行启动工具](../../chromium/launch_preview.py)

## 网页可读的指纹面

“未实现”指在本分支中找不到把相应预设应用到 Chromium 环境的设置、启动逻辑或补丁。网页仍可能通过上游接口读到来自浏览器或操作系统的值。[内核补丁](../../chromium/patches/) · [面板配置校验](../../moltskin/services/core/main.py)

| 项目 | 按环境修改指纹值 | 已验证的行为与剩余缺口 |
|---|---|---|
| Navigator 的设备、平台、浏览器版本、语言等属性 | 网站语言、UA、平台与已安装内核可选 | 页面、`DedicatedWorker`、`SharedWorker` 与 `ServiceWorker` 统一使用窗口的网站首选语言、时区、UA、平台预设与高熵 Client Hints，`Intl` 默认区域与跨进程 `navigator.connection`（`rtt`/`downlink`）确定性盐值同步。移动端预设优先推荐与 Chromium BoringSSL `JA3/JA4` 原生同源的 Android Chrome 画像。[平台设置回归](../../tests/test_chromium_platform_settings.py) · [全 Worker 与 WebRTC 回归](../../tests/test_chromium_worker_webrtc_and_clientrects.py) |
| CPU 并发数和设备内存 | 可限制报告上限或按环境指定 | 限制模式仍保留 `<=4` 兼容行为；`--moltskin-hardware-concurrency` / `--moltskin-device-memory` 可精确覆盖 Window、Worker 和 `Device-Memory` / `Sec-CH-Device-Memory`。默认使用宿主值，配合每环境硬件种子打散同机关联。[硬件画像回归](../../tests/test_chromium_hardware_anticorrelation.py) · [限制回归](../../tests/test_chromium_hardware_reporting.py) |
| 屏幕尺寸、分辨率、像素比 | 可选择屏幕预设 | 每个窗口可选 `WIDTHxHEIGHTxDEPTH@DPR` 预设；`screen.width/height/availWidth/availHeight/colorDepth`、`devicePixelRatio`、`device-width`/`device-height`/`resolution` 媒体查询同步。产品预设按平台设置 `availHeight`：Windows/Linux 模拟任务栏，macOS 模拟菜单栏与 Dock，窗口外框尺寸仍由「启动窗口大小」单独控制。[实机回归](../../tests/test_chromium_screen.py) |
| 窗口内外尺寸 | 启动外框尺寸和屏幕预设可选 | 可选择启动时的实际窗口宽高，启动后仍能手动调整。网页内部可用的高度受工具栏影响。虚拟屏幕尺寸、色深和像素比由「屏幕分辨率与像素比」单独设置。[屏幕回归](../../tests/test_chromium_screen.py) |
| Canvas 2D 像素读取与导出 | 可选择像素噪声或限制读取 | 开启噪声后，仅对文字、路径、渐变和抗锯齿边缘做稀疏的单通道 ±1 扰动，Alpha 不变；纯色块、单像素和 `putImageData` 区域保持逐字节原样。`getImageData`、裁剪读取、`toDataURL`、`toBlob` 和 `OffscreenCanvas` 使用同一噪声坐标与 unpremultiplied 像素，解码后逐像素一致；半透明像素因预乘往返舍入保持原样。限制读取会让 2D 像素读取和画布导出返回权限错误。[像素噪声回归](../../tests/test_chromium_canvas_noise.py) · [读取限制回归](../../tests/test_chromium_graphics_privacy.py) |
| WebGPU 适配器信息与容量上限 | 随 WebGL 显卡预设与芯片档位对齐 | `navigator.gpu.requestAdapter()` 后 `adapter.info.vendor/architecture/device` 与 WebGL 预设一致；同时在启用 `--moltskin-webgl-profile` 时（能力位 `moltskin-webgpu-limits`）按所选 GPU 档位向下收敛 `maxBufferSize`、`maxStorageBufferBindingSize` 与 `maxColorAttachmentBytesPerSample`（如基础 M1–M5 / Intel 集显 ≤ 1 GiB、Apple Pro / 桌面独显 ≤ 2 GiB、Max/Ultra ≤ 4 GiB），避免高内存宿主机伪装低配芯片时通过 WebGPU 容量上限露馅。 |
| WebGL 厂商/型号、参数、扩展、上下文属性、着色精度 | 可选择显卡预设、开启像素噪声，也可限制调试扩展 | 可选择 Apple（M1–M5）、Intel、NVIDIA 或 AMD 显卡预设，覆盖 `WEBGL_debug_renderer_info` 返回的未遮蔽厂商和型号；**同系统与跨系统预设统一**按 GPU/OS 硬件家族选择 5 套实测参数表（`windows-intel`、`windows-nvidia`、`windows-amd`、`macos-apple`、`linux-mesa`），分别对齐 WebGL1/2 极限值（`MAX_TEXTURE_SIZE`、`MAX_VIEWPORT_DIMS`、`MAX_SAMPLES`、`ALIASED_POINT_SIZE_RANGE`、UBO 上限/对齐等）、各家族扩展白名单（如 Windows D3D11 过滤 ASTC/ETC/PVRTC/`WEBGL_shader_pixel_local_storage`，Apple Metal 保留原生扩展），且仅对 Windows 家族输出 D3D11 HLSL `WEBGL_debug_shaders`。遮蔽值仍为 `WebKit` / `WebKit WebGL`。在 WebGL 1 和 2 中也可关闭该扩展，网页与专用 Worker 均受策略约束，普通 3D 绘图和像素读取仍可用。开启像素噪声后，`readPixels` 与 `toDataURL` 按同一套 top-down 坐标扰动，`readPixels` 翻转后与导出图像逐像素一致；`gl.clear()` 均匀底色保持原样，绘制调用后才启用噪声。上下文属性与着色精度仍无环境级预设。[显卡回归](../../tests/test_chromium_webgl_info.py) · [像素噪声回归](../../tests/test_chromium_canvas_noise.py) · [扩展限制回归](../../tests/test_chromium_graphics_privacy.py) |
| AudioContext 样本与指纹 | 可开启音频噪声 | 开启后，`OfflineAudioContext` 渲染结果和 `decodeAudioData` 得到的动态样本带约 `±1e-5` 的连续扰动；纯静音、前导静音和 `ConstantSourceNode` 直流信号保持精确原值。`AnalyserNode` 的浮点与字节频域/时域共用同一扰动值，字节读数严格等于浮点读数的量化结果；静音时频域为 `-Infinity`、字节频域为 0、时域为 0/128。听感不可闻，同一环境图案稳定，不同环境不同。[音频噪声回归](../../tests/test_chromium_audio_noise.py) |
| 语音合成声音列表与播放速率 | Windows 平台预设按语言生成 | 仅选择跨系统 Windows 平台预设时，网站首选语言为 `en-US`、`en-GB`、`ja-JP`、`de-DE`、`fr-FR` 或 `zh-CN` 会返回一组稳定的 Windows 风格本地语音，并设置默认语音；macOS/Linux 或未选平台时保留宿主语音。语音播放速率仍由页面控制，实际合成质量取决于宿主 TTS 后端。[语音回归](../../tests/test_chromium_speech.py) |
| 麦克风、摄像头、扬声器数量 | 可阻止采集或返回每环境虚拟清单 | 阻止模式不返回输入设备；标准模式无权限时返回三种标准设备类型但空标识，有权限时返回每环境稳定的虚拟麦克风/摄像头/扬声器、标签和 64 位设备/分组 ID，不暴露宿主真实设备或 OBS/BlackHole。[硬件画像回归](../../tests/test_chromium_hardware_anticorrelation.py) |
| HTTP User-Agent、Accept-Language 与 Navigator 联动 | UA、语言和平台可按窗口设置 | Chromium 将窗口设置的 UA 用于 HTTP `User-Agent` 和 `navigator.userAgent`。留空时，平台预设会生成对应系统的默认 UA。首选语言应用到 HTTP `Accept-Language` 和 Navigator。Client Hints 的平台、版本、架构和位数随平台预设同步。[平台设置回归](../../tests/test_chromium_platform_settings.py) |
| WebRTC 协议层地址 | 固定代理时禁用非代理 UDP + 虚拟代理 `srflx` 候选合成 | 有代理时强制启用 `disable_non_proxied_udp` 阻断本机直连 UDP/STUN 泄漏；配合 `--moltskin-webrtc-public-ip=<exit_ip>` 在内核层同步合成 mDNS `host` 与代理公网 `typ srflx` 候选，统一覆盖 `onicecandidate`、全部 `m=` 媒体段 SDP `c=IN` 地址以及 `RTCPeerConnection.getStats()`（`RTCLocalIceCandidateStats` 采用 Chromium 原生 `"I"+8位` Base62 确定性 ID、桌面级 `network_type` `"ethernet"`/`"wifi"`、SDP `network-cost` `10`/`50` 及按种子派生的 RFC 5245 优先级，自动剥离 `0.0.0.0`/`::` 占位地址）；IPv6 出口走原生 `relay` 通道保护。[WebRTC 与定位回归](../../tests/test_chromium_geolocation_and_webrtc_ip.py) · [getStats 同步回归](../../tests/test_chromium_worker_webrtc_and_clientrects.py) |
| 定位坐标、时区和区域语言 | 时区、网站首选语言与代理经纬度拟真可选 | 时区应用于该窗口页面、`DedicatedWorker`、`SharedWorker` 与 `ServiceWorker` 的日期计算和 `Intl` 时区。网站首选语言同步到 `navigator.language`、HTTP `Accept-Language` 和渲染进程 ICU 默认区域。定位支持阻止、自定义经纬度或按代理出口自动附加环境级确定性微偏移（`--moltskin-geolocation`）。 |
| Battery API | 桌面画像固定为插电 | 返回 `charging=true`、`chargingTime=0`、`dischargingTime=Infinity`、`level=1`，避免同机多窗口在同一秒暴露相同电量。[硬件画像回归](../../tests/test_chromium_hardware_anticorrelation.py) |
| 字体列表、字体度量与 ClientRects | 目标系统完整出厂字体底座（`windows` / `macos` / `linux`）+ 单窗口确定性可选字体差异池 + 按实际解析字体哈希的原生 `float32` 亚像素微扰 | 跨系统画像与同系统 `local_fonts="restricted"` 画像（在具备 `moltskin-font-filter-profiles` 能力的内核上）均会对 CSS `font-family`、Canvas `measureText`、`document.fonts.check()`、`WorkerGlobalScope.fonts.check()` 与 `FontFace(local(...))` 应用两层目标系统白名单：（1）保留目标系统完整出厂核心字体及常规字重子族（macOS 实测 313+、Windows 10/11 覆盖 92+ 出厂核心族），避免过度裁剪成极简假机特征；（2）按每个窗口固定种子从系统官方可选语言包与常见大众办公/开源字体池中按 `.ttc`/软件包成对抽样放行，使同机多窗口拥有自然差异且重启稳定的字体清单，同时 100% 屏蔽个人小众自装字体并完整保留系统 CJK、Emoji 与远程 `@font-face` 网页字体；开启画布防关联噪声时，TextMetrics 亚像素微调严格按**实际解析出的底层字体族**（`PlatformData().FontFamilyName()`）哈希而非原始 CSS 字符串，确保被过滤/不存在字体回退到通用字体后宽度逐 bit 一致、不触发 Canvas 测宽误报。[字体回归](../../tests/test_chromium_font_filter.py) · [ClientRects 回归](../../tests/test_chromium_worker_webrtc_and_clientrects.py) |
| 原生环境标识（工具栏 + Dock/任务栏） | 零网页 DOM 注入 | 通过 `--moltskin-profile-label`、`--moltskin-dock-badge`、`--moltskin-badge-color` 在浏览器原生 Chromium Views 工具栏与 macOS Dock / Windows 任务栏绘制环境胶囊徽章（能力名 `moltskin-profile-badge`），完全不修改网页 DOM、不注入扩展或 Content Script。 |
| 其他常见表面 | 端口扫描防护与画布读取权限 | 默认阻断远程网页通过子资源或 WebSocket 探测 `127.0.0.1` 本地回环端口（`--moltskin-port-scan-protection`）；可按窗口限制 Canvas 2D 像素读取和图像导出，或开启稳定像素噪声。[像素噪声回归](../../tests/test_chromium_canvas_noise.py) · [图形隐私说明](chromium-README.zh-CN.md#图形隐私) |

实机回归分别覆盖了[字体与排版](../../tests/test_chromium_font_rendering.py)、[图形与离线音频](../../tests/test_chromium_graphics_audio.py)、[媒体采集](../../tests/test_chromium_media_capture.py)和[定位](../../tests/test_chromium_geolocation.py)。

## 自动化隐身与反检测边界

> 注：Moltskin 当前仅维护自研 Chromium 内核（早期对照过的 Camoufox 引擎已移除）；下表按能力项逐条标明哪些由 C++ 内核补丁实现、哪些位于 Python CDP 控制层，以及尚未验收的边界。

| 清单项 | 自编 Chromium 的情况 |
|---|---|
| Page Agent 主世界隔离、frame 执行上下文泄漏 | **Python 控制层实现**（`moltskin/services/core/cdp.py`）**+ C++ 内核补丁**（`0010-cdp-and-automation-stealth.patch`）：Moltskin 自研 CLI/MCP 通过 `127.0.0.1` 私有 `DevToolsActivePort` 连接，彻底避免调用 `Runtime.enable` / `Debugger.enable` / `Console.enable`（DOM 快照运行在 `Page.createIsolatedWorld` 隔离世界，点击/输入通过 CDP `Input` 域派发）；外部 Playwright/Puppeteer/`browser-use` 客户端即使发送 `Runtime.enable`，内核 Blink/V8 Inspector 层也会抑制 `Error.prepareStackTrace` 副作用泄漏。[MCP 页面控制回归](../../tests/test_mcp_page_control.py) |
| `navigator.webdriver`、`Runtime.enable` 隐身与自动化提示栏 | **C++ 内核补丁实现**（`0010-cdp-and-automation-stealth.patch`，570 行，7 个文件 + `patches/v8/0001-v8-inspector-suppress-console-preview.patch`）配合 `--moltskin-hide-webdriver`：在 Blink/Content 层关闭 `AutomationControlled` 与自动化提示条（主线程与 Worker 读取均为 `false`），在 Blink/V8 Inspector 层提供零副作用 `Error` 镜像描述，并在 `V8RuntimeAgentImpl::messageAdded` 中通过 `suppressConsolePreview()` 关闭实时 `generatePreview`，即使使用原版 Playwright `connect_over_cdp` 也彻底消除 `Error.prepareStackTrace`、`stack` getter 与 `console.table` 预览耗时泄漏（Pixelscan / FingerprintJS），同时保留页面正常读取 `err.stack` 与 Playwright 绑定。[实机回归](../../tests/test_chromium_webdriver.py) · [CDP 控制回归](../../tests/test_mcp_page_control.py) |
| 无头模式指针类型一致性 | Moltskin Chromium 尚无有头与无头指针行为的专项对照。 |
| 缩放与 meta viewport 兼容性 | 当前 Chromium 补丁集没有对应变更，缩放与视口兼容性未单独验收。 |
| 非默认屏幕与窗口尺寸 | 两个环境可分别选择启动时的窗口外框尺寸，见[双窗口实机回归](../../tests/test_chromium_region.py)；Chromium 窗口还可单独设置虚拟屏幕尺寸、色深和像素比，见[屏幕回归](../../tests/test_chromium_screen.py)。 |
| 重新启用 Firefox Fission | Chromium 使用 Site Isolation。Mac 测试中，同源 iframe 与父页面共用渲染目标，跨站 iframe 出现独立的渲染目标。该结果覆盖本次两个本地站点的测试场景。[Chromium Site Isolation](https://www.chromium.org/Home/chromium-security/site-isolation/) · [渲染目标说明](https://developer.chrome.com/docs/extensions/reference/api/debugger#frames) |
| 重新启用 PDF.js | Chromium 内置查看器使用 PDFium。Mac 实测可打开本地双页 PDF，查看器正确显示总页数 2。[Chromium PDF 组件](https://raw.githubusercontent.com/chromium/chromium/main/pdf/README.md) |
| 其他可能暴露信息的配置属性 | 原条目没有列出属性名及预期行为，无法逐项判定。 |
| 拟人鼠标移动 / 击键 / 滚动 | 位于 Python 控制层的 CDP 调度实现（`moltskin/services/core/cdp.py` 与 `social_accounts.py`），**不在** Chromium C++ 内核中，也不是另一套底层输入栈。 |

PDF 与跨站 iframe 验收使用正常启用沙箱的本机无头 Chromium。Linux 产物、有头模式以及不同 GPU 或音频硬件仍需分别验收。[PDF 与站点隔离回归](../../tests/test_chromium_platform.py) · [平台设置回归](../../tests/test_chromium_platform_settings.py)
