"""Zero-dependency Excel (.xlsx), CSV, and spreadsheet-paste batch import/export for profiles & proxies."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from moltskin._chromium.native import build_catalog, WEBRTC_IP_CAPABILITY
from . import (
    chromium_presets,
    config,
    cookies as cookie_store,
    db,
    email_oauth,
    profile_defaults,
    proxy_parser,
    proxy_settings,
    schemas,
    social_accounts,
    table_cookie_import,
    vault as secret_vault,
)
from .secret_store import decrypt, encrypt

MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MiB (supports bulk multi-profile exports with large Cookie JSON)
MAX_CSV_FIELD_BYTES = 4 * 1024 * 1024  # 4 MiB per CSV cell (exceeds Python default 128 KiB limit)
MAX_XLSX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB zip-bomb guard
MAX_XLSX_ENTRIES = 200
MAX_ROWS = 2000
_MIN_CONFIGURABLE_ROWS = 100
_MAX_CONFIGURABLE_ROWS = 10000
MAX_COLS = 64


def max_import_rows() -> int:
    """Return effective single-batch table import row limit (default 2000, configurable via env or settings)."""
    raw = os.getenv("MOLTSKIN_TABLE_IMPORT_MAX_ROWS", "").strip()
    if not raw:
        try:
            setting_val = db.get_setting("table_import_max_rows", None)
            if setting_val is not None:
                raw = str(setting_val).strip()
        except Exception:  # noqa: BLE001
            raw = ""
    if raw:
        try:
            val = int(raw)
            return max(_MIN_CONFIGURABLE_ROWS, min(_MAX_CONFIGURABLE_ROWS, val))
        except ValueError:
            pass
    return MAX_ROWS

_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_CELL_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NUM_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_IP_PORT_LIKE_RE = re.compile(
    r"^(?:(?:https?|socks5h?)://|\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}|[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}:\d{1,5})",
    re.I,
)
_EMAIL_LIKE_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL_LIKE_RE = re.compile(r"^https?://", re.I)

# Canonical import fields shown in the UI column mapper
FIELD_SPECS: tuple[dict[str, Any], ...] = (
    {"key": "name", "label": "窗口名称", "group": "basic", "secret": False},
    {"key": "external_id", "label": "外部编号 / 幂等键 (user_id / acc_id / serial)", "group": "basic", "secret": False},
    {"key": "social_platform", "label": "平台", "group": "basic", "secret": False},
    {"key": "account_username", "label": "账号 / 邮箱", "group": "account", "secret": False},
    {"key": "account_password", "label": "账号密码", "group": "account", "secret": True},
    {"key": "totp_secret", "label": "2FA / TOTP 密钥", "group": "account", "secret": True},
    {"key": "sms_phone", "label": "绑定手机号", "group": "account", "secret": False},
    {"key": "email_otp_address", "label": "接码邮箱地址", "group": "email", "secret": False},
    {"key": "email_password", "label": "接码邮箱密码", "group": "email", "secret": True},
    {"key": "email_oauth_refresh_token", "label": "邮箱 OAuth2 令牌", "group": "email", "secret": True},
    {"key": "email_oauth_client_id", "label": "邮箱 OAuth2 Client ID", "group": "email", "secret": False},
    {"key": "email_recovery_address", "label": "备用 / 辅助邮箱", "group": "email", "secret": False},
    {"key": "proxy", "label": "代理 IP（整串）", "group": "proxy", "secret": True},
    {"key": "proxy_protocol", "label": "代理协议", "group": "proxy", "secret": False},
    {"key": "proxy_host", "label": "代理主机", "group": "proxy", "secret": False},
    {"key": "proxy_port", "label": "代理端口", "group": "proxy", "secret": False},
    {"key": "proxy_username", "label": "代理账号", "group": "proxy", "secret": False},
    {"key": "proxy_password", "label": "代理密码", "group": "proxy", "secret": True},
    {"key": "proxy_ref_id", "label": "原平台代理编号 (proxyid)", "group": "proxy", "secret": False},
    {"key": "group_name", "label": "所属分组", "group": "basic", "secret": False},
    {"key": "modules", "label": "所属模块", "group": "basic", "secret": False},
    {"key": "startup_urls", "label": "起始页网址", "group": "basic", "secret": False},
    {"key": "tags", "label": "标签", "group": "basic", "secret": False},
    {"key": "remark", "label": "备注", "group": "basic", "secret": False},
    {"key": "cookies", "label": "Cookie", "group": "account", "secret": True},
    {"key": "os_family", "label": "操作系统（指纹）", "group": "basic", "secret": False},
    {"key": "resolution", "label": "屏幕分辨率", "group": "basic", "secret": False},
    {"key": "user_agent", "label": "自定义 User-Agent", "group": "basic", "secret": False},
)

FIELD_KEYS = frozenset(spec["key"] for spec in FIELD_SPECS)

_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "name": (
        "窗口名称", "窗口名", "窗口编号", "环境名称", "环境名", "环境编号", "浏览器名称", "浏览器名",
        "名称", "店铺名称", "店铺名",
        "name", "profile", "profilename", "window", "windowname", "accountname", "title",
        "envname", "browsername", "accname", "shopname",
    ),
    "external_id": (
        "acc_id", "accid", "user_id", "userid", "serial_number", "serialnumber", "serial",
        "external_id", "externalid", "env_id", "envid", "browser_id", "browserid",
        "外部id", "外部编号", "原平台id", "原平台编号", "环境id", "账号id", "序列号",
    ),
    "social_platform": (
        "平台", "账号平台", "打开平台", "社媒平台", "所属平台", "站点", "渠道",
        "platform", "platformname", "accountplatform", "socialplatform", "site", "channel",
    ),
    "account_username": (
        "账号", "账户", "账号邮箱", "账号/邮箱", "平台账号", "用户名", "邮箱", "登录账号", "登录名", "登录用户名",
        "account", "username", "user", "email", "mail", "login", "accountusername",
        "platformusername", "accountuser", "accusername",
    ),
    "account_password": (
        "密码", "账号密码", "登录密码", "账户密码", "平台密码",
        "password", "pass", "pwd", "accountpassword", "platformpassword",
    ),
    "totp_secret": (
        "2fa", "totp", "2fa密钥", "2fa/totp", "2fa/totp密钥", "totp密钥", "二步验证", "二步验证密钥",
        "谷歌验证", "谷歌验证码", "谷歌验证密钥", "动态码密钥", "验证码密钥", "密钥",
        "secret", "otp", "totpsecret", "fasecretkey", "fakey", "twofa", "2fasecret", "googleauth",
    ),
    "sms_phone": (
        "手机号", "绑定手机号", "电话", "手机", "sms", "phone", "smsphone", "mobile",
    ),
    "email_otp_address": (
        "接码邮箱", "接码邮箱地址", "绑定邮箱", "验证邮箱", "oauth邮箱", "outlook邮箱", "hotmail邮箱",
        "otpemail", "emailotp", "bindemail", "oauthemail", "mailaddress", "verifyemail",
    ),
    "email_password": (
        "邮箱密码", "接码邮箱密码", "邮件密码",
        "emailpassword", "mailpassword", "emailpass", "mailpass", "emailpwd", "mailpwd",
    ),
    "email_oauth_refresh_token": (
        "邮箱令牌", "邮箱token", "oauth2令牌", "oauth令牌", "刷新令牌",
        "refreshtoken", "oauthtoken", "oauthrefreshtoken", "emailtoken", "emailrefreshtoken",
        "mailtoken", "msatoken",
    ),
    "email_oauth_client_id": (
        "客户端id", "应用id", "邮箱clientid", "oauthclientid",
        "clientid", "emailclientid", "mailclientid", "appid",
    ),
    "email_recovery_address": (
        "备用邮箱", "辅助邮箱", "找回邮箱", "安全邮箱", "恢复邮箱",
        "recoveryemail", "backupemail", "secondaryemail", "altemail", "recoverymail", "backupmail",
    ),
    "proxy": (
        "代理", "代理ip", "代理地址", "代理信息", "代理串", "代理ip整串", "代理配置", "代理ip端口", "ip", "代理服务器",
        "proxy", "proxyurl", "proxystring", "proxyinfo", "proxyconfig", "proxyaddress",
    ),
    "proxy_protocol": (
        "代理协议", "代理类型", "代理方式", "代理软件", "协议类型", "协议",
        "protocol", "proxyprotocol", "proxytype", "proxysoft",
    ),
    "proxy_host": (
        "代理主机", "主机", "代理ip地址", "代理ip域名", "代理服务器地址", "ip地址", "服务器",
        "proxyhost", "host", "server", "iphost", "proxyip", "ipaddress",
    ),
    "proxy_port": (
        "代理端口", "端口", "proxyport", "port",
    ),
    "proxy_username": (
        "代理账号", "代理用户名", "代理账户", "proxyuser", "proxyusername", "proxyaccount",
    ),
    "proxy_password": (
        "代理密码", "proxypass", "proxypassword",
    ),
    "proxy_ref_id": (
        "proxyid", "proxy_id", "savedproxyid", "代理id", "代理编号", "原代理id", "原代理编号",
    ),
    "group_name": (
        "分组", "所属分组", "分组名称", "分组名", "窗口分组", "环境分组", "组名", "团队分组", "文件夹",
        "group", "groupname", "folder",
    ),
    "modules": (
        "所属模块", "模块", "业务模块", "工作台", "module", "modules", "workspace",
    ),
    "startup_urls": (
        "起始页", "起始页网址", "启动页", "启动网址", "打开网址", "指定网址", "指定打开网址",
        "工作台网址", "平台网址", "网址", "目标网址", "url", "urls", "tab", "tabs", "opentabs",
        "taburl", "taburls", "startupurl", "startupurls", "website", "openurl", "openurls",
        "workbenchurl", "domainname", "extopenurls", "extraurl", "platformurl",
    ),
    "tags": (
        "标签", "tag", "tags", "label", "labels",
    ),
    "remark": (
        "备注", "备注信息", "窗口备注", "环境备注", "说明", "描述",
        "remark", "remarks", "profileremark", "note", "notes", "memo", "comment",
    ),
    "cookies": (
        "cookie", "cookies", "cookie信息", "cookie数据", "cookie内容",
        "cookiejson", "cookiestr", "cookiebase64",
    ),
    "os_family": (
        "操作系统", "系统", "系统类型", "内核系统", "平台系统",
        "os", "ostype", "osfamily", "system", "operatingsystem",
    ),
    "resolution": (
        "屏幕分辨率", "分辨率", "resolution", "screenresolution",
    ),
    "user_agent": (
        "useragent", "ua", "浏览器ua", "自定义ua", "chromiumuseragent",
    ),
}

_MODULE_ALIASES: dict[str, str] = {
    "social": "social",
    "社媒": "social",
    "社媒运营": "social",
    "社交媒体": "social",
    "ai": "ai_web",
    "ai_web": "ai_web",
    "aiweb": "ai_web",
    "ai网页": "ai_web",
    "ai 网页": "ai_web",
    "ecommerce": "ecommerce",
    "ecom": "ecommerce",
    "电商": "ecommerce",
    "跨境电商": "ecommerce",
    "跨境": "ecommerce",
    "scraper": "scraper",
    "采集": "scraper",
    "数据采集": "scraper",
    "sales": "sales",
    "销售": "sales",
    "询盘": "sales",
    "获客": "sales",
    "销售与询盘": "sales",
    "销售与获客": "sales",
    "客户开发": "sales",
}

_MODULE_LABELS_ZH: dict[str, str] = {
    "social": "社媒运营",
    "ai_web": "AI 网页",
    "ecommerce": "跨境电商",
    "scraper": "数据采集",
    "sales": "销售与获客",
}


class TableImportError(ValueError):
    """Raised when an uploaded spreadsheet or CSV cannot be parsed safely."""


# ---------------------------------------------------------------------------
# Low-level zero-dependency XLSX / CSV / TSV reader & writer
# ---------------------------------------------------------------------------


def _normalize_header_token(raw: str) -> str:
    text = str(raw or "").strip().lower()
    text = re.sub(r"[\s_\-()（）\[\]【】:：*·/]+", "", text)
    return text


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _index_to_col_letters(idx: int) -> str:
    n = idx + 1
    out: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(ord("A") + rem))
    return "".join(reversed(out))


def _safe_xml_from_bytes(raw: bytes) -> ET.Element:
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise TableImportError("表格包含不安全的 XML 实体声明，已拒绝解析")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise TableImportError(f"Excel XML 结构损坏：{exc}") from exc


def _clean_numeric_str(raw: str) -> str:
    s = raw.strip()
    if re.fullmatch(r"-?\d+\.0+", s):
        return s.split(".", 1)[0]
    return s


def read_xlsx_bytes(data: bytes) -> list[list[str]]:
    """Parse the first worksheet of an .xlsx workbook using Python stdlib only."""
    if len(data) > MAX_FILE_BYTES:
        raise TableImportError(f"文件体积超过上限（最大 {MAX_FILE_BYTES // (1024 * 1024)} MB）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise TableImportError("不是有效的 .xlsx 文件（如果是旧版 .xls，请先在 Excel/WPS 另存为 .xlsx 或 .csv）") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_XLSX_ENTRIES:
            raise TableImportError("Excel 压缩包条目过多，已拒绝解析")
        total_uncompressed = sum(max(0, info.file_size) for info in infos)
        if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
            raise TableImportError("Excel 解压体积超过安全上限（25 MB），已拒绝解析")
        names = set(zf.namelist())

        # 1. Shared strings table (optional)
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = _safe_xml_from_bytes(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts: list[str] = []
                    for t in si.iter():
                        if t.tag.endswith("}t") or t.tag == "t":
                            if t.text:
                                parts.append(t.text)
                    shared_strings.append("".join(parts))

        # 2. Resolve first sheet path via workbook.xml + rels
        sheet_path = ""
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            wb_root = _safe_xml_from_bytes(zf.read("xl/workbook.xml"))
            rels_root = _safe_xml_from_bytes(zf.read("xl/_rels/workbook.xml.rels"))
            rel_map: dict[str, str] = {}
            for rel in rels_root.iter():
                if rel.tag.endswith("}Relationship") or rel.tag == "Relationship":
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "")
                    if rid and target:
                        rel_map[rid] = target
            for elem in wb_root.iter():
                if elem.tag.endswith("}sheet") or elem.tag == "sheet":
                    rid = ""
                    for k, v in elem.attrib.items():
                        if k.endswith("}id") or k == "r:id" or k == "id":
                            rid = v
                            break
                    target = rel_map.get(rid, "")
                    if target:
                        clean = target.lstrip("/")
                        if not clean.startswith("xl/"):
                            clean = f"xl/{clean}"
                        if clean in names:
                            sheet_path = clean
                            break

        if not sheet_path:
            candidates = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            if not candidates:
                raise TableImportError("Excel 文件中未找到任何工作表")
            sheet_path = candidates[0]

        sheet_root = _safe_xml_from_bytes(zf.read(sheet_path))
        rows: list[list[str]] = []
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_cells: dict[int, str] = {}
            next_col = 0
            for cell in row_el:
                if not (cell.tag.endswith("}c") or cell.tag == "c"):
                    continue
                ref = cell.attrib.get("r", "")
                match = _CELL_REF_RE.match(ref)
                if match:
                    col_idx = _col_letters_to_index(match.group(1))
                else:
                    col_idx = next_col
                next_col = col_idx + 1
                if col_idx >= MAX_COLS:
                    continue

                ctype = cell.attrib.get("t", "")
                value = ""
                if ctype == "s":
                    v_el = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    if v_el is not None and v_el.text:
                        try:
                            sidx = int(v_el.text.strip())
                            if 0 <= sidx < len(shared_strings):
                                value = shared_strings[sidx]
                        except ValueError:
                            value = ""
                elif ctype == "inlineStr":
                    parts = [t.text for t in cell.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text]
                    value = "".join(parts)
                elif ctype == "b":
                    v_el = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    value = "TRUE" if (v_el is not None and (v_el.text or "").strip() == "1") else "FALSE"
                else:
                    v_el = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        value = _clean_numeric_str(v_el.text) if ctype in ("", "n") else v_el.text
                row_cells[col_idx] = value

            if row_cells:
                max_c = max(row_cells.keys())
                line = [row_cells.get(i, "").strip() for i in range(max_c + 1)]
                if any(line):
                    rows.append(line)
            if len(rows) > max_import_rows() + 5:
                break

    return rows


def decode_text_bytes(data: bytes) -> str:
    if len(data) > MAX_FILE_BYTES:
        raise TableImportError(f"文件体积超过上限（最大 {MAX_FILE_BYTES // (1024 * 1024)} MB）")
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _ensure_csv_field_size_limit() -> None:
    target = min(MAX_CSV_FIELD_BYTES, sys.maxsize)
    try:
        if csv.field_size_limit() < target:
            csv.field_size_limit(target)
    except OverflowError:
        csv.field_size_limit(min(1024 * 1024, sys.maxsize))


def _count_unquoted(line: str, ch: str) -> int:
    in_quotes = False
    count = 0
    for c in line:
        if c == '"':
            in_quotes = not in_quotes
        elif c == ch and not in_quotes:
            count += 1
    return count


def parse_delimited_text(text: str) -> list[list[str]]:
    clean = (text or "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not clean.strip():
        return []
    nonempty_lines = [ln for ln in clean.split("\n") if ln.strip()]
    first_nonempty = nonempty_lines[0]
    sample_lines = nonempty_lines[:5]
    if "\t" in first_nonempty:
        delimiter = "\t"
    else:
        pipe_n = _count_unquoted(first_nonempty, "|")
        comma_n = _count_unquoted(first_nonempty, ",")
        semi_n = _count_unquoted(first_nonempty, ";")
        if (
            pipe_n > comma_n
            and pipe_n > semi_n
            and (pipe_n >= 2 or (comma_n == 0 and semi_n == 0 and all("|" in ln for ln in sample_lines)))
        ):
            delimiter = "|"
        elif semi_n > comma_n and semi_n >= 1:
            delimiter = ";"
        else:
            delimiter = ","
    _ensure_csv_field_size_limit()
    if delimiter == "|":
        # Pipe-separated account bundles are plain raw fields; don't let a `"` inside a password merge columns.
        reader = csv.reader(io.StringIO(clean), delimiter="|", quoting=csv.QUOTE_NONE)
    else:
        reader = csv.reader(io.StringIO(clean), delimiter=delimiter)
    rows: list[list[str]] = []
    row_limit = max_import_rows()
    try:
        for raw_row in reader:
            trimmed = [str(cell or "").strip() for cell in raw_row[:MAX_COLS]]
            if any(trimmed):
                rows.append(trimmed)
            if len(rows) > row_limit + 5:
                break
    except csv.Error as exc:
        raise TableImportError(f"CSV / 文本表格解析失败（如单元格过大或引号未闭合）：{exc}") from exc
    return rows


_ADSPOWER_SEP_RE = re.compile(r"^\s*\*{5,}\s*$")
_ADSPOWER_KV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]{0,31})\s*=(.*)$")
_ADSPOWER_TXT_KEYS = frozenset({
    "acc_id", "id", "serial_number", "user_id",
    "group", "group_name", "name", "remark", "tags",
    "tab", "tabs", "open_urls", "domain_name",
    "platform", "username", "password", "fakey",
    "cookie", "cookies", "ua", "user_agent", "resolution",
    "proxy_type", "proxy_soft", "proxy_host", "proxy_port",
    "proxy_user", "proxy_password", "proxyid", "proxy_id",
    "proxy_url", "ip_tab", "country", "region", "city",
})


def looks_like_adspower_kv_text(text: str) -> bool:
    """Detect AdsPower `.txt` export format (`key=value` lines, profiles separated by `****...`)."""
    clean = (text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not clean.strip():
        return False

    has_star_sep = False
    first_content_line: str | None = None
    sampled = 0
    kv_lines = 0
    known_keys: set[str] = set()

    for line in clean.split("\n"):
        if not line.strip():
            continue
        if _ADSPOWER_SEP_RE.match(line):
            has_star_sep = True
            continue
        if first_content_line is None:
            first_content_line = line
            if not _ADSPOWER_KV_RE.match(line):
                return False
        if sampled < 120:
            sampled += 1
            m = _ADSPOWER_KV_RE.match(line)
            if m:
                kv_lines += 1
                kl = m.group(1).lower()
                if kl in _ADSPOWER_TXT_KEYS:
                    known_keys.add(kl)
        elif has_star_sep:
            break

    if has_star_sep and len(known_keys) >= 2 and kv_lines >= 2:
        return True
    return len(known_keys) >= 3 and kv_lines >= 3 and (kv_lines / max(1, sampled)) >= 0.6


def parse_adspower_kv_text(text: str) -> tuple[list[str], list[list[str]], str]:
    """Parse AdsPower `.txt` key=value blocks into (headers, rows, 'adspower_txt')."""
    clean = (text or "").replace("\x00", "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    current_key: str | None = None

    def _flush() -> None:
        nonlocal current, current_key
        if current and any(v.strip() for v in current.values()):
            records.append(current)
        current = {}
        current_key = None

    for line in clean.split("\n"):
        if _ADSPOWER_SEP_RE.match(line):
            _flush()
            continue
        m = _ADSPOWER_KV_RE.match(line)
        if m:
            kl = m.group(1).strip().lower()
            val = m.group(2).strip()
            # If user pasted multiple profiles without the asterisk line, start a new block on repeated acc_id/id.
            if kl in ("acc_id", "id") and kl in current and len(current) >= 2:
                _flush()
            if kl in current and current[kl] and kl in ("tab", "tabs", "tags", "remark"):
                if val:
                    sep = "\n" if kl == "remark" else ","
                    current[kl] = f"{current[kl]}{sep}{val}"
            else:
                current[kl] = val
            current_key = kl
        elif line.strip() and current_key is not None:
            prev = current.get(current_key, "")
            current[current_key] = f"{prev}\n{line}" if prev else line

    _flush()

    if not records:
        raise TableImportError("AdsPower 文本内容中未解析到有效的环境记录")
    row_limit = max_import_rows()
    if len(records) > row_limit:
        raise TableImportError(f"单次最多导入 {row_limit} 行，当前 AdsPower 文本共 {len(records)} 条，请分批导入")

    # Preserve canonical name fallback (acc_id / id) only when `name` is empty
    for rec in records:
        if not rec.get("name"):
            fallback_name = rec.get("acc_id") or rec.get("id") or ""
            if fallback_name:
                rec["name"] = fallback_name

    headers: list[str] = []
    seen: set[str] = set()
    for rec in records:
        for k in rec.keys():
            if k not in seen and len(headers) < MAX_COLS:
                seen.add(k)
                headers.append(k)

    rows = [[rec.get(h, "") for h in headers] for rec in records]
    return headers, rows, "adspower_txt"


def _neutralize_formula(value: str) -> str:
    if not value:
        return ""
    if value[0] in _FORMULA_PREFIXES and not _PLAIN_NUM_RE.fullmatch(value):
        return "'" + value
    return value


def _display_width(text: str) -> int:
    w = 0
    for ch in text:
        w += 2 if ord(ch) > 127 else 1
    return w


def _sanitize_xml_text(value: Any, *, neutralize: bool = False) -> str:
    s = "" if value is None else str(value)
    s = _XML_CTRL_RE.sub("", s)
    if neutralize:
        s = _neutralize_formula(s)
    return s


def build_xlsx_bytes(
    sheets: list[tuple[str, list[list[Any]]]],
    *,
    neutralize_formulas: bool = False,
) -> bytes:
    """Build a valid multi-sheet .xlsx workbook with styled frozen header row using stdlib only."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        sheet_overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            f'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            f"{sheet_overrides}"
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        wb_sheets = "".join(
            f'<sheet name="{xml_escape(name[:31])}" sheetId="{i}" r:id="rId{i}"/>'
            for i, (name, _) in enumerate(sheets, start=1)
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{wb_sheets}</sheets>"
            "</workbook>",
        )
        wb_rels = "".join(
            f'<Relationship Id="rId{i}" '
            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        wb_rels += (
            f'<Relationship Id="rId{len(sheets) + 1}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
            'Target="styles.xml"/>'
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{wb_rels}"
            "</Relationships>",
        )
        # Minimal styles: 0 = regular cell, 1 = bold tinted header cell
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2">'
            '<font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><color rgb="FF1E293B"/><name val="Calibri"/></font>'
            "</fonts>"
            '<fills count="3">'
            '<fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFEEF2FF"/><bgColor indexed="64"/></patternFill></fill>'
            "</fills>"
            '<borders count="2">'
            "<border><left/><right/><top/><bottom/><diagonal/></border>"
            '<border><left/><right/><top/><bottom style="thin"><color rgb="FFCBD5E1"/></bottom><diagonal/></border>'
            "</borders>"
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1">'
            '<alignment vertical="center"/></xf>'
            "</cellXfs>"
            "</styleSheet>",
        )

        for sheet_idx, (_, grid) in enumerate(sheets, start=1):
            col_widths: dict[int, int] = {}
            row_xml_parts: list[str] = []
            for r_idx, row in enumerate(grid, start=1):
                style_attr = ' s="1"' if r_idx == 1 else ""
                cells_xml: list[str] = []
                for c_idx, raw_val in enumerate(row):
                    text = _sanitize_xml_text(raw_val, neutralize=neutralize_formulas and r_idx > 1)
                    col_widths[c_idx] = min(46, max(col_widths.get(c_idx, 10), _display_width(text) + 4))
                    ref = f"{_index_to_col_letters(c_idx)}{r_idx}"
                    preserve = ' xml:space="preserve"' if (text.startswith(" ") or text.endswith(" ") or "\n" in text) else ""
                    cells_xml.append(
                        f'<c r="{ref}" t="inlineStr"{style_attr}><is><t{preserve}>{xml_escape(text)}</t></is></c>'
                    )
                ht_attr = ' ht="22" customHeight="1"' if r_idx == 1 else ""
                row_xml_parts.append(f'<row r="{r_idx}"{ht_attr}>{"".join(cells_xml)}</row>')

            cols_xml = ""
            if col_widths:
                col_defs = "".join(
                    f'<col min="{c + 1}" max="{c + 1}" width="{w}" customWidth="1"/>'
                    for c, w in sorted(col_widths.items())
                )
                cols_xml = f"<cols>{col_defs}</cols>"

            tab_selected = ' tabSelected="1"' if sheet_idx == 1 else ""
            ws_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetViews><sheetView{tab_selected} workbookViewId="0">'
                '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
                "</sheetView></sheetViews>"
                f"{cols_xml}"
                f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
                "</worksheet>"
            )
            zf.writestr(f"xl/worksheets/sheet{sheet_idx}.xml", ws_xml)

    return buf.getvalue()


