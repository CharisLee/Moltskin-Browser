# Moltskin API

Base URL: `http://127.0.0.1:8765/api/v1`
Auth: `Authorization: Bearer <token>`, token stored in `data/api.token`.

Interactive OpenAPI docs: <http://127.0.0.1:8765/docs>

---

## Health and engine

```bash
curl http://127.0.0.1:8765/api/v1/health
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8765/api/v1/engine
```

`data.chromium` reports `available`, `version` and a diagnostic `message` when the local Moltskin build cannot run. Set `MOLTSKIN_CHROMIUM_BINARY` before starting the service to select a custom build path.

## Profiles

| Method | Path | Description |
|---|---|---|
| GET | `/profiles` | List; `status`, `q`, `field`, `op`, `tag`, `group_id`, `sort`, `order`, `page`, `page_size` |
| POST | `/profiles` | Create |
| GET | `/profiles/{id}` | Detail with `fingerprint_preview` |
| PATCH | `/profiles/{id}` | Update metadata or settings for the selected engine |
| POST | `/profiles/{id}/trash` | Move a stopped profile to the recycle bin |
| GET | `/trash/profiles` | List recycled profiles, newest first |
| POST | `/trash/profiles/{id}/restore` | Restore a recycled profile |
| DELETE | `/trash/profiles/{id}` | Permanently delete a recycled profile and its data |
| DELETE | `/profiles/{id}?delete_data=true` | Permanently delete an active-list entry (without the flag, keep the directory) |
| POST | `/profiles/{id}/duplicate` | Duplicate with a new fingerprint |
| POST | `/profiles/{id}/reset-fingerprint` | New fingerprint, keep cookies |
| POST | `/profiles/{id}/launch` | Launch |
| POST | `/profiles/{id}/stop` | Stop |
| GET | `/profiles/{id}/status` | Live status |
| POST | `/profiles/{id}/verify` | Consistency checks |
| POST | `/profiles/{id}/self-test` | CreepJS screenshot |
| POST | `/profiles/batch` | Batch action |

### List filters

| Param | Values | Notes |
|---|---|---|
| `q` | string | Keyword |
| `field` | `all` `name` `remark` `proxy` `group` | Which column the keyword applies to |
| `op` | `contains` `not_contains` `equals` | Comparison |
| `status` | `running` `ready` `crashed` `opened` `unopened` `stopped` | `stopped` = not running |
| `group_id` | id or `__none__` | Un-grouped environments |
| `tag` | string | Exact tag match |
| `sort` | `last_opened` `created_at` `name` `status` `open_count` | Default `last_opened` |
| `order` | `asc` `desc` | Default `desc` |
| `status_only` | `true` or `false` | Return only `id`, `status`, and `updated_at` per visible profile. Pagination, filters and profile permissions still apply. This read uses stored status and does not trigger process cleanup. |

```bash
# environments opened at least once, newest first, page 2
curl -G .../profiles -H "Authorization: Bearer $TOKEN" \
  -d status=opened -d sort=last_opened -d page=2 -d page_size=20

# names containing "shop", excluding test accounts elsewhere
curl -G .../profiles -H "Authorization: Bearer $TOKEN" \
  -d q=shop -d field=name -d op=contains
```

### Create

Omitting `engine` selects Camoufox, including for profiles saved before dual-engine support. To create a Chromium profile, send `{"name":"local-preview","engine":"chromium","local_fonts":"restricted"}`. Supported font policies are `standard` (default, follows site permissions) and `restricted` (empty local font list). Each profile keeps its engine for its lifetime. Close a Chromium profile before changing its font or media capture policy. The usual launch, stop and status endpoints apply.

Chromium profiles also accept `media_capture`. The default `standard` follows site permissions. Set `blocked` to deny camera and microphone capture, including requests from previously authorized sites. This preference is retained by profile duplication and configuration export/import. `GET /engine` reports `chromium.supports_media_capture_policy`. Launching a blocked profile on a build without this capability returns HTTP 503.

Chromium accepts four `geolocation` settings. `standard` follows site permissions. `blocked` denies site geolocation queries and watches, including previously authorized sites. `auto` uses coordinates resolved for the profile's proxy. When coordinates are unavailable, the browser denies geolocation for that session. If the build cannot enforce that denial, launch fails. `custom` requires both latitude and longitude. Close the profile before editing this setting. `GET /engine` reports the selected build's geolocation capabilities.

Chromium profiles accept `hardware_reporting` values `standard` (default) and `limited`. The latter caps reported logical processors at 4 and approximate device memory at 4 GiB, including opted-in memory Client Hints. Close the window before editing this policy. Check `supports_hardware_reporting_policy` on the selected build in `GET /engine`. A profile export containing this restriction uses format version 10.

Chromium profiles accept independent `canvas_readback` and `webgl_debug_info` settings. Both default to `standard`. Set `canvas_readback` to `blocked` to restrict 2D pixel reads and 2D canvas image export. Set `webgl_debug_info` to `blocked` to disable the WebGL debug renderer info extension while keeping WebGL drawing available. The matching capability fields in `GET /engine` are `supports_canvas_readback_policy` and `supports_webgl_debug_info_policy`, on both the default build and each installed version. A restricted profile requires a compatible build. Close the profile before changing either setting.

Each Chromium profile can set `browser_language` (preferred language for websites, the HTTP `Accept-Language` header, `navigator.language`, the renderer ICU default locale used by `Intl`, and the generated speech-synthesis voice list), `browser_timezone` (IANA time zone), and `browser_window_size` (initial outer width and height). For example, use `"ja-JP"`, `"Asia/Tokyo"`, and `"1280x800"`. The lists at `GET /engine` are `chromium.browser_languages`, `chromium.browser_timezones`, and `chromium.browser_window_sizes`. The Windows speech list is applied only for a cross-OS Windows platform preset; same-OS, macOS/Linux, or empty platform keeps the host voice list. Omitting a field on PATCH preserves its value. Sending an empty string restores the browser default. Close a running profile before changing these settings.

