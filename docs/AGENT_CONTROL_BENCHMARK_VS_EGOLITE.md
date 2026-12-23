# 外部 AI Agent 操控基准测评报告（`moltskin-browser` vs `ego-lite`）

本文汇总 **Moltskin (`moltskin-browser`)** 与 **`ego-browser` (`ego-lite 0.6.4.33`)** 在同一台 macOS arm64 机器、同一套本地双源回环夹具及公开站点上的**纯网页操控实测数据**（不含指纹隔离、多账号代理池及 `site` 捷径加成），并保留完整的一键复现协议与测试夹具命令。

---

## 一、25 轮表单与操控链路实测（`2026-12-12`）

基于 [`scripts/agent_form_bench.py`](../scripts/agent_form_bench.py) 连续执行 25 轮：导航 → 快照 → 填 2 个文本框 → 选 `<select>` 下拉框 → 勾选复选框 → 点击保存 → 核对回执 `1|Case|Oslo|de|true`（校验零漏填、零重复提交）→ 点击触发 `140 ms` 异步详情并等待结果呈现。

> **双模说明**：Moltskin 默认启用 `--mode auto`（常规页面与表单自动走 **`fast`** 极速通道，社媒与高风控平台自动切换 **`human`** 生物特征轨迹）。下表展示 `fast` 模式与 `ego-browser 0.6.4.33` 的直接对比，以及刻意保留完整人类节律的 `human` 模式参考值。

| 测试指标（未注明默认 25 轮中位数） | Moltskin (`fast`) | `ego-browser 0.6.4.33` | 实测优势与说明 |
| :--- | :---: | :---: | :--- |
| **表单填写 + 下拉 + 勾选 + 保存校验（无头）** | **`119 ms`** | — | 保留 `mousemove → mousedown → mouseup → click` 完整事件序与悬停弹窗安全 |
| **表单 + `140 ms` 异步等待全程（无头）** | **`284 ms`** | `~455 ms` | 同页快约 **38%** |
| **表单填写 + 下拉 + 勾选 + 保存校验（可视窗口）** | **`152 ms`** | — | 真实可见桌面窗口 |
| **表单 + `140 ms` 异步等待全程（可视窗口）** | **`328 ms`** (`P95: 372 ms`) | `~455 ms` | 可视窗口下仍快约 **28%** |
| **独立 CLI 冷启动接回原标签读快照（15 轮）** | **`175 ms`** | `360 ms` | 快约 **2.0×**，适合外部 Agent 多轮短命令调用 |
| **4 窗口并发读快照（12 轮）** | **`12 ms`** | — | 4 窗口并行读取且逐窗核对零串台 |
| **单步进程归属安全校验（100 次）** | **`0.017 ms`** (`psutil`) | — | 每步实时核验 PID 归属 |
| **失效 `@ref` 拦截耗时** | **`48 ms`** | — | 元素移除/替换立即报错，杜绝静默重排与误点 |
| **3,001 按钮长页底部视口快照（12 轮）** | **`8.5 ms`** | — | `scope="viewport"` 先按视口过滤再截断 |
| **`wait_for` 等待期间标签被关闭** | **`~140 ms`** 报错 | — | 快速显式报错，不傻等超时或误跟其他标签 |
| **生物特征 `human` 模式参考（`--paced`，5 轮）** | `~5.7 s` | N/A | 社媒/高风控页自动启用费茨/贝塞尔轨迹与击键节律 |

---

## 二、10 题对抗式跨域与公网端到端实测（`2026-12-10`）

由 Codex CLI 在同一台 macOS arm64 机器上基于统一双源本地夹具（[`scripts/agent_bench_fixture.py`](../scripts/agent_bench_fixture.py)）与公开网站独立运行 10 项对抗任务，两侧采用相同步骤：

