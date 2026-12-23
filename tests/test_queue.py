import asyncio

import pytest

from bot.queue import (
    GuildQueue,
    LoopMode,
    clean_track,
    format_duration,
    format_progress_bar,
    format_uptime,
)


def test_guild_queue_basic_operations():
    q = GuildQueue()
    assert len(q) == 0
    assert not q
    assert q.peek() is None
    assert q.snapshot() == []

    q.append({"id": "1", "title": "First"})
    q.append({"id": "2", "title": "Second"})
    q.appendleft({"id": "0", "title": "Urgent"})

    assert len(q) == 3
    assert bool(q)
    assert q.peek() == {"id": "0", "title": "Urgent"}
    assert [x["title"] for x in q.snapshot()] == ["Urgent", "First", "Second"]


def test_guild_queue_move_and_remove():
    q = GuildQueue()
    for i in range(4):
        q.append({"id": str(i), "title": f"Track {i}"})

    moved = q.move(3, 1)
    assert moved["title"] == "Track 3"
    assert [x["title"] for x in q.snapshot()] == ["Track 0", "Track 3", "Track 1", "Track 2"]

    moved_back = q.move(1, 3)
    assert moved_back["title"] == "Track 3"
    assert [x["title"] for x in q.snapshot()] == ["Track 0", "Track 1", "Track 2", "Track 3"]

    same = q.move(2, 2)
    assert same["title"] == "Track 2"
    assert [x["title"] for x in q.snapshot()] == ["Track 0", "Track 1", "Track 2", "Track 3"]

    with pytest.raises(IndexError):
        q.move(10, 0)

    removed = q.remove(1)
    assert removed["title"] == "Track 1"
    assert [x["title"] for x in q.snapshot()] == ["Track 0", "Track 2", "Track 3"]

    with pytest.raises(IndexError):
        q.remove(99)


def test_guild_queue_remove_last_clears_not_empty():
    async def scenario():
        q = GuildQueue()
        q.append({"id": "1", "title": "Only"})
        q.remove(0)
        assert len(q) == 0
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(q.get(), timeout=0.05)

    asyncio.run(scenario())


def test_guild_queue_shuffle_and_clear():
    q = GuildQueue()
    q.shuffle()
    assert q.snapshot() == []

    q.append({"id": "1", "title": "Solo"})
    q.shuffle()
    assert q.snapshot() == [{"id": "1", "title": "Solo"}]

    for i in range(2, 10):
        q.append({"id": str(i), "title": f"Track {i}"})
    before = [x["id"] for x in q.snapshot()]
    q.shuffle()
    after = [x["id"] for x in q.snapshot()]
    assert sorted(after) == sorted(before)

    q.clear()
    assert len(q) == 0
    assert not q
    assert q.snapshot() == []


def test_guild_queue_async_get_and_wake():
    async def scenario():
        q = GuildQueue()
        results = []

        async def consumer():
            results.append(await q.get())
            results.append(await q.get())

        task = asyncio.create_task(consumer())
        await asyncio.sleep(0.02)
        assert results == []

        q.append({"id": "1", "title": "One"})
        await asyncio.sleep(0.02)
        q.appendleft({"id": "2", "title": "Two"})
        await asyncio.wait_for(task, timeout=1.0)
        assert [item["id"] for item in results] == ["1", "2"]
        assert len(q) == 0

    asyncio.run(scenario())


def test_guild_queue_get_cancellation():
    async def scenario():
        q = GuildQueue()
        task = asyncio.create_task(q.get())
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_loop_mode_values():
    assert LoopMode.OFF == "off"
    assert LoopMode.OFF.value == "off"
    assert LoopMode.TRACK.value == "track"
    assert LoopMode.QUEUE.value == "queue"
    assert LoopMode("queue") is LoopMode.QUEUE


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (None, "0s"),
        (-15, "0s"),
        (0, "0s"),
        (45, "45s"),
        (59.9, "59s"),
        (60, "1m 0s"),
        (125, "2m 5s"),
        (3600, "1h 0m 0s"),
        (3665, "1h 1m 5s"),
    ],
)
def test_format_duration(seconds, expected):
    assert format_duration(seconds) == expected


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (-5, "0s"),
        (0, "0s"),
        (42, "42s"),
        (65, "1m 5s"),
        (3661, "1h 1m 1s"),
        (86400, "1d 0h 0m 0s"),
        (90061, "1d 1h 1m 1s"),
    ],
)
def test_format_uptime(seconds, expected):
    assert format_uptime(seconds) == expected


def test_format_progress_bar():
    assert format_progress_bar(10, 0) == ""
    assert format_progress_bar(10, -5) == ""
    assert format_progress_bar(10, 100, length=0) == ""

    start_bar = format_progress_bar(-10, 100, length=10)
    assert len(start_bar) == 10
    assert start_bar.startswith("●")

    mid_bar = format_progress_bar(50, 100, length=10)
    assert len(mid_bar) == 10
    assert mid_bar[5] == "●"
    assert mid_bar[:5] == "━━━━━"
    assert mid_bar[6:] == "────"

    end_bar = format_progress_bar(500, 100, length=10)
    assert len(end_bar) == 10
    assert end_bar == "━━━━━━━━━●"


def test_clean_track_strips_internal_keys_without_mutating():
    original = {
        "id": "abc",
        "title": "Song",
        "requested_by": "Alice",
        "_prefetched_url": "https://secret",
        "_prefetched_at": 123.4,
        "_started_at": 456.7,
    }
    cleaned = clean_track(original)
    assert cleaned == {"id": "abc", "title": "Song", "requested_by": "Alice"}
    assert "_prefetched_url" in original
    assert "_prefetched_at" in original
    assert "_started_at" in original