Each Chromium profile can set `chromium_screen` to a preset in `WIDTHxHEIGHTxDEPTH@DPR` form, for example `"1920x1080x24@1.25"`. The launcher appends a platform-appropriate work area (`|AVAILWIDTHxAVAILHEIGHT`): Windows/Linux taskbar, macOS menu bar and Dock; the kernel also accepts an explicit `|` suffix. It synchronizes `screen.width`, `screen.height`, `screen.availWidth`, `screen.availHeight`, `screen.colorDepth`, `devicePixelRatio`, and the `device-width`, `device-height` and `resolution` media queries. Read the accepted values from `chromium.chromium_screen_presets` at `GET /engine`. The window's outer size remains independent through `browser_window_size`. A profile export containing this setting uses format version 11.

`chromium_platform` selects a host platform preset in `platform:version:architecture` form, for example `"windows:10.0.0:x86_64"`. A Windows platform preset enables the CSS font-family allowlist only when it differs from the host OS, replacing macOS-only families with generic fallbacks. It synchronizes `navigator.platform`, the default User-Agent's OS token, `navigator.userAgentData.platform`, the high-entropy `architecture`, `bitness` and `platformVersion` values, and the corresponding HTTP `Sec-CH-UA-*` headers. Read the accepted values from `chromium.chromium_platform_presets` at `GET /engine`. A cross-OS Windows platform preset also applies a stable WebGL parameter and extension profile when `chromium_webgl` is set; same-OS profiles keep the host WebGL parameters. A custom `chromium_user_agent` still takes precedence for the UA string, while Client Hints follow the platform preset. A profile export containing this setting uses format version 12.

`chromium_webgl` selects a graphics preset from `chromium.chromium_webgl_presets` at `GET /engine`. Each preset is encoded as `label|vendor|renderer`; the label is for display, while the last two fields replace the values returned by `UNMASKED_VENDOR_WEBGL` and `UNMASKED_RENDERER_WEBGL`. Masked `VENDOR` and `RENDERER` values stay `WebKit` and `WebKit WebGL`, matching Chromium. If `webgl_debug_info` is `blocked`, the extension remains unavailable and no values are exposed. A profile export containing this setting uses format version 13.

`chromium_canvas_noise` is a boolean, default `false`. When true, the profile receives a stable seed derived from its profile id. Canvas 2D `getImageData`, `toDataURL` and `toBlob` results, plus WebGL `readPixels` and canvas exports, get deterministic +/-1 noise in the color channels; alpha is unchanged. Single-pixel 2D readbacks are left untouched to avoid common noise probes; larger readbacks remain noised. The same profile produces the same pattern across launches, while a duplicated or newly imported profile gets a different pattern. Check `supports_canvas_noise_policy` at `GET /engine`; a profile with noise enabled requires a compatible build. A profile export containing this setting uses format version 14.

`chromium_audio_noise` is a boolean, default `false`. When true, the profile gets a separate stable seed. `OfflineAudioContext` render results and buffers returned by `decodeAudioData` receive deterministic +/-0.0001 sample perturbation. `AnalyserNode` readbacks are also perturbed: float frequency data by +/-0.01 dB, byte frequency and byte time-domain data by +/-1, and float time-domain data by +/-0.0001. The changes are inaudible but alter float and quantized fingerprint hashes. The seed is stable per profile and differs from the Canvas seed. Check `supports_audio_noise_policy` at `GET /engine`. A profile export containing this setting uses format version 15.

`chromium_user_agent` sets the HTTP User-Agent and `navigator.userAgent` for one Chromium profile. Set it to an empty string to use the selected build's default. A custom value accepts up to 512 printable ASCII characters with no leading or trailing spaces. Close the window before editing this field and relaunch to apply it. Omitting it on PATCH preserves the saved value. The local `/runtime.html` report shows the request header received by the service alongside the string read by the page.

`chromium_version` pins a profile to an installed build. An empty string follows the host default. `GET /engine` reports the default in `chromium.version` and the installed choices in `chromium.installed_versions`, each with its full version and permission capabilities. The host OS and architecture are available as `chromium.host_os` and `chromium.host_arch`. An unavailable pinned version produces an error at launch. A profile already used by a newer major version requires that major or a later one.

Chromium profiles also accept `chromium_mute_audio` (default `false`), `chromium_renderer_limit` (soft limit on the number of renderer processes), and `chromium_js_heap_mb` (V8 old-generation heap limit in MiB). Zero restores Chromium's default for either limit. Read the supported nonzero values from `chromium.chromium_renderer_limits` and `chromium.chromium_js_heap_limits` at `GET /engine`. The local `/runtime.html` page shows measurements from the window that opens it.

Profiles accept `startup_page` and `block_images` on creation and update. Changes take effect at the next launch. `startup_page` accepts the following values.

| Value | First tab |
|-------|-----------|
| `default` | Camoufox follows the global manager setting. Headed Chromium opens the session's window workbench when both `MOLTSKIN_OPEN_MANAGER` and the global `open_manager_on_launch` setting allow it. Otherwise Chromium opens a blank tab. |
| `dashboard` | Open the local dashboard home on the configured service port. Hosts with `MOLTSKIN_OPEN_MANAGER=0` open a blank tab. |
| `blank` | Open a blank tab in either engine. |

`block_images` defaults to `false`. Set it to `true` to disable page image loading. Existing profiles keep `default` and continue loading images. Both preferences travel with configuration exports and duplicates.

The Chromium workbench URL is scoped to one active session. It displays the window's own environment metadata and reads platform hints and the User-Agent in the viewing browser. The browser asks IPinfo for its exit IP. If that fails, it asks ipify for its address and posts the resulting public IP to the session URL's `/location` endpoint for an optional lookup in the host's installed geolocation database. IP geolocation and the browser's configured time zone are displayed separately.

```bash
curl -X POST http://127.0.0.1:8765/api/v1/profiles \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "shop-ph-01",
    "os": "windows",
    "proxy_id": "px_...",
    "tags": ["ph", "shop"],
    "remark": ""
  }'
```

A fingerprint preset is generated immediately and reused on every launch.

### Local platform compatibility preview

Chromium profiles accept `preview_platform` (Windows, macOS, Linux), `preview_architecture` (arm64 or x86_64) and `preview_platform_version` (one to three dot-separated numeric components of up to five digits each). All three default to empty. The editor reads platform and architecture choices from `chromium.preview_platforms` and `chromium.preview_architectures` in the engine response.

