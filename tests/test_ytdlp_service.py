import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest
import requests

from bot.ytdlp_service import (
    MAX_PLAYLIST_TRACKS,
    SPOTIFY_URL_RE,
    _extract_thumbnail,
    _normalize_entry,
    extract_tracks_from_url,
    get_fresh_stream_url,
    get_related_track,
    resolve_spotify_url,
    search_youtube,
)


def _mock_ytdl_with(info):
    mock_ydl = MagicMock()
    mock_ydl.extract_info.return_value = info
    mock_cls = MagicMock()
    mock_cls.return_value.__enter__.return_value = mock_ydl
    mock_cls.return_value.__exit__.return_value = False
    return mock_cls, mock_ydl


def test_spotify_url_regex():
    assert SPOTIFY_URL_RE.match("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")
    assert SPOTIFY_URL_RE.match("http://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")
    assert SPOTIFY_URL_RE.match("https://open.spotify.com/intl-en/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc")
    assert SPOTIFY_URL_RE.match("https://open.spotify.com/album/1ATL5GLyefJaxhQzSPVrLX")
    assert not SPOTIFY_URL_RE.match("https://open.spotify.com/artist/12345")
    assert not SPOTIFY_URL_RE.match("https://www.youtube.com/watch?v=dQw4w9WgXcQ")


def test_extract_thumbnail_variants():
    assert _extract_thumbnail({"thumbnail": "https://img/direct.jpg"}) == "https://img/direct.jpg"
    assert (
        _extract_thumbnail(
            {"thumbnails": [{"url": "https://img/1.jpg"}, {"url": "https://img/2.jpg"}]}
        )
        == "https://img/2.jpg"
    )
    assert _extract_thumbnail({"thumbnails": [{"width": 100}]}) is None
    assert _extract_thumbnail({}) is None


def test_normalize_entry_fallbacks():
    full = _normalize_entry(
        {
            "id": "vid1",
            "duration": 125.8,
            "title": "My Video",
            "webpage_url": "https://youtu.be/vid1",
            "thumbnail": "https://img/thumb.jpg",
        }
    )
    assert full == {
        "id": "vid1",
        "duration": 125,
        "title": "My Video",
        "webpage_url": "https://youtu.be/vid1",
        "thumbnail": "https://img/thumb.jpg",
    }

    from_url = _normalize_entry({"id": "vid2", "url": "https://example.com/watch"})
    assert from_url["webpage_url"] == "https://example.com/watch"
    assert from_url["title"] == "Unknown Title"
    assert from_url["duration"] == 0

    from_id = _normalize_entry({"id": "vid3", "url": "vid3"})
    assert from_id["webpage_url"] == "https://www.youtube.com/watch?v=vid3"

    from_fallback = _normalize_entry({}, fallback_url="https://fallback.example")
    assert from_fallback["webpage_url"] == "https://fallback.example"


def test_extract_tracks_from_url_single_and_search():
    single_info = {"id": "a1", "title": "Single", "duration": 90, "webpage_url": "https://youtu.be/a1"}
    mock_cls, _ = _mock_ytdl_with(single_info)
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls):
        tracks = asyncio.run(extract_tracks_from_url("https://youtu.be/a1"))
    assert len(tracks) == 1
    assert tracks[0]["title"] == "Single"

    search_info = {
        "_type": "playlist",
        "entries": [
            {"id": "s1", "title": "First Hit", "duration": 200},
            {"id": "s2", "title": "Second Hit", "duration": 210},
        ],
    }
    mock_cls, _ = _mock_ytdl_with(search_info)
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls):
        tracks = asyncio.run(extract_tracks_from_url("ytsearch:lofi"))
    assert len(tracks) == 1
    assert tracks[0]["id"] == "s1"


