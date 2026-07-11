"""CLI бота: python -m coins_bot <команда>.

Команды:
  login  — открыть Chrome с профилем бота, чтобы один раз залогиниться на сайте
  check  — проверить, что логин жив и страницы товара открываются
  run    — боевой режим: дождаться времени старта и купить
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from zoneinfo import ZoneInfo

from playwright.async_api import BrowserContext, Page, async_playwright

from . import alerts, buyer
from .browser import ensure_chrome
from .config import Config, load_config
from .timesync import Clock, next_target, sleep_until

log = logging.getLogger("coins_bot")


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler("coins_bot.log", encoding="utf-8"),
        ],
    )


async def _get_free_page(context: BrowserContext) -> Page:
    for pg in context.pages:
        if pg.url in ("about:blank", "chrome://newtab/", "chrome://new-tab-page/"):
            return pg
    return await context.new_page()


async def cmd_login(cfg: Config) -> int:
    async with async_playwright() as p:
        browser, context, _ = await ensure_chrome(p, cfg.chrome, buyer.LOGIN_URL)
        page = context.pages[0] if context.pages else await context.new_page()
        print()
        print("=" * 70)
        print("Открыт Chrome с профилем бота.")
        print("1) Залогиньтесь на coins.bank.gov.ua (страница входа уже открыта).")
        print("2) Убедитесь, что в личном кабинете заполнены адрес и данные доставки —")
        print("   в день покупки это сэкономит решающие секунды.")
        print("3) Окно можно закрыть. Сессия сохранится в профиле бота.")
        print("=" * 70)
        # держим соединение, пока пользователь не закроет Chrome
        try:
            while context.pages:
                await asyncio.sleep(1)
        except Exception:  # noqa: BLE001 - Chrome закрыт пользователем
            pass
        await browser.close()
    return 0


async def cmd_check(cfg: Config) -> int:
    if not cfg.product_urls:
        log.error("В config.yaml не указано ни одной ссылки product_urls.")
        return 1
    async with async_playwright() as p:
        browser, context, _ = await ensure_chrome(p, cfg.chrome, "about:blank")
        page = await _get_free_page(context)

        ok = await buyer.check_logged_in(page)
        if ok:
            log.info("Логин: OK — сессия на сайте живая.")
        else:
            log.error("Логин: НЕТ. Запустите `python -m coins_bot login` и войдите в аккаунт.")

        for url in cfg.product_urls:
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                if await buyer.looks_like_cf_challenge(page):
                    log.warning("%s → Cloudflare-проверка (пройдите её в окне Chrome)", url)
                elif await buyer.is_visible(page, buyer.BUY_BUTTON):
                    log.info("%s → кнопка «Купити» СЕЙЧАС ЕСТЬ (товар в продаже)", url)
                elif await buyer.is_visible(page, buyer.IN_CART_LINK):
                    log.info("%s → товар уже в вашей корзине", url)
                else:
                    title = await page.title()
                    log.info("%s → страница открылась (%s), кнопки «Купити» пока нет — "
                             "нормально до старта продаж", url, title[:60])
            except Exception as e:  # noqa: BLE001
                log.error("%s → ошибка открытия: %s", url, e)

        await browser.close()
    return 0 if ok else 1


async def cmd_run(cfg: Config, now: bool) -> int:
    if not cfg.product_urls:
        log.error("В config.yaml не указано ни одной ссылки product_urls.")
        return 1

    clock = Clock()
    await asyncio.to_thread(clock.sync, cfg.ntp_servers)

    tz = ZoneInfo(cfg.timezone)
    if now:
        target = clock.now(tz)
        log.info("Режим --now: стартую немедленно.")
    else:
        target = next_target(clock, cfg.buy_time, cfg.timezone)
        log.info("Целевое время покупки: %s", target.strftime("%Y-%m-%d %H:%M:%S %Z"))

    # ---- фаза прогрева: за arm_lead_seconds до старта ----
    arm_at = target.timestamp() - cfg.arm_lead_seconds
    wait_s = arm_at - clock.timestamp()
    if wait_s > 0:
        log.info("До прогрева %.0f с (открою страницы за %d с до старта). Жду...",
                 wait_s, cfg.arm_lead_seconds)
        while (remaining := arm_at - clock.timestamp()) > 0:
            await asyncio.sleep(min(remaining, 60))

    async with async_playwright() as p:
        browser, context, _ = await ensure_chrome(p, cfg.chrome, "about:blank")

        # проверка логина
        check_page = await _get_free_page(context)
        if not await buyer.check_logged_in(check_page):
            log.error("Вы НЕ залогинены! Срочно войдите в аккаунт в открытом окне Chrome!")
            await alerts.beep(times=6)
            await alerts.notify(cfg.telegram, "⚠️ Бот НБУ: нет логина! Войдите в аккаунт.")
            # ждём, пока человек залогинится (но не дольше, чем до старта)
            while clock.timestamp() < target.timestamp() - 5:
                await asyncio.sleep(3)
                if await buyer.check_logged_in(check_page):
                    log.info("Логин появился, продолжаю.")
                    break
            else:
                log.warning("Логина так и нет — пробую купить как есть.")

        # открываем вкладку на каждый товар
        pages: list[tuple[Page, str]] = []
        first = True
        for url in cfg.product_urls:
            page = check_page if first else await context.new_page()
            first = False
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                log.info("Прогрел страницу: %s", url)
            except Exception as e:  # noqa: BLE001
                log.warning("Не удалось прогреть %s: %s", url, e)
            pages.append((page, url))

        # ---- точное ожидание старта ----
        if not now:
            log.info("Страницы готовы. Жду 10:00:00 (первое обновление за %d мс до старта)...",
                     cfg.prefire_ms)
            await sleep_until(clock, target, early_ms=cfg.prefire_ms)
        log.info(">>> СТАРТ! Локальное скорректированное время: %s",
                 clock.now(tz).strftime("%H:%M:%S.%f")[:-3])

        # ---- параллельная охота по всем товарам ----
        deadline = time.monotonic() + cfg.give_up_after_seconds
        results = await asyncio.gather(*[
            buyer.snipe_product(page, url, cfg, deadline) for page, url in pages
        ])

        bought = [url for (_, url), ok in zip(pages, results) if ok]
        failed = [url for (_, url), ok in zip(pages, results) if not ok]

        if bought:
            # открыть корзину в первой успешной вкладке
            for (page, url), ok in zip(pages, results):
                if ok:
                    await buyer.open_cart(page)
                    break
            await alerts.beep(times=10, interval=0.2)
            msg = ("✅ Товар в корзине! СРОЧНО оформите заказ и оплатите: "
                   "корзина уже открыта в Chrome.\n" + "\n".join(bought))
            print("\n" + "=" * 70)
            print(msg)
            print("=" * 70 + "\n")
            await alerts.notify(cfg.telegram, msg)
        if failed:
            msg = "❌ Не удалось положить в корзину:\n" + "\n".join(failed)
            log.error(msg)
            await alerts.notify(cfg.telegram, msg)

        # Chrome НЕ закрываем: человек оформляет заказ.
        log.info("Бот закончил. Окно Chrome остаётся открытым для оформления заказа.")
    return 0 if bought and not failed else (0 if bought else 1)


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(
        prog="coins_bot",
        description="Бот для покупки монет на coins.bank.gov.ua в момент старта продаж",
    )
    parser.add_argument("-c", "--config", default="config.yaml", help="путь к config.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="открыть Chrome для входа в аккаунт (один раз)")
    sub.add_parser("check", help="проверить логин и доступность страниц товара")
    sub.add_parser("serve", help="запустить телеграм-бота (управление покупками)")
    run_p = sub.add_parser("run", help="разовая покупка из config.yaml (без телеграма)")
    run_p.add_argument("--now", action="store_true",
                       help="не ждать buy_time, начать попытки покупки немедленно")
    args = parser.parse_args()

    cfg = load_config(args.config)

    if args.command == "login":
        code = asyncio.run(cmd_login(cfg))
    elif args.command == "check":
        code = asyncio.run(cmd_check(cfg))
    elif args.command == "serve":
        from .telegram_bot import run as run_bot
        run_bot(cfg)  # блокирующий: сам управляет event loop
        code = 0
    else:
        code = asyncio.run(cmd_run(cfg, now=args.now))
    sys.exit(code)


if __name__ == "__main__":
    main()
