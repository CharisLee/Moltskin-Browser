**English** · [简体中文](../docs/i18n/chromium-README.zh-CN.md)

# Moltskin Chromium Developer Guide

> **Don't want to compile Chromium from source?** If you just want the prebuilt patched Moltskin Chromium `159.0.8154.59` kernel (macOS `arm64` / Windows `x64`, SHA-256 verified), run `pip install moltskin && moltskin install` or download a desktop installer from [GitHub Releases](https://github.com/yushui2022/Moltskin-Browser/releases). Read on for per-profile privacy flags, local panel workflows, upstream verification, and building from source.

Both the local desktop control panel and the CLI can launch patched Moltskin Chromium builds. Every profile receives an isolated user-data directory and can independently configure Canvas 2D readback, WebGL debug renderer info, Canvas/WebGL pixel noise, AudioContext fingerprint noise, local font access, camera/microphone capture, and geolocation permissions. See [Fingerprint Coverage](fingerprint-coverage.md) for the full surface-by-surface matrix and platform caveats.

## Opening the Desktop Control Panel

After building Chromium with the patches below (or installing a prebuilt kernel) and installing the Python dependencies, run `python chromium/open_panel.py` from the repository root. The launcher starts or reuses the local control service and opens the **Profiles** list in a dedicated desktop window. On macOS, you can also run `python chromium/install_panel_macos.py` once so you can launch `Moltskin.app` directly from `~/Applications`.

In the panel, click **Create Profile**, enter a name, select **Moltskin Chromium** under **Browser & OS**, and click **Open** in the list. The panel shows launch status and surfaces errors if anything fails. Headed profiles open a full browser window with address bar and tabs. By default, the first tab displays the profile's own workspace page showing its name, group, notes, launch timestamp, active kernel version, and web-visible User-Agent.

