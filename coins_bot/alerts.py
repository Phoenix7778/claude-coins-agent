"""Оповещения: звук в терминале и (опционально) Telegram."""
from __future__ import annotations

import asyncio
import json
import logging
import platform
import subprocess
import sys
import urllib.parse
import urllib.request

from .config import TelegramConfig

log = logging.getLogger(__name__)


def _beep_once() -> None:
    system = platform.system()
    try:
        if system == "Windows":
            import winsound
            winsound.Beep(1200, 400)
            return
        if system == "Darwin":
            subprocess.Popen(
                ["afplay", "/System/Library/Sounds/Glass.aiff"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return
    except Exception:  # noqa: BLE001
        pass
    # универсальный вариант — терминальный «звонок»
    sys.stdout.write("\a")
    sys.stdout.flush()


async def beep(times: int = 3, interval: float = 0.4) -> None:
    for _ in range(times):
        await asyncio.to_thread(_beep_once)
        await asyncio.sleep(interval)


def _telegram_send_sync(tg: TelegramConfig, text: str) -> None:
    url = f"https://api.telegram.org/bot{tg.bot_token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": tg.chat_id, "text": text}).encode()
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=10) as resp:
        payload = json.loads(resp.read().decode())
        if not payload.get("ok"):
            raise RuntimeError(str(payload))


async def notify(tg: TelegramConfig, text: str) -> None:
    """Пишет в лог и, если настроен Telegram, шлёт сообщение туда."""
    log.info("ОПОВЕЩЕНИЕ: %s", text)
    if not tg.enabled:
        return
    try:
        await asyncio.to_thread(_telegram_send_sync, tg, text)
    except Exception as e:  # noqa: BLE001
        log.warning("Не удалось отправить Telegram-сообщение: %s", e)
