"""Declarative OpenAI/Anthropic function-calling tool schemas for the Side Agent."""

from __future__ import annotations

from typing import Any

READ_ONLY_TOOLS = frozenset(
    {
        "list_profiles",
        "get_profile_detail",
        "list_pages",
        "snapshot_page",
        "screenshot_page",
        "compare_windows_snapshots",
        "parse_proxy_text",
        "read_window_memory",
        "save_window_memory",
        "load_skill",
        "search_scrape_endpoints",
        "run_scrape",
        "export_data_table",
        "create_profile",
        "list_calendar_posts",
        "check_proxy_purity",
    }
)



_MAX_SNAPSHOT_WINDOWS = 8
_INPUT_MODE_SCHEMA = {
    "type": "string",
    "enum": ["auto", "human", "fast"],
    "description": "输入模式：auto（默认，社媒/高风控/登录页自动启用生物特征拟人轨迹与击键，普通页面与常规任务自动走快速直达模式）、human（强制拟人生物特征）、fast（强制快速直达）。",
}
_SNAPSHOT_READ_PARAMETERS = {
    "text_offset": {"type": "integer", "minimum": 0, "description": "默认 0；续读时传上次返回的 next_text_offset。"},
    "requested_fields": {
        "type": "array", "maxItems": 12, "items": {"type": "string", "minLength": 1, "maxLength": 80},
        "description": "核对具体字段时传入页面上的字面标签；在整篇正文中查找第一处命中，返回原文片段。命中标签本身不能证明读到了值。",
    },
    "scope": {
        "type": "string",
        "enum": ["all", "viewport"],
        "description": "可选：默认 all；传 viewport 时先按当前可视视口过滤交互控件，再应用元素上限。",
    },
}

