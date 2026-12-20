"""Backward-compatible re-export; the Social Ops router now mounts via ``moltskin.plugins.social``."""

from moltskin.plugins.social.router import router

__all__ = ["router"]
