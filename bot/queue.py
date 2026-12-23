import asyncio
from collections import deque
from enum import Enum
import random


class LoopMode(str, Enum):
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"


class GuildQueue:
    """Async deque-backed queue supporting front insertion, snapshots, shuffling, and reordering."""

    def __init__(self):
        self._items: deque[dict] = deque()
        self._not_empty = asyncio.Event()

    def append(self, item: dict) -> None:
        self._items.append(item)
        self._not_empty.set()

    def appendleft(self, item: dict) -> None:
        self._items.appendleft(item)
        self._not_empty.set()

    async def get(self) -> dict:
        while not self._items:
            self._not_empty.clear()
            await self._not_empty.wait()
        item = self._items.popleft()
        if not self._items:
            self._not_empty.clear()
        return item

    def peek(self) -> dict | None:
        return self._items[0] if self._items else None

    def snapshot(self) -> list[dict]:
        return list(self._items)

    def remove(self, index: int) -> dict:
        item = self._items[index]
        del self._items[index]
        if not self._items:
            self._not_empty.clear()
        return item

    def move(self, src: int, dst: int) -> dict:
        item = self._items[src]
        del self._items[src]
        self._items.insert(dst, item)
        return item

    def shuffle(self) -> None:
        items = list(self._items)
        random.shuffle(items)
        self._items = deque(items)

    def clear(self) -> None:
        self._items.clear()
        self._not_empty.clear()

    def __len__(self) -> int:
        return len(self._items)

    def __bool__(self) -> bool:
        return bool(self._items)


def format_duration(seconds: int | float | None) -> str:
    total = max(0, int(seconds or 0))
    if total >= 3600:
        hours = total // 3600
        minutes = (total % 3600) // 60
        secs = total % 60
        return f"{hours}h {minutes}m {secs}s"
    if total >= 60:
        minutes = total // 60
        secs = total % 60
        return f"{minutes}m {secs}s"
    return f"{total}s"


def format_uptime(seconds: int | float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or parts:
        parts.append(f"{hours}h")
    if minutes or parts:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def format_progress_bar(elapsed: float, total: float, length: int = 12) -> str:
    if total <= 0 or length <= 0:
        return ""
    ratio = max(0.0, min(1.0, elapsed / total))
    pos = min(length - 1, int(ratio * length))
    return "".join("●" if i == pos else "━" if i < pos else "─" for i in range(length))


def clean_track(item: dict) -> dict:
    return {
        k: v
        for k, v in item.items()
        if k not in ("_prefetched_url", "_prefetched_at", "_started_at")
    }
