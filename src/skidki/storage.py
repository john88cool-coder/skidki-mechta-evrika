"""Хранилище: SQLite одним файлом. История цен — отрезками, а не снимками.

Отрезок — период, когда позиция стояла по одной цене с одним наличием и
наблюдалась без перерыва. Обход с той же ценой продлевает отрезок, а не
добавляет строку: ~16 тыс. позиций × 12 обходов в сутки давали бы ~6 млн
строк за месяц, а база уходит в git после каждого обхода.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace as _dc_replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import DB_PATH
from .models import Product

log = logging.getLogger("skidki.storage")

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    identity      TEXT PRIMARY KEY,
    shop          TEXT NOT NULL,
    title         TEXT NOT NULL,
    brand         TEXT,
    category      TEXT,
    url           TEXT NOT NULL,
    grp           TEXT,
    image         TEXT,
    mpn           TEXT,
    rating        REAL,
    reviews_count INTEGER,
    bonus              INTEGER,
    installment_months INTEGER,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS spans (
    id          INTEGER PRIMARY KEY,
    identity    TEXT    NOT NULL,
    first_seen  TEXT    NOT NULL,
    last_seen   TEXT    NOT NULL,
    price       INTEGER NOT NULL,
    old_price   INTEGER,
    in_stock    INTEGER NOT NULL,
    stock_note  TEXT
);
CREATE INDEX IF NOT EXISTS idx_spans_identity ON spans(identity, last_seen);
-- QW-05: магазин (экспорт и обход фильтруют по shop) и время последнего
-- наблюдения (окна retention и истории). Индекс по mpn создаётся в _migrate:
-- на старых базах колонки ещё нет, когда выполняется эта схема.
CREATE INDEX IF NOT EXISTS idx_products_shop ON products(shop);
CREATE INDEX IF NOT EXISTS idx_spans_last_seen ON spans(last_seen);

-- Долгосрочная дневная история: spans старше retention удаляются, но дневные
-- min/max живут до года. Без FK на products: история переживает временное
-- исчезновение товара из каталога и возврат. День — UTC 'YYYY-MM-DD'.
CREATE TABLE IF NOT EXISTS daily_prices (
    identity  TEXT    NOT NULL,
    day       TEXT    NOT NULL,
    min_price INTEGER NOT NULL,
    max_price INTEGER NOT NULL,
    PRIMARY KEY (identity, day)
);
CREATE INDEX IF NOT EXISTS idx_daily_prices_day ON daily_prices(day);

-- Найденные находки. delivered_at = NULL — найдена, но не доставлена:
-- дедупликацию расходуют только доставленные (урок gpu-deals).
CREATE TABLE IF NOT EXISTS alerts (
    identity      TEXT PRIMARY KEY,
    signal        TEXT    NOT NULL,
    alerted_at    TEXT    NOT NULL,
    alerted_price INTEGER NOT NULL,
    delivered_at  TEXT
);

-- Очередь находок: всё найденное ждёт здесь, пока не уйдёт в Telegram.
-- Обход показывает до max_alerts самых глубоких, остальное — следующими
-- обходами. Без очереди находки сверх лимита терялись: в следующем обходе
-- скидка уже не «новая» (ночь 2026-09-14: 92 находки, доставлено 32).
-- signals — JSON сигналов вердикта: карточка из очереди не беднее свежей.
CREATE TABLE IF NOT EXISTS queue (
    identity  TEXT PRIMARY KEY,
    found_at  TEXT    NOT NULL,
    price     INTEGER NOT NULL,
    signals   TEXT    NOT NULL
);

-- Группы уведомлений, выключенные владельцем (кнопки /groups).
CREATE TABLE IF NOT EXISTS muted (
    grp  TEXT PRIMARY KEY
);

-- Пользовательские подписки на цену из Telegram (/watch).
CREATE TABLE IF NOT EXISTS watches (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    query      TEXT    NOT NULL,
    max_price  INTEGER NOT NULL,
    shop       TEXT,
    created_at TEXT    NOT NULL
);

-- Точные ценовые цели из карточки товара (/watchitem, w2_...): одна цель на
-- пару (shop, sku), повторная осознанная установка обновляет порог. Локальные
-- данные владельца: в export_prefs, индекс и манифест не попадают.
CREATE TABLE IF NOT EXISTS item_watches (
    shop       TEXT    NOT NULL,
    sku        TEXT    NOT NULL,
    max_price  INTEGER NOT NULL,
    created_at TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (shop, sku)
);

-- Черновики подтверждения из карточки: ждут нажатия inline-кнопки wi:<id>,
-- TTL 15 минут; просроченные подчищаются при создании нового черновика.
CREATE TABLE IF NOT EXISTS item_watch_drafts (
    id         TEXT    PRIMARY KEY,
    shop       TEXT    NOT NULL,
    sku        TEXT    NOT NULL,
    max_price  INTEGER NOT NULL,
    created_at TEXT    NOT NULL,
    expires_at TEXT    NOT NULL
);

-- Итоги обходов: нужны, чтобы заметить молча сломавшийся парсер.
CREATE TABLE IF NOT EXISTS crawls (
    id          INTEGER PRIMARY KEY,
    started_at  TEXT    NOT NULL,
    shop        TEXT    NOT NULL,
    item_count  INTEGER NOT NULL,
    ok          INTEGER NOT NULL,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS idx_crawls_shop ON crawls(shop, started_at);

-- Состояние обработки срезов по точным целям (задача 9): последняя
-- обработанная версия (сторона:last_crawl), условие прошлого измерения
-- (цена была не выше порога) и наличие из прошлого измерения. Ошибка HTTP,
-- неизвестная цена, устаревшая версия и отсутствие магазина измерением не
-- считаются — состояние при них не меняется.
CREATE TABLE IF NOT EXISTS item_watch_state (
    shop          TEXT NOT NULL,
    sku           TEXT NOT NULL,
    version       TEXT,
    last_below    INTEGER NOT NULL DEFAULT 0,
    last_in_stock INTEGER,
    PRIMARY KEY (shop, sku)
);

-- Ожидающие события доставки: уникальный ключ (watch_id, version, kind) —
-- повторная обработка той же версии события не создаёт. delivered_at = NULL
-- до успешного ответа Telegram; после рестарта недоставленное уходит заново.
CREATE TABLE IF NOT EXISTS item_watch_events (
    watch_id     INTEGER NOT NULL,
    version      TEXT    NOT NULL,
    kind         TEXT    NOT NULL,
    price        INTEGER NOT NULL,
    title        TEXT,
    url          TEXT,
    created_at   TEXT    NOT NULL,
    delivered_at TEXT,
    PRIMARY KEY (watch_id, version, kind)
);
"""

