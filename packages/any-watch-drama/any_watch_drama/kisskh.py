from __future__ import annotations

"""KissKH provider.

Metadata comes from the public KissKH REST API. Episode playback is resolved
through ``/api/DramaList/Episode/{id}.png`` which returns an MP4/HLS source.
Both that endpoint and ``/api/Sub/{id}`` require a per-episode ``kkey`` that
the web client derives from a fixed AES-128-CBC key; the generator is ported
below. The site is often missing from local DNS, so API calls fall back to a
DoH-resolved address.
"""

import re
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import httpx

from any_watch_core.aesgcm import aes_cbc_encrypt
from any_watch_core.base import (
    BaseProvider,
    EpisodeItem,
    MediaItem,
    MediaType,
    StreamInfo,
    SubtitleTrack,
)
from any_watch_core.doh import get_with_doh
from any_watch_core.extract import (
    DEFAULT_HEADERS,
    guess_lang,
    js_unescape,
    resolve_stream,
    sort_key,
)

KISSKH_WEB_BASES = ("https://kisskh.co",)
KISSKH_FALLBACK_PLAYER = "https://2ivdeo.buzz/kisskh/{episode_id}/source"
# Hosts that KissKH still returns in ThirdParty records but that are parked,
# expired, or unreachable. Skip them immediately instead of waiting on a
# connection timeout.
_DEAD_THIRD_PARTY_HOSTS = (
    "sbplay2.xyz",
    "sbplay.org",
    "streamsb.xyz",
)

# Constants lifted from the KissKH web player bundle.
_KISSKH_APP_VER = "2.8.10"
_KISSKH_PLATFORM_VER = 4830201
_KISSKH_APP_NAME = "kisskh"
_KISSKH_SUB_GUID = "VgV52sWhwvBSf8BsM3BRY9weWiiCbtGp"
_KISSKH_VID_GUID = "62f176f3bb1b5b8e70e39932ad34a0c7"
_KISSKH_KEY = bytes.fromhex("4f6bdaa39e2f8cb07f5e722d9edef314")
_KISSKH_IV = bytes.fromhex("01504af356e619cf2e42bba68c3f70f9")

_API_HEADERS = {
    **DEFAULT_HEADERS,
    "Accept": "application/json, text/plain, */*",
    # NOTE: no Origin header. Cloudflare stalls API requests that carry
    # Origin when reached through the DoH raw-IP fallback (Host+SNI set).
    "Referer": "https://kisskh.co/",
}


def _int32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _java_hash(text: str) -> int:
    """Port of KissKH's JS hash (only the ``<< 5`` step wraps to int32)."""
    result = 0
    for char in text:
        shifted = _int32((result & 0xFFFFFFFF) << 5)
        result = shifted - result + ord(char)
    return result


def _kkey(episode_id: Any, guid: str) -> str:
    """Build the ``kkey`` query parameter for episode/subtitle endpoints."""
    app = _KISSKH_APP_NAME
    fields = [
        "",
        str(episode_id),
        "",
        "mg3c3b04ba",
        _KISSKH_APP_VER,
        guid,
        str(_KISSKH_PLATFORM_VER),
        app[:48],
        app.lower()[:48],
        app[:48],
        app,
        app,
        app,
        "00",
        "",
    ]
    fields.insert(1, str(_java_hash("|".join(fields))))
    return aes_cbc_encrypt(
        _KISSKH_KEY, _KISSKH_IV, "|".join(fields).encode("utf-8")
    ).hex().upper()


def _ci_get(data: dict[str, Any], *keys: str) -> Any:
    """Case-insensitive dictionary lookup used for the loosely-typed API."""
    lowered = {str(key).lower(): value for key, value in data.items()}
    for key in keys:
        if key.lower() in lowered:
            return lowered[key.lower()]
    return None


def _as_list(data: Any, *keys: str) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            value = _ci_get(data, key)
            if isinstance(value, list):
                return value
    return []


def _text(value: Any) -> str:
    return js_unescape(str(value or "")).strip()


