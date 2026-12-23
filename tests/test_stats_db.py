import concurrent.futures
import time

from bot.stats_db import StatsDB


def test_stats_db_creates_parent_dirs_and_uses_env_var(tmp_path, monkeypatch):
    target = tmp_path / "nested" / "dir" / "custom_stats.db"
    monkeypatch.setenv("STATS_DB_PATH", str(target))

    db = StatsDB()
    assert db.db_path == target
    assert target.is_file()


def test_top_tracks_ordering_limit_and_guild_isolation(stats_db, monkeypatch):
    timestamps = iter([100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0])
    monkeypatch.setattr(time, "time", lambda: next(timestamps))

    stats_db.record_play(1, 10, "Alice", "Track A", "https://example.com/a")
    stats_db.record_play(1, 20, "Bob", "Track A", "https://example.com/a")
    stats_db.record_play(1, 10, "Alice", "Track B", None)
    stats_db.record_play(1, 10, "Alice", "Track C", "https://example.com/c")
    stats_db.record_play(1, 10, "Alice", "Track B", None)
    stats_db.record_play(2, 30, "Carol", "Other Guild", "https://example.com/other")

    # Track A and Track B both have 2 plays; Track B was played more recently (t=104 vs t=101).
    top = stats_db.get_top_tracks(1, limit=10)
    assert top == [
        ("Track B", "", 2),
        ("Track A", "https://example.com/a", 2),
        ("Track C", "https://example.com/c", 1),
    ]

    limited = stats_db.get_top_tracks(1, limit=2)
    assert len(limited) == 2
    assert [row[0] for row in limited] == ["Track B", "Track A"]
    assert stats_db.get_top_tracks(999) == []


def test_guild_stats_empty_and_populated(stats_db):
    assert stats_db.get_guild_stats(999) == {
        "total_plays": 0,
        "unique_tracks": 0,
        "top_djs": [],
    }

    # Ignored in top_djs (None / empty user_name)
    stats_db.record_play(1, None, None, "Song 1", None)
    stats_db.record_play(1, 1, "", "Song 1", None)

    # 6 distinct requesters to test LIMIT 5
    for uid, name, count in [
        (10, "Alice", 4),
        (20, "Bob", 3),
        (30, "Carol", 2),
        (40, "Dave", 2),
        (50, "Eve", 2),
        (60, "Frank", 1),
    ]:
        for i in range(count):
            stats_db.record_play(1, uid, name, f"Song {uid}-{i}", "https://example.com")

    # Same user_id with updated display name groups together
    stats_db.record_play(1, 10, "Alice2", "Song 1", None)

    stats = stats_db.get_guild_stats(1)
    assert stats["total_plays"] == 17
    assert stats["unique_tracks"] == 15
    assert len(stats["top_djs"]) == 5
    assert stats["top_djs"][0][1] == 5
    assert stats["top_djs"][1] == ("Bob", 3)
    assert all(name != "Frank" for name, _ in stats["top_djs"])


def test_user_intro_crud_and_isolation(stats_db):
    assert stats_db.get_user_intro(1, 10) is None

    stats_db.set_user_intro(1, 10, "1.m4a")
    stats_db.set_user_intro(1, 20, "2.m4a")
    stats_db.set_user_intro(2, 10, "3.m4a")

    assert stats_db.get_user_intro(1, 10) == "1.m4a"
    assert stats_db.get_user_intro(1, 20) == "2.m4a"
    assert stats_db.get_user_intro(2, 10) == "3.m4a"

    # Overwrite via upsert
    stats_db.set_user_intro(1, 10, "special.m4a")
    assert stats_db.get_user_intro(1, 10) == "special.m4a"

    # Delete only target guild+user
    stats_db.set_user_intro(1, 10, None)
    assert stats_db.get_user_intro(1, 10) is None
    assert stats_db.get_user_intro(2, 10) == "3.m4a"


def test_stats_db_concurrent_writes(stats_db):
    def worker(worker_id: int) -> None:
        for i in range(10):
            stats_db.record_play(1, worker_id, f"User{worker_id}", f"Track {i}", "https://example.com")

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(worker, wid) for wid in range(4)]
        for fut in futures:
            fut.result()

    stats = stats_db.get_guild_stats(1)
    assert stats["total_plays"] == 40
    assert stats["unique_tracks"] == 10
