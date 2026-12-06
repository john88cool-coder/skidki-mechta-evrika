"""`skidki doctor` — диагностика установки без записи в базу.

Проверяет то, что чаще всего ломается на домашнем ПК и в Actions:
целостность SQLite и её индексы, свежесть обходов, наличие секретов
Telegram и опционального GitHub PAT (только «задан/не задан», без значений!)
и размеры индексов catalog-v2 относительно лимита читателя. Команда только
читает: ни обходов, ни экспорта, ни VACUUM.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from .config import DB_PATH
from .parsers import REGISTRY
from .storage import connect, last_successful_crawl, now

OK = "OK"
WARN = "WARN"
FAIL = "FAIL"

# Индексы, которые обязан создать connect() (схема + миграция).
EXPECTED_INDEXES = (
    "idx_spans_identity",
    "idx_crawls_shop",
    "idx_products_shop",
    "idx_spans_last_seen",
    "idx_products_mpn",
    "idx_daily_prices_day",
)
STALE_AFTER = timedelta(hours=6)
# index.json крупнее 75% лимита читателя рискует перестать грузиться.
INDEX_WARN_RATIO = 0.75


@dataclass(frozen=True)
class Check:
    """Одна проверка: статус и читаемое пояснение без секретов."""

    name: str
    status: str
    detail: str

    def line(self) -> str:
        return f"[{self.status:4}] {self.name}: {self.detail}"


def _check_sqlite(db_path: Path) -> list[Check]:
    if not db_path.exists():
        return [Check("SQLite", FAIL, f"файла нет: {db_path}")]
    checks: list[Check] = []
    try:
        with connect(db_path) as conn:
            quick = conn.execute("PRAGMA quick_check").fetchone()[0]
            checks.append(
                Check("SQLite quick_check", OK if quick == "ok" else FAIL, str(quick))
            )
            fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            checks.append(Check("PRAGMA foreign_keys", OK if fk == 1 else WARN, f"{fk}"))

            present = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
            }
            missing = [name for name in EXPECTED_INDEXES if name not in present]
            checks.append(
                Check(
                    "Индексы запросов",
                    OK if not missing else WARN,
                    "все на месте" if not missing else f"нет: {', '.join(missing)}",
                )
            )

            invalid = conn.execute(
                "SELECT COUNT(*) FROM spans WHERE price <= 0"
            ).fetchone()[0]
            checks.append(
                Check(
                    "Нулевые цены в spans",
                    OK if invalid == 0 else WARN,
                    "нет" if invalid == 0 else f"{invalid} строк — прогнать prune",
                )
            )
    except sqlite3.DatabaseError as exc:
        return [Check("SQLite", FAIL, f"не читается: {type(exc).__name__}")]
    return checks


def _check_crawls(db_path: Path) -> list[Check]:
    checks: list[Check] = []
    moment = now()
    try:
        with connect(db_path) as conn:
            for shop in REGISTRY:
                last = last_successful_crawl(conn, shop)
                if last is None:
                    checks.append(Check(f"Обход {shop}", WARN, "успешных обходов нет"))
                    continue
                age = moment - last
                status = OK if age <= STALE_AFTER else WARN
                hours = age.total_seconds() / 3600
                checks.append(Check(f"Обход {shop}", status, f"{hours:.1f} ч назад"))
    except sqlite3.DatabaseError as exc:
        checks.append(Check("Обходы", FAIL, f"не читаются: {type(exc).__name__}"))
    return checks


def _check_secrets() -> list[Check]:
    """Только факт наличия: значения токена и chat_id не печатаются никогда."""
    checks: list[Check] = []
    for env in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        present = bool(os.environ.get(env))
        checks.append(
            Check(env, OK if present else WARN, "задан" if present else "не задан")
        )
    dispatch = bool(os.environ.get("GITHUB_DISPATCH_TOKEN"))
    checks.append(
        Check(
            "GITHUB_DISPATCH_TOKEN",
            OK,
            "задан" if dispatch else "не задан (опционально)",
        )
    )
    return checks


def _check_web_data(web_data_dir: Path | None) -> list[Check]:
    if web_data_dir is None:
        return []
    catalog = Path(web_data_dir) / "catalog-v2"
    if not catalog.is_dir():
        return [Check("catalog-v2", WARN, f"каталога нет: {catalog}")]
    from .item_watch import MAX_RESPONSE_BYTES

    limit = int(MAX_RESPONSE_BYTES * INDEX_WARN_RATIO)
    checks: list[Check] = []
    for index in sorted(catalog.glob("*/index.json")):
        size = index.stat().st_size
        status = OK if size < limit else WARN
        detail = f"{size / 1024:.0f} КБ"
        if status == WARN:
            detail += f" — больше 75% лимита {MAX_RESPONSE_BYTES / 1024 / 1024:.0f} МБ"
        checks.append(Check(f"catalog-v2/{index.parent.name}/index.json", status, detail))
    if not checks:
        checks.append(Check("catalog-v2", WARN, "индексы магазинов не найдены"))
    return checks


def collect_checks(
    db_path: Path | None = None, web_data_dir: Path | None = None
) -> list[Check]:
    """Все проверки по порядку; пути по умолчанию — рабочие пути приложения."""
    db = Path(db_path or DB_PATH).resolve()
    checks = _check_sqlite(db)
    # Без читаемой базы проверять обходы нечего.
    if not any(c.name == "SQLite" and c.status == FAIL for c in checks):
        checks.extend(_check_crawls(db))
    checks.extend(_check_secrets())
    checks.extend(_check_web_data(web_data_dir))
    return checks


def run_doctor(
    db_path: Path | None = None,
    web_data_dir: Path | None = None,
    *,
    out=None,
) -> tuple[int, list[Check]]:
    """Печатает отчёт и возвращает (код возврата, проверки).

    Код 0 — ни одного FAIL; 1 — есть FAIL (например, база битая).
    """
    import sys

    checks = collect_checks(db_path, web_data_dir)
    stream = out or sys.stdout
    print("skidki doctor — диагностика установки", file=stream)
    for check in checks:
        print(check.line(), file=stream)
    failures = [c for c in checks if c.status == FAIL]
    warnings = [c for c in checks if c.status == WARN]
    summary = f"итого: {len(checks)} проверок, {len(warnings)} WARN, {len(failures)} FAIL"
    print(summary, file=stream)
    return (1 if failures else 0), checks
