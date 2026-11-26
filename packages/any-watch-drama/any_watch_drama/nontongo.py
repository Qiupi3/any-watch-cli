from __future__ import annotations

from urllib.parse import urljoin

from bs4 import BeautifulSoup
import httpx

from any_watch_core.base import MediaItem, MediaType
from any_watch_core.extract import DEFAULT_HEADERS, parse_year

from .gmr import GmrThemeProvider, _series_name


class NontongoProvider(GmrThemeProvider):
    name = "Nontongo"
    base_urls = ("https://nontongo.site",)
    episode_path_markers = ("/episode/", "/eps/", "/nonton-", "?eps=", "/film-drama/")
    max_quality = "1080p"
    subtitle_format = "Hardsub"
    feasibility = "Sedang"
    note = "Encrypted window.__PX player decrypted to HLS."

    async def search(self, query: str) -> list[MediaItem]:
        """NontonGo lists results as ``a.ng-kartu`` cards inside ``div.ng-grid``,
        not as ``article`` elements, so override the GMR search."""
        results: list[MediaItem] = []
        seen: set[str] = set()
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS, timeout=15, follow_redirects=True
        ) as client:
            try:
                response = await client.get(
                    str(self.base_urls[0]),
                    params={"s": query},
                    timeout=15,
                )
            except Exception:
                return results
            if response is None or response.status_code >= 400:
                return results

            soup = BeautifulSoup(response.text, "html.parser")
            for anchor in soup.select("a.ng-kartu"):
                href = anchor.get("href", "")
                if not href:
                    continue
                href = urljoin(str(response.url), href)
                low = href.lower()
                if any(
                    m in low
                    for m in ("/eps/", "/episode/", "/episode-", "?player=")
                ):
                    continue
                if href in seen or not href.startswith("http"):
                    continue
                seen.add(href)

                judul = anchor.select_one(".ng-judul")
                title = judul.get_text(" ", strip=True) if judul else ""
                if not title:
                    title = anchor.get("title", "") or anchor.get_text(" ", strip=True)
                title = _series_name(title)
                if len(title) < 2:
                    continue

                year = parse_year(title)
                results.append(
                    MediaItem(
                        id=href,
                        title=title,
                        provider=self.name,
                        media_type=MediaType.DRAMA,
                        year=year,
                        category=self.category,
                        extra={"raw_title": title},
                    )
                )

        return results
