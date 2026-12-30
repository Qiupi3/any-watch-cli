from __future__ import annotations

"""Best-effort IMDb metadata enrichment for web search results.

Uses IMDb's public suggestion endpoint to resolve a title to an IMDb id, then
fetches rich metadata (poster, backdrop, synopsis, rating, cast, genres,
runtime, country, awards) from the Cinemeta addon. Both endpoints are public
and require no API key. Failures are silent so providers remain usable offline.
"""

import asyncio
import math
import os
import re
import threading
import time
import urllib.parse
from collections import OrderedDict
from difflib import SequenceMatcher
from typing import Any, Optional

import httpx

SUGGESTION_URL = "https://v3.sg.media-imdb.com/suggestion/x/{query}.json"
CINEMETA_URL = "https://v3-cinemeta.strem.io/meta/{kind}/{imdb_id}.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
}

_MISS = object()


def _norm(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else " " for ch in (value or "").casefold())
    return " ".join(cleaned.split())


def _first_year(value: Any) -> Optional[int]:
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    return int(match.group(0)) if match else None


def _as_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v]
    text = str(value).replace(" and ", ", ")
    return [part.strip() for part in text.split(",") if part.strip()]


def _clean_title(title: str) -> str:
    text = re.sub(r"\s*\((?:19|20)\d{2}\)\s*", " ", title or "")
    return " ".join(text.split())


