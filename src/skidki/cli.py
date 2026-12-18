"""Точка входа: skidki crawl | watchdog | sample | bot | trigger-cloud."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
from pathlib import Path

from .config import ROOT, settings
from .crawler import CrawlFailed, run_once, send_sample, send_watchdog
from .notify import ConsoleNotifier, Notifier, TelegramNotifier
from .parsers import REGISTRY


def _build_notifier(force_console: bool) -> Notifier:
    if force_console or not (settings.telegram_token and settings.telegram_chat_id):
        if not force_console:
            print(
                "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID не заданы — вывод в консоль",
                file=sys.stderr,
            )
        return ConsoleNotifier()
    return TelegramNotifier(settings.telegram_token, settings.telegram_chat_id)


BOT_LOG_MAX_BYTES = 2 * 1024 * 1024
BOT_LOG_BACKUPS = 3
BOT_LOG_ENV = "SKIDKI_BOT_LOG"


def _quiet_noisy_loggers() -> None:
    # httpx на INFO пишет полный URL запроса, а в URL Bot API — токен бота
    # (так токен попал в вывод первого `skidki sample`, 2026-09-13).
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    _quiet_noisy_loggers()


def _log_file_path(explicit: str | None) -> Path | None:
    """Файл лога бота: --log-file, затем SKIDKI_BOT_LOG; иначе stderr."""
    raw = explicit or os.environ.get(BOT_LOG_ENV)
    return Path(raw).expanduser() if raw else None


def _configure_bot_logging(verbose: bool, log_file: str | None) -> None:
    """Лог слушателя: в файл — с ротацией, иначе в stderr как раньше.

    Бот работает месяцами (задача Планировщика), а `logs/bot.log` рос без
    границ: к 2026-12-02 в нём было 150 КБ только за сентябрь. RotatingFileHandler
    держит 2 МБ × 3 бэкапа; stderr остаётся для ручного запуска.
    """
    target = _log_file_path(log_file)
    level = logging.DEBUG if verbose else logging.INFO
    if target is None:
        logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(message)s")
        _quiet_noisy_loggers()
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        target, maxBytes=BOT_LOG_MAX_BYTES, backupCount=BOT_LOG_BACKUPS, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    _quiet_noisy_loggers()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="skidki",
        description="Мониторинг скидок mechta.kz, evrika.com, shop.kz, sulpak.kz, technodom.kz, alser.kz",
    )
    parser.add_argument(
        "command",
        choices=(
            "crawl", "watchdog", "sample", "bot", "export", "publish-local",
            "trigger-cloud", "doctor",
        ),
        help=(
            "crawl — обход и уведомления; watchdog — тревога, если обходы перестали приходить; "
            "sample — пример сводки на текущих скидках из базы; "
            "bot — слушатель кнопок и команд Telegram (группы уведомлений); "
            "export — JSON-срез для веб-панели на GitHub Pages; "
            "publish-local — срез домашнего ПК (mechta, alser) в gh-pages/data/local; "
            "trigger-cloud — запуск crawl.yml в GitHub Actions; "
            "doctor — диагностика базы, обходов, секретов и размеров индексов"
        ),
    )
    parser.add_argument("--shop", action="append", choices=sorted(REGISTRY), help="только эти магазины")
    parser.add_argument("--console", action="store_true", help="печатать вместо отправки в Telegram")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument(
        "--fail-on-error",
        action="store_true",
        help="crawl: вернуть код 1, если хотя бы один магазин завершился с ошибкой или пустым результатом",
    )
    parser.add_argument(
        "--log-file",
        metavar="PATH",
        help="журнал с ротацией (2 МБ × 3); по умолчанию SKIDKI_BOT_LOG или stderr",
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=6.0,
        metavar="N",
        help="watchdog: тревожить, если последний успешный обход старше N часов",
    )
    parser.add_argument(
        "--remote-url",
        help="watchdog: URL опубликованного локального среза (data/local/latest.json)",
    )
    parser.add_argument(
        "--web-data",
        metavar="DIR",
        help="doctor: каталог с catalog-v2 (по умолчанию web/static/data)",
    )
    parser.add_argument(
        "--remote-shop",
        action="append",
        choices=sorted(REGISTRY),
        help="watchdog: какие магазины проверять в --remote-url (по умолчанию mechta, alser)",
    )
    parser.add_argument(
        "--min-interval-minutes",
        type=int,
        default=90,
        metavar="N",
        help="trigger-cloud: не запускать, если последний запуск моложе N минут",
    )
    args = parser.parse_args(argv)

    _configure_logging(args.verbose)

    if args.command == "trigger-cloud":
        from .trigger import trigger_cloud_crawl

        result = trigger_cloud_crawl(
            min_interval_minutes=args.min_interval_minutes,
            notifier=_build_notifier(args.console),
        )
        logging.info("trigger-cloud: %s", result)
        return 0 if result != "error" else 1

    if args.command == "bot":
        if not (settings.telegram_token and settings.telegram_chat_id):
            print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID не заданы — слушать нечего", file=sys.stderr)
            return 1
        from .bot import run

        _configure_bot_logging(args.verbose, args.log_file)
        try:
            run(settings.telegram_token, settings.telegram_chat_id)
        except RuntimeError as exc:  # второй экземпляр: занят lock-файл
            logging.getLogger("skidki").error("%s", exc)
            return 1
        return 0

    notifier = _build_notifier(args.console)

    if args.command == "doctor":
        from .doctor import run_doctor

        web_data = Path(args.web_data) if args.web_data else ROOT / "web" / "static" / "data"
        code, _checks = run_doctor(web_data_dir=web_data)
        return code

    if args.command == "publish-local":
        from .publish import publish_local

        publish_local(shops=args.shop)
        return 0

    if args.command == "export":
        from .export import export_for_web

        target = export_for_web(shops=args.shop)
        logging.info("срез для веб-панели: %s", target)
        return 0

    if args.command == "sample":
        send_sample(notifier, shops=args.shop)
        return 0

    if args.command == "watchdog":
        if not send_watchdog(
            notifier,
            max_age_hours=args.max_age_hours,
            shops=args.shop,
            remote_url=args.remote_url,
            remote_shops=args.remote_shop,
        ):
            logging.info("все обходы свежи — тревоги нет")
        return 0

    try:
        count = run_once(notifier, shops=args.shop, fail_on_error=args.fail_on_error)
    except CrawlFailed as exc:
        logging.error("%s", exc)
        return 1
    if count == 0:
        logging.info("находок нет")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
