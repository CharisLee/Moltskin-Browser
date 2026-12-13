"""Exercise the real dashboard script using local DOM, clock and API doubles."""

import shutil
import subprocess
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
SCRIPT = Path(__file__).resolve().parents[1] / "web/js/sales-comments.js"

HARNESS = r"""
const assert = require("node:assert/strict");
const window = {}, state = { page: "", profiles: [] }, SOCIAL_META = {};
const esc = String, fmtTime = String, icon = String, CSS = {escape: String};
const ResizeObserver = class { observe() {} };
class Element {
  dataset = {}; children = []; value = ""; nodes = new Map();
  set innerHTML(markup) { this.markup = markup; this.nodes.clear(); }
  querySelector(key) {
    if (!this.nodes.has(key)) this.nodes.set(key, new Element());
    return this.nodes.get(key);
  }
  setAttribute(k, v) { this[k] = v; }
  removeAttribute(k) { delete this[k]; }
  getAttribute(k) { return this[k]; }
  getBoundingClientRect() { return {top: 0, bottom: 500}; }
  scrollIntoView() {}
  addEventListener(name, fn) { this[name] = fn; }
}
const document = new Element(), $ = key => document.querySelector(key);
const turn = () => new Promise(resolve => setImmediate(resolve));
const timers = new Set();
const setTimeout = fn => { timers.add(fn); return fn; };
const clearTimeout = fn => timers.delete(fn);
async function tick() {
  assert.equal(timers.size, 1, "expected a single active polling timer");
  const [next] = timers;
  timers.delete(next);
  await next();
  await turn();
}

const jobs = ["one", "two"].map(id => ({id, status: "running", sources: [], summary: {}}));
const win = {profile_id: "p", current: {id: 1, target_id: "A", stage: "reading"}};
const windows = [win], requests = [];
let fault;
async function api(path, opts) {
  const [jid, route, pid] = path.split("?")[0].split("/").slice(4);
  if (!jid) return {jobs};
  if (fault && (route || "job") === fault) throw new Error("temporary failure");
  if (!route) return jobs.find(j => j.id === jid);
  if (route === "items") return {items: [], total: 0};
  if (route === "live") return {windows: JSON.parse(JSON.stringify(windows)), events: []};
  assert.equal(route, "frames");
  assert.equal(opts.method, "POST");
  return new Promise((resolve, reject) => requests.push({jid, pid, resolve, reject}));
}
function check(image, pid = "p") {
  const tile = $("cmLiveWindows").querySelector('[data-pid="' + pid + '"]');
  assert.equal(tile.querySelector("img").src, image);
  assert.equal(tile.querySelector("img").hidden, !image);
  assert.equal(tile.querySelector(".cm-rec").hidden, !image);
}
const shot = {running: true, live: true, source_id: 1, target_id: "A", image: "fresh"};
eval(require("node:fs").readFileSync(process.argv[1], "utf8"));
state.page = "sales-comments";
(async () => {
  await window.salesComments.open();
  await turn();
  assert.equal(requests.length, 1, $("cmError").textContent);
"""


def run_dashboard(scenario):
    script = HARNESS + scenario + "\n})().catch(err => {console.error(err);process.exitCode=1;});"
    result = subprocess.run(["node", "-e", script, str(SCRIPT)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_late_frame_cannot_cross_source_target_job_or_window():
    run_dashboard(r"""
  const first = requests.shift();
  await tick();
  assert.equal(requests.length, 0, "duplicate capture while pending");
  win.current.id = 2;
  await tick();
  const second = requests.shift();
  first.resolve(shot);
  await turn();
  check(undefined);
  second.resolve({...shot, source_id: 2, image: "second"});
  await turn();
  check("second");
  win.current.target_id = "B";
  await tick();
  check(undefined);
  const oldJob = requests.shift();
  windows.push({profile_id: "q", current: {id: 3, target_id: "C"}});
  $("cmHistory").onchange({target: {value: "two"}});
  await turn();
  assert.deepEqual(requests.map(r => [r.jid, r.pid]), [["two","p"], ["two","q"]]);
  requests.pop().resolve({...shot, source_id: 3, target_id: "C", image: "q"});
  requests.pop().resolve({...shot, source_id: 2, target_id: "B", image: "p"});
  await turn();
  oldJob.resolve({...shot, source_id: 2, target_id: "B", image: "late"});
  await turn();
  check("p");
  check("q", "q");
  win.current = null;
  windows[1].current.target_id = "";
  await tick();
  assert.equal(requests.length, 0);
  check(undefined);
  check(undefined, "q");
""")


def test_invalid_or_missing_frames_remove_previous_image_and_live_badge():
    run_dashboard(r"""
  for (const invalid of [{image: null}, {running: false}, {live: false},
                         {source_id: 2}, {target_id: "X"}, null]) {
    requests.shift().resolve(shot);
    await turn();
    check("fresh");
    await tick();
    const next = requests.shift();
    if (invalid) next.resolve({...shot, ...invalid});
    else next.reject(new Error("capture timeout"));
    await turn();
    check(undefined);
    await tick();
  }
  document.hidden = true;
  document.visibilitychange();
  requests.shift().resolve(shot);
  await tick();
  check(undefined);
  assert.equal(requests.length, 0);
  window.salesComments.leave();
  assert.equal(timers.size, 0);
""")


def test_loading_stage_and_login_action_follow_the_active_source():
    run_dashboard(r"""
  const tile = $("cmLiveWindows").querySelector('[data-pid="p"]');
  win.current.stage = "waiting_comments";
  await tick();
  assert.equal(tile.querySelector(".cm-caption").textContent, "评论区 · 正在加载…");
  win.current = null;
  win.last_error = {error: "搜索结果加载超时，请稍后重试"};
  await tick();
  assert.equal(tile.querySelector(".cm-tile-act").markup, "");
  win.last_error.error = "该窗口尚未登录目标平台，请打开窗口登录后重试";
  await tick();
  assert.ok(tile.querySelector(".cm-tile-act").markup.includes("打开窗口登录"));
""")


def test_polling_recovers_from_temporary_errors_and_stops_on_completion():
    run_dashboard(r"""
  for (fault of ["job", "live", "items"]) {
    requests.shift().resolve(shot);
    await turn();
    check("fresh");
    await tick();
    if (fault !== "items") {
      assert.equal($("cmLiveState").hidden, true);
      assert.ok(!$("cmLiveWindows").markup.includes("LIVE"));
      assert.equal(requests.length, 0);
    }
    fault = null;
    await tick();
    assert.equal(requests.length, 1);
    assert.equal($("cmLiveState").hidden, false);
    assert.equal($("cmError").hidden, true);
  }
  jobs[0].status = "completed";
  await tick();
  requests.shift().resolve(shot);
  await turn();
  check(undefined);
  assert.equal(timers.size, 0);
""")
