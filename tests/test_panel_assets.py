"""Check the assembled control panel, static routes and desktop staging tree."""

from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from moltskin.services.core.main import app
from moltskin.services.routers.static_web import I18N_LANGS, JS_FILES, STYLE_FILES
from scripts.verify_panel_assets import WEB, check_assets


class _Panel(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = Counter()
        self.assets = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids[attrs["id"]] += 1
        if tag == "script" and attrs.get("src"):
            self.assets.append(attrs["src"])
        elif tag == "link" and attrs.get("href"):
            self.assets.append(attrs["href"])


def test_panel_serves_all_declared_assets(data_dir):
    with TestClient(app) as client:
        html = client.get("/").text
        assert "@include" not in html
        panel = _Panel()
        panel.feed(html)
        panel.close()
        assert not {key: count for key, count in panel.ids.items() if count > 1}
        paths = [urlsplit(url).path for url in panel.assets]
        assert len(paths) == len(set(paths))
        for folder, ext, allowed in (("js", ".js", JS_FILES), ("styles", ".css", STYLE_FILES)):
            files = {p.stem for p in (WEB / folder).glob("*" + ext)}
            assert {Path(p).stem for p in paths if p.startswith(f"/{folder}/")} == allowed == files
        assert paths.index("/js/core.js") < paths.index("/js/workspaces.js")
        assert "/styles/layout.css" in paths and "/i18n.js" in paths
        assert I18N_LANGS == {p.stem for p in (WEB / "i18n").glob("*.json")}
        types = {".js": "javascript", ".css": "text/css", ".json": "application/json"}
        for url in panel.assets + [f"/i18n/{lang}.json" for lang in I18N_LANGS]:
            response = client.get(url)
            assert response.status_code == 200, url
            path = urlsplit(url).path
            expected = types.get(Path(path).suffix)
            if expected:
                assert expected in response.headers["content-type"], url
                assert response.content == (WEB / path.lstrip("/")).read_bytes(), url


def test_staged_panel_detects_missing_and_stale_files(tmp_path):
    staged = shutil.copytree(WEB, tmp_path / "web")
    assert not check_assets(staged)
    (staged / "js" / "workspaces.js").unlink()
    (staged / "styles" / "layout.css").write_text("/* stale */", encoding="utf-8")
    assert check_assets(staged) == [
        f"Missing web asset {Path('js/workspaces.js')}",
        f"Outdated web asset {Path('styles/layout.css')}",
    ]
