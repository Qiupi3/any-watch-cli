#!/usr/bin/env python3
"""any-watch-drama — KDrama/CDrama from KissKH, Dramacool, Nontongo, and more."""
from __future__ import annotations

from any_watch_core.app import run_category_app


def main(argv: list[str] | None = None) -> None:
    run_category_app(
        "drama",
        argv,
        prog="any-watch-drama",
        description=(
            "Stream Korean and Chinese dramas 📺 — KissKH, Dramacool, "
            "Nontongo, NaraShika and more."
        ),
    )


if __name__ == "__main__":
    main()
