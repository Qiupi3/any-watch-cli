from __future__ import annotations

"""Loklok provider.

Search and title metadata come from the Loklok H5 API. Requests are signed with
a per-request random AES-128 key (the key itself is RSA-encrypted into the
``aesKey`` header) using pure-Python crypto helpers so the package has no
native crypto dependency.

Playback for anonymous users is resolved through the PC preview endpoint,
which returns a signed HLS playlist for the free preview window. Subtitles and
quality options come from the title detail response.
"""

import base64
import hashlib
import json
import re
import secrets
import time
from functools import lru_cache
from typing import Any, Optional

import httpx

from any_watch_core.aesgcm import aes_ecb_decrypt, aes_ecb_encrypt
from any_watch_core.base import (
    BaseProvider,
    EpisodeItem,
    MediaItem,
    MediaType,
    StreamInfo,
    SubtitleTrack,
)
from any_watch_core.extract import sort_key

H5_API_BASE = "https://h5-api.hehekang.com"
H5_WEB_BASE = "https://h5.loklok.team"
PC_API_BASES = (
    "https://web-api.netpop.app",
    "https://web-api.loklok.top",
)

H5_PUBLIC_KEY = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQC7GW1zgx9/ssgCjoZhuCvISy5N"
    "s9T2UgAzjJqS2uTGuCVtZsN3TE5wd4OIeiVG2TVDH2Gxlzrxd5jg7P6IiUKqsli"
    "SdZxx/ceqLDawKgvO8mJ+hJJsuIxSL7Bi6T0p+xH6ibw4orGfCFUJhGryE9hqp9q"
    "TRiHOMvgC2si1VqrgaQIDAQAB"
)
PC_PUBLIC_KEY = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDWCffTtEHjGe3dA6dLedsbSQAD"
    "5mQAVeXsSdnNWWtUPHLW+k04zBEWkuk3kRl2SWCRuuzq9SBcpBgG1lGBFSYgJrcWT"
    "TraxTVRrNYIsF6zwhZl1XKBagExtHVMPS3bHzCWS0mrWY7JWxn5ztneeXpar30Gk"
    "OTn0i0lLY165RFkAwIDAQAB"
)

_KEY_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_H5_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120 Mobile Safari/537.36"
)
_PC_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120 Safari/537.36"
)


# --------------------------------------------------------------------------- crypto
def _read_der_tlv(data: bytes, offset: int = 0) -> tuple[int, bytes, int]:
    tag = data[offset]
    offset += 1
    length = data[offset]
    offset += 1
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(data[offset : offset + count], "big")
        offset += count
    end = offset + length
    return tag, data[offset:end], end


@lru_cache(maxsize=4)
def _rsa_public_numbers(public_key_b64: str) -> tuple[int, int]:
    der = base64.b64decode(public_key_b64)
    tag, outer, _ = _read_der_tlv(der)
    if tag != 0x30:
        raise ValueError("Invalid RSA public key")
    _, _, offset = _read_der_tlv(outer)
    tag, bits, _ = _read_der_tlv(outer, offset)
    if tag != 0x03 or not bits:
        raise ValueError("Invalid RSA public key")
    _, sequence, _ = _read_der_tlv(bits[1:])
    _, modulus, offset = _read_der_tlv(sequence)
    _, exponent, _ = _read_der_tlv(sequence, offset)
    return int.from_bytes(modulus, "big"), int.from_bytes(exponent, "big")


def _rsa_encrypt_pkcs1(public_key_b64: str, text: str) -> str:
    modulus, exponent = _rsa_public_numbers(public_key_b64)
    size = (modulus.bit_length() + 7) // 8
    message = text.encode("utf-8")
    if len(message) > size - 11:
        raise ValueError("RSA message is too long")
    padding = bytearray()
    while len(padding) < size - 3 - len(message):
        byte = secrets.token_bytes(1)
        if byte != b"\x00":
            padding.extend(byte)
    encoded = b"\x00\x02" + bytes(padding) + b"\x00" + message
    encrypted = pow(int.from_bytes(encoded, "big"), exponent, modulus)
    return base64.b64encode(encrypted.to_bytes(size, "big")).decode("ascii")


def _gen_key() -> str:
    return "".join(secrets.choice(_KEY_ALPHABET) for _ in range(16))