# Перерыв в наблюдениях длиннее — новый отрезок: позиция пропадала из
# каталога, и цена за перерыв неизвестна. Обход раз в 2 часа плюс запас на
# задержки расписания GitHub.
GAP = timedelta(hours=6)


def now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _dt(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Span:
    first_seen: datetime
    last_seen: datetime
    price: int
    in_stock: bool
    old_price: int | None = None


_INITIALIZED_DBS: set[tuple[Path, int]] = set()


def _migrate(conn: sqlite3.Connection) -> None:
    """Разовые миграции существующих баз."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    if "grp" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN grp TEXT")
    if "image" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN image TEXT")
    if "mpn" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN mpn TEXT")
    if "rating" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN rating REAL")
    if "reviews_count" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN reviews_count INTEGER")
    # OPP-01: бонусы/кэшбэк в тенге и срок рассрочки 0-0-N.
    if "bonus" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN bonus INTEGER")
    if "installment_months" not in columns:
        conn.execute("ALTER TABLE products ADD COLUMN installment_months INTEGER")
    # QW-05: индекс по артикулу — после миграции колонки. Частичный: mpn
    # заполнен не у всех магазинов, пустые значения в индексе бесполезны.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_products_mpn ON products(mpn) WHERE mpn IS NOT NULL"
    )


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    target = (path or DB_PATH).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    existed_key: tuple[Path, int] | None = None
    if target.exists() and target.stat().st_size > 0:
        existed_key = (target, target.stat().st_ctime_ns)
    # timeout: слушатель бота пишет в базу, пока обход держит транзакцию.
    conn = sqlite3.connect(target, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        if existed_key is None or existed_key not in _INITIALIZED_DBS:
            conn.executescript(SCHEMA)
            _migrate(conn)
            if target.exists():
                _INITIALIZED_DBS.add((target, target.stat().st_ctime_ns))
        yield conn
        conn.commit()
    finally:
        conn.close()


_SQL_CHUNK = 400


def save_products(
    conn: sqlite3.Connection, products: Iterable[Product], at: datetime | None = None
) -> int:
    """Записывает наблюдения обхода пакетно: продлевает или открывает отрезки.

    Позиции с неположительной ценой отбрасываются: битая карточка парсера
    (sulpak отдавал data-price="0") не должна попадать в историю — нулевая
    цена выглядит как снижение на 100% и портит медианы и вердикты (CRIT-05).
    """
    all_items = list(products)
    items = [p for p in all_items if p.price > 0]
    for invalid in (p for p in all_items if p.price <= 0):
        log.warning("пропущена позиция с ценой %s: %s/%s", invalid.price, invalid.shop, invalid.sku)
    if not items:
        return 0
    moment = at or now()
    stamp = _iso(moment)

    conn.executemany(
        """INSERT INTO products (identity, shop, title, brand, category, url, grp, image,
                                 mpn, rating, reviews_count, bonus, installment_months,
                                 first_seen, last_seen)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(identity) DO UPDATE SET
               title = excluded.title,
               brand = COALESCE(excluded.brand, products.brand),
               category = COALESCE(excluded.category, products.category),
               url = excluded.url,
               grp = COALESCE(excluded.grp, products.grp),
               image = COALESCE(excluded.image, products.image),
               mpn = COALESCE(excluded.mpn, products.mpn),
               rating = COALESCE(excluded.rating, products.rating),
               reviews_count = COALESCE(excluded.reviews_count, products.reviews_count),
               bonus = COALESCE(excluded.bonus, products.bonus),
               installment_months = COALESCE(excluded.installment_months, products.installment_months),
               last_seen = excluded.last_seen""",
        [
            (
                p.identity, p.shop, p.title, p.brand, p.category, p.url, p.group,
                p.image, p.mpn, p.rating, p.reviews_count, p.bonus,
                p.installment_months, stamp, stamp,
            )
            for p in items
        ],
    )

    identities = [p.identity for p in items]
    latest_by_identity: dict[str, sqlite3.Row] = {}
    for offset in range(0, len(identities), _SQL_CHUNK):
        chunk = identities[offset : offset + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT s.id, s.identity, s.last_seen, s.price, s.in_stock
                FROM spans s
                JOIN (
                    SELECT identity, MAX(id) AS max_id
                    FROM spans
                    WHERE identity IN ({placeholders})
                    GROUP BY identity
                ) m ON m.max_id = s.id""",
            chunk,
        ).fetchall()
        for row in rows:
            latest_by_identity[row["identity"]] = row

    updates: list[tuple[str, int | None, str | None, int]] = []
    inserts: list[tuple[str, str, str, int, int | None, int, str | None]] = []
    for product in items:
        last = latest_by_identity.get(product.identity)
        if (
            last is not None
            and last["price"] == product.price
            and bool(last["in_stock"]) == product.in_stock
            and moment - _dt(last["last_seen"]) <= GAP
        ):
            updates.append((stamp, product.old_price, product.stock_note, last["id"]))
        else:
            inserts.append(
                (
                    product.identity,
                    stamp,
                    stamp,
                    product.price,
                    product.old_price,
                    int(product.in_stock),
                    product.stock_note,
                )
            )

    if updates:
        conn.executemany(
            "UPDATE spans SET last_seen = ?, old_price = ?, stock_note = ? WHERE id = ?",
            updates,
        )
    if inserts:
        conn.executemany(
            """INSERT INTO spans (identity, first_seen, last_seen, price, old_price,
                                  in_stock, stock_note)
               VALUES (?,?,?,?,?,?,?)""",
            inserts,
        )
    return len(items)


def _span(row: sqlite3.Row) -> Span:
    return Span(
        _dt(row["first_seen"]), _dt(row["last_seen"]), row["price"], bool(row["in_stock"]),
        row["old_price"],
    )


def history(conn: sqlite3.Connection, identity: str, since: datetime) -> list[Span]:
    """Отрезки позиции, задевающие окно с `since`, от старых к новым."""
    rows = conn.execute(
        """SELECT first_seen, last_seen, price, old_price, in_stock FROM spans
           WHERE identity = ? AND last_seen >= ?
           ORDER BY first_seen, id""",
        (identity, _iso(since)),
    )
    return [_span(row) for row in rows]


