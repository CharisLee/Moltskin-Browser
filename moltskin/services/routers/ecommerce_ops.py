"""Backward-compatible re-export; the Ecommerce router now mounts via ``moltskin.plugins.ecommerce``."""

from moltskin.plugins.ecommerce.router import router

__all__ = ["router"]
