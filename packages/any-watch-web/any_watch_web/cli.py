#!/usr/bin/env python3
"""any-watch-web — launch the Netflix-style browser UI."""
from __future__ import annotations

import argparse
import sys

from .server import serve
from .version import __version__


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="any-watch-web",
        description="Netflix-style web UI for the any-watch streaming engine.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Interface to bind (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Port to listen on (default: 8765)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open the web UI in the default browser",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    args = parser.parse_args(argv)

    try:
        serve(host=args.host, port=args.port, open_browser=args.open)
    except OSError as exc:
        print(f"[!] Could not start web server on {args.host}:{args.port}: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
