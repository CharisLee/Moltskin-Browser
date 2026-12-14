import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  loadCatalog,
  loadOrCreateFingerprint,
  recommendedKernelVersion,
  resolveProxy,
  VERSION,
} from "../src/index.mjs";
import { _buildChromiumArgs, _resolveProfileDir } from "../src/launcher.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PKG_ROOT = path.resolve(__dirname, "..");

test("catalog loads and matches recommended Chromium 159", () => {
  assert.match(VERSION, /^\d+\.\d+\.\d+/);
  const catalog = loadCatalog();
  assert.ok(catalog.length >= 1);
  assert.equal(recommendedKernelVersion(), "159.0.8154.59");
});

test("resolveProxy passes plain proxies directly and bridges authenticated proxies", async () => {
  assert.deepEqual(await resolveProxy(""), { proxyServer: "", bridge: null });
  assert.deepEqual(await resolveProxy("http://127.0.0.1:8080"), {
    proxyServer: "http://127.0.0.1:8080",
    bridge: null,
  });
  assert.deepEqual(await resolveProxy("socks5h://10.0.0.1:1080"), {
    proxyServer: "socks5://10.0.0.1:1080",
    bridge: null,
  });

  // Start a mock upstream HTTP proxy to verify ProxyBridge forwards Proxy-Authorization cleanly
  let receivedAuth = "";
  const upstream = http.createServer((req, res) => {
    receivedAuth = String(req.headers["proxy-authorization"] || "");
    res.writeHead(200, { "Content-Type": "text/plain" });
    res.end("BRIDGE_OK");
  });
  await new Promise((r) => upstream.listen(0, "127.0.0.1", r));
  const upPort = upstream.address().port;

  const { proxyServer, bridge } = await resolveProxy(`http://alice:s3cr3t@127.0.0.1:${upPort}`);
  try {
    assert.ok(bridge);
    assert.match(proxyServer, /^http:\/\/127\.0\.0\.1:\d+$/);
    assert.ok(!proxyServer.includes("alice") && !proxyServer.includes("s3cr3t"));

    const body = await new Promise((resolve, reject) => {
      const req = http.request(
        {
          host: "127.0.0.1",
          port: bridge.port,
          method: "GET",
          path: "http://example.test/hello",
        },
        (res) => {
          let data = "";
          res.setEncoding("utf8");
          res.on("data", (c) => (data += c));
          res.on("end", () => resolve(data));
        },
      );
      req.on("error", reject);
      req.end();
    });
    assert.equal(body, "BRIDGE_OK");
    assert.equal(receivedAuth, `Basic ${Buffer.from("alice:s3cr3t").toString("base64")}`);
  } finally {
    await bridge.close();
    await new Promise((r) => upstream.close(r));
  }
});