def _aes_encrypt_b64(key: str, plaintext: str) -> str:
    return base64.b64encode(
        aes_ecb_encrypt(key.encode("utf-8"), plaintext.encode("utf-8"))
    ).decode("ascii")


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _flatten_js(value: Any, prefix: str = "") -> list[tuple[str, str]]:
    """Approximate the frontend's ``convertObj`` flattening rules."""
    entries: list[tuple[str, str]] = []
    if isinstance(value, list):
        for index, item in enumerate(value):
            key = f"{prefix}[{index}]"
            if isinstance(item, dict):
                entries.append(
                    (prefix, _convert_sorted(item))
                )
            elif isinstance(item, list):
                entries.append((prefix, _convert_plain({"key": item})))
            else:
                entries.append((key, _scalar(item)))
        return entries
    for key, item in value.items():
        if item is None:
            continue
        if isinstance(item, list):
            for index, child in enumerate(item):
                if isinstance(child, dict):
                    entries.append((key, _convert_sorted(child)))
                elif isinstance(child, list):
                    entries.append((key, _convert_plain({"key": child})))
                else:
                    entries.append((f"{key}[{index}]", _scalar(child)))
        elif isinstance(item, dict):
            entries.append((key, _convert_sorted(item)))
        else:
            entries.append((key, _scalar(item)))
    return entries


def _group_entries(entries: list[tuple[str, str]]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for key, value in entries:
        grouped.setdefault(key, []).append(value)
    return grouped


def _convert_sorted(value: Any) -> str:
    grouped = _group_entries(_flatten_js(value))
    return "".join("".join(grouped[key]) for key in sorted(grouped))


def _convert_plain(value: Any) -> str:
    return "".join(item for _, item in _flatten_js(value))


def _convert_pc(value: Any) -> str:
    grouped = _group_entries(_flatten_js(value))
    keys = sorted(grouped, reverse=True)
    joined = "".join("".join(grouped[key]) for key in keys)
    return base64.b64encode(joined.encode("utf-8")).decode("ascii")


def _h5_headers(payload: dict[str, Any], key: str) -> dict[str, str]:
    timestamp = str(int(time.time() * 1000))
    encoded = base64.b64encode(
        _convert_sorted(payload).encode("utf-8")
    ).decode("ascii")
    nonce = f"{timestamp}{encoded}".replace("+", "-").replace("/", "_")
    sign = hashlib.md5(
        _aes_encrypt_b64(key, nonce).encode("utf-8")
    ).hexdigest()
    return {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "lang": "en",
        "currentTime": timestamp,
        "sign": sign,
        "aesKey": _rsa_encrypt_pkcs1(H5_PUBLIC_KEY, key),
        "clientType": "H5",
        "versionCode": "32",
        "deviceid": "0123456789abcdef",
        "adid": "0123456789abcdef",
        "timezone": "GMT+0",
        "token": "",
        "User-Agent": _H5_USER_AGENT,
        "Origin": H5_WEB_BASE,
        "Referer": f"{H5_WEB_BASE}/",
    }


def _pc_headers(payload: dict[str, Any], key: str) -> dict[str, str]:
    timestamp = str(int(time.time() * 1000))
    nonce = f"{timestamp}{_convert_pc(payload)}"
    sign = hashlib.md5(
        _aes_encrypt_b64(key, nonce).encode("utf-8")
    ).hexdigest()
    return {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "lang": "en",
        "currentTime": timestamp,
        "sign": sign,
        "aesKey": _rsa_encrypt_pkcs1(PC_PUBLIC_KEY, key),
        "User-Agent": _PC_USER_AGENT,
        "Origin": "https://www.loklok.tv",
        "Referer": "https://www.loklok.tv/",
    }


def _extract_data(payload: Any, key: str) -> tuple[Any, Optional[str]]:
    if not isinstance(payload, dict):
        return None, "Loklok returned an unexpected response."
    status = payload.get("status")
    if status is not None:
        try:
            if int(status) >= 400:
                message = payload.get("message") or payload.get("error") or ""
                return None, f"Loklok API HTTP {status}: {message}".strip()
        except (TypeError, ValueError):
            pass
    code = payload.get("code")
    if code is not None and str(code) != "00000":
        message = str(payload.get("msg") or payload.get("message") or "").strip()
        detail = f"Loklok API error {code}"
        return None, f"{detail}: {message}" if message else detail
    if "data" not in payload:
        return None, "Loklok API response did not include data."

    data = payload.get("data")
    if isinstance(data, str) and data.strip():
        try:
            raw = aes_ecb_decrypt(
                key.encode("utf-8"), base64.b64decode(data)
            )
        except Exception:
            return data, None
        text = raw.decode("utf-8", errors="replace")
        try:
            return json.loads(text), None
        except ValueError:
            return text, None
    return data, None


# --------------------------------------------------------------------------- parsing
def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _year(value: Any) -> str:
    match = re.search(r"(?:19|20)\d{2}", str(value or ""))
    return match.group(0) if match else ""


def _names(entries: Any) -> list[str]:
    names: list[str] = []
    if not isinstance(entries, list):
        return names
    for entry in entries:
        if isinstance(entry, dict):
            name = str(entry.get("name") or "").strip()
        else:
            name = str(entry or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _parse_definitions(entries: Any) -> list[dict[str, str]]:
    definitions: list[dict[str, str]] = []
    seen: set[str] = set()
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("code") or "").strip()
            if not code or code in seen:
                continue
            label = str(
                entry.get("fullDescription")
                or entry.get("description")
                or code
            ).strip()
            seen.add(code)
            definitions.append({"code": code, "label": label})
    if not definitions:
        definitions = [{"code": "GROOT_HD", "label": "1080P"}]
    return definitions


def _subtitle_lang(label: str, abbr: str) -> str:
    low = f"{label} {abbr}".lower()
    code = (abbr or "").strip().lower()
    if code in {"in_id", "id", "in", "ind", "id_id"} or "indonesia" in low:
        return "ind"
    if code in {"en", "eng", "en_us", "en_gb"} or "english" in low:
        return "eng"
    if code in {"ms", "msa", "may", "ms_my"} or "melayu" in low or "malay" in low:
        return "may"
    return code or "other"


def _parse_subtitles_raw(entries: Any) -> list[dict[str, str]]:
    subtitles: list[dict[str, str]] = []
    seen: set[str] = set()
    if not isinstance(entries, list):
        return subtitles
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("subtitlingUrl") or entry.get("url") or "").strip()
        if not url:
            continue
        if url.startswith("//"):
            url = f"https:{url}"
        if url in seen:
            continue
        seen.add(url)
        label = str(entry.get("language") or "Subtitle").strip()
        abbr = str(entry.get("languageAbbr") or "").strip()
        subtitles.append(
            {
                "url": url,
                "label": label or "Subtitle",
                "lang": _subtitle_lang(label, abbr),
            }
        )
    return subtitles


