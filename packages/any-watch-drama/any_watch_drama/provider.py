from __future__ import annotations

"""Backwards-compatible drama provider alias.

The modern Dramacool source lives in :mod:`any_watch_drama.dramacool` and is
registered as ``DramacoolProvider``. ``DramaProvider`` is kept as an alias for
code that imports the old name, pointing at the stable KissKH API provider.
"""

from .kisskh import KissKHProvider


class DramaProvider(KissKHProvider):
    """Legacy alias: the old provider name now points at KissKH."""


__all__ = ["DramaProvider", "KissKHProvider"]
