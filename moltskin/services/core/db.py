"""SQLite 数据层（标准库 sqlite3，单内核 Moltskin Chromium）。"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable

from . import config

_INIT_DB_THREAD_LOCK = threading.RLock()

# SHA-256 of the retired starter values, keyed by the slot in the seeded profile ID.
_STARTER_TOTP_DIGESTS = {
    "01": "8be5d113c0871ce1a122d68a7dff940ab7b09ad8dfcfd9a85aa5c1acc026279e",
    "02": "815c3a93caaf7cbc9ac8ed6021be7406b223d0430b583f0a785564422b755e84",
    "03": "9e367822f85a52f630d3b9960506e52c55a2cd27b68672520b2a7115a69c232e",
    "04": "8d1478bb1b55dc665ed5df4586efc93a089539e0da78f9a0acdbb41aea0b6658",
    "05": "05204c4279b75b8390a2f2582e9feb9b19105bc2076fc8ec8baa112b241a5383",
    "07": "ac2670558485d46a702471b5b04b2f8c179b9224d66d5453c7f78e58ee90878d",
}

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS groups (
  id          TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  parent_id   TEXT REFERENCES groups(id) ON DELETE SET NULL,
  sort_order  INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_modules (
  profile_id  TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
  module      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS proxies (
  id              TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  protocol        TEXT NOT NULL CHECK (protocol IN ('http','https','socks5')),
  host            TEXT NOT NULL,
  port            INTEGER NOT NULL,
  username        TEXT,
  password        TEXT,
  exit_ip         TEXT,
  country         TEXT,
  timezone        TEXT,
  latitude        REAL,
  longitude       REAL,
  latency_ms      INTEGER,
  isp_org         TEXT,
  ip_type         TEXT,
  purity_score    INTEGER,
  usage_label     TEXT,
  status          TEXT NOT NULL DEFAULT 'unchecked',
  last_checked_at TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profiles (
  id               TEXT PRIMARY KEY,
  name             TEXT NOT NULL UNIQUE,
  group_id         TEXT REFERENCES groups(id) ON DELETE SET NULL,
  proxy_id         TEXT REFERENCES proxies(id) ON DELETE SET NULL,
  tags             TEXT NOT NULL DEFAULT '[]',
  remark           TEXT NOT NULL DEFAULT '',
  os               TEXT NOT NULL DEFAULT 'native',
  engine           TEXT NOT NULL DEFAULT 'chromium' CHECK (engine IN ('chromium')),
  chromium_version TEXT NOT NULL DEFAULT '',
  chromium_user_agent TEXT NOT NULL DEFAULT '',
  preview_platform TEXT NOT NULL DEFAULT '',
  preview_platform_version TEXT NOT NULL DEFAULT '',
  preview_architecture TEXT NOT NULL DEFAULT '',
  local_fonts      TEXT NOT NULL DEFAULT 'standard' CHECK (local_fonts IN ('standard','restricted')),
  media_capture    TEXT NOT NULL DEFAULT 'standard' CHECK (media_capture IN ('standard','blocked')),
  geolocation      TEXT NOT NULL DEFAULT 'standard' CHECK (geolocation IN ('standard','blocked','auto','custom')),
  geolocation_latitude REAL,
  geolocation_longitude REAL,
  geolocation_accuracy REAL NOT NULL DEFAULT 0,
  webrtc_policy    TEXT NOT NULL DEFAULT 'standard' CHECK (webrtc_policy IN ('standard','proxy','disabled')),
  hardware_reporting TEXT NOT NULL DEFAULT 'standard' CHECK (hardware_reporting IN ('standard','limited')),
  canvas_readback  TEXT NOT NULL DEFAULT 'standard' CHECK (canvas_readback IN ('standard','blocked')),
  webgl_debug_info TEXT NOT NULL DEFAULT 'standard' CHECK (webgl_debug_info IN ('standard','blocked')),
  chromium_js_heap_mb INTEGER NOT NULL DEFAULT 0,
  chromium_mute_audio INTEGER NOT NULL DEFAULT 0,
  chromium_renderer_limit INTEGER NOT NULL DEFAULT 0,
  chromium_hardware_concurrency INTEGER NOT NULL DEFAULT 0,
  chromium_device_memory INTEGER NOT NULL DEFAULT 0,
  browser_language TEXT NOT NULL DEFAULT '',
  browser_timezone TEXT NOT NULL DEFAULT '',
  locale_auto      INTEGER NOT NULL DEFAULT 1 CHECK (locale_auto IN (0,1)),
  browser_window_size TEXT NOT NULL DEFAULT '',
  chromium_screen TEXT NOT NULL DEFAULT '',
  chromium_platform TEXT NOT NULL DEFAULT '',
  chromium_webgl TEXT NOT NULL DEFAULT '',
  chromium_canvas_noise INTEGER NOT NULL DEFAULT 0 CHECK (chromium_canvas_noise IN (0,1)),
  chromium_audio_noise INTEGER NOT NULL DEFAULT 0 CHECK (chromium_audio_noise IN (0,1)),
  startup_page     TEXT NOT NULL DEFAULT 'default' CHECK (startup_page IN ('default','dashboard','blank','restore','custom')),
  startup_urls     TEXT NOT NULL DEFAULT '[]',
  block_images     INTEGER NOT NULL DEFAULT 0 CHECK (block_images IN (0,1)),
  social_platform  TEXT NOT NULL DEFAULT '',
  account_username TEXT NOT NULL DEFAULT '',
  account_password TEXT NOT NULL DEFAULT '',
  totp_secret      TEXT NOT NULL DEFAULT '',
  email_profile_id TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  email_otp_address TEXT NOT NULL DEFAULT '',
  email_oauth_enc  TEXT NOT NULL DEFAULT '',
  sms_phone        TEXT NOT NULL DEFAULT '',
  badge_text       TEXT NOT NULL DEFAULT '',
  badge_color      TEXT NOT NULL DEFAULT '',
  cookie_robot_warmed_at TEXT,
  pinned_resident  INTEGER NOT NULL DEFAULT 0 CHECK (pinned_resident IN (0,1)),
  hibernated_tabs  TEXT NOT NULL DEFAULT '[]',
  hibernated_at    TEXT,
  store_guard_enabled INTEGER NOT NULL DEFAULT 0 CHECK (store_guard_enabled IN (0,1)),
  bound_exit_ip    TEXT NOT NULL DEFAULT '',
  external_id      TEXT NOT NULL DEFAULT '',
  sort_order       INTEGER NOT NULL DEFAULT 0,
  browser_version  TEXT,
  fingerprint      TEXT NOT NULL DEFAULT '{}',
  user_data_dir    TEXT NOT NULL,
  headless         INTEGER NOT NULL DEFAULT 0,
  status           TEXT NOT NULL DEFAULT 'draft',
  last_session_id  TEXT,
  last_opened_at   TEXT,
  task_checked_at  TEXT,
  open_count       INTEGER NOT NULL DEFAULT 0,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_profiles_status ON profiles(status);
CREATE INDEX IF NOT EXISTS idx_profiles_group  ON profiles(group_id);
CREATE INDEX IF NOT EXISTS idx_profiles_proxy  ON profiles(proxy_id);

CREATE TABLE IF NOT EXISTS pending_profile_cleanups (
  id TEXT PRIMARY KEY,
  profile_id TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  directory TEXT NOT NULL,
  identity TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trashed_profiles (
  id              TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  engine          TEXT NOT NULL,
  trashed_at      TEXT NOT NULL,
  purge_started   INTEGER NOT NULL DEFAULT 0 CHECK (purge_started IN (0,1)),
  profile_json    TEXT NOT NULL,
  sessions_json   TEXT NOT NULL,
  extensions_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_preset_drafts (
  id          TEXT NOT NULL,
  os          TEXT NOT NULL,
  preset      TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  selection_id TEXT,
  PRIMARY KEY (id, os)
);

CREATE TABLE IF NOT EXISTS pending_cookie_imports (
  profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
  batch_id TEXT NOT NULL,
  row_num INTEGER NOT NULL,
  external_id TEXT NOT NULL,
  source_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (batch_id, row_num)
);

CREATE TABLE IF NOT EXISTS sessions (
  id            TEXT PRIMARY KEY,
  profile_id    TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
  browser_version TEXT,
  pid           INTEGER,
  state         TEXT NOT NULL,
  error_code    TEXT,
  error_message TEXT,
  started_at    TEXT NOT NULL,
  ended_at      TEXT
);

CREATE INDEX IF NOT EXISTS idx_sessions_profile ON sessions(profile_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_state   ON sessions(state);

-- Local recovery hints only. A hash ties a lease to one launch without
-- copying the bearer token or proxy credentials into session history.
CREATE TABLE IF NOT EXISTS session_runtime (
  session_id    TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
  owner_pid     INTEGER NOT NULL,
  lease_hash    TEXT NOT NULL DEFAULT '',
  bridge_port   INTEGER NOT NULL DEFAULT 0,
  proxy_hash    TEXT NOT NULL DEFAULT '',
  snapshot_pending INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS logs (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  actor      TEXT,
  action     TEXT NOT NULL,
  target_id  TEXT,
  detail     TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_logs_created ON logs(created_at DESC);

CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extensions (
  id          TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  version     TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  filename    TEXT NOT NULL DEFAULT '',
  size        INTEGER NOT NULL DEFAULT 0,
  enabled     INTEGER NOT NULL DEFAULT 1,
  created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_extensions (
  profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
  ext_id     TEXT NOT NULL REFERENCES extensions(id) ON DELETE CASCADE,
  PRIMARY KEY (profile_id, ext_id)
);

CREATE TABLE IF NOT EXISTS schedules (
  id               TEXT PRIMARY KEY,
  name             TEXT NOT NULL,
  action           TEXT NOT NULL CHECK (action IN ('launch','stop','hibernate','warmup','social_warmup','custom_flow','ai_agent','proxy_check')),
  mode             TEXT NOT NULL DEFAULT 'daily',
  interval_minutes INTEGER NOT NULL DEFAULT 60,
  warmup_preset    TEXT NOT NULL DEFAULT 'social_global',
  time_of_day      TEXT NOT NULL,
  weekdays         TEXT NOT NULL DEFAULT '[1,2,3,4,5,6,7]',
  target_type      TEXT NOT NULL DEFAULT 'all',
  target_ids       TEXT NOT NULL DEFAULT '[]',
  task_config      TEXT NOT NULL DEFAULT '{}',
  permissions      TEXT NOT NULL DEFAULT '{}',
  enabled          INTEGER NOT NULL DEFAULT 1,
  last_run_at      TEXT,
  last_result      TEXT,
  version          INTEGER NOT NULL DEFAULT 1,
  run_owner        INTEGER NOT NULL DEFAULT 0,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookmarks (
  id          TEXT PRIMARY KEY,
  title       TEXT NOT NULL,
  url         TEXT NOT NULL,
  folder      TEXT NOT NULL DEFAULT '',
  group_id    TEXT REFERENCES groups(id) ON DELETE CASCADE,
  sort_order  INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bookmarks_group ON bookmarks(group_id, sort_order);

CREATE TABLE IF NOT EXISTS ai_web_guards (
  profile_id     TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
  platform       TEXT NOT NULL DEFAULT 'chatgpt',
  fp_mode        TEXT NOT NULL DEFAULT 'pure_native' CHECK (fp_mode IN ('pure_native','isolated_persona')),
  ip_lock        INTEGER NOT NULL DEFAULT 0 CHECK (ip_lock IN (0,1)),
  locked_exit_ip TEXT NOT NULL DEFAULT '',
  hardware_label TEXT NOT NULL DEFAULT '',
  updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_window_memories (
  profile_id     TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
  persona        TEXT NOT NULL DEFAULT '',
  sop_playbook   TEXT NOT NULL DEFAULT '',
  sop_updated_at TEXT NOT NULL DEFAULT '',
  sop_runs_since INTEGER NOT NULL DEFAULT 0,
  facts_json     TEXT NOT NULL DEFAULT '[]',
  recent_json    TEXT NOT NULL DEFAULT '[]',
  last_url       TEXT NOT NULL DEFAULT '',
  updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_threads (
  id              TEXT PRIMARY KEY,
  title           TEXT NOT NULL DEFAULT '新对话',
  title_custom    INTEGER NOT NULL DEFAULT 0 CHECK (title_custom IN (0,1)),
  pinned          INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0,1)),
  scope_profiles  TEXT NOT NULL DEFAULT '[]',
  messages_json   TEXT NOT NULL DEFAULT '[]',
  ui_events_json  TEXT NOT NULL DEFAULT '[]',
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS ops_calendar_tasks (
  id                 TEXT PRIMARY KEY,
  domain             TEXT NOT NULL DEFAULT 'social' CHECK (domain IN ('social','ecommerce','scraper')),
  profile_id         TEXT REFERENCES profiles(id) ON DELETE CASCADE,
  platform           TEXT NOT NULL DEFAULT '',
  task_type          TEXT NOT NULL CHECK (task_type IN ('post','warmup','inspect','interact')),
  title              TEXT NOT NULL,
  content_body       TEXT NOT NULL DEFAULT '',
  media_urls         TEXT NOT NULL DEFAULT '[]',
  target_url         TEXT NOT NULL DEFAULT '',
  scheduled_at       TEXT NOT NULL,
  timezone           TEXT NOT NULL DEFAULT '',
  jitter_minutes     INTEGER NOT NULL DEFAULT 10,
  slice_duration_min INTEGER NOT NULL DEFAULT 8,
  swap_out_after     INTEGER NOT NULL DEFAULT 1 CHECK (swap_out_after IN (0,1)),
  publish_mode       TEXT NOT NULL DEFAULT 'auto' CHECK (publish_mode IN ('auto','draft')),
  status             TEXT NOT NULL DEFAULT 'scheduled'
                       CHECK (status IN ('draft','pending_approval','scheduled','running','completed','failed','cancelled')),
  last_run_at        TEXT,
  result_summary     TEXT NOT NULL DEFAULT '',
  evidence_screenshot TEXT NOT NULL DEFAULT '',
  version            INTEGER NOT NULL DEFAULT 1,
  run_owner          INTEGER NOT NULL DEFAULT 0,
  review_required    INTEGER NOT NULL DEFAULT 0,
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ops_cal_sched ON ops_calendar_tasks(domain, scheduled_at);
CREATE INDEX IF NOT EXISTS idx_ops_cal_status ON ops_calendar_tasks(status, scheduled_at);
CREATE INDEX IF NOT EXISTS idx_ops_cal_profile ON ops_calendar_tasks(profile_id);

CREATE TABLE IF NOT EXISTS social_account_snapshots (
  id               TEXT PRIMARY KEY,
  profile_id       TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
  platform         TEXT NOT NULL DEFAULT '',
  handle           TEXT NOT NULL DEFAULT '',
  followers        INTEGER NOT NULL DEFAULT 0,
  followers_delta  INTEGER NOT NULL DEFAULT 0,
  following        INTEGER NOT NULL DEFAULT 0,
  posts_count      INTEGER NOT NULL DEFAULT 0,
  views_7d         INTEGER NOT NULL DEFAULT 0,
  likes_7d         INTEGER NOT NULL DEFAULT 0,
  comments_7d      INTEGER NOT NULL DEFAULT 0,
  shares_7d        INTEGER NOT NULL DEFAULT 0,
  engagement_rate  REAL NOT NULL DEFAULT 0.0,
  zero_view_streak INTEGER NOT NULL DEFAULT 0,
  health_status    TEXT NOT NULL DEFAULT 'healthy'
                     CHECK (health_status IN ('healthy','warning','shadowban_risk','auth_expired','proxy_issue')),
  health_notes     TEXT NOT NULL DEFAULT '[]',
  source           TEXT NOT NULL DEFAULT 'auto',
  captured_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_social_snap_prof ON social_account_snapshots(profile_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS social_competitors (
  id                 TEXT PRIMARY KEY,
  platform           TEXT NOT NULL,
  handle             TEXT NOT NULL,
  display_name       TEXT NOT NULL DEFAULT '',
  profile_url        TEXT NOT NULL DEFAULT '',
  scout_profile_id   TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  category           TEXT NOT NULL DEFAULT '',
  followers          INTEGER NOT NULL DEFAULT 0,
  followers_delta    INTEGER NOT NULL DEFAULT 0,
  posts_per_week     REAL NOT NULL DEFAULT 0.0,
  avg_views          INTEGER NOT NULL DEFAULT 0,
  engagement_rate    REAL NOT NULL DEFAULT 0.0,
  viral_alert        INTEGER NOT NULL DEFAULT 0 CHECK (viral_alert IN (0,1)),
  latest_viral_title TEXT NOT NULL DEFAULT '',
  latest_viral_views INTEGER NOT NULL DEFAULT 0,
  latest_viral_url   TEXT NOT NULL DEFAULT '',
  last_checked_at    TEXT,
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_social_comp_plat ON social_competitors(platform, viral_alert DESC);

CREATE TABLE IF NOT EXISTS social_signals (
  id                 TEXT PRIMARY KEY,
  platform           TEXT NOT NULL,
  profile_id         TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  signal_type        TEXT NOT NULL DEFAULT 'lead'
                       CHECK (signal_type IN ('lead','mention','comment','competitor_viral','negative_alert')),
  sentiment          TEXT NOT NULL DEFAULT 'positive'
                       CHECK (sentiment IN ('high_intent','positive','neutral','negative')),
  author_handle      TEXT NOT NULL DEFAULT '',
  keyword_matched    TEXT NOT NULL DEFAULT '',
  content            TEXT NOT NULL,
  source_url         TEXT NOT NULL DEFAULT '',
  ai_suggested_reply TEXT NOT NULL DEFAULT '',
  status             TEXT NOT NULL DEFAULT 'unread'
                       CHECK (status IN ('unread','replied','followed_up','archived')),
  captured_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_social_sig_status ON social_signals(status, captured_at DESC);

CREATE TABLE IF NOT EXISTS social_warmup_plans (
  id                TEXT PRIMARY KEY,
  profile_id        TEXT NOT NULL UNIQUE REFERENCES profiles(id) ON DELETE CASCADE,
  platform          TEXT NOT NULL DEFAULT 'TikTok',
  template_key      TEXT NOT NULL DEFAULT 'tiktok_7d',
  total_days        INTEGER NOT NULL DEFAULT 7,
  current_day       INTEGER NOT NULL DEFAULT 1,
  stage             TEXT NOT NULL DEFAULT 'cold_start'
                      CHECK (stage IN ('cold_start','engagement_build','post_ready','graduated')),
  post_lock         INTEGER NOT NULL DEFAULT 1 CHECK (post_lock IN (0,1)),
  niche_keywords    TEXT NOT NULL DEFAULT '',
  daily_minutes     INTEGER NOT NULL DEFAULT 10,
  trust_score       INTEGER NOT NULL DEFAULT 25,
  progress_note     TEXT NOT NULL DEFAULT '',
  runs_completed    INTEGER NOT NULL DEFAULT 0,
  last_run_at       TEXT,
  status            TEXT NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active','paused','completed')),
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_social_warmup_status ON social_warmup_plans(status, stage);

CREATE TABLE IF NOT EXISTS social_warmup_templates (
  key              TEXT PRIMARY KEY,
  label            TEXT NOT NULL,
  platform         TEXT NOT NULL DEFAULT 'Web',
  icon             TEXT NOT NULL DEFAULT 'custom',
  summary          TEXT NOT NULL DEFAULT '',
  target_urls      TEXT NOT NULL DEFAULT '[]',
  default_keywords TEXT NOT NULL DEFAULT '',
  total_days       INTEGER NOT NULL DEFAULT 7,
  cold_start_days  INTEGER NOT NULL DEFAULT 3,
  default_minutes  INTEGER NOT NULL DEFAULT 10,
  scroll_steps     INTEGER NOT NULL DEFAULT 3,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scraper_jobs (
  id                   TEXT PRIMARY KEY,
  name                 TEXT NOT NULL,
  template_key         TEXT NOT NULL DEFAULT 'kol_contact',
  schema_fields        TEXT NOT NULL DEFAULT '[]',
  target_urls          TEXT NOT NULL DEFAULT '[]',
  pool_profile_ids     TEXT NOT NULL DEFAULT '[]',
  max_parallel_windows INTEGER NOT NULL DEFAULT 2,
  rotate_every_n_urls  INTEGER NOT NULL DEFAULT 10,
  scroll_rounds        INTEGER NOT NULL DEFAULT 2,
  swap_out_after       INTEGER NOT NULL DEFAULT 1 CHECK (swap_out_after IN (0,1)),
  webhook_url          TEXT NOT NULL DEFAULT '',
  options_json         TEXT NOT NULL DEFAULT '{}',
  status               TEXT NOT NULL DEFAULT 'ready'
                         CHECK (status IN ('ready','running','paused_cooldown','completed','failed')),
  progress_done        INTEGER NOT NULL DEFAULT 0,
  progress_total       INTEGER NOT NULL DEFAULT 0,
  cooldown_reason      TEXT NOT NULL DEFAULT '',
  last_run_at          TEXT,
  created_at           TEXT NOT NULL,
  updated_at           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scraper_jobs_status ON scraper_jobs(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS scraper_records (
  id                 TEXT PRIMARY KEY,
  job_id             TEXT NOT NULL REFERENCES scraper_jobs(id) ON DELETE CASCADE,
  source_url         TEXT NOT NULL,
  profile_id         TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  data_json          TEXT NOT NULL DEFAULT '{}',
  exported_to_social INTEGER NOT NULL DEFAULT 0 CHECK (exported_to_social IN (0,1)),
  captured_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scraper_rec_job ON scraper_records(job_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS ecommerce_stores (
  id                  TEXT PRIMARY KEY,
  profile_id          TEXT NOT NULL UNIQUE REFERENCES profiles(id) ON DELETE CASCADE,
  platform            TEXT NOT NULL DEFAULT 'TikTok Shop',
  store_name          TEXT NOT NULL,
  seller_url          TEXT NOT NULL DEFAULT '',
  region              TEXT NOT NULL DEFAULT 'US',
  account_health_score REAL NOT NULL DEFAULT 100.0,
  health_status       TEXT NOT NULL DEFAULT 'healthy'
                        CHECK (health_status IN ('healthy','ip_conflict','risk_warning','urgent_action')),
  orders_today        INTEGER NOT NULL DEFAULT 0,
  gmv_today           REAL NOT NULL DEFAULT 0.0,
  pending_payout      REAL NOT NULL DEFAULT 0.0,
  return_rate         REAL NOT NULL DEFAULT 0.0,
  acos                REAL NOT NULL DEFAULT 0.0,
  unshipped_urgent    INTEGER NOT NULL DEFAULT 0,
  low_stock_skus      INTEGER NOT NULL DEFAULT 0,
  negative_reviews_7d INTEGER NOT NULL DEFAULT 0,
  unread_tickets      INTEGER NOT NULL DEFAULT 0,
  guard_notes         TEXT NOT NULL DEFAULT '[]',
  last_patrol_at      TEXT,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ecom_stores_plat ON ecommerce_stores(platform, health_status);

CREATE TABLE IF NOT EXISTS ecommerce_listing_monitors (
  id               TEXT PRIMARY KEY,
  platform         TEXT NOT NULL DEFAULT 'Amazon',
  sku_or_asin      TEXT NOT NULL,
  product_title    TEXT NOT NULL,
  product_url      TEXT NOT NULL DEFAULT '',
  scout_profile_id TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  our_price        REAL NOT NULL DEFAULT 0.0,
  buybox_price     REAL NOT NULL DEFAULT 0.0,
  seller_count     INTEGER NOT NULL DEFAULT 1,
  hijack_alert     INTEGER NOT NULL DEFAULT 0 CHECK (hijack_alert IN (0,1)),
  hijacker_names   TEXT NOT NULL DEFAULT '',
  bsr_rank         INTEGER NOT NULL DEFAULT 0,
  rating           REAL NOT NULL DEFAULT 5.0,
  review_count     INTEGER NOT NULL DEFAULT 0,
  last_checked_at  TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ecom_listings_alert ON ecommerce_listing_monitors(hijack_alert DESC, updated_at DESC);

CREATE TABLE IF NOT EXISTS ecommerce_profit_models (
  id                  TEXT PRIMARY KEY,
  sku_name            TEXT NOT NULL,
  platform            TEXT NOT NULL DEFAULT 'Amazon',
  currency            TEXT NOT NULL DEFAULT 'USD',
  fx_rate             REAL NOT NULL DEFAULT 7.20,
  sale_price          REAL NOT NULL DEFAULT 0.0,
  cogs_cny            REAL NOT NULL DEFAULT 0.0,
  first_leg_cny       REAL NOT NULL DEFAULT 0.0,
  fulfillment_fee     REAL NOT NULL DEFAULT 0.0,
  platform_fee_pct    REAL NOT NULL DEFAULT 15.0,
  affiliate_or_ad_pct REAL NOT NULL DEFAULT 12.0,
  return_rate_pct     REAL NOT NULL DEFAULT 4.0,
  other_cost          REAL NOT NULL DEFAULT 0.0,
  net_profit_usd      REAL NOT NULL DEFAULT 0.0,
  margin_pct          REAL NOT NULL DEFAULT 0.0,
  roi_pct             REAL NOT NULL DEFAULT 0.0,
  breakeven_price     REAL NOT NULL DEFAULT 0.0,
  breakeven_roas      REAL NOT NULL DEFAULT 0.0,
  stage               TEXT NOT NULL DEFAULT 'evaluating'
                        CHECK (stage IN ('evaluating','sampling','launched','dropped')),
  notes               TEXT NOT NULL DEFAULT '',
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ecom_profit_stage ON ecommerce_profit_models(stage, updated_at DESC);

CREATE TABLE IF NOT EXISTS ecommerce_voc_tickets (
  id              TEXT PRIMARY KEY,
  profile_id      TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  store_name      TEXT NOT NULL DEFAULT '',
  platform        TEXT NOT NULL DEFAULT 'Amazon',
  ticket_type     TEXT NOT NULL DEFAULT 'negative_review'
                    CHECK (ticket_type IN ('negative_review','buyer_message','return_dispute','policy_warning')),
  severity        TEXT NOT NULL DEFAULT 'high'
                    CHECK (severity IN ('urgent_sla','high','normal')),
  order_or_asin   TEXT NOT NULL DEFAULT '',
  buyer_handle    TEXT NOT NULL DEFAULT '',
  rating          INTEGER NOT NULL DEFAULT 1,
  content         TEXT NOT NULL,
  compliant_reply TEXT NOT NULL DEFAULT '',
  sla_due_at      TEXT,
  status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','replied','resolved')),
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ecom_voc_status ON ecommerce_voc_tickets(status, severity, created_at DESC);

CREATE TABLE IF NOT EXISTS ecommerce_affiliate_seeds (
  id                 TEXT PRIMARY KEY,
  store_profile_id   TEXT REFERENCES profiles(id) ON DELETE SET NULL,
  platform           TEXT NOT NULL DEFAULT 'TikTok Shop',
  creator_handle     TEXT NOT NULL,
  product_sku        TEXT NOT NULL,
  commission_pct     REAL NOT NULL DEFAULT 15.0,
  sample_tracking_no TEXT NOT NULL DEFAULT '',
  stage              TEXT NOT NULL DEFAULT 'outreach'
                       CHECK (stage IN ('outreach','shipped','delivered','posted','converting')),
  video_url          TEXT NOT NULL DEFAULT '',
  orders_driven      INTEGER NOT NULL DEFAULT 0,
  gmv_driven         REAL NOT NULL DEFAULT 0.0,
  notes              TEXT NOT NULL DEFAULT '',
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ecom_aff_stage ON ecommerce_affiliate_seeds(stage, updated_at DESC);

CREATE TABLE IF NOT EXISTS sms_inbox_messages (
  id          TEXT PRIMARY KEY,
  phone       TEXT NOT NULL,
  phone_norm  TEXT NOT NULL,
  sender      TEXT NOT NULL DEFAULT '',
  body        TEXT NOT NULL,
  code        TEXT NOT NULL DEFAULT '',
  source      TEXT NOT NULL DEFAULT 'webhook',
  received_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sms_inbox_phone ON sms_inbox_messages(phone_norm, received_at DESC);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def today_start_utc() -> str:
    """本地“今天 0 点”对应的 UTC 时间。"""
    local_midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return local_midnight.astimezone(timezone.utc).isoformat()


def count_launches_since(conn: sqlite3.Connection, since: str) -> int:
    """Trashing an environment must not reset today's launch usage."""
    return conn.execute(
        "SELECT (SELECT COUNT(*) FROM sessions WHERE started_at >= ?) + "
        "(SELECT COUNT(*) FROM trashed_profiles t, json_each(t.sessions_json) h "
        "WHERE t.trashed_at >= ? AND json_extract(h.value, '$.started_at') >= ?)",
        (since, since, since),
    ).fetchone()[0]