def build_csv_bytes(rows: list[list[Any]], *, neutralize_formulas: bool = False) -> bytes:
    """Build UTF-8 with BOM CSV bytes so Windows Excel opens Chinese cleanly."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    for r_idx, row in enumerate(rows):
        formatted = [
            _sanitize_xml_text(v, neutralize=neutralize_formulas and r_idx > 0)
            for v in row
        ]
        writer.writerow(formatted)
    return ("\ufeff" + out.getvalue()).encode("utf-8")


# ---------------------------------------------------------------------------
# Template generation
# ---------------------------------------------------------------------------

TEMPLATE_HEADERS: list[str] = [
    "窗口名称",
    "平台",
    "账号/邮箱",
    "账号密码",
    "2FA/TOTP密钥",
    "代理IP",
    "所属分组",
    "所属模块",
    "起始页网址",
    "标签",
    "备注",
    "Cookie",
]

TEMPLATE_SAMPLE_ROWS: list[list[str]] = [
    [
        "US-TikTok-01",
        "tiktok",
        "creator01@example.com",
        "ChangeMe#2026",
        "JBSWY3DPEHPK3PXP",
        "socks5://user01:pass01@isp.example.com:10001",
        "美区社媒A组",
        "社媒运营",
        "https://www.tiktok.com/",
        "美区,主力号",
        "示例行1：单列代理支持 socks5/http/host:port:user:pass",
        "",
    ],
    [
        "JP-Amazon-Store-02",
        "amazon",
        "jp-store02@example.com",
        "StorePass!99",
        "",
        "isp-jp.example.com:10002:jpuser:jppass",
        "日本跨境店",
        "跨境电商",
        "https://sellercentral.amazon.co.jp/",
        "日本站,店铺",
        "示例行2：也支持代理拆成5列（协议/主机/端口/账号/密码）",
        "",
    ],
]

TEMPLATE_GUIDE_ROWS: list[list[str]] = [
    ["字段", "是否必填", "格式说明与示例"],
    ["窗口名称", "选填", "留空时自动按「平台 · 账号」或序号生成；若与现有窗口重名会自动加 (2) 后缀"],
    ["平台", "选填", "如 tiktok / x / instagram / youtube / amazon / gmail / claude / chatgpt 等；自定义平台名会自动记入标签"],
    ["账号/邮箱", "选填", "账号或登录邮箱，会写入窗口凭证并可选同步到「密码保险箱」"],
    ["账号密码", "选填", "本地 Fernet 加密存储（不写入日志）"],
    ["2FA/TOTP密钥", "选填", "支持标准 Base32 密钥（如 JBSWY3DPEHPK3PXP）或 otpauth://totp/... 链接"],
    ["代理IP", "选填", "推荐单列整串：socks5://user:pass@host:port、http://host:port、host:port:user:pass 或 curl 命令；也兼容拆分为「代理协议/代理主机/代理端口/代理账号/代理密码」5列"],
    ["所属分组", "选填", "填写分组名称；若分组不存在，导入时会自动创建"],
    ["所属模块", "选填", "可留空，或填 社媒运营 / 跨境电商 / AI网页 / 数据采集（支持逗号分隔多选，亦兼容扩展模块）"],
    ["起始页网址", "选填", "多个网址用逗号或空格分隔，如 https://x.com/home"],
    ["标签", "选填", "多个标签用逗号或分号分隔，如 美区,主力号"],
    ["备注", "选填", "任意文本备注"],
    ["Cookie", "选填", "支持 JSON 数组或 Netscape 格式文本；留空跳过"],
]


def generate_template(fmt: str = "xlsx") -> tuple[bytes, str, str]:
    kind = (fmt or "xlsx").strip().lower()
    if kind == "csv":
        data = build_csv_bytes([TEMPLATE_HEADERS, *TEMPLATE_SAMPLE_ROWS])
        return data, "text/csv; charset=utf-8", "moltskin-batch-import-template.csv"
    data = build_xlsx_bytes(
        [
            ("批量导入模板", [TEMPLATE_HEADERS, *TEMPLATE_SAMPLE_ROWS]),
            ("填写说明", TEMPLATE_GUIDE_ROWS),
        ]
    )
    return (
        data,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "moltskin-batch-import-template.xlsx",
    )


# ---------------------------------------------------------------------------
# Parsing, auto-mapping, proxy & row validation
# ---------------------------------------------------------------------------


_DIRECT_PROXY_TOKENS = frozenset({
    "direct", "none", "null", "noproxy", "no_proxy", "no-proxy",
    "local", "无", "直连", "不使用代理", "本地直连", "-",
})

_VENDOR_PROXY_SOFT_TOKENS = frozenset({
    "other", "custom", "luminati", "brightdata", "oxylabs", "922s5",
    "ipidea", "ipfoxy", "rola", "kookeey", "smartproxy", "decodo", "ssh",
})

_SOURCE_LABELS: dict[str, str] = {
    "bitbrowser": "比特浏览器 (BitBrowser)",
    "adspower": "AdsPower",
    "moltskin": "Moltskin 导出",
    "account_oauth_bundle": "账号串（含 OAuth2 邮箱）",
    "generic": "通用表格",
}


def _flatten_json_profile_record(rec: dict[str, Any]) -> tuple[dict[str, str], str]:
    """Flatten a BitBrowser / AdsPower / Moltskin JSON profile dict into flat string columns."""
    flat: dict[str, str] = {}
    hint = ""

    def _put(key: str, val: Any, *, overwrite: bool = False) -> None:
        if val is None:
            return
        if not overwrite and key in flat and flat[key]:
            return
        if isinstance(val, bool):
            return
        if isinstance(val, (int, float)):
            text = _clean_numeric_str(str(val))
        elif isinstance(val, str):
            text = val.strip()
        elif isinstance(val, list):
            if not val:
                return
            if all(isinstance(x, dict) for x in val):
                text = json.dumps(val, ensure_ascii=False)
            else:
                text = ", ".join(str(x).strip() for x in val if x is not None and str(x).strip())
        elif isinstance(val, dict):
            return
        else:
            text = str(val).strip()
        if text:
            flat[key] = text

    # Detect platform signatures inside raw JSON dict
    keys_lower = {str(k).lower() for k in rec.keys()}
    if "browserfingerprint" in keys_lower or "fasecretkey" in keys_lower or "proxymethod" in keys_lower:
        hint = "bitbrowser"
    elif "user_proxy_config" in keys_lower or "fingerprint_config" in keys_lower or "fakey" in keys_lower:
        hint = "adspower"
    elif "chromium_user_agent" in keys_lower or "startup_urls" in keys_lower:
        hint = "moltskin"

    # Extract nested sub-objects first so explicit top-level values still take precedence if set
    bfp = rec.get("browserFingerPrint") or rec.get("browserFingerprint")
    if isinstance(bfp, dict):
        hint = hint or "bitbrowser"
        _put("os", bfp.get("ostype") or bfp.get("os"))
        _put("userAgent", bfp.get("userAgent"))
        if isinstance(bfp.get("openTabs"), list):
            _put("open_urls", bfp.get("openTabs"))

    upc = rec.get("user_proxy_config")
    if isinstance(upc, dict):
        hint = hint or "adspower"
        p_type = upc.get("proxy_type") or upc.get("proxy_soft")
        _put("proxy_protocol", p_type)
        _put("proxy_host", upc.get("proxy_host"))
        _put("proxy_port", upc.get("proxy_port"))
        _put("proxy_username", upc.get("proxy_user"))
        _put("proxy_password", upc.get("proxy_password"))
        _put("proxyid", upc.get("proxy_id") or upc.get("proxyid"))

    fpc = rec.get("fingerprint_config")
    if isinstance(fpc, dict):
        hint = hint or "adspower"
        _put("userAgent", fpc.get("ua") or fpc.get("user_agent"))
        _put("os", fpc.get("os"))

    nested_proxy = rec.get("proxy")
    if isinstance(nested_proxy, dict):
        _put("proxy_protocol", nested_proxy.get("protocol") or nested_proxy.get("proxy_type"))
        _put("proxy_host", nested_proxy.get("host") or nested_proxy.get("proxy_host"))
        _put("proxy_port", nested_proxy.get("port") or nested_proxy.get("proxy_port"))
        _put("proxy_username", nested_proxy.get("username") or nested_proxy.get("proxy_user"))
        _put("proxy_password", nested_proxy.get("password") or nested_proxy.get("proxy_password"))

    # Copy scalar/list top-level fields
    skip_nested_keys = {"browserfingerprint", "user_proxy_config", "fingerprint_config"}
    for raw_k, raw_v in rec.items():
        k = str(raw_k).strip()
        kl = k.lower()
        if not k or kl in skip_nested_keys:
            continue
        if kl == "proxy" and isinstance(raw_v, dict):
            continue
        if kl in ("cookie", "cookies"):
            if isinstance(raw_v, (list, dict)):
                _put("cookies", json.dumps(raw_v, ensure_ascii=False), overwrite=True)
            else:
                _put("cookies", raw_v, overwrite=True)
            continue
        if kl in ("extraurl", "open_urls", "openurls", "startup_urls", "startupurls", "url", "domain_name"):
            if isinstance(raw_v, list):
                _put("open_urls", raw_v, overwrite=True)
            elif raw_v:
                prev = flat.get("open_urls", "")
                val_s = str(raw_v).strip()
                flat["open_urls"] = f"{prev}, {val_s}" if (prev and val_s not in prev) else val_s
            continue
        if kl == "proxytype" and raw_v:
            _put("proxy_protocol", raw_v, overwrite=True)
            continue
        if kl == "proxy_soft" and raw_v:
            _put("proxy_protocol", raw_v, overwrite=False)
            continue
        _put(k, raw_v, overwrite=True)

    # Preserve BitBrowser native profile ID as external_id for idempotent re-imports
    if hint == "bitbrowser" and rec.get("id") and not any(
        flat.get(k) for k in ("external_id", "acc_id", "user_id", "serial_number", "env_id", "browser_id")
    ):
        _put("external_id", rec.get("id"))

    return flat, hint


def parse_json_table(text: str) -> tuple[list[str], list[list[str]], str]:
    """Parse BitBrowser / AdsPower / Moltskin / generic JSON profile exports into (headers, rows, source_hint)."""
    try:
        payload = json.loads(text.lstrip("\ufeff"))
    except (ValueError, RecursionError) as exc:
        raise TableImportError(f"JSON 文件格式无效：{exc}") from exc

    source_hint = ""
    records: list[Any] | None = None
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("profiles"), list):
            records = payload["profiles"]
            source_hint = "moltskin"
        elif isinstance(payload.get("list"), list):
            records = payload["list"]
        elif isinstance(payload.get("data"), list):
            records = payload["data"]
        elif isinstance(payload.get("data"), dict):
            data_obj = payload["data"]
            if isinstance(data_obj.get("list"), list):
                records = data_obj["list"]
                if "success" in payload:
                    source_hint = "bitbrowser"
                elif "code" in payload:
                    source_hint = "adspower"
            elif isinstance(data_obj.get("profiles"), list):
                records = data_obj["profiles"]
                source_hint = "moltskin"
        elif any(k in payload for k in ("name", "proxyType", "user_proxy_config", "browserFingerPrint", "cookie")):
            records = [payload]

    if not isinstance(records, list):
        raise TableImportError("JSON 内容中未找到窗口列表（支持数组 [...]、BitBrowser/AdsPower 导出 JSON 或 Moltskin JSON）")

    dict_records = [r for r in records if isinstance(r, dict)]
    if not dict_records:
        raise TableImportError("JSON 窗口列表为空，没有可导入的记录")
    row_limit = max_import_rows()
    if len(dict_records) > row_limit:
        raise TableImportError(f"单次最多导入 {row_limit} 行，当前 JSON 共 {len(dict_records)} 条，请分批导入")

    flat_rows: list[dict[str, str]] = []
    headers: list[str] = []
    seen_headers: set[str] = set()
    for rec in dict_records:
        flat, rec_hint = _flatten_json_profile_record(rec)
        if rec_hint and not source_hint:
            source_hint = rec_hint
        flat_rows.append(flat)
        for col in flat.keys():
            if col not in seen_headers and len(headers) < MAX_COLS:
                seen_headers.add(col)
                headers.append(col)

    if not headers:
        raise TableImportError("JSON 记录中未提取到可导入的字段")

    rows = [[flat.get(h, "") for h in headers] for flat in flat_rows]
    return headers, rows, source_hint


def detect_import_source(headers: list[str], source_hint: str = "") -> dict[str, str]:
    """Identify whether the imported table matches BitBrowser, AdsPower, Moltskin, or generic schema."""
    if source_hint == "adspower_txt":
        return {"id": "adspower", "label": "AdsPower 文本导出 (.txt)"}
    if source_hint in _SOURCE_LABELS:
        return {"id": source_hint, "label": _SOURCE_LABELS[source_hint]}
    norm_set = {_normalize_header_token(h) for h in headers if h}

    bit_markers = {
        "fasecretkey", "proxymethod", "proxyusername", "proxypassword",
        "browserfingerprint", "ostype", "workbenchurl", "extopenurls",
        "窗口编号", "代理方式", "备注信息",
    }
    ads_markers = {
        "proxysoft", "fakey", "domainname", "accid", "serialnumber",
        "userproxyconfig", "fingerprintconfig", "openurls",
        "proxyid", "tab", "resolution",
        "代理软件", "账号平台", "打开网址",
    }
    moltskin_markers = {"所属模块", "起始页网址", "chromiumuseragent", "2fatotp密钥"}

    bit_score = len(norm_set & bit_markers)
    ads_score = len(norm_set & ads_markers)
    ms_score = len(norm_set & moltskin_markers)

    # Extra combo signals for BitBrowser / AdsPower CSV/XLSX exports
    if "proxytype" in norm_set and ("host" in norm_set or "proxyhost" in norm_set):
        bit_score += 1
    if "proxytype" in norm_set and "proxyuser" in norm_set:
        ads_score += 1

    if bit_score >= 2 and bit_score >= ads_score:
        return {"id": "bitbrowser", "label": _SOURCE_LABELS["bitbrowser"]}
    if ads_score >= 2 and ads_score > bit_score:
        return {"id": "adspower", "label": _SOURCE_LABELS["adspower"]}
    if ms_score >= 2:
        return {"id": "moltskin", "label": _SOURCE_LABELS["moltskin"]}
    return {"id": "generic", "label": _SOURCE_LABELS["generic"]}


def _parse_input_table_with_source(
    *,
    filename: str = "",
    file_bytes: bytes | None = None,
    pasted_text: str = "",
) -> tuple[list[str], list[list[str]], bool, str]:
    """Return (headers, data_rows, had_header_row, source_hint)."""
    raw_rows: list[list[str]]
    source_hint = ""
    if file_bytes is not None and len(file_bytes) > 0:
        ext = Path(filename or "").suffix.lower()
        is_zip_magic = file_bytes[:4] == b"PK\x03\x04"
        if ext == ".xlsx" or is_zip_magic:
            raw_rows = read_xlsx_bytes(file_bytes)
        elif ext == ".xls":
            raise TableImportError("暂不支持旧版二进制 .xls，请在 Excel / WPS 中另存为 .xlsx 或 .csv 后上传")
        else:
            decoded = decode_text_bytes(file_bytes)
            stripped = decoded.lstrip("\ufeff").lstrip()
            if ext == ".json" or stripped.startswith(("[", "{")):
                headers, data_rows, source_hint = parse_json_table(decoded)
                return headers, data_rows, True, source_hint
            if looks_like_adspower_kv_text(decoded):
                headers, data_rows, source_hint = parse_adspower_kv_text(decoded)
                return headers, data_rows, True, source_hint
            raw_rows = parse_delimited_text(decoded)
    elif (pasted_text or "").strip():
        if len(pasted_text.encode("utf-8")) > MAX_FILE_BYTES:
            raise TableImportError(f"粘贴内容体积超过上限（最大 {MAX_FILE_BYTES // (1024 * 1024)} MB）")
        stripped = pasted_text.lstrip("\ufeff").lstrip()
        if stripped.startswith(("[", "{")):
            headers, data_rows, source_hint = parse_json_table(pasted_text)
            return headers, data_rows, True, source_hint
        if looks_like_adspower_kv_text(pasted_text):
            headers, data_rows, source_hint = parse_adspower_kv_text(pasted_text)
            return headers, data_rows, True, source_hint
        raw_rows = parse_delimited_text(pasted_text)
    else:
        raise TableImportError("请上传 .xlsx / .csv / .txt / .json 文件，或直接粘贴表格、JSON 或 AdsPower 导出文本")

    if not raw_rows:
        raise TableImportError("表格中没有可导入的数据行")

    max_cols = min(MAX_COLS, max(len(r) for r in raw_rows))
    padded = [r[:max_cols] + [""] * max(0, max_cols - len(r)) for r in raw_rows]

    first_row = padded[0]
    alias_lookup = _build_alias_lookup()
    header_hits = sum(1 for cell in first_row if _normalize_header_token(cell) in alias_lookup)
    looks_like_data = any(
        _EMAIL_LIKE_RE.match(cell)
        or _IP_PORT_LIKE_RE.match(cell)
        or _URL_LIKE_RE.match(cell)
        or email_oauth.looks_like_ms_refresh_token(cell)
        or email_oauth.looks_like_uuid(cell)
        for cell in first_row
        if cell
    )
    if header_hits == 0 and (looks_like_data or len(padded) == 1):
        headers = [f"列 {i + 1}" for i in range(max_cols)]
        data_rows = padded
        had_header = False
    else:
        headers = [cell or f"列 {i + 1}" for i, cell in enumerate(first_row)]
        data_rows = padded[1:]
        had_header = True

    data_rows = [r for r in data_rows if any(c.strip() for c in r)]
    if not data_rows:
        raise TableImportError("表头下方没有可导入的数据行")
    row_limit = max_import_rows()
    if len(data_rows) > row_limit:
        raise TableImportError(f"单次最多导入 {row_limit} 行，当前表格共 {len(data_rows)} 行，请分批导入")

    return headers, data_rows, had_header, source_hint


def parse_input_table(
    *,
    filename: str = "",
    file_bytes: bytes | None = None,
    pasted_text: str = "",
) -> tuple[list[str], list[list[str]], bool]:
    """Return (headers, data_rows, had_header_row)."""
    headers, data_rows, had_header, _ = _parse_input_table_with_source(
        filename=filename,
        file_bytes=file_bytes,
        pasted_text=pasted_text,
    )
    return headers, data_rows, had_header


def _build_alias_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for field_key, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            lookup[_normalize_header_token(alias)] = field_key
    return lookup


_IGNORE_FUZZY_HEADERS = frozenset({
    "id", "seq", "accid", "userid", "groupid", "proxyid", "proxymethod",
    "proxystatus", "proxycountry", "proxyregion", "proxycheck", "proxyremark",
    "serialnumber", "createdtime", "updatedtime", "createdat", "updatedat",
    "osversion", "coreversion", "language", "languages", "ipcheckservice",
    "dynamicipurl", "isipcheck", "workbench", "browserid",
})


def _fuzzy_alias_matches(alias_tok: str, header_tok: str) -> bool:
    if not alias_tok or alias_tok not in header_tok:
        return False
    # Require >= 4 chars for pure-ASCII tokens so short words like "os"/"ua"/"ip"/"url"
    # don't match inside unrelated English columns (e.g. "language", "proxyMethod", "host").
    if alias_tok.isascii():
        return len(alias_tok) >= 4
    return len(alias_tok) >= 2


def guess_column_mapping(headers: list[str], data_rows: list[list[str]], had_header: bool) -> dict[str, int | None]:
    """Auto-map canonical fields to 0-based column indices."""
    mapping: dict[str, int | None] = {spec["key"]: None for spec in FIELD_SPECS}
    used_cols: set[int] = set()
    lookup = _build_alias_lookup()

    if had_header:
        # Pass 1: exact normalized alias match
        for idx, h in enumerate(headers):
            tok = _normalize_header_token(h)
            if tok in lookup:
                fkey = lookup[tok]
                if mapping[fkey] is None:
                    mapping[fkey] = idx
                    used_cols.add(idx)

        # Pass 2: fuzzy substring match for unmapped headers
        for idx, h in enumerate(headers):
            if idx in used_cols:
                continue
            tok = _normalize_header_token(h)
            if not tok or tok in _IGNORE_FUZZY_HEADERS:
                continue
            for fkey, aliases in _HEADER_ALIASES.items():
                if mapping[fkey] is not None:
                    continue
                if fkey == "proxy" and mapping["proxy_host"] is not None:
                    continue
                if any(_fuzzy_alias_matches(_normalize_header_token(a), tok) for a in aliases):
                    mapping[fkey] = idx
                    used_cols.add(idx)
                    break
    else:
        # Headerless paste: detect OAuth2 mailbox bundles first, then fall back to generic shape inference
        sample = data_rows[:10]
        inferred_oauth = email_oauth.infer_pipe_oauth_columns(sample, len(headers))
        if inferred_oauth:
            for fkey, cidx in inferred_oauth.items():
                if fkey in mapping:
                    mapping[fkey] = cidx
                    used_cols.add(cidx)
            for idx in range(len(headers)):
                if idx in used_cols:
                    continue
                vals = [r[idx] for r in sample if idx < len(r) and r[idx]]
                if not vals:
                    continue
                if mapping["proxy"] is None and any(_IP_PORT_LIKE_RE.match(v) for v in vals):
                    mapping["proxy"] = idx
                    used_cols.add(idx)
                elif mapping["startup_urls"] is None and all(_URL_LIKE_RE.match(v) for v in vals):
                    mapping["startup_urls"] = idx
                    used_cols.add(idx)
            return mapping

        for idx in range(len(headers)):
            vals = [r[idx] for r in sample if idx < len(r) and r[idx]]
            if not vals:
                continue
            if mapping["proxy"] is None and any(_IP_PORT_LIKE_RE.match(v) for v in vals):
                mapping["proxy"] = idx
                used_cols.add(idx)
            elif mapping["startup_urls"] is None and all(_URL_LIKE_RE.match(v) for v in vals):
                mapping["startup_urls"] = idx
                used_cols.add(idx)
            elif mapping["account_username"] is None and any(_EMAIL_LIKE_RE.match(v) for v in vals):
                mapping["account_username"] = idx
                used_cols.add(idx)
        remaining = [i for i in range(len(headers)) if i not in used_cols]
        if mapping["name"] is None and remaining:
            mapping["name"] = remaining.pop(0)
        if mapping["account_username"] is None and remaining:
            mapping["account_username"] = remaining.pop(0)
        if mapping["account_password"] is None and remaining:
            mapping["account_password"] = remaining.pop(0)
        if mapping["proxy"] is None and remaining:
            mapping["proxy"] = remaining.pop(0)

    return mapping


def sanitize_mapping(
    raw_mapping: dict[str, Any] | None,
    col_count: int,
    fallback: dict[str, int | None],
) -> dict[str, int | None]:
    if not isinstance(raw_mapping, dict):
        return fallback
    cleaned: dict[str, int | None] = {spec["key"]: None for spec in FIELD_SPECS}
    for key in FIELD_KEYS:
        if key not in raw_mapping:
            continue
        val = raw_mapping[key]
        if val is None or val == "" or val == -1:
            cleaned[key] = None
            continue
        try:
            idx = int(val)
        except (TypeError, ValueError):
            continue
        if 0 <= idx < col_count:
            cleaned[key] = idx
    return cleaned


def _cell(row: list[str], mapping: dict[str, int | None], key: str) -> str:
    idx = mapping.get(key)
    if idx is None or idx < 0 or idx >= len(row):
        return ""
    return row[idx].strip()


def _parse_proxy_for_row(row: list[str], mapping: dict[str, int | None]) -> tuple[dict[str, Any] | None, str | None]:
    """Parse either single-column proxy string or 5-column split proxy fields."""
    single = _cell(row, mapping, "proxy")
    p_proto = _cell(row, mapping, "proxy_protocol")
    p_host = _cell(row, mapping, "proxy_host")
    p_port = _cell(row, mapping, "proxy_port")
    p_user = _cell(row, mapping, "proxy_username")
    p_pass = _cell(row, mapping, "proxy_password")

    if not any((single, p_host, p_port, p_user, p_pass)):
        return None, None

    proto = "http"
    host = ""
    port: int | None = None
    username = ""
    password = ""

    if single:
        # Handle explicit `direct` / `noproxy` / `无` / `直连` gracefully
        if single.lower() in _DIRECT_PROXY_TOKENS:
            return None, None
        try:
            parsed = proxy_parser.parse_proxy_text(single)
        except ValueError:
            return None, "代理格式无法识别（支持 socks5://user:pass@host:port 或 host:port:user:pass）"
        proto = str(parsed.get("protocol") or "http").lower()
        host = str(parsed.get("host") or "").strip()
        try:
            port = int(parsed.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        username = str(parsed.get("username") or "").strip()
        password = str(parsed.get("password") or "").strip()
    else:
        norm_p_proto = (p_proto or "").strip().lower()
        norm_p_host = (p_host or "").strip().lower()
        if norm_p_proto in _DIRECT_PROXY_TOKENS or norm_p_host in _DIRECT_PROXY_TOKENS:
            return None, None
        if not norm_p_host and (p_port in ("", "0")):
            return None, None
        if norm_p_proto in _VENDOR_PROXY_SOFT_TOKENS and not norm_p_host:
            return None, None
        # Split columns (also tolerates proxy_host containing host:port or full URL)
        if p_host and not p_port and ("://" in p_host or ":" in p_host):
            try:
                parsed = proxy_parser.parse_proxy_text(p_host)
            except ValueError:
                parsed = None
            if parsed:
                raw_proto = (p_proto or str(parsed.get("protocol") or "http")).strip().lower()
                proto = str(parsed.get("protocol") or "http").lower() if raw_proto in _VENDOR_PROXY_SOFT_TOKENS else raw_proto
                host = str(parsed.get("host") or "").strip()
                port = int(parsed.get("port") or 0)
                username = p_user or str(parsed.get("username") or "").strip()
                password = p_pass or str(parsed.get("password") or "").strip()
            else:
                host = p_host
        else:
            proto = norm_p_proto or "http"
            if proto in _VENDOR_PROXY_SOFT_TOKENS:
                proto = "socks5" if ("s5" in proto or "socks" in proto) else "http"
            host = p_host.strip()
            if p_port:
                if re.fullmatch(r"\d{1,5}", p_port):
                    port = int(p_port)
                else:
                    return None, f"代理端口无效：{p_port}"
            username = p_user
            password = p_pass

    if proto == "socks5h":
        proto = "socks5"
    if proto not in ("http", "https", "socks5"):
        return None, f"不支持的代理协议：{proto}（仅支持 http / https / socks5）"
    if not host or any(c.isspace() for c in host) or _CTRL_CHAR_RE.search(host):
        return None, "代理主机为空或包含非法字符"
    try:
        host = proxy_settings.normalize_host(host)
    except ValueError as exc:
        return None, f"代理主机无效（{host}）：{exc}"
    if port is None or not (1 <= port <= 65535):
        return None, f"代理端口必须是 1-65535 的整数（当前：{port or '空'}）"
    for val in (username, password):
        if val and _CTRL_CHAR_RE.search(val):
            return None, "代理账号或密码包含非法控制字符"
    if password and not username:
        return None, "填写代理密码时必须同时填写代理账号"
    if username and ":" in username and proto != "socks5":
        return None, "HTTP/HTTPS 代理用户名不能包含冒号"

    return {
        "protocol": proto,
        "host": host,
        "port": port,
        "username": username or None,
        "password": password or None,
        "name": f"{host}:{port}",
    }, None


def _proxy_dedup_key(px: dict[str, Any]) -> tuple[str, str, int, str]:
    return (
        str(px["protocol"]).lower(),
        str(px["host"]).strip().lower(),
        int(px["port"]),
        str(px.get("username") or "").strip(),
    )


def _parse_modules_cell(raw: str, default_modules: list[str] | None) -> tuple[str, list[str]]:
    tokens = [t.strip() for t in re.split(r"[,，;；|/]+", raw or "") if t.strip()]
    resolved: list[str] = []
    unknown: list[str] = []
    for tok in tokens:
        mapped = _MODULE_ALIASES.get(tok.lower()) or _MODULE_ALIASES.get(tok)
        if mapped:
            if mapped not in resolved:
                resolved.append(mapped)
        else:
            unknown.append(tok)
    if not resolved and default_modules:
        for m in default_modules:
            if m in db.PROFILE_MODULES and m not in resolved:
                resolved.append(m)
    formatted = db.format_profile_modules(resolved) if resolved else ""
    return formatted, unknown


_PLATFORM_PLACEHOLDER_TOKENS = frozenset({
    "other", "none", "null", "n/a", "-", "无", "其他", "其它",
})


def _parse_platform_cell(raw: str) -> tuple[str, list[str]]:
    """Return (canonical_social_platform, extra_tags_for_unknown_platforms)."""
    if not raw.strip():
        return "", []
    tokens = [t.strip() for t in re.split(r"[,，;；/]+", raw) if t.strip()]
    known: list[str] = []
    extra_tags: list[str] = []
    for tok in tokens:
        if tok.lower() in _PLATFORM_PLACEHOLDER_TOKENS:
            continue
        try:
            canon = social_accounts.parse_platforms(tok)
            for item in canon:
                if item not in known:
                    known.append(item)
        except ValueError:
            if tok not in extra_tags:
                extra_tags.append(tok)
    return ",".join(known), extra_tags


def _parse_startup_urls_cell(raw: str) -> tuple[list[str], str | None]:
    text = (raw or "").strip()
    if not text or text.lower() in ("[]", "none", "null", "无", "-"):
        return [], None
    parts: list[str] = []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                parts = [str(item).strip() for item in parsed if item is not None and str(item).strip()]
        except ValueError:
            parts = []
    if not parts:
        parts = [p.strip() for p in re.split(r"[\s,，;；|]+", text) if p.strip()]
    if not parts:
        return [], None
    normalized: list[str] = []
    for p in parts:
        if p.lower() in ("none", "null", "about:blank"):
            continue
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", p):
            p = "https://" + p
        normalized.append(p)
    if not normalized:
        return [], None
    try:
        validated = config.validate_startup_urls(normalized)
        return validated, None
    except ValueError as exc:
        return [], f"起始页网址无效：{exc}"


def _parse_tags_cell(raw: str) -> list[str]:
    text = (raw or "").strip()
    if not text or text.lower() in ("[]", "none", "null", "无", "-"):
        return []
    raw_items: list[str] = []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                raw_items = [str(item).strip() for item in parsed if item is not None and str(item).strip()]
        except ValueError:
            raw_items = []
    if not raw_items:
        raw_items = [t.strip() for t in re.split(r"[,，;；]+", text) if t.strip()]
    out: list[str] = []
    for clean in raw_items:
        if clean and clean not in out:
            out.append(clean[:40])
    return out[:20]


def _parse_resolution_cell(raw: str, os_family: str = "") -> tuple[str, str]:
    """Map AdsPower/CSV resolution (e.g. '1920_1080' or '1440x900') to (chromium_screen, browser_window_size)."""
    text = (raw or "").strip()
    if not text or text.lower() in ("default", "random", "none", "null", "0_0", "0x0", "默认", "随机", "-"):
        return "", ""
    if text in config.CHROMIUM_SCREEN_PRESETS:
        dim = text.split("x24@", 1)[0]
        win = dim if dim in config.CHROMIUM_BROWSER_WINDOW_SIZES else ""
        return text, win
    m = re.match(r"^(\d{3,4})\s*[xX*_×,]\s*(\d{3,4})(?:\s*x\s*24)?(?:\s*@\s*([0-9.]+))?$", text)
    if not m:
        return "", ""
    w_s, h_s, dpr_s = m.group(1), m.group(2), m.group(3)
    dim = f"{w_s}x{h_s}"
    win = dim if dim in config.CHROMIUM_BROWSER_WINDOW_SIZES else ""
    if dpr_s:
        exact = f"{dim}x24@{dpr_s}"
        if exact in config.CHROMIUM_SCREEN_PRESETS:
            return exact, win
    preferred_dprs = ("2", "1", "1.25", "1.5") if os_family == "macos" else ("1", "1.25", "1.5", "2")
    for dpr in preferred_dprs:
        cand = f"{dim}x24@{dpr}"
        if cand in config.CHROMIUM_SCREEN_PRESETS:
            return cand, win
    return "", win


@dataclass
class ParsedImportRow:
    row_num: int
    name: str = ""
    external_id: str = ""
    duplicate_external_id: bool = False
    social_platform: str = ""
    account_username: str = ""
    account_password: str = ""
    totp_secret: str = ""
    sms_phone: str = ""
    email_otp_address: str = ""
    email_password: str = ""
    email_oauth_refresh_token: str = ""
    email_oauth_client_id: str = ""
    email_recovery_address: str = ""
    email_oauth_tenant: str = ""
    has_email_oauth: bool = False
    proxy: dict[str, Any] | None = None
    proxy_action: str = "none"  # none | reuse | create
    proxy_ref_id: str = ""
    direct_ip_warning: bool = False
    group_name: str = ""
    group_id: str | None = None
    modules: str = ""
    startup_urls: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    remark: str = ""
    cookies: list[dict[str, Any]] = field(default_factory=list)
    os_family: str = ""
    chromium_screen: str = ""
    browser_window_size: str = ""
    user_agent: str = ""
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.errors:
            return "error"
        if self.warnings:
            return "warning"
        return "ok"


def _parse_cookies_for_table_row(raw_cookies: str) -> tuple[list[dict[str, Any]], list[str], str | None]:
    """Parse cookies for a batch-import row, gracefully skipping CHIPS partitioned cookies if mixed in."""
    try:
        parsed_cookies, _ = cookie_store.parse_payload(raw_cookies)
        if not parsed_cookies:
            return [], ["Cookie 列内容为空，将跳过写入"], None
        return parsed_cookies, [], None
    except cookie_store.CookieImportError as exc:
        err_msg = str(exc)
        if "分区" in err_msg:
            try:
                raw_obj = json.loads(raw_cookies.lstrip("\ufeff"))
                if isinstance(raw_obj, str):
                    raw_obj = json.loads(raw_obj)
            except (ValueError, RecursionError):
                raw_obj = None
            if isinstance(raw_obj, dict):
                raw_obj = raw_obj.get("cookies") or raw_obj.get("cookie") or raw_obj.get("data")
            if isinstance(raw_obj, list):
                valid: list[dict[str, Any]] = []
                skipped_partitioned = 0
                for entry in raw_obj:
                    if not isinstance(entry, dict):
                        continue
                    try:
                        valid.append(cookie_store._normalize(entry))
                    except cookie_store.CookieImportError as item_exc:
                        if "分区" in str(item_exc):
                            skipped_partitioned += 1
                            continue
                        return [], [], f"Cookie 格式无效：{item_exc}"
                if valid and skipped_partitioned > 0:
                    return (
                        valid,
                        [f"已跳过 {skipped_partitioned} 条 CHIPS 分区 Cookie，其余 {len(valid)} 条正常导入"],
                        None,
                    )
        return [], [], f"Cookie 格式无效：{exc}"


def _analyze_rows(
    data_rows: list[list[str]],
    mapping: dict[str, int | None],
    *,
    had_header: bool,
    reuse_proxy: bool = True,
    default_platform: str = "",
    default_modules: list[str] | None = None,
    default_group_id: str | None = None,
) -> tuple[list[ParsedImportRow], dict[str, Any]]:
    with db.session() as conn:
        existing_names = {
            str(r["name"]).strip().lower()
            for r in conn.execute("SELECT name FROM profiles").fetchall()
        }
        existing_external_ids = {
            str(r["external_id"]).strip()
            for r in conn.execute("SELECT external_id FROM profiles WHERE external_id != ''").fetchall()
        }
        group_rows = conn.execute("SELECT id, name FROM groups").fetchall()
        groups_by_exact = {str(r["name"]).strip(): r["id"] for r in group_rows}
        groups_by_lower = {str(r["name"]).strip().lower(): (r["id"], str(r["name"]).strip()) for r in group_rows}
        default_group_name = ""
        if default_group_id:
            match_g = next((r for r in group_rows if r["id"] == default_group_id), None)
            if match_g is not None:
                default_group_name = str(match_g["name"]).strip()
            else:
                default_group_id = None

        existing_proxies: dict[tuple[str, str, int, str], str] = {}
        for pr in conn.execute("SELECT id, protocol, host, port, username FROM proxies").fetchall():
            key = (
                str(pr["protocol"]).lower(),
                str(pr["host"]).strip().lower(),
                int(pr["port"]),
                str(pr["username"] or "").strip(),
            )
            existing_proxies[key] = pr["id"]

        profile_limit = int(db.get_setting("profile_limit", 200) or 0)
        current_count = int(conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0])

    seen_names_in_batch: set[str] = set()
    seen_external_ids_in_batch: set[str] = set()
    seen_proxies_in_batch: set[tuple[str, str, int, str]] = set()
    seen_new_groups: set[str] = set()
    parsed_rows: list[ParsedImportRow] = []

    row_offset = 2 if had_header else 1
    for idx, row in enumerate(data_rows):
        row_num = idx + row_offset
        item = ParsedImportRow(row_num=row_num)

        raw_name = _cell(row, mapping, "name")
        raw_external_id = _cell(row, mapping, "external_id")[:128]
        raw_platform = _cell(row, mapping, "social_platform")
        raw_user = _cell(row, mapping, "account_username")
        raw_pass = _cell(row, mapping, "account_password")
        raw_totp = _cell(row, mapping, "totp_secret")
        raw_phone = _cell(row, mapping, "sms_phone")
        raw_email_otp = _cell(row, mapping, "email_otp_address")
        raw_email_pass = _cell(row, mapping, "email_password")
        raw_email_token = _cell(row, mapping, "email_oauth_refresh_token")
        raw_email_cid = _cell(row, mapping, "email_oauth_client_id")
        raw_email_rec = _cell(row, mapping, "email_recovery_address")
        raw_group = _cell(row, mapping, "group_name")
        raw_modules = _cell(row, mapping, "modules")
        raw_urls = _cell(row, mapping, "startup_urls")
        raw_tags = _cell(row, mapping, "tags")
        raw_remark = _cell(row, mapping, "remark")
        raw_cookies = _cell(row, mapping, "cookies")
        raw_os_family = _cell(row, mapping, "os_family")
        raw_resolution = _cell(row, mapping, "resolution")
        raw_user_agent = _cell(row, mapping, "user_agent")
        raw_proxy_ref = _cell(row, mapping, "proxy_ref_id")

        effective_platform_raw = raw_platform or (default_platform or "").strip()
        plat_canon, extra_plat_tags = _parse_platform_cell(effective_platform_raw)
        item.social_platform = plat_canon
        item.account_username = raw_user[:160]
        item.account_password = raw_pass[:512]
        item.remark = raw_remark
        item.os_family = chromium_presets.infer_os_family(raw_os_family)
        if raw_user_agent:
            try:
                item.user_agent = config.validate_chromium_user_agent(raw_user_agent)
            except ValueError:
                item.warnings.append("自定义 User-Agent 含非法字符，已忽略并改用自动指纹 UA")
        if not item.os_family and item.user_agent:
            item.os_family = chromium_presets.infer_os_family(item.user_agent)
        if raw_resolution:
            scr, win = _parse_resolution_cell(raw_resolution, item.os_family)
            item.chromium_screen = scr
            item.browser_window_size = win

        item.external_id = raw_external_id
        if item.external_id:
            if item.external_id in existing_external_ids:
                item.duplicate_external_id = True
                item.warnings.append(f"外部编号 {item.external_id} 已导入，提交时将幂等跳过（不会重复创建）")
            elif item.external_id in seen_external_ids_in_batch:
                item.duplicate_external_id = True
                item.warnings.append(f"表格内外部编号 {item.external_id} 重复，仅保留首次出现的行")
            else:
                seen_external_ids_in_batch.add(item.external_id)

        # Name auto-generation when omitted
        if raw_name:
            item.name = raw_name[:120]
        elif effective_platform_raw and raw_user:
            first_plat = plat_canon.split(",", 1)[0] if plat_canon else ""
            plat_display = (
                raw_platform.strip()
                if raw_platform.strip()
                else str((social_accounts.SOCIAL_PLATFORMS.get(first_plat) or {}).get("label") or effective_platform_raw.strip())
            )
            item.name = f"{plat_display} · {raw_user.strip()}"[:120]
        elif raw_user:
            item.name = raw_user.strip()[:120]
        elif raw_email_otp:
            item.name = raw_email_otp.strip()[:120]
        elif item.external_id:
            item.name = item.external_id[:120]
        else:
            item.name = f"导入窗口-{row_num}"

        low_name = item.name.lower()
        if not item.duplicate_external_id and (low_name in existing_names or low_name in seen_names_in_batch):
            item.warnings.append("窗口重名，导入时将自动追加编号后缀")
        if not item.duplicate_external_id:
            seen_names_in_batch.add(low_name)

        # TOTP validation
        if raw_totp:
            try:
                social_accounts.parse_totp_input(raw_totp)
                item.totp_secret = raw_totp
            except (ValueError, social_accounts.TOTPError) as exc:
                item.errors.append(f"2FA/TOTP 无效：{exc}")

        # Phone validation
        if raw_phone:
            clean_phone = re.sub(r"[\s\-()]+", "", raw_phone)
            if not re.fullmatch(r"\+?[0-9]{6,20}", clean_phone):
                item.errors.append(f"手机号格式无效：{raw_phone}")
            else:
                item.sms_phone = clean_phone

        # Bound OTP email / OAuth2 credentials
        if raw_email_token:
            try:
                norm_oauth = email_oauth.normalize_config(
                    {
                        "email": raw_email_otp,
                        "email_password": raw_email_pass,
                        "refresh_token": raw_email_token,
                        "client_id": raw_email_cid,
                        "recovery_email": raw_email_rec,
                    }
                )
            except ValueError as exc:
                item.errors.append(f"接码邮箱 OAuth2 无效：{exc}")
            else:
                item.email_otp_address = norm_oauth["email"]
                item.email_password = norm_oauth["email_password"]
                item.email_oauth_refresh_token = norm_oauth["refresh_token"]
                item.email_oauth_client_id = norm_oauth["client_id"]
                item.email_recovery_address = norm_oauth["recovery_email"]
                item.email_oauth_tenant = norm_oauth["tenant"]
                item.has_email_oauth = True
                if not norm_oauth["email"]:
                    item.warnings.append("未填接码邮箱地址，将直接按 OAuth2 令牌收信")
                if email_oauth.looks_like_stripped_ms_token(norm_oauth["refresh_token"]):
                    item.warnings.append("检测到该微软令牌不含 * 号，请确认是否从聊天框/Markdown 复制时被吞掉了星号")
        elif any((raw_email_otp, raw_email_pass, raw_email_cid, raw_email_rec)):
            if raw_email_otp and not email_oauth.looks_like_email(raw_email_otp):
                item.errors.append(f"接码邮箱地址格式无效：{raw_email_otp}")
            else:
                item.email_otp_address = raw_email_otp[:200]
            if raw_email_rec and not email_oauth.looks_like_email(raw_email_rec):
                item.warnings.append(f"备用邮箱格式无效，已忽略：{raw_email_rec}")
            else:
                item.email_recovery_address = raw_email_rec[:200]
            if raw_email_pass:
                item.email_password = raw_email_pass[:512]
            if raw_email_cid:
                item.warnings.append("仅填了邮箱 Client ID、缺少 Refresh Token，未启用 OAuth2 直连接码")
            elif item.email_otp_address and item.email_password:
                item.warnings.append("仅含邮箱账密、无 OAuth2 令牌，未启用免开窗直连接码（开启同步保险箱时将保存邮箱密码）")

        # Proxy parsing & dedup check
        px, px_err = _parse_proxy_for_row(row, mapping)
        if px_err:
            item.errors.append(px_err)
        elif px is not None:
            item.proxy = px
            pkey = _proxy_dedup_key(px)
            if reuse_proxy and (pkey in existing_proxies or pkey in seen_proxies_in_batch):
                item.proxy_action = "reuse"
            else:
                item.proxy_action = "create"
                seen_proxies_in_batch.add(pkey)
        elif raw_proxy_ref and raw_proxy_ref.lower() not in ("0", "none", "null", "false", "-", "无"):
            item.proxy_ref_id = raw_proxy_ref[:80]
            item.direct_ip_warning = True
            item.warnings.append(
                f"仅含原平台代理编号（proxyid={item.proxy_ref_id}），缺少主机与端口，导入后将变为系统直连；请导入后先重新绑定代理 IP 再打开窗口，避免暴露真实 IP"
            )

        # Group lookup / auto-create
        if raw_group:
            if raw_group in groups_by_exact:
                item.group_id = groups_by_exact[raw_group]
                item.group_name = raw_group
            elif raw_group.lower() in groups_by_lower:
                gid, gname = groups_by_lower[raw_group.lower()]
                item.group_id = gid
                item.group_name = gname
            else:
                item.group_name = raw_group[:80]
                if raw_group.lower() not in seen_new_groups:
                    seen_new_groups.add(raw_group.lower())
                item.warnings.append(f"将自动创建分组「{item.group_name}」")
        elif default_group_id:
            item.group_id = default_group_id
            item.group_name = default_group_name

        # Modules
        mod_str, unknown_mods = _parse_modules_cell(raw_modules, default_modules)
        item.modules = mod_str
        if unknown_mods:
            item.warnings.append(f"忽略未知模块：{', '.join(unknown_mods)}")

        # Startup URLs
        urls, url_err = _parse_startup_urls_cell(raw_urls)
        if url_err:
            item.errors.append(url_err)
        else:
            item.startup_urls = urls

        # Tags (plus unknown platform tokens)
        tags = _parse_tags_cell(raw_tags)
        for et in extra_plat_tags:
            if et not in tags:
                tags.append(et)
        item.tags = tags

        # Cookies
        if raw_cookies and raw_cookies.strip().lower() not in ("[]", "{}", "null", "none", "无"):
            parsed_cookies, cookie_warns, cookie_err = _parse_cookies_for_table_row(raw_cookies)
            if cookie_err:
                item.errors.append(cookie_err)
            else:
                item.cookies = parsed_cookies
                item.warnings.extend(cookie_warns)

        parsed_rows.append(item)

    valid_count = sum(1 for r in parsed_rows if not r.errors)
    duplicate_count = sum(1 for r in parsed_rows if not r.errors and r.duplicate_external_id)
    new_valid_count = max(0, valid_count - duplicate_count)
    remaining_capacity = max(0, profile_limit - current_count) if profile_limit > 0 else None
    meta = {
        "total_rows": len(parsed_rows),
        "valid_rows": valid_count,
        "new_rows": new_valid_count,
        "duplicate_rows": duplicate_count,
        "warning_rows": sum(1 for r in parsed_rows if r.status == "warning"),
        "error_rows": sum(1 for r in parsed_rows if r.status == "error"),
        "proxies_to_create": sum(1 for r in parsed_rows if not r.errors and not r.duplicate_external_id and r.proxy_action == "create"),
        "proxies_to_reuse": sum(1 for r in parsed_rows if not r.errors and not r.duplicate_external_id and r.proxy_action == "reuse"),
        "direct_proxy_warning_rows": sum(1 for r in parsed_rows if not r.errors and not r.duplicate_external_id and r.direct_ip_warning),
        "groups_to_create": len(seen_new_groups),
        "cookies_rows": sum(1 for r in parsed_rows if not r.errors and not r.duplicate_external_id and r.cookies),
        "email_oauth_rows": sum(1 for r in parsed_rows if not r.errors and not r.duplicate_external_id and r.has_email_oauth),
        "profile_limit": profile_limit,
        "current_profiles": current_count,
        "remaining_capacity": remaining_capacity,
        "exceeds_limit": remaining_capacity is not None and new_valid_count > remaining_capacity,
        "max_rows": max_import_rows(),
    }
    return parsed_rows, meta


def _mask_proxy_summary(px: dict[str, Any] | None) -> str:
    if not px:
        return ""
    auth = f"{px['username']}@" if px.get("username") else ""
    return f"{px['protocol']}://{auth}{px['host']}:{px['port']}"


def preview_table(
    *,
    filename: str = "",
    file_bytes: bytes | None = None,
    pasted_text: str = "",
    raw_mapping: dict[str, Any] | None = None,
    reuse_proxy: bool = True,
    default_platform: str = "",
    default_modules: list[str] | None = None,
    default_group_id: str | None = None,
) -> dict[str, Any]:
    headers, data_rows, had_header, source_hint = _parse_input_table_with_source(
        filename=filename,
        file_bytes=file_bytes,
        pasted_text=pasted_text,
    )
    detected_source = detect_import_source(headers, source_hint)
    auto_mapping = guess_column_mapping(headers, data_rows, had_header)
    mapping = sanitize_mapping(raw_mapping, len(headers), auto_mapping) if raw_mapping is not None else auto_mapping
    if detected_source["id"] == "generic" and not had_header and mapping.get("email_oauth_refresh_token") is not None:
        detected_source = {"id": "account_oauth_bundle", "label": _SOURCE_LABELS["account_oauth_bundle"]}

    parsed_rows, summary = _analyze_rows(
        data_rows,
        mapping,
        had_header=had_header,
        reuse_proxy=reuse_proxy,
        default_platform=default_platform,
        default_modules=default_modules,
        default_group_id=default_group_id,
    )

    # Mask secret-mapped column samples so raw passwords/keys don't leak back in column chips
    secret_col_indices = {
        idx
        for spec in FIELD_SPECS
        if spec["secret"] and (idx := mapping.get(spec["key"])) is not None
    }
    columns = []
    for idx, h in enumerate(headers):
        sample = next((r[idx] for r in data_rows if idx < len(r) and r[idx]), "")
        if idx in secret_col_indices and sample:
            sample = "••••••"
        elif len(sample) > 42:
            sample = sample[:42] + "…"
        columns.append({"index": idx, "header": h, "sample": sample})

    preview_rows = []
    for item in parsed_rows:
        preview_rows.append(
            {
                "row_num": item.row_num,
                "status": item.status,
                "warnings": item.warnings,
                "errors": item.errors,
                "name": item.name,
                "external_id": item.external_id,
                "duplicate_external_id": item.duplicate_external_id,
                "social_platform": item.social_platform,
                "account_username": item.account_username,
                "has_password": bool(item.account_password),
                "has_totp": bool(item.totp_secret),
                "sms_phone": item.sms_phone,
                "email_otp_address": item.email_otp_address,
                "has_email_password": bool(item.email_password),
                "has_email_oauth": item.has_email_oauth,
                "email_recovery_address": item.email_recovery_address,
                "proxy_summary": _mask_proxy_summary(item.proxy),
                "proxy_action": item.proxy_action,
                "proxy_ref_id": item.proxy_ref_id,
                "direct_ip_warning": item.direct_ip_warning,
                "group_name": item.group_name,
                "modules": [m for m in item.modules.split(",") if m],
                "startup_urls": item.startup_urls,
                "tags": item.tags,
                "remark": item.remark,
                "cookie_count": len(item.cookies),
                "os_family": item.os_family,
            }
        )

    return {
        "had_header": had_header,
        "detected_source": detected_source,
        "columns": columns,
        "fields": list(FIELD_SPECS),
        "mapping": mapping,
        "summary": summary,
        "rows": preview_rows,
    }


def _can_auto_webrtc_proxy() -> bool:
    try:
        cat_builds, cat_def, _ = build_catalog()
        sel_build = cat_builds.get(cat_def or "")
        if sel_build is not None and WEBRTC_IP_CAPABILITY not in sel_build.capabilities:
            return False
    except Exception:  # noqa: BLE001
        pass
    return True


def _retry_cookie_rows(
    parsed: list[ParsedImportRow], requested: list[dict[str, Any]] | None, excluded: set[int],
) -> dict[str, Any]:
    """This path cannot create a profile, group, proxy, or vault item."""
    if not isinstance(requested, list) or not requested or len(requested) > len(parsed):
        raise TableImportError("请提供本次导入失败的行号、批次和原窗口，禁止整表补写")
    source = {row.row_num: row for row in parsed}
    selected: dict[int, tuple[str, str]] = {}
    for target in requested:
        if not isinstance(target, dict):
            raise TableImportError("无效的补写目标")
        row_num, pid, batch = target.get("row_num"), target.get("profile_id"), target.get("batch_id")
        if (type(row_num) is not int or row_num in selected or row_num in excluded or row_num not in source
                or not isinstance(pid, str) or not pid or not isinstance(batch, str) or not batch):
            raise TableImportError("补写目标与原表格不一致，请核对后重试")
        selected[row_num] = (pid, batch)
    success, failed = [], []
    for number, (pid, batch) in selected.items():
        row = source[number]
        entry = table_cookie_import.apply(batch, row, pid, retry=True)
        (success if entry.get("cookies_applied") else failed).append(entry)
    return {
        "created": 0, "created_profiles": [], "created_proxy_ids": [], "failed_count": len(failed),
        "failed": failed, "cookie_failed_count": len(failed), "cookie_failed_rows": failed,
        "cookies_imported": len(success), "cookies_backfilled": len(success), "cookie_backfilled_rows": success,
    }


def commit_table(
    *,
    filename: str = "",
    file_bytes: bytes | None = None,
    pasted_text: str = "",
    raw_mapping: dict[str, Any] | None = None,
    excluded_rows: list[int] | None = None,
    reuse_proxy: bool = True,
    default_platform: str = "",
    default_modules: list[str] | None = None,
    default_group_id: str | None = None,
    sync_vault: bool = True,
    randomize_fingerprint: bool = True,
    os_family: str = "auto",
    backfill_missing_cookies: bool = False,
    retry_cookie_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    headers, data_rows, had_header, source_hint = _parse_input_table_with_source(
        filename=filename,
        file_bytes=file_bytes,
        pasted_text=pasted_text,
    )
    detected_source = detect_import_source(headers, source_hint)
    auto_mapping = guess_column_mapping(headers, data_rows, had_header)
    mapping = sanitize_mapping(raw_mapping, len(headers), auto_mapping) if raw_mapping is not None else auto_mapping
    if detected_source["id"] == "generic" and not had_header and mapping.get("email_oauth_refresh_token") is not None:
        detected_source = {"id": "account_oauth_bundle", "label": _SOURCE_LABELS["account_oauth_bundle"]}

    parsed_rows, _ = _analyze_rows(
        data_rows,
        mapping,
        had_header=had_header,
        reuse_proxy=reuse_proxy,
        default_platform=default_platform,
        default_modules=default_modules,
        default_group_id=default_group_id,
    )

    excluded = {int(n) for n in (excluded_rows or [])}
    if backfill_missing_cookies or retry_cookie_rows is not None:
        return _retry_cookie_rows(parsed_rows, retry_cookie_rows, excluded)

    batch_id = uuid.uuid4().hex
    created_profiles: list[dict[str, Any]] = []
    created_proxy_ids: list[str] = []
    reused_proxy_count = 0
    created_groups: list[str] = []
    cookie_imported_profiles = 0
    cookie_backfilled_profiles = 0
    cookie_backfilled: list[dict[str, Any]] = []
    cookie_failed: list[dict[str, Any]] = []
    vault_synced = 0
    email_oauth_bound = 0
    failed: list[dict[str, Any]] = []
    skipped_duplicates: list[dict[str, Any]] = []
    skipped_excluded = 0
    batch_hw_sigs: list[str] = []
    hw_existing_collisions = 0
    hw_pool_exhausted = False
    hw_pool_size = 0

    can_auto_webrtc = _can_auto_webrtc_proxy()
    profile_limit = int(db.get_setting("profile_limit", 200) or 0)
    saved_defaults = profile_defaults.get_profile_defaults()

    with db.session() as conn:
        existing_groups_lower = {
            str(r["name"]).strip().lower(): r["id"]
            for r in conn.execute("SELECT id, name FROM groups").fetchall()
        }
        existing_proxies: dict[tuple[str, str, int, str], str] = {}
        for pr in conn.execute("SELECT id, protocol, host, port, username FROM proxies").fetchall():
            key = (
                str(pr["protocol"]).lower(),
                str(pr["host"]).strip().lower(),
                int(pr["port"]),
                str(pr["username"] or "").strip(),
            )
            existing_proxies[key] = pr["id"]
        existing_external_ids: dict[str, str] = {}
        ambiguous_external_ids: set[str] = set()
        for r in conn.execute("SELECT id, external_id FROM profiles WHERE external_id != ''"):
            ext = str(r["external_id"]).strip()
            if ext in existing_external_ids:
                ambiguous_external_ids.add(ext)
            else:
                existing_external_ids[ext] = str(r["id"])
        pending_imports = {
            (r["profile_id"], r["row_num"]): r["batch_id"]
            for r in conn.execute("SELECT profile_id, row_num, batch_id FROM pending_cookie_imports")
        }
        used_hw_sigs = chromium_presets.load_existing_hardware_signatures(conn)

    for item in parsed_rows:
        if item.row_num in excluded:
            skipped_excluded += 1
            continue
        if item.errors:
            failed.append(
                {
                    "row_num": item.row_num,
                    "name": item.name,
                    "external_id": item.external_id,
                    "reason": "；".join(item.errors),
                }
            )
            continue

        if item.external_id and item.external_id in existing_external_ids:
            existing_id = existing_external_ids[item.external_id]
            if item.external_id in ambiguous_external_ids:
                failed.append({"row_num": item.row_num, "name": item.name, "external_id": item.external_id,
                               "reason": "外部编号对应多个窗口，未修改任何窗口"})
                continue
            original_batch = pending_imports.get((existing_id, item.row_num))
            if item.cookies and original_batch:
                entry = table_cookie_import.apply(original_batch, item, existing_id, retry=True)
                if entry.get("cookies_applied"):
                    cookie_backfilled_profiles += 1
                    cookie_imported_profiles += 1
                    cookie_backfilled.append(entry)
                else:
                    failed.append(entry)
                    cookie_failed.append(entry)
                continue
            skipped_duplicates.append(
                {
                    "row_num": item.row_num,
                    "name": item.name,
                    "external_id": item.external_id,
                    "existing_profile_id": existing_id,
                    "reason": f"外部编号 {item.external_id} 已存在，已幂等跳过",
                }
            )
            continue

        ts = db.now()
        pkey = _proxy_dedup_key(item.proxy) if item.proxy is not None else None
        profile_id = f"pf_{uuid.uuid4().hex[:12]}"
        user_data_dir = config.PROFILES_DIR / profile_id
        created_dir = False
        row_group_created: tuple[str, str, str] | None = None  # (gkey, group_id, group_name)
        row_proxy_created: tuple[tuple[str, str, int, str], str] | None = None
        row_proxy_reused = False
        row_vault_synced = False
        row_hw_sig = ""
        row_hw_collision = False
        row_hw_exhausted = False
        row_hw_pool_size = 0
        final_name = item.name
        proxy_id: str | None = None
        group_id: str | None = item.group_id

        try:
            with db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")

                if item.external_id:
                    dup_row = conn.execute(
                        "SELECT id FROM profiles WHERE external_id = ?",
                        (item.external_id,),
                    ).fetchone()
                    if dup_row is not None:
                        existing_external_ids[item.external_id] = dup_row["id"]
                        skipped_duplicates.append(
                            {
                                "row_num": item.row_num,
                                "name": item.name,
                                "external_id": item.external_id,
                                "existing_profile_id": dup_row["id"],
                                "reason": f"外部编号 {item.external_id} 已存在，已幂等跳过",
                            }
                        )
                        continue

                current_total = int(conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0])
                if profile_limit > 0 and current_total >= profile_limit:
                    failed.append(
                        {
                            "row_num": item.row_num,
                            "name": item.name,
                            "external_id": item.external_id,
                            "reason": f"已达环境数量上限（{profile_limit}），可在设置中调高上限后继续导入",
                        }
                    )
                    continue

                # Validate before making groups, proxies or directories. A requested
                # preset must never turn into an empty profile on a generation error.
                proxy_id = existing_proxies.get(pkey) if reuse_proxy and pkey else None
                px_country = px_tz = px_exit_ip = ""
                if proxy_id:
                    p_geo = conn.execute(
                        "SELECT country, timezone, exit_ip FROM proxies WHERE id=?",
                        (proxy_id,),
                    ).fetchone()
                    if p_geo is not None:
                        px_country = p_geo["country"] or ""
                        px_tz = p_geo["timezone"] or ""
                        px_exit_ip = p_geo["exit_ip"] or ""

                template_random_os = profile_defaults.hardware_random_os_family(saved_defaults)
                use_template_random = bool(template_random_os)
                should_draw_preset = bool(randomize_fingerprint or use_template_random)
                preset: dict[str, Any] = {}
                if should_draw_preset:
                    effective_os = (
                        item.os_family
                        or (os_family if os_family and os_family != "auto" else "")
                        or template_random_os
                        or os_family
                        or "auto"
                    )
                    try:
                        preset = chromium_presets.generate_chromium_preset(
                            effective_os,
                            proxy_country=px_country,
                            proxy_timezone=px_tz,
                            proxy_exit_ip=px_exit_ip,
                            exclude_signatures=used_hw_sigs or None,
                        )
                    except ValueError as exc:
                        failed.append(
                            {
                                "row_num": item.row_num,
                                "name": item.name,
                                "external_id": item.external_id,
                                "reason": str(exc),
                            }
                        )
                        continue
                    row_hw_pool_size = int(preset.get("hardware_pool_size") or 0)
                    row_hw_exhausted = bool(preset.get("hardware_pool_exhausted"))
                    row_hw_collision = bool(preset.get("hardware_collision"))

                # 1. Resolve or create group
                if not group_id and item.group_name:
                    gkey = item.group_name.strip().lower()
                    if gkey in existing_groups_lower:
                        group_id = existing_groups_lower[gkey]
                    else:
                        group_id = f"gp_{uuid.uuid4().hex[:12]}"
                        conn.execute(
                            "INSERT INTO groups(id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                            (group_id, item.group_name.strip(), ts, ts),
                        )
                        row_group_created = (gkey, group_id, item.group_name.strip())

                # 2. Resolve or create proxy
                if item.proxy is not None:
                    if proxy_id:
                        row_proxy_reused = True
                    else:
                        proxy_id = f"px_{uuid.uuid4().hex[:12]}"
                        enc_px_pass = encrypt(item.proxy["password"]) if item.proxy.get("password") else None
                        conn.execute(
                            "INSERT INTO proxies(id, name, protocol, host, port, username, password, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                proxy_id,
                                item.proxy["name"],
                                item.proxy["protocol"],
                                item.proxy["host"],
                                int(item.proxy["port"]),
                                item.proxy.get("username"),
                                enc_px_pass,
                                ts,
                                ts,
                            ),
                        )
                        if pkey is not None:
                            row_proxy_created = (pkey, proxy_id)

                # 3. Merge row values + generated preset + global profile_defaults template
                final_name = db.available_profile_name(conn, item.name)
                enc_acc_pwd = encrypt(item.account_password) or "" if item.account_password else ""
                enc_totp = encrypt(item.totp_secret.strip()) or "" if item.totp_secret else ""
                enc_email_oauth = ""
                if item.has_email_oauth:
                    enc_email_oauth = email_oauth.encrypt_config(
                        {
                            "provider": email_oauth.PROVIDER_MICROSOFT_GRAPH,
                            "tenant": item.email_oauth_tenant or email_oauth.default_tenant_for_email(item.email_otp_address),
                            "email": item.email_otp_address,
                            "email_password": item.email_password,
                            "refresh_token": item.email_oauth_refresh_token,
                            "client_id": item.email_oauth_client_id,
                            "recovery_email": item.email_recovery_address,
                        }
                    )

                explicit_kwargs: dict[str, Any] = {"name": final_name}
                if item.startup_urls:
                    explicit_kwargs["startup_page"] = "custom"
                    explicit_kwargs["startup_urls"] = list(item.startup_urls)
                if should_draw_preset and preset:
                    # A separately imported screen must not inherit another template's
                    # unrelated window dimensions. Empty means the browser's default.
                    window_size = item.browser_window_size or (
                        "" if item.chromium_screen else preset.get("browser_window_size", "")
                    )
                    explicit_kwargs.update(
                        {
                            "chromium_platform": preset.get("chromium_platform") or "",
                            "chromium_webgl": preset.get("chromium_webgl") or "",
                            "chromium_hardware_concurrency": int(preset.get("chromium_hardware_concurrency") or 0),
                            "chromium_device_memory": int(preset.get("chromium_device_memory") or 0),
                            "chromium_screen": item.chromium_screen or preset.get("chromium_screen") or "",
                            "browser_window_size": window_size,
                        }
                    )
                    if use_template_random:
                        # Global template random mode: strictly preserve fixed recipe (UA left blank
                        # on same-OS unless row/template sets it; canvas/audio noise, WebRTC, geo,
                        # local_fonts and locale strictly follow global template defaults).
                        if item.user_agent:
                            explicit_kwargs["chromium_user_agent"] = item.user_agent
                        elif preset.get("cross_os_simulated") and not saved_defaults.get("chromium_user_agent"):
                            explicit_kwargs["chromium_user_agent"] = preset.get("chromium_user_agent") or ""
                    else:
                        explicit_kwargs["chromium_user_agent"] = (
                            item.user_agent or preset.get("chromium_user_agent") or ""
                        )
                        explicit_kwargs["chromium_canvas_noise"] = bool(preset.get("chromium_canvas_noise", True))
                        explicit_kwargs["chromium_audio_noise"] = bool(preset.get("chromium_audio_noise", True))
                        # Let preset auto-enable geo/webrtc ONLY when global template left them at standard.
                        if saved_defaults.get("geolocation", "standard") == "standard" and preset.get("geolocation"):
                            explicit_kwargs["geolocation"] = preset["geolocation"]
                        if saved_defaults.get("webrtc_policy", "standard") == "standard" and preset.get("webrtc_policy"):
                            explicit_kwargs["webrtc_policy"] = preset["webrtc_policy"]
                else:
                    if item.chromium_screen:
                        explicit_kwargs["chromium_screen"] = item.chromium_screen
                    if item.browser_window_size:
                        explicit_kwargs["browser_window_size"] = item.browser_window_size
                    if item.user_agent:
                        explicit_kwargs["chromium_user_agent"] = item.user_agent

                draft_profile = schemas.ProfileCreate(**explicit_kwargs)
                effective, global_defs = profile_defaults.apply_defaults_to_new_profile(draft_profile, saved_defaults)

                effective_webrtc = (
                    "proxy"
                    if (proxy_id and effective.webrtc_policy == "standard" and can_auto_webrtc)
                    else effective.webrtc_policy
                )
                has_manual_locale = bool(
                    (effective.browser_timezone or "").strip() or (effective.browser_language or "").strip()
                )
                locale_auto_val = 0 if (has_manual_locale or global_defs.get("language_mode") == "system") else 1
                eff_lang = effective.browser_language
                eff_tz = effective.browser_timezone
                if proxy_id and (px_country or px_tz or px_exit_ip):
                    px_lang, px_resolved_tz = profile_defaults.resolve_ip_locale(
                        proxy_country=px_country,
                        proxy_timezone=px_tz,
                        proxy_exit_ip=px_exit_ip,
                        allow_cached_direct_ip=False,
                    )
                    if locale_auto_val == 1:
                        eff_lang = eff_lang or px_lang
                        eff_tz = eff_tz or px_resolved_tz

                row_hw_sig = chromium_presets.hardware_signature(
                    {
                        "chromium_platform": effective.chromium_platform,
                        "chromium_webgl": effective.chromium_webgl,
                        "chromium_hardware_concurrency": effective.chromium_hardware_concurrency,
                        "chromium_device_memory": effective.chromium_device_memory,
                        "chromium_screen": effective.chromium_screen,
                        "browser_window_size": effective.browser_window_size,
                    }
                )

                user_data_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
                created_dir = True

                conn.execute(
                    "INSERT INTO profiles(id, name, group_id, proxy_id, tags, remark, os, "
                    "fingerprint, user_data_dir, headless, status, created_at, updated_at, "
                    "engine, local_fonts, media_capture, geolocation, webrtc_policy, "
                    "startup_page, startup_urls, block_images, chromium_mute_audio, "
                    "social_platform, account_username, account_password, totp_secret, "
                    "email_otp_address, email_oauth_enc, sms_phone, "
                    "chromium_hardware_concurrency, chromium_device_memory, "
                    "browser_language, browser_timezone, locale_auto, browser_window_size, chromium_screen, "
                    "chromium_platform, chromium_webgl, chromium_canvas_noise, chromium_audio_noise, "
                    "chromium_user_agent, external_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'native', '{}', ?, 0, 'ready', ?, ?, 'chromium', "
                    "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        profile_id,
                        final_name,
                        group_id,
                        proxy_id,
                        json.dumps(item.tags, ensure_ascii=False),
                        item.remark,
                        str(user_data_dir),
                        ts,
                        ts,
                        effective.local_fonts,
                        effective.media_capture,
                        effective.geolocation,
                        effective_webrtc,
                        effective.startup_page,
                        json.dumps(effective.startup_urls, ensure_ascii=False),
                        int(bool(effective.block_images)),
                        int(bool(effective.chromium_mute_audio)),
                        item.social_platform,
                        item.account_username,
                        enc_acc_pwd,
                        enc_totp,
                        item.email_otp_address,
                        enc_email_oauth,
                        item.sms_phone,
                        int(effective.chromium_hardware_concurrency or 0),
                        int(effective.chromium_device_memory or 0),
                        eff_lang,
                        eff_tz,
                        locale_auto_val,
                        effective.browser_window_size,
                        effective.chromium_screen,
                        effective.chromium_platform,
                        effective.chromium_webgl,
                        int(bool(effective.chromium_canvas_noise)),
                        int(bool(effective.chromium_audio_noise)),
                        effective.chromium_user_agent,
                        item.external_id,
                    ),
                )
                if item.modules:
                    conn.execute(
                        "INSERT INTO profile_modules(profile_id, module) VALUES (?, ?) "
                        "ON CONFLICT(profile_id) DO UPDATE SET module=excluded.module",
                        (profile_id, item.modules),
                    )

                if item.cookies:
                    table_cookie_import.remember(conn, batch_id, item, profile_id)

                # 4. Optional Vault sync inside the same per-row transaction
                if sync_vault and (item.account_username or enc_acc_pwd or enc_totp):
                    secret_vault._ensure_table(conn)
                    vault_id = f"vt_{uuid.uuid4().hex[:12]}"
                    site_url = effective.startup_urls[0] if effective.startup_urls else ""
                    conn.execute(
                        """
                        INSERT INTO vault_items
                            (id, title, platform, site_url, username, password_enc, totp_secret_enc,
                             profile_id, notes, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            vault_id,
                            final_name,
                            item.social_platform,
                            site_url,
                            item.account_username,
                            enc_acc_pwd,
                            enc_totp,
                            profile_id,
                            item.remark,
                            ts,
                            ts,
                        ),
                    )
                    row_vault_synced = True
                if sync_vault and item.email_otp_address and item.email_password:
                    secret_vault._ensure_table(conn)
                    mail_plat, mail_url = email_oauth.infer_email_vault_meta(item.email_otp_address)
                    mail_notes = f"备用邮箱：{item.email_recovery_address}" if item.email_recovery_address else ""
                    conn.execute(
                        """
                        INSERT INTO vault_items
                            (id, title, platform, site_url, username, password_enc, totp_secret_enc,
                             profile_id, notes, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?)
                        """,
                        (
                            f"vt_{uuid.uuid4().hex[:12]}",
                            f"{mail_plat.capitalize()} · {item.email_otp_address}"[:120],
                            mail_plat,
                            mail_url,
                            item.email_otp_address,
                            encrypt(item.email_password) or "",
                            profile_id,
                            mail_notes,
                            ts,
                            ts,
                        ),
                    )
                    row_vault_synced = True
        except sqlite3.IntegrityError as exc:
            if created_dir:
                shutil.rmtree(user_data_dir, ignore_errors=True)
            if item.external_id and "external_id" in str(exc).lower():
                existing_id = ""
                try:
                    with db.session() as chk:
                        r = chk.execute("SELECT id FROM profiles WHERE external_id=?", (item.external_id,)).fetchone()
                        if r is not None:
                            existing_id = r["id"]
                except Exception:  # noqa: BLE001
                    pass
                if existing_id:
                    existing_external_ids[item.external_id] = existing_id
                skipped_duplicates.append(
                    {
                        "row_num": item.row_num,
                        "name": item.name,
                        "external_id": item.external_id,
                        "existing_profile_id": existing_id,
                        "reason": f"外部编号 {item.external_id} 已存在，已幂等跳过",
                    }
                )
                continue
            failed.append(
                {
                    "row_num": item.row_num,
                    "name": item.name,
                    "external_id": item.external_id,
                    "reason": f"写入失败：{exc}",
                }
            )
            continue
        except Exception as exc:  # noqa: BLE001
            if created_dir:
                shutil.rmtree(user_data_dir, ignore_errors=True)
            failed.append(
                {
                    "row_num": item.row_num,
                    "name": item.name,
                    "external_id": item.external_id,
                    "reason": f"写入失败：{exc}",
                }
            )
            continue

        # Row transaction committed cleanly — update in-memory trackers
        if row_group_created is not None:
            gkey, gid_new, gname_new = row_group_created
            existing_groups_lower[gkey] = gid_new
            created_groups.append(gname_new)
        if row_proxy_created is not None:
            pkey_new, pid_new = row_proxy_created
            existing_proxies[pkey_new] = pid_new
            created_proxy_ids.append(pid_new)
        elif row_proxy_reused:
            reused_proxy_count += 1
        if row_vault_synced:
            vault_synced += 1
        if item.has_email_oauth:
            email_oauth_bound += 1
        if item.external_id:
            existing_external_ids[item.external_id] = profile_id
        if row_hw_sig:
            used_hw_sigs[row_hw_sig] = used_hw_sigs.get(row_hw_sig, 0) + 1
            batch_hw_sigs.append(row_hw_sig)
        if row_hw_pool_size > hw_pool_size:
            hw_pool_size = row_hw_pool_size
        if row_hw_exhausted:
            hw_pool_exhausted = True
        if row_hw_collision:
            hw_existing_collisions += 1

        # 5. Optional Cookie write (disk artifact after committed DB row)
        cookie_written = 0
        if item.cookies:
            entry = table_cookie_import.apply(batch_id, item, profile_id, retry=False)
            cookie_written = int(entry.get("cookies_applied", 0))
            if cookie_written:
                cookie_imported_profiles += 1
            else:
                failed.append(entry)
                cookie_failed.append(entry)

        created_profiles.append(
            {
                "id": profile_id,
                "name": final_name,
                "external_id": item.external_id,
                "proxy_id": proxy_id,
                "group_id": group_id,
                "cookies_applied": cookie_written,
                "has_email_oauth": item.has_email_oauth,
                "hardware_signature": row_hw_sig,
            }
        )

    hw_collision_pairs = chromium_presets.count_collision_pairs(batch_hw_sigs)

    db.log(
        "profile.table_import",
        None,
        {
            "source": detected_source["id"],
            "created": len(created_profiles),
            "failed": len(failed),
            "skipped": skipped_excluded,
            "skipped_duplicates": len(skipped_duplicates),
            "proxies_created": len(created_proxy_ids),
            "proxies_reused": reused_proxy_count,
            "groups_created": len(created_groups),
            "vault_synced": vault_synced,
            "email_oauth_bound": email_oauth_bound,
            "cookies_imported": cookie_imported_profiles,
            "hardware_collision_pairs": hw_collision_pairs,
            "hardware_existing_collisions": hw_existing_collisions,
            "hardware_pool_exhausted": hw_pool_exhausted,
        },
    )

    return {
        "detected_source": detected_source,
        "created": len(created_profiles),
        "failed_count": len(failed),
        "skipped": skipped_excluded,
        "skipped_duplicates": len(skipped_duplicates),
        "skipped_duplicate_rows": skipped_duplicates,
        "proxies_created": len(created_proxy_ids),
        "proxies_reused": reused_proxy_count,
        "groups_created": len(created_groups),
        "vault_synced": vault_synced,
        "email_oauth_bound": email_oauth_bound,
        "cookies_imported": cookie_imported_profiles,
        "cookies_backfilled": cookie_backfilled_profiles,
        "cookie_backfilled_rows": cookie_backfilled,
        "cookie_failed_count": len(cookie_failed),
        "cookie_failed_rows": cookie_failed,
        "hardware_collision_pairs": hw_collision_pairs,
        "hardware_existing_collisions": hw_existing_collisions,
        "hardware_pool_exhausted": hw_pool_exhausted,
        "hardware_pool_size": hw_pool_size,
        "max_rows": max_import_rows(),
        "created_profiles": created_profiles,
        "created_proxy_ids": created_proxy_ids,
        "failed": failed,
    }


