from __future__ import annotations

import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Optional

import httpx

if TYPE_CHECKING:
    from any_watch_core.base import StreamInfo

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# Browser HLS players keep several segment/playlist requests in flight. Keep a
# matching pool so the proxy can serve them concurrently and reuse upstream
# connections instead of paying a TCP/TLS handshake for every segment.
UPSTREAM_MAX_CONNECTIONS = 8
UPSTREAM_MAX_KEEPALIVE = 6
STREAM_CHUNK_SIZE = 64 * 1024
UPSTREAM_TIMEOUT = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=15.0)


def srt_to_vtt(srt_text: str) -> str:
    """Convert SRT subtitle text to WebVTT format."""
    text = srt_text.strip()
    if text.startswith("WEBVTT"):
        return text
    # Convert comma decimal separators to dots: 00:01:23,456 -> 00:01:23.456
    vtt = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", text)
    return f"WEBVTT\n\n{vtt}"


class StreamProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


class StreamProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Drop idle keep-alive connections (and their handler threads) instead of
    # keeping them around for the lifetime of the browser tab.
    timeout = 60

    def log_message(self, format: str, *args: object) -> None:
        # Suppress noisy HTTP request logging in terminal
        pass

    @property
    def proxy(self) -> StreamProxy:
        return self.server.proxy  # type: ignore

    def do_HEAD(self) -> None:
        self._handle_request(head_only=True)

    def do_GET(self) -> None:
        self._handle_request(head_only=False)

    def _handle_request(self, head_only: bool = False) -> None:
        self._headers_started = False
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        try:
            if path in ("/master.m3u8", "/stream.m3u8"):
                self._handle_master_m3u8(head_only=head_only)
            elif path == "/proxy_variant":
                url = query.get("url", [""])[0]
                self._handle_proxy_variant(url, head_only=head_only)
            elif path in ("/proxy_segment", "/video"):
                url = query.get("url", [""])[0] or self.proxy.stream.url
                self._handle_proxy_stream(url, head_only=head_only)
            elif path.startswith("/sub_playlist/"):
                m = re.search(r"/sub_playlist/(\d+)\.m3u8", path)
                idx = int(m.group(1)) if m else 0
                self._handle_sub_playlist(idx, head_only=head_only)
            elif path.startswith("/sub/"):
                m = re.search(r"/sub/(\d+)", path)
                idx = int(m.group(1)) if m else 0
                as_vtt = path.endswith(".vtt") or not path.endswith(".srt")
                self._handle_sub_content(idx, as_vtt=as_vtt, head_only=head_only)
            else:
                self.send_error(404, "Not Found")
        except (BrokenPipeError, ConnectionResetError):
            # The browser aborted a request (seek/switch). Leaving the
            # ``with client.stream(...)`` block above has already closed the
            # upstream response.
            self.close_connection = True
        except Exception as e:
            if not getattr(self, "_headers_started", False):
                try:
                    self.send_error(500, f"Proxy Error: {e}")
                except Exception:
                    pass
            else:
                # Headers already went out; a second error response would
                # corrupt the stream. Force the connection closed so the
                # player sees a truncated response and retries.
                self.close_connection = True

    def _upstream_headers(self, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "identity",
        }
        if self.proxy.stream.referer:
            headers["Referer"] = self.proxy.stream.referer
        if extra:
            headers.update(extra)
        return headers

    def _fetch_text(self, url: str) -> str:
        response = self.proxy.client.get(url, headers=self._upstream_headers())
        response.raise_for_status()
        return response.content.decode("utf-8", errors="replace")

    def _rewrite_media_playlist(
        self, content: str, base_url: str, proxy_segments: bool = True
    ) -> str:
        """Rewrite a media playlist's segment/key/map URIs for local playback."""
        local_base = f"http://127.0.0.1:{self.proxy.port}"
        new_lines = []

        for line in content.splitlines():
            stripped = line.strip()
            if not stripped:
                continue

            if stripped.startswith("#"):
                if stripped.startswith(("#EXT-X-MAP:", "#EXT-X-KEY:")):
                    def rewrite_uri(match: re.Match[str]) -> str:
                        abs_uri = urllib.parse.urljoin(base_url, match.group(1))
                        if proxy_segments:
                            local_uri = (
                                f"{local_base}/proxy_segment"
                                f"?url={urllib.parse.quote(abs_uri)}"
                            )
                        else:
                            local_uri = abs_uri
                        return f'URI="{local_uri}"'

                    stripped = re.sub(
                        r'URI="([^"]+)"', rewrite_uri, stripped, count=1
                    )
                new_lines.append(stripped)
                continue

            abs_seg = urllib.parse.urljoin(base_url, stripped)
            if proxy_segments:
                new_lines.append(
                    f"{local_base}/proxy_segment"
                    f"?url={urllib.parse.quote(abs_seg)}"
                )
            else:
                new_lines.append(abs_seg)

        return "\n".join(new_lines)

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        head_only: bool,
        status: int = 200,
    ) -> None:
        self._headers_started = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_playlist(self, content: str, head_only: bool) -> None:
        self._send_bytes(
            content.encode("utf-8"),
            "application/vnd.apple.mpegurl",
            head_only,
        )

    def _handle_master_m3u8(self, head_only: bool) -> None:
        stream = self.proxy.stream
        content = self._fetch_text(stream.url)

        local_base = f"http://127.0.0.1:{self.proxy.port}"
        lines = content.splitlines()

        # Some providers return a media playlist directly (no variants). Rewrite
        # its relative segment URIs through the proxy and keep subtitle injection
        # out of media playlists, which is only valid in a master playlist.
        is_master = any(
            line.strip().startswith("#EXT-X-STREAM-INF:") for line in lines
        )
        if not is_master:
            self._send_playlist(
                self._rewrite_media_playlist(content, stream.url),
                head_only,
            )
            return

        # Build subtitle HLS lines if subtitles are available and not already in master
        has_embedded_subs = any("#EXT-X-MEDIA:TYPE=SUBTITLES" in l for l in lines)
        sub_lines = []
        if stream.subtitles and not has_embedded_subs:
            default_idx = self.proxy.default_sub_idx
            for i, sub in enumerate(stream.subtitles):
                is_def = "YES" if i == default_idx else "NO"
                label = getattr(sub, "label", f"Subtitle {i+1}")
                lang = getattr(sub, "lang", "und")
                sub_uri = f"{local_base}/sub_playlist/{i}.m3u8"
                sub_lines.append(
                    f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="{label}",'
                    f'DEFAULT={is_def},AUTOSELECT=YES,FORCED=NO,LANGUAGE="{lang}",URI="{sub_uri}"'
                )

        new_lines = []
        inserted_subs = False
        expecting_variant_uri = False

        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue

            if stripped.startswith("#EXT-X-STREAM-INF:") and sub_lines:
                if 'SUBTITLES=' not in stripped:
                    stripped = stripped + ',SUBTITLES="subs"'
                new_lines.append(stripped)
                expecting_variant_uri = True
                continue

            if expecting_variant_uri and not stripped.startswith("#"):
                expecting_variant_uri = False
                abs_variant_url = urllib.parse.urljoin(stream.url, stripped)
                proxied_url = f"{local_base}/proxy_variant?url={urllib.parse.quote(abs_variant_url)}"
                new_lines.append(proxied_url)
                continue

            new_lines.append(stripped)
            if not inserted_subs and (stripped.startswith("#EXTM3U") or stripped.startswith("#EXT-X-VERSION")):
                new_lines.extend(sub_lines)
                inserted_subs = True

        self._send_playlist("\n".join(new_lines), head_only)

    def _handle_proxy_variant(self, url: str, head_only: bool) -> None:
        if not url:
            self.send_error(400, "Missing url parameter")
            return

        content = self._fetch_text(url)
        rewritten = self._rewrite_media_playlist(
            content,
            url,
            proxy_segments=bool(self.proxy.stream.referer),
        )
        self._send_playlist(rewritten, head_only)

    def _handle_proxy_stream(self, url: str, head_only: bool) -> None:
        extra_headers: dict[str, str] = {}
        for header_name in ("Range", "If-Range"):
            val = self.headers.get(header_name)
            if val:
                extra_headers[header_name] = val

        with self.proxy.client.stream(
            "GET", url, headers=self._upstream_headers(extra_headers)
        ) as upstream:
            status = upstream.status_code
            content_encoding = (upstream.headers.get("Content-Encoding") or "").lower()
            content_length = upstream.headers.get("Content-Length")
            if content_encoding and content_encoding != "identity":
                # httpx transparently decodes the body, so the upstream length
                # no longer describes what we send to the browser.
                content_length = None

            no_body = head_only or status in (204, 304)
            can_keep_alive = no_body or content_length is not None

            self._headers_started = True
            self.send_response(status)
            content_type = upstream.headers.get("Content-Type")
            if content_type:
                self.send_header("Content-Type", content_type)
            if content_length is not None:
                self.send_header("Content-Length", content_length)
            for header_name in ("Content-Range", "Accept-Ranges"):
                val = upstream.headers.get(header_name)
                if val:
                    self.send_header(header_name, val)
            self.send_header("Access-Control-Allow-Origin", "*")
            if not can_keep_alive:
                # No length and no chunked framing: closing the connection is
                # what tells the browser where the response ends.
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()

            if no_body:
                return

            written = 0
            for chunk in upstream.iter_bytes(chunk_size=STREAM_CHUNK_SIZE):
                if not chunk:
                    continue
                self.wfile.write(chunk)
                written += len(chunk)

            if content_length is not None:
                try:
                    expected = int(content_length)
                except ValueError:
                    expected = None
                if expected is not None and written != expected:
                    # The upstream body was truncated. Don't reuse this browser
                    # connection because the framing is now out of sync.
                    self.close_connection = True

    def _handle_sub_playlist(self, idx: int, head_only: bool) -> None:
        local_base = f"http://127.0.0.1:{self.proxy.port}"
        sub_uri = f"{local_base}/sub/{idx}.vtt"
        m3u8 = (
            "#EXTM3U\n"
            "#EXT-X-TARGETDURATION:7200\n"
            "#EXT-X-VERSION:3\n"
            "#EXT-X-MEDIA-SEQUENCE:0\n"
            "#EXTINF:7200.0,\n"
            f"{sub_uri}\n"
            "#EXT-X-ENDLIST\n"
        ).encode("utf-8")

        self._send_bytes(
            m3u8,
            "application/vnd.apple.mpegurl",
            head_only,
        )

    def _handle_sub_content(self, idx: int, as_vtt: bool, head_only: bool) -> None:
        if not self.proxy.stream.subtitles or idx >= len(self.proxy.stream.subtitles):
            self.send_error(404, "Subtitle Not Found")
            return

        sub_track = self.proxy.stream.subtitles[idx]
        sub_url = getattr(sub_track, "url", str(sub_track))
        raw_text = self._fetch_text(sub_url)

        if as_vtt:
            out_text = srt_to_vtt(raw_text)
            content_type = "text/vtt; charset=utf-8"
        else:
            out_text = raw_text
            content_type = "text/plain; charset=utf-8"

        self._send_bytes(out_text.encode("utf-8"), content_type, head_only)


