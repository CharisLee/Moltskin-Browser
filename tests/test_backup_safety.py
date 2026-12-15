"""Backup archives are untrusted input: validate before extracting."""

import io
import shutil
import sqlite3
import zipfile
from contextlib import closing

import pytest

from moltskin.services.core import backup, config, db


def make_database(path):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(db.SCHEMA)


def make_archive(database, extra=()):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.write(database, backup.DB_NAME)
        for name, data in extra:
            zf.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "member",
    [
        "../escaped.txt",
        "profiles/../../escaped.txt",
        "/tmp/escaped.txt",
        "..\\escaped.txt",
        "C:/escaped.txt",
        "profiles//escaped.txt",
    ],
)
def test_restore_rejects_members_outside_the_archive(data_dir, tmp_path, monkeypatch, member):
    db.init_db()
    source = tmp_path / "source.db"
    make_database(source)
    archive = make_archive(source, [(member, b"escaped")])
    workdir = tmp_path / "restore"
    monkeypatch.setattr(backup.tempfile, "mkdtemp", lambda *args, **kwargs: str(workdir))

    with pytest.raises(ValueError, match="备份包"):
        backup.restore(archive)

    assert not (tmp_path / "escaped.txt").exists()
    assert not config.DB_PATH.with_suffix(".db.bak").exists()
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] == 0


def test_restore_rejects_an_archive_over_the_uncompressed_limit(data_dir, tmp_path, monkeypatch):
    db.init_db()
    source = tmp_path / "source.db"
    make_database(source)
    archive = make_archive(source)
    monkeypatch.setattr(backup, "MAX_BACKUP_UNCOMPRESSED", 32)

    with pytest.raises(ValueError, match="超过大小限制"):
        backup.restore(archive)

    assert not config.DB_PATH.with_suffix(".db.bak").exists()


def test_restore_rejects_too_many_members(data_dir, tmp_path, monkeypatch):
    db.init_db()
    source = tmp_path / "source.db"
    make_database(source)
    archive = make_archive(source, [("extensions/a", b"a")])
    monkeypatch.setattr(backup, "MAX_BACKUP_MEMBERS", 1)

    with pytest.raises(ValueError, match="条目过多"):
        backup.restore(archive)

    assert not config.DB_PATH.with_suffix(".db.bak").exists()


def test_backup_skips_symlinks_outside_the_data_root(data_dir, tmp_path):
    db.init_db()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO profiles(id,name,engine,user_data_dir,status,created_at,updated_at) "
            "VALUES ('chrome_a','Chrome','chromium',?,'ready',?,?)",
            (str(config.profile_directory("chrome_a")), db.now(), db.now()),
        )
    base = config.profile_directory("chrome_a")
    (base / "Default" / "Local Storage").mkdir(parents=True)
    secret = tmp_path / "outside-secret"
    secret.write_text("do not archive")
    (base / "Default" / "Local Storage" / "leak").symlink_to(secret)
    extensions = config.DATA_DIR / "extensions" / "leak"
    extensions.mkdir(parents=True)
    (extensions / "leak").symlink_to(secret)

    archive = backup.create(include_profiles=True)
    try:
        with zipfile.ZipFile(archive) as zf:
            names = set(zf.namelist())
    finally:
        shutil.rmtree(archive.parent, ignore_errors=True)

    assert "profiles/chrome_a/Default/Local Storage/leak" not in names
    assert "extensions/leak/leak" not in names


def test_invalid_recycled_json_is_a_bad_backup(data_dir, tmp_path):
    db.init_db()
    source = tmp_path / "source.db"
    make_database(source)
    with closing(sqlite3.connect(source)) as conn, conn:
        conn.execute(
            "INSERT INTO trashed_profiles (id,name,engine,trashed_at,profile_json,sessions_json,extensions_json) "
            "VALUES (?,?,?,?,?,?,?)",
            ("recycled", "Saved", "chromium", db.now(), "{not json", "[]", "[]"),
        )
    archive = make_archive(source)

    with pytest.raises(ValueError, match="配置无效"):
        backup.restore(archive)

    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM trashed_profiles").fetchone()[0] == 0
    assert not config.DB_PATH.with_suffix(".db.bak").exists()


