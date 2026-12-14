"""Tests for OS-backed master key protection (macOS Keychain & Windows DPAPI) in secret_store."""

from __future__ import annotations

import base64
import sys

from cryptography.fernet import Fernet

from moltskin.services.core import config, secret_store


def test_file_backend_round_trip_and_backward_compat(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")

    ct = secret_store.encrypt("s3cr3t-proxy-pass")
    assert secret_store.is_encrypted(ct)
    assert secret_store.decrypt(ct) == "s3cr3t-proxy-pass"
    assert secret_store.key_storage_mode() == "file-0600"
    assert (tmp_path / secret_store.KEY_NAME).is_file()


def test_macos_keychain_backend_does_not_write_raw_key_to_data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "os")
    monkeypatch.setattr(sys, "platform", "darwin")

    store: dict[str, bytes] = {}

    def fake_write(account: str, key: bytes) -> bool:
        store[account] = key
        return True

    def fake_read(account: str) -> bytes | None:
        return store.get(account)

    monkeypatch.setattr(secret_store, "_macos_keychain_write", fake_write)
    monkeypatch.setattr(secret_store, "_macos_keychain_read", fake_read)

    ct = secret_store.encrypt("keychain-protected-secret")
    assert secret_store.decrypt(ct) == "keychain-protected-secret"
    assert secret_store.key_storage_mode() == "macos-keychain"
    assert not (tmp_path / secret_store.KEY_NAME).exists()
    ref_text = (tmp_path / secret_store.KEYCHAIN_REF_NAME).read_text(encoding="ascii")
    assert ref_text.startswith("keychain:moltskin-")
    assert store and next(iter(store.values())).decode("ascii") not in ref_text


def test_windows_dpapi_backend_stores_protected_blob(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "os")
    monkeypatch.setattr(sys, "platform", "win32")

    monkeypatch.setattr(secret_store, "_win_dpapi_protect", lambda b: b"DPAPI_HDR:" + b[::-1])
    monkeypatch.setattr(
        secret_store,
        "_win_dpapi_unprotect",
        lambda b: b[len(b"DPAPI_HDR:"):][::-1] if b.startswith(b"DPAPI_HDR:") else None,
    )

    ct = secret_store.encrypt("dpapi-protected-secret")
    assert secret_store.decrypt(ct) == "dpapi-protected-secret"
    assert secret_store.key_storage_mode() == "windows-dpapi"
    assert not (tmp_path / secret_store.KEY_NAME).exists()
    raw_blob = (tmp_path / secret_store.DPAPI_NAME).read_text(encoding="ascii").strip()
    assert raw_blob.startswith(secret_store.DPAPI_PREFIX)
    decoded = base64.b64decode(raw_blob[len(secret_store.DPAPI_PREFIX):])
    assert decoded.startswith(b"DPAPI_HDR:")


def test_legacy_plaintext_key_still_preferred_even_when_os_mode_available(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "auto")
    legacy_key = Fernet.generate_key()
    (tmp_path / secret_store.KEY_NAME).write_bytes(legacy_key)

    ct = secret_store.encrypt("legacy-value")
    assert secret_store.decrypt(ct, key=legacy_key) == "legacy-value"
    assert secret_store.key_storage_mode() == "file-0600"


def test_macos_keychain_missing_key_fails_closed_without_overwriting_ref(monkeypatch, tmp_path):
    """Issue #18: locked/missing Keychain entry must raise MasterKeyUnavailableError and NEVER generate a new key."""
    import pytest

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "os")
    monkeypatch.setattr(sys, "platform", "darwin")

    store: dict[str, bytes] = {}
    writes: list[tuple[str, bytes]] = []

    def fake_write(account: str, key: bytes) -> bool:
        writes.append((account, key))
        store[account] = key
        return True

    def fake_read(account: str) -> bytes | None:
        return store.get(account)

    monkeypatch.setattr(secret_store, "_macos_keychain_write", fake_write)
    monkeypatch.setattr(secret_store, "_macos_keychain_read", fake_read)

    original_ct = secret_store.encrypt("vault-password-123")
    ref_file = tmp_path / secret_store.KEYCHAIN_REF_NAME
    original_ref = ref_file.read_text(encoding="ascii")
    assert len(writes) == 1

    # Simulate locked/unavailable macOS Keychain or deleted entry.
    store.clear()

    with pytest.raises(secret_store.MasterKeyUnavailableError) as exc_info:
        secret_store.decrypt(original_ct)
    assert exc_info.value.reason == "keychain_missing"

    with pytest.raises(secret_store.MasterKeyUnavailableError):
        secret_store.encrypt("another-secret")

    # Keychain was NEVER overwritten and ref file stayed intact.
    assert len(writes) == 1
    assert ref_file.read_text(encoding="ascii") == original_ref
    assert not (tmp_path / secret_store.KEY_NAME).exists()

    health = secret_store.master_key_health()
    assert health["ok"] is False
    assert health["reason"] == "keychain_missing"


