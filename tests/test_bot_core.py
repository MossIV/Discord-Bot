import asyncio

from bot.queue import (
    GuildQueue,
    LoopMode,
    clean_track,
    format_duration,
    format_progress_bar,
    format_uptime,
)
from bot.stats_db import StatsDB
from bot.ytdlp_service import SPOTIFY_URL_RE


def test_guild_queue_operations():
    q = GuildQueue()
    assert len(q) == 0
    assert not q

    q.append({"id": "1", "title": "First"})
    q.append({"id": "2", "title": "Second"})
    q.appendleft({"id": "0", "title": "Urgent"})
    assert len(q) == 3
    assert [x["title"] for x in q.snapshot()] == ["Urgent", "First", "Second"]
    assert q.peek()["title"] == "Urgent"

    moved = q.move(2, 0)
    assert moved["title"] == "Second"
    assert [x["title"] for x in q.snapshot()] == ["Second", "Urgent", "First"]

    removed = q.remove(1)
    assert removed["title"] == "Urgent"
    assert [x["title"] for x in q.snapshot()] == ["Second", "First"]

    q.shuffle()
    assert sorted(x["title"] for x in q.snapshot()) == ["First", "Second"]

    first_out = asyncio.run(q.get())
    assert first_out["title"] in {"First", "Second"}
    assert len(q) == 1

    q.clear()
    assert len(q) == 0
    assert not q


def test_formatters_and_clean_track():
    assert format_duration(0) == "0s"
    assert format_duration(45) == "45s"
    assert format_duration(125) == "2m 5s"
    assert format_duration(3665) == "1h 1m 5s"
    assert format_uptime(90061) == "1d 1h 1m 1s"

    assert format_progress_bar(0, 0) == ""
    bar = format_progress_bar(50, 100, length=10)
    assert len(bar) == 10
    assert "●" in bar

    assert LoopMode.OFF.value == "off"
    assert LoopMode.TRACK.value == "track"
    assert LoopMode.QUEUE.value == "queue"

    cleaned = clean_track(
        {
            "id": "abc",
            "title": "Song",
            "_prefetched_url": "https://secret",
            "_prefetched_at": 123.4,
            "_started_at": 456.7,
        }
    )
    assert cleaned == {"id": "abc", "title": "Song"}


def test_stats_db(tmp_path):
    db = StatsDB(tmp_path / "stats.db")

    db.record_play(1, 10, "Alice", "Track A", "https://example.com/a")
    db.record_play(1, 20, "Bob", "Track A", "https://example.com/a")
    db.record_play(1, 10, "Alice", "Track B", "https://example.com/b")
    db.record_play(2, 30, "Carol", "Other Guild Track", "https://example.com/c")

    top = db.get_top_tracks(1, limit=10)
    assert top == [
        ("Track A", "https://example.com/a", 2),
        ("Track B", "https://example.com/b", 1),
    ]

    stats = db.get_guild_stats(1)
    assert stats["total_plays"] == 3
    assert stats["unique_tracks"] == 2
    assert stats["top_djs"] == [("Alice", 2), ("Bob", 1)]

    assert db.get_user_intro(1, 10) is None
    db.set_user_intro(1, 10, "special.m4a")
    assert db.get_user_intro(1, 10) == "special.m4a"
    db.set_user_intro(1, 10, None)
    assert db.get_user_intro(1, 10) is None


def test_spotify_url_regex():
    assert SPOTIFY_URL_RE.match("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")
    assert SPOTIFY_URL_RE.match("https://open.spotify.com/intl-en/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc")
    assert SPOTIFY_URL_RE.match("https://open.spotify.com/album/1ATL5GLyefJaxhQzSPVrLX")
    assert not SPOTIFY_URL_RE.match("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