| 测试场景 | Moltskin (`--fast`) | Moltskin (`human` 拟人) | `ego-lite` (`0.6.4.33`) | 关键差异 |
| :--- | :--- | :--- | :--- | :--- |
| **多控件表单（`httpbin.org/forms/post`）** | **`1.93 s`** CLI（`605` 字符） | `11.23 s` CLI（`605` 字符） | `2.23 s` CLI（`1,395` 字符） | 原生 `<label>` 语义命名，快照字符省 **2.3×** |
| **长页快照与滚动（Hacker News）** | **`7,385` 字符**（**`3.52 s`**） | **`7,385` 字符**（`4.42 s`） | `36,685` / `44,429` 字符（`3.67 s`） | 快照 Token 开销降 **5–6×**；2,000 行大表快照 `13.6 ms` |
| **富文本替换 + 拖拽 + Canvas 坐标点击** | **`0.55 s`**（一次 `HIT`） | `5.40 s`（一次 `HIT`） | `1.29 s`（需补滚动稳定校验） | `contenteditable` 全替换 + 拖拽 + `<canvas>` 一次命中 |
| **三标签并发快速切换与状态隔离** | **`1.32 s`** | `6.35 s` | `2.09 s` | 跨标签零串台、零输入丢失 |
| **跨域 OOPIF `<iframe>`（`@N` 填入 / 点击）** | `24 ms` / **`25 ms`** | `1.61 s` / `0.83 s` | `12 ms` / `87 ms` | 零子帧 JS 注入（`DOM.getFrameOwner` + 无障碍树） |
| **未声明意外 `alert()` / `confirm()` 恢复** | `67 ms` (`UNEXPECTED_DIALOG`) | `523 ms` (`UNEXPECTED_DIALOG`) | `60 ms`（保留弹窗） | 自动安全解除阻塞，随后 `15–37 ms` 立即可读页 |
| **慢加载导航超时 -> 读回原页** | `23.5 ms` | `23.5 ms` | `13.3 ms` | 超时主动发 `Page.stopLoading`，不阻塞后续快照 |
| **26,000 px 超长整页 PNG 截图** | `445 ms`（**全程完整**） | `445 ms`（**全程完整**） | `322 ms`（中段与底部截断） | `4096×4096` 无滚动瓦片拼接，整页无截断 |
| **公开书店端到端任务（`books.toscrape.com`）** | **`17.57 s`** 墙钟（`3.89 s` CLI） | `28.37 s` 墙钟（`5.81 s` CLI） | `20.11 s` 墙钟（`3.51 s` CLI） | 双方书名、价格、库存与 UPC 准确率均 **100%** |

### 核心结论

- **Moltskin 核心优势**：批处理与端到端任务更快（表单全链路快 28%–38%、独立 CLI 冷启接回快 2×）、语义快照体积省 **2.3×–6×**（大幅降低 AI Agent 上下文 Token 成本）、26,000 px 整页截图完整无截断、跨域 OOPIF 零 JS 注入点击更快、多窗口并行快照 `12 ms`，并叠加内核级多账号指纹隔离与自适应生物特征拟人输入。
- **架构权衡参考**：单次孤立微操作延迟（`~10 ms` 短连接本地 CDP vs `~2 ms` 常驻 Node 进程）在 heredoc 批处理下被完全摊薄。

---

## 三、本地一键复现指南

### 1. 复现 25 轮表单与异步链路测速

启动本地 Moltskin 服务并准备测试环境（如 `bench-eval`），在仓库根目录运行：

```bash
python -m scripts.agent_form_bench --profile bench-eval --rounds 25
python -m scripts.agent_form_bench --profile bench-eval --rounds 5 --paced
```

脚本会临时拉起回环 HTTP 服务并预热 1 轮，随后输出毫秒级中位数与每轮原始耗时，结束时仅关闭本次测试标签页。

### 2. 复现 10 题双源对抗测试夹具

```bash
# 启动统一双源本地测试夹具（输出 main_url 与 cross_origin_url）
python3 ./scripts/agent_bench_fixture.py &
echo "agent-benchmark-upload-payload" > /tmp/bench-upload.txt
```

10 项测试场景覆盖：
1. **T1**：Wikipedia 跨回合 `@N` 引用持久化与搜索回车提交 + 历史后退；
2. **T2**：`https://httpbin.org/forms/post` 多控件 `<label>` 语义识别与表单提交；
3. **T3**：长页滚动、视口折叠感知及 Hacker News 整页 vs 视口快照 Token 对比；
4. **T4**：单/双层嵌套 Shadow DOM + 同源 iframe + 跨域 OOPIF iframe + 1.2s 动态延迟元素；
5. **T5**：原生 `<select>`、可见/隐藏 `<input type="file">` 上传、三类 JS 阻塞弹窗、`target="_blank"` 新标签与 Blob/HTTP 下载；
6. **T6**：`contenteditable` 富文本全替换 + Drag & Drop 拖拽 + `<canvas>` 坐标精准命中；
7. **T7**：已删除元素的失效 `@ref` 快速报错与慢加载页面超时恢复；
8. **T8**：三标签并发快速切换与输入状态隔离；
9. **T9**：长页视口截图与 26,000 px 整页拼接截图完整性；
10. **T10**：`https://books.toscrape.com/` Mystery 分类端到端筛选与详情提取。

### 3. 测试完成后清理

```bash
moltskin-browser run --profile "bench-eval" -c 'pid=session.active_profile_id; stop_profile(pid); client.delete_profile(pid, delete_data=True)'
rm -f /tmp/bench-upload.txt
```