def valid_archived_sessions(sessions: Any, profile_id: str) -> bool:
    return isinstance(sessions, list) and all(
        isinstance(session, dict) and session.get("profile_id") == profile_id
        and session.get("state") in ("stopped", "crashed", "failed", "killed")
        for session in sessions
    )


def local_date(iso: str | None):
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso).astimezone().date()
    except ValueError:
        return None


def connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def session():
    """自动提交/回滚并关闭连接。"""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


PRE_MIGRATE_BACKUP_KEEP = 5


class DatabaseCorruptionError(RuntimeError):
    """Raised when SQLite integrity_check fails on an existing database at startup."""

    def __init__(self, db_path: str, detail: str, healthy_backups: list[str] | None = None):
        self.db_path = db_path
        self.detail = detail
        self.healthy_backups = list(healthy_backups or [])
        if self.healthy_backups:
            msg = (
                f"检测到数据库损坏（{db_path}）：{detail}。"
                f"已阻止覆盖历史备份。可从最近完好备份恢复：{self.healthy_backups[0]}"
                f"（共 {len(self.healthy_backups)} 份完好备份）"
            )
        else:
            msg = (
                f"检测到数据库损坏（{db_path}）：{detail}。"
                "当前未找到可用的自动预迁移备份，请通过「备份与恢复」从最近归档恢复。"
            )
        super().__init__(msg)


