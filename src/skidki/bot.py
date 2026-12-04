"""Слушатель Telegram: кнопки и команды настройки групп уведомлений.

Обход (skidki crawl) запускается раз в 2 часа и на нажатия кнопок ответить не
может — это делает отдельный процесс, работающий, пока ПК включён (задача
Планировщика skidki-bot, deploy/install_bot_task.ps1). Принимает только чат
владельца (TELEGRAM_CHAT_ID); остальным не отвечает вовсе.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from html import escape
from pathlib import Path

import httpx

from .config import DB_PATH, GROUPS
from .item_watch import (
    ItemLookup,
    NoLookup,
    PublicationReader,
    decode_payload,
    maintenance_tick,
    panel_url,
)
from .notify import inline_keyboard
from .parsers import REGISTRY
from .report import SHOP_LABELS, format_groups_menu, format_status, group_label, tenge
from .storage import (
    WatchEntry,
    add_watch,
    confirm_item_watch_draft,
    connect,
    create_item_watch_draft,
    delete_item_watch_draft,
    find_product,
    get_item_watch_draft,
    last_successful_crawl,
    list_item_watches,
    list_watches,
    muted_groups,
    now,
    previous_item_count,
    queue_size,
    remove_item_watch,
    remove_watch,
    search_products,
    toggle_group,
)

log = logging.getLogger("skidki.bot")

HELP = (
    "Команды:\n"
    "/groups — какие группы присылать в сводках\n"
    "/status — когда были обходы и сколько находок в очереди\n"
    "/search <запрос> — найти товар в базе по лучшей цене\n"
    "/watch <запрос> <макс_цена> — уведомлять при цене не выше порога\n"
    "/watches — список активных подписок на цену"
)
COMMANDS = [
    {"command": "groups", "description": "Группы уведомлений"},
    {"command": "status", "description": "Состояние обходов"},
    {"command": "search", "description": "Поиск товара по базе"},
    {"command": "watch", "description": "Подписка на целевую цену"},
    {"command": "watches", "description": "Активные подписки"},
]

# Один разряд цены: группа цифр и, опционально, суффикс «к»/«тыс» и «₸».
_TOKEN_RE = re.compile(r"^(?P<digits>\d+)(?:(?P<suffix>к|k|тыс\.?))?(?:₸|тг|тенге)?$", re.I)
# Отдельным словом после числа: валюта (к запросу не относится) и суффикс.
_CURRENCY_WORDS = frozenset({"₸", "тг", "тенге"})
_SUFFIX_WORDS = frozenset({"к", "k", "тыс", "тыс.", "тысяч", "тысячи"})
_STANDALONE_SUFFIXES = _CURRENCY_WORDS | _SUFFIX_WORDS


def _parse_watch_args(raw_arg: str) -> tuple[str, int] | None:
    """`/watch <запрос> <макс_цена>` — цена собирается с конца строки.

    Хвост из групп ровно по три цифры — разряды тысячи: «450 500»,
    «1 200 000». Ведущая короткая группа приклеивается только в форме
    «1 200 000», поэтому цифры модели остаются в запросе:
    «iPhone 16 450 500» → («iPhone 16», 450500), а не («iPhone 16 450», 500).
    """
    tokens = raw_arg.split()
    if len(tokens) < 2:
        return None

    # Хвостовая валюта/суффикс отдельным словом: «… 000 ₸», «… 450 тыс».
    # Снимаем до разбора цены — «₸» и «тенге» к запросу не относятся.
    suffix_word = False
    while len(tokens) > 2 and tokens[-1].lower() in _STANDALONE_SUFFIXES:
        token = tokens.pop().lower()
        if token in _SUFFIX_WORDS:
            suffix_word = True
    if len(tokens) < 2:
        return None

    def parse_token(token: str) -> tuple[int, bool] | None:
        m = _TOKEN_RE.match(token)
        if not m:
            return None
        return (int(m.group("digits")), bool(m.group("suffix")))

    # Цена всегда начинается с последнего токена: суффикс «к» умножает на 1000.
    last = parse_token(tokens[-1])
    if last is None:
        return None
    value, has_suffix = last
    has_suffix = has_suffix or suffix_word
    if has_suffix:
        value *= 1_000
    consumed = 1
    leading_index: int | None = None

    if not has_suffix:
        # Разряды тысячи идут подряд справа налево: только группы из 3 цифр.
        grouped = 0
        idx = len(tokens) - 2
        while idx >= 1 and len(tokens[idx]) == 3 and tokens[idx].isdigit():
            grouped += 1
            value += int(tokens[idx]) * 1000 ** grouped
            consumed += 1
            idx -= 1
        # Ведущий разряд: «1 200 000» — но «16 450 500» не должен съесть 16.
        if grouped and idx >= 1 and tokens[idx].isdigit() and len(tokens[idx]) == 1:
            leading_index = idx

    if leading_index is not None:
        value += int(tokens[leading_index]) * 1000 ** consumed
        consumed += 1

    query = " ".join(tokens[: len(tokens) - consumed]).strip()
    if not query or value <= 0:
        return None
    return (query, value)


def _format_watches_view(
    watches: list[WatchEntry], item_watches: list | None = None
) -> tuple[str, list[list[tuple[str, str]]]]:
    item_watches = item_watches or []
    if not watches and not item_watches:
        return (
            "🎯 <b>Подписок пока нет.</b>\n"
            "Пример: <code>/watch iPhone 16 450к</code>",
            [],
        )
    lines = ["🎯 <b>Активные подписки на цену:</b>"]
    buttons: list[list[tuple[str, str]]] = []
    for w in watches:
        lines.append(f"• <b>{escape(w.query)}</b> — до {tenge(w.max_price)}")
        label = w.query if len(w.query) <= 22 else w.query[:21] + "…"
        buttons.append([(f"❌ {label} (≤ {tenge(w.max_price)})", f"unwatch:{w.id}")])
    if item_watches:
        # Точные цели из карточки: свой префикс удаления unwi: (не unwatch:).
        lines.append("🛒 <b>Точные товары:</b>")
        for w in item_watches:
            lines.append(
                f"• [{SHOP_LABELS.get(w.shop, w.shop)}] <code>{escape(w.sku)}</code> — до {tenge(w.max_price)}"
            )
            label = w.sku if len(w.sku) <= 22 else w.sku[:21] + "…"
            buttons.append([(f"❌ {label} (≤ {tenge(w.max_price)})", f"unwi:{w.id}")])
    return "\n".join(lines), buttons


def _format_search_results(query: str, items: list) -> str:
    if not items:
        return f"🔎 По запросу «<b>{escape(query)}</b>» в базе ничего не найдено."
    lines = [f"🔎 <b>Результаты по запросу «{escape(query)}»:</b>"]
    for p in items:
        stock = "" if p.in_stock else " <i>(нет в наличии)</i>"
        old = f" (было {tenge(p.old_price)})" if p.old_price and p.old_price > p.price else ""
        lines.append(
            f"• [{escape(SHOP_LABELS.get(p.shop, p.shop))}] <a href=\"{escape(p.url, quote=True)}\">{escape(p.title)}</a> — "
            f"<b>{tenge(p.price)}</b>{old}{stock}"
        )
    return "\n".join(lines)


def _handle_item_target(
    api: Api, chat_id: int, token: str, db_path: Path | None, lookup: ItemLookup
) -> None:
    """Черновик точной цели из карточки (/watchitem или /start w2_...).

    Подтверждение — только по inline-кнопке; до нажатия цель не создаётся.
    """
    target = decode_payload(token)
    if target is None:
        api.call(
            "sendMessage",
            chat_id=chat_id,
            text="Не удалось разобрать код товара — скопируйте команду целиком из карточки.",
        )
        return
    with connect(db_path) as conn:
        draft = create_item_watch_draft(conn, target.shop, target.sku, target.max_price)
    text = (
        "🎯 <b>Цель по товару</b>\n"
        f"Магазин: {SHOP_LABELS.get(target.shop, target.shop)}\n"
        f"Артикул: <code>{escape(target.sku)}</code>\n"
        f"Уведомить при цене до <b>{tenge(target.max_price)}</b>\n\n"
        "Уведомление придёт в личном боте после подтверждения. Черновик действует 15 минут."
    )
    api.call(
        "sendMessage",
        chat_id=chat_id,
        text=text,
        parse_mode="HTML",
        reply_markup=inline_keyboard([[("✅ Подтвердить", f"wi:{draft.id}")]]),
    )


def _confirm_item_draft(
    api: Api,
    chat_id: int,
    message: dict,
    query: dict,
    raw_id: str,
    db_path: Path | None,
    lookup: ItemLookup,
) -> None:
    """Нажатие wi:<id>: подтверждение черновика транзакционно, идемпотентно.

    Товар ищется в локальной базе, при отсутствии — через адаптер задачи 9.
    Без товара черновик сохраняется: причина и кнопка «Повторить».
    """
    if not re.fullmatch(r"[0-9a-fA-F]{4,16}", raw_id):
        api.call("answerCallbackQuery", callback_query_id=query["id"], text="Черновик не найден")
        return
    moment = now()
    outcome, watch = "missing", None
    draft = None
    product = None
    with connect(db_path) as conn:
        draft = get_item_watch_draft(conn, raw_id)
        if draft is not None and draft.expired(moment):
            delete_item_watch_draft(conn, raw_id)
            outcome = "expired"
            draft = None
        elif draft is not None:
            product = find_product(conn, draft.shop, draft.sku)
    if draft is not None and product is None:
        try:
            product = lookup.lookup(draft.shop, draft.sku)
        except Exception as exc:  # noqa: BLE001 — адаптер задачи 9 может обращаться к сети
            log.warning("item lookup %s: %s", draft.shop, type(exc).__name__)
            product = None
    if draft is not None:
        if product is None:
            # Товар не подтвердился ни в базе, ни по индексу магазина:
            # черновик сохранён, причина и кнопка «Повторить».
            outcome = "no-product"
        else:
            with connect(db_path) as conn:
                confirmed = confirm_item_watch_draft(conn, raw_id, at=moment)
            if confirmed is not None:
                outcome, watch = "confirmed", confirmed

    if outcome == "confirmed" and watch is not None:
        api.call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message.get("message_id"),
            text=(
                "✅ <b>Цель сохранена</b>\n"
                f"Магазин: {SHOP_LABELS.get(watch.shop, watch.shop)}\n"
                f"Артикул: <code>{escape(watch.sku)}</code>\n"
                f"Уведомлю при цене до <b>{tenge(watch.max_price)}</b>."
            ),
            parse_mode="HTML",
        )
        api.call("answerCallbackQuery", callback_query_id=query["id"], text="Цель сохранена")
    elif outcome == "expired":
        api.call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message.get("message_id"),
            text="Черновик истёк — повторите команду из карточки товара.",
            parse_mode="HTML",
        )
        api.call("answerCallbackQuery", callback_query_id=query["id"], text="Черновик истёк")
    elif outcome == "no-product":
        api.call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message.get("message_id"),
            text="Товар пока не удалось найти в базе — попробуйте позже.",
            parse_mode="HTML",
            reply_markup=inline_keyboard([[("🔁 Повторить", f"wi:{raw_id}")]]),
        )
        api.call("answerCallbackQuery", callback_query_id=query["id"], text="Товар не найден")
    else:
        # идемпотентный повтор или неизвестный id — состояние не меняем
        api.call(
            "answerCallbackQuery",
            callback_query_id=query["id"],
            text="Уже подтверждено или черновик истёк",
        )


class Api:
    """Тонкая обёртка над Bot API. В логи — только имя метода: в URL токен."""

    # Повторы имеет смысл делать только для временных ошибок Telegram.
    RETRY_STATUSES = frozenset({500, 502, 503, 504})
    MAX_RETRIES = 2

    def __init__(self, token: str, timeout: float = 20.0, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._base = f"https://api.telegram.org/bot{token}"
        self._timeout = timeout
        # Пауза инъектируется: юнит-тесты не должны реально спать.
        self._sleep = sleep

    def call(self, method: str, http_timeout: float | None = None, **params) -> dict:
        """POST метода Bot API с повторами на 429 и 5xx.

        Telegram отвечает 429 при flood control и просит `parameters.retry_after`
        — ждём его (но не больше 10 с) и повторяем; на 500/502/503/504 —
        1 и 2 секунды. Всего до двух повторов, затем отдаём ответ как есть.
        """
        attempt = 0
        while True:
            response = httpx.post(
                f"{self._base}/{method}", json=params, timeout=http_timeout or self._timeout
            )
            try:
                data = response.json()
            except ValueError:
                # Текст ответа и URL (с токеном) в исключение не попадают.
                raise ValueError("Telegram вернул не-JSON ответ") from None
            status = response.status_code
            if attempt < self.MAX_RETRIES:
                if status == 429:
                    parameters = data.get("parameters") or {}
                    retry_after = parameters.get("retry_after")
                    delay = min(float(retry_after), 10.0) if retry_after is not None else 1.0
                    log.warning("%s: 429, повтор через %.1f с", method, delay)
                    self._sleep(delay)
                    attempt += 1
                    continue
                if status in self.RETRY_STATUSES:
                    delay = 1.0 if attempt == 0 else 2.0
                    log.warning("%s: HTTP %d, повтор через %.1f с", method, status, delay)
                    self._sleep(delay)
                    attempt += 1
                    continue
            if not data.get("ok"):
                log.warning("%s: %s", method, data.get("description"))
            return data


def _send_menu(api: Api, chat_id: int, db_path: Path | None) -> None:
    with connect(db_path) as conn:
        muted = muted_groups(conn)
    text, buttons = format_groups_menu(muted)
    api.call(
        "sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
        reply_markup=inline_keyboard(buttons),
    )


def _status_text(db_path: Path | None) -> str:
    with connect(db_path) as conn:
        crawls = [
            (shop, last_successful_crawl(conn, shop), previous_item_count(conn, shop))
            for shop in REGISTRY
        ]
        return format_status(crawls, queue_size(conn), muted_groups(conn))


def handle(
    update: dict,
    api: Api,
    owner_chat_id: str,
    db_path: Path | None = None,
    item_lookup: ItemLookup | None = None,
) -> None:
    """Одно обновление Telegram: нажатие кнопки или команда владельца."""
    query = update.get("callback_query")
    if query:
        message = query.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if str(chat_id) != str(owner_chat_id):
            return
        data = query.get("data") or ""
        key = data.removeprefix("toggle:")
        if data == "groups":
            _send_menu(api, chat_id, db_path)
            api.call("answerCallbackQuery", callback_query_id=query["id"])
        elif data.startswith("toggle:") and key in GROUPS:
            with connect(db_path) as conn:
                now_muted = toggle_group(conn, key)
                muted = muted_groups(conn)
            text, buttons = format_groups_menu(muted)
            api.call(
                "editMessageText", chat_id=chat_id, message_id=message.get("message_id"),
                text=text, parse_mode="HTML", reply_markup=inline_keyboard(buttons),
            )
            api.call(
                "answerCallbackQuery", callback_query_id=query["id"],
                text=f"{group_label(key)}: {'выключено' if now_muted else 'включено'}",
            )
        elif data.startswith("unwatch:"):
            raw_id = data.removeprefix("unwatch:")
            removed = False
            if raw_id.isdigit():
                with connect(db_path) as conn:
                    removed = remove_watch(conn, int(raw_id))
                    watches = list_watches(conn)
                    item_watches = list_item_watches(conn)
                text, buttons = _format_watches_view(watches, item_watches)
                markup = inline_keyboard(buttons) if buttons else {"inline_keyboard": []}
                api.call(
                    "editMessageText",
                    chat_id=chat_id,
                    message_id=message.get("message_id"),
                    text=text,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
            api.call(
                "answerCallbackQuery",
                callback_query_id=query["id"],
                text="Подписка удалена" if removed else "Уже удалена",
            )
        elif data.startswith("wi:"):
            _confirm_item_draft(
                api, chat_id, message, query, data.removeprefix("wi:"), db_path,
                item_lookup or NoLookup(),
            )
        elif data.startswith("unwi:"):
            raw_id = data.removeprefix("unwi:")
            removed = False
            if raw_id.isdigit():
                with connect(db_path) as conn:
                    removed = remove_item_watch(conn, int(raw_id))
                    watches = list_watches(conn)
                    item_watches = list_item_watches(conn)
                text, buttons = _format_watches_view(watches, item_watches)
                markup = inline_keyboard(buttons) if buttons else {"inline_keyboard": []}
                api.call(
                    "editMessageText",
                    chat_id=chat_id,
                    message_id=message.get("message_id"),
                    text=text,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
            api.call(
                "answerCallbackQuery",
                callback_query_id=query["id"],
                text="Подписка удалена" if removed else "Уже удалена",
            )
        else:
            api.call("answerCallbackQuery", callback_query_id=query["id"])
        return

    message = update.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    if chat_id is None or str(chat_id) != str(owner_chat_id):
        return
    raw_text = (message.get("text") or "").strip()
    words = raw_text.split()
    command = words[0].split("@")[0].lower() if words else ""
    arg = raw_text.split(maxsplit=1)[1] if len(raw_text.split(maxsplit=1)) > 1 else ""
    lookup = item_lookup or NoLookup()
    if command == "/watchitem":
        tokens = arg.split()
        _handle_item_target(api, chat_id, tokens[0] if tokens else "", db_path, lookup)
    elif command == "/start" and len(words) > 1 and words[1].startswith("w2_"):
        # /start w2_… — цель из карточки; обрабатывается ДО общего /start.
        _handle_item_target(api, chat_id, words[1], db_path, lookup)
    elif command in ("/start", "/groups", "/группы"):
        _send_menu(api, chat_id, db_path)
    elif command == "/status":
        api.call("sendMessage", chat_id=chat_id, text=_status_text(db_path), parse_mode="HTML")
    elif command in ("/search", "/поиск"):
        if not arg:
            api.call("sendMessage", chat_id=chat_id, text="Укажите запрос: /search iPhone 16")
            return
        with connect(db_path) as conn:
            found = search_products(conn, arg)
        api.call(
            "sendMessage",
            chat_id=chat_id,
            text=_format_search_results(arg, found),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    elif command == "/watch":
        parsed = _parse_watch_args(arg)
        if not parsed:
            api.call(
                "sendMessage",
                chat_id=chat_id,
                text="Формат: <code>/watch запрос макс_цена</code>\nПример: <code>/watch iPhone 16 450к</code>",
                parse_mode="HTML",
            )
            return
        q_text, max_price = parsed
        with connect(db_path) as conn:
            entry = add_watch(conn, q_text, max_price)
        api.call(
            "sendMessage",
            chat_id=chat_id,
            text=f"🎯 Подписка #{entry.id} добавлена: <b>{escape(entry.query)}</b> до <b>{tenge(entry.max_price)}</b>",
            parse_mode="HTML",
        )
    elif command == "/watches":
        with connect(db_path) as conn:
            watches = list_watches(conn)
            item_watches = list_item_watches(conn)
        text, buttons = _format_watches_view(watches, item_watches)
        extra = {"reply_markup": inline_keyboard(buttons)} if buttons else {}
        api.call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML", **extra)
    else:
        api.call("sendMessage", chat_id=chat_id, text=HELP)


# Как часто обслуживающий цикл перечитывает опубликованные индексы магазинов
# с активными точными целями. Обход расписан раз в 2 часа; 10 минут — компромисс
# между свежестью и вежливостью к GitHub Pages.
ITEM_LOOP_INTERVAL_S = 600


def _item_watch_loop(
    db_path: Path | None,
    reader: PublicationReader,
    api: Api,
    owner_chat_id: str,
    stop: threading.Event,
    interval: float,
) -> None:
    """Обслуживающий цикл личных оповещений: собственное соединение с базой.

    Держит сетевые тайм-ауты загрузки индексов вне длинного опроса Telegram:
    пока читается catalog-v2, ответы /groups и прочие команды ждут лишь
    короткого локального соединения. Сбои цикла не должны ронять слушателя.
    """
    while not stop.is_set():
        try:
            maintenance_tick(db_path, reader, api, owner_chat_id)
        except Exception:  # noqa: BLE001 — цикл не должен останавливаться
            log.exception("обслуживание точных целей")
        stop.wait(interval)


# Ретраи длинного опроса: пауза растёт экспоненциально, чтобы лежащий Telegram
# или сеть не превращались в очередь запросов раз в 10 секунд.
BACKOFF_START_S = 10.0
BACKOFF_MAX_S = 300.0


def _next_backoff(current: float) -> float:
    """10 → 20 → 40 → 80 → … → 300 с."""
    return min(max(current * 2, BACKOFF_START_S), BACKOFF_MAX_S)


@contextmanager
def _single_instance_lock(db_path: Path | None) -> Iterator[None]:
    """Эксклюзивная неблокирующая блокировка: второй слушатель не стартует.

    Два процесса с одним токеном получают от Telegram 409 Conflict, и опрос
    начинает «пинать» друг друга. Lock-файл рядом с базой; на Windows —
    msvcrt, на POSIX — fcntl. Занятая блокировка — понятная ошибка в лог и
    выход без запуска getUpdates.
    """
    target = (db_path or DB_PATH).resolve()
    # Lock рядом с базой и с её именем: две разные базы (рабочая и тестовая) в
    # одном каталоге не должны блокировать друг друга.
    lock_path = target.with_name(f"{target.stem}.bot.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(
                f"слушатель уже запущен (занят {lock_path.name}) — второй не стартуем"
            ) from None
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def run(token: str, owner_chat_id: str, db_path: Path | None = None, poll_timeout: int = 50) -> None:
    """Длинный опрос getUpdates без конца; сбои сети — пауза и повтор.

    Один процесс на машину: lock-файл рядом с базой не даёт второму слушателю
    полезть в getUpdates (409 Conflict). Пауза при сбоях растёт экспоненциально
    и сбрасывается после первого успешного опроса.
    """
    with _single_instance_lock(db_path):
        _run(token, owner_chat_id, db_path, poll_timeout)


def _run(token: str, owner_chat_id: str, db_path: Path | None, poll_timeout: int) -> None:
    api = Api(token)
    reader = PublicationReader(panel_url())
    stop = threading.Event()
    threading.Thread(
        target=_item_watch_loop,
        args=(db_path, reader, api, owner_chat_id, stop, ITEM_LOOP_INTERVAL_S),
        name="skidki-item-watch",
        daemon=True,
    ).start()
    try:
        api.call("setMyCommands", commands=COMMANDS)
    except httpx.HTTPError as exc:
        log.warning("setMyCommands: %s", type(exc).__name__)
    log.info("слушатель запущен")
    offset: int | None = None
    backoff = BACKOFF_START_S
    try:
        while True:
            params: dict = {"timeout": poll_timeout, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                params["offset"] = offset
            try:
                data = api.call("getUpdates", http_timeout=poll_timeout + 15, **params)
            except (httpx.HTTPError, ValueError, OSError) as exc:
                # Не str(exc): в сообщениях httpx — URL с токеном.
                log.warning("getUpdates: %s — пауза %.0f с", type(exc).__name__, backoff)
                time.sleep(backoff)
                backoff = _next_backoff(backoff)
                continue
            if not data.get("ok"):
                # ok=false — тоже неудачный опрос: паузу увеличиваем, а не
                # сбрасываем; сброс только после настоящего успеха.
                log.warning("getUpdates: ok=false — пауза %.0f с", backoff)
                time.sleep(backoff)
                backoff = _next_backoff(backoff)
                continue
            # Опрос удался — возвращаемся к короткой паузе.
            backoff = BACKOFF_START_S
            for update in data.get("result") or []:
                offset = update["update_id"] + 1
                try:
                    handle(update, api, owner_chat_id, db_path, item_lookup=reader)
                except sqlite3.OperationalError as exc:
                    log.warning("база занята: %s", exc)
                except httpx.HTTPError as exc:
                    log.warning("Telegram: %s", type(exc).__name__)
                except Exception:  # noqa: BLE001 — одно обновление не должно ронять слушателя
                    log.exception("обновление %s", update.get("update_id"))
    finally:
        stop.set()
