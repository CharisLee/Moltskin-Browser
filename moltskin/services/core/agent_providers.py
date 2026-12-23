"""LLM provider catalog, encrypted API key vault, model discovery & voice transcription."""

from __future__ import annotations

import re
import time
from typing import Any
import uuid

import httpx

from . import db
from .secret_store import decrypt, encrypt

DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODELS = ("deepseek-chat", "deepseek-flash", "deepseek-reasoner", "deepseek-v4-pro")
AGENT_MODES = ("confirm_account", "confirm_publish", "auto")
AGENT_INPUT_MODES = ("auto", "fast", "human")
VALID_PROTOCOLS = ("openai", "anthropic")
_CUSTOM_PROVIDER_ID_RE = re.compile(r"^custom_[a-z0-9]{6,16}$")
_MAX_CUSTOM_PROVIDERS = 30

SETTING_API_KEY = "agent_deepseek_key"
SETTING_MODEL = "agent_deepseek_model"
SETTING_MODE = "agent_default_mode"
SETTING_INPUT_MODE = "agent_default_input_mode"
SETTING_PROVIDER = "agent_active_provider"
SETTING_PROVIDER_VAULT = "agent_provider_profiles"

AGENT_PROVIDERS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "id": "deepseek",
        "name": "DeepSeek",
        "protocol": "openai",
        "default_base_url": "https://api.deepseek.com",
        "key_placeholder": "sk-…",
        "models": [
            {"id": "deepseek-chat", "label": "DeepSeek Chat (V4.1 Flash)"},
            {"id": "deepseek-flash", "label": "DeepSeek Flash (视觉)"},
            {"id": "deepseek-reasoner", "label": "DeepSeek Reasoner (思考)"},
            {"id": "deepseek-v4-pro", "label": "DeepSeek V4 Pro"},
        ],
    },
    "openai": {
        "id": "openai",
        "name": "OpenAI",
        "protocol": "openai",
        "default_base_url": "https://api.openai.com/v1",
        "key_placeholder": "sk-proj-…",
        "models": [
            {"id": "gpt-4.1", "label": "GPT-4.1"},
            {"id": "gpt-4.1-mini", "label": "GPT-4.1 Mini"},
            {"id": "gpt-4o", "label": "GPT-4o"},
            {"id": "o4-mini", "label": "o4-mini"},
        ],
    },
    "anthropic": {
        "id": "anthropic",
        "name": "Anthropic Claude",
        "protocol": "anthropic",
        "default_base_url": "https://api.anthropic.com/v1",
        "key_placeholder": "sk-ant-…",
        "models": [
            {"id": "claude-sonnet-4-20250514", "label": "Claude Sonnet 4"},
            {"id": "claude-3-7-sonnet-latest", "label": "Claude 3.7 Sonnet"},
            {"id": "claude-3-5-haiku-latest", "label": "Claude 3.5 Haiku"},
        ],
    },
    "gemini": {
        "id": "gemini",
        "name": "Google Gemini",
        "protocol": "openai",
        "default_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_placeholder": "AIzaSy…",
        "models": [
            {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"},
            {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro"},
        ],
    },
    "qwen": {
        "id": "qwen",
        "name": "通义千问 (百炼)",
        "protocol": "openai",
        "default_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "key_placeholder": "sk-…",
        "models": [
            {"id": "qwen-plus", "label": "Qwen-Plus"},
            {"id": "qwen-max", "label": "Qwen-Max"},
            {"id": "qwen-vl-max", "label": "Qwen-VL-Max (视觉)"},
            {"id": "qwen3-235b-a22b", "label": "Qwen3-235B"},
        ],
    },
    "volcengine": {
        "id": "volcengine",
        "name": "火山方舟 (豆包)",
        "protocol": "openai",
        "default_base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "key_placeholder": "API Key…",
        "models": [
            {"id": "doubao-seed-1-6-250615", "label": "Doubao Seed 1.6"},
            {"id": "doubao-1-5-pro-32k-250115", "label": "Doubao 1.5 Pro"},
        ],
    },
    "moonshot": {
        "id": "moonshot",
        "name": "Moonshot (Kimi)",
        "protocol": "openai",
        "default_base_url": "https://api.moonshot.cn/v1",
        "key_placeholder": "sk-…",
        "models": [
            {"id": "kimi-k2-0711-preview", "label": "Kimi K2"},
            {"id": "kimi-latest", "label": "Kimi Latest (视觉)"},
            {"id": "moonshot-v1-128k", "label": "Moonshot v1 128K"},
        ],
    },
    "openrouter": {
        "id": "openrouter",
        "name": "OpenRouter",
        "protocol": "openai",
        "default_base_url": "https://openrouter.ai/api/v1",
        "key_placeholder": "sk-or-v1-…",
        "models": [
            {"id": "anthropic/claude-sonnet-4", "label": "Claude Sonnet 4 · OR"},
            {"id": "openai/gpt-4.1", "label": "GPT-4.1 · OR"},
            {"id": "google/gemini-2.5-pro", "label": "Gemini 2.5 Pro · OR"},
            {"id": "deepseek/deepseek-chat-v3-0324", "label": "DeepSeek V3 · OR"},
        ],
    },
    "custom": {
        "id": "custom",
        "name": "自定义兼容接口",
        "protocol": "openai",
        "default_base_url": "https://api.openai.com/v1",
        "key_placeholder": "sk-…（本地 Ollama 可填 local）",
        "models": [
            {"id": "gpt-4o-mini", "label": "gpt-4o-mini (示例)"},
        ],
    },
}


class AgentError(RuntimeError):
    """User-facing Side Agent configuration or runtime error."""


# ---------------------------------------------------------------------------
# Multi-Provider LLM API Configuration & Encrypted Key Vault
# ---------------------------------------------------------------------------


def _mask_secret(raw_key: str) -> str:
    if not raw_key:
        return ""
    return f"{raw_key[:4]}••••{raw_key[-4:]}" if len(raw_key) > 8 else "••••"


def _decrypt_safe(enc_val: str) -> str:
    if not enc_val:
        return ""
    try:
        return (decrypt(str(enc_val)) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _load_provider_vault() -> dict[str, dict[str, str]]:
    raw = db.get_setting(SETTING_PROVIDER_VAULT, {})
    return dict(raw) if isinstance(raw, dict) else {}


def _provider_key(provider_id: str, entry: dict[str, Any], legacy_key: str) -> str:
    key = _decrypt_safe(str(entry.get("api_key") or ""))
    if not key and provider_id == "deepseek":
        return _decrypt_safe(legacy_key)
    return key


def _load_provider_api_key(provider_id: str) -> str:
    settings = db.get_settings({SETTING_PROVIDER_VAULT: {}, SETTING_API_KEY: ""})
    vault = settings[SETTING_PROVIDER_VAULT]
    entry = vault.get(provider_id) if isinstance(vault, dict) else None
    return _provider_key(provider_id, entry or {}, str(settings[SETTING_API_KEY] or ""))


def _is_user_custom_provider_id(provider_id: str) -> bool:
    return bool(_CUSTOM_PROVIDER_ID_RE.fullmatch(str(provider_id or "").strip()))


def _is_custom_provider_id(provider_id: str) -> bool:
    pid = str(provider_id or "").strip()
    return pid == "custom" or _is_user_custom_provider_id(pid)


def _all_provider_metas(vault: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Return built-in providers merged with all user-created custom compatible providers."""
    v = vault if isinstance(vault, dict) else _load_provider_vault()
    metas: dict[str, dict[str, Any]] = {}
    for pid, base_meta in AGENT_PROVIDERS.items():
        m = dict(base_meta)
        m["is_custom"] = pid == "custom"
        m["deletable"] = False
        if pid == "custom":
            entry = v.get("custom")
            if isinstance(entry, dict):
                custom_name = str(entry.get("name") or "").strip()[:48]
                if custom_name:
                    m["name"] = custom_name
                proto = str(entry.get("protocol") or "").strip().lower()
                if proto in VALID_PROTOCOLS:
                    m["protocol"] = proto
                    if proto == "anthropic":
                        m["default_base_url"] = "https://api.anthropic.com/v1"
                        m["key_placeholder"] = "sk-ant-…"
        metas[pid] = m

    dynamic_entries: list[tuple[float, str, dict[str, Any]]] = []
    for pid, entry in v.items():
        if not _is_user_custom_provider_id(pid) or not isinstance(entry, dict):
            continue
        try:
            ts = float(entry.get("created_at") or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        dynamic_entries.append((ts, pid, entry))
    dynamic_entries.sort(key=lambda item: (item[0], item[1]))

    for _, pid, entry in dynamic_entries:
        proto = str(entry.get("protocol") or "openai").strip().lower()
        if proto not in VALID_PROTOCOLS:
            proto = "openai"
        is_anth = proto == "anthropic"
        metas[pid] = {
            "id": pid,
            "name": str(entry.get("name") or "").strip()[:48] or "自定义兼容接口",
            "protocol": proto,
            "default_base_url": "https://api.anthropic.com/v1" if is_anth else "https://api.openai.com/v1",
            "key_placeholder": "sk-ant-…" if is_anth else "sk-…（本地 Ollama 可填 local）",
            "models": (
                [{"id": "claude-sonnet-4-20250514", "label": "Claude Sonnet 4 (示例)"}]
                if is_anth
                else [{"id": "gpt-4o-mini", "label": "gpt-4o-mini (示例)"}]
            ),
            "is_custom": True,
            "deletable": True,
        }
    return metas


def _load_decrypted_api_key() -> str:
    vault = _load_provider_vault()
    all_metas = _all_provider_metas(vault)
    prov = str(db.get_setting(SETTING_PROVIDER, "deepseek") or "deepseek")
    if prov not in all_metas:
        prov = "deepseek"
    return _load_provider_api_key(prov)


def _provider_models_with_custom(
    provider_id: str,
    active_model: str,
    fetched_models: list[dict[str, str]] | None = None,
    *,
    meta: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    resolved_meta = meta or _all_provider_metas().get(provider_id) or AGENT_PROVIDERS["deepseek"]
    preset_map = {m["id"]: m["label"] for m in resolved_meta["models"]}
    models: list[dict[str, str]] = []
    seen: set[str] = set()
    for fm in fetched_models or []:
        mid = str((fm or {}).get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        lbl = preset_map.get(mid) or str(fm.get("label") or mid).strip() or mid
        models.append({"id": mid, "label": lbl})
    if not models:
        for m in resolved_meta["models"]:
            if m["id"] not in seen:
                seen.add(m["id"])
                models.append(dict(m))
    elif not _is_custom_provider_id(provider_id):
        for m in resolved_meta["models"]:
            if m["id"] not in seen:
                seen.add(m["id"])
                models.append(dict(m))
    if active_model and active_model not in seen:
        models.insert(0, {"id": active_model, "label": active_model})
    return models


def _active_provider(settings: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    raw_vault = settings[SETTING_PROVIDER_VAULT]
    vault = raw_vault if isinstance(raw_vault, dict) else {}
    all_metas = _all_provider_metas(vault)
    provider_id = str(settings[SETTING_PROVIDER] or "deepseek")
    if provider_id not in all_metas:
        provider_id = "deepseek"
    return provider_id, vault


def active_provider_base_url() -> str:
    """Resolve the redaction boundary without decrypting unrelated model credentials."""
    provider_id, vault = _active_provider(db.get_settings({SETTING_PROVIDER: "deepseek", SETTING_PROVIDER_VAULT: {}}))
    all_metas = _all_provider_metas(vault)
    entry = vault.get(provider_id) or {}
    return str(entry.get("base_url") or "").strip() or all_metas[provider_id]["default_base_url"]


def _read_agent_config() -> tuple[dict[str, Any], dict[str, str]]:
    settings = db.get_settings({
        SETTING_PROVIDER_VAULT: {}, SETTING_PROVIDER: "deepseek", SETTING_MODE: "confirm_account",
        SETTING_INPUT_MODE: "auto", SETTING_MODEL: "deepseek-chat", SETTING_API_KEY: "",
    })
    provider_id, vault = _active_provider(settings)
    all_metas = _all_provider_metas(vault)
    mode = str(settings[SETTING_MODE] or "confirm_account")
    if mode not in AGENT_MODES:
        mode = "confirm_account"
    input_mode = str(settings[SETTING_INPUT_MODE] or "auto")
    if input_mode not in AGENT_INPUT_MODES:
        input_mode = "auto"

    providers_out: list[dict[str, Any]] = []
    keys: dict[str, str] = {}
    for pid, meta in all_metas.items():
        v_entry = vault.get(pid) or {}
        p_key = _provider_key(pid, v_entry, str(settings[SETTING_API_KEY] or ""))
        keys[pid] = p_key
        custom_url = str(v_entry.get("base_url") or "").strip()
        eff_url = custom_url or meta["default_base_url"]
        raw_fetched = v_entry.get("fetched_models")
        fetched_list = raw_fetched if isinstance(raw_fetched, list) else []
        default_m = (
            str(fetched_list[0].get("id") or "")
            if fetched_list and isinstance(fetched_list[0], dict)
            else (meta["models"][0]["id"] if meta["models"] else "")
        )
        saved_m = str(v_entry.get("model") or "").strip()
        if pid == "deepseek" and not saved_m:
            legacy_m = str(settings[SETTING_MODEL] or "deepseek-chat")
            saved_m = legacy_m if legacy_m in DEEPSEEK_MODELS else "deepseek-chat"
        sel_m = saved_m or default_m
        merged_models = _provider_models_with_custom(pid, sel_m, fetched_list, meta=meta)
        from .agent_vision import model_vision_support

        for m_item in merged_models:
            m_item["supports_vision"] = model_vision_support(pid, m_item["id"])
        providers_out.append(
            {
                "id": pid,
                "name": meta["name"],
                "protocol": meta["protocol"],
                "is_custom": bool(meta.get("is_custom")),
                "deletable": bool(meta.get("deletable")),
                "default_base_url": meta["default_base_url"],
                "custom_base_url": custom_url,
                "base_url": eff_url,
                "key_placeholder": meta["key_placeholder"],
                "has_api_key": bool(p_key),
                "masked_key": _mask_secret(p_key),
                "selected_model": sel_m,
                "fetched_count": len(fetched_list),
                "models": merged_models,
            }
        )

    active_entry = next(p for p in providers_out if p["id"] == provider_id)
    active_model = active_entry["selected_model"]
    active_label = next(
        (m["label"] for m in active_entry["models"] if m["id"] == active_model),
        active_model,
    )
    from .agent_vision import model_vision_support

    return {
        "provider": provider_id,
        "provider_name": active_entry["name"],
        "protocol": active_entry["protocol"],
        "is_custom": active_entry["is_custom"],
        "deletable": active_entry["deletable"],
        "base_url": active_entry["base_url"],
        "default_base_url": active_entry["default_base_url"],
        "custom_base_url": active_entry["custom_base_url"],
        "models": active_entry["models"],
        "has_api_key": active_entry["has_api_key"],
        "masked_key": active_entry["masked_key"],
        "model": active_model,
        "model_label": active_label,
        "supports_vision": model_vision_support(provider_id, active_model),
        "mode": mode,
        "input_mode": input_mode,
        "providers": providers_out,
    }, keys


def get_agent_config() -> dict[str, Any]:
    public_config, _ = _read_agent_config()
    return public_config


def resolve_model_target(
    model_spec: str = "",
    *,
    provider_override: str = "",
    base_url_override: str = "",
    fallback_api_key: str = "",
) -> dict[str, str]:
    """Resolve `(provider, protocol, base_url, model, api_key, provider_name)` from spec or active config."""
    cfg, keys = _read_agent_config()
    known_ids = {p["id"] for p in cfg["providers"]}
    raw_spec = (model_spec or "").strip()
    prov_id = (provider_override or "").strip()
    mod_id = raw_spec

    if "::" in raw_spec and not prov_id:
        prefix, rest = raw_spec.split("::", 1)
        if prefix in known_ids and rest.strip():
            prov_id = prefix
            mod_id = rest.strip()

    if not prov_id:
        if mod_id:
            # Check if mod_id belongs to active provider first, otherwise match any configured provider
            active_ids = {m["id"] for m in cfg["models"]}
            if mod_id in active_ids:
                prov_id = cfg["provider"]
            else:
                matched_prov = ""
                for p in cfg["providers"]:
                    if any(m["id"] == mod_id for m in p["models"]):
                        if p["has_api_key"]:
                            matched_prov = p["id"]
                            break
                        if not matched_prov:
                            matched_prov = p["id"]
                prov_id = matched_prov or cfg["provider"]
        else:
            prov_id = cfg["provider"]

    if prov_id not in known_ids:
        prov_id = "deepseek"

    p_info = next(p for p in cfg["providers"] if p["id"] == prov_id)
    final_model = mod_id or p_info["selected_model"] or (p_info["models"][0]["id"] if p_info["models"] else "")
    final_base = (base_url_override or "").strip() or p_info["base_url"]
    final_key = (fallback_api_key or "").strip() if prov_id == cfg["provider"] and fallback_api_key else ""
    if not final_key:
        final_key = keys[prov_id] or (fallback_api_key or "").strip()

    return {
        "provider": prov_id,
        "provider_name": p_info["name"],
        "protocol": p_info["protocol"],
        "base_url": final_base,
        "model": final_model,
        "api_key": final_key,
    }


def create_custom_provider(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Create an additional user-defined OpenAI/Anthropic-compatible provider profile (Issue #71)."""
    body = payload if isinstance(payload, dict) else {}
    vault = _load_provider_vault()
    existing_customs = [pid for pid in vault if _is_user_custom_provider_id(pid) and isinstance(vault[pid], dict)]
    if len(existing_customs) >= _MAX_CUSTOM_PROVIDERS:
        raise ValueError(f"最多支持添加 {_MAX_CUSTOM_PROVIDERS} 个自定义兼容接口")

    raw_name = str(body.get("name") or "").strip()[:48]
    if not raw_name:
        used_names = {
            str(m.get("name") or "").strip()
            for m in _all_provider_metas(vault).values()
        }
        seq = len(existing_customs) + 2
        while f"自定义兼容接口 {seq}" in used_names:
            seq += 1
        raw_name = f"自定义兼容接口 {seq}"

    proto = str(body.get("protocol") or "openai").strip().lower()
    if proto not in VALID_PROTOCOLS:
        raise ValueError(f"不支持的兼容协议：{proto}（仅支持 openai / anthropic）")

    b_url = str(body.get("base_url") or "").strip()
    if b_url and not b_url.startswith(("http://", "https://")):
        raise ValueError("接口地址 Base URL 必须以 http:// 或 https:// 开头")

    raw_model = str(body.get("model") or "").strip()
    if len(raw_model) > 160:
        raise ValueError("模型名称过长")

    pid = f"custom_{uuid.uuid4().hex[:8]}"
    while pid in vault:
        pid = f"custom_{uuid.uuid4().hex[:8]}"

    entry: dict[str, Any] = {
        "is_custom": True,
        "name": raw_name,
        "protocol": proto,
        "base_url": b_url[:300],
        "api_key": "",
        "model": raw_model,
        "created_at": time.time(),
    }
    raw_key = str(body.get("api_key") or "").strip()
    if raw_key:
        entry["api_key"] = encrypt(raw_key) or ""

    vault[pid] = entry
    db.set_setting(SETTING_PROVIDER_VAULT, vault)
    if body.get("activate", True):
        db.set_setting(SETTING_PROVIDER, pid)

    cfg = get_agent_config()
    created_info = next(p for p in cfg["providers"] if p["id"] == pid)
    return {"id": pid, "provider": created_info, "config": cfg}


def delete_custom_provider(provider_id: str) -> dict[str, Any]:
    """Delete a user-created custom compatible provider profile."""
    pid = str(provider_id or "").strip()
    if not _is_user_custom_provider_id(pid):
        raise ValueError("内置模型服务商不支持删除，仅支持删除新增的自定义兼容接口")
    vault = _load_provider_vault()
    if pid not in vault:
        raise KeyError(f"自定义接口不存在：{pid}")

    vault.pop(pid, None)
    db.set_setting(SETTING_PROVIDER_VAULT, vault)

    active_pid = str(db.get_setting(SETTING_PROVIDER, "deepseek") or "deepseek")
    if active_pid == pid:
        cfg_next = get_agent_config()
        fallback_pid = next((p["id"] for p in cfg_next["providers"] if p["has_api_key"]), "deepseek")
        db.set_setting(SETTING_PROVIDER, fallback_pid)

    return {"deleted": pid, "config": get_agent_config()}


def update_agent_config(payload: dict[str, Any]) -> dict[str, Any]:
    vault = _load_provider_vault()
    all_metas = _all_provider_metas(vault)
    current_prov = str(db.get_setting(SETTING_PROVIDER, "deepseek") or "deepseek")
    if current_prov not in all_metas:
        current_prov = "deepseek"

    raw_model_in = str(payload.get("model") or "").strip()
    target_prov = str(payload.get("provider") or "").strip()
    if "::" in raw_model_in and not target_prov:
        pfx, rest = raw_model_in.split("::", 1)
        if pfx in all_metas and rest.strip():
            target_prov = pfx
            raw_model_in = rest.strip()

    if target_prov:
        if target_prov not in all_metas:
            raise ValueError(f"不支持的模型服务商：{target_prov}")
        current_prov = target_prov
        db.set_setting(SETTING_PROVIDER, current_prov)

    entry = dict(vault.get(current_prov) or {})

    if _is_custom_provider_id(current_prov):
        if "name" in payload and payload["name"] is not None:
            clean_name = str(payload["name"]).strip()[:48]
            if clean_name:
                entry["name"] = clean_name
        if "protocol" in payload and payload["protocol"] is not None:
            proto = str(payload["protocol"]).strip().lower()
            if proto:
                if proto not in VALID_PROTOCOLS:
                    raise ValueError(f"不支持的兼容协议：{proto}（仅支持 openai / anthropic）")
                entry["protocol"] = proto

    if "base_url" in payload and payload["base_url"] is not None:
        b_url = str(payload["base_url"]).strip()
        default_u = all_metas[current_prov]["default_base_url"]
        if b_url and not b_url.startswith(("http://", "https://")):
            raise ValueError("接口地址 Base URL 必须以 http:// 或 https:// 开头")
        if _is_user_custom_provider_id(current_prov):
            entry["base_url"] = b_url[:300]
        else:
            entry["base_url"] = "" if b_url == default_u else b_url[:300]

    if "api_key" in payload and payload["api_key"] is not None:
        key_val = str(payload["api_key"]).strip()
        if key_val == "__CLEAR__":
            entry["api_key"] = ""
            if current_prov == "deepseek":
                db.set_setting(SETTING_API_KEY, "")
        elif key_val:
            enc_key = encrypt(key_val) or ""
            entry["api_key"] = enc_key
            if current_prov == "deepseek":
                db.set_setting(SETTING_API_KEY, enc_key)

    if raw_model_in:
        if len(raw_model_in) > 160:
            raise ValueError("模型名称过长")
        entry["model"] = raw_model_in
        if current_prov == "deepseek" and raw_model_in in DEEPSEEK_MODELS:
            db.set_setting(SETTING_MODEL, raw_model_in)

    vault[current_prov] = entry
    db.set_setting(SETTING_PROVIDER_VAULT, vault)

    if "mode" in payload and payload["mode"]:
        mode = str(payload["mode"]).strip()
        if mode not in AGENT_MODES:
            raise ValueError(f"不支持的执行确认模式：{mode}")
        db.set_setting(SETTING_MODE, mode)
    if "input_mode" in payload and payload["input_mode"]:
        input_mode = str(payload["input_mode"]).strip().lower()
        if input_mode not in AGENT_INPUT_MODES:
            raise ValueError(f"不支持的操控模式：{input_mode}")
        db.set_setting(SETTING_INPUT_MODE, input_mode)
    return get_agent_config()


def _should_trust_env(base_url: str) -> bool:
    low = (base_url or "").lower()
    return not any(h in low for h in ("//127.0.0.1", "//localhost", "//[::1]"))


def _openai_chat_url(base_url: str) -> str:
    b = (base_url or DEEPSEEK_BASE_URL).strip().rstrip("/")
    if b.endswith("/chat/completions"):
        return b
    return f"{b}/chat/completions"


def _candidate_openai_chat_urls(base_url: str) -> list[str]:
    b = (base_url or DEEPSEEK_BASE_URL).strip().rstrip("/")
    primary = _openai_chat_url(b)
    urls = [primary]
    if not b.endswith(("/chat/completions", "/v1", "/v2", "/v3", "/v4", "/openai", "/v1beta")):
        fallback = f"{b}/v1/chat/completions"
        if fallback not in urls:
            urls.append(fallback)
    return urls


def _anthropic_messages_url(base_url: str) -> str:
    b = (base_url or "https://api.anthropic.com/v1").strip().rstrip("/")
    if b.endswith("/messages"):
        return b
    if b.endswith("/v1"):
        return f"{b}/messages"
    return f"{b}/v1/messages"


def _candidate_models_urls(base_url: str) -> list[str]:
    b = (base_url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/messages", "/completions"):
        if b.endswith(suffix):
            b = b[: -len(suffix)].rstrip("/")
    if b.endswith("/models"):
        return [b]
    urls = [f"{b}/models"]
    if not b.endswith(("/v1", "/v3", "/openai", "/v1beta")):
        urls.append(f"{b}/v1/models")
    if any(h in b.lower() for h in ("//127.0.0.1", "//localhost", "//[::1]")):
        origin = re.sub(r"/v1$", "", b)
        tag_url = f"{origin}/api/tags"
        if tag_url not in urls:
            urls.append(tag_url)
    return urls


def _extract_models_from_payload(payload: Any, *, strip_models_prefix: bool = False) -> list[dict[str, str]]:
    raw_items: list[Any] = []
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_items = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_items = payload["models"]
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_items:
        if isinstance(item, str):
            mid = item.strip()
            label = mid
        elif isinstance(item, dict):
            mid = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
            label = str(item.get("display_name") or item.get("displayName") or item.get("name") or mid).strip()
        else:
            continue
        if strip_models_prefix and mid.startswith("models/"):
            mid = mid[len("models/") :]
        if not mid or mid in seen or len(mid) > 160:
            continue
        seen.add(mid)
        if label == f"models/{mid}":
            label = mid
        out.append({"id": mid, "label": label or mid})
        if len(out) >= 300:
            break
    return out


def fetch_provider_models(
    *,
    provider_override: str = "",
    base_url_override: str = "",
    api_key_override: str = "",
    protocol_override: str = "",
) -> dict[str, Any]:
    target = resolve_model_target(
        "",
        provider_override=provider_override,
        base_url_override=base_url_override,
    )
    prov_id = target["provider"]
    prov_name = target["provider_name"]
    proto = str(protocol_override or "").strip().lower()
    effective_proto = proto if proto in VALID_PROTOCOLS else target["protocol"]
    base_url = (base_url_override or "").strip() or target["base_url"]
    if not base_url or not base_url.startswith(("http://", "https://")):
        raise AgentError("请先填写以 http:// 或 https:// 开头的接口地址（Base URL）")

    key = (api_key_override or "").strip() or target["api_key"]
    headers: dict[str, str] = {"Accept": "application/json"}
    if key:
        if effective_proto == "anthropic":
            headers["x-api-key"] = key
            headers["anthropic-version"] = "2023-06-01"
        else:
            headers["Authorization"] = f"Bearer {key}"
    if prov_id == "openrouter":
        headers["X-Title"] = "Moltskin Studio"

    candidates = _candidate_models_urls(base_url)
    last_err = ""
    models: list[dict[str, str]] = []
    matched_url = ""

    try:
        with httpx.Client(timeout=15.0, follow_redirects=True, trust_env=_should_trust_env(base_url)) as client:
            for url in candidates:
                resp = client.get(url, headers=headers)
                if resp.status_code in (401, 403):
                    if not key:
                        raise AgentError(f"该接口需要填写有效的 {prov_name} API Key 后才能拉取模型列表")
                    raise AgentError(f"{prov_name} 鉴权失败（HTTP {resp.status_code}），请检查 API Key 是否正确")
                if resp.status_code >= 400:
                    last_err = f"HTTP {resp.status_code} ({url})"
                    continue
                try:
                    data = resp.json()
                except ValueError:
                    last_err = f"返回内容非 JSON ({url})"
                    continue
                models = _extract_models_from_payload(
                    data,
                    strip_models_prefix=(effective_proto == "openai"),
                )
                if models:
                    matched_url = url
                    break
    except httpx.HTTPError as exc:
        raise AgentError(f"连接接口地址失败：{exc}") from exc

    if not models:
        detail = f"（{last_err}）" if last_err else ""
        raise AgentError(f"未从该接口地址获取到可用模型列表{detail}")

    # Persist fetched models (and base_url / api_key if supplied) into provider vault.
    # If a bare host URL succeeded via `/v1/models` or Ollama `/api/tags`, normalize to `<origin>/v1`
    # so subsequent OpenAI-compatible `/chat/completions` calls hit the working endpoint directly.
    vault = _load_provider_vault()
    all_metas = _all_provider_metas(vault)
    entry = dict(vault.get(prov_id) or {})
    if _is_custom_provider_id(prov_id) and proto in VALID_PROTOCOLS:
        entry["protocol"] = proto
    default_u = all_metas[prov_id]["default_base_url"]
    effective_base = (base_url_override or "").strip() or str(entry.get("base_url") or "").strip()
    if effective_base and effective_proto == "openai":
        stripped = effective_base.rstrip("/")
        if matched_url.endswith("/v1/models") and not stripped.endswith(("/v1", "/v3", "/openai", "/chat/completions")):
            effective_base = f"{stripped}/v1"
        elif matched_url.endswith("/api/tags") and not stripped.endswith(("/v1", "/chat/completions")):
            effective_base = f"{re.sub(r'/api/tags$', '', stripped)}/v1"
    if effective_base:
        if _is_user_custom_provider_id(prov_id):
            entry["base_url"] = effective_base[:300]
        else:
            entry["base_url"] = "" if effective_base == default_u else effective_base[:300]
    if api_key_override and api_key_override.strip():
        enc_key = encrypt(api_key_override.strip()) or ""
        entry["api_key"] = enc_key
        if prov_id == "deepseek":
            db.set_setting(SETTING_API_KEY, enc_key)
    entry["fetched_models"] = models
    cur_model = str(entry.get("model") or "").strip()
    fetched_ids = {m["id"] for m in models}
    if not cur_model or cur_model not in fetched_ids:
        entry["model"] = models[0]["id"]
    vault[prov_id] = entry
    db.set_setting(SETTING_PROVIDER_VAULT, vault)

    return {
        "provider": prov_id,
        "provider_name": prov_name,
        "count": len(models),
        "models": models,
        "config": get_agent_config(),
    }


def transcribe_audio_base64(
    audio_b64: str,
    *,
    mime_type: str = "audio/webm",
    lang: str = "zh",
) -> dict[str, Any]:
    import base64

    raw_b64 = (audio_b64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    if not raw_b64:
        raise AgentError("未接收到录音数据")
    try:
        audio_bytes = base64.b64decode(raw_b64)
    except Exception as exc:  # noqa: BLE001
        raise AgentError("录音数据解码失败") from exc
    if len(audio_bytes) < 200:
        raise AgentError("录音时间太短，请按住或点击麦克风说话后再停止")

    cfg = get_agent_config()
    candidates: list[dict[str, Any]] = []
    # Prefer openai / custom / openrouter / active provider if key exists
    order = ["openai", "custom", cfg["provider"]]
    seen_p: set[str] = set()
    for pid in order + [p["id"] for p in cfg["providers"]]:
        if pid in seen_p:
            continue
        seen_p.add(pid)
        p_info = next((p for p in cfg["providers"] if p["id"] == pid), None)
        if not p_info or not p_info.get("has_api_key") or p_info.get("protocol") == "anthropic":
            continue
        key = _load_provider_api_key(pid)
        if key:
            candidates.append({"id": pid, "name": p_info["name"], "base_url": p_info["base_url"], "key": key})

    ext = "mp4" if "mp4" in mime_type else ("ogg" if "ogg" in mime_type else ("wav" if "wav" in mime_type else "webm"))
    short_lang = (lang or "zh").split("-")[0].lower()

    last_err = ""
    for cand in candidates:
        b = cand["base_url"].strip().rstrip("/")
        for sfx in ("/chat/completions", "/completions"):
            if b.endswith(sfx):
                b = b[: -len(sfx)].rstrip("/")
        url = f"{b}/audio/transcriptions" if b.endswith(("/v1", "/v3", "/openai")) else f"{b}/v1/audio/transcriptions"
        try:
            with httpx.Client(timeout=25.0, trust_env=_should_trust_env(url)) as client:
                resp = client.post(
                    url,
                    headers={"Authorization": f"Bearer {cand['key']}"},
                    data={"model": "whisper-1", "language": short_lang},
                    files={"file": (f"voice.{ext}", audio_bytes, mime_type or "audio/webm")},
                )
            if resp.status_code < 400:
                body = resp.json()
                txt = str(body.get("text") or "").strip()
                if txt:
                    return {"text": txt, "provider": cand["id"]}
            else:
                last_err = f"{cand['name']} HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)

    raise AgentError(
        "当前浏览器内核未启用系统语音识别，且已配置的模型接口不支持 Whisper 语音转写"
        + (f"（{last_err}）" if last_err else "（可在 OpenAI 或兼容中转接口中配置支持 whisper-1 的密钥，或使用 Chrome / Safari 打开控制台进行免密钥实时听写）")
    )


def test_deepseek_connection(
    api_key_override: str = "",
    model_override: str = "",
    provider_override: str = "",
    base_url_override: str = "",
    protocol_override: str = "",
) -> dict[str, Any]:
    target = resolve_model_target(
        model_override,
        provider_override=provider_override,
        base_url_override=base_url_override,
    )
    proto = str(protocol_override or "").strip().lower()
    effective_proto = proto if proto in VALID_PROTOCOLS else target["protocol"]
    key = api_key_override.strip() or target["api_key"]
    prov_name = target["provider_name"]
    if not key:
        raise AgentError(f"请先填写 {prov_name} API Key")
    model = target["model"]
    if not model:
        raise AgentError("请先选择或填写模型名称")

    t0 = time.monotonic()
    resp = None
    try:
        with httpx.Client(timeout=20.0, trust_env=_should_trust_env(target["base_url"])) as client:
            if effective_proto == "anthropic":
                resp = client.post(
                    _anthropic_messages_url(target["base_url"]),
                    headers={
                        "x-api-key": key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": model,
                        "max_tokens": 8,
                        "messages": [{"role": "user", "content": "ping"}],
                    },
                )
            else:
                hdrs = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                if target["provider"] == "openrouter":
                    hdrs["X-Title"] = "Moltskin Studio"
                chat_urls = _candidate_openai_chat_urls(target["base_url"])
                for idx, chat_url in enumerate(chat_urls):
                    resp = client.post(
                        chat_url,
                        headers=hdrs,
                        json={
                            "model": model,
                            "messages": [{"role": "user", "content": "ping"}],
                            "max_tokens": 8,
                            "stream": False,
                        },
                    )
                    has_next = idx + 1 < len(chat_urls)
                    ctype = (resp.headers.get("content-type") or "").lower()
                    is_html = "text/html" in ctype or resp.text.lstrip().lower().startswith(("<!doctype", "<html"))
                    if has_next and (resp.status_code in (404, 405) or is_html):
                        continue
                    break
    except httpx.HTTPError as exc:
        raise AgentError(f"连接 {prov_name} 接口失败：{exc}") from exc

    assert resp is not None
    latency_ms = round((time.monotonic() - t0) * 1000)
    if resp.status_code >= 400:
        try:
            body_err = resp.json()
            err_obj = body_err.get("error")
            detail = err_obj.get("message") if isinstance(err_obj, dict) else (str(err_obj) if err_obj else resp.text[:200])
        except Exception:  # noqa: BLE001
            detail = resp.text[:200]
        raise AgentError(f"{prov_name} 接口返回 HTTP {resp.status_code}：{detail}")

    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        snippet = resp.text.strip()[:160]
        raise AgentError(
            f"{prov_name} 接口返回了非 JSON 响应（请检查 Base URL 是否缺少 /v1）：{snippet}"
        ) from exc

    if not isinstance(body, dict):
        raise AgentError(f"{prov_name} 接口返回了非对象 JSON 响应，请检查 Base URL 是否正确")
    err_obj = body.get("error")
    if err_obj:
        detail = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
        raise AgentError(f"{prov_name} 接口返回错误：{detail}")
    if effective_proto == "anthropic":
        if not isinstance(body.get("content"), list):
            raise AgentError(f"{prov_name} 接口响应缺少 content 字段，请检查 Anthropic 接口地址与模型名")
    else:
        if not isinstance(body.get("choices"), list) or not body["choices"]:
            msg_hint = str(body.get("msg") or body.get("message") or "").strip()
            extra = f"（{msg_hint}）" if msg_hint else "（响应缺少 choices 字段，请检查 Base URL 是否正确）"
            raise AgentError(f"{prov_name} 接口未返回标准对话结果{extra}")
    return {
        "ok": True,
        "provider": target["provider"],
        "provider_name": prov_name,
        "model": body.get("model", model),
        "latency_ms": latency_ms,
    }


# ---------------------------------------------------------------------------
# Per-Window Persistent Memory Bank (`agent_window_memories`)
# ---------------------------------------------------------------------------