def _subtitle_tracks(entries: Any) -> list[SubtitleTrack]:
    tracks: list[SubtitleTrack] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("url") or "").strip()
        if not url:
            continue
        tracks.append(
            SubtitleTrack(
                url=url,
                label=str(entry.get("label") or "Subtitle"),
                lang=str(entry.get("lang") or "other"),
            )
        )
    return tracks


def _definition_resolution(definition: dict[str, str]) -> int:
    label = str(definition.get("label") or "")
    match = re.search(r"(\d{3,4})", label)
    if match:
        return int(match.group(1))
    code = str(definition.get("code") or "").upper()
    if code.endswith("HD"):
        return 1080
    if code.endswith("SD"):
        return 720
    if code.endswith("LD"):
        return 540
    if code.endswith("FD"):
        return 360
    return 0


def _choose_definition(
    definitions: list[dict[str, str]], quality: Optional[str]
) -> dict[str, str]:
    if not definitions:
        definitions = [{"code": "GROOT_HD", "label": "1080P"}]
    if quality:
        requested = str(quality).strip()
        upper = requested.upper()
        for definition in definitions:
            if definition["code"].upper() == upper:
                return definition
        digits = re.search(r"(\d{3,4})", requested)
        if digits:
            wanted = int(digits.group(1))
            return min(
                definitions,
                key=lambda item: abs(_definition_resolution(item) - wanted),
            )
        lowered = requested.lower()
        aliases = {
            "hd": 1080,
            "fhd": 1080,
            "sd": 720,
            "ld": 540,
            "fd": 360,
        }
        if lowered in aliases:
            wanted = aliases[lowered]
            return min(
                definitions,
                key=lambda item: abs(_definition_resolution(item) - wanted),
            )
    return max(definitions, key=_definition_resolution)


