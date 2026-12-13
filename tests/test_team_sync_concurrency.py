"""Two independent desktop clients and conditional object storage, without cloud accounts."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import threading
import uuid

import httpx
import pytest


def _desktop(base, member, barrier, channel):
    # Configure the data directory before importing services, like a fresh app.
    os.environ.update(
        MOLTSKIN_DATA_DIR=str(base / member), MOLTSKIN_KEY_BACKEND="file",
        MOLTSKIN_DISABLE_STARTER_GROUPS="1", MOLTSKIN_OPEN_MANAGER="0",
    )
    from moltskin.services.core import config, db, team_sync
    from moltskin.services.routers.profiles_routes import NewProfile, create_profile

    assert config.DATA_DIR.resolve() == (base / member).resolve()
    db.init_db()
    team_sync.save_config({
        "enabled": True, "provider": "local", "local_dir": str(base / "shared"),
        "member_name": member, "passphrase": "local-test", "prefix": "workspace",
    })
    if member == "a":
        pid = create_profile(NewProfile(name="Two clients", engine="chromium"))["data"]["id"]
        assert team_sync.push_profile(pid)["revision"] == 1
        channel.send(pid)
    else:
        assert channel.poll(30)
        pid = channel.recv()
        assert team_sync.pull_profile(pid)["revision"] == 1
    results = []
    for _ in range(12):
        barrier.wait(15)
        token = None
        try:
            token = team_sync.on_before_launch(pid)
            assert token
            results.append(True)
        except team_sync.TeamSyncError as exc:
            assert exc.code == "TEAM_PROFILE_LOCKED"
            results.append(False)
        barrier.wait(15)  # The winner must hold its lease until both replies.
        if token:
            team_sync.on_launch_aborted(pid, token)
    # Two offline edits from the same base revision. The loser may reach the
    # lock before it is released or discover the newer revision afterwards.
    with db.session() as conn:
        conn.execute("UPDATE profiles SET remark=? WHERE id=?", (member, pid))
    barrier.wait(15)
    try:
        assert team_sync.push_profile(pid)["revision"] == 2
        won = True
    except team_sync.TeamSyncError as exc:
        assert exc.code in {"TEAM_PROFILE_LOCKED", "SYNC_CONFLICT"}
        won = False
    barrier.wait(15)
    if not won:
        outcome = team_sync.sync_all()
        assert len(outcome["conflicts"]) == 1
        assert outcome["pushed"] == outcome["pulled"] == 0
        with db.session() as conn:
            assert conn.execute("SELECT remark FROM profiles WHERE id=?", (pid,)).fetchone()[0] == member
    assert team_sync.pull_profile(pid)["revision"] == 2
    with db.session() as conn:
        remark = conn.execute("SELECT remark FROM profiles WHERE id=?", (pid,)).fetchone()[0]
    channel.send((team_sync.get_device_id(), results, won, remark))


def test_independent_clients_cannot_both_launch_the_same_synced_window(tmp_path: Path):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    channels = [ctx.Pipe() for _ in range(2)]
    jobs = [
        ctx.Process(target=_desktop, args=(tmp_path, name, barrier, pipe[1]))
        for name, pipe in zip(("a", "b"), channels)
    ]
    for job in jobs:
        job.start()
    a, b = [pipe[0] for pipe in channels]
    try:
        assert a.poll(30)
        b.send(a.recv())
        for job in jobs:
            job.join(40)
            assert job.exitcode == 0
        (dev_a, left, won_a, remark_a), (dev_b, right, won_b, remark_b) = a.recv(), b.recv()
        assert dev_a != dev_b
        assert all(x != y for x, y in zip(left, right, strict=True))
        assert won_a != won_b
        assert remark_a == remark_b == ("a" if won_a else "b")
        assert not list((tmp_path / "shared").rglob("*.lock"))
    finally:
        for job in jobs:
            if job.is_alive():
                job.terminate()
            job.join(5)
        for pair in channels:
            for pipe in pair:
                pipe.close()


class ObjectStore:
    """ETag model shared by independent clients, with configurable non-compliance."""

    def __init__(self):
        self.data = {}
        self.lock = threading.Lock()
        self.ignore = ""
        self.dav_locks = {}
        self.dav_mode = ""
        self.delete_status = 0
        self.operations = []
        self.date = "Mon, 01 Jan 2001 00:00:00 GMT"

    def __call__(self, request):
        with self.lock:
            key = request.url.path
            method = request.method
            self.operations.append((key, method))
            old = self.data.get(key)
            etag = '"' + hashlib.sha256(old).hexdigest() + '"' if old is not None else None
            if method == "MKCOL":
                return httpx.Response(201)
            if method == "LOCK":
                if not self.dav_mode:
                    return httpx.Response(405)
                if old is None and request.headers.get("if-match") == "*":
                    return httpx.Response(412)
                if key in self.dav_locks and self.dav_mode != "duplicate":
                    return httpx.Response(423)
                token = f"<urn:uuid:{uuid.uuid4()}>"
                self.dav_locks[key] = token
                if self.dav_mode != "null-resource":
                    self.data.setdefault(key, b"")
                created = old is None and self.dav_mode not in ("empty-200", "null-resource")
                return httpx.Response(201 if created else 200, headers={"Lock-Token": token})
            if method == "PROPFIND":
                assert request.headers["Depth"] == "0"
                token = self.dav_locks[key][1:-1]
                return httpx.Response(207, content=(
                    '<d:multistatus xmlns:d="DAV:"><d:response><d:propstat><d:prop><d:lockdiscovery>'
                    '<d:activelock><d:lockscope><d:exclusive/></d:lockscope>'
                    f'<d:locktoken><d:href>{token}</d:href></d:locktoken></d:activelock>'
                    '</d:lockdiscovery></d:prop></d:propstat></d:response></d:multistatus>'
                ).encode())
            if method == "UNLOCK":
                if request.headers["lock-token"] != self.dav_locks.get(key):
                    return httpx.Response(409)
                del self.dav_locks[key]
                return httpx.Response(204)
            if "if" in request.headers and self.dav_mode != method:
                if request.headers["if"] != f"<{request.url}> ({self.dav_locks.get(key)})":
                    return httpx.Response(412)
            if method == "GET":
                if old is None:
                    return httpx.Response(404, headers={"Date": self.date})
                if self.ignore == "strong":
                    etag = "W/" + etag
                return httpx.Response(200, content=old, headers={"ETag": etag, "Date": self.date})
            for header in ("if-match", "if-none-match"):
                if header in request.headers and "authorization" in request.headers:
                    assert header in request.headers["authorization"].split("SignedHeaders=")[1].split(",")[0].split(";")
            if self.ignore != "create" and request.headers.get("if-none-match") == "*" and old is not None:
                return httpx.Response(412)
            if method == "DELETE" and self.delete_status and "if-match" in request.headers:
                return httpx.Response(self.delete_status)
            if self.ignore != method and "if-match" in request.headers and request.headers["if-match"] != etag:
                return httpx.Response(412)
            if method == "DELETE":
                self.data.pop(key, None)
                self.dav_locks.pop(key, None)
                return httpx.Response(204)
            assert method == "PUT"
            self.data[key] = request.content
            return httpx.Response(201)


@pytest.fixture(params=["webdav", "s3"])
def remote(request, monkeypatch):
    from moltskin.services.core import sync_storage

    server = ObjectStore()
    monkeypatch.setattr(sync_storage._ConditionalHTTPStorage, "_checked_until", {})
    stores = []
    for _ in range(2):
        if request.param == "webdav":
            storage = sync_storage.WebDAVStorage("https://dav.example.test", prefix="test")
        else:
            storage = sync_storage.S3SigV4Storage(
                endpoint="https://bucket.example.test", bucket="test", access_key="test", secret_key="test",
            )
        storage.close()
        storage._client = httpx.Client(transport=httpx.MockTransport(server))
        stores.append(storage)
    try:
        yield server, stores
    finally:
        for storage in stores:
            storage.close()


@pytest.mark.parametrize("unsupported", ["create", "PUT", "strong"])
def test_rejects_remote_storage_that_ignores_preconditions(remote, unsupported):
    from moltskin.services.core import sync_storage

    server, (a, _) = remote
    server.ignore = unsupported
    with pytest.raises(sync_storage.SyncStorageError):
        a.compare_and_swap("locks/test.lock", sync_storage.Snapshot(None), b"unsafe")
    assert server.data == {}


@pytest.mark.parametrize("status", [0, 400, 405, 501])
def test_release_without_conditional_delete_reuses_only_the_observed_marker(remote, monkeypatch, status):
    from moltskin.services.core import sync_storage, team_sync

    server, (a, b) = remote
    server.ignore = "DELETE"  # silently ignores If-Match unless status is set
    server.delete_status = status
    monkeypatch.setattr(team_sync, "get_device_id", lambda: "test")
    monkeypatch.setattr(team_sync, "_start_heartbeat", lambda *args: None)
    cfg = {"lease_ttl_sec": 30, "member_name": "team"}
    key = "locks/window.lock"
    first = team_sync._claim_lease(a, cfg, "window")["lock_token"]
    stale = a.read_versioned(key)
    assert a._protocol() == "etag-put"
    assert team_sync._release_lease(a, cfg, "window", first)["released"]
    marker = a.read_versioned(key)
    assert marker.lease_is_absent_or_released() and marker.etag and json.loads(marker.data)["released"] is True
    monkeypatch.setattr(b, "list_keys", lambda _: [key])
    assert team_sync.list_locks(b, cfg) == {}
    assert team_sync._release_lease(a, cfg, "window", first)["released"]
    second = team_sync._claim_lease(b, cfg, "window")["lock_token"]
    assert second != first
    assert not a.compare_and_swap(key, marker, b"belated")
    assert not a.compare_and_swap(key, stale, None)
    assert not team_sync._release_lease(a, cfg, "window", first, force=True)["released"]
    assert json.loads(a.get_bytes(key))["lock_token"] == second
    assert not any(path.endswith(".lock") and op == "DELETE" for path, op in server.operations)
    with pytest.raises(sync_storage.SyncStorageError):
        a.compare_and_swap("profiles/window/manifest.enc", stale, None)
    assert team_sync._release_lease(b, cfg, "window", second)["released"]
    assert a.read_versioned(key).etag != marker.etag
    assert not a.compare_and_swap(key, marker, b"delayed into the next generation")
    assert not any(k.endswith(".tmp") for k in server.data)


@pytest.mark.parametrize("status", [401, 403])
def test_probe_permission_errors_never_trigger_a_protocol_fallback(remote, status):
    from moltskin.services.core import sync_storage

    server, (a, _) = remote
    server.dav_mode = "exclusive"
    server.delete_status = status
    with pytest.raises(sync_storage.SyncStorageError, match=str(status)):
        a.check_conditions()
    assert not any(op == "LOCK" for _, op in server.operations)
    assert not server.data


def test_concurrent_probes_share_a_result_across_instances(remote, monkeypatch):
    from moltskin.services.core import sync_storage

    _, stores = remote
    started, finish = threading.Event(), threading.Event()
    calls = []

    def probe(self):
        calls.append(self)
        started.set()
        assert finish.wait(5)
        return "etag"

    monkeypatch.setattr(sync_storage._ConditionalHTTPStorage, "_probe_protocol", probe)
    with ThreadPoolExecutor(8) as pool:
        jobs = [pool.submit(stores[i % 2]._protocol) for i in range(8)]
        assert started.wait(5)
        finish.set()
        assert all(job.result(timeout=5) == "etag" for job in jobs)
    assert len(calls) == 1
    stores[0].check_conditions(refresh=True)
    assert len(calls) == 2


def test_transport_failure_does_not_choose_a_weaker_protocol_or_poison_cache(remote, monkeypatch):
    from moltskin.services.core import sync_storage

    server, (a, b) = remote
    server.dav_mode = "exclusive"
    method = a._object_request

    def interrupted(operation, *args, **kwargs):
        if operation == "GET":
            raise sync_storage.SyncStorageError("transport unavailable")
        return method(operation, *args, **kwargs)

    monkeypatch.setattr(a, "_object_request", interrupted)
    with pytest.raises(sync_storage.SyncStorageError, match="transport unavailable"):
        a.check_conditions()
    assert not any(op == "LOCK" for _, op in server.operations)
    assert b._protocol() == "etag"
    assert not server.data


def _contend(stores):
    key = "locks/test.lock"
    barrier = threading.Barrier(2)

    def compete(client):
        seen = client.read_versioned(key)
        barrier.wait(timeout=5)
        return client.compare_and_swap(key, seen, os.urandom(12), content_type="application/json")

    a, b = stores
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(compete, stores)) == [False, True]
        previous = a.read_versioned(key)
        assert previous.data
        assert sorted(pool.map(compete, stores)) == [False, True]
    assert not a.compare_and_swap(key, previous, None)
    assert not a.compare_and_swap(key, previous, b"obsolete")
    latest = b.read_versioned(key)
    assert latest.data != previous.data and latest.data
    assert b.compare_and_swap(key, latest, None)
    assert a.get_bytes(key) is None
    assert not a.compare_and_swap(key, latest, b"revived")


def test_same_version_has_a_single_winner_remote(remote):
    _, stores = remote
    _contend(stores)


def test_remote_lock_expiry_uses_storage_clock_even_if_desktop_is_years_ahead(remote, monkeypatch):
    from moltskin.services.core import team_sync

    server, (a, b) = remote
    monkeypatch.setattr(team_sync, "get_device_id", lambda: "test")
    monkeypatch.setattr(team_sync, "_start_heartbeat", lambda *args: None)
    cfg = {"lease_ttl_sec": 30, "member_name": "team"}
    token = team_sync._claim_lease(a, cfg, "clock")["lock_token"]
    server.date = "Mon, 01 Jan 2001 00:00:29 GMT"
    with pytest.raises(team_sync.TeamSyncError) as locked:
        team_sync._claim_lease(b, cfg, "clock")
    assert locked.value.code == "TEAM_PROFILE_LOCKED"
    team_sync._renew_lease(a, cfg, "clock", token)
    doc = json.loads(a.get_bytes("locks/clock.lock"))
    assert doc["heartbeat_at"].startswith("2001-01-01T00:00:29")
    server.date = "Mon, 01 Jan 2001 00:00:59 GMT"
    assert team_sync._claim_lease(b, cfg, "clock")["lock_token"] != token
    assert not team_sync._release_lease(a, cfg, "clock", token)["released"]


@pytest.mark.parametrize("mode", ["exclusive", "duplicate", "PUT", "DELETE"])
def test_webdav_weak_etag_needs_working_native_conditions(mode, monkeypatch):
    from moltskin.services.core import sync_storage

    server = ObjectStore()
    server.ignore = "strong"
    server.dav_mode = mode
    monkeypatch.setattr(sync_storage._ConditionalHTTPStorage, "_checked_until", {})
    stores = [sync_storage.WebDAVStorage("https://dav.example.test") for _ in range(2)]
    try:
        for store in stores:
            store.close()
            store._client = httpx.Client(transport=httpx.MockTransport(server))
        if mode == "exclusive":
            stores[0].check_conditions(refresh=True)
            _contend(stores)
        else:
            with pytest.raises(sync_storage.SyncStorageError):
                stores[0].check_conditions(refresh=True)
        assert not server.data and not server.dav_locks
    finally:
        for store in stores:
            store.close()


@pytest.mark.parametrize("mode", ["exclusive", "empty-200", "null-resource"])
def test_webdav_ignored_if_match_uses_verified_lock_and_accepts_server_placeholders(monkeypatch, mode):
    from moltskin.services.core import sync_storage

    server = ObjectStore()
    server.ignore = "PUT"
    server.dav_mode = mode
    monkeypatch.setattr(sync_storage._ConditionalHTTPStorage, "_checked_until", {})
    with sync_storage.WebDAVStorage("https://dav.example.test") as store:
        store.close()
        store._client = httpx.Client(transport=httpx.MockTransport(server))
        assert store._protocol() == "dav-lock"
        assert not server.data and not server.dav_locks
        key = "locks/test.lock"
        missing = sync_storage.Snapshot(None)
        assert store.compare_and_swap(key, missing, b"first")
        assert not store.compare_and_swap(key, missing, b"next")
        assert store.get_bytes(key) == b"first"
        original = store.read_versioned(key)
        assert store.compare_and_swap(key, original, None)
        assert not store.compare_and_swap(key, original, b"late renewal")
        assert not server.data and not server.dav_locks


def test_webdav_missing_path_rechecks_the_actual_owner_before_put(monkeypatch):
    from moltskin.services.core import sync_storage

    server = ObjectStore()
    server.dav_mode = "null-resource"
    with sync_storage.WebDAVStorage("https://dav.example.test") as store:
        store.close()
        store._client = httpx.Client(transport=httpx.MockTransport(server))
        key = "locks/test.lock"
        # Two LOCK responses succeeded but only the second token survived.
        server.dav_locks["/" + key] = "<urn:uuid:survivor>"
        monkeypatch.setattr(store, "_dav_lock", lambda _, **kw: ("<urn:uuid:loser>", False))
        assert not store._dav_swap(key, sync_storage.Snapshot(None), b"loser")
        assert ("/" + key, "PUT") not in server.operations
        assert server.dav_locks["/" + key] == "<urn:uuid:survivor>"


@pytest.mark.parametrize("href", ["/locks/", "/different/", None])
def test_webdav_concurrent_directory_creation_verifies_exact_collection(href):
    from moltskin.services.core import sync_storage

    def request(req):
        if req.method == "MKCOL" or href is None:
            return httpx.Response(403)
        assert req.method == "PROPFIND" and req.headers["Depth"] == "0"
        return httpx.Response(207, content=(
            f'<d:multistatus xmlns:d="DAV:"><d:response><d:href>{href}</d:href>'
            '<d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype>'
            '</d:prop></d:propstat></d:response></d:multistatus>'
        ).encode())

    with sync_storage.WebDAVStorage("https://dav.example.test") as store:
        store.close()
        store._client = httpx.Client(transport=httpx.MockTransport(request))
        if href == "/locks/":
            store._ensure_dirs("locks/test.lock")
            assert store._known_dirs == {"locks"}
        else:
            with pytest.raises(sync_storage.SyncStorageError, match="403"):
                store._ensure_dirs("locks/test.lock")
            assert not store._known_dirs


def test_same_version_has_a_single_winner_shared_folder(tmp_path):
    from moltskin.services.core.sync_storage import LocalFolderStorage

    stores = [LocalFolderStorage(tmp_path) for _ in range(2)]
    _contend(stores)
    assert stores[0].list_keys("locks") == []


def test_folder_unlocks_on_mismatch_and_write_error(tmp_path, monkeypatch):
    from moltskin.services.core import sync_storage

    storage = sync_storage.LocalFolderStorage(tmp_path)
    key = "locks/folder.lock"
    releases = []
    release = sync_storage.locks.release

    def record(handle):
        releases.append(handle.closed)
        release(handle)

    monkeypatch.setattr(sync_storage.locks, "release", record)
    assert not storage.compare_and_swap(key, sync_storage.Snapshot(b"stale"), b"ignored")

    def fail(*args, **kwargs):
        raise sync_storage.SyncStorageError("simulated failure")

    monkeypatch.setattr(storage, "put_bytes", fail)
    with pytest.raises(sync_storage.SyncStorageError, match="simulated failure"):
        storage.compare_and_swap(key, sync_storage.Snapshot(None), b"attempt")
    assert releases == [False, False]
    storage.delete(key)
    storage.delete(key)


@pytest.mark.parametrize("outcome", ["released", "changed", "stuck"])
def test_webdav_waits_for_one_short_lock_without_retargeting_writes(monkeypatch, outcome):
    from moltskin.services.core import sync_storage

    class Clock:
        now = 0.0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds

    clock = Clock()
    previous = sync_storage.Snapshot(b"original")
    attempts = []
    with sync_storage.WebDAVStorage("https://dav.example.test") as store:
        monkeypatch.setattr(sync_storage, "time", clock)
        monkeypatch.setattr(store, "_protocol", lambda: "dav-lock")

        def delayed_unlock(key, snapshot, data, content_type):
            assert snapshot == previous
            attempts.append(clock.now)
            if len(attempts) == 1:
                raise sync_storage._DavLockUnavailable("temporary server error")
            return outcome == "released" and clock.now >= store._DAV_LOCK_SECONDS

        def current(key):
            return b"successor" if outcome == "changed" else previous.data

        monkeypatch.setattr(store, "_dav_swap", delayed_unlock)
        monkeypatch.setattr(store, "get_bytes", current)
        if outcome == "stuck":
            with pytest.raises(sync_storage.SyncStorageError, match="写入锁"):
                store.compare_and_swap("lock", previous, b"update")
        else:
            assert store.compare_and_swap("lock", previous, b"update") == (outcome == "released")
        if outcome == "changed":
            assert len(attempts) == 1
        else:
            assert store._DAV_LOCK_SECONDS <= clock.now <= store._DAV_LOCK_SECONDS + 1