An authenticated `POST /api/v1/chromium/platform-preview` accepts these three optional values and an optional installed `chromium_version`. It runs a fresh offline diagnostics document and returns its observed UA Client Hints as `data.platform`, `data.platform_version`, `data.architecture`, and `data.bitness`. An empty version follows the native value when the selected platform matches the host, and yields an empty reading when switching to another platform. Working windows use their ordinary browser launch settings independently of the preview.

### Launch / stop

Profiles return `browser_version`, the engine version recorded at their last successful launch.
Session records carry the version for that particular run. Both can be `null` for historical data.
Copies and imported configurations start with an empty launch history.
The launch response and the status of an active session also include its `browser_version`.
With no active session the status endpoint returns `null` for this field.

```bash
curl -X POST .../profiles/pf_.../launch -H "Authorization: Bearer $TOKEN"
curl -X POST .../profiles/pf_.../stop   -H "Authorization: Bearer $TOKEN"
```

The stop response reports the saved session state. After a service restart, Moltskin checks process ownership before stopping a browser and uses the Camoufox runner's recorded outcome when available. If a Chromium process ended while its supervisor was offline, session history reports `stopped` with `EXIT_UNCONFIRMED` because its exit code was unavailable.

### Verify

```bash
curl -X POST .../profiles/pf_.../verify -H "Authorization: Bearer $TOKEN"
```

For a Camoufox profile, `data.measured_at` is the UTC time of the most recent launch sample that matches the current profile settings. A new profile or one with changed settings can have a null timestamp. Start the environment to collect a new sample. Rechecking the report reads the saved sample and reruns the existing proxy check if a proxy is bound.

Each item in `checks` identifies its source. A `runtime` row contains the saved preset value in `expected` and the value read on a blank page in `observed`. Its `status` is `match`, `mismatch` or `unverified`. A missing value gives `ok: null`. For example, a CPU row with `expected: 4` and `observed: 18` has `status: "mismatch"` and `ok: false`. The other sources are `configuration` for saved settings and `proxy` for the proxy check. The overall `data.ok` is true only when every row passes.

### Self-test

With automatic geolocation, a profile uses saved exit coordinates or the offline lookup for its proxy exit IP. If neither is available, normal sessions and self-tests deny geolocation, including for origins with an existing grant.

In WebRTC proxy mode, a known IPv6 exit restricts ICE to actual TURN allocations. Sites without a usable TURN service receive no relay candidate. An IPv4 candidate displaying the configured exit address does not verify the network route.

```bash
curl -X POST .../profiles/pf_.../self-test -H "Authorization: Bearer $TOKEN"
```

Returns `image_url` (`/selftest/<file>.png`), extracted CreepJS text and timestamp.
The profile must be stopped.

### Recycle bin

Moving a profile to the bin keeps its data directory, settings and session history.
The profile disappears from the active list, exports and scheduled targets until restored.
There is no automatic expiry. The list endpoint returns `id`, `name`, `engine`,
`trashed_at` and `purge_started` for each entry.

Restoring returns the standard profile detail with the same ID. If another environment
has taken the name, the restored one gets a numbered suffix such as ` (2)`. Group,
proxy and extension assignments are restored when their referenced records still
exist. Restoring respects the active profile limit. A database-only backup restored
on another machine can recover the settings and session records even when the
original browser files are absent.

Permanent deletion removes the environment directory. An interrupted deletion stays
in the bin with `purge_started: true`; retry the same DELETE to finish. Restore
is disabled once permanent deletion starts.

### Batch

```json
{"action": "launch", "ids": ["pf_1", "pf_2"]}
{"action": "move", "ids": ["pf_1"], "group_id": "grp_1"}
{"action": "tag", "ids": ["pf_1"], "tags": ["ph"]}
{"action": "trash", "ids": ["pf_1", "pf_2"]}
{"action": "delete", "ids": ["pf_1"], "delete_data": true}
```

Response: `{ "ok": 2, "failed": 0, "results": [...] }`.

## Groups

`GET /groups`, `POST /groups`, `PATCH /groups/{id}`, `DELETE /groups/{id}`.

Each group carries `profile_count`. Deleting a group moves its environments to
未分组 instead of deleting them.

## Tags

`GET /tags` returns every tag with how many environments use it:

```json
{"data": [{"tag": "ph", "count": 12}, {"tag": "shop", "count": 4}]}
```

## Proxies

| Method | Path | Description |
|---|---|---|
| GET | `/proxies` | List |
| POST | `/proxies` | Add (`http`, `https`, `socks5`) |
| POST | `/proxies/bulk` | Import up to 500 proxy records |
| PATCH | `/proxies/{id}` | Update |
| DELETE | `/proxies/{id}` | Delete and unbind |
| POST | `/proxies/{id}/check` | Check exit IP / country / timezone / latency |
| POST | `/proxies/check-batch` | `{"ids": [...]}` |

Each proxy includes `used_by`, the number of environments bound to it.

`POST /proxies/bulk` accepts a JSON array under `proxies`. Each record requires
`host` and `port`. Optional fields are `protocol` (defaults to `http`), `name`,
`username`, `password`, and a positive `line` number from the source file. If
omitted, the line number is the record’s one-based position in the request.

```json
{"proxies":[{"line":3,"protocol":"socks5","host":"192.0.2.1","port":1080}]}
```

The response includes `data.created` (count), `data.items` (created records
with IDs, names and line numbers), and `data.skipped` (line, reason and
`duplicate` or `invalid` status). Valid records can be saved alongside rejected
rows. An existing protocol, normalized host and port counts as a duplicate
even if the incoming credentials differ. The stored credentials are preserved.
An empty list or a batch over 500 records returns HTTP 422 before any writes.

## Cookies

Import into a stopped Camoufox profile. Supply one Hubstudio environment export per destination, as a JSON array or a Hubstudio response with a JSON-encoded `data` array. Netscape and Playwright files are also supported. Moltskin validates the entire file before replacing anything. Invalid or empty input returns HTTP 422 without changing stored cookies. Files declaring partitioned or first-party-only cookies are also rejected. Use the DELETE endpoint to clear a profile intentionally. Persistent cookies go into the profile’s Firefox database. Imported session cookies are held for delivery to that profile on its next launch.