def last_span(conn: sqlite3.Connection, identity: str) -> Span | None:
    row = conn.execute(
        """SELECT first_seen, last_seen, price, old_price, in_stock FROM spans WHERE identity = ?
           ORDER BY last_seen DESC, id DESC LIMIT 1""",
        (identity,),
    ).fetchone()
    return _span(row) if row else None


def histories_for_shop(
    conn: sqlite3.Connection, shop: str, since: datetime
) -> dict[str, list[Span]]:
    """Все отрезки магазина, задевающие окно с `since`, сгруппированные по identity."""
    prefix = f"{shop}:"
    rows = conn.execute(
        """SELECT identity, first_seen, last_seen, price, in_stock, old_price
           FROM spans
           WHERE identity >= ? AND identity < ? AND last_seen >= ?
           ORDER BY identity, first_seen, id""",
        (prefix, f"{shop};", _iso(since)),
    ).fetchall()
    grouped: dict[str, list[Span]] = {}
    for row in rows:
        grouped.setdefault(row["identity"], []).append(_span(row))
    return grouped


def daily_prices_for_shop(
    conn: sqlite3.Connection, shop: str, since_day: str
) -> dict[str, list[tuple[str, int, int]]]:
    """Дневные min/max магазина не старше `since_day`, по identity.

    Один пакетный запрос на магазин (без N+1): диапазон identity использует
    первичный ключ (identity, day), поэтому сортировка по дню бесплатна.
    """
    prefix = f"{shop}:"
    rows = conn.execute(
        """SELECT identity, day, min_price, max_price
           FROM daily_prices
           WHERE identity >= ? AND identity < ? AND day >= ?
           ORDER BY identity, day""",
        (prefix, f"{shop};", since_day),
    ).fetchall()
    grouped: dict[str, list[tuple[str, int, int]]] = {}
    for row in rows:
        grouped.setdefault(row["identity"], []).append(
            (row["day"], int(row["min_price"]), int(row["max_price"]))
        )
    return grouped


