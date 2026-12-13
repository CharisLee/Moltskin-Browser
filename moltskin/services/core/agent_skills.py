"""Agent skill catalog: per-module playbooks the in-app agent can load on demand.

Skills live as markdown files in ``moltskin/agent_skills``. Only the short index
(name + one-line summary) goes into the system prompt; the full body and the tool
list are returned by the ``load_skill`` tool when the agent decides it needs them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[2] / "agent_skills"


@dataclass(frozen=True)
class AgentSkill:
    name: str
    title: str
    summary: str
    workspace: str
    tools: tuple[str, ...] = field(default_factory=tuple)
    body: str = ""


def _parse(text: str, fallback_name: str) -> AgentSkill | None:
    text = text.lstrip("\ufeff")
    if not text.startswith("---"):
        return None
    head, sep, body = text[3:].partition("\n---")
    if not sep:
        return None
    meta: dict[str, str] = {}
    for line in head.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            meta[k.strip().lower()] = v.strip()
    name = meta.get("name") or fallback_name
    tools = tuple(t.strip() for t in meta.get("tools", "").split(",") if t.strip())
    return AgentSkill(
        name=name,
        title=meta.get("title", name),
        summary=meta.get("summary", ""),
        workspace=meta.get("workspace", "all"),
        tools=tools,
        body=body.strip("\n").lstrip("\n"),
    )


_CACHE: dict[str, AgentSkill] | None = None
_CACHE_SIG: tuple[tuple[str, float], ...] = ()


def _signature() -> tuple[tuple[str, float], ...]:
    if not SKILLS_DIR.is_dir():
        return ()
    return tuple((p.name, p.stat().st_mtime) for p in sorted(SKILLS_DIR.glob("*.md")))


def load_all() -> dict[str, AgentSkill]:
    """Load every skill; reloads automatically when a file changes (no restart needed)."""
    global _CACHE, _CACHE_SIG
    sig = _signature()
    if _CACHE is not None and sig == _CACHE_SIG:
        return _CACHE
    skills: dict[str, AgentSkill] = {}
    for path in sorted(SKILLS_DIR.glob("*.md")) if SKILLS_DIR.is_dir() else []:
        try:
            skill = _parse(path.read_text(encoding="utf-8"), path.stem)
        except OSError:
            continue
        if skill is not None:
            skills[skill.name] = skill
    _CACHE, _CACHE_SIG = skills, sig
    return skills


def get_skill(name: str) -> AgentSkill | None:
    key = (name or "").strip().lower()
    skills = load_all()
    if key in skills:
        return skills[key]
    for s in skills.values():  # tolerate title / underscore variants
        if key in (s.title.lower(), s.name.replace("-", "_")):
            return s
    return None


def index_prompt() -> str:
    """Compact catalog injected into the system prompt (a few lines, not the full playbooks)."""
    skills = load_all()
    if not skills:
        return ""
    lines = [
        "## 可用技能目录（按需加载）",
        "下面是各业务模块的操作手册。接到任务后，先判断属于哪个模块，**调用 `load_skill(name)` 读取详细流程、工具清单和红线**，再动手；简单问答无需加载。",
    ]
    for s in skills.values():
        lines.append(f"- `{s.name}` · {s.title}：{s.summary}")
    return "\n".join(lines)


WORKSPACE_LABELS = {
    "base": "基础环境", "social": "社媒运营", "ai_web": "AI 网页", "ecommerce": "跨境电商", "scraper": "数据采集", "sales": "销售与获客",
}


def workspace_hint(workspace: str) -> str:
    """One short block telling the agent which workspace the user is chatting from."""
    ws = (workspace or "").strip().lower()
    label = WORKSPACE_LABELS.get(ws)
    if not label:
        return ""
    primary = [s.name for s in load_all().values() if s.workspace == ws]
    lines = [f"## 当前所在工作台：{label}"]
    if primary:
        lines.append("优先考虑技能：" + "、".join(f"`{n}`" for n in primary) + "。")
    lines.append(
        "用户的请求可能跨模块（例如在社媒运营里要采集数据、在基础环境里要查账号），此时直接 `load_skill` 对应技能即可，不必让用户切换工作台。"
    )
    lines.append(
        "数据采集：需要浏览器的接口，调用 `run_scrape` 即可，系统会在采集前弹出卡片让用户选窗口（已有窗口或新建「数据采集」），不要自己指定窗口，也不要用文字提问。公共直连接口不需要窗口。"
    )
    return "\n".join(lines)


def render_for_tool(name: str) -> dict[str, object]:
    skill = get_skill(name)
    if skill is None:
        names = ", ".join(load_all())
        return {"found": False, "error": f"没有名为 {name!r} 的技能。可用技能：{names}"}
    return {
        "found": True,
        "name": skill.name,
        "title": skill.title,
        "tools": list(skill.tools),
        "playbook": skill.body,
    }