_log = logging.getLogger(__name__)
_MIGRATION_REVISION = "2026-12-17-email-oauth-otp"
_SCHEMA_SIGNATURE_KEY = "_db_schema_signature"


class DatabaseBackupError(RuntimeError):
    """Raised when a required pre-migration SQLite backup cannot be created or verified."""

    def __init__(self, db_path: str, detail: str, healthy_backups: list[str] | None = None):
        self.db_path = db_path
        self.detail = detail
        self.healthy_backups = list(healthy_backups or [])
        msg = f"数据库升级前无法创建有效恢复点（{db_path}）：{detail}。已中止迁移，原数据库未被修改。"
        super().__init__(msg)


def _current_schema_signature() -> str:
    return hashlib.sha256(f"{SCHEMA}\n--rev:{_MIGRATION_REVISION}".encode("utf-8")).hexdigest()[:24]


@functools.lru_cache(maxsize=1)
def _expected_schema_columns() -> dict[str, frozenset[str]]:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        tables: dict[str, frozenset[str]] = {}
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            name = str(row["name"])
            cols = frozenset(str(c["name"]) for c in conn.execute(f'PRAGMA table_info("{name}")'))
            tables[name] = cols
        return tables
    finally:
        conn.close()


# The predicate used to detect each repair must also be the one used to apply it.
_PROFILE_REPAIRS = (
    ("chromium_hardware_concurrency", 10, "chromium_webgl LIKE 'Apple M1 Pro|%' AND chromium_hardware_concurrency = 12"),
    ("chromium_hardware_concurrency", 8, "chromium_webgl LIKE 'Apple M3|%' AND chromium_hardware_concurrency = 12"),
    ("chromium_screen", "2560x1440x24@2", "chromium_platform LIKE 'macos:%' AND chromium_screen = '2560x1440x24@1.25'"),
)
_EXTERNAL_INDEX = "CREATE UNIQUE INDEX idx_profiles_external_id ON profiles(external_id) WHERE external_id != ''"


def _external_index_ok(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_profiles_external_id'").fetchone()
    return bool(row and "".join((row[0] or "").lower().split()) == "".join(_EXTERNAL_INDEX.lower().split()))


def _external_id_conflicts(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT external_id, COUNT(*) AS count FROM profiles WHERE external_id != '' "
        "GROUP BY external_id HAVING COUNT(*) > 1 ORDER BY external_id"
    )]


def _needs_repair(conn: sqlite3.Connection) -> bool:
    if not _external_index_ok(conn):
        guarded = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' "
            "AND name IN ('guard_profile_ext_insert','guard_profile_ext_update')"
        ).fetchone()[0] == 2
        if not guarded or not _external_id_conflicts(conn):
            return True
    where = " OR ".join(f"({predicate})" for _, _, predicate in _PROFILE_REPAIRS)
    return conn.execute(f"SELECT 1 FROM profiles WHERE {where} LIMIT 1").fetchone() is not None


def _repair_profiles(conn: sqlite3.Connection) -> None:
    """After a verified backup, repair reversible legacy data without merging profiles."""
    if not _external_index_ok(conn):
        conflicts = _external_id_conflicts(conn)
        if conflicts:
            # Keep existing duplicate rows editable. Prevent new collisions until the
            # operator has resolved the original ones and we can build the index.
            _log.warning("检测到 %d 组重复外部编号，已保留原窗口。请在数据库健康检查中核对冲突。", len(conflicts))
            for suffix, event, exclude in (("insert", "INSERT", ""), ("update", "UPDATE OF external_id", "AND id != OLD.id")):
                conn.execute(
                    f"CREATE TRIGGER IF NOT EXISTS guard_profile_ext_{suffix} BEFORE {event} ON profiles "
                    "WHEN NEW.external_id != '' "
                    + ("AND NEW.external_id != OLD.external_id " if suffix == "update" else "") +
                    f"AND EXISTS(SELECT 1 FROM profiles WHERE external_id=NEW.external_id {exclude}) "
                    "BEGIN SELECT RAISE(ABORT, 'duplicate profiles.external_id'); END"
                )
        else:
            conn.execute("DROP INDEX IF EXISTS idx_profiles_external_id")
            conn.execute(_EXTERNAL_INDEX)
            conn.execute("DROP TRIGGER IF EXISTS guard_profile_ext_insert")
            conn.execute("DROP TRIGGER IF EXISTS guard_profile_ext_update")
    for column, value, predicate in _PROFILE_REPAIRS:
        conn.execute(f"UPDATE profiles SET {column}=? WHERE {predicate}", (value,))


def _inspect_db_state(db_path: Path) -> str:
    """Classify structure and recurring data repairs separately without mutating the DB."""
    if not db_path.is_file():
        return "new"
    if db_path.stat().st_size == 0:
        return "new" if not _has_prior_data_evidence(db_path) else "needs_migration"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if user_ver < 1:
            return "needs_migration"
        existing_tables = {
            str(r["name"])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        }
        if "settings" not in existing_tables:
            return "needs_migration"
        sig_row = conn.execute("SELECT value FROM settings WHERE key = ?", (_SCHEMA_SIGNATURE_KEY,)).fetchone()
        if sig_row is None or json.loads(sig_row["value"]) != _current_schema_signature():
            return "needs_migration"
        for tbl, expected_cols in _expected_schema_columns().items():
            if tbl not in existing_tables:
                return "needs_migration"
            actual_cols = {str(c["name"]) for c in conn.execute(f'PRAGMA table_info("{tbl}")')}
            if not expected_cols.issubset(actual_cols):
                return "needs_migration"
        if conn.execute("SELECT 1 FROM profiles WHERE engine != 'chromium' LIMIT 1").fetchone():
            return "needs_migration"
        if "trashed_profiles" in existing_tables and conn.execute(
            "SELECT 1 FROM trashed_profiles WHERE engine != 'chromium' LIMIT 1"
        ).fetchone():
            return "needs_migration"
        from .secret_store import is_encrypted

        for row in conn.execute("SELECT password FROM proxies WHERE password IS NOT NULL AND password != ''"):
            if not is_encrypted(row["password"]):
                return "needs_migration"
        for col in ("account_password", "totp_secret", "email_oauth_enc"):
            for row in conn.execute(f"SELECT {col} AS val FROM profiles WHERE {col} IS NOT NULL AND {col} != ''"):
                if not is_encrypted(row["val"]):
                    return "needs_migration"
        return "needs_repair" if _needs_repair(conn) else "up_to_date"
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return "needs_migration"
    finally:
        if conn is not None:
            conn.close()


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _has_prior_data_evidence(db_path: Path) -> bool:
    """Return True when sibling pre-migrate backups or existing profile folders suggest prior data."""
    if list_pre_migrate_backups(db_path, verify=False):
        return True
    profiles_dir = db_path.parent / "profiles"
    try:
        if profiles_dir.is_dir() and not profiles_dir.is_symlink():
            return any(p.is_dir() and not p.name.startswith(".") for p in profiles_dir.iterdir())
    except OSError:
        return False
    return False