class KissKHProvider(BaseProvider):
    name = "KissKH"
    category = "Drama"
    base_urls = KISSKH_WEB_BASES

    # ------------------------------------------------------------------ API
    async def _api_json(
        self,
        client: httpx.AsyncClient,
        path: str,
        params: Optional[dict[str, Any]] = None,
    ) -> Optional[Any]:
        for base in self.base_urls:
            try:
                response = await get_with_doh(
                    client,
                    f"{base}{path}",
                    params=params,
                    headers=_API_HEADERS,
                    timeout=30,
                )
            except Exception:
                continue
            if response is None or response.status_code >= 400 or not response.text.strip():
                continue
            try:
                return response.json()
            except ValueError:
                continue
        return None

    # --------------------------------------------------------------- search
    async def search(self, query: str) -> list[MediaItem]:
        results: list[MediaItem] = []
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS, timeout=20, follow_redirects=True
        ) as client:
            payload = await self._api_json(
                client, "/api/DramaList/Search", {"q": query, "type": 0}
            )
            entries = _as_list(payload, "data", "results", "dramas", "items")
            seen: set[str] = set()

            # Trim loose API matches: every query word must appear in the title
            # so "Hotel del luna" doesn't return every hotel/drama on the site.
            query_words = [w.lower() for w in query.split() if len(w) >= 2]

            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                drama_id = _text(
                    _ci_get(entry, "id", "dramaId", "drama_id")
                )
                if not drama_id:
                    continue
                title = _text(
                    _ci_get(entry, "title", "label", "name", "dramaName")
                )
                title_lower = title.lower()
                if len(title) < 2 or drama_id in seen:
                    continue
                if query_words and not all(w in title_lower for w in query_words):
                    continue
                seen.add(drama_id)

                year = _text(_ci_get(entry, "year", "releaseYear"))
                if not year:
                    match = re.search(r"(?:19|20)\d{2}", title)
                    year = match.group(0) if match else ""

                country = _text(_ci_get(entry, "country", "countryName"))
                tags = [country] if country else []
                # Poster / thumbnail from the API entry (common field names).
                thumb = _text(
                    _ci_get(entry, "image", "poster", "cover", "thumb", "thumbnail")
                )
                results.append(
                    MediaItem(
                        id=drama_id,
                        title=title,
                        provider=self.name,
                        media_type=MediaType.DRAMA,
                        year=year or None,
                        category=self.category,
                        tags=tags,
                        thumbnail=thumb or None,
                        extra={
                            "drama_id": drama_id,
                            "country": country,
                            "episodes": _ci_get(entry, "episodesCount", "episodes"),
                            "status": _text(_ci_get(entry, "status")),
                        },
                    )
                )

        return results

    # ------------------------------------------------------------- episodes
    async def get_episodes(
        self, item: MediaItem, season: int | None = None
    ) -> list[EpisodeItem]:
        drama_id = str(item.extra.get("drama_id") or item.id)
        episodes: list[EpisodeItem] = []

        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS, timeout=20, follow_redirects=True
        ) as client:
            payload = await self._api_json(
                client,
                f"/api/DramaList/Drama/{drama_id}",
                {"isq": "false"},
            )
            entries = _as_list(payload, "episodes", "Episodes", "data")
            seen: set[str] = set()

            for index, entry in enumerate(entries, start=1):
                if not isinstance(entry, dict):
                    continue
                episode_id = _text(
                    _ci_get(entry, "id", "episodeId", "episode_id")
                )
                if not episode_id or episode_id in seen:
                    continue

                number = _text(
                    _ci_get(entry, "number", "episodeNumber", "episode", "ep")
                )
                if not number:
                    number = str(index)
                number = re.sub(r"^(\d+)\.0+$", r"\1", number)

                season_value = _ci_get(entry, "season", "seasonNumber")
                try:
                    season_num = int(season_value)
                except (TypeError, ValueError):
                    season_num = season or 1
                if season is not None and season_num != season:
                    continue

                seen.add(episode_id)
                episodes.append(
                    EpisodeItem(
                        id=episode_id,
                        number=number,
                        title=f"Episode {number}",
                        season=season_num,
                        media_title=item.title,
                        extra={
                            "drama_id": drama_id,
                            "sub": _ci_get(entry, "sub", "subtitles"),
                        },
                    )
                )

            episodes.sort(key=lambda ep: (ep.season, sort_key(ep.number)))

        return episodes

    # --------------------------------------------------------------- stream
    async def get_stream(
        self, episode: EpisodeItem, quality: str | None = None
    ) -> StreamInfo:
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS, timeout=25, follow_redirects=True
        ) as client:
            payload = await self._api_json(
                client,
                f"/api/DramaList/Episode/{episode.id}.png",
                {
                    "err": "false",
                    "ts": "",
                    "time": "",
                    "kkey": _kkey(episode.id, _KISSKH_VID_GUID),
                },
            )

            video = ""
            third_party = ""
            payload_ok = isinstance(payload, dict)
            resolved_referer = ""
            subtitles: list[SubtitleTrack] = []
            if payload_ok:
                video = _text(_ci_get(payload, "video", "source", "stream", "url"))
                third_party = _text(
                    _ci_get(payload, "thirdparty", "third_party", "thirdParty")
                )
                subtitles = self._parse_subtitles(
                    _as_list(payload, "subtitles", "tracks", "captions")
                )

            if not video and third_party:
                host = (urlparse(third_party).netloc or "").lower().split(":")[0]
                dead_host = any(
                    host == bad or host.endswith(f".{bad}")
                    for bad in _DEAD_THIRD_PARTY_HOSTS
                )
                if not dead_host:
                    resolved, referer, extra_subs = await resolve_stream(
                        client, third_party, referer="https://kisskh.co/"
                    )
                    if resolved:
                        video = resolved
                        resolved_referer = referer or "https://kisskh.co/"
                        if not subtitles:
                            subtitles = extra_subs

            if not subtitles:
                subtitles = await self._fetch_subtitles(client, episode.id)

            if not video and not third_party:
                video, fallback_subs = await self._resolve_fallback_player(
                    client, episode
                )
                if not subtitles:
                    subtitles = fallback_subs

            if not video:
                if not payload_ok:
                    raise RuntimeError(
                        "KissKH API did not return episode data. The mirror may be "
                        "blocked or the episode may be missing; try again later or "
                        "choose another provider."
                    )
                if third_party:
                    raise RuntimeError(
                        "KissKH has no direct video for this episode; it only "
                        "provided an external third-party player that could not be "
                        "resolved (the host may be down). This is not a region lock."
                    )
                raise RuntimeError(
                    "KissKH returned no playable source for this episode. The "
                    "episode's source may be missing from the site; try another "
                    "provider."
                )

            if video.startswith("//"):
                video = f"https:{video}"
            elif video.startswith("/"):
                video = urljoin("https://kisskh.co", video)

            final_referer = resolved_referer or "https://kisskh.co/"
            if not re.search(r"\.(?:m3u8|mp4|webm)(?:[?#]|$)", video, re.I):
                resolved, referer, extra_subs = await resolve_stream(
                    client, video, referer="https://kisskh.co/"
                )
                if not resolved:
                    raise RuntimeError(
                        "KissKH returned a player page but no playable media URL. "
                        "Try another episode, mirror, or drama site."
                    )
                video = resolved
                final_referer = referer or final_referer
                if not subtitles:
                    subtitles = extra_subs

            return StreamInfo(
                url=video,
                title=f"{episode.media_title} - {episode.display_name}",
                referer=final_referer,
                subtitles=subtitles,
                quality=quality,
            )

    async def _fetch_subtitles(
        self, client: httpx.AsyncClient, episode_id: Any
    ) -> list[SubtitleTrack]:
        payload = await self._api_json(
            client,
            f"/api/Sub/{episode_id}",
            {"kkey": _kkey(episode_id, _KISSKH_SUB_GUID)},
        )
        return self._parse_subtitles(_as_list(payload, "data", "subtitles"))


    async def _resolve_fallback_player(
        self, client: httpx.AsyncClient, episode: EpisodeItem
    ) -> tuple[str, list[SubtitleTrack]]:
        url = KISSKH_FALLBACK_PLAYER.format(episode_id=episode.id)
        headers = {
            **_API_HEADERS,
            "Referer": "https://kisskh.co/",
        }
        try:
            response = await client.get(url, headers=headers, timeout=15)
            if response.status_code >= 400:
                return "", []
            data = response.json()
        except Exception:
            return "", []

        if not isinstance(data, dict):
            return "", []
        if str(_ci_get(data, "status") or "ok").lower() not in ("ok", "success"):
            return "", []

        video = _text(_ci_get(data, "source", "video", "url"))
        subtitles = self._parse_subtitles(
            _as_list(data, "tracks", "subtitles", "captions")
        )
        return video, subtitles

    @staticmethod
    def _parse_subtitles(entries: list[Any]) -> list[SubtitleTrack]:
        tracks: list[SubtitleTrack] = []
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            url = _text(_ci_get(entry, "src", "file", "url", "source"))
            if not url:
                continue
            if url.startswith("//"):
                url = f"https:{url}"
            elif url.startswith("/"):
                url = urljoin("https://kisskh.co", url)
            if url in seen:
                continue
            seen.add(url)

            label = _text(_ci_get(entry, "label", "language", "lan", "land"))
            lang_code = _text(_ci_get(entry, "land", "lang", "languageCode"))
            if not label:
                label = lang_code or "Subtitle"
            guessed_label, guessed_code = guess_lang(f"{label} {lang_code} {url}")
            if guessed_code != "other":
                label, lang_code = guessed_label, guessed_code
            tracks.append(
                SubtitleTrack(
                    url=url,
                    label=label or "Subtitle",
                    lang=lang_code or guessed_code,
                )
            )
        return tracks
