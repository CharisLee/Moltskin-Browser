__version__ = "1.0.14"

__all__ = [
    "__version__",
    "MoltskinClient",
    "MoltskinError",
    "StandaloneBrowser",
    "ensure_kernel",
    "install_kernel",
    "launch_browser",
]


def __getattr__(name: str):
    if name in ("MoltskinClient", "MoltskinError"):
        from . import client

        return getattr(client, name)
    if name in ("StandaloneBrowser", "ensure_kernel", "install_kernel", "launch_browser"):
        from . import standalone

        return getattr(standalone, name)
    raise AttributeError(f"module 'moltskin' has no attribute {name!r}")