def check_db_integrity(
    db_path: str | Path,
    *,
    quick: bool = True,
    allow_empty: bool = True,
) -> tuple[bool, str]:
    """Run SQLite ``PRAGMA quick_check`` / ``integrity_check`` without mutating the file."""
    target = Path(db_path)
    if not target.is_file():
        return (True, "empty") if allow_empty else (False, "数据库文件不存在")
    if target.stat().st_size == 0:
        if allow_empty:
            return True, "empty"
        return False, "数据库文件为 0 字节（疑似异常截断）"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(target), timeout=5)
        conn.execute("PRAGMA query_only=ON")
        pragma = "PRAGMA quick_check(1)" if quick else "PRAGMA integrity_check(1)"
        rows = conn.execute(pragma).fetchall()
        if len(rows) == 1 and str(rows[0][0]).strip().lower() == "ok":
            return True, "ok"
        detail = "; ".join(str(r[0]) for r in rows if r) or "integrity check failed"
        return False, detail
    except (sqlite3.DatabaseError, OSError) as exc:
        return False, str(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def list_pre_migrate_backups(
    db_path: str | Path | None = None,
    *,
    verify: bool = False,
) -> list[dict[str, Any]]:
    """List rotating timestamped pre-migration backups (plus legacy single .bak), newest first."""
    target = Path(db_path) if db_path is not None else config.DB_PATH
    parent = target.parent
    if not parent.is_dir():
        return []
    candidates: list[Path] = []
    for p in parent.glob(f"{target.name}.pre-migrate.*.bak"):
        if p.is_file() and not p.is_symlink():
            candidates.append(p)
    legacy = parent / f"{target.name}.pre-migrate.bak"
    if legacy.is_file() and not legacy.is_symlink():
        candidates.append(legacy)

    def _sort_key(p: Path) -> tuple[int, str]:
        try:
            st = p.stat()
            return (st.st_mtime_ns, p.name)
        except OSError:
            return (0, p.name)

    candidates.sort(key=_sort_key, reverse=True)
    out: list[dict[str, Any]] = []
    for p in candidates:
        try:
            st = p.stat()
        except OSError:
            continue
        item: dict[str, Any] = {
            "path": str(p),
            "name": p.name,
            "size": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
        }
        if verify:
            ok, detail = check_db_integrity(p, quick=True, allow_empty=False)
            item["healthy"] = ok
            item["detail"] = detail
        out.append(item)
    return out


def db_health_status(db_path: str | Path | None = None) -> dict[str, Any]:
    """Non-destructive diagnostic snapshot of main SQLite DB health and available healthy backups."""
    target = Path(db_path) if db_path is not None else config.DB_PATH
    exists = target.is_file()
    size = target.stat().st_size if exists else 0
    truncated_empty = exists and size == 0 and _has_prior_data_evidence(target)
    ok, detail = check_db_integrity(target, quick=True, allow_empty=not truncated_empty)
    backups = list_pre_migrate_backups(target, verify=True)
    healthy = [b for b in backups if b.get("healthy")]
    conflicts = []
    if ok and exists and size:
        probe = sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            probe.row_factory = sqlite3.Row
            if any(c["name"] == "external_id" for c in probe.execute("PRAGMA table_info(profiles)")):
                conflicts = _external_id_conflicts(probe)
        finally:
            probe.close()
    return {
        "ok": ok,
        "external_id_conflicts": conflicts,
        "detail": detail,
        "db_path": str(target),
        "exists": exists,
        "size": size,
        "backups": backups,
        "healthy_backup_count": len(healthy),
        "recommended_backup": healthy[0]["path"] if healthy else None,
    }


def _backup_db_before_migration(*, keep: int = PRE_MIGRATE_BACKUP_KEEP, required: bool = False) -> Path | None:
    """Verify DB integrity first, then create a rotating timestamped pre-migration SQLite snapshot.

    Never overwrites existing backups when the live DB is corrupted.
    """
    db_path = config.DB_PATH
    if not db_path.is_file():
        return None
    if db_path.stat().st_size == 0:
        if _has_prior_data_evidence(db_path):
            healthy = [b["path"] for b in list_pre_migrate_backups(db_path, verify=True) if b.get("healthy")]
            raise DatabaseCorruptionError(str(db_path), "数据库文件为 0 字节（疑似异常截断）", healthy)
        return None

    ok, detail = check_db_integrity(db_path, quick=True)
    if not ok:
        healthy = [b["path"] for b in list_pre_migrate_backups(db_path, verify=True) if b.get("healthy")]
        raise DatabaseCorruptionError(str(db_path), detail, healthy)

    tmp_path = db_path.with_name(f"{db_path.name}.pre-migrate.{uuid.uuid4().hex[:8]}.tmp")
    try:
        src = sqlite3.connect(str(db_path), timeout=5)
        try:
            dst = sqlite3.connect(str(tmp_path))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()

        snap_ok, snap_detail = check_db_integrity(tmp_path, quick=True, allow_empty=False)
        if not snap_ok:
            raise sqlite3.DatabaseError(f"snapshot integrity failed: {snap_detail}")

        # Avoid rotating out older distinct restore points when the DB content hasn't changed.
        existing_rotated = sorted(
            (p for p in db_path.parent.glob(f"{db_path.name}.pre-migrate.*.bak") if p.is_file() and not p.is_symlink()),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
        if existing_rotated:
            newest = existing_rotated[0]
            try:
                if newest.stat().st_size == tmp_path.stat().st_size and _file_sha256(newest) == _file_sha256(tmp_path):
                    if not required or check_db_integrity(newest, quick=True, allow_empty=False)[0]:
                        tmp_path.unlink(missing_ok=True)
                        return newest
            except OSError:
                pass

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        bak_path = db_path.with_name(f"{db_path.name}.pre-migrate.{stamp}.bak")
        seq = 1
        while bak_path.exists():
            bak_path = db_path.with_name(f"{db_path.name}.pre-migrate.{stamp}-{seq:02d}.bak")
            seq += 1

        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        tmp_path.replace(bak_path)

        # Keep legacy single-file pointer synced atomically from the verified healthy backup.
        legacy_bak = db_path.with_name(db_path.name + ".pre-migrate.bak")
        legacy_tmp = db_path.with_name(f"{db_path.name}.pre-migrate.legacy-{uuid.uuid4().hex[:8]}.tmp")
        try:
            with bak_path.open("rb") as src_fh, legacy_tmp.open("wb") as dst_fh:
                shutil.copyfileobj(src_fh, dst_fh, 1024 * 1024)
            try:
                os.chmod(legacy_tmp, 0o600)
            except OSError:
                pass
            legacy_tmp.replace(legacy_bak)
        except OSError:
            try:
                legacy_tmp.unlink(missing_ok=True)
            except OSError:
                pass

        # Prune oldest rotated backups beyond retention limit.
        all_rotated = sorted(
            (p for p in db_path.parent.glob(f"{db_path.name}.pre-migrate.*.bak") if p.is_file() and not p.is_symlink()),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
        for stale in all_rotated[max(1, keep):]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
        return bak_path
    except (OSError, sqlite3.Error) as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        if required:
            healthy = [b["path"] for b in list_pre_migrate_backups(db_path, verify=True) if b.get("healthy")]
            raise DatabaseBackupError(str(db_path), str(exc), healthy) from exc
        _log.warning("Pre-migration backup skipped for up-to-date DB %s: %s", db_path, exc)
        return None


@contextmanager
def _db_migration_lock(db_path: Path, *, timeout_seconds: float = 60.0):
    """Acquire an in-process and cross-process exclusive file lock around ``init_db``."""
    lock_path = db_path.with_name(f"{db_path.name}.init.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _INIT_DB_THREAD_LOCK:
        with open(lock_path, "a+b") as fh:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.write(b"0")
                    fh.flush()
                deadline = time.monotonic() + max(1.0, float(timeout_seconds))
                locked = False
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"等待数据库迁移锁超时：{lock_path}")
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    if locked:
                        try:
                            fh.seek(0)
                            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                        except OSError:
                            pass
            else:
                import fcntl

                deadline = time.monotonic() + max(1.0, float(timeout_seconds))
                locked = False
                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"等待数据库迁移锁超时：{lock_path}")
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    if locked:
                        try:
                            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                        except OSError:
                            pass


def init_db() -> None:
    config.ensure_dirs()
    with _db_migration_lock(config.DB_PATH):
        state = _inspect_db_state(config.DB_PATH)
        if state != "new":
            _backup_db_before_migration(required=state in ("needs_migration", "needs_repair"))
        with session() as conn:
            if state in ("new", "needs_migration"):
                conn.executescript(SCHEMA)
                _migrate(conn)
                clear_legacy_starter_totp(conn)
                from .secret_store import encrypt, is_encrypted
                for row in conn.execute(
                        "SELECT id, password FROM proxies WHERE password IS NOT NULL AND password != ''"):
                    if not is_encrypted(row["password"]):
                        conn.execute("UPDATE proxies SET password=? WHERE id=?",
                                     (encrypt(row["password"]), row["id"]))
                for col in ("account_password", "totp_secret", "email_oauth_enc"):
                    for row in conn.execute(
                        f"SELECT id, {col} AS val FROM profiles WHERE {col} IS NOT NULL AND {col} != ''"
                    ):
                        if not is_encrypted(row["val"]):
                            conn.execute(
                                f"UPDATE profiles SET {col}=? WHERE id=?",
                                (encrypt(row["val"]), row["id"]),
                            )
            if state != "up_to_date":
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                _repair_profiles(conn)
            for key, value in config.DEFAULTS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )
            ensure_default_groups(conn)
            ensure_default_social_profiles(conn)
            ensure_profile_modules(conn)
            ensure_default_collect_window(conn)
            ensure_default_email_window(conn)
            ensure_default_module_presets(conn)
            backfill_starter_profile_fingerprints(conn)
            if state in ("new", "needs_migration"):
                user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if user_ver >= 1:
                    conn.execute(
                        "INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (_SCHEMA_SIGNATURE_KEY, json.dumps(_current_schema_signature())),
                    )


DEFAULT_STARTER_GROUPS: tuple[tuple[str, str, int], ...] = (
    ("grp_preset_social_main", "社媒 · 矩阵主号", 10),
    ("grp_preset_social_warmup", "社媒 · 冷启动养号", 20),
    ("grp_preset_social_community", "社媒 · 社群私域", 25),
    ("grp_preset_ecom_stores", "电商 · 独立防关联店铺", 30),
    ("grp_preset_scraper_pool", "采集 · 轮转号池", 40),
)

DEFAULT_STARTER_SOCIAL_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "id": "pf_starter_soc_01",
        "name": "TikTok · 短视频主号",
        "social_platform": "tiktok",
        "group_id": "grp_preset_social_main",
        "group_name": "社媒 · 矩阵主号",
        "tags": ["短视频", "主号"],
        "startup_url": "https://www.tiktok.com/",
        "remark": "TikTok 短视频发布与日常运营环境",
    },
    {
        "id": "pf_starter_soc_02",
        "name": "X · 推文运营号",
        "social_platform": "x",
        "group_id": "grp_preset_social_main",
        "group_name": "社媒 · 矩阵主号",
        "tags": ["推文", "资讯"],
        "startup_url": "https://x.com/home",
        "remark": "X (Twitter) 推文发布与互动环境",
    },
    {
        "id": "pf_starter_soc_03",
        "name": "Instagram · 视觉种草号",
        "social_platform": "instagram",
        "group_id": "grp_preset_social_main",
        "group_name": "社媒 · 矩阵主号",
        "tags": ["Reels", "图文"],
        "startup_url": "https://www.instagram.com/",
        "remark": "Instagram 图文轮播与 Reels 运营环境",
    },
    {
        "id": "pf_starter_soc_04",
        "name": "YouTube · 频道主号",
        "social_platform": "youtube",
        "group_id": "grp_preset_social_main",
        "group_name": "社媒 · 矩阵主号",
        "tags": ["长视频", "Shorts"],
        "startup_url": "https://www.youtube.com/",
        "remark": "YouTube 频道与 Shorts 创作环境",
    },
    {
        "id": "pf_starter_soc_05",
        "name": "Facebook · 公共主页号",
        "social_platform": "facebook",
        "group_id": "grp_preset_social_main",
        "group_name": "社媒 · 矩阵主号",
        "tags": ["公共主页", "品牌"],
        "startup_url": "https://www.facebook.com/",
        "remark": "Facebook 公共主页与内容运营环境",
    },
    {
        "id": "pf_starter_soc_06",
        "name": "LinkedIn · B2B 品牌号",
        "social_platform": "linkedin",
        "group_id": "grp_preset_social_main",
        "group_name": "社媒 · 矩阵主号",
        "tags": ["B2B", "职场"],
        "startup_url": "https://www.linkedin.com/feed/",
        "remark": "LinkedIn 职场洞察与海外客户建联环境",
    },
    {
        "id": "pf_starter_soc_07",
        "name": "Reddit · 社区口碑号",
        "social_platform": "reddit",
        "group_id": "grp_preset_social_warmup",
        "group_name": "社媒 · 冷启动养号",
        "tags": ["社区", "Karma"],
        "startup_url": "https://www.reddit.com/",
        "remark": "Reddit 垂直 Subreddit 讨论与养号环境",
    },
    {
        "id": "pf_starter_soc_08",
        "name": "Pinterest · 灵感图钉号",
        "social_platform": "pinterest",
        "group_id": "grp_preset_social_warmup",
        "group_name": "社媒 · 冷启动养号",
        "tags": ["图钉", "视觉引流"],
        "startup_url": "https://www.pinterest.com/",
        "remark": "Pinterest 视觉灵感与长尾搜索引流环境",
    },
    {
        "id": "pf_starter_soc_09",
        "name": "Discord · 社群管理号",
        "social_platform": "discord",
        "group_id": "grp_preset_social_community",
        "group_name": "社媒 · 社群私域",
        "tags": ["社群", "服务器"],
        "startup_url": "https://discord.com/app",
        "remark": "Discord 官方服务器与粉丝社群管理环境",
    },
    {
        "id": "pf_starter_soc_10",
        "name": "Telegram · 频道运营号",
        "social_platform": "telegram",
        "group_id": "grp_preset_social_community",
        "group_name": "社媒 · 社群私域",
        "tags": ["频道", "私域"],
        "startup_url": "https://web.telegram.org/",
        "remark": "Telegram 订阅频道与群组广播环境",
    },
)

DEFAULT_STARTER_AI_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "id": "pf_starter_ai_01",
        "name": "ChatGPT",
        "social_platform": "chatgpt",
        "tags": ["AI 网页", "防封稳定"],
        "startup_url": "https://chatgpt.com/",
        "remark": "ChatGPT 独立指纹与会话稳定环境",
    },
    {
        "id": "pf_starter_ai_02",
        "name": "Claude",
        "social_platform": "claude",
        "tags": ["AI 网页", "防封稳定"],
        "startup_url": "https://claude.ai/new",
        "remark": "Claude 独立指纹与防降智稳定环境",
    },
    {
        "id": "pf_starter_ai_03",
        "name": "Gemini",
        "social_platform": "gemini",
        "tags": ["AI 网页", "防封稳定"],
        "startup_url": "https://gemini.google.com/app",
        "remark": "Google Gemini 独立登录与工作环境",
    },
    {
        "id": "pf_starter_ai_04",
        "name": "DeepSeek",
        "social_platform": "deepseek",
        "tags": ["AI 网页"],
        "startup_url": "https://chat.deepseek.com/",
        "remark": "DeepSeek 网页版独立会话环境",
    },
    {
        "id": "pf_starter_ai_05",
        "name": "Perplexity",
        "social_platform": "perplexity",
        "tags": ["AI 网页", "检索"],
        "startup_url": "https://www.perplexity.ai/",
        "remark": "Perplexity AI 调研与资料检索环境",
    },
    {
        "id": "pf_starter_ai_06",
        "name": "Grok",
        "social_platform": "grok",
        "tags": ["AI 网页"],
        "startup_url": "https://grok.com/",
        "remark": "Grok 实时热点与对话环境",
    },
)