class LoklokProvider(BaseProvider):
    name = "Loklok"
    category = "Movie/Series"
    base_urls = (H5_WEB_BASE,)

    # ------------------------------------------------------------------ API
    async def _h5_call(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        payload: Optional[dict[str, Any]] = None,
    ) -> tuple[Any, Optional[str]]:
        body = payload or {}
        key = _gen_key()
        headers = _h5_headers(body, key)
        url = f"{H5_API_BASE}{path}"
        try:
            if method.upper() == "GET":
                response = await client.get(url, params=body, headers=headers)
            else:
                response = await client.post(
                    url,
                    headers=headers,
                    content=json.dumps(
                        body, ensure_ascii=False, separators=(",", ":")
                    ),
                )
        except Exception as exc:  # noqa: BLE001 - surfaced to caller
            return None, f"Loklok request failed: {type(exc).__name__}: {exc}"
        if response.status_code >= 400:
            return None, f"Loklok API HTTP {response.status_code}"
        try:
            payload_json = response.json()
        except ValueError:
            return None, "Loklok API returned invalid JSON."
        return _extract_data(payload_json, key)

    async def _pc_call(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        payload: dict[str, Any],
    ) -> tuple[Any, Optional[str]]:
        last_error: Optional[str] = None
        for base in PC_API_BASES:
            key = _gen_key()
            headers = _pc_headers(payload, key)
            url = f"{base}{path}"
            try:
                if method.upper() == "GET":
                    response = await client.get(
                        url, params=payload, headers=headers
                    )
                else:
                    response = await client.post(
                        url,
                        headers=headers,
                        content=json.dumps(
                            payload, ensure_ascii=False, separators=(",", ":")
                        ),
                    )
            except Exception as exc:  # noqa: BLE001 - try next mirror
                last_error = f"Loklok PC request failed: {type(exc).__name__}: {exc}"
                continue
            if response.status_code >= 400:
                last_error = f"Loklok PC API HTTP {response.status_code}"
                continue
            try:
                payload_json = response.json()
            except ValueError:
                last_error = "Loklok PC API returned invalid JSON."
                continue
            data, error = _extract_data(payload_json, key)
            if error:
                last_error = error
                continue
            return data, None
        return None, last_error or "Loklok PC API request failed."

    # --------------------------------------------------------------- search
    async def search(self, query: str) -> list[MediaItem]:
        query = (query or "").strip()
        if not query:
            return []
        payload = {"searchKeyWord": query, "size": 18}
        try:
            async with httpx.AsyncClient(
                timeout=25, follow_redirects=True
            ) as client:
                data, error = await self._h5_call(
                    client,
                    "POST",
                    "/cms/v2/h5/search/searchWithKeyWord",
                    payload,
                )
        except Exception:
            return []
        if error or not isinstance(data, list):
            return []

        results: list[MediaItem] = []
        seen: set[str] = set()
        for entry in data:
            if not isinstance(entry, dict):
                continue
            content_id = str(entry.get("id") or "").strip()
            title = str(entry.get("name") or "").strip()
            if not content_id or not title or content_id in seen:
                continue
            seen.add(content_id)

            category = _to_int(
                entry.get("domainType", entry.get("category")), 0
            )
            sub_type = str(entry.get("subType") or "").upper()
            media_type = (
                MediaType.MOVIE
                if category == 0 or sub_type == "MOVIE"
                else MediaType.SERIES
            )
            year = _year(entry.get("releaseTime")) or _year(title)
            tags = _names(entry.get("categoryTag"))
            if not tags:
                tags = _names(entry.get("areas"))
            description = str(entry.get("introduction") or "").strip()
            thumbnail = (
                str(
                    entry.get("coverVerticalUrl")
                    or entry.get("coverHorizontalUrl")
                    or ""
                ).strip()
                or None
            )
            results.append(
                MediaItem(
                    id=content_id,
                    title=title,
                    provider=self.name,
                    media_type=media_type,
                    year=year or None,
                    category=self.category,
                    tags=tags,
                    thumbnail=thumbnail,
                    description=description or None,
                    extra={
                        "content_id": content_id,
                        "category": category,
                        "domain_type": category,
                        "sub_type": sub_type,
                        "episodes": entry.get("resourceNum"),
                        "resource_status": entry.get("resourceStatus"),
                        "score": entry.get("score"),
                        "url": f"{H5_WEB_BASE}/drama/{category}/{content_id}",
                    },
                )
            )
        return results

    # ------------------------------------------------------------- episodes
    async def get_episodes(
        self, item: MediaItem, season: int | None = None
    ) -> list[EpisodeItem]:
        if season is not None and season != 1:
            return []
        content_id = str(
            item.extra.get("content_id") or item.id or ""
        ).strip()
        category = _to_int(
            item.extra.get("category", item.extra.get("domain_type")), 0
        )
        if not content_id:
            raise RuntimeError("Loklok title id is missing.")

        payload = {"id": content_id, "category": category}
        async with httpx.AsyncClient(
            timeout=25, follow_redirects=True
        ) as client:
            data, error = await self._h5_call(
                client, "GET", "/cms/web/movieDrama/get", payload
            )
        if error:
            raise RuntimeError(error)
        if not isinstance(data, dict) or not data.get("id"):
            raise RuntimeError(
                "Loklok did not return details for this title. "
                "It may have been removed from the catalog."
            )

        actual_category = _to_int(data.get("category"), category)
        drame_type = ""
        if isinstance(data.get("drameTypeVo"), dict):
            drame_type = str(
                data["drameTypeVo"].get("drameType") or ""
            ).upper()
        is_movie = (
            actual_category == 0
            or drame_type == "MOVIE"
            or item.media_type == MediaType.MOVIE
        )
        detail_name = str(data.get("name") or item.title).strip()

        raw_episodes = data.get("episodeVo")
        if not isinstance(raw_episodes, list):
            raw_episodes = []

        episodes: list[EpisodeItem] = []
        seen: set[str] = set()
        for index, entry in enumerate(raw_episodes, start=1):
            if not isinstance(entry, dict) or entry.get("ellipsis"):
                continue
            episode_id = entry.get("id")
            if episode_id is None:
                continue
            episode_key = str(episode_id)
            if episode_key in seen:
                continue
            seen.add(episode_key)

            if is_movie:
                number = "1"
                title = detail_name or item.title
            else:
                series_no = entry.get("seriesNo")
                if series_no in (None, "", 0, "0"):
                    number = str(index)
                else:
                    number = str(series_no)
                episode_name = str(entry.get("name") or "").strip()
                title = episode_name or f"Episode {number}"

            episodes.append(
                EpisodeItem(
                    id=episode_key,
                    number=number,
                    title=title,
                    season=1,
                    media_title=detail_name or item.title,
                    extra={
                        "content_id": content_id,
                        "content_category": actual_category,
                        "episode_id": episode_id,
                        "definitions": _parse_definitions(
                            entry.get("definitionList")
                        ),
                        "subtitles": _parse_subtitles_raw(
                            entry.get("subtitlingList")
                        ),
                        "total_time": entry.get("totalTime"),
                        "series_no": entry.get("seriesNo"),
                        "vid": entry.get("vid"),
                        "content_title": detail_name,
                    },
                )
            )

        if not episodes:
            raise RuntimeError(
                "Loklok returned no playable episodes for this title."
            )
        episodes.sort(key=lambda ep: (ep.season, sort_key(ep.number)))
        return episodes

    # --------------------------------------------------------------- stream
    async def get_stream(
        self, episode: EpisodeItem, quality: str | None = None
    ) -> StreamInfo:
        extra = episode.extra or {}
        content_id = str(extra.get("content_id") or "").strip()
        if not content_id:
            raise RuntimeError("Loklok title id is missing.")
        category = _to_int(extra.get("content_category"), 0)
        episode_id = extra.get("episode_id", episode.id)
        definitions = extra.get("definitions")
        if not isinstance(definitions, list):
            definitions = []
        definition = _choose_definition(definitions, quality)

        payload = {
            "category": category,
            "contentId": content_id,
            "definition": definition["code"],
            "episodeId": _to_int(episode_id, 0),
        }
        async with httpx.AsyncClient(
            timeout=25, follow_redirects=True
        ) as client:
            data, error = await self._pc_call(
                client,
                "POST",
                "/cms/web/pc/movieDrama/previewInfo",
                payload,
            )
        if error:
            raise RuntimeError(error)
        if not isinstance(data, dict):
            raise RuntimeError("Loklok did not return playable media.")
        media_url = str(data.get("mediaUrl") or "").strip()
        if not media_url:
            raise RuntimeError(
                "Loklok did not return a playable stream for this episode."
            )
        if media_url.startswith("//"):
            media_url = f"https:{media_url}"

        subtitles = _subtitle_tracks(extra.get("subtitles"))
        if not subtitles and data.get("subtitlingList"):
            subtitles = _subtitle_tracks(
                _parse_subtitles_raw(data.get("subtitlingList"))
            )

        title = (
            f"{episode.media_title} - {episode.display_name}"
            if episode.media_title
            else episode.display_name
        )
        return StreamInfo(
            url=media_url,
            title=title,
            referer=f"{H5_WEB_BASE}/",
            subtitles=subtitles,
            quality=quality or definition.get("label"),
            extra={
                "preview": True,
                "free_duration": data.get("freeDuration"),
                "total_duration": data.get("totalDuration"),
                "definition": definition.get("code"),
            },
        )
