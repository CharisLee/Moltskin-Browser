"""Optional background silent quota sync worker controlled by plugin lifespan hooks."""

from __future__ import annotations

import logging
import os
from threading import Event, Lock, Thread
import time

from . import store

logger = logging.getLogger("moltskin.plugins.ai_accounts")

_LOCK = Lock()
_STOP_EVENT: Event | None = None
_WORKER_THREAD: Thread | None = None


def _sync_loop(stop_event: Event) -> None:
    last_run = 0.0
    while not stop_event.wait(30.0):
        try:
            cfg = store.get_plugin_settings()
            interval_mins = int(cfg.get("sync_interval_mins") or 0)
            if interval_mins <= 0:
                continue
            now = time.monotonic()
            if last_run > 0 and (now - last_run) < interval_mins * 60.0:
                continue
            last_run = now
            store.refresh_all_quotas(provider_id="all", allow_network=True)
        except Exception as exc:  # noqa: BLE001 - background worker must never crash host
            logger.debug("AI accounts background sync skipped: %s", exc)


def start() -> None:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    global _STOP_EVENT, _WORKER_THREAD
    with _LOCK:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return
        _STOP_EVENT = Event()
        _WORKER_THREAD = Thread(
            target=_sync_loop,
            args=(_STOP_EVENT,),
            name="moltskin-ai-accounts-sync",
            daemon=True,
        )
        _WORKER_THREAD.start()


def stop() -> None:
    global _STOP_EVENT, _WORKER_THREAD
    with _LOCK:
        if _STOP_EVENT is not None:
            _STOP_EVENT.set()
            _STOP_EVENT = None
        _WORKER_THREAD = None