DEFAULT_STARTER_ECOMMERCE_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "id": "pf_starter_ecom_01",
        "name": "Amazon · 卖家中心模版",
        "social_platform": "amazon",
        "tags": ["跨境电商", "店铺模版"],
        "startup_url": "https://sellercentral.amazon.com/",
        "remark": "Amazon 独立店铺防关联环境模版（建议绑定固定住宅 IP）",
    },
    {
        "id": "pf_starter_ecom_02",
        "name": "TikTok Shop · 卖家中心模版",
        "social_platform": "tiktok_shop",
        "tags": ["跨境电商", "店铺模版"],
        "startup_url": "https://seller-us.tiktok.com/",
        "remark": "TikTok Shop 独立店铺运营环境模版",
    },
    {
        "id": "pf_starter_ecom_03",
        "name": "Shopify · 独立站后台模版",
        "social_platform": "shopify",
        "tags": ["跨境电商", "独立站"],
        "startup_url": "https://admin.shopify.com/",
        "remark": "Shopify 独立站后台管理与投放环境模版",
    },
    {
        "id": "pf_starter_ecom_04",
        "name": "Shopee · 店铺运营模版",
        "social_platform": "shopee",
        "tags": ["跨境电商", "店铺模版"],
        "startup_url": "https://seller.shopee.com/",
        "remark": "Shopee 跨境店铺独立登录环境模版",
    },
)


PROFILE_MODULES: tuple[str, ...] = ("social", "ai_web", "ecommerce", "scraper", "ai_accounts", "sales")


def valid_profile_modules() -> tuple[str, ...]:
    """Return core profile module keys plus any keys declared by discovered loadable plugins."""
    mods: list[str] = list(PROFILE_MODULES)
    try:
        from . import extensions_loader

        for rec in extensions_loader.discover_all_records().values():
            raw_mods = (
                getattr(rec.ext, "profile_modules", None)
                if rec.ext is not None
                else getattr(rec, "profile_modules", None)
            )
            for mod in raw_mods or ():
                key = str(mod.get("key") or "").strip().lower()
                if key and key not in mods:
                    mods.append(key)
    except Exception:  # noqa: BLE001
        pass
    return tuple(mods)


_MODULE_SOCIAL = {
    "x", "tiktok", "instagram", "facebook", "reddit", "youtube", "discord",
    "linkedin", "telegram", "pinterest", "xiaohongshu", "douyin", "bilibili", "threads",
    "gmail", "outlook", "protonmail", "yahoo", "email",
}
_MODULE_AI = {"chatgpt", "claude", "gemini", "grok", "perplexity", "deepseek", "muse", "cue", "hark", "doubao"}
_MODULE_SHOP = {"amazon", "tiktok_shop", "shopify", "shopee", "temu", "ebay", "etsy", "walmart"}


def parse_profile_modules(raw: str | Iterable[str] | None, *, strict: bool = True) -> list[str]:
    """Normalize a single module key, comma-separated string, or list into canonical order.

    When ``strict=False`` (used when reading existing DB rows), unknown module tags left behind
    by previously unloaded or disabled third-party plugins are preserved instead of raising.
    """
    if raw is None:
        return []
    tokens: list[str] = []
    if isinstance(raw, str):
        tokens = [part.strip().lower() for part in raw.split(",") if part.strip()]
    else:
        for item in raw:
            for part in str(item or "").split(","):
                tok = part.strip().lower()
                if tok:
                    tokens.append(tok)
    allowed = valid_profile_modules()
    invalid = [tok for tok in tokens if tok not in allowed]
    if invalid and strict:
        raise ValueError(f"所属模块只能包含 {', '.join(allowed)}，无效值：{', '.join(invalid)}")
    chosen = set(tokens)
    ordered = [m for m in allowed if m in chosen]
    if not strict and invalid:
        seen = set(ordered)
        for tok in invalid:
            if tok not in seen:
                ordered.append(tok)
                seen.add(tok)
    return ordered


def format_profile_modules(raw: str | Iterable[str] | None, *, strict: bool = True) -> str:
    return ",".join(parse_profile_modules(raw, strict=strict))


def infer_profile_module(name: str, platforms: str, username: str, group_name: str, store_guard: bool) -> str:
    """Best-effort module for a window that predates the 所属模块 field ("" when nothing matches)."""
    plats = {p.strip().lower() for p in (platforms or "").split(",") if p.strip()}
    label = f"{name} {group_name}".lower()
    if store_guard or plats & _MODULE_SHOP or "电商" in label or "店铺" in label:
        return "ecommerce"
    if plats & _MODULE_AI or label.startswith("ai ") or "防封稳定" in label:
        return "ai_web"
    if str(name).lower().startswith("cli-") or name == "数据采集" or "采集" in group_name:
        return "scraper"
    if plats & _MODULE_SOCIAL or username:
        return "social"
    return ""


def ensure_profile_modules(conn: sqlite3.Connection) -> int:
    """Give every window that has no 所属模块 row one (inferred). Idempotent; never overwrites a user's choice."""
    rows = conn.execute(
        "SELECT p.id, p.name, p.social_platform, p.account_username, p.store_guard_enabled, g.name AS group_name "
        "FROM profiles p LEFT JOIN groups g ON g.id = p.group_id "
        "WHERE p.id NOT IN (SELECT profile_id FROM profile_modules)"
    ).fetchall()
    for r in rows:
        module = infer_profile_module(
            r["name"] or "", r["social_platform"] or "", r["account_username"] or "",
            r["group_name"] or "", bool(r["store_guard_enabled"]),
        )
        conn.execute("INSERT OR IGNORE INTO profile_modules(profile_id, module) VALUES (?, ?)", (r["id"], module))
    return len(rows)


DEFAULT_COLLECT_WINDOW_NAME = "数据采集"
DEFAULT_EMAIL_WINDOW_NAME = "Gmail · 接码邮箱窗"
_EMAIL_PLATFORM_KEYS = {"gmail", "outlook", "protonmail", "yahoo", "email", "mail", "webmail", "hotmail"}


def _starter_chromium_version_hint() -> str:
    """Resolve installed Chromium version once per seeding pass to avoid repeated disk probes."""
    try:
        from moltskin._chromium import native as chromium_native
        _, default_ver, _ = chromium_native.build_catalog()
        if default_ver:
            return default_ver
    except Exception:  # noqa: BLE001
        pass
    return "159.0.0.0"