| Method | Path | Description |
|---|---|---|
| GET | `/profiles/{id}/cookies?domain=` | List cookies |
| PUT | `/profiles/{id}/cookies` | Import |
| GET | `/profiles/{id}/cookies/export?format=json\|netscape` | Download |
| POST | `/profiles/{id}/cookies/copy-from/{source_id}` | Merge from another profile |
| DELETE | `/profiles/{id}/cookies` | Clear |

Cookie listings and JSON exports retain Firefox’s `originAttributes` and `isPartitionedAttributeSet` when those fields restrict a cookie’s scope. Netscape export returns HTTP 422 (`UNSUPPORTED_COOKIE_SCOPE`) if any row requires this metadata. Importing, copying, or syncing such a collection returns HTTP 422 (`INVALID_COOKIES`) and preserves the destination.

```bash
# Netscape cookies.txt
curl -X PUT .../profiles/pf_1/cookies -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"text": "# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tFALSE\t1893456000\tsid\tabc", "mode": "replace"}'

# JSON array or Playwright storage_state
curl -X PUT .../profiles/pf_1/cookies -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"cookies": [{"name": "sid", "value": "abc", "domain": ".example.com", "path": "/"}], "mode": "merge"}'
```

`mode` is `merge` (default) or `replace`.

## Extensions

| Method | Path | Description |
|---|---|---|
| GET | `/extensions` | List uploaded extensions |
| POST | `/extensions` | Upload `{filename, content(base64)}` |
| PATCH | `/extensions/{id}` | Toggle `enabled` |
| DELETE | `/extensions/{id}` | Delete |
| GET | `/profiles/{id}/extensions` | Assigned extension ids |
| PUT | `/profiles/{id}/extensions` | `{ids: [...]}`, profile must be stopped |

Uploads are unpacked to `data/extensions/<id>/` and passed to Camoufox as
temporary add-ons on launch. A `browser_specific_settings.gecko.id` is injected
when the manifest has none.

## Environment sync

Copy cookies + localStorage + IndexedDB from one profile to another. Both
profiles must be stopped.

| Method | Path | Description |
|---|---|---|
| GET | `/profiles/{id}/state-size` | Cookie and storage size |
| POST | `/profiles/{id}/sync-from/{source_id}?parts=cookies,storage` | Overwrite target state |

```bash
curl -X POST .../profiles/pf_b/sync-from/pf_a?parts=cookies,storage \
  -H "Authorization: Bearer $TOKEN"
# -> {"data": {"parts": ["cookies", "storage"], "cookies": 12, "storage": true, "bytes": 39090710}}
```

## Team synchronization and window leases

Use the same storage namespace, passphrase and upgraded client version on every
device. Enable automatic locking before launch on every participating client.
Older clients can still read the compatibility copy, but their unconditional
writes can override a lease. An offline browser can stay open after its lease
expires. Its next automatic upload is blocked when ownership has changed.

| Method | Path | Behavior |
|---|---|---|
| POST | `/sync/test` | Test connectivity, read/write access and the storage locking protocol using temporary objects. |
| GET | `/sync/status` | Read active locks, local revision history, conflicts and any storage error. |
| POST | `/sync/now` | Reconcile independent windows, skipping busy ones and retaining both sides of a conflict. |
| GET | `/sync/profiles/{id}/revision` | Read the current remote revision and author. Revision 0 means no remote manifest exists. |
| POST | `/sync/profiles/{id}/push` | Publish a stopped window under a temporary lease. A running window returns HTTP 409 `PROFILE_RUNNING`, even with `force`. For a confirmed overwrite, send `{"force":true,"expected_revision":4}` with the revision shown to the operator. |
| POST | `/sync/profiles/{id}/pull` | Explicitly restore the remote version to a stopped window. Changes during download cancel the local update. |
| POST | `/sync/profiles/{id}/unlock` | To release a stale lease, send `{"force":true,"expected_token":"…"}` with the `lock_token` shown by `/sync/status`. First verify the other browser has stopped. |

Handle HTTP 409 by refreshing status and asking the operator to review the
current version or owner. A forced push still respects a live lease. The
optional confirmation fields preserve compatibility with earlier API clients.
The default lease lasts 120 seconds, adjustable from 30 to 600 seconds.
Heartbeats run every third of the lease duration or every 45 seconds, whichever
is shorter. HTTP storage uses its response date when available. Keep device
clocks synchronized for shared folders and servers that omit the date.

### Incomplete saves and supervisor restarts

Read `profiles[id].last_error` and `profiles[id].needs_review` from
`GET /sync/status`. A pending review blocks publication, including a forced
push and a bundle export with browser state. It also blocks full backup and
copying that window's state to another local window. A settings-only bundle
remains available. To keep local changes, open the original profile on the same device,
check its contents and close it from the panel. An explicit pull replaces
local state with the remote copy. Confirm that choice with the operator.

| Error | Effect |
|---|---|
| `SYNC_STATE_INCOMPLETE` | A required file is missing, unreadable or inconsistent. The previous remote revision stays in place. |
| `SYNC_REVIEW_REQUIRED` | The last exit or restore needs review. If the error identifies a recovery directory, preserve its contents and inspect the files before retrying. |
| `SYNC_EMPTY_UNCONFIRMED` | A legacy empty snapshot cannot clear existing local items. Republish from a verified source using an updated client. |
| `SYNC_STATE_MISMATCH` | Restored values failed verification. The local sync baseline did not advance. |
| `SYNC_ROLLBACK_FAILED` | The filesystem refused rollback. Inspect the retained `.sync-*/previous` directory before retrying. |

Closing Chromium directly can leave recent encrypted changes unavailable to
the sync service. Closing from the panel is the supported way to confirm the
latest persistent state. Automatic recovery of a still-running window checks
the original process, profile, session and unexpired lease. Authenticated
proxy connections may drop during a restart. The bridge can resume on its
original port when the configuration still matches and the port is available.
An expired lease cannot guarantee exclusive access during a long outage.

- Shared folders require a single filesystem that coordinates file locks and
  atomic replacements across all clients. The connection test checks locking
  on one device. Asynchronous replicas such as iCloud and OneDrive cannot
  coordinate simultaneous launches. Leave the hidden `.guard` files in place.
