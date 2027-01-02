from __future__ import annotations

"""Small stdlib web server that exposes the any-watch engine over JSON."""

import asyncio
import json
import mimetypes
import secrets
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec as module_exists
from pathlib import Path
from typing import Any, Optional

from any_watch_core import __version__ as CORE_VERSION
from any_watch_core.base import EpisodeItem, MediaItem, StreamInfo, is_nsfw_item
from any_watch_core.catalog import (
    CATEGORIES,
    ProviderSpec,
    find_spec,
    get_category,
    get_specs,
    load_provider,
)
from any_watch_core.config import get_config
from any_watch_core.flow import _play_candidates, _run
from any_watch_core.player import play_stream
from any_watch_core.proxy import StreamProxy
from any_watch_core.ui import episode_sort_key

from .metadata import MetadataResolver

STATIC_DIR = Path(__file__).resolve().parent / "static"
CACHE_TTL = 6 * 60 * 60  # keep search/episode references for six hours
CACHE_MAX = 4000
MAX_PROXIES = 16
MAX_RESULTS = 120


class TTLCache:
    """Tiny thread-safe LRU cache with expiry."""

    def __init__(self, max_size: int = CACHE_MAX, ttl: int = CACHE_TTL) -> None:
        self._data: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()
        self._lock = threading.RLock()
        self._max_size = max_size
        self._ttl = ttl

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = (time.time(), value)
            self._data.move_to_end(key)
            while len(self._data) > self._max_size:
                self._data.popitem(last=False)

    def get(self, key: str) -> Any:
        with self._lock:
            entry = self._data.get(key)
            if not entry:
                return None
            created, value = entry
            if time.time() - created > self._ttl:
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value


class ProxyPool:
    """Keeps nearby StreamProxy instances alive while the browser plays."""

    def __init__(self, max_size: int = MAX_PROXIES) -> None:
        self._proxies: "OrderedDict[str, StreamProxy]" = OrderedDict()
        self._lock = threading.RLock()
        self._max_size = max_size

    def add(self, stream: StreamInfo, sub_lang: str) -> tuple[str, StreamProxy]:
        proxy = StreamProxy(stream, preferred_lang=sub_lang)
        token = secrets.token_urlsafe(12)
        evicted: list[StreamProxy] = []
        with self._lock:
            self._proxies[token] = proxy
            while len(self._proxies) > self._max_size:
                _, old = self._proxies.popitem(last=False)
                evicted.append(old)
        for old in evicted:
            old.stop()
        return token, proxy

    def close(self) -> None:
        with self._lock:
            proxies = list(self._proxies.values())
            self._proxies.clear()
        for proxy in proxies:
            proxy.stop()