test("fingerprint persists stably per profile and builds full stealth Chromium args", () => {
  const tmpBase = fs.mkdtempSync(path.join(os.tmpdir(), "moltskin-js-test-"));
  const origData = process.env.MOLTSKIN_DATA_DIR;
  process.env.MOLTSKIN_DATA_DIR = tmpBase;
  try {
    const { profileDir, temporary, displayName } = _resolveProfileDir("davvid");
    assert.equal(temporary, false);
    assert.equal(displayName, "davvid");

    const fp1 = loadOrCreateFingerprint(profileDir, { osFamily: "windows", chromiumVersion: "159.0.8154.59" });
    const fp2 = loadOrCreateFingerprint(profileDir, { osFamily: "windows", chromiumVersion: "159.0.8154.59" });
    assert.deepEqual(fp1, fp2);
    assert.equal(fp1.browser_language, "");
    assert.equal(fp1.browser_timezone, "");
    const fpExplicit = loadOrCreateFingerprint(profileDir, {
      osFamily: "windows",
      chromiumVersion: "159.0.8154.59",
      language: "ja-JP",
      timezone: "Asia/Tokyo",
    });
    assert.equal(fpExplicit.browser_language, "ja-JP");
    assert.equal(fpExplicit.browser_timezone, "Asia/Tokyo");
    assert.ok(fp1.canvas_noise_seed > 0);
    assert.ok(fp1.hardware_seed > 0);

    const caps = new Set([
      "moltskin-disable-local-font-access",
      "moltskin-font-filter",
      "moltskin-font-filter-profiles",
      "moltskin-hide-webdriver",
      "moltskin-port-scan-protection",
      "moltskin-brand",
      "moltskin-platform",
      "moltskin-screen-metrics",
      "moltskin-webgl-info",
      "moltskin-webgl-params",
      "moltskin-webgl-gpu-families",
      "moltskin-webgpu",
      "moltskin-hardware-profile",
      "moltskin-canvas-noise",
      "moltskin-client-rects-noise",
      "moltskin-audio-noise",
      "moltskin-profile-badge",
      "moltskin-dock-badge",
    ]);
    const args = _buildChromiumArgs(
      { binary: "/fake/chrome", version: "159.0.8154.59", capabilities: caps },
      profileDir,
      fp1,
      { headless: false, _displayName: "davvid", restrictLocalFonts: true },
      "http://127.0.0.1:44444",
    );
    assert.ok(args.includes("--moltskin-hide-webdriver"));
    assert.ok(args.includes("--moltskin-profile-label=davvid"));
    assert.ok(args.includes("--moltskin-dock-badge=davvid"));
    assert.ok(args.includes("--proxy-server=http://127.0.0.1:44444"));
    assert.ok(args.includes("--force-webrtc-ip-handling-policy=disable_non_proxied_udp"));
    assert.ok(args.some((a) => a.startsWith("--moltskin-webgl-profile=windows-")));
    assert.ok(args.includes("--moltskin-font-filter=windows"));

    // Verify modern macOS presets enforce M4 >= 15 and M5 >= 26, and same-OS emits macos-apple + macos font filter.
    for (let s = 1; s <= 40; s++) {
      const mfp = loadOrCreateFingerprint(profileDir, { osFamily: "macos", seed: s, chromiumVersion: "159.0.8154.59" });
      const verMajor = Number(mfp.chromium_platform.split(":")[1].split(".")[0]);
      if (mfp.chromium_webgl.startsWith("Apple M4|")) assert.ok(verMajor >= 15, mfp.chromium_platform);
      if (mfp.chromium_webgl.startsWith("Apple M5|")) assert.ok(verMajor >= 26, mfp.chromium_platform);
      const mArgs = _buildChromiumArgs(
        { binary: "/fake/chrome", version: "159.0.8154.59", capabilities: caps },
        profileDir,
        mfp,
        { headless: true, restrictLocalFonts: true },
        "",
      );
      assert.ok(mArgs.includes("--moltskin-webgl-profile=macos-apple"));
      assert.ok(mArgs.includes("--moltskin-font-filter=macos"));
    }
  } finally {
    if (origData === undefined) delete process.env.MOLTSKIN_DATA_DIR;
    else process.env.MOLTSKIN_DATA_DIR = origData;
    fs.rmSync(tmpBase, { recursive: true, force: true });
  }
});

test("CLI bin runs version and kernels JSON cleanly & CJS entrypoint loads", () => {
  const binPath = path.join(PKG_ROOT, "bin", "moltskin.mjs");
  const verOut = JSON.parse(execFileSync(process.execPath, [binPath, "version", "--json"], { encoding: "utf8" }));
  assert.equal(verOut.moltskin, VERSION);

  const kernOut = JSON.parse(execFileSync(process.execPath, [binPath, "kernels", "--json"], { encoding: "utf8" }));
  assert.ok(Array.isArray(kernOut.kernels) && kernOut.kernels.length >= 1);

  const cjsOut = execFileSync(
    process.execPath,
    ["-e", `const m = require(${JSON.stringify(PKG_ROOT)}); console.log(m.VERSION, typeof m.launchBrowser);`],
    { encoding: "utf8" },
  ).trim();
  assert.equal(cjsOut, `${VERSION} function`);
});
