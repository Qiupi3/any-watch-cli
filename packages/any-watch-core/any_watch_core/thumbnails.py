from __future__ import annotations

import base64
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional


def _get_config():
    """Lazy import of get_config to avoid any import-order issues."""
    from .config import get_config

    return get_config


class ThumbRenderer:
    """
    Detects and uses the best available terminal image renderer.

    Priority:
      1. Native terminal image protocol (iTerm2 OSC 1337, kitty graphics).
      2. External binary renderers that emit real pixels (viu, catimg) —
         no ASCII art.
      3. Placeholder (no image).
    """

    def __init__(self) -> None:
        self.mode: str = "placeholder"  # iterm2 | kitty | viu | catimg | placeholder
        self.cmd: list[str] = []

    # ------------------------------------------------------------------ detect

    def detect(self) -> str:
        """Pick a renderer. Returns the mode string."""
        if os.environ.get("ANY_WATCH_NO_THUMBS") in ("1", "true", "yes", "on"):
            return "placeholder"

        # User override.
        forced = os.environ.get("ANY_WATCH_THUMB_RENDERER", "").strip().lower()
        if forced in ("iterm2", "kitty", "viu", "catimg", "off", "placeholder"):
            if forced in ("off", "placeholder"):
                return "placeholder"
            self.mode = forced
            self._setup(forced)
            return forced

        # Config-level disable.
        try:
            cfg = _get_config()()
        except Exception:  # pragma: no cover — config is best-effort
            cfg = None
        if cfg is not None and not getattr(cfg, "render_thumbnails", True):
            return "placeholder"

        # 1. Native terminal protocols (no external binary).
        term = os.environ.get("TERM", "").lower()
        term_program = os.environ.get("TERM_PROGRAM", "").lower()
        lc_terminal = os.environ.get("LC_TERMINAL", "").lower()
        kitty_id = os.environ.get("KITTY_WINDOW_ID", "")

        if term_program == "iterm.app" or lc_terminal == "iterm2":
            self.mode = "iterm2"
            return "iterm2"

        if kitty_id or term == "xterm-kitty" or term_program in (
            "wezterm",
            "ghostty",
        ):
            self.mode = "kitty"
            self.cmd = ["kitten", "icat"] if shutil.which("kitten") else []
            return "kitty"

        # 2. External renderers — real pixels only, no ASCII art.
        for cmd, name in ((["viu"], "viu"), (["catimg"], "catimg")):
            if shutil.which(cmd[0]):
                self.mode = name
                self.cmd = cmd
                return name

        return "placeholder"

    def _setup(self, name: str) -> None:
        self.cmd = []
        if name == "viu":
            self.cmd = ["viu"] if shutil.which("viu") else []
        elif name == "catimg":
            self.cmd = ["catimg"] if shutil.which("catimg") else []

    # ------------------------------------------------------------------ public

    @property
    def available(self) -> bool:
        return self.mode not in ("placeholder", "off")

    def render(self, image_path: str) -> Optional[str]:
        """
        Render an image file into an ANSI string.

        Returns the escape / ANSI block to print, or ``None`` when rendering
        is not possible or fails. Never raises.
        """
        if self.mode == "placeholder" or not image_path:
            return None
        try:
            if self.mode == "iterm2":
                return self._render_iterm2(image_path)
            if self.mode == "kitty":
                return self._render_kitty(image_path)
            if self.mode in ("viu", "catimg"):
                return self._render_external(image_path)
        except Exception:  # noqa: BLE001 — rendering is best-effort
            pass
        return None

    # --------------------------------------------------------------- iTerm2

    def _render_iterm2(self, image_path: str) -> Optional[str]:
        """Inline image via iTerm2 OSC 1337."""
        try:
            data = Path(image_path).read_bytes()
        except Exception:
            return None
        b64 = base64.b64encode(data).decode("ascii")
        try:
            cols, rows = shutil.get_terminal_size(fallback=(80, 24))
        except Exception:
            cols, rows = 80, 24
        width_px = cols * 9   # rough char-cell width
        height_px = rows * 18  # rough char-cell height
        return (
            "\033]1337;File=inline=1;width=%dpx;height=%dpx;"
            "preserveAspectRatio=0:%s\007"
        ) % (width_px, height_px, b64)

    # --------------------------------------------------------------- kitty

    def _render_kitty(self, image_path: str) -> Optional[str]:
        """Prefer ``kitten icat`` (handles the protocol); else skip."""
        if self.cmd:
            try:
                proc = subprocess.run(
                    self.cmd + [image_path],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if proc.returncode == 0 and proc.stdout:
                    return proc.stdout
            except Exception:
                pass
        return None

    # ---------------------------------------------------------- external bin

    def _render_external(self, image_path: str) -> Optional[str]:
        """Run viu / catimg on the cached image file."""
        if not self.cmd:
            return None
        try:
            proc = subprocess.run(
                self.cmd + [image_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode != 0 or not proc.stdout:
                return None
            return proc.stdout
        except Exception:  # noqa: BLE001 — best-effort
            return None


# --------------------------------------------------------------------------- module state

_renderer: Optional[ThumbRenderer] = None


def get_renderer() -> ThumbRenderer:
    """Return the singleton renderer, detecting on first call."""
    global _renderer
    if _renderer is None:
        _renderer = ThumbRenderer()
        _renderer.detect()
    return _renderer


def thumb_hint() -> str:
    """One-time recommendation when no renderer is available."""
    return (
        "[!] No terminal image renderer found. For inline thumbnails install:\n"
        "    macOS : brew install viu  (or: brew install catimg)\n"
        "    Linux : sudo apt install catimg\n"
        "    Termux: pkg install catimg\n"
    )