AGENT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_profiles",
            "description": "查询当前所有指纹浏览器窗口环境（返回序号 seq、profile_id、名称、社媒平台 social_platform、推断平台 inferred_platforms、账号用户名 account_username、运行状态 status、代理 IP、运行中窗口的实时打开标签页 open_tabs，以及该窗口是否存有独立记忆 has_memory）。运行中窗口自动排在最前；支持中英文平台名（如 抖音/douyin、小红书/xiaohongshu、B站/bilibili、油管/youtube、推特/x）。操作前优先调用以复用已有/运行中窗口。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "可选：按名称、账号用户名、备注、已打开标签页标题/URL 或中文平台名模糊筛选"},
                    "platform": {"type": "string", "description": "可选：按社媒平台筛选，如 douyin/抖音, xiaohongshu/小红书, tiktok, x, instagram, facebook, reddit, youtube, bilibili"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_account_choice",
            "description": "当匹配到多个候选账号无法唯一确定，或者需要让用户在界面卡片上直观勾选要操作的一个或多个窗口时，调用此工具向用户弹出「可勾选账号选择卡片」。",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "向用户展示的选择提示语，如：检测到您有多个社媒账号，请勾选本次要操作的窗口："},
                    "candidate_profile_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "候选窗口的 profile_id 列表",
                    },
                    "allow_multiple": {"type": "boolean", "description": "是否允许用户同时勾选多个窗口，默认 true"},
                },
                "required": ["question", "candidate_profile_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_window_memory",
            "description": "读取指定浏览器窗口的独立持久记忆（包括该账号的人设定位 persona、标准作业流程 sop_playbook、记忆事实库 facts、上次访问网址及最近操作历史 recent）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_window_memory",
            "description": "为指定浏览器窗口保存或更新独立长期记忆（例如用户交代的账号人设、标准作业流程 SOP、发帖语言风格、赛道标签、运营禁忌或重要状态）。不同窗口的记忆完全独立隔离。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "persona": {"type": "string", "description": "可选：更新该窗口账号的整体人设/风格定位描述"},
                    "sop_playbook": {
                        "type": "string",
                        "description": "可选：保存或更新该窗口的标准作业流程 SOP（常用入口 URL、跑通的操作步骤顺序、关键选择器与避坑提示）",
                    },
                    "key": {"type": "string", "description": "可选：结构化记忆条目的键名（如 发帖语言、常用标签、内容禁忌）"},
                    "value": {"type": "string", "description": "可选：结构化记忆条目的内容"},
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": "读取某个业务模块的操作手册（详细流程、该模块可用的工具清单、红线与注意事项）。接到属于某个模块的任务时先调用一次；可用技能名见系统提示里的「可用技能目录」。",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "技能名，如 data-scrape、social-ops、base-env、ecommerce、ai-web、memory"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_scrape_endpoints",
            "description": "在「采集接口市场」里查找可用的数据采集接口（覆盖 YouTube/TikTok/Instagram/X/Reddit/Amazon/Facebook 等 12 个平台、190+ 接口）。按平台、类型或关键词筛选，最多返回 15 条，返回每个接口的 action、是否需要参数、登录要求。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "可选：关键词，如 字幕、粉丝、评论、热榜、商品"},
                    "platform": {"type": "string", "description": "可选：平台，如 youtube、tiktok、instagram、reddit、amazon、facebook、threads、hn、github"},
                    "category": {"type": "string", "description": "可选：类型 key，如 search、trending、user_info、post、comment、transcript、shop、jobs、hashtag、live、ads、relation、utility"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 15},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_scrape",
            "description": "运行一个采集接口并返回结构化结果（先用 search_scrape_endpoints 确认 platform 与 action）。需要浏览器的接口在没有已记住的采集窗口时，会返回 needs_window_choice 和候选窗口：此时必须先问用户用哪个窗口或新建，不要自己替用户选。遇到登录墙、验证码或限流会返回提示，必须停止并告知用户，不要重试或绕过。",
            "parameters": {
                "type": "object",
                "properties": {
                    "platform": {"type": "string"},
                    "action": {"type": "string"},
                    "query": {"type": "string", "description": "关键词 / @账号 / 链接 / ID，视接口而定"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 30, "description": "默认 8"},
                    "profile": {"type": "string", "description": "可选：用户选定的采集窗口名称。不填时：若已记住采集窗口就直接用，否则会返回候选窗口让你先问用户（公共直连接口不需要窗口）"},
                    "new_window": {"type": "boolean", "description": "用户选择新建采集窗口时设为 true：使用（必要时创建）名为「数据采集」的共用窗口"},
                    "allow_account_window": {"type": "boolean", "description": "仅当用户明确同意使用绑定了社媒账号的运营窗口时才设为 true"},
                },
                "required": ["platform", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_data_table",
            "description": "将任意结构化数据渲染为对话内的交互式数据卡片，提供表格预览、JSON 视图以及一键导出 Excel (.xlsx) / CSV / JSON / Markdown 文件。无论数据来自 run_scrape、run_browser_steps 手动抓取还是你的整理汇总，只要用户需要表格、Excel、CSV 或 JSON 导出，必须调用此工具（切勿回复无法生成 .xlsx 或只贴纯文本 CSV）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "数据表标题 / 导出文件名前缀，例如 Amazon_Kitchen_BestSellers"},
                    "rows": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "结构化数据行列表，每行是一个键值对字典（列名 -> 值）",
                    },
                    "summary": {"type": "string", "description": "可选：数据来源或简要说明"},
                },
                "required": ["title", "rows"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_profile",
            "description": "由 AI 创建一个全新的独立指纹浏览器窗口（自动开启 Canvas/Audio 指纹噪声隔离，默认归入指定模块）。严禁在已有同平台运行中或已有窗口可用时盲目重复新建；仅当用户明确要求新建窗口或当前窗口被风控/地区受限需要全新环境时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "新窗口名称，例如 亚马逊采集-新窗"},
                    "module": {
                        "type": "string",
                        "enum": ["scraper", "social", "ai_web", "ecommerce"],
                        "description": "所属模块，默认 scraper（数据采集）",
                    },
                    "startup_url": {"type": "string", "description": "可选：窗口启动页网址"},
                    "allow_collect": {"type": "boolean", "description": "是否同时允许直接用于数据采集（默认 true）"},
                    "force_new": {"type": "boolean", "description": "默认 false；仅当用户明确要求在已有同平台运行窗口之外再新建第二个窗口时传 true"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "launch_profile",
            "description": "在后台静默启动单个指定的指纹浏览器环境，并将实时画面回传到控制台内嵌小窗口（保持后台不动，不跳到前台覆盖控制台）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "batch_launch_profiles",
            "description": "同时在后台静默启动多个指纹浏览器环境，并将所有窗口实时画面回传到控制台内嵌监视器。默认保持后台静默不跳前；仅当用户明确要求把外部桌面窗口平铺到屏幕时才传 arrange_layout。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要同时打开的多个窗口 profile_id 列表",
                    },
                    "arrange_layout": {
                        "type": "string",
                        "enum": ["none", "grid", "horizontal", "cascade"],
                        "description": "默认传 none（保持后台静默不跳前）；仅当用户明确要求在桌面上排列外部窗口时才传 grid / horizontal / cascade",
                    },
                },
                "required": ["profile_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "batch_dispatch_windows",
            "description": "多窗口真并发编排器：同时在多个浏览器窗口后台静默并发执行跳转、自动填表、拟人鼠标点击、差异化文案逐字输入或滚轮浏览（所有目标窗口在同一时刻同步驱动，控制台四宫格可同时看到双鼠/多鼠移动与炫彩边框）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "tasks": {
                        "type": "array",
                        "description": "每个窗口的独立并发子任务列表",
                        "items": {
                            "type": "object",
                            "properties": {
                                "profile_id": {"type": "string"},
                                "url": {"type": "string", "description": "可选：先跳转到该网址"},
                                "autofill": {"type": "boolean", "description": "可选：是否自动填入该窗口托管的账密/2FA"},
                                "click_selector": {"type": "string", "description": "可选：以贝塞尔拟人鼠标曲线点击的元素 CSS 选择器"},
                                "selector": {"type": "string", "description": "可选：输入目标框的 CSS 选择器"},
                                "text": {"type": "string", "description": "可选：为该窗口单独定制并逐字拟人输入的文案草稿"},
                                "clear": {"type": "boolean", "description": "输入前是否清空原内容"},
                                "scroll_y": {"type": "number", "description": "可选：惯性滚轮上下滑动像素距离（正数向下）"},
                                "key": {"type": "string", "description": "可选：按下指定键盘按键（如 Enter, Tab, Escape）"},
                                "input_mode": _INPUT_MODE_SCHEMA,
                                "purpose": {
                                    "type": "string",
                                    "enum": ["navigate", "focus_input", "publish_or_submit", "other"],
                                    "description": "若 click_selector 是点击最终发布/提交按钮，必须传 publish_or_submit",
                                },
                            },
                            "required": ["profile_id"],
                        },
                    },
                    "input_mode": _INPUT_MODE_SCHEMA,
                    "arrange_layout": {
                        "type": "string",
                        "enum": ["none", "grid", "horizontal", "cascade"],
                        "description": "默认传 none 保持外部窗口静默不动；仅当用户明确要求排列桌面窗口时才传布局",
                    },
                },
                "required": ["tasks"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_windows_snapshots",
            "description": f"并发读取各窗口当前页面的正文、URL、标题与可选截图。每批最多 {_MAX_SNAPSHOT_WINDOWS} 个不同窗口，更多窗口须分批全部读取。若字段未出现且 next_text_offset 非空，并发调用 snapshot_page，用各窗返回的 target_id 和偏移续读同一标签页。滚动不会翻动正文分页。页面读取数与截图数分开计数，两者均不表示字段已读全。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_ids": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": _MAX_SNAPSHOT_WINDOWS,
                        "description": "按读取顺序列出不同窗口的 ID。",
                        "items": {"type": "string", "minLength": 1},
                    },
                    **_SNAPSHOT_READ_PARAMETERS,
                },
                "required": ["profile_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_profile",
            "description": "关闭正在运行的指纹浏览器窗口并保存便携登录态。",
            "parameters": {
                "type": "object",
                "properties": {"profile_id": {"type": "string"}},
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "arrange_windows",
            "description": "将当前打开的多个桌面浏览器窗口一键整齐排列在屏幕上。",
            "parameters": {
                "type": "object",
                "properties": {
                    "layout": {"type": "string", "enum": ["grid", "horizontal", "cascade"]},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "navigate_page",
            "description": "在已打开的浏览器窗口中跳转到指定网址（若窗口内已有同站点标签页，会自动复用该标签页）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "url": {"type": "string"},
                    "target_id": {"type": "string", "description": "可选：指定要跳转的标签页 target_id"},
                },
                "required": ["profile_id", "url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "snapshot_page",
            "description": "读取单窗页面标题、URL、正文和交互元素（默认 scope=viewport 仅返回当前可视区控件，翻页后再读下一屏；需整页控件时传 scope=all）。每个元素附带带新鲜度与节点指纹守卫的 ref（snap-ref:...），后续 click_element / type_text_human 优先传 ref 可防页面变动误点。若字段未出现且 next_text_offset 非空，传回同一 target_id 和该偏移续读，并核对 URL 是否仍是同一页面。偏移为空且没有证据时应报告未读到。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "target_id": {"type": "string", "description": "指定标签页；续读时使用首次结果中的 target_id。"},
                    **_SNAPSHOT_READ_PARAMETERS,
                    "scope": {
                        "type": "string",
                        "enum": ["viewport", "all"],
                        "description": "可选：默认 viewport（先按当前可视视口过滤交互控件，再应用元素上限）；需要整页控件时传 all。",
                    },
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screenshot_page",
            "description": "截取目标浏览器窗口的实时画面；展示给用户的同时，多模态模型可直接查看画面内容（适用于识别页面图片、海报、图表、二维码、视觉布局与报错）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "target_id": {"type": "string", "description": "可选：指定标签页 target_id"},
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wait_for_page",
            "description": "等待页面满足指定 CSS 选择器、状态（visible/attached/hidden）、文本或 URL 子串条件。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "selector": {"type": "string"},
                    "text": {"type": "string"},
                    "url_contains": {"type": "string"},
                    "state": {"type": "string", "enum": ["visible", "attached", "hidden"], "description": "选择器等待状态，默认 visible"},
                    "target_id": {"type": "string"},
                    "timeout": {"type": "number"},
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "autofill_login",
            "description": "自动识别当前登录页的用户名框、密码框、2FA 验证码框，并以拟人击键节奏填入该环境已托管的账密与实时 6 位 2FA 验证码。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "submit": {"type": "boolean"},
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_profile_totp",
            "description": "获取目标窗口当前实时的 6 位 2FA 动态验证码及剩余有效秒数。",
            "parameters": {
                "type": "object",
                "properties": {"profile_id": {"type": "string"}},
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_text_human",
            "description": "在当前页面输入贴文、评论或表单内容（零 paste 剪贴板事件；默认 input_mode=auto，社媒/高风控页自动走真人双字母组击键节奏，普通任务自动快速输入；支持用户在确认卡片中直接在线微调文案）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "text": {"type": "string", "description": "要输入的正文内容"},
                    "selector": {"type": "string", "description": "目标输入框 CSS 选择器；已聚焦可留空"},
                    "clear": {"type": "boolean"},
                    "input_mode": _INPUT_MODE_SCHEMA,
                },
                "required": ["profile_id", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_element",
            "description": "点击页面元素（默认 input_mode=auto：社媒/高风控页自动使用费茨定律与三次贝塞尔拟人曲线，普通任务自动快速点击）。注意：点击最终「发布/Post/Tweet/发送/提交」按钮时，purpose 必须传 'publish_or_submit'！",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "selector": {"type": "string", "description": "目标元素：优先传 snapshot_page 返回的 ref（snap-ref:...），自动校验页面新鲜度、节点身份与遮挡；也兼容 CSS 选择器或 text=..."},
                    "input_mode": _INPUT_MODE_SCHEMA,
                    "purpose": {
                        "type": "string",
                        "enum": ["navigate", "focus_input", "publish_or_submit", "other"],
                    },
                },
                "required": ["profile_id", "selector"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scroll_page",
            "description": "上下滑动页面浏览内容（默认 input_mode=auto：社媒/高风控页自动走惯性衰减滚轮，普通任务自动快速滚动）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "delta_y": {"type": "number"},
                    "input_mode": _INPUT_MODE_SCHEMA,
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press_key",
            "description": "在当前窗口按下指定键盘按键（如 Enter, Tab, Escape, Backspace；支持 input_mode=auto/human/fast）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "key": {"type": "string"},
                    "is_submit": {"type": "boolean"},
                    "input_mode": _INPUT_MODE_SCHEMA,
                },
                "required": ["profile_id", "key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "assign_profile_proxy",
            "description": "为指定停止状态的窗口切换直连模式或直接解析绑定一段购买的代理（如 curl -U ... -x ...）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "mode": {"type": "string", "enum": ["direct", "custom"]},
                    "proxy_text": {"type": "string"},
                },
                "required": ["profile_id", "mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "warmup_profile",
            "description": "对指定窗口执行 Cookie Robot 自动浏览预热养号。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string"},
                    "preset": {"type": "string", "enum": ["social_global", "ecommerce_us", "tech_creator"]},
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_browser_steps",
            "description": (
                "在单个已启动窗口内按顺序批量执行多步结构化网页动作（默认 input_mode=auto：社媒/高风控页自动启用生物特征轨迹与步间停顿，"
                "普通页面自动高速直达；支持 snapshot_text 的 scope=viewport、wait_for 的 state=visible|attached|hidden、"
                "@1/@2 快照引用与 loc=text:/loc=role:/loc=href:/loc=css: 定位，省 Token 且减少往返）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string", "description": "已启动的目标环境 ID"},
                    "input_mode": _INPUT_MODE_SCHEMA,
                    "steps": {
                        "type": "array",
                        "description": "按顺序执行的动作数组（最多 20 步）",
                        "items": {
                            "type": "object",
                            "properties": {
                                "action": {
                                    "type": "string",
                                    "enum": [
                                        "open_or_reuse_tab",
                                        "snapshot_text",
                                        "click",
                                        "fill",
                                        "select_option",
                                        "hover",
                                        "press",
                                        "scroll",
                                        "wait_for",
                                        "sleep",
                                    ],
                                },
                                "url": {"type": "string"},
                                "target": {"type": "string", "description": "@1/@2、loc=text:...、loc=role:...、loc=href:... 或 CSS 选择器"},
                                "value": {"type": "string"},
                                "key": {"type": "string"},
                                "text": {"type": "string"},
                                "url_contains": {"type": "string"},
                                "scope": {"type": "string", "enum": ["all", "viewport"]},
                                "state": {"type": "string", "enum": ["visible", "attached", "hidden"]},
                                "max_elements": {"type": "integer"},
                                "include_text": {"type": "boolean"},
                                "text_limit": {"type": "integer"},
                                "delta_y": {"type": "number"},
                                "seconds": {"type": "number"},
                                "timeout": {"type": "number"},
                                "clear": {"type": "boolean"},
                                "submit": {"type": "boolean"},
                                "humanize": {"type": "boolean"},
                                "input_mode": _INPUT_MODE_SCHEMA,
                                "purpose": {"type": "string", "enum": ["normal", "publish_or_submit"]},
                            },
                            "required": ["action"],
                        },
                    },
                },
                "required": ["profile_id", "steps"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_calendar_posts",
            "description": "查询「定时发帖日历」中的已有排期（可按月份 YYYY-MM、目标窗口或状态筛选），用于查看空档时间、避免撞车或核对已排入的内容。",
            "parameters": {
                "type": "object",
                "properties": {
                    "month": {"type": "string", "description": "可选：月份，格式 YYYY-MM，如 2026-12"},
                    "profile_id": {"type": "string", "description": "可选：只查看指定窗口的排期"},
                    "status": {"type": "string", "enum": ["all", "scheduled", "pending_approval", "completed", "failed", "cancelled"], "description": "可选：状态筛选"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_calendar_post",
            "description": (
                "将用户发来的主题（title）、正文（content_body）、视频/图片素材（media_urls）和目标窗口（profile_id 或多窗口 profile_ids）直接排入「定时发帖日历」。"
                "当用户拖入或附带视频/图片并交代发帖主题、文案、时间和窗口时，优先直接调用此工具排期；支持多窗口一稿多发并自动错峰。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string", "description": "单个目标窗口 ID（与 profile_ids 二选一）"},
                    "profile_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "多个目标窗口 ID（用于一稿多发自动错峰排期）",
                    },
                    "platform": {
                        "type": "string",
                        "description": "社媒平台，如 TikTok、X、Instagram、YouTube、Xiaohongshu、Douyin、Bilibili、Threads、Reddit、LinkedIn、Facebook、Pinterest；留空自动按窗口绑定平台识别",
                    },
                    "title": {"type": "string", "description": "发帖主题 / 标题（必填）"},
                    "content_body": {"type": "string", "description": "发帖正文与 #标签"},
                    "media_urls": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "视频或图片素材列表（用户上传后附带的 /api/v1/social-ops/media/... URL 或本地文件路径）",
                    },
                    "scheduled_at": {"type": "string", "description": "计划发布时间（按本机时间），格式 YYYY-MM-DDTHH:MM，如 2026-12-09T20:00"},
                    "publish_mode": {"type": "string", "enum": ["auto", "draft"], "description": "发布方式：auto=到点全自动发布，draft=仅备好草稿保留窗口待人工确认（默认 auto）"},
                    "stagger_minutes": {"type": "integer", "minimum": 0, "maximum": 1440, "description": "多窗口一稿多发时每窗错峰间隔分钟数（默认 15）"},
                    "jitter_minutes": {"type": "integer", "minimum": 0, "maximum": 180, "description": "随机时间偏移 ±分钟（默认 10，防准点机器人特征）"},
                    "swap_out_after": {"type": "boolean", "description": "发完后是否自动休眠省内存（默认 true）"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_calendar_post",
            "description": "管理已有「定时发帖日历」排期：修改发布时间/标题/正文（update）、删除排期（delete）、立即执行（run_now）、一键紧急暂停所有待发（emergency_pause）或恢复已暂停排期（resume_paused）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["update", "delete", "run_now", "emergency_pause", "resume_paused"]},
                    "task_id": {"type": "string", "description": "排期任务 ID（update / delete / run_now 必填，可先调用 list_calendar_posts 获取）"},
                    "scheduled_at": {"type": "string", "description": "update 时新的计划发布时间 YYYY-MM-DDTHH:MM"},
                    "title": {"type": "string", "description": "update 时新的标题"},
                    "content_body": {"type": "string", "description": "update 时新的正文"},
                    "publish_mode": {"type": "string", "enum": ["auto", "draft"], "description": "update 时新的发布模式"},
                    "status": {"type": "string", "enum": ["scheduled", "draft", "cancelled"], "description": "update 时新的状态"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_verification_code",
            "description": "自动读取目标窗口绑定的「接码邮箱窗口」或「自有短信网关手机号」中的最新验证码，并可自动填入当前登录页验证码输入框。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string", "description": "需要接收验证码的目标浏览器窗口 ID"},
                    "channel": {"type": "string", "enum": ["auto", "email", "sms"], "description": "接码渠道：auto（自动按窗口绑定优先邮箱/短信）、email 或 sms"},
                    "auto_fill": {"type": "boolean", "description": "是否自动填入目标窗口页面上的验证码输入框（默认 true）"},
                },
                "required": ["profile_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_proxy_purity",
            "description": "检测代理 IP 或本机系统网络的连通性、出口国家、网络类型（原生家宽/移动蜂窝/本土宽带/机房 IP）以及 0-100 真人/机器纯净度打分。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {"type": "string", "description": "可选：检测指定窗口当前绑定的代理 IP"},
                    "proxy_id": {"type": "string", "description": "可选：检测代理池中指定代理节点 ID"},
                    "target": {"type": "string", "enum": ["proxy", "direct"], "description": "设为 direct 时直接检测本机系统网络公网出口 IP"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ai_window_manage",
            "description": "管理「AI 防封稳定窗口」（Claude / ChatGPT / Gemini / Grok / Perplexity / DeepSeek）：一键新建防封窗口（create）、体检单个窗口 IP+指纹双维度打分（audit）或体检全部 AI 窗口（audit_all）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["create", "audit", "audit_all"]},
                    "platform": {"type": "string", "enum": ["claude", "chatgpt", "gemini", "grok", "perplexity", "deepseek", "all"], "description": "AI 平台"},
                    "profile_id": {"type": "string", "description": "audit 时必填的目标窗口 ID"},
                    "name": {"type": "string", "description": "create 时自定义窗口名称（可选）"},
                    "fp_mode": {"type": "string", "enum": ["pure_native", "isolated_persona"], "description": "create 时指纹策略：pure_native=纯净真机防降智，isolated_persona=微噪隔离防关联"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_recurring_schedule",
            "description": "在「定时任务」模块创建一条自动定时调度（支持每日/多时段/固定间隔/单次，可执行养号、AI 指令、启动、休眠、关闭或代理批量检测）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "定时任务名称，如「每日早9点美区号养号」"},
                    "action": {"type": "string", "enum": ["warmup", "ai_agent", "launch", "hibernate", "stop", "check_proxies"], "description": "执行动作类型"},
                    "mode": {"type": "string", "enum": ["daily", "interval", "once"], "description": "触发周期（默认 daily）"},
                    "time_of_day": {"type": "string", "description": "daily 触发时间 HH:MM（如 09:00）"},
                    "interval_minutes": {"type": "integer", "minimum": 5, "maximum": 1440, "description": "interval 触发间隔分钟数"},
                    "target_ids": {"type": "array", "items": {"type": "string"}, "description": "目标窗口 ID 列表（不填则作用于全部窗口）"},
                    "agent_prompt": {"type": "string", "description": "action=ai_agent 时让 AI 定时执行的自然语言指令"},
                    "post_action": {"type": "string", "enum": ["hibernate", "keep_open", "close"], "description": "执行完毕后窗口处理方式（默认 hibernate 省内存）"},
                },
                "required": ["name", "action"],
            },
        },
    },
]


def get_active_agent_tools() -> list[dict[str, Any]]:
    """Return AGENT_TOOLS merged with enabled plugin profile modules and plugin-provided tools."""
    from . import extensions_loader

    extra_mods: list[str] = []
    for ext in extensions_loader.discover_extensions():
        for mod in ext.profile_modules:
            key = str(mod.get("key") or "").strip().lower()
            if key and key not in extra_mods:
                extra_mods.append(key)
    plugin_tools = extensions_loader.active_agent_tool_schemas()
    if not extra_mods and not plugin_tools:
        return AGENT_TOOLS

    tools: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in AGENT_TOOLS:
        fn = item.get("function") or {}
        name = str(fn.get("name") or "")
        if name:
            seen_names.add(name)
        if name == "create_profile" and extra_mods:
            params = dict(fn.get("parameters") or {})
            props = dict(params.get("properties") or {})
            mod_prop = dict(props.get("module") or {})
            base_enum = list(mod_prop.get("enum") or [])
            mod_prop["enum"] = base_enum + [k for k in extra_mods if k not in base_enum]
            props["module"] = mod_prop
            params["properties"] = props
            tools.append({**item, "function": {**fn, "parameters": params}})
        else:
            tools.append(item)
    for item in plugin_tools:
        name = str((item.get("function") or {}).get("name") or "")
        if name and name not in seen_names:
            seen_names.add(name)
            tools.append(item)
    return tools