- S3 requires strong ETags, conditional creation (`If-None-Match: *`) and
  conditional replacement (`If-Match`). If the service cannot enforce
  conditional deletes, clients release a lease by conditionally replacing
  it with a small release marker. The next owner must match that marker's
  ETag. A remaining `.lock` object alone does not indicate a live session.
  Use `/sync/status` to check ownership.
- WebDAV tries the same protocol first. If conditional writes are unsupported,
  it tests exclusive `LOCK` and token-bound writes and deletes on a temporary
  resource. A locked path that still returns 404 must expose the same unique
  token in `DAV:lockdiscovery` before creation. Authentication and connection
  failures stop the probe.
- Provider presets fill in connection fields only. Run `/sync/test` before
  rollout and after a gateway change. Clients block automatic launches and
  uploads when the storage cannot enforce either protocol.
- The encrypted `manifest.enc` points to a hashed, encrypted state file for
  that revision. Clients check the digest before restoring. Legacy manifests
  use `state.enc`. A changed browser state also updates this compatibility
  copy after publication, which can require a second transfer. Settings-only
  changes reuse the existing state except on an explicit forced republish.

## Backup / restore

| Method | Path | Description |
|---|---|---|
| GET | `/backup?include_profiles=true` | ZIP containing `moltskin.db`, extensions and selected Chromium profile files. |
| POST | `/backup/restore` | Multipart `file=@backup.zip` |

A database-only backup uses SQLite's online snapshot, so profiles may keep
running. `include_profiles=true` requires all windows to be closed. It includes
selected Chromium state for active and recycled profiles. The manifest lists
recycled entries in `trashed_profiles` and interrupted permanent deletions in
`profile_data_excluded`. The `cookie_profiles` list identifies profiles with
a complete SQLite cookie database, including committed WAL changes. Only
those entries authorize removal of stale companion files on the destination.

Restore validates incoming portable snapshots on a private copy before
replacing the database. The previous database is saved as `moltskin.db.bak`.
Profiles use the current installation's data directory. Sessions that were
active when the backup was taken are archived as stopped. Live process,
bridge and lease recovery records stay on the original machine.

## Schedules

| Method | Path | Description |
|---|---|---|
| GET | `/schedules` | List with `next_run_at` |
| POST | `/schedules` | Create |
| PATCH | `/schedules/{id}` | Update / enable / disable |
| DELETE | `/schedules/{id}` | Delete |
| POST | `/schedules/{id}/run` | Run now |

```json
{
  "name": "早班自动开机",
  "action": "launch",
  "mode": "daily",
  "interval_minutes": 60,
  "time_of_day": "09:00",
  "weekdays": [1, 2, 3, 4, 5],
  "target_type": "all",
  "target_ids": []
}
```

`action`: `launch` | `stop`. `mode`: `daily` (time + weekdays) or `interval`
(every `interval_minutes`, 1–1440). `target_type`: `all` | `group` | `ids`.

## In-browser console button

Camoufox profiles can load the built-in `moltskin/builtin/manager-button` extension with the `manager_button` setting. It adds a sidebar entry, a toolbar button and `Alt+Shift+M`. In Moltskin Chromium the native chameleon button beside the address bar opens the local dashboard home.
The scheduler runs on the service, catches up tasks missed by up to 10 minutes,
and records `last_run_at` / `last_result`.

## Batch progress

`POST /profiles/batch` stays synchronous. For long batches use:

```bash
curl -X POST .../profiles/batch-async -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"action": "launch", "ids": ["pf_1", "pf_2"]}'
# -> {"data": {"id": "job_...", "total": 2, "state": "running", ...}}

curl .../jobs/job_... -H "Authorization: Bearer $TOKEN"
# -> per-environment state: pending / running / done / failed + error
```

## Import / export

```bash
curl -H "Authorization: Bearer $TOKEN" .../export/profiles -o profiles.json
curl -X POST .../export/profiles -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"ids":["pf_example"]}' -o selected-profiles.json
curl -X POST .../import/profiles -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  --data-binary @profiles.json
```

GET exports every environment. POST exports only the requested profile IDs in the same file format. A rename preserves the selection. If an ID no longer exists, the server returns HTTP 409 with `PROFILE_SELECTION_CHANGED` and `missing_ids` so the caller can refresh the selection.

Pass the entire export to the importer to preserve its format version. A Chromium profile with either graphics restriction requires format `9`. A fixed Chromium proxy requires format `8`. Saved platform compatibility preview settings require format `7`. A custom Chromium User-Agent requires format `6`. A pinned Chromium version, audio muting, renderer limit, or JS heap limit requires format `5`. A custom website language, time zone, or initial window size requires format `4`. Geolocation blocking requires `3` and media capture blocking requires `2`. The exporter selects the highest format needed by the selected profiles, starting at `1`. This release reads formats `1` through `9`.

For Chromium, set `proxy_id` on profile creation or patch a stopped profile. An explicit `null` restores the system network. Entries from `GET /api/v1/proxies` with `chromium_compatible: true` have a supported protocol, a valid endpoint and no stored credentials. While a Chromium profile has the proxy assigned, deleting that proxy returns HTTP 409. This also covers profiles in the recycle bin.
Legacy unversioned files remain compatible. An unsupported version returns HTTP 422 before any profiles are created.

The file contains configuration such as the browser engine, group, tags, headless setting, Camoufox preset, Chromium font, media and location policies, and proxy metadata. Proxy passwords and site login data are excluded. Import returns `created`, `renamed` and `skipped`. Each skipped entry identifies its original input row (starting at 1) and the reason.

## Settings and logs

`GET /settings`, `PUT /settings`.

| Key | Default | Meaning |
|---|---|---|
| `max_concurrent` | 10 | Maximum simultaneously running environments |
| `profile_limit` | 200 | Environment quota shown in the UI |
| `daily_open_limit` | 20000 | Daily launch quota shown in the UI |
| `headless` | false | Default headless mode for new environments |
| `open_manager_on_launch` | true | Open the manager as the first tab for Camoufox profiles using the default startup page |
| `proxy_check_url` | `https://ipinfo.io/json` | Proxy check endpoint |
| `proxy_health_check_minutes` | 30 | Background proxy re-check interval, `0` = off |
| `require_proxy_ok` | false | Refuse to launch when the proxy is not healthy |