class MetadataResolver:
    """Cached IMDb metadata resolver with conservative title matching."""

    def __init__(
        self,
        ttl: int = 24 * 60 * 60,
        negative_ttl: int = 5 * 60,
        max_size: int = 1500,
    ) -> None:
        self._cache: "OrderedDict[str, tuple[float, Optional[dict[str, Any]]]]" = OrderedDict()
        self._lock = threading.RLock()
        self._ttl = ttl
        self._negative_ttl = negative_ttl
        self._max_size = max_size

    @staticmethod
    def _disabled() -> bool:
        return os.environ.get("ANY_WATCH_NO_IMDB", "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )

    def _cache_get(self, key: str) -> Any:
        with self._lock:
            entry = self._cache.get(key)
            if not entry:
                return _MISS
            expires_at, value = entry
            if time.time() >= expires_at:
                self._cache.pop(key, None)
                return _MISS
            self._cache.move_to_end(key)
            return value

    def _cache_put(self, key: str, value: Optional[dict[str, Any]], ttl: int) -> None:
        with self._lock:
            self._cache[key] = (time.time() + ttl, value)
            self._cache.move_to_end(key)
            while len(self._cache) > self._max_size:
                self._cache.popitem(last=False)

    async def enrich_many(self, items: list[Any]) -> list[Optional[dict[str, Any]]]:
        if not items:
            return []
        if self._disabled():
            return [None] * len(items)

        semaphore = asyncio.Semaphore(8)
        timeout = httpx.Timeout(7.0, connect=4.0)
        try:
            async with httpx.AsyncClient(
                headers=HEADERS,
                timeout=timeout,
                follow_redirects=True,
            ) as client:

                async def guarded(item: Any) -> Optional[dict[str, Any]]:
                    async with semaphore:
                        return await self._resolve(client, item)

                return await asyncio.gather(*(guarded(item) for item in items))
        except Exception:
            return [None] * len(items)

    async def _resolve(self, client: httpx.AsyncClient, item: Any) -> Optional[dict[str, Any]]:
        title = _clean_title(getattr(item, "title", "") or "")
        if len(title) < 2:
            return None

        media_type = getattr(item, "media_type", "")
        media_type = getattr(media_type, "value", str(media_type or ""))
        cache_key = f"{_norm(title)}|{getattr(item, 'year', '') or ''}|{media_type.lower()}"
        cached = self._cache_get(cache_key)
        if cached is not _MISS:
            return cached

        try:
            suggestions = await self._suggest(client, title)
            picked = self._pick(suggestions, title, getattr(item, "year", None), media_type)
            if not picked:
                self._cache_put(cache_key, None, self._negative_ttl)
                return None

            best, kind = picked
            imdb_id = best.get("id")
            if not imdb_id:
                self._cache_put(cache_key, None, self._negative_ttl)
                return None

            meta = await self._cinemeta(client, kind, str(imdb_id))
            result = self._normalize(item, best, meta, kind)
            self._cache_put(cache_key, result, self._ttl)
            return result
        except Exception:
            # Network errors / malformed responses should never break search.
            return None

    async def _suggest(self, client: httpx.AsyncClient, title: str) -> list[dict[str, Any]]:
        query = urllib.parse.quote(title, safe="")
        response = await client.get(SUGGESTION_URL.format(query=query))
        if response.status_code != 200:
            return []
        payload = response.json()
        candidates = payload.get("d") if isinstance(payload, dict) else []
        return [c for c in (candidates or []) if isinstance(c, dict)]

    async def _cinemeta(
        self, client: httpx.AsyncClient, kind: str, imdb_id: str
    ) -> dict[str, Any]:
        kinds = [kind, "series" if kind == "movie" else "movie"]
        for candidate_kind in kinds:
            try:
                response = await client.get(
                    CINEMETA_URL.format(kind=candidate_kind, imdb_id=imdb_id)
                )
                if response.status_code != 200:
                    continue
                payload = response.json()
                meta = payload.get("meta") if isinstance(payload, dict) else None
                if isinstance(meta, dict):
                    return meta
            except Exception:
                continue
        return {}

    @staticmethod
    def _candidate_kind(candidate: dict[str, Any]) -> Optional[str]:
        qid = str(candidate.get("qid") or "").lower()
        q = str(candidate.get("q") or "").lower()
        if any(
            bad in qid or bad in q
            for bad in ("videogame", "video game", "musicvideo", "music video", "podcast", "tvepisode")
        ):
            return None
        if qid.startswith("tv") or "series" in q or "tv " in q or q.startswith("tv"):
            return "series"
        if "movie" in q or qid == "movie" or "film" in q:
            return "movie"
        if "short" in q:
            return None
        return "movie"

    def _pick(
        self,
        suggestions: list[dict[str, Any]],
        title: str,
        year: Any,
        media_type: str,
    ) -> Optional[tuple[dict[str, Any], str]]:
        query_norm = _norm(title)
        if not query_norm:
            return None
        query_year = _first_year(year)
        prefer_series = (media_type or "").lower() in ("series", "anime", "drama", "tv")

        best: Optional[dict[str, Any]] = None
        best_kind: Optional[str] = None
        best_score = -1.0

        for candidate in suggestions:
            name = str(candidate.get("l") or candidate.get("name") or "")
            cand_norm = _norm(_clean_title(name))
            if not cand_norm:
                continue
            kind = self._candidate_kind(candidate)
            if not kind:
                continue

            ratio = SequenceMatcher(None, query_norm, cand_norm).ratio()
            if ratio < 0.62:
                continue

            if cand_norm == query_norm:
                score = 100.0
            elif cand_norm.startswith(query_norm) or query_norm.startswith(cand_norm):
                score = max(78.0, ratio * 88.0)
            else:
                score = ratio * 70.0

            cand_year = _first_year(candidate.get("y") or candidate.get("yr"))
            if query_year and cand_year:
                diff = abs(query_year - cand_year)
                if diff == 0:
                    score += 24.0
                elif diff == 1:
                    score += 9.0
                else:
                    score -= min(20.0, diff * 6.0)
            elif query_year and not cand_year:
                score -= 4.0

            if prefer_series:
                score += 16.0 if kind == "series" else 2.0
            else:
                score += 16.0 if kind == "movie" else -2.0

            rank = candidate.get("rank")
            if isinstance(rank, (int, float)) and rank > 0:
                score += max(0.0, 5.0 - math.log10(rank))

            if score > best_score:
                best_score = score
                best = candidate
                best_kind = kind

        if best is None or best_kind is None or best_score < 52.0:
            return None
        return best, best_kind

    def _normalize(
        self,
        item: Any,
        suggestion: dict[str, Any],
        meta: dict[str, Any],
        kind: str,
    ) -> dict[str, Any]:
        imdb_id = str(suggestion.get("id") or meta.get("imdb_id") or "")
        image = suggestion.get("i") if isinstance(suggestion.get("i"), dict) else {}
        suggestion_poster = image.get("imageUrl") if image else None
        meta_poster = meta.get("poster")
        poster = suggestion_poster or meta_poster or getattr(item, "thumbnail", None)
        backdrop = meta.get("background") or meta_poster or poster

        description = meta.get("description") or getattr(item, "description", None)
        genres = _as_list(meta.get("genres"))
        cast = _as_list(meta.get("cast")) or _as_list(suggestion.get("s"))
        director = _as_list(meta.get("director"))
        writer = _as_list(meta.get("writer"))

        rating = meta.get("imdbRating")
        if rating is not None:
            rating = str(rating).strip() or None

        release_year = _first_year(meta.get("year")) or _first_year(suggestion.get("y"))
        year = str(getattr(item, "year", "") or "").strip() or (
            str(release_year) if release_year else None
        )

        return {
            "source": "imdb",
            "imdb_id": imdb_id or None,
            "imdb_url": f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None,
            "title": meta.get("name") or suggestion.get("l"),
            "year": year,
            "release_info": meta.get("releaseInfo") or suggestion.get("tl"),
            "poster": poster,
            "poster_fallback": getattr(item, "thumbnail", None) if poster != getattr(item, "thumbnail", None) else None,
            "backdrop": backdrop,
            "description": description,
            "genres": genres,
            "cast": cast,
            "director": director,
            "writer": writer,
            "runtime": meta.get("runtime"),
            "country": meta.get("country"),
            "awards": meta.get("awards"),
            "rating": rating,
            "kind": meta.get("type") or kind,
            "logo": meta.get("logo"),
        }
