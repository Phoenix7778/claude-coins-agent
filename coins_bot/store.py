"""Хранилище запланированных покупок (простой JSON-файл + asyncio-лок).

Живёт на диске рядом с ботом, поэтому запланированные покупки переживают
перезапуск процесса.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

# Терминальные статусы — покупка больше не активна.
TERMINAL = {"success", "failed", "cancelled", "expired"}


def _slug_title(url: str) -> str:
    """Достаёт человекочитаемое имя из URL товара.

    .../velikodnja-radist-pisanka-c-/p-1146.html -> "Velikodnja radist pisanka"
    """
    m = re.search(r"/([^/]+?)/p-\d+\.html", url)
    if not m:
        return url
    slug = m.group(1).strip("-")
    words = [w for w in slug.split("-") if w]
    # хвостовые односимвольные маркеры категории НБУ (…-c- / …-n-) отбрасываем
    while words and len(words[-1]) == 1:
        words.pop()
    text = " ".join(words).strip()
    return (text[:1].upper() + text[1:]) if text else url


@dataclass
class Purchase:
    url: str
    buy_at: str                       # ISO-8601 с таймзоной
    chat_id: int
    quantity: int = 1
    title: str = ""
    status: str = "scheduled"         # scheduled|arming|running|success|failed|cancelled|expired
    last_error: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    created_at: str = field(default_factory=lambda: datetime.now().astimezone().isoformat())

    def __post_init__(self) -> None:
        if not self.title:
            self.title = _slug_title(self.url)

    @property
    def buy_dt(self) -> datetime:
        return datetime.fromisoformat(self.buy_at)

    @property
    def active(self) -> bool:
        return self.status not in TERMINAL


class Store:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self._lock = asyncio.Lock()
        self._items: dict[str, Purchase] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for d in raw:
                p = Purchase(**d)
                # незавершённые «в процессе» после перезапуска — снова в очередь
                if p.status in ("arming", "running"):
                    p.status = "scheduled"
                self._items[p.id] = p
            log.info("Загружено покупок из %s: %d", self.path, len(self._items))
        except Exception as e:  # noqa: BLE001
            log.error("Не удалось прочитать %s: %s", self.path, e)

    def _flush(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps([asdict(p) for p in self._items.values()],
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    async def add(self, p: Purchase) -> Purchase:
        async with self._lock:
            self._items[p.id] = p
            self._flush()
        return p

    async def set_status(self, pid: str, status: str, last_error: str = "") -> None:
        async with self._lock:
            p = self._items.get(pid)
            if not p:
                return
            p.status = status
            if last_error:
                p.last_error = last_error
            self._flush()

    async def cancel(self, pid: str) -> bool:
        async with self._lock:
            p = self._items.get(pid)
            if not p or not p.active:
                return False
            p.status = "cancelled"
            self._flush()
            return True

    def get(self, pid: str) -> Purchase | None:
        return self._items.get(pid)

    def active(self) -> list[Purchase]:
        return sorted((p for p in self._items.values() if p.active),
                      key=lambda p: p.buy_at)

    def for_chat(self, chat_id: int, only_active: bool = True) -> list[Purchase]:
        items = (p for p in self._items.values()
                 if p.chat_id == chat_id and (p.active or not only_active))
        return sorted(items, key=lambda p: p.buy_at)