def test_db_rotating_pre_migrate_backups_and_fail_closed_on_corruption(data_dir):
    from fastapi.testclient import TestClient
    from moltskin.services.core import main
    from moltskin.services.core.security import get_token

    db.init_db()
    # Mutate DB 7 times across init_db() calls -> keeps 5 newest rotating healthy backups
    for i in range(7):
        with db.session() as conn:
            conn.execute(
                "INSERT INTO profiles(id,name,engine,user_data_dir,status,created_at,updated_at) "
                "VALUES (?,?, 'chromium', ?, 'ready', ?, ?)",
                (f"pf_rot_{i}", f"Rot-{i}", str(config.profile_directory(f"pf_rot_{i}")), db.now(), db.now()),
            )
        db.init_db()

    # Settle any post-insert init_db() side effects, then confirm an unchanged init_db() does not churn backups
    db.init_db()
    rotated = sorted(config.DB_PATH.parent.glob("moltskin.db.pre-migrate.*.bak"))
    assert len(rotated) == db.PRE_MIGRATE_BACKUP_KEEP

    before_names = [p.name for p in rotated]
    db.init_db()
    after_names = [p.name for p in sorted(config.DB_PATH.parent.glob("moltskin.db.pre-migrate.*.bak"))]
    assert after_names == before_names

    newest_bak = max(rotated, key=lambda p: (p.stat().st_mtime_ns, p.name))
    newest_bytes = newest_bak.read_bytes()

    # Corrupt live moltskin.db and verify init_db fails closed WITHOUT overwriting healthy backups
    config.DB_PATH.write_bytes(b"THIS IS CORRUPTED SQLITE GARBAGE" * 128)
    with pytest.raises(db.DatabaseCorruptionError) as exc_info:
        db.init_db()
    assert exc_info.value.healthy_backups
    assert str(newest_bak) in exc_info.value.healthy_backups
    assert newest_bak.read_bytes() == newest_bytes
    assert db.check_db_integrity(newest_bak)[0] is True

    # Diagnostic health status reports corruption + recommended healthy backup
    status = db.db_health_status()
    assert status["ok"] is False
    assert status["healthy_backup_count"] >= db.PRE_MIGRATE_BACKUP_KEEP
    assert status["recommended_backup"] in {
        str(newest_bak),
        str(config.DB_PATH.with_name(config.DB_PATH.name + ".pre-migrate.bak")),
    }

    # Restore from the recommended backup and verify admin /api/v1/security/db-status returns ok=True
    shutil.copy2(newest_bak, config.DB_PATH)
    db.init_db()
    with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Authorization": f"Bearer {get_token()}"}) as client:
        r = client.get("/api/v1/security/db-status")
        assert r.status_code == 200
        assert r.json()["data"]["ok"] is True
        assert r.json()["data"]["healthy_backup_count"] >= 1


def test_restore_commit_failure_rolls_back_db_extensions_and_profiles(data_dir, tmp_path, monkeypatch):
    db.init_db()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO profiles(id,name,engine,user_data_dir,status,created_at,updated_at) "
            "VALUES ('pf_live','Original Live','chromium',?,'ready',?,?)",
            (str(config.profile_directory("pf_live")), db.now(), db.now()),
        )
    live_ext = config.DATA_DIR / "extensions" / "demo" / "ext.js"
    live_ext.parent.mkdir(parents=True, exist_ok=True)
    live_ext.write_text("live-ext-v1", encoding="utf-8")

    live_prof = config.profile_directory("pf_live")
    live_ls = live_prof / "Default" / "Local Storage" / "leveldb" / "000001.log"
    live_ls.parent.mkdir(parents=True, exist_ok=True)
    live_ls.write_bytes(b"live-login-state")

    # Build a valid backup archive with updated DB, extension, and 2 profile files
    src_db = tmp_path / "incoming.db"
    make_database(src_db)
    with closing(sqlite3.connect(src_db)) as sconn, sconn:
        sconn.execute(
            "INSERT INTO profiles(id,name,engine,user_data_dir,status,created_at,updated_at) "
            "VALUES ('pf_live','From Backup','chromium',?,'ready',?,?)",
            (str(live_prof), db.now(), db.now()),
        )
    archive = make_archive(
        src_db,
        [
            ("extensions/demo/ext.js", b"backup-ext-v2"),
            ("profiles/pf_live/Default/Local Storage/leveldb/000001.log", b"backup-login-state"),
            ("profiles/pf_live/Default/IndexedDB/boom.log", b"trigger-disk-full"),
        ],
    )

    real_move = backup._atomic_move_file

    def fail_on_boom(src, dst):
        if dst.name == "boom.log":
            raise OSError(28, "No space left on device")
        return real_move(src, dst)

    monkeypatch.setattr(backup, "_atomic_move_file", fail_on_boom)
    with pytest.raises(backup.BackupRestoreError) as exc_info:
        backup.restore(archive)
    assert exc_info.value.rolled_back is True
    assert "commit_profile:pf_live" in exc_info.value.step

    # Every single live artifact must be rolled back intact
    with db.session() as conn:
        name = conn.execute("SELECT name FROM profiles WHERE id='pf_live'").fetchone()["name"]
    assert name == "Original Live"
    assert live_ext.read_text(encoding="utf-8") == "live-ext-v1"
    assert live_ls.read_bytes() == b"live-login-state"
    assert not (live_prof / "Default" / "IndexedDB" / "boom.log").exists()
    assert not list(config.DATA_DIR.glob(".restore-stage-*"))
    assert not list(config.DATA_DIR.glob(".restore-rollback-*"))