`GET /logs?page=1&page_size=50&action=profile` — the total row count is returned
in the `X-Total-Count` header so the body stays a plain array.

## Stats

```bash
curl -H "Authorization: Bearer $TOKEN" .../stats
```

```json
{
  "data": {
    "profiles_total": 4, "profiles_running": 1, "profiles_opened": 4,
    "profiles_crashed": 0, "today_opened": 12,
    "max_concurrent": 10, "profile_limit": 200, "daily_open_limit": 20000,
    "groups_total": 2, "tags_total": 3,
    "proxies_total": 5, "proxies_ok": 4, "proxies_failed": 1
  }
}
```

## Smart Proxy & Direct IP Endpoints

| Method | Path | Description |
|---|---|---|
| POST | `/proxies/parse` | Parse raw `curl -U ... -x ...`, `socks5h://`, `host:port:user:pass`, or KV proxy snippets |
| POST | `/proxies/test` | Test raw `text` or explicit proxy fields via `channel` (`ipinfo` \| `decodo` \| `ipapi` \| `ipify`) |
| GET | `/network/direct-ip` | Probe host direct public exit IP, country, and timezone (`refresh`, `channel`) |
| PUT | `/profiles/{id}/proxy` | Switch profile proxy mode (`direct` \| `pool` \| `custom` with inline `text` or fields) |
| POST | `/profiles/{id}/align-proxy` | Align profile `browser_timezone` and `browser_language` with bound proxy exit IP |

## Stealth Page-Level Control (Running Moltskin Chromium Windows)

All page endpoints reject `Runtime.enable`, `Debugger.enable`, and `Console.enable`. DOM snapshots and wait conditions execute in `Page.createIsolatedWorld`, while mouse/wheel/key actions dispatch trusted `Input.*` events.

| Method | Path | Description |
|---|---|---|
| GET | `/profiles/{id}/pages` | List open page tabs (`target_id`, `title`, `url`) |
| POST | `/profiles/{id}/pages` | Open a new tab (`{"url": "..."}`) |
| DELETE | `/profiles/{id}/pages/{target_id}` | Close a tab |
| POST | `/profiles/{id}/pages/navigate` | Navigate (`url`, `target_id`, `wait_until`: `none` \| `domcontentloaded` \| `load`) |
| POST | `/profiles/{id}/pages/history` | Browser history / reload (`action`: `back` \| `forward` \| `reload`) |
| POST | `/profiles/{id}/pages/wait` | Wait in isolated world (`selector`, `text`, `url_contains`, `state`: `visible` \| `attached` \| `hidden`, `timeout`) |
| POST | `/profiles/{id}/pages/snapshot` | Read visible text and interactive selectors. Password input values are redacted as `***`. Continue with the returned `target_id` and `next_text_offset` as `text_offset` until the cursor is null. Use `requested_fields` with up to 12 literal labels to retrieve matching excerpts from the entire page, including beyond the current text chunk. |
| POST | `/profiles/{id}/pages/move` | Humanized Fitts/Bézier cursor trajectory to `(x, y)` (`humanize`, `speed`) |
| POST | `/profiles/{id}/pages/click` | Humanized mouse click with 2D Gaussian hitbox & press-hold dwell (`humanize`, `speed`) |
| POST | `/profiles/{id}/pages/hover` | Humanized cursor glide by `selector` (`CSS` or `text=...`) or `(x, y)` (`humanize`, `speed`) |
| POST | `/profiles/{id}/pages/drag` | Humanized drag-and-drop from `source_selector`/`(source_x, source_y)` to `target_selector`/`(target_x, target_y)` |
| POST | `/profiles/{id}/pages/scroll` | Inertial multi-frame momentum `mouseWheel` scroll (`delta_x`, `delta_y`, `humanize`, `speed`) |
| POST | `/profiles/{id}/pages/fill` | Trusted `selectAll`+`Backspace` clear + biometric digraph keystroke cadence (`humanize`, `speed`) |
| POST | `/profiles/{id}/pages/press` | Trusted keyboard press with realistic hold dwell (`Enter`, `Tab`, `Escape`, `Backspace`, etc.) |
| POST | `/profiles/{id}/pages/evaluate` | Evaluate JS without `Runtime.enable` (`expression`, `isolated`, `await_promise`) |
| POST | `/profiles/{id}/pages/screenshot` | Capture viewport or `full_page` PNG/JPEG screenshot |

## Built-In Multi-Window DeepSeek Side Agent (SSE Streaming, Per-Window Memory & Interactive Cards)

| Method | Path | Description |
|---|---|---|
| GET / PUT | `/agent/config` | Read or update encrypted DeepSeek official API key (`deepseek-chat` \| `deepseek-reasoner`) and default mode (`confirm_account` \| `confirm_publish` \| `auto`) |
| POST | `/agent/test` | Test connectivity and latency against `https://api.deepseek.com` |
| POST | `/agent/chat` | Stream SSE (`text/event-stream`) events (`session`, `reasoning`, `text`, `step_start`, `step_done` with `window_frames` & structured `card`, `confirm_required` with `editable_drafts`, `done`); accepts `pinned_profile_ids` for `@Window` scoping |
| POST | `/agent/confirm` | Approve/cancel a paused `confirm_id` (passing optional `selected_profile_ids` from picker cards or `draft_overrides` from inline draft editors) and resume SSE streaming |
| POST | `/agent/stop` · `/agent/reset` | Abort an active agent run or start a fresh conversation session |
| GET | `/agent/memories` | List isolated per-window memory entries (`persona`, `facts`, `recent`, `last_url`) across all profiles |
| GET / PUT / DELETE | `/agent/memories/{profile_id}` | Read, upsert (`persona`, `facts`, `key`/`value`), or clear an individual window's persistent memory |
| GET | `/agent/threads` | List persisted multi-session Side Agent conversation threads |
| GET / DELETE | `/agent/threads/{thread_id}` | Load full timeline events (`ui_events`, `scope_profiles`) for a thread or delete it |
| POST | `/agent/preview/{profile_id}` | Capture an on-demand live JPEG frame of a running browser window for the Multi-Window Live Monitor |

## Sales & Inquiries (experimental)

### Comment discovery

