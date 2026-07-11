"""Точное время: SNTP-синхронизация и ожидание целевого момента.

Локальные часы компьютера могут врать на секунды — для покупки в первые
миллисекунды это фатально. Поэтому перед стартом вычисляем смещение
локальных часов относительно NTP и дальше живём по «истинному» времени.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import statistics
import struct
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

NTP_EPOCH_DELTA = 2208988800  # секунд между 1900-01-01 и 1970-01-01


def _sntp_query(server: str, timeout: float = 2.0) -> float | None:
    """Один SNTP-запрос. Возвращает смещение (сек): true_time = time.time() + offset."""
    packet = b"\x1b" + 47 * b"\x00"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            t0 = time.time()
            s.sendto(packet, (server, 123))
            data, _ = s.recvfrom(512)
            t3 = time.time()
    except OSError:
        return None
    if len(data) < 48:
        return None

    def ts(offset: int) -> float:
        sec, frac = struct.unpack("!II", data[offset:offset + 8])
        return sec - NTP_EPOCH_DELTA + frac / 2**32

    t1 = ts(32)  # receive timestamp сервера
    t2 = ts(40)  # transmit timestamp сервера
    if t2 <= 0:
        return None
    return ((t1 - t0) + (t2 - t3)) / 2.0


class Clock:
    """Часы с поправкой на NTP-смещение."""

    def __init__(self) -> None:
        self.offset = 0.0
        self.synced = False

    def sync(self, servers: list[str], samples: int = 3) -> None:
        offsets: list[float] = []
        for server in servers:
            for _ in range(samples):
                off = _sntp_query(server)
                if off is not None:
                    offsets.append(off)
            if len(offsets) >= samples:
                break
        if offsets:
            self.offset = statistics.median(offsets)
            self.synced = True
            log.info(
                "Синхронизация времени: смещение локальных часов %+.0f мс (%d замеров)",
                self.offset * 1000, len(offsets),
            )
        else:
            log.warning(
                "NTP недоступен (закрыт UDP/123?) — использую локальные часы как есть. "
                "Проверьте, что часы системы синхронизированы!"
            )

    def now(self, tz: ZoneInfo) -> datetime:
        return datetime.fromtimestamp(time.time() + self.offset, tz)

    def timestamp(self) -> float:
        return time.time() + self.offset


def next_target(clock: Clock, buy_time: str, tz_name: str) -> datetime:
    """Ближайший будущий момент buy_time (сегодня или завтра) в заданной зоне."""
    tz = ZoneInfo(tz_name)
    now = clock.now(tz)
    hh, mm, ss = (int(x) for x in buy_time.split(":"))
    target = now.replace(hour=hh, minute=mm, second=ss, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


async def sleep_until(clock: Clock, target: datetime, early_ms: int = 0) -> None:
    """Спит до (target - early_ms). Последние ~50 мс — активное ожидание."""
    goal = target.timestamp() - early_ms / 1000.0
    while True:
        remaining = goal - clock.timestamp()
        if remaining <= 0:
            return
        if remaining > 0.2:
            await asyncio.sleep(min(remaining - 0.05, 30))
        else:
            # точная фаза: короткие сны, чтобы не проскочить момент
            await asyncio.sleep(0.002)
