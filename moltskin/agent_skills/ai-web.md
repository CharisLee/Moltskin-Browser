---
name: ai-web
title: AI 网页（Claude / ChatGPT / Gemini 稳定窗口）
summary: 为 Claude、ChatGPT、Gemini 等 AI 网站准备防封稳定窗口，并在其中做网页端对话操作。
workspace: ai_web
tools: list_profiles, launch_profile, assign_profile_proxy, navigate_page, snapshot_page, type_text_human, click_element, autofill_login, read_window_memory, save_window_memory
---
# AI 网页

## 什么时候用
用户要在 Claude / ChatGPT / Gemini / Grok / Perplexity / DeepSeek 等网页端工作，或检查这些窗口的稳定性。

## 要点
- 这类窗口追求**稳定**：固定出口 IP、WebRTC 只走代理、同宿主硬件画像。不要随意换代理或内核，换之前先问用户。
- 一个 AI 站点对应一个固定窗口，不要把多个站点混在同一个窗口里。
- 登录只用 `autofill_login`，且必须是官方登录域名。
- 把用户的使用习惯（常用模型、提示词模板）存到该窗口记忆的 `facts`。
- 不在这些窗口里做批量爬取或高频自动化，容易触发风控。