Open `#/sales-comments` in the dashboard. Requests below use the `/api/v1/sales-ops/comments` prefix and a bearer token with browser control. A restricted token must be allowed to access every window in a job. The local service stores the original comments and analysis in SQLite. This workflow never sends replies.

`POST /jobs` creates a background job. Try this self-contained payload with local rules.

```json
{
  "name": "Gift boxes",
  "brief": "Customers asking about custom gift box orders",
  "mode": "local",
  "parallel": 3,
  "per_post": 100,
  "post_limit": 5,
  "sources": [
    {
      "kind": "import",
      "channel": "linkedin",
      "content": "Alex | How much for 500 sets?\nSam | Nice work!\nLee | Can you ship to Canada?"
    }
  ]
}
```

The returned `data.id` is the job ID. `mode` defaults to `ai` and requires the active AI provider. The provider receives the product brief, a short post excerpt and the comment text under batch-local numeric IDs. Any personal details inside those texts also go to the provider. Local mode only matches comment text against keyword rules. `parallel` is 1–4, `per_post` is 1–500, and `post_limit` is 1–20 per keyword or profile. Defaults are shown above. At most 24 sources can be submitted in a request.

| Source kind | Input |
| --- | --- |
| `url` | `profile_id` and an HTTPS post, video or profile `url` on LinkedIn, Douyin, TikTok, Instagram or YouTube. A profile yields a limited set of visible post links. |
| `keyword` | `profile_id`, `channel` and `query`. Supported channels are `linkedin`, `douyin`, `tiktok`, `instagram` and `youtube`. |
| `tab` | `profile_id` plus the `target_id` and `url` returned by `GET /tabs?profile_id=…`. Reads loaded comments without scrolling or closing the selected tab. |
| `scraper` | `job_id` from `GET /api/v1/sales-ops/overview?view=import`. Only comment-shaped records with a named author and a body qualify. |
| `import` | UTF-8 `content` as a JSON array, CSV, TSV or one `author \| comment` pair per line. Optional `channel`, `url`, `context` and `profile_id`. Limit 5 MiB per file and 5,000 imported comments per job. |

Structured input supports `author`, `text`, `author_id`, `handle`, `profile_url`, `post_url`, `comment_id`, `comment_url`, `posted_at`, `platform` and `context`. Optional existing contact fields include `company`, `role_title`, `email`, `phone`, `whatsapp` and `followers_count` (integer). A post URL identifies the discussion. Matching uses platform account or contact keys within the same channel. Preserve the original profile URL or account ID whenever possible. A source-level URL or context overrides the corresponding fields in individual records.

| Method and path | Result |
| --- | --- |
| `GET /jobs` | Up to 100 recent accessible jobs, `model_ready` and `max_parallel`. |
| `GET /jobs/{id}` | Status, per-source counts and errors, and a job summary. `accepted` counts distinct customers, `created` counts newly added customers and `appended` counts new comments added to existing customers. `known` counts previously saved comments and `duplicates` counts duplicates within this run. |
| `POST /jobs/{id}/pause`, `/resume`, `/retry` | Pause after the current batch, resume a paused job, or retry failed sources. Completed batches stay committed. A service restart leaves interrupted tasks paused. |
| `GET /jobs/{id}/items` | Filter by `state` (`accepted`, `review` or `ignored`), `channel`, `intent` and `q`. Accepted results group by customer. Supply `lead_id` for their individual comments in this job. Pagination starts at `page=1` with `limit=40` and at most 100 rows per page. |
| `POST /jobs/{id}/items/{row_id}/review` | Submit `{"action":"accept","reason":"Confirmed a wholesale inquiry"}` or `{"action":"ignore"}`. Manual acceptance records the supplied reason. |
| `GET /jobs/{id}/export.csv` | Same state, channel, intent and text filters. UTF-8 with BOM, one row per original comment. |
| `GET /jobs/{id}/live?after={event_id}` | Live war-room snapshot: activity `events` newer than `after` (search, found, open, read, judge, lead, goal, done, error), per-window `windows` (current stage, tab, items found, failures), the keyword `plan` with posts read and leads per query, the conversion `funnel` and `outreach_lead_ids` still awaiting first contact. |
| `POST /jobs/{id}/frames/{profile_id}` | JPEG data URL of the active reading tab only. Display a frame only when `live` and `running` are true and `source_id` and `target_id` match the window's current source and tab in `/live`. Returns `image: null` if no matching frame is available. The window must belong to the job and the token must be allowed to access it. |

Collection depends on rendered pages. Login prompts and missing or changed comment markup can require manual action. A completed job reports the visible records it processed. There is no guarantee of exhaustive platform coverage. See the [Chinese usage guide and test procedure](SALES_COMMENTS.md).

### Loading the workspace

`GET /sales-ops/overview` accepts an optional `view` query parameter. All responses use the standard `data` envelope.

| View | Returned data |
| --- | --- |
| `full` (default) | Existing overview including leads, summary, reply options metadata, collection jobs, radar presets and candidates |
| `inbox` | Lead list and summary including `summary.radar_pending` |
| `radar` | `radar_presets`, up to 120 pending `radar_candidates` and the total pending count in `summary.radar_pending` |
| `import` | `scraper_jobs` for the collection import dialog |

Lead filters (`q`, `channel`, `tier`, `stage`, `profile_id`, `job_id`) apply to `full` and `inbox`. Each lead includes Lead Discovery provenance fields (`discovery_job_id`, `discovery_job_name`, `discovery_item_type`, `discovery_intent`, `discovery_reason`, `discovery_excerpt`, `discovery_post_url`), and the response includes `discovery_jobs` for task filtering. The pending count includes candidates beyond the first 120. An unsupported view returns HTTP 422. `GET /sales-ops/leads/{lead_id}` adds up to 80 recent activities to the lead fields.