def test_extract_tracks_from_url_playlist_filtering_and_cap():
    filtered_entries = [
        None,
        {"id": "del", "title": "[Deleted video]"},
        {"id": "priv", "title": "[Private video]"},
        {"id": "ok1", "title": "Valid Song", "duration": 60},
    ]
    mock_cls, _ = _mock_ytdl_with({"_type": "playlist", "entries": filtered_entries})
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls):
        filtered_tracks = asyncio.run(extract_tracks_from_url("https://www.youtube.com/playlist?list=PL123"))
    assert len(filtered_tracks) == 1
    assert filtered_tracks[0]["id"] == "ok1"

    many_entries = [{"id": f"id{i}", "title": f"Song {i}", "duration": 60 + i} for i in range(MAX_PLAYLIST_TRACKS + 5)]
    mock_cls2, _ = _mock_ytdl_with({"_type": "playlist", "entries": many_entries})
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls2):
        tracks = asyncio.run(extract_tracks_from_url("https://www.youtube.com/playlist?list=PL456"))

    assert len(tracks) == MAX_PLAYLIST_TRACKS
    assert tracks[0]["id"] == "id0"
    assert tracks[-1]["id"] == f"id{MAX_PLAYLIST_TRACKS - 1}"


@pytest.mark.parametrize(
    "info",
    [
        None,
        {"_type": "playlist", "entries": []},
        {"_type": "playlist", "entries": [{"id": "1", "title": "[Deleted video]"}]},
    ],
)
def test_extract_tracks_from_url_errors(info):
    mock_cls, _ = _mock_ytdl_with(info)
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls):
        with pytest.raises(ValueError):
            asyncio.run(extract_tracks_from_url("https://www.youtube.com/playlist?list=empty"))


def test_search_youtube():
    info = {
        "entries": [
            {"id": "1", "title": "Res 1", "duration": 100, "uploader": "Chan 1"},
            None,
            {"id": "2", "title": "Res 2", "duration": 200, "channel": "Chan 2"},
            {"id": "3", "title": "Res 3", "duration": 300},
        ]
    }
    mock_cls, mock_ydl = _mock_ytdl_with(info)
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls):
        results = asyncio.run(search_youtube("synthwave", limit=2))

    mock_ydl.extract_info.assert_called_once_with("ytsearch2:synthwave", download=False)
    assert len(results) == 2
    assert results[0]["uploader"] == "Chan 1"
    assert results[1]["uploader"] == "Chan 2"

    empty_cls, _ = _mock_ytdl_with(None)
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", empty_cls):
        assert asyncio.run(search_youtube("nothing", limit=5)) == []


def _spotify_html(entity: dict) -> str:
    payload = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script></html>'


def test_resolve_spotify_url_track_playlist_and_album():
    track_resp = MagicMock()
    track_resp.text = _spotify_html(
        {
            "name": "Around the World",
            "artists": [{"name": "Daft Punk"}],
            "duration": 429000,
        }
    )
    with patch("bot.ytdlp_service.requests.get", return_value=track_resp) as mock_get:
        tracks = asyncio.run(resolve_spotify_url("https://open.spotify.com/track/abc123"))
    mock_get.assert_called_once()
    assert tracks == [
        {
            "id": "",
            "duration": 429,
            "title": "Daft Punk - Around the World",
            "webpage_url": "ytsearch:Daft Punk Around the World",
            "thumbnail": None,
        }
    ]

    playlist_items = [
        {"title": f"Track {i}", "subtitle": f"Artist {i}", "duration": 180000}
        for i in range(MAX_PLAYLIST_TRACKS + 3)
    ]
    playlist_resp = MagicMock()
    playlist_resp.text = _spotify_html({"trackList": playlist_items})
    with patch("bot.ytdlp_service.requests.get", return_value=playlist_resp):
        tracks = asyncio.run(resolve_spotify_url("https://open.spotify.com/playlist/pl123"))
    assert len(tracks) == MAX_PLAYLIST_TRACKS
    assert tracks[0]["title"] == "Artist 0 - Track 0"
    assert tracks[0]["webpage_url"] == "ytsearch:Artist 0 Track 0"

    album_resp = MagicMock()
    album_resp.text = _spotify_html({"trackList": [{"name": "Instrumental", "duration": 95000}]})
    with patch("bot.ytdlp_service.requests.get", return_value=album_resp):
        album_tracks = asyncio.run(resolve_spotify_url("https://open.spotify.com/album/alb123"))
    assert album_tracks[0]["title"] == "Instrumental"
    assert album_tracks[0]["duration"] == 95