class WebEngine:
    """Adapter between HTTP requests and the existing core/provider engine."""

    def __init__(self) -> None:
        self.items: TTLCache = TTLCache()
        self.episodes: TTLCache = TTLCache()
        self.proxies = ProxyPool()
        self.metadata = MetadataResolver()
        self._providers: dict[str, Any] = {}
        self._provider_lock = threading.RLock()

    # ------------------------------------------------------------------ helpers
    def close(self) -> None:
        self.proxies.close()

    def _provider_for(self, spec: ProviderSpec) -> Any:
        with self._provider_lock:
            provider = self._providers.get(spec.key)
            if provider is None:
                provider = load_provider(spec)
                self._providers[spec.key] = provider
            return provider

    @staticmethod
    def _spec_to_json(spec: ProviderSpec) -> dict[str, Any]:
        installed = True
        try:
            installed = module_exists(spec.module) is not None
        except Exception:
            installed = False
        return {
            "key": spec.key,
            "name": spec.name,
            "category": spec.category,
            "quality": spec.max_quality,
            "subtitle_format": spec.subtitle_format,
            "domains": list(spec.domains),
            "primary_domain": spec.primary_domain,
            "feasibility": spec.feasibility,
            "note": spec.note,
            "installed": installed,
        }

    def _item_to_json(
        self,
        spec: ProviderSpec,
        item: MediaItem,
        meta: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        token = secrets.token_urlsafe(12)
        self.items.put(token, (spec, item))
        tags = list(item.tags or [])
        thumbnail = item.thumbnail
        description = item.description
        year = item.year
        backdrop = None
        poster_fallback = None
        rating = None
        imdb_id = None
        imdb_url = None
        runtime = None
        cast: list[str] = []
        director: list[str] = []
        writer: list[str] = []
        country = None
        awards = None
        release_info = None
        metadata_source = "provider"

        if meta:
            metadata_source = "imdb"
            if meta.get("poster"):
                thumbnail = meta["poster"]
            poster_fallback = meta.get("poster_fallback") or (
                item.thumbnail if item.thumbnail and item.thumbnail != thumbnail else None
            )
            backdrop = meta.get("backdrop") or thumbnail
            description = meta.get("description") or description
            year = item.year or meta.get("year")
            for genre in meta.get("genres") or []:
                if genre and genre.casefold() not in {t.casefold() for t in tags}:
                    tags.append(genre)
            rating = meta.get("rating")
            imdb_id = meta.get("imdb_id")
            imdb_url = meta.get("imdb_url")
            runtime = meta.get("runtime")
            cast = list(meta.get("cast") or [])
            director = list(meta.get("director") or [])
            writer = list(meta.get("writer") or [])
            country = meta.get("country")
            awards = meta.get("awards")
            release_info = meta.get("release_info")
        elif not thumbnail:
            backdrop = None

        return {
            "token": token,
            "id": str(item.id),
            "title": item.title,
            "provider": item.provider or spec.name,
            "site": spec.key,
            "site_name": spec.name,
            "category": spec.category,
            "media_type": getattr(item.media_type, "value", str(item.media_type)),
            "year": year,
            "tags": tags,
            "nsfw": bool(item.nsfw),
            "thumbnail": thumbnail,
            "poster_fallback": poster_fallback,
            "backdrop": backdrop,
            "description": description,
            "rating": rating,
            "imdb_id": imdb_id,
            "imdb_url": imdb_url,
            "runtime": runtime,
            "cast": cast,
            "director": director,
            "writer": writer,
            "country": country,
            "awards": awards,
            "release_info": release_info,
            "metadata_source": metadata_source,
            "quality": spec.max_quality,
            "subtitle_format": spec.subtitle_format,
        }

    @staticmethod
    def _episode_to_json(ep: EpisodeItem) -> dict[str, Any]:
        return {
            "number": ep.number,
            "title": ep.title,
            "season": ep.season,
            "display_name": ep.display_name,
        }

    # ------------------------------------------------------------------ catalog
    def catalog(self) -> dict[str, Any]:
        cfg = get_config()
        return {
            "version": CORE_VERSION,
            "categories": [
                {
                    "key": cat.key,
                    "title": cat.title,
                    "emoji": cat.emoji,
                    "description": cat.description,
                }
                for cat in CATEGORIES
            ],
            "providers": [self._spec_to_json(spec) for spec in get_specs()],
            "config": {
                "sub_language": cfg.sub_language,
                "quality": cfg.quality,
                "player": cfg.player,
                "filter_nsfw": cfg.filter_nsfw,
            },
        }

    # ------------------------------------------------------------------- search
    def search(
        self,
        query: str,
        category: Optional[str] = None,
        site: Optional[str] = None,
    ) -> dict[str, Any]:
        query = (query or "").strip()
        if not query:
            raise ValueError("Search query is required.")

        if site:
            spec = find_spec(site)
            if not spec:
                raise ValueError(f"Unknown site '{site}'.")
            if category and category != "all" and spec.category != category:
                raise ValueError(
                    f"'{site}' belongs to the {spec.category} category, not {category}."
                )
            specs = [spec]
        elif category and category != "all":
            if not get_category(category):
                raise ValueError(f"Unknown category '{category}'.")
            specs = get_specs(category)
        else:
            specs = get_specs()

        warnings: list[str] = []
        loaded: list[tuple[ProviderSpec, Any]] = []
        for spec in specs:
            try:
                loaded.append((spec, self._provider_for(spec)))
            except ImportError:
                warnings.append(
                    f"{spec.name} is not installed ({spec.module})."
                )
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"Could not load {spec.name}: {exc}")

        if not loaded:
            return {
                "query": query,
                "results": [],
                "warnings": warnings or ["No providers are installed."],
                "count": 0,
            }

        async def run_searches() -> list[tuple[ProviderSpec, list[MediaItem], str]]:
            async def one(spec: ProviderSpec, provider: Any):
                try:
                    return spec, await provider.search(query), ""
                except Exception as exc:  # noqa: BLE001
                    return spec, [], str(exc) or type(exc).__name__

            return await asyncio.gather(*(one(spec, prov) for spec, prov in loaded))

        raw_groups = _run(run_searches())
        cfg = get_config()
        collected: list[tuple[ProviderSpec, MediaItem]] = []
        seen: set[tuple[str, str]] = set()
        for spec, items, error in raw_groups:
            if error:
                warnings.append(f"{spec.name}: {error}")
            for item in items:
                if cfg.filter_nsfw and is_nsfw_item(item):
                    continue
                dedupe_key = (spec.key, str(item.id))
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                collected.append((spec, item))
                if len(collected) >= MAX_RESULTS:
                    break
            if len(collected) >= MAX_RESULTS:
                break

        metas: list[Optional[dict[str, Any]]] = []
        if collected:
            try:
                metas = _run(
                    self.metadata.enrich_many([item for _spec, item in collected])
                )
            except Exception:
                metas = [None] * len(collected)

        results = [
            self._item_to_json(spec, item, metas[index] if index < len(metas) else None)
            for index, (spec, item) in enumerate(collected)
        ]
        return {
            "query": query,
            "results": results,
            "warnings": warnings,
            "count": len(results),
        }

    # ----------------------------------------------------------------- episodes
    def get_episodes(
        self, token: str, season: Optional[int] = None
    ) -> dict[str, Any]:
        cached = self.items.get(token or "")
        if not cached:
            raise LookupError("Search result expired. Please search again.")
        spec, item = cached
        provider = self._provider_for(spec)
        episodes: list[EpisodeItem] = _run(
            provider.get_episodes(item, season=season)
        )
        episodes.sort(key=episode_sort_key)

        ep_payload = []
        for ep in episodes:
            ep_token = secrets.token_urlsafe(12)
            self.episodes.put(ep_token, (spec, item, ep))
            payload = self._episode_to_json(ep)
            payload["token"] = ep_token
            ep_payload.append(payload)

        meta = None
        try:
            meta = _run(self.metadata.enrich_many([item]))[0]
        except Exception:
            meta = None

        return {
            "item": self._item_to_json(spec, item, meta),
            "episodes": ep_payload,
            "count": len(ep_payload),
        }

    # ------------------------------------------------------------------- stream
    def _stream_candidate(
        self,
        stream: StreamInfo,
        sub_lang: str,
        quality: Optional[str] = None,
    ) -> dict[str, Any]:
        stream_id, proxy = self.proxies.add(stream, sub_lang)
        play_url = proxy.get_play_url()
        is_hls = ".m3u8" in play_url.lower()
        base = f"http://127.0.0.1:{proxy.port}"
        subtitles = []
        for index, sub in enumerate(stream.subtitles or []):
            if hasattr(sub, "url"):
                subtitles.append(
                    {
                        "label": getattr(sub, "label", f"Subtitle {index + 1}"),
                        "lang": getattr(sub, "lang", "und"),
                        "url": f"{base}/sub/{index}.vtt",
                    }
                )
            else:
                subtitles.append(
                    {
                        "label": f"Subtitle {index + 1}",
                        "lang": "und",
                        "url": f"{base}/sub/{index}.vtt",
                    }
                )
        return {
            "stream_id": stream_id,
            "play_url": play_url,
            "kind": "hls" if is_hls else "video",
            "quality": quality or stream.quality,
            "subtitles": subtitles,
            "referer": bool(stream.referer),
        }

    def get_stream(
        self,
        episode_token: str,
        quality: Optional[str] = None,
        sub: Optional[str] = None,
    ) -> dict[str, Any]:
        cached = self.episodes.get(episode_token or "")
        if not cached:
            raise LookupError("Episode expired. Please pick the title again.")
        spec, item, ep = cached
        provider = self._provider_for(spec)
        cfg = get_config()
        chosen_sub = (sub or cfg.sub_language or "eng").lower()

        stream: StreamInfo = _run(provider.get_stream(ep, quality=quality))
        candidates: list[dict[str, Any]] = []
        errors: list[str] = []
        for candidate in _play_candidates(stream):
            try:
                candidates.append(
                    self._stream_candidate(candidate, chosen_sub, quality)
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc) or type(exc).__name__)

        if not candidates:
            raise RuntimeError(
                "Could not start the stream proxy: " + "; ".join(errors)
            )

        fallback = (stream.extra or {}).get("fallback")
        return {
            "item": {
                "title": item.title,
                "provider": item.provider or spec.name,
                "site": spec.key,
                "category": spec.category,
            },
            "episode": self._episode_to_json(ep),
            "title": stream.title,
            "chosen_sub": chosen_sub,
            "fallback": fallback,
            "candidates": candidates,
            "candidate_count": len(candidates),
        }

    # ------------------------------------------------------------------- launch
    def launch_external(
        self,
        episode_token: str,
        player: Optional[str] = None,
        quality: Optional[str] = None,
        sub: Optional[str] = None,
    ) -> dict[str, Any]:
        cached = self.episodes.get(episode_token or "")
        if not cached:
            raise LookupError("Episode expired. Please pick the title again.")
        spec, item, ep = cached
        provider = self._provider_for(spec)
        cfg = get_config()
        chosen_sub = (sub or cfg.sub_language or "eng").lower()

        def worker() -> None:
            try:
                stream = _run(provider.get_stream(ep, quality=quality))
                candidates = _play_candidates(stream)
                for index, candidate in enumerate(candidates):
                    if play_stream(
                        candidate,
                        custom_player=player,
                        sub_lang=chosen_sub,
                        report_failure=index == len(candidates) - 1,
                    ):
                        break
            except Exception:  # noqa: BLE001
                traceback.print_exc()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        return {
            "started": True,
            "message": f"Opening {ep.display_name} in the desktop player...",
        }


class AnyWatchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], engine: WebEngine) -> None:
        super().__init__(address, WebHandler)
        self.engine = engine


class WebHandler(BaseHTTPRequestHandler):
    server_version = "AnyWatchWeb/1.0"

    @property
    def engine(self) -> WebEngine:
        return self.server.engine  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep server output compact: show API requests and errors only.
        if len(args) >= 1 and str(args[0]).startswith("GET /static"):
            return
        sys.stderr.write(f"[web] {self.address_string()} - {fmt % args}\n")

    # ----------------------------------------------------------------- responses
    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = 200,
        cache: str = "no-cache",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status)

    def _send_error_json(self, message: str, status: int) -> None:
        self._send_json({"error": message}, status=status)

    # ------------------------------------------------------------------- routing
    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        first = lambda name: (query.get(name, [""])[0] or "").strip()

        try:
            if path in ("/", "/index.html"):
                self._serve_static("index.html")
                return
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/") :])
                return
            if path == "/api/health":
                self._send_json({"ok": True, "version": CORE_VERSION})
                return
            if path == "/api/catalog":
                self._send_json(self.engine.catalog())
                return
            if path == "/api/search":
                result = self.engine.search(
                    query=first("q"),
                    category=first("category") or None,
                    site=first("site") or None,
                )
                self._send_json(result)
                return
            if path == "/api/episodes":
                token = first("token")
                season_raw = first("season")
                season = int(season_raw) if season_raw.isdigit() else None
                self._send_json(self.engine.get_episodes(token, season=season))
                return
            if path == "/api/stream":
                result = self.engine.get_stream(
                    episode_token=first("episode"),
                    quality=first("quality") or None,
                    sub=first("sub") or None,
                )
                self._send_json(result)
                return
            self._send_error_json("Not found", 404)
        except ValueError as exc:
            self._send_error_json(str(exc), 400)
        except LookupError as exc:
            self._send_error_json(str(exc), 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send_error_json(str(exc) or type(exc).__name__, 500)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/launch":
            self._send_error_json("Not found", 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
            result = self.engine.launch_external(
                episode_token=str(body.get("episode") or ""),
                player=body.get("player") or None,
                quality=body.get("quality") or None,
                sub=body.get("sub") or None,
            )
            self._send_json(result)
        except ValueError as exc:
            self._send_error_json(str(exc), 400)
        except LookupError as exc:
            self._send_error_json(str(exc), 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send_error_json(str(exc) or type(exc).__name__, 500)

    # ------------------------------------------------------------------- static
    def _serve_static(self, relative: str) -> None:
        relative = urllib.parse.unquote(relative).lstrip("/")
        target = (STATIC_DIR / relative).resolve()
        try:
            target.relative_to(STATIC_DIR)
        except ValueError:
            self._send_error_json("Not found", 404)
            return
        if not target.is_file():
            self._send_error_json("Not found", 404)
            return
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in (
            "application/javascript",
            "application/json",
        ):
            if "charset" not in content_type:
                content_type += "; charset=utf-8"
        # Always revalidate static assets so UI fixes take effect immediately
        # after an upgrade installed via the local tool.
        self._send_bytes(target.read_bytes(), content_type, cache="no-cache")


def create_server(host: str = "127.0.0.1", port: int = 8765) -> AnyWatchServer:
    engine = WebEngine()
    try:
        return AnyWatchServer((host, port), engine)
    except Exception:
        engine.close()
        raise


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    server = create_server(host, port)
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{display_host}:{server.server_address[1]}"
    print(f"[+] any-watch web UI running at {url}")
    print("[i] Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[i] Shutting down...")
    finally:
        server.server_close()
        server.engine.close()
