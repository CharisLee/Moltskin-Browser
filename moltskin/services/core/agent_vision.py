"""Multimodal image attachment resolution, compression, capability detection & wire hydration.

Security & storage boundaries:
- Only resolves image files strictly inside ``social_ops.media_dir()`` via
  ``social_ops.get_media_file_path()`` (validated ``med_<12hex>_<safe>`` IDs).
  Arbitrary host paths and remote URLs are never read server-side.
- Raw base64 payloads are NEVER stored in ``AgentSession.messages`` or SQLite
  ``agent_threads``; images are hydrated on the fly at wire-serialization time
  for recent turns and resized/compressed to fit provider limits.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from io import BytesIO
import logging
import re
from typing import Any

from PIL import Image, ImageOps

from . import social_ops

_log = logging.getLogger(__name__)

MEDIA_URL_PREFIX = "/api/v1/social-ops/media/"
_INLINE_MEDIA_RE = re.compile(r"/api/v1/social-ops/media/(med_[a-f0-9]{12}_[A-Za-z0-9._-]+)")

MAX_ATTACHMENTS_PER_TURN = 8
MAX_IMAGES_PER_MESSAGE = 4
MAX_IMAGES_PER_REQUEST = 6
MAX_REHYDRATE_USER_TURNS = 2
MAX_IMAGE_EDGE = 1568
MAX_RAW_IMAGE_BYTES = 25 * 1024 * 1024
MAX_PNG_ENCODED_BYTES = 900_000
MAX_ENCODED_IMAGE_BYTES = 1_500_000
MAX_IMAGE_PIXELS = 40_000_000

_VISION_ERROR_PATTERNS = (
    "image_url",
    "unknown variant",
    "multimodal",
    "does not support image",
    "doesn't support image",
    "not support vision",
    "vision is not supported",
    "image input",
    "images are not supported",
    "content must be a string",
    "expected a string",
    "invalid_type",
    "unsupported content type",
    "cannot read image",
    "no vision",
)


@dataclass(frozen=True)
class VisionImage:
    url: str
    asset_id: str
    filename: str
    media_type: str
    data_base64: str
    width: int
    height: int
    byte_size: int


def extract_asset_id(raw_url: str) -> str:
    """Return validated ``med_...`` asset ID from a ``/api/v1/social-ops/media/...`` URL, else ``''``."""
    s = str(raw_url or "").strip()
    if not s.startswith(MEDIA_URL_PREFIX):
        return ""
    tail = s[len(MEDIA_URL_PREFIX) :].split("?", 1)[0].split("#", 1)[0].strip()
    if not tail or "/" in tail or "\\" in tail or ".." in tail:
        return ""
    return tail


def normalize_attached_media(
    raw_media: list[dict[str, Any]] | None,
    *,
    inline_text: str = "",
) -> list[dict[str, str]]:
    """Validate and normalize chat media attachments strictly against the local media vault.

    Returns compact metadata dicts ``{id, url, filename, kind}`` safe for persistence.
    Rejects path traversal, arbitrary host paths, and non-vault URLs.
    """
    candidates: list[tuple[str, str]] = []
    if isinstance(raw_media, list):
        for item in raw_media:
            if isinstance(item, dict):
                url = str(item.get("url") or "").strip()
                fname = str(item.get("filename") or "").strip()
                if url:
                    candidates.append((url, fname))
            elif isinstance(item, str) and item.strip():
                candidates.append((item.strip(), ""))

    if inline_text:
        for m in _INLINE_MEDIA_RE.finditer(inline_text):
            asset_id = m.group(1)
            candidates.append((f"{MEDIA_URL_PREFIX}{asset_id}", ""))

    out: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for raw_url, raw_fname in candidates:
        asset_id = extract_asset_id(raw_url)
        if not asset_id or asset_id in seen_ids:
            continue
        try:
            stored_path, _mime = social_ops.get_media_file_path(asset_id)
        except KeyError:
            continue
        seen_ids.add(asset_id)
        ext = stored_path.suffix.lower()
        kind = social_ops.ALLOWED_MEDIA_EXTS.get(ext, "")
        if kind not in ("image", "video"):
            continue
        display_name = (raw_fname or stored_path.name.split("_", 2)[-1]).strip()[:120]
        out.append(
            {
                "id": asset_id,
                "url": f"{MEDIA_URL_PREFIX}{asset_id}",
                "filename": display_name or stored_path.name,
                "kind": kind,
            }
        )
        if len(out) >= MAX_ATTACHMENTS_PER_TURN:
            break
    return out


def model_vision_support(provider: str, model: str) -> str:
    """Classify vision capability for ``(provider, model)`` as ``'yes'``, ``'no'``, or ``'unknown'``."""
    prov = (provider or "").strip().lower()
    raw = (model or "").strip().lower()
    if "::" in raw:
        maybe_prov, rest = raw.split("::", 1)
        if rest:
            prov = prov or maybe_prov
            raw = rest
    leaf = raw.rsplit("/", 1)[-1]

    # Explicit vision / multimodal tokens win first (e.g. deepseek-vl2, qwen-vl-max, llama-3.2-vision)
    vision_tokens = (
        "-vl",
        "vl-",
        "vl2",
        "vl3",
        "qvq",
        "vision",
        "omni",
        "glm-4v",
        "glm-4.5v",
        "pixtral",
        "llava",
        "minicpm-v",
        "internvl",
        "kimi-latest",
        "kimi-k2.5",
        "doubao-seed-1-6",
        "doubao-seed-1.6",
        "step-1v",
        "grok-2-vision",
        "grok-4",
        "nova-lite",
        "nova-pro",
        "llama-4",
        "gemma3",
        "gemma-3",
        "mistral-small-3.1",
    )
    if any(tok in raw or tok in leaf for tok in vision_tokens):
        return "yes"

    # DeepSeek V4.1 lineup (verified live against api.deepseek.com):
    # - deepseek-flash (DeepSeek-V4.1-Flash) natively supports image_url vision.
    # - Official DeepSeek legacy aliases deepseek-chat / deepseek-reasoner route to DeepSeek-V4.1-Flash.
    # - deepseek-v4-pro and older V2/V3/R1/Coder checkpoints are text-only (deepseek-v4-pro silently
    #   ignores image_url with HTTP 200, so classifying it explicitly as "no" prevents silent blindness).
    if leaf.startswith(("deepseek-flash", "deepseek-v4-flash", "deepseek-v4.1-flash")):
        return "yes"
    if leaf.startswith(("deepseek-v4-pro", "deepseek-r1", "deepseek-v2", "deepseek-v3", "deepseek-chat-v3", "deepseek-coder")):
        return "no"
    if leaf in ("deepseek-chat", "deepseek-reasoner"):
        return "yes" if prov == "deepseek" else "unknown"

    # Known text-only models (fail fast without triggering HTTP 400 from text-only APIs)
    if leaf.startswith(("gpt-3.5", "o1-mini", "o1-preview", "o3-mini")):
        return "no"
    if leaf.startswith(("qwen-plus", "qwen-max", "qwen-turbo", "qwen-long", "qwen-coder", "qwen2.5-coder", "qwen3-")):
        return "no"
    if leaf.startswith(("moonshot-v1-", "kimi-k2-")) or leaf == "kimi-k2":
        return "no"
    if leaf.startswith(("doubao-1-5-pro", "doubao-1-5-lite", "doubao-1.5-pro", "doubao-1.5-lite", "doubao-pro", "doubao-lite")):
        return "no"

    # Known mainstream multimodal families
    if leaf.startswith(("gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "gpt-4-turbo", "chatgpt-4o", "o4-mini")):
        return "yes"
    if leaf in ("o1", "o3") or leaf.startswith(("o1-20", "o3-20", "o3-pro")):
        return "yes"
    if leaf.startswith(("claude-3", "claude-4", "claude-sonnet-", "claude-opus-", "claude-haiku-")):
        return "yes"
    if leaf.startswith("gemini-"):
        return "yes"

    return "unknown"


def is_vision_unsupported_error(message: str) -> bool:
    """Detect upstream HTTP 400/422 errors indicating the model rejected multimodal image blocks."""
    low = (message or "").lower()
    if not low:
        return False
    if "http 400" not in low and "http 422" not in low and "http 404" not in low:
        return False
    return any(pat in low for pat in _VISION_ERROR_PATTERNS)


def load_image_for_vision(media_url: str, *, filename: str = "") -> VisionImage | None:
    """Safely load, EXIF-orient, resize, and base64-encode a vaulted image for LLM vision."""
    asset_id = extract_asset_id(media_url)
    if not asset_id:
        return None
    try:
        path, _mime = social_ops.get_media_file_path(asset_id)
    except KeyError:
        return None
    if social_ops.ALLOWED_MEDIA_EXTS.get(path.suffix.lower()) != "image":
        return None
    try:
        raw_size = path.stat().st_size
    except OSError:
        return None
    if raw_size <= 0 or raw_size > MAX_RAW_IMAGE_BYTES:
        _log.warning("Skipping vision image %s due to size %d bytes", asset_id, raw_size)
        return None

    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(path) as raw_img:
            if getattr(raw_img, "is_animated", False):
                raw_img.seek(0)
            img = ImageOps.exif_transpose(raw_img)
            img.load()
            w, h = img.size
            if w <= 0 or h <= 0:
                return None
            if max(w, h) > MAX_IMAGE_EDGE:
                scale = MAX_IMAGE_EDGE / float(max(w, h))
                new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
                img = img.resize(new_size, Image.Resampling.LANCZOS)
                w, h = img.size

            src_ext = path.suffix.lower()
            encoded: bytes | None = None
            media_type = "image/jpeg"

            # Prefer lossless PNG for UI screenshots when compact enough so small text stays crisp.
            if src_ext in (".png", ".webp", ".gif"):
                png_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA" if "A" in img.getbands() else "RGB")
                buf = BytesIO()
                png_img.save(buf, format="PNG", optimize=True)
                png_bytes = buf.getvalue()
                if len(png_bytes) <= MAX_PNG_ENCODED_BYTES:
                    encoded = png_bytes
                    media_type = "image/png"

            if encoded is None:
                if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                    rgba = img.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[-1])
                    rgb = bg
                elif img.mode != "RGB":
                    rgb = img.convert("RGB")
                else:
                    rgb = img

                for quality in (90, 82, 72, 60):
                    buf = BytesIO()
                    rgb.save(buf, format="JPEG", quality=quality, optimize=True)
                    cand = buf.getvalue()
                    encoded = cand
                    media_type = "image/jpeg"
                    if len(cand) <= MAX_ENCODED_IMAGE_BYTES:
                        break
                if encoded is not None and len(encoded) > MAX_ENCODED_IMAGE_BYTES:
                    # Final downscale pass for extremely dense images
                    shrunk = rgb.copy()
                    shrunk.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                    w, h = shrunk.size
                    buf = BytesIO()
                    shrunk.save(buf, format="JPEG", quality=72, optimize=True)
                    encoded = buf.getvalue()
                    media_type = "image/jpeg"
    except Exception as exc:  # noqa: BLE001
        _log.warning("Failed to decode vision image %s: %s", asset_id, exc)
        return None
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max

    if not encoded or len(encoded) > MAX_ENCODED_IMAGE_BYTES * 2:
        return None

    return VisionImage(
        url=f"{MEDIA_URL_PREFIX}{asset_id}",
        asset_id=asset_id,
        filename=filename or path.name.split("_", 2)[-1],
        media_type=media_type,
        data_base64=base64.b64encode(encoded).decode("ascii"),
        width=w,
        height=h,
        byte_size=len(encoded),
    )


def build_vision_unsupported_notice(model: str, provider_name: str = "") -> str:
    label = f"{provider_name} / {model}" if provider_name and model else (model or provider_name or "当前模型")
    return (
        f"当前模型（{label}）不支持图片多模态理解，图片仅保留为本地素材路径。"
        "如需让 AI 直接看图分析，请切换至支持视觉的模型（如 DeepSeek Flash / GPT-4o / Claude / Gemini / Qwen-VL / Doubao Seed 1.6 等）。"
    )


def hydrate_messages_for_wire(
    messages: list[dict[str, Any]],
    *,
    vision_enabled: bool,
    model_label: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Convert internal ``messages`` (with optional ``attachments``) into clean wire messages.

    - Always strips internal ``attachments`` keys before sending to any LLM provider.
    - When ``vision_enabled`` is True, hydrates image attachments on the most recent
      ``MAX_REHYDRATE_USER_TURNS`` image-bearing user turns into OpenAI-style multimodal
      content arrays (``_build_anthropic_request_payload`` translates those into Anthropic
      ``image`` blocks automatically).
    - When ``vision_enabled`` is False and the latest user turn carries images, injects
      a concise system note into that user turn so the text-only LLM answers honestly
      instead of hallucinating visual contents.
    """
    image_turn_indices: list[int] = []
    for idx, msg in enumerate(messages):
        if msg.get("role") != "user":
            continue
        atts = msg.get("attachments")
        if isinstance(atts, list) and any(isinstance(a, dict) and a.get("kind") == "image" for a in atts):
            image_turn_indices.append(idx)

    last_user_idx = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    latest_has_images = last_user_idx in image_turn_indices

    target_turn_indices = set(image_turn_indices[-MAX_REHYDRATE_USER_TURNS:]) if vision_enabled else set()

    wire: list[dict[str, Any]] = []
    hydrated_count = 0
    failed_count = 0
    skipped_limit_count = 0

    # Allocate total request image budget prioritizing the newest turns first.
    loaded_by_idx: dict[int, list[VisionImage]] = {}
    if vision_enabled and target_turn_indices:
        remaining = MAX_IMAGES_PER_REQUEST
        for idx in sorted(target_turn_indices, reverse=True):
            atts = [
                a for a in (messages[idx].get("attachments") or [])
                if isinstance(a, dict) and a.get("kind") == "image"
            ]
            imgs: list[VisionImage] = []
            for att in atts:
                if len(imgs) >= MAX_IMAGES_PER_MESSAGE or remaining <= 0:
                    skipped_limit_count += 1
                    continue
                loaded = load_image_for_vision(str(att.get("url") or ""), filename=str(att.get("filename") or ""))
                if loaded is not None:
                    imgs.append(loaded)
                    remaining -= 1
                    hydrated_count += 1
                else:
                    failed_count += 1
            if imgs:
                loaded_by_idx[idx] = imgs

    for idx, msg in enumerate(messages):
        clean = {k: v for k, v in msg.items() if k != "attachments"}
        if idx in loaded_by_idx:
            text_part = str(clean.get("content") or "")
            blocks: list[dict[str, Any]] = [{"type": "text", "text": text_part or "请查看并分析附带的图片内容。"}]
            for img in loaded_by_idx[idx]:
                blocks.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.media_type};base64,{img.data_base64}"},
                    }
                )
            clean["content"] = blocks
        elif not vision_enabled and idx == last_user_idx and latest_has_images:
            base_text = str(clean.get("content") or "")
            hint = (
                f"\n\n[系统说明：用户上传了图片附件，但当前模型（{model_label or '纯文本模型'}）不支持多模态视觉输入，"
                "因此未向模型传入图片像素。请如实告知用户当前模型无法直接查看图片内容并建议切换支持视觉的模型，"
                "切勿编造图片内容；如用户仅需将图片作为社媒发帖素材，仍可直接使用上述 `/api/v1/social-ops/media/...` 路径。]"
            )
            clean["content"] = base_text + hint
        wire.append(clean)

    meta = {
        "has_images": bool(image_turn_indices),
        "latest_has_images": latest_has_images,
        "hydrated_images": hydrated_count,
        "failed_images": failed_count,
        "skipped_limit_images": skipped_limit_count,
    }
    return wire, meta
