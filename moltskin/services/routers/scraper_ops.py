"""Backward-compatible re-export; the Data Scraper router now mounts via ``moltskin.plugins.scraper``."""

from moltskin.plugins.scraper.router import router

__all__ = ["router"]