class StreamProxy:
    def __init__(self, stream: StreamInfo, preferred_lang: str = "ind") -> None:
        self.stream = stream
        self.preferred_lang = preferred_lang.lower()
        self.client = httpx.Client(
            limits=httpx.Limits(
                max_connections=UPSTREAM_MAX_CONNECTIONS,
                max_keepalive_connections=UPSTREAM_MAX_KEEPALIVE,
            ),
            timeout=UPSTREAM_TIMEOUT,
            follow_redirects=True,
        )
        try:
            self.server = StreamProxyServer(("127.0.0.1", 0), StreamProxyHandler)
        except Exception:
            self.client.close()
            raise
        self.server.proxy = self  # type: ignore
        self.port = self.server.server_port
        self._stop_lock = threading.Lock()
        self._stopped = False
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    @property
    def default_sub_idx(self) -> int:
        if not self.stream.subtitles:
            return -1

        pref = self.preferred_lang
        # 1. Match preferred language
        for i, s in enumerate(self.stream.subtitles):
            s_lang = getattr(s, "lang", "").lower()
            s_label = getattr(s, "label", "").lower()
            if pref in s_lang or pref in s_label or ("ind" in pref and ("id" in s_lang or "indo" in s_label)):
                return i

        # 2. Fallback to English
        for i, s in enumerate(self.stream.subtitles):
            s_lang = getattr(s, "lang", "").lower()
            s_label = getattr(s, "label", "").lower()
            if "eng" in s_lang or "en" in s_lang or "english" in s_label:
                return i

        # 3. Fallback to first available
        return 0

    def get_play_url(self) -> str:
        """Returns the local proxy URL to feed to MPV/VLC."""
        url_lower = self.stream.url.lower().split("?")[0]
        if ".m3u8" in url_lower:
            return f"http://127.0.0.1:{self.port}/master.m3u8"
        else:
            return f"http://127.0.0.1:{self.port}/video"

    def get_chosen_sub_url(self) -> str | None:
        """Returns the local subtitle URL for external players like VLC Android."""
        idx = self.default_sub_idx
        if idx >= 0:
            return f"http://127.0.0.1:{self.port}/sub/{idx}.vtt"
        return None

    def stop(self) -> None:
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
        try:
            self.server.shutdown()
        except Exception:
            pass
        try:
            self.server.server_close()
        except Exception:
            pass
        try:
            self.client.close()
        except Exception:
            pass
