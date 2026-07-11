"""Планировщик: следит за запланированными покупками и в нужный момент их покупает.

Для каждой покупки за `arm_lead_seconds` до старта поднимается отдельная
asyncio-задача: прогревает страницу, ждёт точного времени, кликает «Купити»
и шлёт уведомления в Telegram через переданный notifier.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from . import alerts, buyer
from .browser import BrowserManager
from .config import Config
from .store import Purchase, Store
from .timesync import Clock, sleep_until

log = logging.getLogger(__name__)

# notifier(chat_id, text) -> awaitable
Notifier = Callable[[int, str], Awaitable[None]]


class Scheduler:
    def __init__(self, cfg: Config, store: Store, browser: BrowserManager,
                 notifier: Notifier) -> None:
        self.cfg = cfg
        self.store = store
        self.browser = browser
        self.notify = notifier
        self.clock = Clock()
        self._tasks: dict[str, asyncio.Task] = {}
        self._runner: asyncio.Task | None = None
        self._stopped = asyncio.Event()

    # ---------- жизненный цикл ----------

    async def start(self) -> None:
        await asyncio.to_thread(self.clock.sync, self.cfg.ntp_servers)
        self._runner = asyncio.create_task(self._loop(), name="scheduler-loop")
        log.info("Планировщик запущен.")

    async def stop(self) -> None:
        self._stopped.set()
        if self._runner:
            self._runner.cancel()
        for t in list(self._tasks.values()):
            t.cancel()
        log.info("Планировщик остановлен.")

    def cancel_purchase(self, pid: str) -> None:
        """Отменяет активную задачу покупки (статус в сторе меняет вызывающий)."""
        t = self._tasks.get(pid)
        if t and not t.done():
            t.cancel()

    # ---------- основной цикл ----------

    async def _loop(self) -> None:
        while not self._stopped.is_set():
            try:
                await self._tick()
            except Exception as e:  # noqa: BLE001
                log.error("Ошибка в цикле планировщика: %s", e)
            await asyncio.sleep(5)

    async def _tick(self) -> None:
        now = self.clock.timestamp()
        for p in self.store.active():
            if p.id in self._tasks:
                continue
            buy_ts = p.buy_dt.timestamp()
            arm_at = buy_ts - self.cfg.arm_lead_seconds

            # Пропущенная покупка (процесс был выключен) — помечаем «истекло».
            if now > buy_ts + self.cfg.give_up_after_seconds:
                await self.store.set_status(p.id, "expired", "Время старта прошло, пока бот был офлайн")
                await self.notify(
                    p.chat_id,
                    f"⌛️ Покупка «{p.title}» пропущена — время старта "
                    f"({p.buy_dt.strftime('%d.%m %H:%M')}) уже прошло.",
                )
                continue

            if now >= arm_at:
                task = asyncio.create_task(self._execute(p.id), name=f"buy-{p.id}")
                self._tasks[p.id] = task

    # ---------- исполнение одной покупки ----------

    async def _execute(self, pid: str) -> None:
        p = self.store.get(pid)
        if not p:
            return
        try:
            await self.store.set_status(pid, "arming")
            await self.notify(
                p.chat_id,
                f"⏳ Готовлю покупку «{p.title}» к {p.buy_dt.strftime('%d.%m %H:%M:%S')} "
                f"(Киев). Открываю страницу и проверяю вход…",
            )

            if not await self.browser.is_ready():
                await self.store.set_status(pid, "failed", "Не удалось запустить Chrome")
                await self.notify(p.chat_id, f"❌ Не удалось запустить Chrome для «{p.title}».")
                return

            page = await self.browser.new_page()

            # Проверка логина (не критично — всё равно попробуем).
            try:
                if not await buyer.check_logged_in(page):
                    await self.notify(
                        p.chat_id,
                        "⚠️ Похоже, ты не залогинена на сайте НБУ. Открой Chrome бота и войди "
                        "в аккаунт — иначе покупка не оформится. Я всё равно попробую.",
                    )
            except Exception as e:  # noqa: BLE001
                log.warning("Проверка логина не удалась: %s", e)

            # Прогрев страницы товара.
            try:
                await page.goto(p.url, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:  # noqa: BLE001
                log.warning("Прогрев %s не удался: %s", p.url, e)

            # Точное ожидание старта.
            await sleep_until(self.clock, p.buy_dt, early_ms=self.cfg.prefire_ms)
            await self.store.set_status(pid, "running")
            log.info("[%s] СТАРТ покупки «%s»", pid, p.title)

            async def _captcha_notice() -> None:
                await self.notify(
                    p.chat_id,
                    f"🧩 Капча на «{p.title}»! Открой Chrome бота и кликни галочку — "
                    "у тебя ~1–2 минуты. Я жду.",
                )

            deadline = time.monotonic() + self.cfg.give_up_after_seconds
            ok = await buyer.snipe_product(page, p.url, self.cfg, deadline,
                                           on_captcha=_captcha_notice,
                                           quantity=p.quantity)

            if ok:
                await self.store.set_status(pid, "success")
                await buyer.open_cart(page)
                asyncio.create_task(alerts.beep(times=8, interval=0.2))
                await self.notify(
                    p.chat_id,
                    f"✅ «{p.title}» В КОРЗИНЕ! Открыла корзину в Chrome. "
                    f"Скорее оформи заказ и оплати картой.\n{p.url}",
                )
            else:
                await self.store.set_status(pid, "failed", "Не удалось положить в корзину за отведённое время")
                await self.notify(
                    p.chat_id,
                    f"❌ Не удалось купить «{p.title}» — не появилась кнопка/корзина "
                    "за отведённое время (возможно, всё раскупили).",
                )

        except asyncio.CancelledError:
            await self.store.set_status(pid, "cancelled")
            log.info("[%s] Покупка отменена.", pid)
        except Exception as e:  # noqa: BLE001
            await self.store.set_status(pid, "failed", str(e))
            await self.notify(p.chat_id, f"❌ Ошибка при покупке «{p.title}»: {e}")
        finally:
            self._tasks.pop(pid, None)
