"""Backward-compatible re-export; the AI Web router now mounts via ``moltskin.plugins.ai_web``."""

from moltskin.plugins.ai_web.router import router

__all__ = ["router"]