`POST /sales-ops/leads/{lead_id}/open-chat` accepts optional `profile_id` and `target` (`"profile"` default, or `"post"` to open the lead's original post/comment URL) and brings the real bound fingerprint browser window to front.

`POST /sales-ops/leads/batch` performs batch table actions (`{"action": "update", "lead_ids": [...], "stage": "...", "intent_tier": "...", "profile_id": "..."}` or `{"action": "delete", "lead_ids": [...]}`), enforcing profile ACLs on affected leads.

### Reviewing a conversation

`POST /sales-ops/leads/{lead_id}/sync-messages` now returns a **read-only preview**. Send the selected `target_id` and the bound `profile_id`. A missing tab, a profile mismatch or a different known conversation returns HTTP 422. The response includes `preview`, `url`, `target_id`, `profile_id`, `lead` and `synced_count` (always zero). The terminal command `sync` also requires the selected tab and only displays the preview. Neither operation changes the conversation URL, reply status, or contact history.

After reviewing the source and customer, save selected text with `POST /sales-ops/leads/{lead_id}/activities`. Use `kind: "note"`, `direction: "internal"`, `content`, `profile_id` and a `window_source` object containing `url`, `target_id` and the lead's `conversation_url` at preview time. A changed binding or a changed conversation requires another preview. Register verified inbound messages separately.

### CSV transfer

`GET /sales-ops/export-csv` exports customer fields (including discovery task name, original post URL, and screening reason), currency, follower and contact counts, follow-up date, and latest contact, inbound and outbound timestamps; it accepts optional filter query params (`ids`, `q`, `channel`, `tier`, `stage`, `profile_id`, `job_id`). `POST /sales-ops/import-csv` accepts a multipart `file` up to 5 MiB and an optional destination `profile_id`. Imported leads receive new IDs. The exported profile name is informational. Use an explicit destination profile to bind the leads. The file does not contain the full activity timeline.

Each import processes up to 3,000 data rows. The result reports `total`, `created`, `skipped_duplicate`, `skipped_empty`, `invalid`, `invalid_lines` (first ten invalid line numbers) and `remaining` rows beyond the limit. `similar_phone` counts imported rows that share a phone suffix with an existing contact. Full digits including the country code determine a telephone match. Use ISO 8601 dates and a decimal point for amounts.

## Social Media Operations, Multi-Window Synchronizer, Bookmarks & Warm-Up

| Method | Path | Description |
|---|---|---|
| GET | `/social/platforms` | List supported social media platforms and Cookie Robot warm-up presets |
| POST | `/totp/generate` | Preview RFC 6238 6/8-digit 2FA code from Base32 secret or `otpauth://totp/...` URI |
| GET | `/profiles/{id}/totp` | Generate live 2FA code + remaining validity seconds for a profile |
| GET | `/profiles/{id}/credentials` | Reveal stored `account_username` and decrypted `account_password` |
| POST | `/profiles/{id}/autofill` | Detect login/password/OTP inputs in isolated world and human-type saved credentials (`submit`, `speed`) |
| POST | `/profiles/{id}/paste-human` | Biometric character-by-character typing with zero DOM `paste` events (`text`, `selector`, `clear`, `submit`) |
| POST | `/windows/arrange` | Tile or cascade open browser windows (`layout`: `grid` \| `horizontal` \| `cascade`) via CDP `Browser.setWindowBounds` |
| GET / POST | `/synchronizer/status` · `/start` · `/stop` | Manage real-time isolated-world Master -> Followers window event synchronization |
| POST | `/synchronizer/broadcast` | Multi-window broadcast (`navigate`, `paste_same`, `paste_unique` per-window distinct copy, `scroll`) |
| GET / POST / DELETE | `/bookmarks` · `/bookmarks/bulk` · `/bookmarks/{id}` | Manage global/group shared bookmarks non-destructively injected into Chromium's `Default/Bookmarks` |
| POST | `/profiles/{id}/warmup` · `/warmup/batch` | Run Cookie Robot warm-up (`social_global` \| `ecommerce_us` \| `tech_creator` or custom `urls`) |

## MCP Server (Claude Code / Codex / Claude Desktop / Cursor)

Start `Moltskin.app` or `python run.py`, then point your MCP client at `moltskin/services/core/mcp_server.py` (auto-discovers `./data` and `~/Library/Application Support/Moltskin` on macOS):

```bash
# Claude Code
claude mcp add moltskin -- /path/to/Moltskin/.venv/bin/python /path/to/Moltskin/moltskin/services/core/mcp_server.py
```

```json
{
  "mcpServers": {
    "moltskin": {
      "command": "/path/to/Moltskin/.venv/bin/python",
      "args": ["/path/to/Moltskin/moltskin/services/core/mcp_server.py"]
    }
  }
}
```

63 tools exposed:
- **Profiles & Fingerprints**: `list_profiles`, `get_profile`, `create_profile`, `update_profile`, `trash_profile`, `batch_profiles`, `launch_profile`, `stop_profile`, `profile_status`, `verify_profile`, `run_self_test`, `reset_fingerprint`, `engine_info`
- **Smart Proxy & Network**: `parse_proxy_text`, `test_proxy`, `get_direct_ip`, `assign_profile_proxy`, `align_profile_proxy`, `list_proxies`, `create_proxy`, `check_proxy`
- **Stealth & Humanized Page Control**: `list_pages`, `new_page`, `close_page`, `navigate_page`, `navigate_history`, `wait_for_page`, `snapshot_page`, `move_mouse`, `click_page`, `hover_page`, `drag_page`, `scroll_page`, `fill_page`, `press_key`, `evaluate_page`, `screenshot_page` (returns native MCP `Image` content), `upload_file_to_page`
- **Social Media, Calendar, Synchronizer & Warm-Up**: `get_profile_totp`, `autofill_profile_login`, `paste_as_human`, `arrange_windows`, `broadcast_windows`, `warmup_profile`, `manage_bookmarks`, `stage_social_media`, `schedule_social_post`, `batch_schedule_social_posts`, `list_social_calendar`, `run_social_calendar_task`
- **Cookies, Sync, Extensions & Schedules**: `get_cookies`, `set_cookies`, `copy_cookies`, `sync_profile_state`, `list_extensions`, `set_profile_extensions`, `list_schedules`, `create_schedule`, `run_schedule`, `list_groups`, `create_group`, `list_tags`, `stats`

## Python SDK

```python
from moltskin.client import MoltskinClient

with MoltskinClient() as c:
    profile = c.create_profile("shop-us-01", os_family="windows", proxy_id="px_...")
    c.launch(profile["id"])
    c.navigate_page(profile["id"], "https://example.com")
    c.wait_for_page(profile["id"], text="Example Domain")
    print(c.snapshot_page(profile["id"])["text"])
    c.stop(profile["id"])
```
