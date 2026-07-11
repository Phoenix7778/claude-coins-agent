"""Основная логика покупки на странице товара coins.bank.gov.ua.

Селекторы сайта (движок магазина НБУ):
  - кнопка «Купити» на странице товара:  #r_buy_intovar button.buy
  - после добавления в корзину кнопка заменяется ссылкой «В кошику»:
    #r_buy_intovar a.popup_cart
  - форма логина (login.php): input[name=email_address], input[name=password]
  - после клика «Купити» сайт может показать Cloudflare Turnstile (капчу) —
    её должен кликнуть ЧЕЛОВЕК, бот в этот момент громко сигналит и ждёт.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Awaitable, Callable, Optional

from playwright.async_api import Page

from . import alerts
from .config import Config

# Асинхронный колбэк, который вызывается, когда обнаружена капча
# (чтобы, например, прислать уведомление в Telegram). Не чаще раза в 20 с.
CaptchaCallback = Optional[Callable[[], Awaitable[None]]]
_CAPTCHA_NOTIFY_GAP = 20.0

log = logging.getLogger(__name__)

BASE_URL = "https://coins.bank.gov.ua"
LOGIN_URL = f"{BASE_URL}/login.php"

BUY_BUTTON = "#r_buy_intovar button.buy"
IN_CART_LINK = "#r_buy_intovar a.popup_cart"
LOGIN_EMAIL_INPUT = "input[name='email_address']"
TURNSTILE_IFRAME = "iframe[src*='challenges.cloudflare.com']"

# возможные поля количества на странице товара (best-effort)
QTY_SELECTORS = (
    "#r_buy_intovar input[type='number']",
    "#r_buy_intovar input[name='kolvo']",
    "input[name='quantity']",
)


async def is_visible(page: Page, selector: str) -> bool:
    try:
        el = await page.query_selector(selector)
        return el is not None and await el.is_visible()
    except Exception:  # noqa: BLE001 - страница могла перегрузиться под нами
        return False


async def looks_like_cf_challenge(page: Page) -> bool:
    """Полностраничная проверка Cloudflare («Just a moment...» / «Хвилинку»)."""
    try:
        title = (await page.title()) or ""
    except Exception:  # noqa: BLE001
        return False
    title = title.lower()
    return "just a moment" in title or "хвилинку" in title or "attention required" in title


async def check_logged_in(page: Page) -> bool:
    """Открывает login.php: если там форма входа — значит, мы НЕ залогинены."""
    await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    if await looks_like_cf_challenge(page):
        log.warning("Cloudflare-проверка на login.php — пройдите её в открытом окне Chrome.")
        for _ in range(120):
            await asyncio.sleep(1)
            if not await looks_like_cf_challenge(page):
                break
    return not await is_visible(page, LOGIN_EMAIL_INPUT)


async def _try_set_quantity(page: Page, quantity: int) -> None:
    if quantity <= 1:
        return
    for sel in QTY_SELECTORS:
        try:
            el = await page.query_selector(sel)
            if el and await el.is_visible():
                await el.fill(str(quantity))
                log.info("Количество выставлено: %d (%s)", quantity, sel)
                return
        except Exception:  # noqa: BLE001
            continue
    log.warning("Поле количества не найдено — берём 1 шт.")


async def _wait_turnstile_or_cart(page: Page, timeout_s: float) -> str:
    """После клика ждём, что появится раньше: «В кошику» или капча. """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if await is_visible(page, IN_CART_LINK):
            return "cart"
        if await is_visible(page, TURNSTILE_IFRAME):
            return "turnstile"
        await asyncio.sleep(0.05)
    return "timeout"


async def snipe_product(page: Page, url: str, cfg: Config, deadline_ts: float,
                        on_captcha: CaptchaCallback = None,
                        quantity: int | None = None) -> bool:
    """Пытается положить товар в корзину, пока не выйдет время (monotonic deadline).

    on_captcha — необязательный async-колбэк, вызывается при обнаружении капчи
    (например, чтобы прислать уведомление в Telegram). Возвращает True при успехе.
    """
    if quantity is None:
        quantity = cfg.quantity
    last_captcha_notice = 0.0

    async def _captcha_alert() -> None:
        nonlocal last_captcha_notice
        if on_captcha is not None and time.monotonic() - last_captcha_notice > _CAPTCHA_NOTIFY_GAP:
            last_captcha_notice = time.monotonic()
            try:
                await on_captcha()
            except Exception as e:  # noqa: BLE001
                log.warning("Колбэк капчи упал: %s", e)

    attempt = 0
    while time.monotonic() < deadline_ts:
        attempt += 1
        try:
            # 0. Возможно, уже в корзине (например, с прошлой попытки).
            if await is_visible(page, IN_CART_LINK):
                log.info("[%s] Товар уже в корзине!", url)
                return True

            # 1. Полностраничный Cloudflare? Зовём человека и ждём.
            if await looks_like_cf_challenge(page):
                log.warning("[%s] Cloudflare-проверка! Кликните её в окне Chrome.", url)
                asyncio.create_task(alerts.beep(times=5))
                await _captcha_alert()
                for _ in range(600):
                    await asyncio.sleep(0.5)
                    if not await looks_like_cf_challenge(page):
                        break
                continue

            # 2. Ищем кнопку «Купити».
            # Первая итерация: страница устарела с момента прогрева (2 мин назад) —
            # кнопки точно нет, не ждём 2 с, сразу перезагружаем без паузы.
            # prefire_ms как раз рассчитан так, чтобы reload-запрос долетел к серверу
            # ровно к 10:00. Ждать на старой странице — значит терять эти миллисекунды.
            btn = None
            btn_wait = 0.1 if attempt == 1 else 2.0
            btn_deadline = time.monotonic() + btn_wait
            while time.monotonic() < btn_deadline:
                if await is_visible(page, IN_CART_LINK):
                    return True
                el = await page.query_selector(BUY_BUTTON)
                if el and await el.is_visible():
                    btn = el
                    break
                await asyncio.sleep(0.05)

            if btn is None:
                # Первая попытка: немедленная перезагрузка, jitter не нужен —
                # страница и так уже «остыла», Cloudflare не заподозрит спам.
                if attempt == 1:
                    log.info("[%s] Первая попытка: немедленная перезагрузка (страница со старта прогрева).", url)
                    try:
                        await page.reload(wait_until="domcontentloaded", timeout=15000)
                    except Exception:  # noqa: BLE001
                        pass
                    continue

                pause = random.uniform(*cfg.reload_jitter)
                log.info("[%s] Попытка %d: кнопки «Купити» нет, обновляю через %.2f с",
                         url, attempt, pause)
                await asyncio.sleep(pause)
                try:
                    await page.reload(wait_until="domcontentloaded", timeout=15000)
                except Exception:  # noqa: BLE001
                    pass
                continue

            # 3. Кнопка есть — количество и КЛИК.
            await _try_set_quantity(page, quantity)
            t_click = time.time()
            await btn.click()
            log.info("[%s] КЛИК по «Купити» (%.3f)", url, t_click)

            # 4. Ждём «В кошику» или капчу.
            outcome = await _wait_turnstile_or_cart(page, timeout_s=6.0)

            if outcome == "turnstile":
                log.warning("[%s] КАПЧА (Turnstile)! Кликните галочку в окне Chrome!", url)
                asyncio.create_task(alerts.beep(times=8, interval=0.25))
                await _captcha_alert()
                # человек решает капчу; ждём подтверждения корзины до 2 минут
                solve_deadline = time.monotonic() + 120
                while time.monotonic() < solve_deadline:
                    if await is_visible(page, IN_CART_LINK):
                        outcome = "cart"
                        break
                    await asyncio.sleep(0.2)

            if outcome == "cart":
                log.info("[%s] УСПЕХ: товар в корзине (попытка %d)", url, attempt)
                return True

            # 5. Клик был, но подтверждения нет — перезагружаем и пробуем ещё.
            log.info("[%s] Подтверждение не появилось, пробую ещё раз...", url)
            await asyncio.sleep(random.uniform(*cfg.reload_jitter))
            try:
                await page.reload(wait_until="domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001
                pass

        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("[%s] Ошибка попытки %d: %s", url, attempt, e)
            await asyncio.sleep(random.uniform(*cfg.reload_jitter))
            try:
                await page.reload(wait_until="domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001
                pass

    log.error("[%s] Время вышло — купить не удалось.", url)
    return False


async def open_cart(page: Page) -> None:
    """Открывает корзину, чтобы человек сразу оформил заказ."""
    try:
        link = await page.query_selector(IN_CART_LINK)
        href = await link.get_attribute("href") if link else None
        await page.goto(
            href if href and href.startswith("http") else f"{BASE_URL}/basket.php",
            wait_until="domcontentloaded", timeout=30000,
        )
        await page.bring_to_front()
    except Exception as e:  # noqa: BLE001
        log.warning("Не удалось открыть корзину автоматически: %s", e)
