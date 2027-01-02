from __future__ import annotations

import http.client
import sys
import threading
import time
import unittest
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CORE_PACKAGE = Path(__file__).resolve().parents[1] / "packages" / "any-watch-core"
if str(CORE_PACKAGE) not in sys.path:
    sys.path.insert(0, str(CORE_PACKAGE))

import httpx  # noqa: E402

from any_watch_core.base import StreamInfo, SubtitleTrack  # noqa: E402
from any_watch_core.proxy import StreamProxy  # noqa: E402

SEGMENT_BODY = bytes(range(256)) * 4096  # 1 MiB
SRT_BODY = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"


class UpstreamServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.connection_count = 0
        self.active_segments = 0
        self.max_active_segments = 0
        self.segment_delay = 0.0
        super().__init__(("127.0.0.1", 0), UpstreamHandler)

    def get_request(self):
        conn, address = super().get_request()
        with self.lock:
            self.connection_count += 1
        return conn, address


class UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    @property
    def upstream(self) -> UpstreamServer:
        return self.server  # type: ignore[return-value]

    def _send(self, status: int, body: bytes, content_type: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path

        if path == "/master.m3u8":
            playlist = (
                "#EXTM3U\n"
                "#EXT-X-TARGETDURATION:6\n"
                "#EXTINF:6.0,\n"
                "seg/0.ts\n"
                "#EXT-X-ENDLIST\n"
            ).encode()
            self._send(200, playlist, "application/vnd.apple.mpegurl")
            return

        if path == "/sub.srt":
            self._send(200, SRT_BODY.encode(), "text/plain; charset=utf-8")
            return

        if path.startswith("/seg/"):
            with self.upstream.lock:
                self.upstream.active_segments += 1
                self.upstream.max_active_segments = max(
                    self.upstream.max_active_segments,
                    self.upstream.active_segments,
                )
            try:
                if self.upstream.segment_delay:
                    time.sleep(self.upstream.segment_delay)
                range_header = self.headers.get("Range")
                if range_header and range_header.startswith("bytes="):
                    start_raw, end_raw = range_header[len("bytes=") :].split("-", 1)
                    start = int(start_raw)
                    end = int(end_raw) if end_raw else len(SEGMENT_BODY) - 1
                    end = min(end, len(SEGMENT_BODY) - 1)
                    body = SEGMENT_BODY[start : end + 1]
                    self._send(
                        206,
                        body,
                        "video/mp2t",
                        Accept_Ranges="bytes",
                        Content_Range=f"bytes {start}-{end}/{len(SEGMENT_BODY)}",
                    )
                else:
                    self._send(
                        200,
                        SEGMENT_BODY,
                        "video/mp2t",
                        Accept_Ranges="bytes",
                    )
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            finally:
                with self.upstream.lock:
                    self.upstream.active_segments -= 1
            return

        self._send(404, b"not found", "text/plain")


class StreamProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = UpstreamServer()
        self.upstream_thread = threading.Thread(
            target=self.upstream.serve_forever, daemon=True
        )
        self.upstream_thread.start()
        self.upstream_base = f"http://127.0.0.1:{self.upstream.server_port}"
        self.stream = StreamInfo(
            url=f"{self.upstream_base}/master.m3u8",
            title="Test stream",
            subtitles=[
                SubtitleTrack(
                    url=f"{self.upstream_base}/sub.srt",
                    label="English",
                    lang="eng",
                )
            ],
        )
        self.proxy = StreamProxy(self.stream)
        self.proxy_base = f"http://127.0.0.1:{self.proxy.port}"
        self.http = httpx.Client(trust_env=False, timeout=5.0)

    def tearDown(self) -> None:
        self.http.close()
        self.proxy.stop()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.upstream_thread.join(timeout=2)

    def segment_url(self, name: str) -> str:
        upstream_url = f"{self.upstream_base}/seg/{name}"
        query = urllib.parse.urlencode({"url": upstream_url})
        return f"{self.proxy_base}/proxy_segment?{query}"

    def test_concurrent_segment_requests_are_served_in_parallel(self) -> None:
        self.upstream.segment_delay = 0.35
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(
                pool.map(lambda i: self.http.get(self.segment_url(f"{i}.ts")), range(4))
            )
        elapsed = time.perf_counter() - started

        for response in responses:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, SEGMENT_BODY)
        self.assertGreaterEqual(self.upstream.max_active_segments, 2)
        # Four serialized upstream requests would take at least 1.4s.
        self.assertLess(elapsed, 1.0)

    def test_sequential_segment_requests_reuse_upstream_connection(self) -> None:
        for i in range(5):
            response = self.http.get(self.segment_url(f"{i}.ts"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.content), len(SEGMENT_BODY))

        self.assertEqual(self.upstream.connection_count, 1)

    def test_browser_connection_stays_open_between_requests(self) -> None:
        parsed = urllib.parse.urlparse(self.segment_url("keepalive.ts"))
        connection = http.client.HTTPConnection(
            parsed.hostname, parsed.port, timeout=5
        )
        try:
            for _ in range(2):
                connection.request("GET", f"{parsed.path}?{parsed.query}")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(len(response.read()), len(SEGMENT_BODY))
        finally:
            connection.close()

    def test_range_request_is_forwarded_and_preserved(self) -> None:
        response = self.http.get(
            self.segment_url("range.ts"),
            headers={"Range": "bytes=100-199"},
        )

        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, SEGMENT_BODY[100:200])
        self.assertEqual(response.headers["content-range"], "bytes 100-199/1048576")
        self.assertEqual(response.headers["accept-ranges"], "bytes")

    def test_head_returns_headers_without_a_body(self) -> None:
        response = self.http.head(self.segment_url("head.ts"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual(int(response.headers["content-length"]), len(SEGMENT_BODY))

    def test_media_playlist_rewrites_segments_through_proxy(self) -> None:
        response = self.http.get(f"{self.proxy_base}/master.m3u8")

        self.assertEqual(response.status_code, 200)
        self.assertIn("/proxy_segment?url=", response.text)
        self.assertIn(urllib.parse.quote(f"{self.upstream_base}/seg/0.ts"), response.text)

    def test_subtitle_is_converted_to_vtt(self) -> None:
        response = self.http.get(f"{self.proxy_base}/sub/0.vtt")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.text.startswith("WEBVTT"))
        self.assertIn("00:00:01.000 --> 00:00:02.000", response.text)


if __name__ == "__main__":
    unittest.main()
