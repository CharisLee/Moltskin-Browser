"""Installed Chromium and the production CDP reader, with all website responses intercepted."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from threading import Barrier
import time

import httpx
import pytest
from playwright.sync_api import sync_playwright

from chromium.native import default_binary, probe
from moltskin._platforms import current
from moltskin.services.core import agent_providers, cdp, config, db
from moltskin.services.core.sales_ops import comment_sources

pytestmark = pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs installed Chromium")

# Fixtures exercise author/text scoping, nested replies, and common page layouts.
PAGES = {
    "https://www.linkedin.com/posts/sample-123": """
        <div class="update-components-text">整个帖子怎么卖？</div>
        <article class="comments-comment-entity"><a href="/in/empty">No comment</a>
          <article class="comments-comment-entity" data-urn="urn:li:comment:1">
            <a href="/in/buyer">Buyer</a><div class="comments-comment-entity__main-content">怎么卖？</div>
          </article>
        </article>
        <article class="comments-comment-item" hidden><a href="/in/fake">Invisible</a>
          <div class="update-components-text">哪里买？</div></article>
        <article class="comments-comment-item" style="visibility:hidden"><a href="/in/hid">Hidden</a>
          <div class="update-components-text">多少钱？</div></article>""",
    "https://www.douyin.com/video/123": """
        <a href="/user/author">Publisher</a><button data-e2e="comment-icon">打开</button>
        <div data-e2e="comment-item"><a href="/user/buyer">Buyer</a>
          <span data-e2e="comment-content">怎么卖？</span><time datetime="2026-01-01"></time></div>""",
    "https://www.tiktok.com/@a/video/123": """
        <div class="DivCommentContentContainer"><a href="/@buyer">Buyer</a>
          <span data-e2e="comment-level-1">怎么卖？</span></div>""",
    "https://www.youtube.com/watch?v=123": """
        <ytd-comment-view-model><a href="/@buyer" id="author-text">Buyer</a>
        <span id="content-text">怎么卖？</span><a id="published-time-text" href="/watch?v=123&lc=c1">3d</a>
        </ytd-comment-view-model>""",
    "https://www.instagram.com/p/123/": """
        <article><ul>
          <li><h2><a href="/publisher/">Publisher</a></h2><span dir="auto">Not a comment</span></li>
          <li><h3><a href="/buyer/">Buyer</a></h3><span dir="auto">怎么卖？</span>
          <a href="/p/123/c/89/"><time>3h</time></a></li>
        </ul></article>""",
}


def isolated_window(driver, directory):
    return driver.chromium.launch_persistent_context(
        str(directory), executable_path=str(probe(default_binary())[0]), headless=True,
        args=["--remote-debugging-port=0", "--host-resolver-rules=MAP * ~NOTFOUND",
              *current.disposable_keychain_args()], service_workers="block",
    )


def test_comment_tabs_end_to_end(data_dir, monkeypatch):
    from fastapi.testclient import TestClient
    from moltskin.services.core.main import app, get_token

    with TestClient(app) as api, sync_playwright() as driver:
        api.headers.update({"Authorization": "Bearer " + get_token()})
        pid = api.post("/api/v1/profiles", json={"name": "测试主页"}).json()["data"]["id"]
        directory = config.profile_directory(pid)
        with isolated_window(driver, directory) as context:
            def serve(route):
                body = PAGES.get(route.request.url)
                if body is None:
                    route.abort()
                    return
                route.fulfill(content_type="text/html; charset=utf-8", body="""
                    <meta charset="utf-8"><title>测试产品</title>
                    <script>window.clicks=0;addEventListener('click',()=>clicks++);</script>""" + body)

            context.route("**/*", serve)
            with db.session() as conn:
                conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
            page = context.pages[0]
            base = "/api/v1/sales-ops/comments"
            for url in PAGES:
                page.goto(url)
                tabs = api.get(base + "/tabs", params={"profile_id": pid}).json()["data"]
                target = next(t for t in tabs if t["url"] == url)
                spec = dict(kind="tab", profile_id=pid, **target)
                rows, title = comment_sources.collect(spec, 10, lambda: False)
                assert title == "测试产品"
                assert [(r["name"], r["text"]) for r in rows] == [("Buyer", "怎么卖？")], (url, rows)
                assert "buyer" in rows[0]["profile_url"] and rows[0]["source_url"] == url
                assert page.url == url and not page.evaluate("window.clicks || window.scrollY")
            page.goto("https://www.douyin.com/video/123")
            with pytest.raises(ValueError, match="页面已跳转"):
                comment_sources.collect(spec, 10, lambda: False)

            # A new tab is owned by this task. The original stays open, without a click.
            initial = {t["target_id"] for t in cdp.list_pages(directory)}
            url = next(iter(PAGES))
            # CDP's initial navigation can precede Playwright interception. Create a real
            # target, then let Playwright navigate once the offline routes are attached.
            create = cdp.new_page
            pending = []

            def new_tab(path, destination, *, background):
                assert background and destination == url
                target = create(path, "about:blank", background=True)
                pending.append(destination)
                return target

            monkeypatch.setattr(cdp, "new_page", new_tab)
            task = api.post(base + "/jobs", json={
                "mode": "local", "per_post": 1, "sources": [{"kind": "url", "url": url, "profile_id": pid}],
            }).json()["data"]
            path = base + "/jobs/" + task["id"]
            deadline = time.monotonic() + 18
            while task["status"] == "running" and time.monotonic() < deadline:
                page.wait_for_timeout(75)
                if pending and len(context.pages) == 2:
                    context.pages[-1].goto(pending.pop())
                task = api.get(path).json()["data"]
            assert task["status"] == "completed", task["sources"]
            assert task["summary"]["created"] == 1
            item = api.get(path + "/items").json()["data"]["items"][0]
            assert item["profile_url"] == "https://www.linkedin.com/in/buyer" and item["text"] == "怎么卖？"
            assert {t["target_id"] for t in cdp.list_pages(directory)} == initial
            assert page.url == "https://www.douyin.com/video/123" and not page.evaluate("window.clicks")


def test_search_to_dynamic_comment_list(data_dir):
    """A search result provides destinations only. Expand comments once on the work itself."""
    directory = config.profile_directory("pf_disposable_comment_search")
    search = "https://www.douyin.com/search/boxes"
    post = "https://www.douyin.com/video/12345"
    pages = {
        search: """
            <a href="/user/creator?modal_id=12345">怎么卖？这是标题</a>
            <a href="https://unrelated.invalid/video/321">Other</a>
            <a href="/user/creator">作者</a>""",
        post: """
            <h2 data-e2e="video-desc">礼盒定制</h2>
            <button data-e2e="comment-icon" onclick="window.opens++; document.querySelector('section').hidden=false">展开</button>
            <section hidden><div data-e2e="comment-item">
              <a href="/user/real">买家</a><span data-emoji-text>能做 500 套吗？</span>
              <button onclick="window.replies++">回复</button>
            </div></section>
            <script>window.opens=window.replies=0</script>""",
    }

    def serve(route):
        if route.request.url in pages:
            route.fulfill(content_type="text/html; charset=utf-8", body=pages[route.request.url])
        else:
            route.abort()

    with sync_playwright() as driver, isolated_window(driver, directory) as context:
        context.route("**/*", serve)
        page = context.pages[0]
        page.goto(search)
        tid = next(t["target_id"] for t in cdp.list_pages(directory) if t["url"] == search)
        spec = {"kind": "keyword", "profile_id": directory.name, "url": search, "channel": "douyin"}
        posts, _ = comment_sources._snapshot(directory, tid, spec, 1, True, lambda: False)
        assert [entry["url"] for entry in posts] == [post]
        page.goto(post)
        rows, _ = comment_sources._snapshot(directory, tid, posts[0], 1, True, lambda: False)
        assert [(r["name"], r["text"], r["context"]) for r in rows] == [("买家", "能做 500 套吗？", "礼盒定制")]
        assert page.evaluate("[window.opens,window.replies]") == [1, 0]


def test_late_tiktok_drawer_does_not_scroll_the_video_feed(data_dir):
    """The author is visible before the button, then the comments arrive separately."""
    directory = config.profile_directory("pf_disposable_delayed_comments")
    url = "https://www.tiktok.com/@demo/video/12345678"
    body = """
        <style>body{height:4000px} main{height:200px;overflow:auto} section{height:90px;overflow:auto}</style>
        <main><div data-e2e="browse-video-desc">Test post</div><div id="mount"></div>
        <div style="height:1200px"></div></main>
        <script>
        window.opens=0;
        const mount = document.querySelector('#mount');
        setTimeout(() => {
          const button = document.createElement('button');
          button.dataset.e2e='comment-icon';
          button.textContent='Comments';
          mount.append(button);
          button.onclick = () => {
            window.opens++;
            const list = document.createElement('section');
            list.dataset.e2e='comment-list';
            list.setAttribute('aria-busy', 'true');
            mount.append(list);
            setTimeout(() => {
              list.setAttribute('aria-busy', 'false');
              list.innerHTML='<div style="height:400px"></div>';
              list.onscroll=() => {
                list.innerHTML += '<div data-e2e="comment-item"><a href="/@buyer">Buyer</a>' +
                  '<span data-e2e="comment-level-1">Samples?</span></div>';
              };
            }, 800);
          };
        }, 800);
        </script>
    """
    with sync_playwright() as driver, isolated_window(driver, directory) as context:
        context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=body)
                      if route.request.url == url else route.abort())
        page = context.pages[0]
        page.goto(url)
        tid = next(t["target_id"] for t in cdp.list_pages(directory) if t["url"] == url)
        spec = dict(kind="post", profile_id=directory.name, url=url, channel="tiktok", scope="both", pace="fast")
        rows, _ = comment_sources._snapshot(directory, tid, spec, 1, True, lambda: False)
        assert [r["item_type"] for r in rows] == ["post_author", "comment"]
        assert page.evaluate("[window.opens, window.scrollY, document.querySelector('main').scrollTop]") == [1, 0, 0]
        assert page.evaluate("document.querySelector('section').scrollTop") > 0


def test_two_live_windows_classify_and_save_separate_people(data_dir, monkeypatch):
    """Two separate CDP endpoints and parallel model requests, without live network."""
    from fastapi.testclient import TestClient
    from moltskin.services.core.main import app, get_token

    monkeypatch.setattr(agent_providers, "resolve_model_target", lambda: {
        "model": "offline", "api_key": "stub", "base_url": "https://stub.invalid/v1", "provider_name": "stub",
    })
    gate = Barrier(2)
    seen = set()

    def reply(self, request):
        assert request.url.host == "stub.invalid"
        payload = json.loads(json.loads(request.content)["messages"][-1]["content"])
        assert payload["comments"] == [{"id": 0, "comment": "怎么卖？"}]
        seen.add(payload["post"])
        gate.wait(timeout=8)
        decision = {"id": 0, "state": "accepted", "intent": "询价", "reason": "询问" + payload["post"] + "的卖价"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps([decision])}}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reply)
    base = "/api/v1/sales-ops/comments"
    sites = {
        "https://www.linkedin.com/posts/sample-123": "定制礼盒",
        "https://www.douyin.com/video/123": "礼盒样品",
    }

    def serve(route):
        site = route.request.url
        if site in sites:
            route.fulfill(content_type="text/html; charset=utf-8", body=f"<title>{sites[site]}</title>" + PAGES[site])
        else:
            route.abort()

    with TestClient(app) as api, sync_playwright() as driver, ExitStack() as windows:
        api.headers.update({"Authorization": "Bearer " + get_token()})
        sources, expected = [], {}
        for url, title in sites.items():
            pid = api.post("/api/v1/profiles", json={"name": title}).json()["data"]["id"]
            context = windows.enter_context(isolated_window(driver, config.profile_directory(pid)))
            context.route("**/*", serve)
            context.pages[0].goto(url)
            with db.session() as conn:
                conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
            tab, = api.get(base + "/tabs", params={"profile_id": pid}).json()["data"]
            sources.append({"kind": "tab", "profile_id": pid, **tab})
            expected[pid] = (url, "询问" + title + "的卖价")
        result = api.post(base + "/jobs", json={"mode": "ai", "parallel": 2, "sources": sources}).json()["data"]
        path = base + "/jobs/" + result["id"]
        deadline = time.monotonic() + 16
        while result["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            result = api.get(path).json()["data"]
        assert result["status"] == "completed", result["sources"]
        assert seen == {"定制礼盒", "礼盒样品"}
        assert result["summary"]["created"] == 2
        items = api.get(path + "/items").json()["data"]["items"]
        assert len({r["lead_id"] for r in items}) == 2
        assert {r["profile_id"]: (r["source_url"], r["reason"]) for r in items} == expected
