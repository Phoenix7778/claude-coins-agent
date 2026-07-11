"""Телеграм-бот — пульт управления покупками.

Сценарий:
  • кидаешь ссылку на монету  → бот спрашивает дату (время 10:00 по умолчанию) → подтверждаешь
  • /list   — показать запланированные покупки
  • отмена  — кнопкой ❌ в /list
  • при успехе/капче/ошибке бот сам пишет уведомление

Запуск: python -m coins_bot serve
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from .browser import BrowserManager
from .config import Config
from .scheduler import Scheduler
from .store import Purchase, Store

log = logging.getLogger(__name__)

# Состояния диалога добавления покупки.
ASK_DATE, ASK_DATE_CUSTOM, ASK_TIME, ASK_TIME_CUSTOM = range(4)

URL_RE = re.compile(r"https?://coins\.bank\.gov\.ua/\S+", re.I)

STATUS_EMOJI = {
    "scheduled": "🕒", "arming": "⏳", "running": "🏃",
    "success": "✅", "failed": "❌", "cancelled": "🚫", "expired": "⌛️",
}


# --------------------------------------------------------------------------
# доступ и утилиты
# --------------------------------------------------------------------------

def _authorized(update: Update, cfg: Config) -> bool:
    allowed = cfg.telegram.allowed_user_ids
    if not allowed:
        return True  # доступ ещё не заперт — работаем, но /start подскажет закрыть
    user = update.effective_user
    return bool(user and user.id in allowed)


async def _reply(target, text: str, **kw):
    """Отвечает и на обычное сообщение (Message), и на нажатие кнопки (CallbackQuery)."""
    if hasattr(target, "edit_message_text"):        # CallbackQuery
        return await target.edit_message_text(text, **kw)
    return await target.reply_text(text, **kw)      # Message


def _target_chat_id(target) -> int:
    if hasattr(target, "message") and target.message:   # CallbackQuery
        return target.message.chat.id
    return target.chat.id                                # Message


def _fmt_purchase(p: Purchase) -> str:
    em = STATUS_EMOJI.get(p.status, "•")
    dt = p.buy_dt.strftime("%d.%m.%Y %H:%M")
    line = f"{em} <b>{html.escape(p.title)}</b>\n   {dt} · {html.escape(p.status)}"
    if p.quantity > 1:
        line += f" · {p.quantity} шт"
    return line


# --------------------------------------------------------------------------
# команды
# --------------------------------------------------------------------------

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.bot_data["cfg"]
    uid = update.effective_user.id if update.effective_user else "?"
    lock_hint = ""
    if not cfg.telegram.allowed_user_ids:
        lock_hint = (
            f"\n\n⚠️ Доступ к боту пока открыт всем. Чтобы закрыть его на себя, "
            f"добавь свой id в <code>config.yaml → telegram.allowed_user_ids: [{uid}]</code> "
            f"и перезапусти бота."
        )
    await update.message.reply_text(
        "Привет! Я помогаю купить монету на coins.bank.gov.ua в момент старта продаж.\n\n"
        "• Пришли мне <b>ссылку на монету</b> — я спрошу дату и запланирую покупку.\n"
        "• /list — запланированные покупки (там же кнопка отмены).\n"
        "• /help — подробнее.\n\n"
        "В момент старта я сам положу монету в корзину и напишу тебе. "
        "Оплату делаешь ты." + lock_hint,
        parse_mode=ParseMode.HTML,
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Как пользоваться:\n"
        "1) Пришли ссылку на страницу монеты (https://coins.bank.gov.ua/…/p-1234.html).\n"
        "2) Выбери дату продажи (время по умолчанию 10:00 по Киеву — можно изменить).\n"
        "3) Подтверди — покупка встанет в расписание.\n\n"
        "Команды:\n"
        "/list — показать запланированные покупки и отменить любую\n"
        "/cancel — то же, что /list\n"
        "/stop — остановить бота\n\n"
        "Важно: Chrome бота должен быть запущен и залогинен на сайте "
        "(на компьютере: python -m coins_bot login). В момент старта будь на связи — "
        "если выскочит капча, я попрошу тебя кликнуть галочку в Chrome.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_stop(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.bot_data["cfg"]
    if not _authorized(update, cfg):
        return
    await update.message.reply_text("🛑 Бот остановлен.")
    asyncio.create_task(ctx.application.stop())


async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.bot_data["cfg"]
    store: Store = ctx.bot_data["store"]
    if not _authorized(update, cfg):
        return
    chat_id = update.effective_chat.id
    items = store.for_chat(chat_id, only_active=True)
    if not items:
        await update.message.reply_text("Запланированных покупок нет. Пришли ссылку на монету, чтобы добавить.")
        return
    lines = [_fmt_purchase(p) for p in items]
    buttons = [
        [InlineKeyboardButton(f"❌ Отменить: {p.title[:30]}", callback_data=f"cancel:{p.id}")]
        for p in items
    ]
    await update.message.reply_text(
        "📋 Запланированные покупки:\n\n" + "\n\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def on_cancel_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.bot_data["cfg"]
    store: Store = ctx.bot_data["store"]
    scheduler: Scheduler = ctx.bot_data["scheduler"]
    query = update.callback_query
    await query.answer()
    if not _authorized(update, cfg):
        return
    pid = query.data.split(":", 1)[1]
    p = store.get(pid)
    if not p or not p.active:
        await query.edit_message_text("Эта покупка уже неактивна.")
        return
    scheduler.cancel_purchase(pid)      # снять активную задачу, если уже «прогревается»
    await store.cancel(pid)
    await query.edit_message_text(f"🚫 Отменено: «{html.escape(p.title)}».")


# --------------------------------------------------------------------------
# диалог добавления покупки
# --------------------------------------------------------------------------

async def on_url(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    cfg: Config = ctx.bot_data["cfg"]
    if not _authorized(update, cfg):
        return ConversationHandler.END
    m = URL_RE.search(update.message.text or "")
    if not m:
        return ConversationHandler.END
    url = m.group(0)
    ctx.user_data["draft"] = {"url": url}

    tz = ZoneInfo(cfg.timezone)
    today = datetime.now(tz)
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"Сегодня ({today.strftime('%d.%m')})", callback_data="date:0"),
         InlineKeyboardButton(f"Завтра ({(today + timedelta(days=1)).strftime('%d.%m')})", callback_data="date:1")],
        [InlineKeyboardButton("Ввести дату вручную", callback_data="date:custom")],
        [InlineKeyboardButton("Отмена", callback_data="date:abort")],
    ])
    await update.message.reply_text(
        f"Монета: <b>{html.escape(Purchase(url=url, buy_at=today.isoformat(), chat_id=0).title)}</b>\n"
        f"В какой день старт продаж?",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return ASK_DATE


async def on_date_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    cfg: Config = ctx.bot_data["cfg"]
    query = update.callback_query
    await query.answer()
    choice = query.data.split(":", 1)[1]
    tz = ZoneInfo(cfg.timezone)
    today = datetime.now(tz)

    if choice == "abort":
        ctx.user_data.pop("draft", None)
        await query.edit_message_text("Отменено.")
        return ConversationHandler.END
    if choice == "custom":
        await query.edit_message_text("Введи дату продажи в формате ДД.ММ.ГГГГ (или ДД.ММ):")
        return ASK_DATE_CUSTOM

    day = today + timedelta(days=int(choice))
    ctx.user_data["draft"]["date"] = day.date().isoformat()
    return await _ask_time(query, ctx)


async def on_date_custom(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    cfg: Config = ctx.bot_data["cfg"]
    tz = ZoneInfo(cfg.timezone)
    text = (update.message.text or "").strip()
    parsed = _parse_date(text, tz)
    if not parsed:
        await update.message.reply_text("Не понял дату. Пример: 15.07.2026 или 15.07")
        return ASK_DATE_CUSTOM
    ctx.user_data["draft"]["date"] = parsed.isoformat()
    return await _ask_time(update.message, ctx)


async def _ask_time(target, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    cfg: Config = ctx.bot_data["cfg"]
    default_t = cfg.buy_time[:5]
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{default_t} (по умолчанию)", callback_data="time:default")],
        [InlineKeyboardButton("Другое время", callback_data="time:custom")],
    ])
    await _reply(target, f"Во сколько старт? По умолчанию {default_t} по Киеву.", reply_markup=kb)
    return ASK_TIME


async def on_time_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    cfg: Config = ctx.bot_data["cfg"]
    query = update.callback_query
    await query.answer()
    choice = query.data.split(":", 1)[1]
    if choice == "custom":
        await query.edit_message_text("Введи время в формате ЧЧ:ММ (например, 10:00):")
        return ASK_TIME_CUSTOM
    ctx.user_data["draft"]["time"] = cfg.buy_time
    return await _finalize(query, ctx)


async def on_time_custom(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip()
    t = _parse_time(text)
    if not t:
        await update.message.reply_text("Не понял время. Пример: 10:00")
        return ASK_TIME_CUSTOM
    ctx.user_data["draft"]["time"] = t
    return await _finalize(update.message, ctx)


async def _finalize(target, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    cfg: Config = ctx.bot_data["cfg"]
    store: Store = ctx.bot_data["store"]
    draft = ctx.user_data.get("draft", {})
    tz = ZoneInfo(cfg.timezone)

    d = datetime.fromisoformat(draft["date"]).date()
    hh, mm = (int(x) for x in draft["time"].split(":")[:2])
    buy_dt = datetime(d.year, d.month, d.day, hh, mm, 0, tzinfo=tz)

    if buy_dt <= datetime.now(tz):
        await _reply(target, "⚠️ Это время уже прошло. Начни заново и выбери будущую дату/время.")
        ctx.user_data.pop("draft", None)
        return ConversationHandler.END

    p = Purchase(url=draft["url"], buy_at=buy_dt.isoformat(),
                 chat_id=_target_chat_id(target), quantity=cfg.quantity)
    await store.add(p)

    await _reply(
        target,
        f"✅ Запланировано!\n\n{_fmt_purchase(p)}\n\n"
        f"За {cfg.arm_lead_seconds // 60} мин до старта я открою страницу и проверю вход. "
        f"Список: /list",
        parse_mode=ParseMode.HTML,
    )
    ctx.user_data.pop("draft", None)
    return ConversationHandler.END


async def on_conv_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    ctx.user_data.pop("draft", None)
    if update.message:
        await update.message.reply_text("Отменено.")
    return ConversationHandler.END


# --------------------------------------------------------------------------
# парсеры даты/времени
# --------------------------------------------------------------------------

def _parse_date(text: str, tz: ZoneInfo):
    text = text.replace("/", ".").replace("-", ".").strip()
    parts = [p for p in text.split(".") if p]
    now = datetime.now(tz)
    try:
        if len(parts) == 2:
            day, month = int(parts[0]), int(parts[1])
            year = now.year
            cand = datetime(year, month, day, tzinfo=tz).date()
            if cand < now.date():
                cand = datetime(year + 1, month, day, tzinfo=tz).date()
            return cand
        if len(parts) == 3:
            day, month, year = int(parts[0]), int(parts[1]), int(parts[2])
            if year < 100:
                year += 2000
            return datetime(year, month, day, tzinfo=tz).date()
    except ValueError:
        return None
    return None


def _parse_time(text: str):
    text = text.replace(".", ":").replace("-", ":").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", text)
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return f"{hh:02d}:{mm:02d}:00"
    return None


# --------------------------------------------------------------------------
# сборка и запуск приложения
# --------------------------------------------------------------------------

async def _post_init(app: Application) -> None:
    cfg: Config = app.bot_data["cfg"]
    pw = await async_playwright().start()
    app.bot_data["playwright"] = pw
    browser = BrowserManager(pw, cfg.chrome)
    app.bot_data["browser"] = browser

    async def notifier(chat_id: int, text: str) -> None:
        try:
            await app.bot.send_message(chat_id=chat_id, text=text, disable_web_page_preview=True)
        except Exception as e:  # noqa: BLE001
            log.warning("Не удалось отправить сообщение в %s: %s", chat_id, e)

    scheduler = Scheduler(cfg, app.bot_data["store"], browser, notifier)
    app.bot_data["scheduler"] = scheduler
    await scheduler.start()


async def _post_shutdown(app: Application) -> None:
    scheduler: Scheduler | None = app.bot_data.get("scheduler")
    if scheduler:
        await scheduler.stop()
    pw = app.bot_data.get("playwright")
    if pw:
        try:
            await pw.stop()
        except Exception:  # noqa: BLE001
            pass


def build_application(cfg: Config) -> Application:
    if not cfg.telegram.bot_token:
        raise ValueError(
            "Не задан telegram.bot_token в config.yaml. Создай бота у @BotFather "
            "и впиши токен."
        )
    store = Store(cfg.store_file)

    app = (
        Application.builder()
        .token(cfg.telegram.bot_token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    app.bot_data["cfg"] = cfg
    app.bot_data["store"] = store

    conv = ConversationHandler(
        entry_points=[MessageHandler(filters.TEXT & filters.Regex(URL_RE), on_url)],
        states={
            ASK_DATE: [CallbackQueryHandler(on_date_button, pattern=r"^date:")],
            ASK_DATE_CUSTOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, on_date_custom)],
            ASK_TIME: [CallbackQueryHandler(on_time_button, pattern=r"^time:")],
            ASK_TIME_CUSTOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, on_time_custom)],
        },
        fallbacks=[CommandHandler("cancel", on_conv_cancel)],
        per_message=False,
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("list", cmd_list))
    # conv раньше глобального /cancel: пока идёт диалог, /cancel гасит его,
    # а вне диалога проваливается дальше к списку покупок.
    app.add_handler(conv)
    app.add_handler(CommandHandler("cancel", cmd_list))
    app.add_handler(CallbackQueryHandler(on_cancel_button, pattern=r"^cancel:"))
    return app


def run(cfg: Config) -> None:
    app = build_application(cfg)
    log.info("Телеграм-бот запущен. Ожидаю сообщения…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