def test_windows_dpapi_unreadable_blob_fails_closed(monkeypatch, tmp_path):
    """Issue #18: DPAPI blob copied to another machine/account must fail closed and never overwrite proxy.key.dpapi."""
    import pytest

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "os")
    monkeypatch.setattr(sys, "platform", "win32")

    dpapi_file = tmp_path / secret_store.DPAPI_NAME
    dpapi_file.write_text(secret_store.DPAPI_PREFIX + base64.b64encode(b"foreign-host-blob").decode("ascii") + "\n")
    original_content = dpapi_file.read_text(encoding="ascii")

    monkeypatch.setattr(secret_store, "_win_dpapi_unprotect", lambda blob: None)
    monkeypatch.setattr(secret_store, "_win_dpapi_protect", lambda b: pytest.fail("must not overwrite dpapi key"))

    with pytest.raises(secret_store.MasterKeyUnavailableError) as exc_info:
        secret_store.encrypt("new-secret")
    assert exc_info.value.reason == "dpapi_unreadable"
    assert dpapi_file.read_text(encoding="ascii") == original_content


def test_missing_key_files_with_existing_db_or_cookie_ciphertexts_fails_closed(monkeypatch, tmp_path):
    """Issue #18: copying DB or portable cookie snapshots without key must fail closed unless explicitly reset."""
    import pytest
    from moltskin.services.core import cookies as cookie_store, db

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "moltskin.db")
    monkeypatch.setattr(config, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()

    # Encrypt a secret in SQLite, then remove the key file to simulate incomplete DATA_DIR migration.
    enc_pw = secret_store.encrypt("important-account-pw")
    with db.session() as conn:
        conn.execute(
            "INSERT INTO proxies(id,name,protocol,host,port,username,password,status,created_at,updated_at) "
            "VALUES ('px_1','p1','http','1.2.3.4',8080,'u',?,'unchecked',?,?)",
            (enc_pw, db.now(), db.now()),
        )
    secret_store.key_path().unlink()

    with pytest.raises(secret_store.MasterKeyUnavailableError) as exc_info:
        secret_store.encrypt("new-val")
    assert exc_info.value.reason == "existing_ciphertexts_without_key"
    assert not secret_store.key_path().exists()

    # Also test portable cookie snapshot with empty DB (remove DB, keep encrypted cookie snapshot).
    (tmp_path / "moltskin.db").unlink()
    snap_dir = tmp_path / "profiles" / "pf_demo"
    snap_dir.mkdir(parents=True)
    (snap_dir / cookie_store.CHROMIUM_PORTABLE_FILENAME).write_text(enc_pw, encoding="utf-8")

    with pytest.raises(secret_store.MasterKeyUnavailableError) as exc_info2:
        secret_store.encrypt("new-val")
    assert exc_info2.value.reason == "existing_ciphertexts_without_key"
    assert not secret_store.key_path().exists()

    # Explicit reset refuses without confirmation, and succeeds only with confirm_data_loss=True.
    with pytest.raises(ValueError, match="confirm_data_loss"):
        secret_store.reset_master_key(confirm_data_loss=False)
    res = secret_store.reset_master_key(confirm_data_loss=True)
    assert res["reset"] is True
    assert secret_store.master_key_health()["ok"] is True


def test_master_key_unavailable_returns_http_503_and_reset_api_requires_confirmation(data_dir, monkeypatch):
    from fastapi.testclient import TestClient
    from moltskin.services.core import db, main
    from moltskin.services.core.security import get_token

    db.init_db()
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "os")
    monkeypatch.setattr(sys, "platform", "darwin")
    (data_dir / secret_store.KEYCHAIN_REF_NAME).write_text("keychain:moltskin-missing\n", encoding="ascii")
    monkeypatch.setattr(secret_store, "_macos_keychain_read", lambda account: None)

    headers = {"Authorization": f"Bearer {get_token()}"}
    with TestClient(main.app, headers=headers) as client:
        st = client.get("/api/v1/security/key-status")
        assert st.status_code == 200
        assert st.json()["data"]["ok"] is False
        assert st.json()["data"]["reason"] == "keychain_missing"

        # Trying to save an encrypted proxy password fails closed with 503 MASTER_KEY_UNAVAILABLE.
        resp = client.post("/api/v1/proxies", json={
            "name": "p1", "host": "1.2.3.4", "port": 8080, "username": "u", "password": "secret",
        })
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "MASTER_KEY_UNAVAILABLE"

        # Reset endpoint requires explicit confirm_data_loss=true.
        deny = client.post("/api/v1/security/reset-key", json={"confirm_data_loss": False})
        assert deny.status_code == 400
        assert deny.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