Each profile queries its exit IP and region directly from IPinfo; if that fails, it falls back to ipify and attempts a local GeoIP lookup. The workspace shows both IP-estimated local time and the browser timezone, noting any fields unavailable from the upstream lookup. [IPinfo API](https://ipinfo.io/developers/ipinfo-api) · [ipify API](https://www.ipify.org/)

Under **Startup & Browsing**, you can choose a blank start page or the management home page. When auto-opening the workspace tab is disabled globally, default profiles open to a blank tab. Clicking the Moltskin chameleon button between the address bar and profile avatar opens or switches back to the current profile's workspace tab (falling back to the panel home when no session workspace exists). Navigating to `chrome://moltskin/` also opens the control panel. To change profile permissions, close the profile first, save your edits, and relaunch.

**Browser & OS** displays the host OS and CPU architecture. By default, profiles follow the machine's default Chromium build, or you can pin each profile to a specific installed kernel version. Set `MOLTSKIN_CHROMIUM_BINARY` before starting the panel to point to a custom macOS `Chromium.app` or Linux `chrome` binary, or set `MOLTSKIN_CHROMIUM_BUILDS_DIR` to a parent directory containing multiple builds in subdirectories. Version labels come from the binary's actual `--version` output. Create a fresh profile when testing an older major Chromium version, as Chromium protects newer user-data directories against downgrade.

**Preferred Website Language** sets `navigator.language`, HTTP `Accept-Language`, the renderer ICU default locale, and the SpeechSynthesis voice list together. `Intl.DateTimeFormat`, `Intl.NumberFormat`, and date/number formatting follow that locale instead of the host OS. When a cross-OS Windows preset is selected on another host OS, SpeechSynthesis voices switch to Windows-style local voices for that locale (for example, Microsoft David, Zira, and Mark for `en-US`); macOS, Linux, and unset presets retain host voices to avoid clashing with system emoji, fonts, and audio characteristics. Actual speech playback still uses the host TTS backend, and unknown `voiceURI` values may fall back to the default voice.

Under **Browser & OS**, you can override `User-Agent` per profile (leave blank to use the selected kernel/platform default). To verify results after relaunching, visit the local `/runtime.html` page inside that profile to inspect the HTTP headers received by the local server alongside `navigator.userAgent`, platform version, CPU architecture, and bitness.

**Local Compatibility Preview** lets you test Windows, macOS, or Linux presets (plus optional platform version and ARM64/x86-64 architecture) on an ephemeral offline test page to inspect Chromium's User-Agent Client Hints (`x86` + `64` represents `x86-64`). Preview runs do not alter the regular working profile; to expose a platform preset to regular websites, use the **Platform & Client Hints** profile settings below.

Each profile can also be muted individually, apply a soft cap on renderer processes, or limit V8 old-space heap size (distinct from `navigator.deviceMemory` and host RAM). **Inspect Live Browser Readings** displays the active language, timezone, hardware concurrency, device memory tier, and viewport dimensions.

Chromium profiles persist cookies and login sessions locally, and support panel cookie import/export, cross-profile state sync, and encrypted portable backup/restore.

### Hardware Reporting Privacy

Each Chromium profile can keep standard hardware reporting or cap web-visible logical processors to at most `4` and device memory tier to at most `4 GiB` (`min(default, cap)`). Memory tier is always a coarse quantized estimate. This setting only changes values exposed to websites; the OS continues scheduling full host CPU and RAM.

The cap applies to `navigator.hardwareConcurrency` and `navigator.deviceMemory` across pages, iframes, and Workers, as well as HTTP `Sec-CH-Device-Memory` and `Device-Memory` headers. Both JavaScript values are shown on `/runtime.html`. Existing profiles default to standard mode; capped mode requires a kernel advertising `moltskin-limit-hardware-reporting`. [Hardware Reporting Regression](../tests/test_chromium_hardware_reporting.py)

### Graphics Privacy

Under **Fingerprint Settings**, each profile independently configures:

- **Canvas pixel readback**: Setting **Restricted** causes 2D pixel readback and canvas image export calls from regular web pages to fail with a permission error. Drawing still works, though web editors or export tools that depend on pixel readback may be affected.
- **WebGL GPU debug info**: Restricting this removes `WEBGL_debug_renderer_info` in both WebGL 1 and WebGL 2 so unmasked vendor and renderer strings are not exposed. Standard 3D rendering and pixel reads continue working. [Extension Spec](https://registry.khronos.org/webgl/extensions/WEBGL_debug_renderer_info/)

Close the profile to change these settings, relaunch it, and open `/runtime.html` to view the **Graphics Privacy** live check (reads back a green pixel and queries the WebGL debug extension). Both options require kernel capability advertisement.

### Windows Font Filter

When a cross-OS Windows preset is active on a non-Windows host, the launcher passes `--moltskin-font-filter=windows` (native Windows profiles on Windows hosts keep host Windows fonts without applying the cross-OS allowlist). During CSS `font-family` resolution, the kernel retains cross-platform desktop families (Arial, Georgia, Tahoma, Times New Roman, Trebuchet MS, Verdana, etc.) and strips macOS-only families such as PingFang, Helvetica, Futura, Apple SD Gothic Neo, and Geneva so they fall back to generics.

This eliminates macOS-specific font family leaks on detectors like CreepJS without altering the glyph metrics of shared fonts like Arial; system glyph fallback, web fonts, and ClientRects still render on the host. `document.fonts.check()` and `FontFace(local(...)).load()` follow the same allowlist so macOS-only fonts report unavailable. [Font Filter Regression](../tests/test_chromium_font_filter.py)

### Screen & Device Pixel Ratio

Each Chromium profile can pick a **Screen Resolution & DPR** preset such as `1920 × 1080 · 1.25x`. The launcher derives platform-appropriate available workspace dimensions (taskbar inset on Windows/Linux such as `1920x1040`; menu bar + Dock inset on macOS such as `1920x1000`) and passes `--moltskin-screen-metrics=1920x1080x24@1.25|1920x1040`. The kernel updates `screen.width/height/availWidth/availHeight/colorDepth`, `devicePixelRatio`, and `device-width`, `device-height`, and `resolution` media queries in lockstep. Outer window frame size remains independently controlled by **Startup Window Size**, so the window can be smaller than the virtual screen. [Screen Regression](../tests/test_chromium_screen.py)

### Platform & Client Hints

Under **Platform & Architecture**, profiles can select Windows, macOS, or Linux along with `x86-64` or `ARM64`. Passing `--moltskin-platform=windows:10.0.0:x86_64` aligns:

- `navigator.platform`
- OS tokens in the default `navigator.userAgent`
- `navigator.userAgentData.platform`
- `getHighEntropyValues()` fields `architecture`, `bitness`, and `platformVersion`
- HTTP `Sec-CH-UA-Platform`, `Sec-CH-UA-Platform-Version`, `Sec-CH-UA-Arch`, and `Sec-CH-UA-Bitness`

When an explicit `--user-agent` is supplied alongside `--moltskin-platform`, the explicit UA takes precedence while patch `0008-navigator-screen-platform-and-mobile.patch` (which folds in former `0033-social-uach-and-headless-stealth.patch`) removes Chromium's upstream `kUACHOverrideBlank` early-blanking path so high-entropy Client Hints (`Sec-CH-UA-Platform-Version`, `Sec-CH-UA-Arch`, `Sec-CH-UA-Bitness`, `Sec-CH-UA-Full-Version-List`) remain complete and consistent, and strips the `HeadlessChrome` token when `--moltskin-hide-webdriver` is enabled. Platform presets do not replace the host rendering engine, native font binaries, GPU driver, or audio stack. [Platform & Social Suite Regression](../tests/test_social_media_suite.py)

### WebGL GPU Model

Profiles can choose Apple, Intel, NVIDIA, or AMD GPU presets. The launcher passes `--moltskin-webgl-vendor` and `--moltskin-webgl-renderer`, which override only `UNMASKED_VENDOR_WEBGL` and `UNMASKED_RENDERER_WEBGL` from `WEBGL_debug_renderer_info` while keeping masked `VENDOR` / `RENDERER` as `WebKit` / `WebKit WebGL`.

Cross-OS presets also select a per-GPU/OS WebGL hardware profile via `--moltskin-webgl-profile` (`windows-intel`, `windows-nvidia`, `windows-amd`, `macos-apple`, `linux-mesa`), stabilizing hardware limits (`MAX_TEXTURE_SIZE`, `MAX_VIEWPORT_DIMS`, `MAX_SAMPLES`, UBO counts/sizes, `ALIASED_POINT_SIZE_RANGE`) and family-specific compressed texture extension allowlists (e.g., filtering ASTC/ETC/PVRTC/PLS on Windows D3D11 while preserving them on Apple Metal). GPU presets only alter web-visible metadata and do not change the underlying hardware, driver, or rendering speed. If **WebGL GPU debug info** is restricted, the extension is disabled and the preset is not exposed. [WebGL Info Regression](../tests/test_chromium_webgl_info.py)

### Canvas & WebGL Pixel Noise

Enabling **Canvas & WebGL Pixel Noise** derives a deterministic seed from the profile ID and passes `--moltskin-canvas-noise=<seed>`. The kernel covers:

- Canvas 2D `getImageData()`, `toDataURL()`, and `toBlob()`
- WebGL `readPixels()` and WebGL canvas exports

Sparse single-channel `±1` perturbations apply only to text, paths, gradients, shadows, filters, and anti-aliased edges, leaving the Alpha channel untouched. Solid `fillRect` fills, known-pixel grids, single-pixel probes, and `putImageData` regions remain byte-exact; uniform `gl.clear()` backgrounds are untouched until `drawArrays` / `drawElements` executes. This avoids known-pixel lie detection (such as CreepJS) while decorrelating real canvas fingerprints.

Noise is keyed by absolute canvas coordinates so sub-rect reads, full reads, `toDataURL`, `toBlob`, and `OffscreenCanvas` exports match pixel-for-pixel once decoded. macOS BGRA readback and RGBA `getImageData` map to the same logical channel order and normalize to unpremultiplied pixels before export; semi-transparent pixels stay untouched to avoid premultiplication `±1` rounding drift while opaque anti-aliased edges still perturb. WebGL `readPixels` flips its bottom-up origin to top-down canvas coordinates so vertically flipped `readPixels` matches `toDataURL` exactly. Noise is applied strictly on readback without mutating the backing bitmap, so subsequent `drawImage()` calls never accumulate drift; copying from a noised canvas re-evaluates the destination, whereas drawing from a decoded image or `toDataURL` avoids double-noising. `toBlob()` disables progressive encoding when noise is active for consistent application. Restricting Canvas readback takes precedence and rejects reads outright. [Canvas Noise Regression](../tests/test_chromium_canvas_noise.py)

### AudioContext Fingerprint Noise

Enabling **AudioContext Fingerprint Noise** derives a separate per-profile seed and passes `--moltskin-audio-noise=<seed>`. Deterministic micro-perturbations apply to:

- `OfflineAudioContext.startRendering()` output buffers
- `decodeAudioData()` returned `AudioBuffer`s
- `AnalyserNode.getFloatFrequencyData()` / `getByteFrequencyData()`
- `AnalyserNode.getFloatTimeDomainData()` / `getByteTimeDomainData()`

Rendered and decoded dynamic samples receive signal-proportional continuous perturbation capped around `±1e-5`; pure silence, leading/trailing silence, and `ConstantSourceNode` DC signals remain exact. `AnalyserNode` computes one shared perturbed float array and quantizes byte readings directly from it so float and byte APIs stay strictly consistent (silence reports `-Infinity`, `0`, and `0`/`128` respectively). The offset is inaudible, deterministic across restarts of the same profile, and uses a distinct seed from Canvas noise and other profiles. Sample rate, output latency, and channel count still reflect the real audio device. [Audio Noise Regression](../tests/test_chromium_audio_noise.py)

### Chrome Brand & Media Capabilities

Release builds pass `--moltskin-brand=chrome` so `navigator.userAgentData.brands`, `Sec-CH-UA`, `fullVersionList`, and product tokens report `Google Chrome` consistently (using the reduced `159.0.0.0` UA token while high-entropy hints report the full patch version). Custom Chrome UAs extract versions from the UA string; Safari and Firefox UAs do not spoof Chrome brand tokens.

`proprietary_codecs=true` and `ffmpeg_branding="Chrome"` in [`chromium/args.gn`](args.gn) enable H.264/AAC playback for release packages; source builders who do not need proprietary codecs can disable them for licensing compliance.

### WebGPU & WebGL2 Profiles

Selecting a WebGL GPU preset automatically populates WebGPU `adapter.info.vendor`, `architecture`, and `device` so both graphics APIs stay aligned. WebGL2 3D textures, texture arrays, multisampling (`MAX_SAMPLES`), UBOs, color attachments, line/point size ranges, and shader precision tables follow the selected GPU/OS hardware profile (`windows-intel`, `windows-nvidia`, `windows-amd`, `macos-apple`, or `linux-mesa`), and `WEBGL_debug_shaders` emits D3D11 HLSL only for Windows families. [WebGPU & WebGL2 Regression](../tests/test_chromium_brand.py)

### Automation Flags & WebRTC

Moltskin Chromium always launches with `--moltskin-hide-webdriver`, keeping `navigator.webdriver === false` even when driven by Playwright, CDP, or external automation clients. This is implemented in `0010-cdp-and-automation-stealth.patch` (611 lines, 7 files) paired with `patches/v8/0001-v8-inspector-suppress-console-preview.patch`, which disables `AutomationControlled` / the automation infobar, provides side-effect-free `Error` descriptions, and suppresses eager `generatePreview` in `V8RuntimeAgentImpl::messageAdded` (`suppressConsolePreview()`) to eliminate `Error.prepareStackTrace`, `stack` getter, `console.table` timing, and `ObjectMirror::buildObjectPreview` leaks even for unmodified Playwright `connect_over_cdp` sessions while leaving normal page `err.stack` reads and Playwright bindings intact. Moltskin's own Python control layer (`moltskin/services/core/cdp.py`) additionally avoids calling `Runtime.enable` altogether via `Page.createIsolatedWorld` and dispatches human-paced CDP input. See [`tests/test_chromium_webdriver.py`](../tests/test_chromium_webdriver.py).

When a profile has a bound proxy, the launcher adds `--force-webrtc-ip-handling-policy=disable_non_proxied_udp` to block direct local UDP/STUN leaks. Profiles without a proxy keep Chromium's default WebRTC policy; STUN, media relay, and UDP candidate replacement should still be verified per target site.

### Per-Profile Proxies

Save proxies under **Proxies** and bind one when creating or editing a Chromium profile (leave unset to use system networking). HTTP, HTTPS, and SOCKS5 proxies with or without username/password authentication are supported. Close a running profile before changing its proxy binding. Cloning, exporting, and importing profiles preserves proxy configuration.

Authenticated proxy credentials are never written to Chromium's command line. Each profile spawns a dedicated loopback-only (`127.0.0.1`) proxy bridge handled by the parent process that performs upstream HTTP Basic or SOCKS5 authentication; Chromium only connects to the local port, keeping credentials out of process listings, crash dumps, and command-line arguments. Upstream disconnects or auth failures return a proxy error instead of silently falling back to direct connections. After testing a proxy, click **Align to Proxy** to apply the exit country's timezone and preferred language; launching also auto-fills blank timezone/locale fields from proxy metadata. Loopback addresses bypass the proxy per Chromium's built-in rules so the local workspace remains reachable. [Chromium Proxy Docs](https://chromium.googlesource.com/chromium/src/+/HEAD/net/docs/proxy.md)

### Native Profile Badges

To prevent operating in the wrong account when many profile windows are open simultaneously, Moltskin `159.0.8154.59` provides native browser-chrome identification (`moltskin-profile-badge` capability):

- `--moltskin-profile-label=<label>`: renders a native `MoltskinProfileChipButton` pill between the reload button and the omnibox (clicking jumps to the profile workspace);
- `--moltskin-dock-badge=<short-label>`: overlays a high-contrast Retina pill on the macOS Dock icon (512×512) and Windows Taskbar (`ITaskbarList3::SetOverlayIcon`);
- `--moltskin-badge-color=<#RRGGBB|plain|none>`: customizes the pill hex color, switches to text-only (`plain`), or disables badges (`none`).

All badges render strictly in native browser UI (Chromium Views / Cocoa / Win32) with zero DOM nodes, extensions, or content scripts injected into web pages.

## Quick Ephemeral Preview

Run `python3 chromium/launch_preview.py` from the repository root to open a fresh temporary profile that cleans up on exit. On macOS, ephemeral previews use Chromium's mock keychain for cookie encryption rather than prompting for `Chromium Safe Storage` in the login keychain. Use named profiles below when you want persistent sessions. [Chromium macOS Build Notes](https://chromium.googlesource.com/chromium/src/+/main/docs/mac_build_instructions.md#avoiding-system-permissions-dialogs-after-each-build)

## Running Two Isolated Profiles

Open two terminals in the Moltskin repository root and run:

```sh
python3 chromium/launch_preview.py a --local-fonts standard
python3 chromium/launch_preview.py b --local-fonts restricted --media-capture blocked --geolocation blocked
```

When a page calls `window.queryLocalFonts()`, `standard` follows Chromium's normal permission prompt, whereas `restricted` returns an empty list directly in the browser process even if permission was previously granted. This only affects the Local Font Access API; CSS fonts continue rendering normally.

In profile `b`, camera and microphone requests are rejected even if previously granted (use `--media-capture standard` to restore prompts), and `--geolocation blocked` denies both one-shot and watch geolocation requests. Media capture restriction applies to cameras and microphones, not screen sharing.

After closing profile `b`, running `python3 chromium/launch_preview.py b` restores its previous flags. Graphics policies can be overridden individually, e.g., `python3 chromium/launch_preview.py b --canvas-readback blocked --webgl-debug-info standard`. Preview profile settings and user data are stored under `data/chromium-preview/<name>/` (override the root with `MOLTSKIN_DATA_DIR`).

Named macOS profiles use the login keychain to protect cookies. If macOS prompts to allow your self-built binary to access `Chromium Safe Storage`, confirm it is your own build, enter your login keychain password, and select **Always Allow** (rebuilt binaries may prompt again). [Apple Keychain Guide](https://support.apple.com/guide/mac-help/kychn002/mac)

The preview launcher prefers `out/MoltskinHardwarePrivacy` and falls back to earlier output directories, or accepts `--binary <path>`. Before launching, it verifies that the binary advertises all requested Moltskin capabilities.

## Verifying the Pinned Upstream Version

Run from the Moltskin repository root to query official upstream Git tags and print the pinned commit SHA:

```sh
python3 chromium/verify_upstream.py
```

## Initial Checkout & Source Builds

Primary source-build targets are Ubuntu `x86-64` (at least 100 GB free disk space) and Apple Silicon macOS (Xcode, macOS SDK, APFS volume with ample free space). Install Git, Python 3, and `depot_tools` following the official Chromium guides so `gclient`, `gn`, and `autoninja` are on `PATH`. [Linux Build Guide](https://chromium.googlesource.com/chromium/src/+/main/docs/linux/build_instructions.md) · [macOS Build Guide](https://chromium.googlesource.com/chromium/src/+/main/docs/mac_build_instructions.md)

### Linux x86-64 Production Kernel

Run from the Moltskin repository root as a regular user (`sudo` is only requested once for system build dependencies). The script checks out the pinned commit from `upstream.json`, syncs dependencies, applies all patches in order, builds the release target, and verifies the resulting binary's version and full Moltskin capability list:

```sh
checkout="$HOME/chromium-baseline"
python3 chromium/build_linux.py "$checkout" --install-deps --jobs 4
```

The output binary is `$checkout/src/out/MoltskinLocation/chrome`. Re-run the same command to resume interrupted downloads, or pass `--prepared` once sync and hooks have finished (`python3 chromium/build_linux.py "$checkout" --prepared --jobs 4`). Existing cleanly applied patches are reused automatically; local conflicts fail loudly.

### Opening Linux Windows from Another Machine

Install the Linux binary to a fixed path on Ubuntu and launch a remote desktop session over SSH with noVNC access. See [Linux Remote Desktop Guide](remote/README.md) for deployment, reconnect, and shutdown commands.

### Linux Headed Two-Window Acceptance

On Ubuntu, install `xvfb`, `xauth`, `xdotool`, and `python3-venv`, install `requirements-dev.txt` in the project virtualenv, configure the AppArmor profile for the installed binary, and run as a regular user:

```sh
python chromium/check_linux.py /opt/moltskin-preview/chrome
```

This checks the `x86-64` ELF binary, version, and capabilities, then launches two headed profiles concurrently inside a private X11 display via the panel API. It dispatches independent mouse and keyboard input to both windows, writes distinct cookies, `localStorage`, IndexedDB, and Cache Storage markers on the same local origin, restarts both profiles, clears one profile, and verifies complete isolation. Point the server at the verified binary by setting `MOLTSKIN_CHROMIUM_BINARY` to that `chrome` path while keeping its sibling resources and shared libraries intact.

### Manual Upstream Baseline Build

From the Moltskin repository root in a single shell session (use a fresh checkout path with no spaces):

```sh
module="$(pwd)/chromium"
checkout="$HOME/chromium-baseline"
pin="$(python3 "$module/verify_upstream.py")" &&
  mkdir "$checkout" &&
  cd "$checkout" &&
  gclient config --name=src https://chromium.googlesource.com/chromium/src.git &&
  gclient sync --no-history --nohooks --revision "src@$pin"
```

After checkout completes, build the unpatched baseline (Ubuntu may prompt for `sudo` to install build dependencies):

```sh
(
  set -eu
  cd "$checkout/src"
  test "$(git rev-parse HEAD)" = "$pin"
  if [ "$(uname -s)" = Linux ]; then
    ./build/install-build-deps.sh
  fi
  gclient runhooks
  mkdir -p out/Moltskin
  cp "$module/args.gn" out/Moltskin/args.gn
  gn gen out/Moltskin
  autoninja -C out/Moltskin -j 4 chrome
)
```

If sync is interrupted, re-run the `gclient sync` step inside `$checkout`; if compilation is interrupted, re-run the build block directly.

## Acceptance Baseline

Under `$checkout/src`, the Linux binary is `out/Moltskin/chrome` and the macOS binary is `out/Moltskin/Chromium.app/Contents/MacOS/Chromium`. Verify `--version` matches the pinned upstream version, open a local HTTPS test page in a fresh user-data directory, quit cleanly and relaunch, and record OS, architecture, build logs, and artifact checksums before wiring the binary into Moltskin.

## Building the Patched Preview Kernel

Once the clean upstream checkout is synced, apply all Moltskin patches and compile into a separate output directory so the baseline stays intact:

```sh
(
  set -eu
  cd "$checkout/src"
  test "$(git rev-parse HEAD)" = "$pin"
  for patch in "$module"/patches/*.patch; do
    git apply --check "$patch"
    git apply "$patch"
  done
  out=out/MoltskinLocation
  if [ "$(uname -s)" = Darwin ]; then out=out/MoltskinHardwarePrivacy; fi
  mkdir -p "$out"
  cp "$module/args.gn" "$out/args.gn"
  gn gen "$out"
  autoninja -C "$out" -j 4 chrome
)
```

## Verifying Two Isolated Profiles

On a machine with a desktop session and installed system fonts, run from the Moltskin repository root (requires Playwright in the active Python environment):

```sh
browser="$checkout/src/out/MoltskinLocation/chrome"
if [ "$(uname -s)" = Darwin ]; then
  browser="$checkout/src/out/MoltskinHardwarePrivacy/Chromium.app/Contents/MacOS/Chromium"
fi
"$browser" --version --moltskin-capabilities
python3 chromium/check_local_fonts.py "$browser"
MOLTSKIN_CHROMIUM_BINARY="$browser" MOLTSKIN_TEST_NATIVE_BROWSERS=1 python3 -m pytest -q \
  tests/test_chromium_font_rendering.py tests/test_chromium_storage_isolation.py \
  tests/test_chromium_media_capture.py tests/test_chromium_geolocation.py \
  tests/test_chromium_graphics_audio.py tests/test_chromium_graphics_privacy.py \
  tests/test_chromium_worker_canvas_policy.py tests/test_chromium_hardware_reporting.py tests/test_chromium_platform.py
```

The font harness launches a local test server and two separate browser profiles granted local-font permission on the same origin: the standard profile must read at least one font while the restricted profile reads zero. After swapping policies and restarting with the same user-data directories, font counts flip while per-profile storage markers remain untouched.

**Historical baseline records:**

- **Local fonts (2026-11-24, Apple Silicon, Chromium `158.0.8127.88`)**: Unpatched Chromium returned 550 font entries in both profiles. With patches applied, profile A (`standard`) returned 550 and profile B (`restricted`) returned 0; after swapping policies and restarting, A returned 0 and B returned 550 while both storage markers remained intact. Exact standard-mode counts depend on installed host fonts.
- **Media capture (2026-11-25, Apple Silicon)**: Both profiles were granted camera/microphone permissions using Chromium fake devices. Standard mode reported `granted` and succeeded for audio, video, and combined capture; blocked mode reported `denied` and threw `NotAllowedError` across all three requests. Swapping policies and restarting preserved per-profile storage while applying the new permissions. Prior to capture, `enumerateDevices()` exposed approved labels, device IDs, and group IDs in standard mode, whereas blocked mode returned a single anonymous entry per kind with empty fields.
- **Geolocation**: Both profiles granted permission on the same local origin using mock coordinates. Standard mode returned test coordinates for both one-shot and watch queries; blocked mode reported `denied` and returned `PERMISSION_DENIED` on both APIs, reversing cleanly after swapping policies and restarting.
- **Web fonts**: Across policy swaps on macOS, fallback line widths, positions, and heights from missing fonts to monospace stayed identical, while serif control paragraphs showed measurable layout differences. An icon font loaded from local HTTP rendered the expected test glyph.
- **Same-site storage**: Two temporary profiles started and stopped three times via the panel API, writing distinct `A`/`B` markers across `localStorage`, IndexedDB, and Cache Storage on the same origin. Restarting preserved both; clearing profile A while profile B remained open erased all three stores in A while B retained all three `B` markers. The Ubuntu `x86-64` build passed this same two-profile isolation check.