def _build_starter_fingerprint_bundle(
    mod_key: str,
    *,
    ver_hint: str,
    platform_key: str = "",
    exclude_signatures: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Generate a host-OS-matched, randomized coherent hardware fingerprint bundle for a starter window."""
    from . import chromium_presets

    preset = chromium_presets.generate_chromium_preset(
        "auto",
        chromium_version=ver_hint,
        exclude_signatures=exclude_signatures or None,
    )
    if exclude_signatures is not None and (sig := preset.get("hardware_signature")):
        exclude_signatures[sig] = exclude_signatures.get(sig, 0) + 1
    # AI Web windows default to Zero-Noise Pure Native mode to prevent Turnstile / Sentinel PoW loops
    use_noise = 0 if mod_key == "ai_web" else 1
    lang = preset["browser_language"]
    tz = preset["browser_timezone"]
    if mod_key == "ai_web":
        if platform_key == "deepseek":
            lang = "zh-CN"
            tz = "Asia/Shanghai"
        else:
            lang = "en-US"
            tz = "America/Los_Angeles"
    return {
        "chromium_platform": preset["chromium_platform"],
        "chromium_user_agent": preset["chromium_user_agent"],
        "chromium_webgl": preset["chromium_webgl"],
        "chromium_screen": preset["chromium_screen"],
        "browser_window_size": preset["browser_window_size"],
        "browser_language": lang,
        "browser_timezone": tz,
        "locale_auto": 1,
        "chromium_hardware_concurrency": int(preset["chromium_hardware_concurrency"]),
        "chromium_device_memory": int(preset["chromium_device_memory"]),
        "chromium_canvas_noise": use_noise,
        "chromium_audio_noise": use_noise,
        "webrtc_policy": "proxy",
        "geolocation": "auto",
    }


def ensure_default_collect_window(conn: sqlite3.Connection, *, force: bool = False) -> str | None:
    """Seed one clean, no-account default collection window ('数据采集') with policy='allow' once."""
    if not force and (
        os.getenv("MOLTSKIN_DISABLE_STARTER_GROUPS") == "1"
        or "PYTEST_CURRENT_TEST" in os.environ
    ):
        return None
    seeded = conn.execute("SELECT value FROM settings WHERE key='default_collect_window_v2'").fetchone()
    if seeded and not force:
        return None

    existing = conn.execute("SELECT id FROM profiles WHERE name=?", (DEFAULT_COLLECT_WINDOW_NAME,)).fetchone()
    if existing is not None:
        pid = str(existing["id"])
        cur_mod = conn.execute("SELECT module FROM profile_modules WHERE profile_id=?", (pid,)).fetchone()
        merged = format_profile_modules([*parse_profile_modules(cur_mod["module"] if cur_mod else ""), "scraper"])
        conn.execute(
            "INSERT INTO profile_modules(profile_id, module) VALUES (?, ?) "
            "ON CONFLICT(profile_id) DO UPDATE SET module=excluded.module",
            (pid, merged),
        )
    else:
        pid = "pf_default_scraper"
        if conn.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
            pid = f"pf_{os.urandom(6).hex()}"
        udd = config.PROFILES_DIR / pid
        udd.mkdir(mode=0o700, parents=True, exist_ok=True)
        ts = now()
        from . import chromium_presets

        used_hw = chromium_presets.load_existing_hardware_signatures(conn)
        fp = _build_starter_fingerprint_bundle(
            "scraper",
            ver_hint=_starter_chromium_version_hint(),
            exclude_signatures=used_hw,
        )
        conn.execute(
            """
            INSERT INTO profiles (
              id, name, group_id, proxy_id, tags, remark, os, engine,
              startup_page, startup_urls, social_platform,
              chromium_platform, chromium_user_agent, chromium_webgl,
              chromium_screen, browser_window_size, browser_language, browser_timezone, locale_auto,
              chromium_hardware_concurrency, chromium_device_memory,
              chromium_canvas_noise, chromium_audio_noise, webrtc_policy, geolocation,
              user_data_dir, status, created_at, updated_at
            ) VALUES (?, ?, NULL, NULL, ?, ?, 'native', 'chromium', 'blank', '[]', '', ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)
            """,
            (
                pid,
                DEFAULT_COLLECT_WINDOW_NAME,
                json.dumps(["默认采集", "免登录"], ensure_ascii=False),
                "默认免登录采集窗口，无需账号密码，可直接用于公开网页与接口数据采集",
                fp["chromium_platform"],
                fp["chromium_user_agent"],
                fp["chromium_webgl"],
                fp["chromium_screen"],
                fp["browser_window_size"],
                fp["browser_language"],
                fp["browser_timezone"],
                fp["chromium_hardware_concurrency"],
                fp["chromium_device_memory"],
                fp["chromium_canvas_noise"],
                fp["chromium_audio_noise"],
                fp["webrtc_policy"],
                fp["geolocation"],
                str(udd),
                ts,
                ts,
            ),
        )
        conn.execute(
            "INSERT OR REPLACE INTO profile_modules(profile_id, module) VALUES (?, 'scraper')",
            (pid,),
        )

    # Set policy to 'allow' (允许完全使用) if not explicitly configured yet
    pol_row = conn.execute("SELECT value FROM settings WHERE key='scrape_window_policies'").fetchone()
    try:
        policies = json.loads(pol_row["value"]) if pol_row else {}
    except Exception:
        policies = {}
    if not isinstance(policies, dict):
        policies = {}
    if pid not in policies:
        policies[pid] = "allow"
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES ('scrape_window_policies', ?)",
            (json.dumps(policies, ensure_ascii=False),),
        )
    win_row = conn.execute("SELECT value FROM settings WHERE key='agent_scrape_window'").fetchone()
    cur_win = ""
    if win_row:
        try:
            cur_win = str(json.loads(win_row["value"]) or "").strip()
        except Exception:
            cur_win = ""
    if not cur_win:
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES ('agent_scrape_window', ?)",
            (json.dumps(DEFAULT_COLLECT_WINDOW_NAME, ensure_ascii=False),),
        )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('default_collect_window_v2', ?)",
        (json.dumps(True),),
    )
    return pid


def ensure_default_email_window(conn: sqlite3.Connection, *, force: bool = False) -> str | None:
    """Seed one clean, credential-free Gmail window ('Gmail · 接码邮箱窗') once so users discover bound email OTP."""
    if not force and (
        os.getenv("MOLTSKIN_DISABLE_STARTER_GROUPS") == "1"
        or "PYTEST_CURRENT_TEST" in os.environ
    ):
        return None
    seeded = conn.execute("SELECT value FROM settings WHERE key='default_email_window_v1'").fetchone()
    if seeded and not force:
        return None

    existing_email_id: str | None = None
    for r in conn.execute("SELECT id, name, social_platform, startup_urls FROM profiles").fetchall():
        plats = {x.strip().lower() for x in str(r["social_platform"] or "").split(",") if x.strip()}
        urls = str(r["startup_urls"] or "").lower()
        if (
            str(r["name"] or "").strip() == DEFAULT_EMAIL_WINDOW_NAME
            or bool(plats & _EMAIL_PLATFORM_KEYS)
            or any(dom in urls for dom in ("mail.google.com", "outlook.live.com", "outlook.office.com", "mail.proton.me", "mail.yahoo.com"))
        ):
            existing_email_id = str(r["id"])
            break

    if existing_email_id is not None:
        pid = existing_email_id
    else:
        pid = "pf_default_gmail"
        if conn.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
            pid = f"pf_{os.urandom(6).hex()}"
        udd = config.PROFILES_DIR / pid
        udd.mkdir(mode=0o700, parents=True, exist_ok=True)
        ts = now()
        next_ord = int(conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM profiles").fetchone()[0])
        # Use Zero-Noise Pure Native fingerprint preset ("ai_web") so Google Account login stays friction-free
        from . import chromium_presets

        used_hw = chromium_presets.load_existing_hardware_signatures(conn)
        fp = _build_starter_fingerprint_bundle(
            "ai_web",
            ver_hint=_starter_chromium_version_hint(),
            exclude_signatures=used_hw,
        )
        conn.execute(
            """
            INSERT INTO profiles (
              id, name, group_id, proxy_id, tags, remark, os, engine,
              startup_page, startup_urls, social_platform,
              account_username, account_password, totp_secret,
              chromium_platform, chromium_user_agent, chromium_webgl,
              chromium_screen, browser_window_size, browser_language, browser_timezone, locale_auto,
              chromium_hardware_concurrency, chromium_device_memory,
              chromium_canvas_noise, chromium_audio_noise, webrtc_policy, geolocation,
              sort_order, user_data_dir, status, created_at, updated_at
            ) VALUES (
              ?, ?, NULL, NULL, ?, ?, 'native', 'chromium',
              'custom', ?, 'gmail',
              '', '', '',
              ?, ?, ?,
              ?, ?, ?, ?, 1,
              ?, ?,
              ?, ?, ?, ?,
              ?, ?, 'ready', ?, ?
            )
            """,
            (
                pid,
                DEFAULT_EMAIL_WINDOW_NAME,
                json.dumps(["接码邮箱", "自动验证码"], ensure_ascii=False),
                "默认接码邮箱窗口（未填账号密码），登录您自己的 Gmail 后可被其他窗口绑定并自动读取邮件验证码",
                json.dumps(["https://mail.google.com/"], ensure_ascii=False),
                fp["chromium_platform"],
                fp["chromium_user_agent"],
                fp["chromium_webgl"],
                fp["chromium_screen"],
                fp["browser_window_size"],
                fp["browser_language"],
                fp["browser_timezone"],
                fp["chromium_hardware_concurrency"],
                fp["chromium_device_memory"],
                fp["chromium_canvas_noise"],
                fp["chromium_audio_noise"],
                fp["webrtc_policy"],
                fp["geolocation"],
                next_ord,
                str(udd),
                ts,
                ts,
            ),
        )
        conn.execute(
            "INSERT OR REPLACE INTO profile_modules(profile_id, module) VALUES (?, 'social')",
            (pid,),
        )

    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('default_email_window_v1', ?)",
        (json.dumps(True),),
    )
    return pid


def ensure_default_module_presets(conn: sqlite3.Connection, *, force: bool = False) -> int:
    """One-time seed of ready-to-use window templates per module (social / ai_web / ecommerce).

    Skips any platform already present in the user's DB for that module so existing windows are
    never duplicated, and records a one-time flag so user deletions are respected.
    """
    if not force and (
        os.getenv("MOLTSKIN_DISABLE_STARTER_GROUPS") == "1"
        or "PYTEST_CURRENT_TEST" in os.environ
    ):
        return 0
    seeded = conn.execute("SELECT value FROM settings WHERE key='default_module_presets_v1'").fetchone()
    if seeded and not force:
        return 0

    existing_names = {
        str(r["name"]).strip()
        for r in conn.execute("SELECT name FROM profiles").fetchall()
    }
    existing_by_mod: dict[str, set[str]] = {m: set() for m in PROFILE_MODULES}
    for r in conn.execute(
        "SELECT p.social_platform, COALESCE(pm.module, '') AS mod "
        "FROM profiles p LEFT JOIN profile_modules pm ON pm.profile_id = p.id"
    ).fetchall():
        plats = {x.strip().lower() for x in str(r["social_platform"] or "").split(",") if x.strip()}
        for m in parse_profile_modules(r["mod"]):
            existing_by_mod[m].update(plats)

    max_ord = int(conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM profiles").fetchone()[0])
    ts = now()
    inserted = 0
    ver_hint = _starter_chromium_version_hint()

    plan: list[tuple[str, tuple[dict[str, Any], ...]]] = [
        ("social", DEFAULT_STARTER_SOCIAL_PROFILES),
        ("ai_web", DEFAULT_STARTER_AI_PROFILES),
        ("ecommerce", DEFAULT_STARTER_ECOMMERCE_PROFILES),
    ]
    from . import chromium_presets

    used_hw = chromium_presets.load_existing_hardware_signatures(conn)
    for mod_key, items in plan:
        for item in items:
            plat = str(item["social_platform"]).strip().lower()
            name = str(item["name"]).strip()
            if name in existing_names or plat in existing_by_mod[mod_key]:
                continue
            pid = str(item["id"])
            if conn.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
                pid = f"pf_{os.urandom(6).hex()}"
            udd = config.PROFILES_DIR / pid
            udd.mkdir(mode=0o700, parents=True, exist_ok=True)
            max_ord += 1
            fp = _build_starter_fingerprint_bundle(
                mod_key,
                ver_hint=ver_hint,
                platform_key=plat,
                exclude_signatures=used_hw,
            )
            conn.execute(
                """
                INSERT INTO profiles (
                  id, name, group_id, proxy_id, tags, remark, os, engine,
                  startup_page, startup_urls, social_platform,
                  chromium_platform, chromium_user_agent, chromium_webgl,
                  chromium_screen, browser_window_size, browser_language, browser_timezone, locale_auto,
                  chromium_hardware_concurrency, chromium_device_memory,
                  chromium_canvas_noise, chromium_audio_noise, webrtc_policy, geolocation,
                  store_guard_enabled, sort_order,
                  user_data_dir, status, created_at, updated_at
                ) VALUES (?, ?, NULL, NULL, ?, ?, 'native', 'chromium', 'custom', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)
                """,
                (
                    pid,
                    name,
                    json.dumps(item.get("tags") or [], ensure_ascii=False),
                    item.get("remark") or "",
                    json.dumps([item["startup_url"]], ensure_ascii=False),
                    plat,
                    fp["chromium_platform"],
                    fp["chromium_user_agent"],
                    fp["chromium_webgl"],
                    fp["chromium_screen"],
                    fp["browser_window_size"],
                    fp["browser_language"],
                    fp["browser_timezone"],
                    fp["chromium_hardware_concurrency"],
                    fp["chromium_device_memory"],
                    fp["chromium_canvas_noise"],
                    fp["chromium_audio_noise"],
                    fp["webrtc_policy"],
                    fp["geolocation"],
                    1 if mod_key == "ecommerce" else 0,
                    max_ord,
                    str(udd),
                    ts,
                    ts,
                ),
            )
            conn.execute(
                "INSERT OR REPLACE INTO profile_modules(profile_id, module) VALUES (?, ?)",
                (pid, mod_key),
            )
            existing_names.add(name)
            existing_by_mod[mod_key].add(plat)
            inserted += 1

    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('default_module_presets_v1', ?)",
        (json.dumps(True),),
    )
    return inserted


def ensure_default_groups(conn: sqlite3.Connection, *, force: bool = False) -> int:
    """Idempotently seed starter business groups once (skipped in unit tests unless force=True)."""
    if not force and (
        os.getenv("MOLTSKIN_DISABLE_STARTER_GROUPS") == "1"
        or "PYTEST_CURRENT_TEST" in os.environ
    ):
        return 0
    seeded = conn.execute("SELECT value FROM settings WHERE key='starter_groups_v1'").fetchone()
    if seeded and not force:
        return 0
    existing_names = {
        str(r["name"]).strip()
        for r in conn.execute("SELECT name FROM groups").fetchall()
    }
    ts = now()
    inserted = 0
    for gid, gname, sort_order in DEFAULT_STARTER_GROUPS:
        if gname in existing_names:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO groups(id, name, parent_id, sort_order, created_at, updated_at) "
            "VALUES (?, ?, NULL, ?, ?, ?)",
            (gid, gname, sort_order, ts, ts),
        )
        inserted += 1
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('starter_groups_v1', ?)",
        (json.dumps(True),),
    )
    return inserted


def ensure_default_social_profiles(conn: sqlite3.Connection, *, force: bool = False) -> int:
    """Seed one pre-named, pre-grouped browser window per social platform on fresh install."""
    if not force and (
        os.getenv("MOLTSKIN_DISABLE_STARTER_GROUPS") == "1"
        or "PYTEST_CURRENT_TEST" in os.environ
    ):
        return 0
    seeded = conn.execute("SELECT value FROM settings WHERE key='starter_social_profiles_v1'").fetchone()
    if seeded and not force:
        return 0
    if not force:
        prof_cnt = conn.execute(
            "SELECT COUNT(*) FROM profiles WHERE id != 'pf_default_personal'"
        ).fetchone()[0]
        trash_cnt = conn.execute("SELECT COUNT(*) FROM trashed_profiles").fetchone()[0]
        if prof_cnt > 0 or trash_cnt > 0:
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES ('starter_social_profiles_v1', ?)",
                (json.dumps(True),),
            )
            return 0

    ts = now()
    # Ensure required starter social groups exist and resolve group IDs by name/id
    group_by_name = {
        str(r["name"]).strip(): str(r["id"])
        for r in conn.execute("SELECT id, name FROM groups").fetchall()
    }
    for gid, gname, sort_order in DEFAULT_STARTER_GROUPS:
        if gname not in group_by_name:
            conn.execute(
                "INSERT OR IGNORE INTO groups(id, name, parent_id, sort_order, created_at, updated_at) "
                "VALUES (?, ?, NULL, ?, ?, ?)",
                (gid, gname, sort_order, ts, ts),
            )
            row = conn.execute("SELECT id FROM groups WHERE name=?", (gname,)).fetchone()
            if row:
                group_by_name[gname] = str(row["id"])

    existing_platforms = {
        str(r["social_platform"]).split(",")[0].strip().lower()
        for r in conn.execute("SELECT social_platform FROM profiles WHERE social_platform != ''").fetchall()
    }
    existing_names = {
        str(r["name"]).strip()
        for r in conn.execute("SELECT name FROM profiles").fetchall()
    }

    from . import chromium_presets

    inserted = 0
    ver_hint = _starter_chromium_version_hint()
    used_hw = chromium_presets.load_existing_hardware_signatures(conn)
    for item in DEFAULT_STARTER_SOCIAL_PROFILES:
        plat = item["social_platform"]
        if plat in existing_platforms or item["name"] in existing_names:
            continue
        pid = item["id"]
        if conn.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
            pid = f"pf_{os.urandom(6).hex()}"
        gid = group_by_name.get(item["group_name"])
        udd = config.PROFILES_DIR / pid
        udd.mkdir(mode=0o700, parents=True, exist_ok=True)
        fp = _build_starter_fingerprint_bundle("social", ver_hint=ver_hint, exclude_signatures=used_hw)
        conn.execute(
            """
            INSERT INTO profiles (
              id, name, group_id, proxy_id, tags, remark, os, engine,
              startup_page, startup_urls, social_platform,
              chromium_platform, chromium_user_agent, chromium_webgl,
              chromium_screen, browser_window_size, browser_language, browser_timezone, locale_auto,
              chromium_hardware_concurrency, chromium_device_memory,
              chromium_canvas_noise, chromium_audio_noise, webrtc_policy, geolocation,
              user_data_dir, status, created_at, updated_at
            ) VALUES (?, ?, ?, NULL, ?, ?, 'native', 'chromium', 'custom', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)
            """,
            (
                pid,
                item["name"],
                gid,
                json.dumps(item["tags"], ensure_ascii=False),
                item["remark"],
                json.dumps([item["startup_url"]], ensure_ascii=False),
                plat,
                fp["chromium_platform"],
                fp["chromium_user_agent"],
                fp["chromium_webgl"],
                fp["chromium_screen"],
                fp["browser_window_size"],
                fp["browser_language"],
                fp["browser_timezone"],
                fp["chromium_hardware_concurrency"],
                fp["chromium_device_memory"],
                fp["chromium_canvas_noise"],
                fp["chromium_audio_noise"],
                fp["webrtc_policy"],
                fp["geolocation"],
                str(udd),
                ts,
                ts,
            ),
        )
        inserted += 1

    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('starter_social_profiles_v1', ?)",
        (json.dumps(True),),
    )
    return inserted


def backfill_starter_profile_fingerprints(conn: sqlite3.Connection, *, force: bool = False) -> int:
    """One-time upgrade for pre-existing blank starter profiles (`pf_starter_*`, `pf_default_scraper`).

    Only touches starter windows whose hardware fingerprint fields are still completely empty,
    preserving any bound proxy's language/timezone and never altering user-customized profiles.
    """
    if not force and (
        os.getenv("MOLTSKIN_DISABLE_STARTER_GROUPS") == "1"
        or "PYTEST_CURRENT_TEST" in os.environ
    ):
        return 0
    done = conn.execute("SELECT value FROM settings WHERE key='starter_fingerprints_backfill_v1'").fetchone()
    if done and not force:
        return 0

    rows = conn.execute(
        """
        SELECT p.id, p.proxy_id, p.social_platform, p.browser_language, p.browser_timezone,
               COALESCE(pm.module, '') AS mod
        FROM profiles p
        LEFT JOIN profile_modules pm ON pm.profile_id = p.id
        WHERE (p.id LIKE 'pf_starter_%' OR p.id = 'pf_default_scraper')
          AND p.engine = 'chromium'
          AND COALESCE(p.chromium_platform, '') = ''
          AND COALESCE(p.chromium_webgl, '') = ''
          AND COALESCE(p.chromium_screen, '') = ''
        """
    ).fetchall()

    updated = 0
    if rows:
        from . import chromium_presets

        ver_hint = _starter_chromium_version_hint()
        ts = now()
        used_hw = chromium_presets.load_existing_hardware_signatures(conn)
        for r in rows:
            mods = parse_profile_modules(r["mod"])
            mod_key = "ai_web" if ("ai_web" in mods or str(r["id"]).startswith("pf_starter_ai_")) else (
                "ecommerce" if "ecommerce" in mods else ("scraper" if "scraper" in mods else "social")
            )
            plat_hint = str(r["social_platform"] or "").split(",")[0].strip().lower()
            fp = _build_starter_fingerprint_bundle(
                mod_key,
                ver_hint=ver_hint,
                platform_key=plat_hint,
                exclude_signatures=used_hw,
            )
            lang = r["browser_language"] if (r["proxy_id"] and r["browser_language"]) else fp["browser_language"]
            tz = r["browser_timezone"] if (r["proxy_id"] and r["browser_timezone"]) else fp["browser_timezone"]
            conn.execute(
                """
                UPDATE profiles
                   SET chromium_platform = ?,
                       chromium_user_agent = ?,
                       chromium_webgl = ?,
                       chromium_screen = ?,
                       browser_window_size = ?,
                       browser_language = ?,
                       browser_timezone = ?,
                       chromium_hardware_concurrency = ?,
                       chromium_device_memory = ?,
                       chromium_canvas_noise = ?,
                       chromium_audio_noise = ?,
                       webrtc_policy = CASE WHEN webrtc_policy = 'standard' THEN 'proxy' ELSE webrtc_policy END,
                       geolocation = CASE WHEN geolocation = 'standard' THEN 'auto' ELSE geolocation END,
                       updated_at = ?
                 WHERE id = ?
                """,
                (
                    fp["chromium_platform"],
                    fp["chromium_user_agent"],
                    fp["chromium_webgl"],
                    fp["chromium_screen"],
                    fp["browser_window_size"],
                    lang,
                    tz,
                    fp["chromium_hardware_concurrency"],
                    fp["chromium_device_memory"],
                    fp["chromium_canvas_noise"],
                    fp["chromium_audio_noise"],
                    ts,
                    r["id"],
                ),
            )
            updated += 1

    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('starter_fingerprints_backfill_v1', ?)",
        (json.dumps(True),),
    )
    return updated


def clear_legacy_starter_totp(conn: sqlite3.Connection) -> int:
    """Remove only original starter credentials, within the caller's write transaction."""
    from .secret_store import decrypt, is_encrypted, key_path

    if conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
        return 0
    user_configured = {row[0] for row in conn.execute(
        """SELECT target_id FROM logs
           WHERE action IN ('profile.create', 'profile.duplicate')
              OR (action='profile.update' AND detail LIKE '%"totp_secret"%')"""
    )}
    retry_needed = False

    def is_starter_secret(profile_id, created_at, stored):
        nonlocal retry_needed
        if not isinstance(profile_id, str) or not isinstance(created_at, str) or not isinstance(stored, str):
            return False
        if not stored or profile_id in user_configured:
            return False
        # Only the workspace seeder writes these slot IDs and whole-second UTC timestamps together.
        if not re.fullmatch(r"pf_[0-9]{2}[0-9a-f]{10}", profile_id):
            return False
        digest = _STARTER_TOTP_DIGESTS.get(profile_id[3:5])
        if not digest or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created_at):
            return False
        try:
            raw = decrypt(stored, key_path().read_bytes().strip()) if is_encrypted(stored) else stored
        except (OSError, ValueError):
            retry_needed = True
            return False
        return hashlib.sha256(raw.encode("utf-8")).hexdigest() == digest

    cleared = 0
    for row in conn.execute("SELECT id, created_at, totp_secret FROM profiles WHERE totp_secret != ''").fetchall():
        if is_starter_secret(row["id"], row["created_at"], row["totp_secret"]):
            cleared += conn.execute(
                "UPDATE profiles SET totp_secret='' WHERE id=? AND totp_secret=?",
                (row["id"], row["totp_secret"]),
            ).rowcount
    for row in conn.execute("SELECT id, profile_json FROM trashed_profiles").fetchall():
        try:
            profile = json.loads(row["profile_json"])
        except (TypeError, ValueError):
            continue
        if not isinstance(profile, dict) or profile.get("id") != row["id"]:
            continue
        if is_starter_secret(row["id"], profile.get("created_at"), profile.get("totp_secret")):
            cleared += conn.execute(
                "UPDATE trashed_profiles SET profile_json=json_set(profile_json, '$.totp_secret', '') "
                "WHERE id=? AND profile_json=?",
                (row["id"], row["profile_json"]),
            ).rowcount
    if not retry_needed:
        conn.execute("PRAGMA user_version=1")
    return cleared


