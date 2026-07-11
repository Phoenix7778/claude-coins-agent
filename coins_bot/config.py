from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class ChromeConfig:
    profile_dir: str = "./chrome-profile"
    cdp_port: int = 9333
    binary: str = ""

    @property
    def profile_path(self) -> Path:
        return Path(os.path.expanduser(self.profile_dir)).resolve()


@dataclass
class TelegramConfig:
    bot_token: str = ""
    chat_id: str = ""
    # Кто имеет право управлять ботом. Пусто = откроется первому написавшему
    # (бот подскажет твой id, чтобы ты его сюда вписала и закрыла доступ).
    allowed_user_ids: list[int] = field(default_factory=list)

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)


@dataclass
class Config:
    product_urls: list[str] = field(default_factory=list)
    buy_time: str = "10:00:00"
    timezone: str = "Europe/Kyiv"
    quantity: int = 1
    arm_lead_seconds: int = 120
    prefire_ms: int = 150
    give_up_after_seconds: int = 300
    reload_jitter: tuple[float, float] = (0.4, 1.0)
    store_file: str = "purchases.json"
    ntp_servers: list[str] = field(default_factory=lambda: [
        "time.cloudflare.com", "time.google.com", "pool.ntp.org",
    ])
    chrome: ChromeConfig = field(default_factory=ChromeConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)


def load_config(path: str) -> Config:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"Не найден файл конфигурации: {p}\n"
            f"Скопируйте config.example.yaml в config.yaml и заполните его."
        )
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}

    cfg = Config()
    cfg.product_urls = [u.strip() for u in raw.get("product_urls", []) if u and u.strip()]
    cfg.buy_time = str(raw.get("buy_time", cfg.buy_time))
    cfg.timezone = str(raw.get("timezone", cfg.timezone))
    cfg.quantity = int(raw.get("quantity", cfg.quantity))
    cfg.arm_lead_seconds = int(raw.get("arm_lead_seconds", cfg.arm_lead_seconds))
    cfg.prefire_ms = int(raw.get("prefire_ms", cfg.prefire_ms))
    cfg.give_up_after_seconds = int(raw.get("give_up_after_seconds", cfg.give_up_after_seconds))
    cfg.store_file = str(raw.get("store_file", cfg.store_file))

    jitter = raw.get("reload_jitter", list(cfg.reload_jitter))
    if isinstance(jitter, (list, tuple)) and len(jitter) == 2:
        cfg.reload_jitter = (float(jitter[0]), float(jitter[1]))

    servers = raw.get("ntp_servers")
    if isinstance(servers, list) and servers:
        cfg.ntp_servers = [str(s) for s in servers]

    chrome = raw.get("chrome") or {}
    cfg.chrome = ChromeConfig(
        profile_dir=str(chrome.get("profile_dir", cfg.chrome.profile_dir)),
        cdp_port=int(chrome.get("cdp_port", cfg.chrome.cdp_port)),
        binary=str(chrome.get("binary", "") or ""),
    )

    tg = raw.get("telegram") or {}
    allowed = tg.get("allowed_user_ids") or []
    cfg.telegram = TelegramConfig(
        bot_token=str(tg.get("bot_token", "") or ""),
        chat_id=str(tg.get("chat_id", "") or ""),
        allowed_user_ids=[int(x) for x in allowed],
    )
    return cfg
