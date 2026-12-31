from __future__ import annotations

"""Dramacool provider.

Search and title metadata come from the public Dramacool HTML site. Episode
pages embed a KissKH episode id (``https://2ivdeo.buzz/kisskh/<id>``); playback
is resolved through KissKH's public episode API using the shared ``kkey``
helpers in :mod:`any_watch_drama.kisskh`.
"""

import re
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import httpx

from any_watch_core.base import (
    BaseProvider,
    EpisodeItem,
    MediaItem,
    MediaType,
    StreamInfo,
)
from any_watch_core.extract import (
    DEFAULT_HEADERS,
    fetch_first,
    parse_year,
    resolve_stream,
    sort_key,
)

from .kisskh import KissKHProvider

DRAMACOOL_BASE_URLS = (
    "https://wxx.dramacool.com.tr",
    "https://dramacool.com.tr",
)

_KISSKH_ID_RE = re.compile(r"(?:/kisskh/|kisskh/)(\d+)", re.IGNORECASE)
_EPISODE_RE = re.compile(r"-episode-(\d+)/?(?:[?#]|$)", re.IGNORECASE)
_PLACEHOLDER_IMAGE = "grey.gif"


def _clean_title(text: str) -> str:
    title = re.sub(r"\s+", " ", text or "").strip()
    title = re.sub(r"\s*\((?:19|20)\d{2}\)\s*$", "", title)
    return title.strip(" -–—|")


def _image_url(node, base: str) -> Optional[str]:
    image = node.select_one("img") if node is not None else None
    if image is None:
        return None
    for attr in ("data-original", "data-src", "src"):
        value = (image.get(attr) or "").strip()
        if value and _PLACEHOLDER_IMAGE not in value:
            return urljoin(base, value)
    return None


def _episode_number(href: str, fallback: str = "") -> str:
    match = _EPISODE_RE.search(href or "")
    if match:
        return match.group(1)
    return fallback