def _migrate_trashed_profiles_to_chromium(conn: sqlite3.Connection) -> None:
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trashed_profiles'"
    ).fetchone():
        return
    rows = conn.execute(
        "SELECT id, engine, profile_json FROM trashed_profiles WHERE engine != 'chromium'"
    ).fetchall()
    for row in rows:
        try:
            payload = json.loads(row["profile_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        payload["engine"] = "chromium"
        payload["os"] = "native"
        payload["fingerprint"] = "{}"
        conn.execute(
            "UPDATE trashed_profiles SET engine='chromium', profile_json=? WHERE id=?",
            (json.dumps(payload, ensure_ascii=False), row["id"]),
        )


def _migrate(conn: sqlite3.Connection) -> None:
    """给旧库补齐后加的列并平滑迁移到纯 Chromium 单内核，保持升级不丢数据。"""
    draft_columns = {row["name"] for row in conn.execute("PRAGMA table_info(profile_preset_drafts)")}
    if draft_columns and "selection_id" not in draft_columns:
        conn.execute("ALTER TABLE profile_preset_drafts ADD COLUMN selection_id TEXT")
    proxy_columns = {row["name"] for row in conn.execute("PRAGMA table_info(proxies)")}
    for name, ddl in (
        ("latitude", "REAL"),
        ("longitude", "REAL"),
        ("isp_org", "TEXT"),
        ("ip_type", "TEXT"),
        ("purity_score", "INTEGER"),
        ("usage_label", "TEXT"),
    ):
        if proxy_columns and name not in proxy_columns:
            conn.execute(f"ALTER TABLE proxies ADD COLUMN {name} {ddl}")

    thread_columns = {row["name"] for row in conn.execute("PRAGMA table_info(agent_threads)")}
    for name, ddl in (
        ("title_custom", "INTEGER NOT NULL DEFAULT 0 CHECK (title_custom IN (0,1))"),
        ("pinned", "INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0,1))"),
    ):
        if thread_columns and name not in thread_columns:
            conn.execute(f"ALTER TABLE agent_threads ADD COLUMN {name} {ddl}")
    # Old databases have no pinned column until the migration above.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_threads_pinned_updated ON agent_threads(pinned DESC, updated_at DESC)"
    )

    columns = {row["name"] for row in conn.execute("PRAGMA table_info(profiles)")}
    additions = {
        "browser_version": "TEXT",
        "open_count": "INTEGER NOT NULL DEFAULT 0",
        "engine": "TEXT NOT NULL DEFAULT 'chromium' CHECK (engine IN ('chromium'))",
        "chromium_version": "TEXT NOT NULL DEFAULT ''",
        "chromium_user_agent": "TEXT NOT NULL DEFAULT ''",
        "preview_platform": "TEXT NOT NULL DEFAULT ''",
        "preview_platform_version": "TEXT NOT NULL DEFAULT ''",
        "preview_architecture": "TEXT NOT NULL DEFAULT ''",
        "local_fonts": "TEXT NOT NULL DEFAULT 'standard' CHECK (local_fonts IN ('standard','restricted'))",
        "media_capture": "TEXT NOT NULL DEFAULT 'standard' CHECK (media_capture IN ('standard','blocked'))",
        "geolocation": "TEXT NOT NULL DEFAULT 'standard' CHECK (geolocation IN ('standard','blocked','auto','custom'))",
        "geolocation_latitude": "REAL",
        "geolocation_longitude": "REAL",
        "geolocation_accuracy": "REAL NOT NULL DEFAULT 0",
        "webrtc_policy": "TEXT NOT NULL DEFAULT 'standard' CHECK (webrtc_policy IN ('standard','proxy','disabled'))",
        "hardware_reporting": "TEXT NOT NULL DEFAULT 'standard' CHECK (hardware_reporting IN ('standard','limited'))",
        "canvas_readback": "TEXT NOT NULL DEFAULT 'standard' CHECK (canvas_readback IN ('standard','blocked'))",
        "webgl_debug_info": "TEXT NOT NULL DEFAULT 'standard' CHECK (webgl_debug_info IN ('standard','blocked'))",
        "chromium_js_heap_mb": "INTEGER NOT NULL DEFAULT 0",
        "chromium_mute_audio": "INTEGER NOT NULL DEFAULT 0",
        "chromium_renderer_limit": "INTEGER NOT NULL DEFAULT 0",
        "chromium_hardware_concurrency": "INTEGER NOT NULL DEFAULT 0",
        "chromium_device_memory": "INTEGER NOT NULL DEFAULT 0",
        "chromium_screen": "TEXT NOT NULL DEFAULT ''",
        "chromium_platform": "TEXT NOT NULL DEFAULT ''",
        "chromium_webgl": "TEXT NOT NULL DEFAULT ''",
        "chromium_canvas_noise": "INTEGER NOT NULL DEFAULT 0 CHECK (chromium_canvas_noise IN (0,1))",
        "chromium_audio_noise": "INTEGER NOT NULL DEFAULT 0 CHECK (chromium_audio_noise IN (0,1))",
        "browser_language": "TEXT NOT NULL DEFAULT ''",
        "browser_timezone": "TEXT NOT NULL DEFAULT ''",
        "locale_auto": "INTEGER NOT NULL DEFAULT 1 CHECK (locale_auto IN (0,1))",
        "browser_window_size": "TEXT NOT NULL DEFAULT ''",
        "startup_page": "TEXT NOT NULL DEFAULT 'default' CHECK (startup_page IN ('default','dashboard','blank','restore','custom'))",
        "startup_urls": "TEXT NOT NULL DEFAULT '[]'",
        "block_images": "INTEGER NOT NULL DEFAULT 0 CHECK (block_images IN (0,1))",
        "social_platform": "TEXT NOT NULL DEFAULT ''",
        "account_username": "TEXT NOT NULL DEFAULT ''",
        "account_password": "TEXT NOT NULL DEFAULT ''",
        "totp_secret": "TEXT NOT NULL DEFAULT ''",
        "cookie_robot_warmed_at": "TEXT",
        "pinned_resident": "INTEGER NOT NULL DEFAULT 0 CHECK (pinned_resident IN (0,1))",
        "hibernated_tabs": "TEXT NOT NULL DEFAULT '[]'",
        "hibernated_at": "TEXT",
        "store_guard_enabled": "INTEGER NOT NULL DEFAULT 0 CHECK (store_guard_enabled IN (0,1))",
        "bound_exit_ip": "TEXT NOT NULL DEFAULT ''",
        "external_id": "TEXT NOT NULL DEFAULT ''",
        "sort_order": "INTEGER NOT NULL DEFAULT 0",
        "email_profile_id": "TEXT REFERENCES profiles(id) ON DELETE SET NULL",
        "email_otp_address": "TEXT NOT NULL DEFAULT ''",
        "email_oauth_enc": "TEXT NOT NULL DEFAULT ''",
        "sms_phone": "TEXT NOT NULL DEFAULT ''",
        "badge_text": "TEXT NOT NULL DEFAULT ''",
        "badge_color": "TEXT NOT NULL DEFAULT ''",
        "task_checked_at": "TEXT",
    }
    for name, ddl in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE profiles ADD COLUMN {name} {ddl}")
    scraper_cols = {row["name"] for row in conn.execute("PRAGMA table_info(scraper_jobs)")}
    if scraper_cols and "options_json" not in scraper_cols:
        conn.execute("ALTER TABLE scraper_jobs ADD COLUMN options_json TEXT NOT NULL DEFAULT '{}'")

    profile_ddl_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='profiles'"
    ).fetchone()
    profile_ddl = (profile_ddl_row["sql"] if profile_ddl_row else "") or ""
    has_legacy_rows = bool(
        conn.execute(
            "SELECT 1 FROM profiles WHERE engine != 'chromium' OR os != 'native' LIMIT 1"
        ).fetchone()
    )
    if profile_ddl and (
        "camoufox" in profile_ddl
        or "'auto'" not in profile_ddl
        or "'restore'" not in profile_ddl
        or "DEFAULT 'windows'" in profile_ddl
        or has_legacy_rows
    ):
        conn.commit()
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE profiles__new (
                  id               TEXT PRIMARY KEY,
                  name             TEXT NOT NULL UNIQUE,
                  group_id         TEXT REFERENCES groups(id) ON DELETE SET NULL,
                  proxy_id         TEXT REFERENCES proxies(id) ON DELETE SET NULL,
                  tags             TEXT NOT NULL DEFAULT '[]',
                  remark           TEXT NOT NULL DEFAULT '',
                  os               TEXT NOT NULL DEFAULT 'native',
                  engine           TEXT NOT NULL DEFAULT 'chromium' CHECK (engine IN ('chromium')),
                  chromium_version TEXT NOT NULL DEFAULT '',
                  chromium_user_agent TEXT NOT NULL DEFAULT '',
                  preview_platform TEXT NOT NULL DEFAULT '',
                  preview_platform_version TEXT NOT NULL DEFAULT '',
                  preview_architecture TEXT NOT NULL DEFAULT '',
                  local_fonts      TEXT NOT NULL DEFAULT 'standard' CHECK (local_fonts IN ('standard','restricted')),
                  media_capture    TEXT NOT NULL DEFAULT 'standard' CHECK (media_capture IN ('standard','blocked')),
                  geolocation      TEXT NOT NULL DEFAULT 'standard' CHECK (geolocation IN ('standard','blocked','auto','custom')),
                  geolocation_latitude REAL,
                  geolocation_longitude REAL,
                  geolocation_accuracy REAL NOT NULL DEFAULT 0,
                  webrtc_policy    TEXT NOT NULL DEFAULT 'standard' CHECK (webrtc_policy IN ('standard','proxy','disabled')),
                  hardware_reporting TEXT NOT NULL DEFAULT 'standard' CHECK (hardware_reporting IN ('standard','limited')),
                  canvas_readback  TEXT NOT NULL DEFAULT 'standard' CHECK (canvas_readback IN ('standard','blocked')),
                  webgl_debug_info TEXT NOT NULL DEFAULT 'standard' CHECK (webgl_debug_info IN ('standard','blocked')),
                  chromium_js_heap_mb INTEGER NOT NULL DEFAULT 0,
                  chromium_mute_audio INTEGER NOT NULL DEFAULT 0,
                  chromium_renderer_limit INTEGER NOT NULL DEFAULT 0,
                  chromium_hardware_concurrency INTEGER NOT NULL DEFAULT 0,
                  chromium_device_memory INTEGER NOT NULL DEFAULT 0,
                  browser_language TEXT NOT NULL DEFAULT '',
                  browser_timezone TEXT NOT NULL DEFAULT '',
                  locale_auto      INTEGER NOT NULL DEFAULT 1 CHECK (locale_auto IN (0,1)),
                  browser_window_size TEXT NOT NULL DEFAULT '',
                  chromium_screen TEXT NOT NULL DEFAULT '',
                  chromium_platform TEXT NOT NULL DEFAULT '',
                  chromium_webgl TEXT NOT NULL DEFAULT '',
                  chromium_canvas_noise INTEGER NOT NULL DEFAULT 0 CHECK (chromium_canvas_noise IN (0,1)),
                  chromium_audio_noise INTEGER NOT NULL DEFAULT 0 CHECK (chromium_audio_noise IN (0,1)),
                  startup_page     TEXT NOT NULL DEFAULT 'default' CHECK (startup_page IN ('default','dashboard','blank','restore','custom')),
                  startup_urls     TEXT NOT NULL DEFAULT '[]',
                  block_images     INTEGER NOT NULL DEFAULT 0 CHECK (block_images IN (0,1)),
                  social_platform  TEXT NOT NULL DEFAULT '',
                  account_username TEXT NOT NULL DEFAULT '',
                  account_password TEXT NOT NULL DEFAULT '',
                  totp_secret      TEXT NOT NULL DEFAULT '',
                  email_profile_id TEXT REFERENCES profiles(id) ON DELETE SET NULL,
                  email_otp_address TEXT NOT NULL DEFAULT '',
                  email_oauth_enc  TEXT NOT NULL DEFAULT '',
                  sms_phone        TEXT NOT NULL DEFAULT '',
                  badge_text       TEXT NOT NULL DEFAULT '',
                  badge_color      TEXT NOT NULL DEFAULT '',
                  cookie_robot_warmed_at TEXT,
                  pinned_resident  INTEGER NOT NULL DEFAULT 0 CHECK (pinned_resident IN (0,1)),
                  hibernated_tabs  TEXT NOT NULL DEFAULT '[]',
                  hibernated_at    TEXT,
                  store_guard_enabled INTEGER NOT NULL DEFAULT 0 CHECK (store_guard_enabled IN (0,1)),
                  bound_exit_ip    TEXT NOT NULL DEFAULT '',
                  external_id      TEXT NOT NULL DEFAULT '',
                  browser_version  TEXT,
                  fingerprint      TEXT NOT NULL DEFAULT '{}',
                  user_data_dir    TEXT NOT NULL,
                  headless         INTEGER NOT NULL DEFAULT 0,
                  status           TEXT NOT NULL DEFAULT 'draft',
                  last_session_id  TEXT,
                  last_opened_at   TEXT,
                  task_checked_at  TEXT,
                  open_count       INTEGER NOT NULL DEFAULT 0,
                  created_at       TEXT NOT NULL,
                  updated_at       TEXT NOT NULL
                )
                """
            )
            existing_cols = [r["name"] for r in conn.execute("PRAGMA table_info(profiles)")]
            new_cols = {r["name"] for r in conn.execute("PRAGMA table_info(profiles__new)")}
            shared = [c for c in existing_cols if c in new_cols]
            quoted = ", ".join(f'"{c}"' for c in shared)
            select_exprs = []
            for col in shared:
                if col == "engine":
                    select_exprs.append("'chromium' AS \"engine\"")
                elif col == "os":
                    select_exprs.append("'native' AS \"os\"")
                elif col == "fingerprint":
                    select_exprs.append("CASE WHEN engine = 'chromium' THEN \"fingerprint\" ELSE '{}' END AS \"fingerprint\"")
                else:
                    select_exprs.append(f'"{col}"')
            conn.execute(
                f"INSERT INTO profiles__new ({quoted}) SELECT {', '.join(select_exprs)} FROM profiles"
            )
            conn.execute("DROP TABLE profiles")
            conn.execute("ALTER TABLE profiles__new RENAME TO profiles")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_status ON profiles(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_group  ON profiles(group_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_proxy  ON profiles(proxy_id)")
            _migrate_trashed_profiles_to_chromium(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON")
    else:
        _migrate_trashed_profiles_to_chromium(conn)

    session_columns = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)")}
    if "browser_version" not in session_columns:
        conn.execute("ALTER TABLE sessions ADD COLUMN browser_version TEXT")

    schedule_columns = {row["name"] for row in conn.execute("PRAGMA table_info(schedules)")}
    schedule_additions = {
        "mode": "TEXT NOT NULL DEFAULT 'daily'",
        "interval_minutes": "INTEGER NOT NULL DEFAULT 60",
        "warmup_preset": "TEXT NOT NULL DEFAULT 'social_global'",
        "task_config": "TEXT NOT NULL DEFAULT '{}'",
        "permissions": "TEXT NOT NULL DEFAULT '{}'",
    }
    for name, ddl in schedule_additions.items():
        if schedule_columns and name not in schedule_columns:
            conn.execute(f"ALTER TABLE schedules ADD COLUMN {name} {ddl}")

    sch_master = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='schedules'"
    ).fetchone()
    if sch_master and sch_master["sql"] and "'ai_agent'" not in sch_master["sql"]:
        conn.execute("DROP TABLE IF EXISTS schedules__new")
        conn.execute(
            """
            CREATE TABLE schedules__new (
              id               TEXT PRIMARY KEY,
              name             TEXT NOT NULL,
              action           TEXT NOT NULL CHECK (action IN ('launch','stop','hibernate','warmup','social_warmup','custom_flow','ai_agent','proxy_check')),
              mode             TEXT NOT NULL DEFAULT 'daily',
              interval_minutes INTEGER NOT NULL DEFAULT 60,
              warmup_preset    TEXT NOT NULL DEFAULT 'social_global',
              time_of_day      TEXT NOT NULL,
              weekdays         TEXT NOT NULL DEFAULT '[1,2,3,4,5,6,7]',
              target_type      TEXT NOT NULL DEFAULT 'all',
              target_ids       TEXT NOT NULL DEFAULT '[]',
              task_config      TEXT NOT NULL DEFAULT '{}',
              permissions      TEXT NOT NULL DEFAULT '{}',
              enabled          INTEGER NOT NULL DEFAULT 1,
              last_run_at      TEXT,
              last_result      TEXT,
              created_at       TEXT NOT NULL,
              updated_at       TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO schedules__new (
              id, name, action, mode, interval_minutes, warmup_preset, time_of_day, weekdays,
              target_type, target_ids, task_config, permissions, enabled, last_run_at, last_result, created_at, updated_at
            )
            SELECT id, name, action, mode, interval_minutes, warmup_preset, time_of_day, weekdays,
                   target_type, target_ids, task_config, permissions, enabled, last_run_at, last_result, created_at, updated_at
            FROM schedules
            """
        )
        conn.execute("DROP TABLE schedules")
        conn.execute("ALTER TABLE schedules__new RENAME TO schedules")

    for table, fields in (
        ("schedules", (("version", 1), ("run_owner", 0))),
        ("ops_calendar_tasks", (("run_owner", 0), ("review_required", 0))),
    ):
        current = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, default in fields:
            if current and name not in current:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} INTEGER NOT NULL DEFAULT {default}")

    mem_columns = {row["name"] for row in conn.execute("PRAGMA table_info(agent_window_memories)")}
    mem_additions = {
        "sop_playbook": "TEXT NOT NULL DEFAULT ''",
        "sop_updated_at": "TEXT NOT NULL DEFAULT ''",
        "sop_runs_since": "INTEGER NOT NULL DEFAULT 0",
    }
    for name, ddl in mem_additions.items():
        if mem_columns and name not in mem_columns:
            conn.execute(f"ALTER TABLE agent_window_memories ADD COLUMN {name} {ddl}")

    ecom_store_cols = {row["name"] for row in conn.execute("PRAGMA table_info(ecommerce_stores)")}
    for name, ddl in (
        ("pending_payout", "REAL NOT NULL DEFAULT 0.0"),
        ("return_rate", "REAL NOT NULL DEFAULT 0.0"),
        ("acos", "REAL NOT NULL DEFAULT 0.0"),
    ):
        if ecom_store_cols and name not in ecom_store_cols:
            conn.execute(f"ALTER TABLE ecommerce_stores ADD COLUMN {name} {ddl}")

    ecom_lst_cols = {row["name"] for row in conn.execute("PRAGMA table_info(ecommerce_listing_monitors)")}
    for name, ddl in (
        ("hijacker_names", "TEXT NOT NULL DEFAULT ''"),
        ("review_count", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if ecom_lst_cols and name not in ecom_lst_cols:
            conn.execute(f"ALTER TABLE ecommerce_listing_monitors ADD COLUMN {name} {ddl}")

    cal_cols = {row["name"] for row in conn.execute("PRAGMA table_info(ops_calendar_tasks)")}
    if cal_cols and "publish_mode" not in cal_cols:
        conn.execute("ALTER TABLE ops_calendar_tasks ADD COLUMN publish_mode TEXT NOT NULL DEFAULT 'auto'")
    if cal_cols and "evidence_screenshot" not in cal_cols:
        conn.execute("ALTER TABLE ops_calendar_tasks ADD COLUMN evidence_screenshot TEXT NOT NULL DEFAULT ''")
    if cal_cols and "version" not in cal_cols:
        conn.execute("ALTER TABLE ops_calendar_tasks ADD COLUMN version INTEGER NOT NULL DEFAULT 1")

    if "locale_auto" not in columns:
        # Preserve manual overrides on pre-existing profiles whose timezone was set without matching their proxy.
        conn.execute(
            """
            UPDATE profiles
               SET locale_auto = 0
             WHERE COALESCE(browser_timezone, '') != ''
               AND (
                     proxy_id IS NULL
                     OR browser_timezone != COALESCE((SELECT timezone FROM proxies WHERE proxies.id = profiles.proxy_id), '')
                   )
            """
        )


def get_settings(defaults: dict[str, Any], *, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Read a group of settings in one statement, without caching across requests."""
    if not defaults:
        return {}
    if conn is None:
        with session() as owned:
            return get_settings(defaults, conn=owned)
    result = {key: config.DEFAULTS.get(key, default) for key, default in defaults.items()}
    placeholders = ",".join("?" for _ in defaults)
    for row in conn.execute(f"SELECT key, value FROM settings WHERE key IN ({placeholders})", tuple(defaults)):
        key = row["key"]
        try:
            result[key] = json.loads(row["value"])
        except json.JSONDecodeError:
            result[key] = defaults[key]
    return result


def get_setting(key: str, default: Any = None) -> Any:
    return get_settings({key: default})[key]


def set_setting(key: str, value: Any) -> None:
    with session() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )


def log(action: str, target_id: str | None = None, detail: Any = None, actor: str = "local") -> None:
    with session() as conn:
        conn.execute(
            "INSERT INTO logs(actor, action, target_id, detail, created_at) VALUES (?, ?, ?, ?, ?)",
            (actor, action, target_id, json.dumps(detail or {}, ensure_ascii=False), now()),
        )


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def available_profile_name(conn: sqlite3.Connection, base: str, suffix: str = "") -> str:
    """Allocate a display name while the caller holds the database write lock."""
    index = 1
    while True:
        ending = suffix if index == 1 else f"{suffix} ({index})"
        name = base[:120 - len(ending)] + ending
        if not conn.execute("SELECT 1 FROM profiles WHERE name=?", (name,)).fetchone():
            return name
        index += 1