def test_resolve_spotify_url_error_cases():
    with pytest.raises(ValueError, match="Unsupported Spotify URL"):
        asyncio.run(resolve_spotify_url("https://youtube.com/watch?v=123"))

    no_script = MagicMock(text="<html>no script</html>")
    with patch("bot.ytdlp_service.requests.get", return_value=no_script):
        with pytest.raises(ValueError, match="Could not parse"):
            asyncio.run(resolve_spotify_url("https://open.spotify.com/track/abc123"))

    empty_entity = MagicMock(text=_spotify_html({}))
    with patch("bot.ytdlp_service.requests.get", return_value=empty_entity):
        with pytest.raises(ValueError, match="Empty Spotify entity"):
            asyncio.run(resolve_spotify_url("https://open.spotify.com/track/abc123"))

    empty_tracks = MagicMock(text=_spotify_html({"trackList": []}))
    with patch("bot.ytdlp_service.requests.get", return_value=empty_tracks):
        with pytest.raises(ValueError, match="No tracks found"):
            asyncio.run(resolve_spotify_url("https://open.spotify.com/playlist/pl123"))

    http_err_resp = MagicMock()
    http_err_resp.raise_for_status.side_effect = requests.HTTPError("503")
    with patch("bot.ytdlp_service.requests.get", return_value=http_err_resp):
        with pytest.raises(requests.HTTPError):
            asyncio.run(resolve_spotify_url("https://open.spotify.com/track/abc123"))


def test_get_fresh_stream_url_variants():
    direct_info = {
        "id": "vid1",
        "title": "Stream Song",
        "duration": 150,
        "url": "https://cdn.example/audio.m4a",
        "webpage_url": "https://www.youtube.com/watch?v=vid1",
    }
    mock_cls, mock_ydl = _mock_ytdl_with(direct_info)
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls):
        stream_url, meta = asyncio.run(get_fresh_stream_url("vid1"))
    mock_ydl.extract_info.assert_called_once_with("https://www.youtube.com/watch?v=vid1", download=False)
    assert stream_url == "https://cdn.example/audio.m4a"
    assert meta["id"] == "vid1"

    playlist_info = {
        "_type": "playlist",
        "entries": [
            {
                "id": "vid2",
                "title": "From Search",
                "requested_formats": [
                    {"acodec": "none", "url": "https://cdn.example/video.mp4"},
                    {"acodec": "opus", "url": "https://cdn.example/audio.webm"},
                ],
            }
        ],
    }
    mock_cls, mock_ydl = _mock_ytdl_with(playlist_info)
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls):
        stream_url, meta = asyncio.run(get_fresh_stream_url("ytsearch:query"))
    mock_ydl.extract_info.assert_called_once_with("ytsearch:query", download=False)
    assert stream_url == "https://cdn.example/audio.webm"
    assert meta["title"] == "From Search"

    for bad_info in ({"_type": "playlist", "entries": []}, {"id": "vid3", "title": "No URL"}):
        bad_cls, _ = _mock_ytdl_with(bad_info)
        with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", bad_cls):
            with pytest.raises(ValueError):
                asyncio.run(get_fresh_stream_url("https://youtu.be/vid3"))


def test_get_related_track():
    assert asyncio.run(get_related_track("", set())) is None

    mix_info = {
        "entries": [
            None,
            {"id": "cur", "title": "Current"},
            {"id": "seen1", "title": "Already Seen"},
            {"id": "del", "title": "[Deleted video]"},
            {"id": "priv", "title": "[Private video]"},
            {"id": "next1", "title": "Fresh Track", "duration": 210},
        ]
    }
    mock_cls, mock_ydl = _mock_ytdl_with(mix_info)
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", mock_cls):
        related = asyncio.run(get_related_track("cur", {"seen1"}))
    mock_ydl.extract_info.assert_called_once_with(
        "https://www.youtube.com/watch?v=cur&list=RDcur",
        download=False,
    )
    assert related is not None
    assert related["id"] == "next1"
    assert related["title"] == "Fresh Track"

    fail_cls, fail_ydl = _mock_ytdl_with(None)
    fail_ydl.extract_info.side_effect = RuntimeError("network down")
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", fail_cls):
        assert asyncio.run(get_related_track("cur", set())) is None

    empty_cls, _ = _mock_ytdl_with({"entries": [{"id": "cur", "title": "Current"}]})
    with patch("bot.ytdlp_service.yt_dlp.YoutubeDL", empty_cls):
        assert asyncio.run(get_related_track("cur", set())) is None