def histories_for_identities(
    conn: sqlite3.Connection, identities: Iterable[str], since: datetime
) -> dict[str, list[Span]]:
    """Отрезки набора позиций пачками по `_SQL_CHUNK` — вместо запроса на товар.

    Нужен экспорту: `spans_history` в цикле по сотням позиций давал по запросу
    на каждую. Порядок внутри identity тот же, что у `history`: от старых к
    новым.
    """
    ids = list(dict.fromkeys(identities))
    grouped: dict[str, list[Span]] = {}
    cutoff = _iso(since)
    for offset in range(0, len(ids), _SQL_CHUNK):
        chunk = ids[offset : offset + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT identity, first_seen, last_seen, price, in_stock, old_price
                FROM spans
                WHERE identity IN ({placeholders}) AND last_seen >= ?
                ORDER BY identity, first_seen, id""",
            (*chunk, cutoff),
        ).fetchall()
        for row in rows:
            grouped.setdefault(row["identity"], []).append(_span(row))
    return grouped


def last_spans_for_shop(conn: sqlite3.Connection, shop: str) -> dict[str, Span]:
    """Последний отрезок каждой позиции магазина одним запросом."""
    prefix = f"{shop}:"
    rows = conn.execute(
        """SELECT s.identity, s.first_seen, s.last_seen, s.price, s.in_stock, s.old_price
           FROM spans s
           JOIN (
               SELECT identity, MAX(id) AS max_id
               FROM spans
               WHERE identity >= ? AND identity < ?
               GROUP BY identity
           ) m ON m.max_id = s.id""",
        (prefix, f"{shop};"),
    ).fetchall()
    return {row["identity"]: _span(row) for row in rows}


def last_alerts_for_shop(
    conn: sqlite3.Connection, shop: str, since: datetime
) -> dict[str, int]:
    """Цены последних доставленных алертов магазина не старше `since`."""
    prefix = f"{shop}:"
    rows = conn.execute(
        """SELECT identity, alerted_price
           FROM alerts
           WHERE identity >= ? AND identity < ?
                 AND delivered_at IS NOT NULL AND alerted_at >= ?""",
        (prefix, f"{shop};", _iso(since)),
    ).fetchall()
    return {row["identity"]: int(row["alerted_price"]) for row in rows}


def first_seen_map(
    conn: sqlite3.Connection, identities: Iterable[str]
) -> dict[str, str]:
    """Дата первого появления каждой позиции из таблицы products (переживает prune)."""
    ids = list(dict.fromkeys(identities))
    result: dict[str, str] = {}
    for offset in range(0, len(ids), _SQL_CHUNK):
        chunk = ids[offset : offset + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT identity, first_seen FROM products WHERE identity IN ({placeholders})",
            chunk,
        ).fetchall()
        for row in rows:
            if row["first_seen"]:
                result[row["identity"]] = row["first_seen"]
    return result


def current_deals(
    conn: sqlite3.Connection,
    min_pct: float,
    min_price: int,
    max_pct: float,
    limit: int,
    shop: str | None = None,
) -> list[Product]:
    """Текущие скидки в наличии, от самых глубоких к меньшим.

    Свежесть: берём только позиции, виденные в последнем успешном обходе
    магазина. Без этого товары, раскупленные и исчезнувшие из выдачи API,
    висят на витрине до prune (35 дней) — их последний отрезок ещё in_stock=1.
    """
    rows = conn.execute(
        """SELECT p.identity, p.shop, p.title, p.brand, p.category, p.url, p.grp, p.image,
                  p.mpn, p.rating, p.reviews_count, p.bonus, p.installment_months,
                  s.price, s.old_price, s.in_stock, s.stock_note
           FROM products p
           JOIN spans s ON s.id = (
               SELECT id FROM spans WHERE identity = p.identity
               ORDER BY last_seen DESC, id DESC LIMIT 1)
           WHERE s.in_stock = 1 AND s.old_price IS NOT NULL AND s.old_price > s.price
                 AND s.price >= ?
                 AND s.last_seen >= COALESCE((
                     SELECT started_at FROM crawls
                     WHERE shop = p.shop AND ok = 1
                     ORDER BY started_at DESC, id DESC LIMIT 1), '1970-01-01')
                 AND (? IS NULL OR p.shop = ?)
                 AND (s.old_price - s.price) * 100.0 / s.old_price BETWEEN ? AND ?
           ORDER BY (s.old_price - s.price) * 1.0 / s.old_price DESC
           LIMIT ?""",
        (min_price, shop, shop, min_pct, max_pct, limit),
    ).fetchall()
    return [_product(row) for row in rows]


def price_drop_candidates(
    conn: sqlite3.Connection,
    since: datetime,
    min_pct: float,
    min_price: int,
    limit: int,
    shop: str | None = None,
) -> list[Product]:
    """Позиции, чья текущая цена заметно ниже пика за окно — кандидаты в
    «реальные снижения» по собственной истории, независимо от зачёркнутой цены.

    Грубый дешёвый фильтр на SQL; точная оценка (взвешенная медиана окна,
    глубина истории) делается потом по каждому кандидату.
    Свежесть: как и current_deals, исключаем позиции, не виденные в последнем
    успешном обходе — их «текущая» цена устарела.
    """
    rows = conn.execute(
        """WITH peak AS (
               SELECT identity, MAX(price) AS peak FROM spans
               WHERE in_stock = 1 AND last_seen >= ? GROUP BY identity)
           SELECT p.identity, p.shop, p.title, p.brand, p.category, p.url, p.grp, p.image,
                  p.mpn, p.rating, p.reviews_count, p.bonus, p.installment_months,
                  s.price, s.old_price, s.in_stock, s.stock_note, peak.peak
           FROM products p
           JOIN peak ON peak.identity = p.identity
           JOIN spans s ON s.id = (
               SELECT id FROM spans WHERE identity = p.identity
               ORDER BY last_seen DESC, id DESC LIMIT 1)
           WHERE s.in_stock = 1 AND s.price >= ?
                 AND s.last_seen >= COALESCE((
                     SELECT started_at FROM crawls
                     WHERE shop = p.shop AND ok = 1
                     ORDER BY started_at DESC, id DESC LIMIT 1), '1970-01-01')
                 AND (? IS NULL OR p.shop = ?)
                 AND (peak.peak - s.price) * 100.0 / peak.peak >= ?
           ORDER BY (peak.peak - s.price) * 1.0 / peak.peak DESC
           LIMIT ?""",
        (_iso(since), min_price, shop, shop, min_pct, limit),
    ).fetchall()
    return [_product(row) for row in rows]


def _product(row: sqlite3.Row) -> Product:
    """Позиция по строке products + её последнего отрезка."""
    keys = row.keys()
    return Product(
        shop=row["shop"],
        sku=row["identity"].split(":", 1)[1],
        title=row["title"],
        price=row["price"],
        url=row["url"],
        brand=row["brand"],
        category=row["category"],
        old_price=row["old_price"],
        in_stock=bool(row["in_stock"]),
        stock_note=row["stock_note"],
        group=row["grp"],
        image=row["image"] if "image" in keys else None,
        mpn=row["mpn"] if "mpn" in keys else None,
        rating=row["rating"] if "rating" in keys else None,
        reviews_count=row["reviews_count"] if "reviews_count" in keys else None,
        bonus=row["bonus"] if "bonus" in keys else None,
        installment_months=row["installment_months"] if "installment_months" in keys else None,
    )


def active_catalog_products(conn: sqlite3.Connection) -> list[Product]:
    """Все актуальные позиции в наличии по последнему отрезку (для кросс-матчинга).

    Свежесть: только позиции, виденные в последнем успешном обходе магазина.
    """
    rows = conn.execute(
        """SELECT p.identity, p.shop, p.title, p.brand, p.category, p.url, p.grp, p.image,
                  p.mpn, p.rating, p.reviews_count, p.bonus, p.installment_months,
                  s.price, s.old_price, s.in_stock, s.stock_note
           FROM products p
           JOIN (
               SELECT identity, MAX(id) AS max_id
               FROM spans
               GROUP BY identity
           ) m ON m.identity = p.identity
           JOIN spans s ON s.id = m.max_id
           WHERE s.in_stock = 1 AND s.price > 0
                 AND s.last_seen >= COALESCE((
                     SELECT started_at FROM crawls
                     WHERE shop = p.shop AND ok = 1
                     ORDER BY started_at DESC, id DESC LIMIT 1), '1970-01-01')"""
    ).fetchall()
    return [_product(row) for row in rows]


def catalog_products_for_shop(
    conn: sqlite3.Connection, shop: str, since: datetime
) -> list[Product]:
    """Весь наблюдаемый каталог магазина в окне retention, по последнему отрезку.

    В отличие от active_catalog_products включает и выбывшие позиции: цена
    валидна, история жива. Позиции, не виденные в последнем успешном обходе,
    возвращаются с in_stock=False — «последняя известная цена», предложение
    недоступно. Один запрос на каталог и один на последний обход: пакетный
    экспорт не выполняет SQL на каждую позицию.
    """
    prefix = f"{shop}:"
    rows = conn.execute(
        """SELECT p.identity, p.shop, p.title, p.brand, p.category, p.url, p.grp, p.image,
                  p.mpn, p.rating, p.reviews_count, p.bonus, p.installment_months,
                  s.price, s.old_price, s.in_stock, s.stock_note, s.last_seen
           FROM products p
           JOIN (
               SELECT identity, MAX(id) AS max_id
               FROM spans
               WHERE identity >= ? AND identity < ?
               GROUP BY identity
           ) m ON m.identity = p.identity
           JOIN spans s ON s.id = m.max_id
           WHERE s.price > 0 AND s.last_seen >= ?""",
        (prefix, f"{shop};", _iso(since)),
    ).fetchall()
    crawl = conn.execute(
        """SELECT started_at FROM crawls WHERE shop = ? AND ok = 1
           ORDER BY started_at DESC, id DESC LIMIT 1""",
        (shop,),
    ).fetchone()
    last_ok = crawl["started_at"] if crawl else ""
    products: list[Product] = []
    for row in rows:
        p = _product(row)
        if last_ok and row["last_seen"] < last_ok:
            p = _dc_replace(p, in_stock=False)
        products.append(p)
    return products


def last_alert(conn: sqlite3.Connection, identity: str, since: datetime) -> int | None:
    """Цена последнего ДОСТАВЛЕННОГО алерта не старше `since`.

    Недоставленные (сбой Telegram) дедупликацию не расходуют. Алерт старше окна
    тоже не считается: цена могла вернуться вверх и снова упасть до той же суммы.
    """
    row = conn.execute(
        """SELECT alerted_price FROM alerts
           WHERE identity = ? AND delivered_at IS NOT NULL AND alerted_at >= ?""",
        (identity, _iso(since)),
    ).fetchone()
    return row["alerted_price"] if row else None


def record_alert(
    conn: sqlite3.Connection, identity: str, signal: str, price: int, at: datetime | None = None
) -> None:
    """Фиксирует НАЙДЕННУЮ находку: delivered_at = NULL до подтверждения доставки."""
    conn.execute(
        """INSERT INTO alerts (identity, signal, alerted_at, alerted_price, delivered_at)
           VALUES (?,?,?,?,NULL)
           ON CONFLICT(identity) DO UPDATE SET signal = excluded.signal,
                                               alerted_at = excluded.alerted_at,
                                               alerted_price = excluded.alerted_price,
                                               delivered_at = NULL""",
        (identity, signal, _iso(at or now()), price),
    )


def mark_alerts_delivered(
    conn: sqlite3.Connection, identities: list[str], at: datetime | None = None
) -> None:
    stamp = _iso(at or now())
    conn.executemany(
        "UPDATE alerts SET delivered_at = ? WHERE identity = ? AND delivered_at IS NULL",
        [(stamp, identity) for identity in identities],
    )


@dataclass(frozen=True)
class Queued:
    product: Product  # текущее состояние позиции, а не на момент находки
    signals: str
    found_at: datetime


def enqueue(
    conn: sqlite3.Connection, identity: str, price: int, signals: str, at: datetime | None = None
) -> None:
    """Ставит находку в очередь (повторная находка обновляет её)."""
    conn.execute(
        """INSERT INTO queue (identity, found_at, price, signals) VALUES (?,?,?,?)
           ON CONFLICT(identity) DO UPDATE SET found_at = excluded.found_at,
                                               price = excluded.price,
                                               signals = excluded.signals""",
        (identity, _iso(at or now()), price, signals),
    )


def dequeue(conn: sqlite3.Connection, identity: str) -> None:
    conn.execute("DELETE FROM queue WHERE identity = ?", (identity,))


def take_queue(conn: sqlite3.Connection, since: datetime) -> list[Queued]:
    """Живые находки очереди: не старше `since`, товар в наличии и не подорожал.

    Протухшие и потерявшие силу удаляются: карточка «скидка −30%» на товар,
    который с тех пор подорожал, кончился или исчез из последнего обхода, —
    дезинформация.
    """
    conn.execute("DELETE FROM queue WHERE found_at < ?", (_iso(since),))
    rows = conn.execute(
        """SELECT q.identity, q.price AS queued_price, q.signals, q.found_at,
                  p.shop, p.title, p.brand, p.category, p.url, p.grp,
                  p.image, p.mpn, p.rating, p.reviews_count, p.bonus, p.installment_months,
                  s.price, s.old_price, s.in_stock, s.stock_note, s.last_seen
           FROM queue q
           JOIN products p ON p.identity = q.identity
           JOIN spans s ON s.id = (
               SELECT id FROM spans WHERE identity = q.identity
               ORDER BY last_seen DESC, id DESC LIMIT 1)"""
    ).fetchall()
    alive: list[Queued] = []
    # Последний успешный обход — одним запросом на все магазины очереди:
    # раньше на каждую позицию шёл отдельный SELECT по crawls (N+1).
    last_ok_by_shop = {
        row["shop"]: row["started_at"]
        for row in conn.execute(
            "SELECT shop, MAX(started_at) AS started_at FROM crawls WHERE ok = 1 GROUP BY shop"
        )
    }
    for row in rows:
        # Снимаем с очереди: кончился, подорожал, или не виден в последнем обходе.
        last_ok = last_ok_by_shop.get(row["shop"])
        stale = last_ok is not None and row["last_seen"] < last_ok
        if not row["in_stock"] or row["price"] > row["queued_price"] or stale:
            dequeue(conn, row["identity"])
            continue
        alive.append(Queued(_product(row), row["signals"], _dt(row["found_at"])))
    return alive


def queue_size(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM queue").fetchone()[0]


def muted_groups(conn: sqlite3.Connection) -> set[str]:
    return {row["grp"] for row in conn.execute("SELECT grp FROM muted")}


def toggle_group(conn: sqlite3.Connection, grp: str) -> bool:
    """Переключает группу уведомлений; True — теперь выключена."""
    if conn.execute("SELECT 1 FROM muted WHERE grp = ?", (grp,)).fetchone():
        conn.execute("DELETE FROM muted WHERE grp = ?", (grp,))
        return False
    conn.execute("INSERT INTO muted (grp) VALUES (?)", (grp,))
    return True


@dataclass(frozen=True)
class WatchEntry:
    id: int
    query: str
    max_price: int
    shop: str | None
    created_at: str

    def matches(self, product: Product) -> bool:
        if self.shop and product.shop != self.shop:
            return False
        haystack = f"{product.title} {product.brand or ''} {product.sku} {product.mpn or ''}".casefold()
        tokens = self.query.casefold().split()
        return bool(tokens) and all(tok in haystack for tok in tokens)


def add_watch(
    conn: sqlite3.Connection,
    query: str,
    max_price: int,
    shop: str | None = None,
    at: datetime | None = None,
) -> WatchEntry:
    cleaned = " ".join(query.split())
    stamp = _iso(at or now())
    cur = conn.execute(
        "INSERT INTO watches (query, max_price, shop, created_at) VALUES (?, ?, ?, ?)",
        (cleaned, int(max_price), shop, stamp),
    )
    return WatchEntry(int(cur.lastrowid), cleaned, int(max_price), shop, stamp)


def remove_watch(conn: sqlite3.Connection, watch_id: int) -> bool:
    cur = conn.execute("DELETE FROM watches WHERE id = ?", (int(watch_id),))
    return cur.rowcount > 0


def list_watches(conn: sqlite3.Connection) -> list[WatchEntry]:
    rows = conn.execute(
        "SELECT id, query, max_price, shop, created_at FROM watches ORDER BY id"
    ).fetchall()
    return [
        WatchEntry(int(r["id"]), r["query"], int(r["max_price"]), r["shop"], r["created_at"])
        for r in rows
    ]


# ================= Точные цели из карточки (задача 8) =================


@dataclass(frozen=True)
class ItemWatch:
    """Точная цель: id = rowid (короткий ключ для inline-кнопки удаления)."""

    id: int
    shop: str
    sku: str
    max_price: int
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ItemWatchDraft:
    """Черновик подтверждения из карточки; TTL по умолчанию 15 минут."""

    id: str
    shop: str
    sku: str
    max_price: int
    created_at: str
    expires_at: str

    def expired(self, at: datetime | None = None) -> bool:
        return _dt(self.expires_at) <= (at or now())


def upsert_item_watch(
    conn: sqlite3.Connection, shop: str, sku: str, max_price: int, at: datetime | None = None
) -> ItemWatch:
    """Одна цель на пару (shop, sku): повторная установка обновляет порог."""
    stamp = _iso(at or now())
    row = conn.execute(
        "SELECT rowid, created_at FROM item_watches WHERE shop = ? AND sku = ?", (shop, sku)
    ).fetchone()
    if row is not None:
        conn.execute(
            "UPDATE item_watches SET max_price = ?, updated_at = ? WHERE rowid = ?",
            (int(max_price), stamp, row["rowid"]),
        )
        return ItemWatch(int(row["rowid"]), shop, sku, int(max_price), row["created_at"], stamp)
    conn.execute(
        "INSERT INTO item_watches (shop, sku, max_price, created_at, updated_at) VALUES (?,?,?,?,?)",
        (shop, sku, int(max_price), stamp, stamp),
    )
    row = conn.execute(
        "SELECT rowid, created_at FROM item_watches WHERE shop = ? AND sku = ?", (shop, sku)
    ).fetchone()
    return ItemWatch(int(row["rowid"]), shop, sku, int(max_price), row["created_at"], stamp)


def list_item_watches(conn: sqlite3.Connection) -> list[ItemWatch]:
    rows = conn.execute(
        "SELECT rowid AS id, shop, sku, max_price, created_at, updated_at FROM item_watches ORDER BY rowid"
    ).fetchall()
    return [
        ItemWatch(int(r["id"]), r["shop"], r["sku"], int(r["max_price"]), r["created_at"], r["updated_at"])
        for r in rows
    ]


def remove_item_watch(conn: sqlite3.Connection, item_id: int) -> bool:
    """Удаляет цель и вместе с ней её состояние и ожидающие события доставки."""
    row = conn.execute(
        "SELECT shop, sku FROM item_watches WHERE rowid = ?", (int(item_id),)
    ).fetchone()
    if row is None:
        return False
    conn.execute("DELETE FROM item_watch_events WHERE watch_id = ?", (int(item_id),))
    conn.execute(
        "DELETE FROM item_watch_state WHERE shop = ? AND sku = ?",
        (row["shop"], row["sku"]),
    )
    conn.execute("DELETE FROM item_watches WHERE rowid = ?", (int(item_id),))
    return True


def create_item_watch_draft(
    conn: sqlite3.Connection,
    shop: str,
    sku: str,
    max_price: int,
    at: datetime | None = None,
    ttl: timedelta = timedelta(minutes=15),
) -> ItemWatchDraft:
    """Черновик с коротким случайным ID; заодно подчищает просроченные."""
    moment = at or now()
    conn.execute("DELETE FROM item_watch_drafts WHERE expires_at <= ?", (_iso(moment),))
    for _ in range(5):  # коллизия короткого ID крайне маловероятна, но не фатальна
        draft_id = secrets.token_hex(4)
        try:
            conn.execute(
                """INSERT INTO item_watch_drafts (id, shop, sku, max_price, created_at, expires_at)
                   VALUES (?,?,?,?,?,?)""",
                (draft_id, shop, sku, int(max_price), _iso(moment), _iso(moment + ttl)),
            )
            return ItemWatchDraft(draft_id, shop, sku, int(max_price), _iso(moment), _iso(moment + ttl))
        except sqlite3.IntegrityError:
            continue
    raise RuntimeError("не удалось выделить id черновика")


def get_item_watch_draft(conn: sqlite3.Connection, draft_id: str) -> ItemWatchDraft | None:
    row = conn.execute(
        "SELECT id, shop, sku, max_price, created_at, expires_at FROM item_watch_drafts WHERE id = ?",
        (draft_id,),
    ).fetchone()
    if row is None:
        return None
    return ItemWatchDraft(
        row["id"], row["shop"], row["sku"], int(row["max_price"]), row["created_at"], row["expires_at"]
    )


def delete_item_watch_draft(conn: sqlite3.Connection, draft_id: str) -> bool:
    cur = conn.execute("DELETE FROM item_watch_drafts WHERE id = ?", (draft_id,))
    return cur.rowcount > 0


# ============ Состояние и события доставки точных целей (задача 9) ============


@dataclass(frozen=True)
class ItemWatchState:
    """Обработанное состояние цели: версия среза, условие прошлого измерения."""

    shop: str
    sku: str
    version: str | None
    last_below: bool
    last_in_stock: bool | None


@dataclass(frozen=True)
class ItemWatchEvent:
    """Событие доставки; ключ уникальности — (watch_id, version, kind)."""

    watch_id: int
    version: str
    kind: str
    price: int
    title: str | None
    url: str | None
    created_at: str
    delivered_at: str | None


def get_item_watch_state(
    conn: sqlite3.Connection, shop: str, sku: str
) -> ItemWatchState | None:
    row = conn.execute(
        "SELECT shop, sku, version, last_below, last_in_stock FROM item_watch_state"
        " WHERE shop = ? AND sku = ?",
        (shop, sku),
    ).fetchone()
    if row is None:
        return None
    return ItemWatchState(
        row["shop"],
        row["sku"],
        row["version"],
        bool(row["last_below"]),
        None if row["last_in_stock"] is None else bool(row["last_in_stock"]),
    )


def set_item_watch_state(
    conn: sqlite3.Connection,
    shop: str,
    sku: str,
    version: str,
    last_below: bool,
    last_in_stock: bool,
) -> None:
    conn.execute(
        """INSERT INTO item_watch_state (shop, sku, version, last_below, last_in_stock)
           VALUES (?,?,?,?,?)
           ON CONFLICT(shop, sku) DO UPDATE SET version = excluded.version,
               last_below = excluded.last_below,
               last_in_stock = excluded.last_in_stock""",
        (shop, sku, version, int(last_below), int(bool(last_in_stock))),
    )


def get_item_watch(conn: sqlite3.Connection, watch_id: int) -> ItemWatch | None:
    row = conn.execute(
        "SELECT rowid AS id, shop, sku, max_price, created_at, updated_at"
        " FROM item_watches WHERE rowid = ?",
        (int(watch_id),),
    ).fetchone()
    if row is None:
        return None
    return ItemWatch(
        int(row["id"]),
        row["shop"],
        row["sku"],
        int(row["max_price"]),
        row["created_at"],
        row["updated_at"],
    )


def record_item_watch_event(
    conn: sqlite3.Connection,
    watch_id: int,
    version: str,
    kind: str,
    price: int,
    title: str | None = None,
    url: str | None = None,
    at: datetime | None = None,
) -> bool:
    """Создаёт ожидающее событие; False — ключ (watch_id, version, kind) уже есть."""
    cur = conn.execute(
        """INSERT OR IGNORE INTO item_watch_events
           (watch_id, version, kind, price, title, url, created_at, delivered_at)
           VALUES (?,?,?,?,?,?,?,NULL)""",
        (int(watch_id), version, kind, int(price), title, url, _iso(at or now())),
    )
    return cur.rowcount > 0


def pending_item_watch_events(conn: sqlite3.Connection) -> list[ItemWatchEvent]:
    rows = conn.execute(
        """SELECT watch_id, version, kind, price, title, url, created_at, delivered_at
           FROM item_watch_events WHERE delivered_at IS NULL
           ORDER BY created_at, watch_id, kind"""
    ).fetchall()
    return [
        ItemWatchEvent(
            int(r["watch_id"]),
            r["version"],
            r["kind"],
            int(r["price"]),
            r["title"],
            r["url"],
            r["created_at"],
            r["delivered_at"],
        )
        for r in rows
    ]


def mark_item_watch_events_delivered(
    conn: sqlite3.Connection, keys: list[tuple[int, str, str]], at: datetime | None = None
) -> None:
    """Подтверждает доставку после успешного ответа Telegram API."""
    conn.executemany(
        "UPDATE item_watch_events SET delivered_at = ?"
        " WHERE watch_id = ? AND version = ? AND kind = ? AND delivered_at IS NULL",
        [(_iso(at or now()), watch_id, version, kind) for watch_id, version, kind in keys],
    )


def delete_item_watch_events(conn: sqlite3.Connection, watch_id: int) -> int:
    return conn.execute(
        "DELETE FROM item_watch_events WHERE watch_id = ?", (int(watch_id),)
    ).rowcount


def confirm_item_watch_draft(
    conn: sqlite3.Connection, draft_id: str, at: datetime | None = None
) -> ItemWatch | None:
    """Транзакционно переносит черновик в цель: удаление черновика и upsert
    цели коммитятся вместе. None — черновика нет или он истёк (истёкшие
    удаляются); повторный вызов идемпотентен."""
    row = conn.execute(
        "SELECT shop, sku, max_price, expires_at FROM item_watch_drafts WHERE id = ?", (draft_id,)
    ).fetchone()
    if row is None:
        return None
    if _dt(row["expires_at"]) <= (at or now()):
        conn.execute("DELETE FROM item_watch_drafts WHERE id = ?", (draft_id,))
        return None
    watch = upsert_item_watch(conn, row["shop"], row["sku"], int(row["max_price"]), at=at)
    conn.execute("DELETE FROM item_watch_drafts WHERE id = ?", (draft_id,))
    return watch


def find_product(conn: sqlite3.Connection, shop: str, sku: str) -> Product | None:
    """Позиция локальной базы по точной паре (shop, sku); без отрезка цена 0."""
    row = conn.execute(
        """SELECT p.identity, p.shop, p.title, p.brand, p.category, p.url, p.grp, p.image,
                  p.mpn, p.rating, p.reviews_count, p.bonus, p.installment_months,
                  s.price, s.old_price, s.in_stock, s.stock_note
           FROM products p
           LEFT JOIN spans s ON s.id = (
               SELECT id FROM spans WHERE identity = p.identity
               ORDER BY last_seen DESC, id DESC LIMIT 1)
           WHERE p.identity = ?""",
        (f"{shop}:{sku}",),
    ).fetchone()
    if row is None:
        return None
    product = _product(row)
    if row["price"] is None:
        product = _dc_replace(product, price=0, old_price=None, in_stock=True, stock_note=None)
    return product


def search_products(conn: sqlite3.Connection, query: str, limit: int = 8) -> list[Product]:
    """Поиск актуальных позиций по всем словам запроса (регистронезависимо, включая кириллицу).

    Свежесть: товары, не виденные в последнем успешном обходе магазина,
    показываются с in_stock=False (не удаляются — история цены остаётся).
    """
    tokens = [tok for tok in query.casefold().split() if tok]
    if not tokens:
        return []
    rows = conn.execute(
        """SELECT p.identity, p.shop, p.title, p.brand, p.category, p.url, p.grp, p.image,
                  p.mpn, p.rating, p.reviews_count, p.bonus, p.installment_months,
                  s.price, s.old_price, s.in_stock, s.stock_note, s.last_seen
           FROM products p
           JOIN (
               SELECT identity, MAX(id) AS max_id
               FROM spans
               GROUP BY identity
           ) m ON m.identity = p.identity
           JOIN spans s ON s.id = m.max_id
           WHERE s.price > 0
           ORDER BY s.in_stock DESC, s.price ASC"""
    ).fetchall()
    # Кэш последних успешных обходов по магазинам (не делаем запрос на каждый товар).
    last_ok_cache: dict[str, str] = {}
    matched: list[Product] = []
    for row in rows:
        haystack = f"{row['title']} {row['brand'] or ''} {row['identity']} {row['mpn'] or ''}".casefold()
        if all(tok in haystack for tok in tokens):
            shop = row["shop"]
            if shop not in last_ok_cache:
                r = conn.execute(
                    "SELECT started_at FROM crawls WHERE shop = ? AND ok = 1 ORDER BY started_at DESC, id DESC LIMIT 1",
                    (shop,),
                ).fetchone()
                last_ok_cache[shop] = r["started_at"] if r else ""
            stale = bool(last_ok_cache[shop]) and row["last_seen"] < last_ok_cache[shop]
            p = _product(row)
            if stale and p.in_stock:
                p = _dc_replace(p, in_stock=False)
            matched.append(p)
            if len(matched) >= limit:
                break
    return matched


def export_prefs(conn: sqlite3.Connection) -> dict:
    """Публикуемый снимок пользовательских настроек (без токенов и chat_id)."""
    return {
        "muted": sorted(muted_groups(conn)),
        "watches": [
            {
                "id": w.id,
                "query": w.query,
                "max_price": w.max_price,
                "shop": w.shop,
                "created_at": w.created_at,
            }
            for w in list_watches(conn)
        ],
    }


def import_prefs(conn: sqlite3.Connection, payload: dict) -> None:
    """Применяет снимок настроек владельца (muted + watches) к облачной БД."""
    muted = [str(g) for g in (payload.get("muted") or []) if isinstance(g, str)]
    watches = payload.get("watches") or []
    conn.execute("DELETE FROM muted")
    if muted:
        conn.executemany("INSERT INTO muted (grp) VALUES (?)", [(g,) for g in muted])
    conn.execute("DELETE FROM watches")
    for w in watches:
        query = " ".join(str(w.get("query") or "").split())
        max_price = int(w.get("max_price") or 0)
        if not query or max_price <= 0:
            continue
        conn.execute(
            "INSERT INTO watches (query, max_price, shop, created_at) VALUES (?, ?, ?, ?)",
            (query, max_price, w.get("shop") or None, str(w.get("created_at") or _iso(now()))),
        )


def record_crawl(
    conn: sqlite3.Connection,
    shop: str,
    item_count: int,
    ok: bool,
    error: str | None = None,
    at: datetime | None = None,
) -> None:
    conn.execute(
        "INSERT INTO crawls (started_at, shop, item_count, ok, error) VALUES (?,?,?,?,?)",
        (_iso(at or now()), shop, item_count, int(ok), error),
    )


def previous_item_count(conn: sqlite3.Connection, shop: str) -> int | None:
    """Сколько позиций дал магазин в прошлый успешный обход."""
    row = conn.execute(
        """SELECT item_count FROM crawls WHERE shop = ? AND ok = 1 AND item_count > 0
           ORDER BY started_at DESC, id DESC LIMIT 1""",
        (shop,),
    ).fetchone()
    return row["item_count"] if row else None


def last_crawl_ok(conn: sqlite3.Connection, shop: str) -> bool | None:
    row = conn.execute(
        "SELECT ok FROM crawls WHERE shop = ? ORDER BY started_at DESC, id DESC LIMIT 1",
        (shop,),
    ).fetchone()
    return None if row is None else bool(row["ok"])


def last_successful_crawl(conn: sqlite3.Connection, shop: str) -> datetime | None:
    row = conn.execute(
        """SELECT started_at FROM crawls WHERE shop = ? AND ok = 1
           ORDER BY started_at DESC, id DESC LIMIT 1""",
        (shop,),
    ).fetchone()
    return _dt(row["started_at"]) if row else None


def purge_invalid_prices(conn: sqlite3.Connection) -> int:
    """Удаляет из `spans` строки с неположительной ценой; возвращает число строк.

    Нулевая цена — след битой карточки (sulpak отдавал data-price="0") или
    старого парсера: такая строка выглядит как снижение на 100% и искажает
    медианы, вердикты и графики. Идемпотентно: чистые базы не меняются.
    Быстрая проверка `EXISTS` не даёт платить за удаление на каждом обходе.
    """
    exists = conn.execute("SELECT 1 FROM spans WHERE price <= 0 LIMIT 1").fetchone()
    if exists is None:
        return 0
    removed = conn.execute("DELETE FROM spans WHERE price <= 0").rowcount
    log.warning("удалено отрезков с неположительной ценой: %d", removed)
    return removed


def prune(
    conn: sqlite3.Connection,
    days: int,
    at: datetime | None = None,
    long_retention_days: int = 365,
) -> int:
    """Удаляет историю старше окна; возвращает число удалённых отрезков.

    Перед удалением старые отрезки сворачиваются в `daily_prices`: дневные
    min/max переживают retention и доступны карточке до года. В дневную
    историю попадают только наблюдения в наличии с положительной ценой:
    снятый с продажи товар и битые цены ценой не считаются. Заодно prune
    вычищает отрезки с неположительной ценой: он идёт раз за обход, а экспорт
    и вердикты читают spans после него.
    """
    moment = at or now()
    since = _iso(moment - timedelta(days=days))
    # Агрегация строго ДО DELETE: после удаления восстанавливать min/max не из чего.
    # День — первый день отрезка (UTC), как и точка дневного графика.
    conn.execute(
        """INSERT INTO daily_prices (identity, day, min_price, max_price)
           SELECT identity, substr(first_seen, 1, 10), MIN(price), MAX(price)
           FROM spans
           WHERE last_seen < ? AND in_stock = 1 AND price > 0
           GROUP BY identity, substr(first_seen, 1, 10)
           ON CONFLICT(identity, day) DO UPDATE SET
               min_price = MIN(daily_prices.min_price, excluded.min_price),
               max_price = MAX(daily_prices.max_price, excluded.max_price)""",
        (since,),
    )
    cutoff_day = (moment.astimezone(UTC) - timedelta(days=long_retention_days)).date().isoformat()
    conn.execute("DELETE FROM daily_prices WHERE day < ?", (cutoff_day,))
    removed = conn.execute("DELETE FROM spans WHERE last_seen < ?", (since,)).rowcount
    removed += purge_invalid_prices(conn)
    conn.execute("DELETE FROM products WHERE last_seen < ?", (since,))
    conn.execute("DELETE FROM alerts WHERE identity NOT IN (SELECT identity FROM products)")
    conn.execute("DELETE FROM queue WHERE identity NOT IN (SELECT identity FROM products)")
    conn.execute("DELETE FROM crawls WHERE started_at < ?", (since,))
    return removed


def compact(path: Path | None = None) -> int:
    """VACUUM после retention; возвращает освободившиеся байты.

    Без него файл навсегда сохраняет размер своего пика. Отдельной функцией:
    VACUUM нельзя выполнить внутри транзакции `connect()`.
    """
    target = path or DB_PATH
    if not target.exists():
        return 0
    before = target.stat().st_size
    conn = sqlite3.connect(target, isolation_level=None)
    try:
        conn.execute("VACUUM")
    finally:
        conn.close()
    return max(before - target.stat().st_size, 0)
