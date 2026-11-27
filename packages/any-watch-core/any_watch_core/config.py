from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path


@dataclass
class Config:
    player: str = "mpv"  # mpv, iina, vlc
    quality: str = "auto"
    sub_language: str = "eng"  # eng (English) or ind (Indonesian)
    stream_provider: str = "auto"
    # Auto-check the published version manifest once a day (bool).
    check_updates: bool = True
    # Optional overrides for the update manifest / wheel index.
    update_url: str = ""
    wheel_index: str = ""
    # Hide NSFW / adult-tagged search results (bool).
    filter_nsfw: bool = True
    # Render inline thumbnails in visual selection mode (bool).
    render_thumbnails: bool = True


def _get_config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "any-watch"
    return Path.home() / ".config" / "any-watch"


CONFIG_DIR = _get_config_dir()
CONFIG_FILE = CONFIG_DIR / "config.json"


def get_config() -> Config:
    """Load configuration from disk, creating default if not found."""
    if not CONFIG_FILE.exists():
        cfg = Config()
        save_config(cfg)
        return cfg

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        known = {field.name for field in fields(Config)}
        return Config(**{k: v for k, v in data.items() if k in known})
    except Exception:
        return Config()


def save_config(cfg: Config) -> None:
    """Save configuration to disk."""
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(asdict(cfg), f, indent=2)
    except Exception:
        pass
