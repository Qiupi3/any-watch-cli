"""Version for the any-watch-web package."""

try:
    from any_watch_core.version import __version__
except ImportError:  # pragma: no cover - core is a hard dependency at runtime
    __version__ = "0.0.0"