# ---------------------------------------------------------------------------
# Export active profiles & bound proxies to Excel (.xlsx) or CSV
# ---------------------------------------------------------------------------


def export_profiles_table(
    *,
    fmt: str = "xlsx",
    profile_ids: list[str] | None = None,
    include_secrets: bool = False,
) -> tuple[bytes, str, str]:
    """Export active browser profiles with bound proxies & accounts as .xlsx or .csv."""
    with db.session() as conn:
        if profile_ids:
            rows = []
            for start in range(0, len(profile_ids), 400):
                chunk = profile_ids[start : start + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(
                    conn.execute(
                        f"""
                        SELECT p.*, g.name AS group_name, pm.module AS module_str,
                               px.protocol AS px_protocol, px.host AS px_host, px.port AS px_port,
                               px.username AS px_username, px.password AS px_password,
                               px.exit_ip AS px_exit_ip, px.country AS px_country
                        FROM profiles p
                        LEFT JOIN groups g ON g.id = p.group_id
                        LEFT JOIN profile_modules pm ON pm.profile_id = p.id
                        LEFT JOIN proxies px ON px.id = p.proxy_id
                        WHERE p.id IN ({placeholders})
                        """,
                        chunk,
                    ).fetchall()
                )
            rows.sort(key=lambda r: str(r["id"]))
            rows.sort(key=lambda r: str(r["created_at"] or ""), reverse=True)
        else:
            rows = conn.execute(
                """
                SELECT p.*, g.name AS group_name, pm.module AS module_str,
                       px.protocol AS px_protocol, px.host AS px_host, px.port AS px_port,
                       px.username AS px_username, px.password AS px_password,
                       px.exit_ip AS px_exit_ip, px.country AS px_country
                FROM profiles p
                LEFT JOIN groups g ON g.id = p.group_id
                LEFT JOIN profile_modules pm ON pm.profile_id = p.id
                LEFT JOIN proxies px ON px.id = p.proxy_id
                ORDER BY p.created_at DESC, p.id
                """
            ).fetchall()

    headers = [
        "窗口名称",
        "平台",
        "账号/邮箱",
        "账号密码" if include_secrets else "密码状态",
        "2FA/TOTP密钥" if include_secrets else "2FA状态",
        "绑定手机号",
        "代理IP",
        "出口地区",
        "所属分组",
        "所属模块",
        "起始页网址",
        "标签",
        "备注",
    ]
    grid: list[list[str]] = [headers]
    for r in rows:
        # Format proxy string
        px_str = ""
        if r["px_host"] and r["px_port"]:
            proto = r["px_protocol"] or "http"
            px_user = r["px_username"] or ""
            px_pwd = ""
            if include_secrets and r["px_password"]:
                try:
                    px_pwd = decrypt(r["px_password"]) or ""
                except Exception:  # noqa: BLE001
                    px_pwd = ""
            if px_user and px_pwd:
                px_str = f"{proto}://{px_user}:{px_pwd}@{r['px_host']}:{r['px_port']}"
            elif px_user:
                px_str = f"{proto}://{px_user}@{r['px_host']}:{r['px_port']}"
            else:
                px_str = f"{proto}://{r['px_host']}:{r['px_port']}"

        acc_pwd = ""
        if r["account_password"]:
            if include_secrets:
                try:
                    acc_pwd = decrypt(r["account_password"]) or ""
                except Exception:  # noqa: BLE001
                    acc_pwd = ""
            else:
                acc_pwd = "已加密保存"

        totp_val = ""
        if r["totp_secret"]:
            if include_secrets:
                try:
                    totp_val = decrypt(r["totp_secret"]) or ""
                except Exception:  # noqa: BLE001
                    totp_val = ""
            else:
                totp_val = "已配置"

        try:
            urls_list = json.loads(r["startup_urls"] or "[]")
            urls_str = ", ".join(str(u) for u in urls_list if u)
        except (TypeError, ValueError):
            urls_str = ""
        try:
            tags_list = json.loads(r["tags"] or "[]")
            tags_str = ", ".join(str(t) for t in tags_list if t)
        except (TypeError, ValueError):
            tags_str = ""

        mods_raw = [m for m in str(r["module_str"] or "").split(",") if m]
        mods_str = ", ".join(_MODULE_LABELS_ZH.get(m, m) for m in mods_raw)

        grid.append(
            [
                str(r["name"] or ""),
                str(r["social_platform"] or ""),
                str(r["account_username"] or ""),
                acc_pwd,
                totp_val,
                str(r["sms_phone"] or ""),
                px_str,
                str(r["px_country"] or ""),
                str(r["group_name"] or ""),
                mods_str,
                urls_str,
                tags_str,
                str(r["remark"] or ""),
            ]
        )

    db.log(
        "profile.table_export",
        None,
        {"format": fmt, "count": len(rows), "include_secrets": bool(include_secrets)},
    )
    kind = (fmt or "xlsx").strip().lower()
    if kind == "csv":
        return build_csv_bytes(grid, neutralize_formulas=True), "text/csv; charset=utf-8", "moltskin-profiles.csv"
    return (
        build_xlsx_bytes([("浏览器窗口列表", grid)], neutralize_formulas=True),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "moltskin-profiles.xlsx",
    )