class DramacoolProvider(BaseProvider):
    name = "Dramacool"
    category = "Drama"
    base_urls = DRAMACOOL_BASE_URLS

    async def search(self, query: str) -> list[MediaItem]:
        results: list[MediaItem] = []
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS, timeout=20, follow_redirects=True
        ) as client:
            response, base = await fetch_first(
                client, self.base_urls, "/", params={"s": query}
            )
            if response is None:
                return results

            soup = BeautifulSoup(response.text, "html.parser")
            scope = (
                soup.select_one(".tab-content.left-tab-1.selected")
                or soup.select_one(".content-left .tab-content.selected")
                or soup
            )
            seen: set[str] = set()

            for card in scope.select("ul.list-episode-item li"):
                anchor = (
                    card.select_one("a[href*='/drama-detail/']")
                    or card.select_one("a[href]")
                )
                if anchor is None:
                    continue
                href = urljoin(base, anchor.get("href", ""))
                if "/drama-detail/" not in href or href in seen:
                    continue

                title_el = card.select_one("h3.title")
                raw_title = (
                    title_el.get_text(" ", strip=True)
                    if title_el is not None
                    else anchor.get("title", "") or card.get_text(" ", strip=True)
                )
                title = _clean_title(raw_title)
                if len(title) < 2:
                    continue

                seen.add(href)
                alt = ""
                image = card.select_one("img")
                if image is not None:
                    alt = image.get("alt") or image.get("title") or ""
                year = parse_year(raw_title) or parse_year(alt)

                results.append(
                    MediaItem(
                        id=href,
                        title=title,
                        provider=self.name,
                        media_type=MediaType.DRAMA,
                        year=year or None,
                        category=self.category,
                        thumbnail=_image_url(card, base),
                        extra={"raw_title": raw_title},
                    )
                )

        return results

    async def get_episodes(
        self, item: MediaItem, season: int | None = None
    ) -> list[EpisodeItem]:
        episodes: list[EpisodeItem] = []
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS, timeout=20, follow_redirects=True
        ) as client:
            response = await client.get(item.id)
            if response.status_code >= 400 or not response.text.strip():
                raise RuntimeError(
                    f"{self.name} could not load the title page: HTTP "
                    f"{response.status_code}"
                )

            soup = BeautifulSoup(response.text, "html.parser")
            self._enrich_item(item, soup, str(response.url))
            anchors = list(soup.select("ul.all-episode li a[href]"))
            if not anchors:
                anchors = [
                    anchor
                    for anchor in soup.find_all("a", href=True)
                    if _EPISODE_RE.search(anchor.get("href", ""))
                ]

            seen: set[str] = set()
            for index, anchor in enumerate(anchors, start=1):
                href = urljoin(str(response.url), anchor.get("href", ""))
                if href in seen:
                    continue
                number = _episode_number(href, fallback=str(index))
                seen.add(href)
                episodes.append(
                    EpisodeItem(
                        id=href,
                        number=number,
                        title=f"Episode {number}",
                        season=season or 1,
                        media_title=item.title,
                    )
                )

        episodes.sort(key=lambda ep: sort_key(ep.number))
        return episodes

    @staticmethod
    def _enrich_item(item: MediaItem, soup: BeautifulSoup, page_url: str) -> None:
        details = soup.select_one(".details") or soup
        if not item.thumbnail:
            item.thumbnail = _image_url(details.select_one(".img") or details, page_url)

        info = details.select_one(".info") or details
        description = ""
        label = info.find(
            "span", string=re.compile(r"^\s*Description\s*:?\s*$", re.IGNORECASE)
        )
        if label is not None:
            label_p = label.find_parent("p")
            next_p = label_p.find_next_sibling("p") if label_p else None
            if next_p is not None:
                description = next_p.get_text(" ", strip=True)
        if not description:
            for paragraph in info.find_all("p"):
                if paragraph.find("span") is not None:
                    continue
                text = paragraph.get_text(" ", strip=True)
                if len(text) >= 40:
                    description = text
                    break
        if description:
            item.description = description

        display = info.get_text(" ", strip=True)
        released = re.search(r"Released:\s*((?:19|20)\d{2})", display)
        if released:
            item.year = released.group(1)
        country = re.search(r"Country:\s*([A-Za-z ]+?)(?:\s+Status:|\s+Released:|$)", display)
        if country:
            item.tags = [country.group(1).strip()]

    async def get_stream(
        self, episode: EpisodeItem, quality: str | None = None
    ) -> StreamInfo:
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS, timeout=25, follow_redirects=True
        ) as client:
            response = await client.get(episode.id)
            if response.status_code >= 400 or not response.text.strip():
                raise RuntimeError(
                    f"{self.name} could not load the episode page: HTTP "
                    f"{response.status_code}"
                )

            page = response.text
            soup = BeautifulSoup(page, "html.parser")
            embeds: list[str] = []
            for node in soup.select("[data-video], iframe[src]"):
                value = (node.get("data-video") or node.get("src") or "").strip()
                if not value:
                    continue
                embed = urljoin(str(response.url), value)
                if embed not in embeds:
                    embeds.append(embed)

            kisskh_id = ""
            for candidate in embeds + [page]:
                match = _KISSKH_ID_RE.search(candidate)
                if match:
                    kisskh_id = match.group(1)
                    break

            if kisskh_id:
                kisskh_episode = EpisodeItem(
                    id=kisskh_id,
                    number=episode.number,
                    title=episode.title,
                    season=episode.season,
                    media_title=episode.media_title,
                )
                try:
                    stream = await KissKHProvider().get_stream(
                        kisskh_episode, quality=quality
                    )
                except Exception as exc:  # noqa: BLE001 - preserve provider context
                    raise RuntimeError(
                        f"{self.name} could not resolve playback for "
                        f"'{episode.media_title}' {episode.display_name}: {exc}"
                    ) from exc

                stream.title = (
                    f"{episode.media_title} - {episode.display_name}"
                    if episode.media_title
                    else episode.display_name
                )
                stream.extra = {
                    **(stream.extra or {}),
                    "dramacool_episode_url": episode.id,
                    "kisskh_episode_id": kisskh_id,
                    "playback_via": "KissKH",
                }
                return stream

            # Non-KissKH players are uncommon here; try the shared resolver so
            # direct/alternate embeds still work when available.
            for embed in embeds:
                stream_url, referer, subtitles = await resolve_stream(
                    client, embed, referer=str(response.url)
                )
                if stream_url:
                    return StreamInfo(
                        url=stream_url,
                        title=(
                            f"{episode.media_title} - {episode.display_name}"
                            if episode.media_title
                            else episode.display_name
                        ),
                        referer=referer or str(response.url),
                        subtitles=subtitles,
                        quality=quality,
                    )

            raise RuntimeError(
                f"{self.name} episode does not expose a supported KissKH player. "
                "Try another episode or drama site."
            )
