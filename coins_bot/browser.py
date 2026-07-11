"""Запуск настоящего Chrome с отдельным профилем и подключение по CDP.

Сайт НБУ прикрыт Cloudflare, поэтому headless-браузеры и «свежие» профили
часто получают проверку/блок. Работаем через обычный Chrome с постоянным
профилем, в котором пользователь один раз залогинился руками.
"""
from __future__ import annotations

import asyncio
import logging
import os
import platform
import shutil
import subprocess
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Playwright

from .config import ChromeConfig

log = logging.getLogger(__name__)

_SYSTEM = platform.system()


def find_chrome(configured: str = "") -> str:
    if configured:
        return configured
    if _SYSTEM == "Windows":
        for base in (os.environ.get("PROGRAMFILES", ""),
                     os.environ.get("PROGRAMFILES(X86)", ""),
                     os.environ.get("LOCALAPPDATA", "")):
            if not base:
                continue
            p = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
            if p.is_file():
                return str(p)
        return "chrome"
    if _SYSTEM == "Darwin":
        p = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        if Path(p).is_file():
            return p
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError(
        "Chrome не найден. Установите Google Chrome или укажите путь в config.yaml → chrome.binary"
    )


def launch_chrome(cfg: ChromeConfig, start_url: str) -> subprocess.Popen:
    exe = find_chrome(cfg.binary)
    cfg.profile_path.mkdir(parents=True, exist_ok=True)
    args = [
        exe,
        f"--user-data-dir={cfg.profile_path}",
        f"--remote-debugging-port={cfg.cdp_port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--disable-session-crashed-bubble",
        "--window-size=1280,900",
        start_url,
    ]
    log.info("Запускаю Chrome: %s (профиль: %s, CDP-порт: %d)", exe, cfg.profile_path, cfg.cdp_port)
    if _SYSTEM == "Windows":
        return subprocess.Popen(args, creationflags=subprocess.DETACHED_PROCESS)
    return subprocess.Popen(
        args, start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


async def connect_cdp(p: Playwright, cfg: ChromeConfig,
                      wait_seconds: float = 20.0) -> tuple[Browser, BrowserContext]:
    """Подключается к уже запущенному Chrome по CDP (с ожиданием, пока он поднимется)."""
    endpoint = f"http://127.0.0.1:{cfg.cdp_port}"
    deadline = asyncio.get_event_loop().time() + wait_seconds
    last_err: Exception | None = None
    while asyncio.get_event_loop().time() < deadline:
        try:
            browser = await p.chromium.connect_over_cdp(endpoint)
            context = browser.contexts[0] if browser.contexts else await browser.new_context()
            log.info("Подключился к Chrome по CDP: %s", endpoint)
            return browser, context
        except Exception as e:  # noqa: BLE001 - retry until deadline
            last_err = e
            await asyncio.sleep(0.5)
    raise ConnectionError(
        f"Не удалось подключиться к Chrome по {endpoint}: {last_err}\n"
        f"Убедитесь, что Chrome запущен этим ботом (он сам его запускает), "
        f"а порт {cfg.cdp_port} не занят."
    )


async def ensure_chrome(p: Playwright, cfg: ChromeConfig,
                        start_url: str) -> tuple[Browser, BrowserContext, subprocess.Popen | None]:
    """Подключается к работающему Chrome бота либо запускает новый."""
    proc: subprocess.Popen | None = None
    try:
        browser, context = await connect_cdp(p, cfg, wait_seconds=2.0)
    except ConnectionError:
        proc = launch_chrome(cfg, start_url)
        browser, context = await connect_cdp(p, cfg)
    return browser, context, proc


class BrowserManager:
    """Держит один общий Chrome (с профилем-логином) на весь процесс бота.

    Ленивая инициализация: браузер поднимается при первой покупке и дальше
    переиспользуется для всех вкладок.
    """

    def __init__(self, playwright: Playwright, cfg: ChromeConfig) -> None:
        self._pw = playwright
        self._cfg = cfg
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._lock = asyncio.Lock()

    async def context(self) -> BrowserContext:
        async with self._lock:
            if self._context is not None and self._browser is not None and self._browser.is_connected():
                return self._context
            browser, context, _ = await ensure_chrome(self._pw, self._cfg, "about:blank")
            self._browser, self._context = browser, context
            return context

    async def new_page(self):
        ctx = await self.context()
        # переиспользуем пустую вкладку, если она есть
        for pg in ctx.pages:
            if pg.url in ("about:blank", "chrome://newtab/", "chrome://new-tab-page/"):
                return pg
        return await ctx.new_page()

    async def is_ready(self) -> bool:
        try:
            await self.context()
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("Chrome недоступен: %s", e)
            return False
