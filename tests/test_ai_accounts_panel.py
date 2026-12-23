"""Exercise the AI account workspace in the real panel, without starting any provider sessions."""

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from chromium.native import default_binary
from moltskin._platforms import current
from moltskin.plugins.ai_accounts import store
from moltskin.services.core import db, extensions_loader
from moltskin.services.core.main import app


@pytest.fixture
def account_panel(data_dir, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    binary = current.resolve_chromium_binary(default_binary())
    if not binary.is_file():
        pytest.skip("No local Chromium executable")
    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setattr(extensions_loader, "_bundled_extension_dirs", lambda: [Path(store.__file__).parent])
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kw: ())
    try:
        with TestClient(app) as client, playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(binary))
            page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 800})

            def serve_panel(route):
                request = route.request
                url = urlsplit(request.url)
                if url.netloc != "panel.test":
                    return route.abort()
                target = url.path + ("?" + url.query if url.query else "")
                headers = {k: v for k, v in request.headers.items() if k not in ("host", "origin", "referer")}
                response = client.request(request.method, target, headers=headers, content=request.post_data_buffer)
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

            page.route("**/*", serve_panel)
            try:
                yield page
            finally:
                browser.close()
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_all_records(force_reload=True)


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs installed Chromium")
def test_account_panel_switch_quota_sort_and_drawer(account_panel):
    from playwright.sync_api import expect

    page = account_panel
    ids = {}
    for alias, remaining in [("work", 92), ("empty", 0), ("unknown", None), ("primary", 36)]:
        account = store.create_account({"provider_id": "chatgpt", "alias": alias})
        ids[alias] = account["id"]
        with db.session() as conn:
            conn.execute(
                "UPDATE ext_ai_accounts SET auth_state = 'authenticated', quota_remaining_percent = ?, "
                "quota_used_percent = 100 - ?, reset_text = '16:30' WHERE id = ?",
                (remaining, remaining, account["id"]),
            )

    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://panel.test/#/extensions")
    page.locator('[data-ext-tab="plugins"]').click()
    page.locator('[data-app-plugin-open="ai_accounts"]').click()
    rows = page.locator("#aiaAccountGroups [data-aia-account]")
    gauge = page.locator("#aiaRemainingPct")
    drawer = page.locator("#aiaDetailCol")
    expect(rows).to_have_count(len(ids))
    expect(drawer).to_be_hidden()
    expect(rows.first).to_have_attribute("data-aia-account", ids["primary"])
    expect(gauge).to_have_text("36%")
    expect(page.locator("#aiaReset")).to_contain_text("16:30")
    expect(page.locator("#aiaUsed")).to_have_text("64%")
    expect(page.locator("#aiaRing")).to_have_attribute("stroke-dasharray", "36 100")

    for name, text in [("unknown", "—"), ("empty", "0%")]:
        page.locator(f'#aiaAccountGroups [data-aia-account="{ids[name]}"]').click()
        expect(gauge).to_have_text(text)
    # The best candidate is outside the search results. Switching reveals it.
    search = page.locator("#aiaSearchInput")
    search.fill("empty")
    expect(rows).to_have_count(1)
    page.locator("#aiaSmartSwitchBtn").click()
    expect(gauge).to_have_text("92%")
    expect(search).to_have_value("")
    expect(rows).to_have_count(len(ids))

    # A second click on the best account must not downgrade it to the runner-up.
    with page.expect_response("**/api/v1/ext/ai-accounts/smart-switch") as result:
        page.locator("#aiaSmartSwitchBtn").click()
    assert result.value.json()["data"]["account"]["id"] == ids["work"]

    sort = page.locator("#aiaSortQuotaBtn")
    sort.click()
    expect(sort).to_have_attribute("aria-pressed", "true")
    expect(rows.first).to_have_attribute("data-aia-account", ids["work"])
    expect(rows.last).to_have_attribute("data-aia-account", ids["unknown"])
    sort.click()
    expect(sort).to_have_attribute("aria-pressed", "false")
    expect(rows.first).to_have_attribute("data-aia-account", ids["primary"])
    expect(gauge).to_have_text("92%")

    page.locator('#page-ai-accounts [data-mode-choice="dark"]').click()
    expect(page.locator("html")).to_have_attribute("data-mode", "dark")
    # Reload the deep link to exercise startup ordering as well as toolbar navigation.
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-mode", "dark")
    page.locator('#page-ai-accounts [data-mode-choice="light"]').click()
    expect(page.locator("html")).not_to_have_attribute("data-mode", "dark")
    expect(gauge).to_have_text("92%")
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 800})
        expect(gauge).to_be_in_viewport(ratio=1)
        expect(page.locator("#aiaToggleDetailBtn")).to_be_in_viewport(ratio=1)
        assert page.locator("#aiaShell").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        page.locator("#aiaToggleDetailBtn").click()
        expect(drawer).to_be_visible()
        expect(page.locator("#aiaToggleDetailBtn")).to_have_attribute("aria-expanded", "true")
        expect(drawer).to_contain_text("work")
        page.locator("#aiaDetailCloseBtn").click()
        expect(drawer).to_be_hidden()
    search.fill("no-such-alias")
    expect(gauge).to_be_hidden()
    page.locator("[data-aia-clear]").click()
    expect(rows).to_have_count(len(ids))
    expect(gauge).to_be_visible()
    page.locator("#aiaAddBtn").click()
    expect(page.locator("#profileMask")).to_be_visible()
    page.select_option("#aiaProfProvider", "claude")
    page.fill("#fName", "writer")
    page.click("#confirmProfile")
    expect(page.locator("#aiaProfBar")).to_have_count(0)
    expect(rows).to_have_count(len(ids) + 1)
    expect(rows.first).to_contain_text("writer")
    expect(page.locator("#aiaIdentity")).to_contain_text("writer")
    expect(gauge).to_have_text("—")
    store.set_pinned(ids["empty"], True)
    page.reload()
    expect(rows.first).to_have_attribute("data-aia-account", ids["empty"])
    expect(rows.nth(1)).to_contain_text("writer")
    page.select_option("#aiaProviderFilter", "claude")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("writer")
    assert not errors


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs installed Chromium")
def test_shared_window_opens_selected_provider_tab(account_panel):
    from playwright.sync_api import expect

    page = account_panel
    muse = store.create_account({"provider_id": "muse", "alias": "video"})
    pid = muse["profile_id"]
    store.create_account({"provider_id": "claude", "profile_id": pid, "alias": "writer"})
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))

    # All browser control endpoints are simulated. No provider traffic or native OS focus.
    root = f"**/api/v1/profiles/{pid}"
    pages = [
        {"target_id": "other", "url": "https://muse.ai.example.org/"},
        {"target_id": "project", "url": "https://muse.ai/project/42"},
    ]
    calls = []

    def browser_api(route):
        req = route.request
        path = urlsplit(req.url).path.split(pid + "/")[1]
        body = req.post_data_json if req.method == "POST" else {}
        calls.append((path, body))
        result = {}
        if path == "pages" and req.method == "GET":
            result = {"pages": pages}
        elif path == "pages":
            result = {"target_id": "writer", "url": body["url"]}
            pages.append(result)
        route.fulfill(json={"data": result})

    def warm(route):
        route.fulfill(json={"data": {"already_running": True}})

    page.goto("http://panel.test/#/extensions")
    page.route(root + "/**", browser_api)
    page.route("**/api/v1/ext/ai-accounts/accounts/*/activate", warm)
    page.route("**/api/v1/ext/ai-accounts/accounts/*/dock", warm)
    page.route("**/api/v1/ext/ai-accounts/dock/panel", lambda route: route.fulfill(
        json={"data": {"ok": True, "bounds": route.request.post_data_json["bounds"]}},
    ))
    page.locator('[data-ext-tab="plugins"]').click()
    page.locator('[data-app-plugin-open="ai_accounts"]').click()
    page.select_option("#aiaProviderFilter", "muse")
    expect(page.locator("#aiaIdentity")).to_contain_text("video")
    with page.expect_request(root + "/live/session") as stream:
        page.locator('[data-aia-launch-mode="embed"]').click()
    assert stream.value.post_data_json.get("target_id") == "project"
    with page.expect_request(root + "/live/session") as stream:
        page.select_option("#aiaProviderFilter", "claude")
    assert stream.value.post_data_json.get("target_id") == "writer"
    page.locator('[data-aia-view="quota"]').click()
    page.select_option("#aiaProviderFilter", "muse")
    with page.expect_request(root + "/pages/activate") as popup:
        page.locator('[data-aia-launch-mode="window"]').click()
    assert popup.value.post_data_json["target_id"] == "project"
    with page.expect_request(root + "/pages/activate") as dock:
        page.locator('[data-aia-launch-mode="dock"]').click()
    assert dock.value.post_data_json["target_id"] == "project"
    with page.expect_request(root + "/pages/activate") as switched:
        page.locator('[data-aia-rail="claude"]').click()
    assert switched.value.post_data_json["target_id"] == "writer"
    assert [body["url"] for path, body in calls if path == "pages" and "url" in body] == ["https://claude.ai/new"]
    assert not any(path == "pages/navigate" for path, _ in calls)
