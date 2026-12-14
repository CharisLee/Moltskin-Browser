"""Comprehensive tests for zero-dependency Excel/CSV/paste batch import & table export."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from moltskin.services.core import cookies as cookie_store, db, main, secret_store, security, table_import


@pytest.fixture
def api(data_dir):
    with TestClient(main.app, headers={"Authorization": f"Bearer {security.get_token()}"}) as client:
        yield client


def test_template_download_xlsx_and_csv_roundtrip(api):
    r_xlsx = api.get("/api/v1/import/table/template?format=xlsx")
    assert r_xlsx.status_code == 200
    assert "spreadsheetml.sheet" in r_xlsx.headers["content-type"]
    rows = table_import.read_xlsx_bytes(r_xlsx.content)
    assert rows[0] == table_import.TEMPLATE_HEADERS
    assert len(rows) == 3  # header + 2 sample rows

    r_csv = api.get("/api/v1/import/table/template?format=csv")
    assert r_csv.status_code == 200
    assert r_csv.content.startswith(b"\xef\xbb\xbf")
    parsed_csv = table_import.parse_delimited_text(table_import.decode_text_bytes(r_csv.content))
    assert parsed_csv[0] == table_import.TEMPLATE_HEADERS
    assert len(parsed_csv) == 3


def test_xlsx_upload_preview_commit_dedup_proxy_vault_and_cookies(api):
    # Pre-seed an existing proxy to verify deduplication & reuse
    existing_px = api.post(
        "/api/v1/proxies",
        json={
            "name": "existing-us",
            "protocol": "socks5",
            "host": "10.20.30.40",
            "port": 10001,
            "username": "u_shared",
            "password": "p_shared",
        },
    ).raise_for_status().json()["data"]

    sample_cookies = json.dumps([
        {"name": "sid", "value": "abc123", "domain": ".example.com", "path": "/", "secure": True}
    ])
    grid = [
        ["窗口名称", "平台", "账号/邮箱", "密码", "2FA", "代理IP", "分组", "所属模块", "起始页", "标签", "备注", "Cookie"],
        [
            "US-Account-01",
            "tiktok",
            "acct01@example.com",
            "SuperSecretPwd1!",
            "JBSWY3DPEHPK3PXP",
            "socks5://u_shared:p_shared@10.20.30.40:10001",
            "美区运营组",
            "社媒运营",
            "https://www.tiktok.com/",
            "主力,美区",
            "首号",
            sample_cookies,
        ],
        [
            "JP-Account-02",
            "Shopee,InternalERP",  # known platform -> social_platform; custom -> preserved in tags
            "acct02@example.com",
            "AnotherPwd2!",
            "",
            "20.30.40.50:8080:jpuser:jppass",
            "美区运营组",
            "跨境电商",
            "https://shopee.jp/",
            "日本",
            "二号",
            "",
        ],
        [
            "JP-Account-03",
            "x",
            "acct03@example.com",
            "ThirdPwd3!",
            "",
            "20.30.40.50:8080:jpuser:jppass",  # same proxy as row 2 -> reused inside same batch
            "美区运营组",
            "",
            "",
            "",
            "",
            "",
        ],
    ]
    xlsx_bytes = table_import.build_xlsx_bytes([("Accounts", grid)])

    # 1) Preview must not write to DB and must never echo plaintext secrets
    prev_resp = api.post(
        "/api/v1/import/table/preview",
        files={"file": ("accounts.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"reuse_proxy": "true"},
    )
    assert prev_resp.status_code == 200
    raw_preview_text = prev_resp.text
    assert "SuperSecretPwd1!" not in raw_preview_text
    assert "JBSWY3DPEHPK3PXP" not in raw_preview_text
    assert "p_shared" not in raw_preview_text
    assert "jppass" not in raw_preview_text

    prev = prev_resp.json()["data"]
    assert prev["summary"]["total_rows"] == 3
    assert prev["summary"]["valid_rows"] == 3
    assert prev["summary"]["error_rows"] == 0
    assert prev["summary"]["proxies_to_reuse"] == 2  # row 1 hits DB, row 3 hits row 2
    assert prev["summary"]["proxies_to_create"] == 1
    assert prev["summary"]["groups_to_create"] == 1
    assert prev["rows"][0]["cookie_count"] == 1
    assert prev["rows"][0]["has_password"] is True
    assert prev["rows"][0]["has_totp"] is True
    assert api.get("/api/v1/profiles").json()["data"]["items"] == []

    # 2) Commit
    commit_resp = api.post(
        "/api/v1/import/table/commit",
        files={"file": ("accounts.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"reuse_proxy": "true", "sync_vault": "true", "randomize_fingerprint": "true"},
    )
    assert commit_resp.status_code == 200
    res = commit_resp.json()["data"]
    assert res["created"] == 3
    assert res["failed_count"] == 0
    assert res["proxies_created"] == 1
    assert res["proxies_reused"] == 2
    assert res["groups_created"] == 1
    assert res["vault_synced"] == 3
    assert res["cookies_imported"] == 1

    # Verify DB integrity, encryption, bindings, cookies & audit log redaction
    with db.session() as conn:
        p1 = conn.execute("SELECT * FROM profiles WHERE name='US-Account-01'").fetchone()
        p2 = conn.execute("SELECT * FROM profiles WHERE name='JP-Account-02'").fetchone()
        p3 = conn.execute("SELECT * FROM profiles WHERE name='JP-Account-03'").fetchone()
        assert p1 is not None and p2 is not None and p3 is not None
        assert p1["proxy_id"] == existing_px["id"]
        assert p2["proxy_id"] == p3["proxy_id"]
        assert p1["group_id"] == p2["group_id"] == p3["group_id"]
        # Encrypted credentials
        assert p1["account_password"] != "SuperSecretPwd1!"
        assert secret_store.decrypt(p1["account_password"]) == "SuperSecretPwd1!"
        assert secret_store.decrypt(p1["totp_secret"]) == "JBSWY3DPEHPK3PXP"
        # Known platform normalized; custom platform gracefully kept in tags
        assert p2["social_platform"] == "shopee"
        assert "InternalERP" in json.loads(p2["tags"])
        # Vault synced
        vault_count = conn.execute("SELECT COUNT(*) FROM vault_items").fetchone()[0]
        assert vault_count == 3
        # Logs contain no plaintext secrets
        logs_blob = json.dumps([dict(r) for r in conn.execute("SELECT * FROM logs").fetchall()], ensure_ascii=False)
        assert "SuperSecretPwd1!" not in logs_blob
        assert "JBSWY3DPEHPK3PXP" not in logs_blob
        assert "jppass" not in logs_blob

    # Cookie actually persisted to profile storage
    stored_cookies = cookie_store.read_cookies(p1["user_data_dir"], engine="chromium")
    assert any(c["name"] == "sid" and c["value"] == "abc123" for c in stored_cookies)


def test_gbk_csv_split_5col_proxy_and_validation_errors(api):
    csv_text = (
        "窗口名称,账号,密码,2FA,代理协议,代理主机,代理端口,代理账号,代理密码,备注\r\n"
        "华东店铺-01,shop01@demo.cn,Pass#1,,http,198.51.100.11,8888,pxu1,pxp1,正常行\r\n"
        "异常端口行,bad@demo.cn,Pass#2,,http,198.51.100.12,99999,pxu2,pxp2,端口超限\r\n"
        "异常2FA行,bad2@demo.cn,Pass#3,NOT-VALID-BASE32!!!,socks5,198.51.100.13,1080,,,密钥错误\r\n"
    )
    gbk_bytes = csv_text.encode("gb18030")

    prev = api.post(
        "/api/v1/import/table/preview",
        files={"file": ("stores.csv", gbk_bytes, "text/csv")},
    ).raise_for_status().json()["data"]
    assert prev["summary"]["total_rows"] == 3
    assert prev["summary"]["valid_rows"] == 1
    assert prev["summary"]["error_rows"] == 2
    assert prev["rows"][0]["name"] == "华东店铺-01"
    assert prev["rows"][0]["proxy_summary"] == "http://pxu1@198.51.100.11:8888"

    res = api.post(
        "/api/v1/import/table/commit",
        files={"file": ("stores.csv", gbk_bytes, "text/csv")},
    ).raise_for_status().json()["data"]
    assert res["created"] == 1
    assert res["failed_count"] == 2


def test_headerless_excel_paste_custom_mapping_and_excluded_rows(api):
    tsv = (
        "alpha\ta1@test.com\tpwdA\tsocks5://198.51.100.21:1080\n"
        "beta\tb2@test.com\tpwdB\tsocks5://198.51.100.22:1080\n"
    )
    prev = api.post(
        "/api/v1/import/table/preview",
        json={"pasted_text": tsv},
    ).raise_for_status().json()["data"]
    assert prev["had_header"] is False
    assert prev["summary"]["valid_rows"] == 2
    # Override mapping explicitly and exclude row 2
    mapping = {"name": 0, "account_username": 1, "account_password": 2, "proxy": 3}
    res = api.post(
        "/api/v1/import/table/commit",
        json={"pasted_text": tsv, "mapping": mapping, "excluded_rows": [2]},
    ).raise_for_status().json()["data"]
    assert res["created"] == 1
    assert res["skipped"] == 1
    items = api.get("/api/v1/profiles").json()["data"]["items"]
    assert [p["name"] for p in items] == ["alpha"]


def test_table_export_redaction_secrets_subset_and_formula_neutralization(api):
    px = api.post(
        "/api/v1/proxies",
        json={"name": "px1", "protocol": "socks5", "host": "198.51.100.55", "port": 1080, "username": "u1", "password": "MyProxyPassword!"},
    ).raise_for_status().json()["data"]
    p1 = api.post(
        "/api/v1/profiles",
        json={
            "name": "=HYPERLINK(\"http://evil.invalid\")",
            "account_username": "alice@example.com",
            "account_password": "MyAccountPassword!",
            "totp_secret": "JBSWY3DPEHPK3PXP",
            "proxy_id": px["id"],
            "remark": "+1+2",
        },
    ).raise_for_status().json()["data"]
    api.post("/api/v1/profiles", json={"name": "second-window"}).raise_for_status()

    # Default export redacts secrets and neutralizes formula injection
    r_safe = api.get("/api/v1/export/table?format=xlsx")
    assert r_safe.status_code == 200
    rows_safe = table_import.read_xlsx_bytes(r_safe.content)
    flat_safe = "\n".join("\t".join(r) for r in rows_safe)
    assert "MyAccountPassword!" not in flat_safe
    assert "MyProxyPassword!" not in flat_safe
    assert "JBSWY3DPEHPK3PXP" not in flat_safe
    # Formula prefix neutralized with leading single quote
    evil_row = next(r for r in rows_safe[1:] if "HYPERLINK" in r[0])
    assert evil_row[0].startswith("'=HYPERLINK")
    assert evil_row[-1].startswith("'+1+2")

    # Secret-included subset CSV export
    r_sec = api.get(f"/api/v1/export/table?format=csv&include_secrets=true&ids={p1['id']}")
    assert r_sec.status_code == 200
    rows_sec = table_import.parse_delimited_text(table_import.decode_text_bytes(r_sec.content))
    assert len(rows_sec) == 2  # header + 1 selected profile
    row_text = "\t".join(rows_sec[1])
    assert "MyAccountPassword!" in row_text
    assert "MyProxyPassword!" in row_text
    assert "JBSWY3DPEHPK3PXP" in row_text


def test_security_guards_xxe_auth_and_scoped_tokens(api):
    # XXE / DOCTYPE inside .xlsx must be rejected with 422
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><worksheet/>',
        )
    r_xxe = api.post(
        "/api/v1/import/table/preview",
        files={"file": ("evil.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_xxe.status_code == 422

    # Unauthenticated calls denied
    denied = {"Authorization": "Bearer wrong-token"}
    assert api.get("/api/v1/import/table/template", headers=denied).status_code == 401
    assert api.post("/api/v1/import/table/preview", json={"pasted_text": "a,b"}, headers=denied).status_code == 401
    assert api.post("/api/v1/import/table/commit", json={"pasted_text": "a,b"}, headers=denied).status_code == 401
    assert api.get("/api/v1/export/table", headers=denied).status_code == 401

    # Read-only scoped token may fetch blank template, but cannot import or export data
    ro = security.create_scoped_token(name="readonly-bot", scopes=["read-only"])
    ro_hdr = {"Authorization": f"Bearer {ro['token']}"}
    assert api.get("/api/v1/import/table/template", headers=ro_hdr).status_code == 200
    assert api.post("/api/v1/import/table/preview", json={"pasted_text": "a,b"}, headers=ro_hdr).status_code == 403
    assert api.post("/api/v1/import/table/commit", json={"pasted_text": "a,b"}, headers=ro_hdr).status_code == 403
    assert api.get("/api/v1/export/table", headers=ro_hdr).status_code == 403


def test_table_import_ui_markup_rendered(api):
    import re
    from moltskin.services.core.web_templates import render_index_html

    html = render_index_html(Path(__file__).resolve().parents[1] / "web")
    assert 'id="tableImportBtn"' in html
    assert 'id="tableImportMask"' in html
    assert 'id="tableExportMask"' in html
    assert '/js/table-import.js' in html
    # Ensure every local /js/*.js script referenced by index.html is actually served (200)
    for src in re.findall(r'<script\s+src="(/js/[^"]+\.js)"', html):
        resp = api.get(src)
        assert resp.status_code == 200, f"Referenced script {src} returned {resp.status_code}"


def test_bitbrowser_and_adspower_json_and_base64_cookie_migration(api):
    import base64

    # 1. BitBrowser JSON export envelope with browserFingerPrint, noproxy, and Chrome 130+ cookies (sameSite: null, partitionKey: {})
    bit_cookies = [
        {
            "name": "auth_token",
            "value": "tok_bit_01",
            "domain": ".x.com",
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "sameSite": None,
            "partitionKey": None,
            "expirationDate": 1999999999,
        }
    ]
    bit_payload = {
        "success": True,
        "data": {
            "list": [
                {
                    "name": "Bit-US-01",
                    "groupName": "比特迁移组",
                    "proxyMethod": 2,
                    "proxyType": "socks5",
                    "host": "45.67.89.10",
                    "port": 10808,
                    "proxyUserName": "bitu",
                    "proxyPassword": "BitSecretProxyPassword!",
                    "userName": "bit_acct@example.com",
                    "password": "BitSecretAccountPassword!",
                    "faSecretKey": "JBSWY3DPEHPK3PXP",
                    "remark": "主力美区号",
                    "url": "https://x.com/home",
                    "cookie": bit_cookies,
                    "browserFingerPrint": {
                        "ostype": "Win32",
                        "userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36",
                    },
                },
                {
                    "name": "Bit-Direct-02",
                    "groupName": "比特迁移组",
                    "proxyMethod": 2,
                    "proxyType": "noproxy",
                    "host": "",
                    "port": 0,
                    "remark": "直连窗口",
                    "browserFingerPrint": {"ostype": "MacIntel"},
                },
            ]
        },
    }
    bit_bytes = json.dumps(bit_payload, ensure_ascii=False).encode("utf-8")

    prev = api.post(
        "/api/v1/import/table/preview",
        files={"file": ("bitbrowser-export.json", bit_bytes, "application/json")},
    ).raise_for_status()
    assert "BitSecretProxyPassword!" not in prev.text
    assert "BitSecretAccountPassword!" not in prev.text
    prev_data = prev.json()["data"]
    assert prev_data["detected_source"]["id"] == "bitbrowser"
    assert prev_data["summary"]["total_rows"] == 2
    assert prev_data["summary"]["valid_rows"] == 2
    assert prev_data["summary"]["error_rows"] == 0
    assert prev_data["summary"]["cookies_rows"] == 1
    assert prev_data["summary"]["proxies_to_create"] == 1
    assert prev_data["rows"][0]["cookie_count"] == 1
    assert prev_data["rows"][0]["os_family"] == "windows"
    assert prev_data["rows"][1]["proxy_summary"] == ""
    assert prev_data["rows"][1]["os_family"] == "macos"

    commit_res = api.post(
        "/api/v1/import/table/commit",
        files={"file": ("bitbrowser-export.json", bit_bytes, "application/json")},
    ).raise_for_status().json()["data"]
    assert commit_res["created"] == 2
    assert commit_res["cookies_imported"] == 1
    assert commit_res["proxies_created"] == 1

    # Verify cookies & UA & OS persisted cleanly on disk
    p1_id = commit_res["created_profiles"][0]["id"]
    with db.session() as conn:
        p1 = conn.execute("SELECT * FROM profiles WHERE id=?", (p1_id,)).fetchone()
    assert "Chrome/135.0.0.0" in p1["chromium_user_agent"]
    assert p1["chromium_platform"].startswith("windows:")
    loaded_cookies = cookie_store.read_cookies(Path(p1["user_data_dir"]), engine="chromium")
    assert any(c["name"] == "auth_token" and c["value"] == "tok_bit_01" for c in loaded_cookies)

    # 2. AdsPower JSON paste with base64-encoded cookie + nested user_proxy_config
    ads_cookie_b64 = base64.b64encode(
        json.dumps([{"name": "sessionid", "value": "ads_val_99", "domain": ".tiktok.com", "path": "/"}]).encode("utf-8")
    ).decode("ascii")
    ads_payload = {
        "code": 0,
        "data": {
            "list": [
                {
                    "acc_id": "k99881",
                    "name": "Ads-TK-01",
                    "group_name": "AdsPower迁移组",
                    "domain_name": "tiktok.com",
                    "username": "ads_user",
                    "password": "AdsPassword#1",
                    "fakey": "JBSWY3DPEHPK3PXP",
                    "cookie": ads_cookie_b64,
                    "user_proxy_config": {
                        "proxy_soft": "other",
                        "proxy_type": "http",
                        "proxy_host": "88.77.66.55",
                        "proxy_port": "8000",
                        "proxy_user": "adsu",
                        "proxy_password": "AdsProxyPass!",
                    },
                }
            ]
        },
    }
    ads_prev = api.post(
        "/api/v1/import/table/preview",
        json={"pasted_text": json.dumps(ads_payload, ensure_ascii=False)},
    ).raise_for_status().json()["data"]
    assert ads_prev["detected_source"]["id"] == "adspower"
    assert ads_prev["summary"]["valid_rows"] == 1
    assert ads_prev["summary"]["cookies_rows"] == 1
    assert ads_prev["rows"][0]["cookie_count"] == 1
    assert ads_prev["rows"][0]["proxy_summary"] == "http://adsu@88.77.66.55:8000"
    assert ads_prev["rows"][0]["startup_urls"] == ["https://tiktok.com"]

    ads_commit = api.post(
        "/api/v1/import/table/commit",
        json={"pasted_text": json.dumps(ads_payload, ensure_ascii=False)},
    ).raise_for_status().json()["data"]
    assert ads_commit["created"] == 1
    assert ads_commit["cookies_imported"] == 1
    p_ads_id = ads_commit["created_profiles"][0]["id"]
    with db.session() as conn:
        p_ads = conn.execute("SELECT user_data_dir FROM profiles WHERE id=?", (p_ads_id,)).fetchone()
    ads_loaded = cookie_store.read_cookies(Path(p_ads["user_data_dir"]), engine="chromium")
    assert any(c["name"] == "sessionid" and c["value"] == "ads_val_99" for c in ads_loaded)


def test_adspower_txt_import_large_cookies_and_proxyid_warning(api):
    # Build a realistic ~200 KB Cookie JSON array (700 cookies, > Python default 128 KB csv limit)
    large_cookies = [
        {
            "name": f"ck_{i:04d}",
            "value": f"val_{i:04d}_" + ("x" * 180),
            "domain": ".tiktok.com",
            "path": "/",
            "secure": True,
            "httpOnly": (i % 2 == 0),
        }
        for i in range(700)
    ]
    large_cookie_json = json.dumps(large_cookies, ensure_ascii=False)
    assert len(large_cookie_json.encode("utf-8")) > 180_000

    adspower_txt = (
        "acc_id=k_ads_001\n"
        "id=1001\n"
        "group=AdsPower文本迁移组\n"
        "name=Ads-Txt-US-01\n"
        "remark=老号含700条Cookie\n"
        "tags=美区,主力\n"
        "tab=https://www.tiktok.com/,https://studio.tiktok.com/\n"
        "platform=tiktok\n"
        "username=ads_txt_01@example.com\n"
        "password=AdsTxtSecretPwd!1\n"
        "fakey=JBSWY3DPEHPK3PXP\n"
        f"cookie={large_cookie_json}\n"
        "ua=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36\n"
        "resolution=1920_1080\n"
        "proxy_type=socks5\n"
        "proxy_host=198.51.100.71\n"
        "proxy_port=10808\n"
        "proxy_user=adstxtu\n"
        "proxy_password=AdsTxtProxySecret!1\n"
        "**************************************************\n"
        "acc_id=k_ads_002\n"
        "id=1002\n"
        "group=AdsPower文本迁移组\n"
        "name=\n"
        "remark=仅保存了代理编号\n"
        "tags=[\"待绑代理\",\"高敏\"]\n"
        "tab=[\"https://x.com/home\"]\n"
        "platform=other\n"
        "username=ads_txt_02@example.com\n"
        "password=AdsTxtSecretPwd!2\n"
        "fakey=\n"
        "cookie=[]\n"
        "ua=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36\n"
        "resolution=1440_900\n"
        "proxy_type=noproxy\n"
        "proxy_host=\n"
        "proxy_port=\n"
        "proxyid=saved_px_9981\n"
        "**************************************************\n"
        "acc_id=k_ads_003\n"
        "id=1003\n"
        "name=Ads-Txt-iOS-Direct\n"
        "platform=none\n"
        "tab=none\n"
        "ua=Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1\n"
        "proxy_type=noproxy\n"
        "proxyid=\n"
    )

    # 1) Preview via pasted AdsPower .txt content
    prev_resp = api.post("/api/v1/import/table/preview", json={"pasted_text": adspower_txt})
    assert prev_resp.status_code == 200, prev_resp.text
    assert "AdsTxtSecretPwd!1" not in prev_resp.text
    assert "AdsTxtProxySecret!1" not in prev_resp.text
    assert "JBSWY3DPEHPK3PXP" not in prev_resp.text

    prev = prev_resp.json()["data"]
    assert prev["detected_source"]["id"] == "adspower"
    assert ".txt" in prev["detected_source"]["label"]
    assert prev["summary"]["total_rows"] == 3
    assert prev["summary"]["valid_rows"] == 3
    assert prev["summary"]["error_rows"] == 0
    assert prev["summary"]["cookies_rows"] == 1
    assert prev["summary"]["proxies_to_create"] == 1
    assert prev["summary"]["direct_proxy_warning_rows"] == 1

    r1, r2, r3 = prev["rows"]
    assert r1["name"] == "Ads-Txt-US-01"
    assert r1["has_totp"] is True
    assert r1["cookie_count"] == 700
    assert r1["startup_urls"] == ["https://www.tiktok.com/", "https://studio.tiktok.com/"]
    assert r1["proxy_summary"] == "socks5://adstxtu@198.51.100.71:10808"
    assert r1["os_family"] == "windows"
    assert r1["direct_ip_warning"] is False

    # Row 2: unnamed -> falls back to acc_id; only proxyid -> high-visibility direct-IP warning
    assert r2["name"] == "k_ads_002"
    assert r2["status"] == "warning"
    assert r2["direct_ip_warning"] is True
    assert r2["proxy_ref_id"] == "saved_px_9981"
    assert r2["proxy_summary"] == ""
    assert any("proxyid=saved_px_9981" in w and "直连" in w for w in r2["warnings"])
    assert r2["startup_urls"] == ["https://x.com/home"]
    assert r2["tags"] == ["待绑代理", "高敏"]  # JSON tags parsed cleanly; platform=other not leaked into tags
    assert r2["os_family"] == "macos"

    # Row 3: explicit direct without proxyid -> no proxyid warning; iPhone UA -> ios (not macos)
    assert r3["name"] == "Ads-Txt-iOS-Direct"
    assert r3["direct_ip_warning"] is False
    assert r3["os_family"] == "ios"
    assert r3["tags"] == []

    # 2) Commit via uploaded .txt file
    commit_resp = api.post(
        "/api/v1/import/table/commit",
        files={"file": ("adspower-export.txt", adspower_txt.encode("utf-8"), "text/plain")},
    )
    assert commit_resp.status_code == 200, commit_resp.text
    res = commit_resp.json()["data"]
    assert res["created"] == 3
    assert res["failed_count"] == 0
    assert res["cookies_imported"] == 1
    assert res["proxies_created"] == 1

    p1_id = res["created_profiles"][0]["id"]
    p2_id = res["created_profiles"][1]["id"]
    with db.session() as conn:
        p1 = conn.execute("SELECT * FROM profiles WHERE id=?", (p1_id,)).fetchone()
        p2 = conn.execute("SELECT * FROM profiles WHERE id=?", (p2_id,)).fetchone()
    assert secret_store.decrypt(p1["totp_secret"]) == "JBSWY3DPEHPK3PXP"
    assert json.loads(p1["startup_urls"]) == ["https://www.tiktok.com/", "https://studio.tiktok.com/"]
    assert p1["chromium_screen"] == "1920x1080x24@1"
    assert p1["chromium_platform"].startswith("windows:")
    assert p2["chromium_screen"] == "1440x900x24@2"
    assert p2["proxy_id"] is None
    loaded = cookie_store.read_cookies(Path(p1["user_data_dir"]), engine="chromium")
    assert len(loaded) == 700


def test_large_cookie_csv_exceeding_128kb_and_csv_error_handling(api, monkeypatch):
    # 1) CSV with a ~200 KB Cookie cell must succeed (no Python csv.Error 128 KB 500 crash)
    big_cookies = [
        {"name": f"c{i}", "value": "v" * 220, "domain": ".example.com", "path": "/"}
        for i in range(700)
    ]
    csv_bytes = table_import.build_csv_bytes(
        [
            ["name", "username", "fakey", "tab", "proxyid", "cookie"],
            ["BigCookieWin", "big@example.com", "JBSWY3DPEHPK3PXP", "https://example.com", "px_ref_7", json.dumps(big_cookies)],
        ]
    )
    assert len(csv_bytes) > 170_000

    prev = api.post(
        "/api/v1/import/table/preview",
        files={"file": ("big-cookies.csv", csv_bytes, "text/csv")},
    )
    assert prev.status_code == 200, prev.text
    pdata = prev.json()["data"]
    assert pdata["summary"]["valid_rows"] == 1
    assert pdata["rows"][0]["cookie_count"] == 700
    assert pdata["rows"][0]["has_totp"] is True
    assert pdata["rows"][0]["startup_urls"] == ["https://example.com"]
    assert pdata["rows"][0]["direct_ip_warning"] is True
    assert pdata["summary"]["direct_proxy_warning_rows"] == 1

    # 2) If csv.reader still hits a csv.Error (e.g., cell exceeds even raised limit), return 422 instead of 500
    import csv as _csv

    orig_limit = _csv.field_size_limit()
    try:
        monkeypatch.setattr(table_import, "MAX_CSV_FIELD_BYTES", 100)
        _csv.field_size_limit(100)
        err_resp = api.post(
            "/api/v1/import/table/preview",
            files={"file": ("too-wide-cell.csv", csv_bytes, "text/csv")},
        )
        assert err_resp.status_code == 422, err_resp.text
        assert err_resp.json()["error"]["code"] == "TABLE_PARSE_ERROR"
    finally:
        _csv.field_size_limit(orig_limit)


def test_adspower_txt_detection_has_no_false_positives_on_csv_and_handles_single_profile():
    # Normal CSV with `=` in query string / formula must NOT trigger AdsPower KV parser
    csv_text = "name,startup_urls,remark\nWin1,https://example.com/?a=1&b=2,=1+1\n"
    assert table_import.looks_like_adspower_kv_text(csv_text) is False

    # Single AdsPower profile pasted without any asterisk separator line must still parse cleanly
    single_txt = "acc_id=k_single\nname=Single-Ads\nfakey=JBSWY3DPEHPK3PXP\ntab=https://tiktok.com\n"
    assert table_import.looks_like_adspower_kv_text(single_txt) is True
    headers, rows, hint = table_import.parse_adspower_kv_text(single_txt)
    assert hint == "adspower_txt"
    assert len(rows) == 1
    assert dict(zip(headers, rows[0]))["name"] == "Single-Ads"

    # Mixed CHIPS partitioned cookies inside a batch import row skip only the partitioned entries with warning
    mixed = json.dumps([
        {"name": "sid", "value": "ok_1", "domain": ".tiktok.com", "path": "/"},
        {"name": "chips_tok", "value": "p_1", "domain": ".google.com", "path": "/", "partitionKey": {"topLevelSite": "https://tiktok.com"}},
    ])
    kept, warns, err = table_import._parse_cookies_for_table_row(mixed)
    assert err is None
    assert len(kept) == 1 and kept[0]["name"] == "sid"
    assert any("分区" in w for w in warns)


def test_table_import_inherits_global_profile_defaults(api):
    # Configure non-default global template (local_fonts=restricted, privacy, startup, fixed locale)
    upd = api.put(
        "/api/v1/settings",
        json={
            "profile_defaults": {
                "language_mode": "fixed",
                "browser_language": "en-US",
                "browser_timezone": "America/New_York",
                "startup_page": "custom",
                "startup_urls": ["https://template.example.com"],
                "local_fonts": "restricted",
                "webrtc_policy": "disabled",
                "geolocation": "blocked",
                "block_images": True,
                "chromium_mute_audio": True,
                "chromium_canvas_noise": True,
                "chromium_audio_noise": True,
            }
        },
    )
    assert upd.status_code == 200, upd.text

    csv_text = (
        "acc_id,name,os,startup_urls\n"
        "tpl_01,Template-Row-DefaultUrl,macOS,\n"
        "tpl_02,Template-Row-CustomUrl,macOS,https://row-specific.example.com\n"
    )
    res = api.post(
        "/api/v1/import/table/commit",
        json={"pasted_text": csv_text, "randomize_fingerprint": True},
    ).raise_for_status().json()["data"]
    assert res["created"] == 2
    assert res["failed_count"] == 0

    profiles = [
        api.get(f"/api/v1/profiles/{item['id']}").raise_for_status().json()["data"]
        for item in res["created_profiles"]
    ]
    for p in profiles:
        assert p["local_fonts"] == "restricted"
        assert p["webrtc_policy"] == "disabled"
        assert p["geolocation"] == "blocked"
        assert p["block_images"] is True
        assert p["chromium_mute_audio"] is True
        assert p["chromium_canvas_noise"] is True
        assert p["chromium_audio_noise"] is True
        assert p["browser_language"] == "en-US"
        assert p["browser_timezone"] == "America/New_York"

    assert profiles[0]["startup_page"] == "custom"
    assert profiles[0]["startup_urls"] == ["https://template.example.com"]
    assert profiles[1]["startup_page"] == "custom"
    assert profiles[1]["startup_urls"] == ["https://row-specific.example.com"]

    # Also test randomize_fingerprint=False inherits template hardware & noise
    csv_no_rand = "acc_id,name\ntpl_03,Template-NoRand\n"
    res2 = api.post(
        "/api/v1/import/table/commit",
        json={"pasted_text": csv_no_rand, "randomize_fingerprint": False},
    ).raise_for_status().json()["data"]
    assert res2["created"] == 1
    p3 = api.get(f"/api/v1/profiles/{res2['created_profiles'][0]['id']}").raise_for_status().json()["data"]
    assert p3["local_fonts"] == "restricted"
    assert p3["chromium_canvas_noise"] is True
    assert p3["chromium_audio_noise"] is True


def test_table_import_external_id_idempotent_retry_and_per_row_transaction(api):
    # Limit to 3 profiles so row 5 fails with profile_limit while row 4 fails with invalid 2FA;
    # rows 1-3 MUST commit independently without being rolled back.
    api.put("/api/v1/settings", json={"profile_limit": 3}).raise_for_status()

    csv_round1 = (
        "acc_id,name,totp_secret\n"
        "ads_id_01,Shop-01,JBSWY3DPEHPK3PXP\n"
        "ads_id_02,Shop-02,JBSWY3DPEHPK3PXP\n"
        "ads_id_03,Shop-03,JBSWY3DPEHPK3PXP\n"
        "ads_id_04,Shop-04,NOT_VALID_BASE32!!!\n"
        "ads_id_05,Shop-05,JBSWY3DPEHPK3PXP\n"
    )
    r1 = api.post("/api/v1/import/table/commit", json={"pasted_text": csv_round1}).raise_for_status().json()["data"]
    assert r1["created"] == 3
    assert r1["failed_count"] == 2
    assert r1["skipped_duplicates"] == 0
    failed_ext_ids = {f["external_id"] for f in r1["failed"]}
    assert failed_ext_ids == {"ads_id_04", "ads_id_05"}

    # Previewing the fixed full CSV flags rows 1-3 as already imported (duplicate_external_id)
    api.put("/api/v1/settings", json={"profile_limit": 20}).raise_for_status()
    csv_round2 = csv_round1.replace("NOT_VALID_BASE32!!!", "JBSWY3DPEHPK3PXP")
    prev = api.post("/api/v1/import/table/preview", json={"pasted_text": csv_round2}).raise_for_status().json()["data"]
    assert prev["summary"]["duplicate_rows"] == 3
    assert prev["summary"]["new_rows"] == 2
    assert [r["duplicate_external_id"] for r in prev["rows"]] == [True, True, True, False, False]

    # Re-committing the FULL 5-row file is 100% idempotent: skips 1-3, creates ONLY 4 & 5!
    r2 = api.post("/api/v1/import/table/commit", json={"pasted_text": csv_round2}).raise_for_status().json()["data"]
    assert r2["created"] == 2
    assert r2["skipped_duplicates"] == 3
    assert r2["failed_count"] == 0
    assert {p["external_id"] for p in r2["created_profiles"]} == {"ads_id_04", "ads_id_05"}

    # Third commit of the exact same file creates 0 new profiles
    r3 = api.post("/api/v1/import/table/commit", json={"pasted_text": csv_round2}).raise_for_status().json()["data"]
    assert r3["created"] == 0
    assert r3["skipped_duplicates"] == 5

    with db.session() as conn:
        total = conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
        ext_ids = {
            row["external_id"]
            for row in conn.execute("SELECT external_id FROM profiles WHERE external_id != ''").fetchall()
        }
    assert total == 5
    assert ext_ids == {"ads_id_01", "ads_id_02", "ads_id_03", "ads_id_04", "ads_id_05"}


def test_table_import_567_macos_rows_single_batch_zero_collisions_and_idempotent(api):
    api.put(
        "/api/v1/settings",
        json={
            "profile_limit": 1000,
            "profile_defaults": {"local_fonts": "restricted"},
        },
    ).raise_for_status()

    lines = ["acc_id,name,os"]
    for i in range(1, 568):
        lines.append(f"ads_{i:04d},MacEnv-{i:04d},macOS")
    csv_567 = "\n".join(lines) + "\n"

    # Single-batch commit of all 567 environments (previously blocked at MAX_ROWS=500)
    res = api.post(
        "/api/v1/import/table/commit",
        files={"file": ("migrate-567.csv", csv_567.encode("utf-8"), "text/csv")},
    ).raise_for_status().json()["data"]
    assert res["created"] == 567
    assert res["failed_count"] == 0
    assert res["skipped_duplicates"] == 0
    assert res["hardware_collision_pairs"] == 0
    assert res["hardware_pool_exhausted"] is False
    assert res["hardware_pool_size"] >= 1500

    sigs = [p["hardware_signature"] for p in res["created_profiles"]]
    assert len(set(sigs)) == 567

    with db.session() as conn:
        restricted_cnt = conn.execute("SELECT COUNT(*) FROM profiles WHERE local_fonts='restricted'").fetchone()[0]
        total_cnt = conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
    assert total_cnt == 567
    assert restricted_cnt == 567

    # Re-running the identical 567-row file must create 0 duplicates
    retry = api.post(
        "/api/v1/import/table/commit",
        files={"file": ("migrate-567.csv", csv_567.encode("utf-8"), "text/csv")},
    ).raise_for_status().json()["data"]
    assert retry["created"] == 0
    assert retry["skipped_duplicates"] == 567


def test_table_import_max_rows_env_configurable(api, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_TABLE_IMPORT_MAX_ROWS", "120")
    rows_121 = "acc_id,name\n" + "\n".join(f"id_{i},Env-{i}" for i in range(121)) + "\n"
    err = api.post("/api/v1/import/table/preview", json={"pasted_text": rows_121})
    assert err.status_code == 422, err.text
    assert "120" in err.json()["error"]["message"]

    rows_120 = "acc_id,name\n" + "\n".join(f"id_{i},Env-{i}" for i in range(120)) + "\n"
    ok = api.post("/api/v1/import/table/preview", json={"pasted_text": rows_120})
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["summary"]["total_rows"] == 120
    assert ok.json()["data"]["summary"]["max_rows"] == 120


def test_legacy_db_without_external_id_migrates_cleanly_on_init_db(data_dir):
    """Regression guard: upgrading an existing v1.0.8 SQLite DB lacking profiles.external_id must succeed."""
    import sqlite3

    db.init_db()
    # Downgrade the freshly initialized DB to simulate an existing v1.0.8 database without external_id
    with sqlite3.connect(db.config.DB_PATH) as raw:
        raw.execute("DROP INDEX IF EXISTS idx_profiles_external_id")
        raw.execute("ALTER TABLE profiles DROP COLUMN external_id")
        raw.commit()
        cols_before = {r[1] for r in raw.execute("PRAGMA table_info(profiles)").fetchall()}
        assert "external_id" not in cols_before

    # Re-running init_db() must NOT crash in executescript(SCHEMA) before _migrate() adds external_id
    db.init_db()
    with sqlite3.connect(db.config.DB_PATH) as raw:
        cols_after = {r[1] for r in raw.execute("PRAGMA table_info(profiles)").fetchall()}
        idx_names = {r[1] for r in raw.execute("PRAGMA index_list(profiles)").fetchall()}
    assert "external_id" in cols_after
    assert "idx_profiles_external_id" in idx_names
