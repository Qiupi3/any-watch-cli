from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class MediaType(str, Enum):
    MOVIE = "movie"
    SERIES = "series"
    ANIME = "anime"
    DRAMA = "drama"


@dataclass
class SubtitleTrack:
    url: str
    label: str = "English"  # "Indonesian", "English", etc.
    lang: str = "eng"       # "ind", "eng", etc.

    def __str__(self) -> str:
        return f"{self.label} ({self.lang}): {self.url}"


@dataclass
class MediaItem:
    id: str  # unique ID, path, or URL
    title: str  # Display title
    provider: str  # e.g. "FlixHQ", "HiAnime", "DramaCool"
    media_type: MediaType  # movie, series, anime, drama
    year: str | None = None
    category: str = "General"  # e.g. "Movie/Series", "Anime", "Drama"
    tags: list[str] = field(default_factory=list)  # genre / tags from the site
    nsfw: bool = False  # whether the item is flagged as adult / NSFW
    thumbnail: str | None = None  # poster / cover image URL
    description: str | None = None  # synopsis / plot summary
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def display_tag(self) -> str:
        """Formatted tag for pooler selection, e.g. [FlixHQ | TV] Queen of Tears (2024) [Action, Drama]"""
        tag = f"[{self.provider} | {self.media_type.value.upper()}]"
        yr = f" ({self.year})" if self.year else ""
        # Avoid doubling the year when it is already part of the title.
        if yr and yr in self.title:
            yr = ""
        tg = f" [{', '.join(self.tags)}]" if self.tags else ""
        nsfw_marker = " [NSFW]" if self.nsfw else ""
        return f"{tag} {self.title}{yr}{tg}{nsfw_marker}"


@dataclass
class EpisodeItem:
    id: str  # episode data id, path, or url
    number: str  # e.g. "1", "12", "16.1"
    title: str  # title or "Episode 1"
    season: int = 1
    media_title: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        if self.title and self.title.lower() != f"episode {self.number}".lower():
            return f"EP {self.number} - {self.title}"
        return f"Episode {self.number}"


@dataclass
class StreamInfo:
    url: str  # direct m3u8 or mp4
    title: str  # media title for player display
    referer: str = ""
    subtitles: list[SubtitleTrack] = field(default_factory=list)  # softsub tracks
    quality: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


# How many playable mirrors a provider keeps: the first one is played, the
# rest are retried automatically when the player rejects the link.
MAX_ALTERNATES = 3


def with_alternates(found: list[StreamInfo]) -> StreamInfo:
    """Return the first playable stream plus the others as retry candidates."""
    if not found:
        raise ValueError("with_alternates() needs at least one stream")
    primary = found[0]
    primary.extra = {
        **(primary.extra or {}),
        "alternates": [
            {"url": s.url, "referer": s.referer, "subtitles": s.subtitles}
            for s in found[1:]
        ],
    }
    return primary


class BaseProvider(ABC):
    name: str = "base"
    category: str = "General"
    base_urls: tuple[str, ...] = ()

    @abstractmethod
    async def search(self, query: str) -> list[MediaItem]:
        """Search media asynchronously"""
        pass

    @abstractmethod
    async def get_episodes(
        self, item: MediaItem, season: int | None = None
    ) -> list[EpisodeItem]:
        """Get list of episodes for the media item"""
        pass

    @abstractmethod
    async def get_stream(
        self, episode: EpisodeItem, quality: str | None = None
    ) -> StreamInfo:
        """Extract stream URL and subtitles for an episode"""
        pass


# Keywords that, when found in tags/title, mark an item as NSFW / adult.
_NSFW_KEYWORDS = (
    "hentai",
    "ecchi",
    "xxx",
    "porn",
    "porno",
    "18+",
    "adult",
    "nsfw",
    "uncensored",
    "sex",
    "nude",
    "naked",
    "boobs",
    "tits",
    "dick",
    "cock",
    "pussy",
    "milf",
    "yaoi",
    "yuri",
    "futanari",
    "lolicon",
    "shotacon",
    "incest",
    "rape",
    "bokep",
    "mesum",
)


def is_nsfw_item(item: MediaItem) -> bool:
    """Return True when the item is explicitly flagged NSFW or its tags/title
    contain adult keywords."""
    if item.nsfw:
        return True
    haystack = " ".join(item.tags + [item.title]).lower()
    return any(kw in haystack for kw in _NSFW_KEYWORDS)
