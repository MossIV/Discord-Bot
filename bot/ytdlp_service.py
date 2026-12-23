import asyncio
import json
import logging
import re

import requests
import yt_dlp

LOUDNORM_FILTER = "loudnorm=I=-16:TP=-1.5:LRA=11"
MAX_PLAYLIST_TRACKS = 50
SPOTIFY_URL_RE = re.compile(
    r"https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(track|playlist|album)/([A-Za-z0-9]+)"
)


def _extract_thumbnail(entry: dict) -> str | None:
    if entry.get("thumbnail"):
        return entry["thumbnail"]
    thumbs = entry.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        last = thumbs[-1]
        if isinstance(last, dict) and last.get("url"):
            return last["url"]
    return None


def _normalize_entry(entry: dict, fallback_url: str = "") -> dict:
    video_id = entry.get("id") or ""
    webpage_url = entry.get("webpage_url") or ""
    if not webpage_url.startswith("http"):
        raw_url = entry.get("url") or ""
        if raw_url.startswith("http"):
            webpage_url = raw_url
        elif video_id:
            webpage_url = f"https://www.youtube.com/watch?v={video_id}"
        else:
            webpage_url = fallback_url

    return {
        "id": video_id,
        "duration": int(entry.get("duration") or 0),
        "title": entry.get("title") or "Unknown Title",
        "webpage_url": webpage_url,
        "thumbnail": _extract_thumbnail(entry),
    }


async def extract_tracks_from_url(url: str) -> list[dict]:
    """Extract track metadata from a URL or search query, flattening playlists quickly."""

    def extract() -> list[dict]:
        ydl_opts = {
            "format": "bestaudio/best",
            "extract_flat": "in_playlist",
            "playlistend": MAX_PLAYLIST_TRACKS,
            "skip_download": True,
            "quiet": True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise ValueError("No metadata returned")

            if info.get("_type") == "playlist" or "entries" in info:
                entries = [e for e in (info.get("entries") or []) if e]
                if not entries:
                    raise ValueError("No entries found")
                if url.startswith("ytsearch:"):
                    return [_normalize_entry(entries[0], url)]
                tracks = []
                for entry in entries[:MAX_PLAYLIST_TRACKS]:
                    if entry.get("title") in ("[Deleted video]", "[Private video]"):
                        continue
                    tracks.append(_normalize_entry(entry, url))
                if not tracks:
                    raise ValueError("No playable entries found in playlist")
                return tracks

            return [_normalize_entry(info, url)]

    return await asyncio.to_thread(extract)


async def search_youtube(query: str, limit: int = 5) -> list[dict]:
    """Search YouTube and return up to `limit` flat metadata results."""

    def search() -> list[dict]:
        ydl_opts = {
            "extract_flat": True,
            "skip_download": True,
            "quiet": True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
            entries = [e for e in ((info or {}).get("entries") or []) if e]
            results = []
            for entry in entries[:limit]:
                item = _normalize_entry(entry)
                item["uploader"] = entry.get("uploader") or entry.get("channel") or ""
                results.append(item)
            return results

    return await asyncio.to_thread(search)


async def resolve_spotify_url(url: str) -> list[dict]:
    """Resolve a Spotify track, playlist, or album URL into YouTube search track entries."""
    match = SPOTIFY_URL_RE.match(url.strip())
    if not match:
        raise ValueError("Unsupported Spotify URL")

    kind, item_id = match.groups()
    embed_url = f"https://open.spotify.com/embed/{kind}/{item_id}"

    def _fetch() -> list[dict]:
        resp = requests.get(
            embed_url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        resp.raise_for_status()
        script_match = re.search(
            r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
            resp.text,
        )
        if not script_match:
            raise ValueError("Could not parse Spotify metadata")

        data = json.loads(script_match.group(1))
        entity = (
            data.get("props", {})
            .get("pageProps", {})
            .get("state", {})
            .get("data", {})
            .get("entity", {})
        )
        if not entity:
            raise ValueError("Empty Spotify entity data")

        tracks: list[dict] = []
        if kind == "track":
            name = entity.get("name") or entity.get("title") or ""
            artists = ", ".join(
                a.get("name") for a in entity.get("artists", []) if a.get("name")
            )
            dur_s = (entity.get("duration") or 0) // 1000
            title = f"{artists} - {name}" if artists else name
            query = f"{artists} {name}".strip()
            if title:
                tracks.append(
                    {
                        "id": "",
                        "duration": dur_s,
                        "title": title,
                        "webpage_url": f"ytsearch:{query}",
                        "thumbnail": None,
                    }
                )
        else:
            for item in (entity.get("trackList") or [])[:MAX_PLAYLIST_TRACKS]:
                name = item.get("title") or item.get("name") or ""
                artists = item.get("subtitle") or ""
                dur_s = (item.get("duration") or 0) // 1000
                title = f"{artists} - {name}" if artists else name
                query = f"{artists} {name}".strip()
                if title:
                    tracks.append(
                        {
                            "id": "",
                            "duration": dur_s,
                            "title": title,
                            "webpage_url": f"ytsearch:{query}",
                            "thumbnail": None,
                        }
                    )

        if not tracks:
            raise ValueError("No tracks found in Spotify URL")
        return tracks

    return await asyncio.to_thread(_fetch)


async def get_fresh_stream_url(video_id_or_url: str) -> tuple[str, dict]:
    """Extract fresh streaming URL and updated metadata right before playback."""

    def extract() -> tuple[str, dict]:
        ydl_opts = {
            "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
            "noplaylist": True,
            "quiet": True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            url_to_extract = video_id_or_url
            if not url_to_extract.startswith(("http://", "https://", "ytsearch:")):
                url_to_extract = f"https://www.youtube.com/watch?v={url_to_extract}"

            info = ydl.extract_info(url_to_extract, download=False)
            if "_type" in info and info["_type"] == "playlist":
                entries = [e for e in (info.get("entries") or []) if e]
                if not entries:
                    raise ValueError("No matching stream found")
                info = entries[0]

            stream_url = info.get("url")
            if not stream_url and info.get("requested_formats"):
                for fmt in info["requested_formats"]:
                    if fmt.get("acodec") != "none" and fmt.get("url"):
                        stream_url = fmt["url"]
                        break
            if not stream_url:
                raise ValueError("No playable stream URL found")
            return stream_url, _normalize_entry(info, url_to_extract)

    return await asyncio.to_thread(extract)


async def get_related_track(video_id: str, seen_ids: set[str]) -> dict | None:
    """Fetch a related YouTube track via YouTube's RD mix playlist."""
    if not video_id:
        return None

    def extract() -> dict | None:
        ydl_opts = {
            "extract_flat": "in_playlist",
            "playlistend": 15,
            "skip_download": True,
            "quiet": True,
        }
        mix_url = f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(mix_url, download=False)
        except Exception:
            logging.debug("Autoplay mix lookup failed for %s", video_id, exc_info=True)
            return None

        for entry in (info or {}).get("entries") or []:
            if not entry:
                continue
            eid = entry.get("id")
            if not eid or eid == video_id or eid in seen_ids:
                continue
            if entry.get("title") in (None, "[Deleted video]", "[Private video]"):
                continue
            return _normalize_entry(entry)
        return None

    return await asyncio.to_thread(extract)
