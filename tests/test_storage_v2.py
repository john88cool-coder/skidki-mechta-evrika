import sqlite3
from datetime import datetime, timedelta, timezone

from skidki import storage as storage_mod
from skidki.models import Product
from skidki.storage import (
    connect,
    daily_prices_for_shop,
    enqueue,
    find_product,
    price_drop_candidates,
    prune,
    purge_invalid_prices,
    save_products,
    take_queue,
)


def test_product_optional_metadata_fields_and_queue_roundtrip(tmp_path):
    db = tmp_path / "roundtrip.sqlite3"
    t0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    item = Product(
        shop="technodom",
        sku="273887",
        title="Смарт-часы Huawei Watch GT4",
        price=49_990,
        old_price=99_990,
        url="https://www.technodom.kz/p/watch-gt4",
        brand="HUAWEI",
        category="Смарт часы",
        group="phones",
        image="https://api.technodom.kz/f3/api/v1/images/gt4.webp",
        mpn="Phoinix-B19L",
        rating=4.95,
        reviews_count=77,
        bonus=5_000,
        installment_months=24,
    )
    with connect(db) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        assert mode == "wal"
        save_products(conn, [item], at=t0)
        found = find_product(conn, item.shop, item.sku)
        enqueue(conn, item.identity, item.price, '[{"signal": "скидка магазина", "base": 99990}]', at=t0)
        queued = take_queue(conn, since=t0 - timedelta(hours=1))

    assert found is not None
    assert (found.bonus, found.installment_months) == (5_000, 24)
    assert len(queued) == 1
    got = queued[0].product
    assert got.image == "https://api.technodom.kz/f3/api/v1/images/gt4.webp"
    assert got.mpn == "Phoinix-B19L"
    assert got.rating == 4.95
    assert got.reviews_count == 77
    assert (got.bonus, got.installment_months) == (5_000, 24)


def test_legacy_db_migrates_new_columns_and_watches_table(tmp_path):
    db = tmp_path / "legacy.sqlite3"
    raw = sqlite3.connect(db)
    raw.executescript(
        """
        CREATE TABLE products (
            identity TEXT PRIMARY KEY,
            shop TEXT NOT NULL,
            title TEXT NOT NULL,
            brand TEXT,
            category TEXT,
            url TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        """
    )
    raw.commit()
    raw.close()

    with connect(db) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"grp", "image", "mpn", "rating", "reviews_count", "bonus", "installment_months"} <= cols
    assert "watches" in tables


def test_price_drop_candidates_normalizes_non_utc_since(tmp_path):
    db = tmp_path / "tz.sqlite3"
    t0 = datetime(2026, 11, 10, 20, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 11, 10, 22, 0, tzinfo=timezone.utc)
    almaty = timezone(timedelta(hours=5))
    # 2026-11-10 21:00 UTC == 2026-11-11 02:00 +05:00.
    # Без _iso() строка "2026-11-11T02:00:00+05:00" лексикографически БОЛЬШЕ
    # "2026-11-10T20:00:00+00:00" и ошибочно отбрасывает пик в 20:00 UTC!
    since_local = datetime(2026, 11, 11, 0, 30, tzinfo=almaty)  # 19:30 UTC

    high = Product(shop="mechta", sku="1", title="TV", price=200_000, url="https://x/1")
    low = Product(shop="mechta", sku="1", title="TV", price=150_000, url="https://x/1")
    with connect(db) as conn:
        save_products(conn, [high], at=t0)
        save_products(conn, [low], at=t1)
        found = price_drop_candidates(conn, since=since_local, min_pct=15, min_price=10_000, limit=10)
    assert [p.identity for p in found] == ["mechta:1"]


# ==================== CRIT-05: неположительные цены ====================


def test_save_products_skips_non_positive_prices(tmp_path, caplog):
    """Нулевая цена не попадает в spans: она выглядит как скидка 100%."""
    db = tmp_path / "zero.sqlite3"
    t0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    good = Product(shop="sulpak", sku="1", title="Живая", price=150_000, url="https://x/1")
    zero = Product(shop="sulpak", sku="2", title="Нулевая", price=0, url="https://x/2")
    negative = Product(shop="sulpak", sku="3", title="Отрицательная", price=-100, url="https://x/3")
    with connect(db) as conn:
        assert save_products(conn, [good, zero, negative], at=t0) == 1
        rows = conn.execute("SELECT identity, price FROM spans ORDER BY identity").fetchall()
        assert [(r["identity"], r["price"]) for r in rows] == [("sulpak:1", 150_000)]
        products = conn.execute("SELECT identity FROM products").fetchall()
        assert [r["identity"] for r in products] == ["sulpak:1"]
    assert "пропущена позиция с ценой 0" in caplog.text


def test_save_products_all_invalid_returns_zero(tmp_path):
    db = tmp_path / "all_bad.sqlite3"
    bad = [Product(shop="sulpak", sku="1", title="A", price=0, url="https://x/1")]
    with connect(db) as conn:
        assert save_products(conn, bad) == 0
        assert conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0] == 0


def test_purge_invalid_prices_removes_only_broken_rows(tmp_path):
    db = tmp_path / "purge.sqlite3"
    t0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    with connect(db) as conn:
        save_products(conn, [Product(shop="mechta", sku="1", title="OK", price=100_000, url="https://x/1")], at=t0)
        # Обходим защиту save_products: так выглядят строки, попавшие в базу
        # до исправления парсера.
        for price in (0, -100):
            conn.execute(
                """INSERT INTO spans (identity, first_seen, last_seen, price, old_price, in_stock, stock_note)
                   VALUES (?,?,?,?,?,?,?)""",
                ("sulpak:bad", "2026-11-10T12:00:00+00:00", "2026-11-10T12:00:00+00:00", price, None, 1, None),
            )
        assert purge_invalid_prices(conn) == 2
        rows = conn.execute("SELECT identity, price FROM spans").fetchall()
        assert [(r["identity"], r["price"]) for r in rows] == [("mechta:1", 100_000)]
        # Идемпотентно: второй прогон ничего не удаляет.
        assert purge_invalid_prices(conn) == 0


def test_prune_purges_invalid_prices(tmp_path):
    """prune идёт раз за обход — заодно чистит битые строки из старых баз."""
    db = tmp_path / "prune.sqlite3"
    now_ = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    with connect(db) as conn:
        conn.execute(
            """INSERT INTO spans (identity, first_seen, last_seen, price, old_price, in_stock, stock_note)
               VALUES (?,?,?,?,?,?,?)""",
            ("sulpak:bad", "2026-11-10T12:00:00+00:00", "2026-11-10T12:00:00+00:00", 0, None, 1, None),
        )
        assert prune(conn, days=35, at=now_) == 1
        assert conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0] == 0


# ==================== QW-05: индексы и foreign_keys ====================


def test_connect_creates_query_indexes(tmp_path):
    db = tmp_path / "indexes.sqlite3"
    with connect(db) as conn:
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"idx_products_shop", "idx_spans_last_seen", "idx_products_mpn"} <= indexes
    assert "idx_daily_prices_day" in indexes
    assert "daily_prices" in tables


def test_indexes_and_foreign_keys_are_added_to_existing_db(tmp_path):
    """Индексы создаются и на уже существующей базе — не только на новой."""
    db = tmp_path / "old.sqlite3"
    raw = sqlite3.connect(db)
    raw.executescript(
        """
        CREATE TABLE products (
            identity TEXT PRIMARY KEY, shop TEXT NOT NULL, title TEXT NOT NULL,
            brand TEXT, category TEXT, url TEXT NOT NULL,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
        );
        CREATE TABLE spans (
            id INTEGER PRIMARY KEY, identity TEXT NOT NULL, first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL, price INTEGER NOT NULL, old_price INTEGER,
            in_stock INTEGER NOT NULL, stock_note TEXT
        );
        """
    )
    raw.commit()
    raw.close()
    # Сбрасываем кеш инициализации: connect() должен увидеть базу как чужую.
    storage_mod._INITIALIZED_DBS.clear()
    with connect(db) as conn:
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        # После ALTER старые базы принимают и читают новые поля.
        save_products(
            conn,
            [Product(shop="mechta", sku="old", title="Old", price=10_000, url="https://x/old",
                     bonus=700, installment_months=12)],
            at=datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc),
        )
        migrated = find_product(conn, "mechta", "old")
    assert {"idx_products_shop", "idx_spans_last_seen", "idx_products_mpn"} <= indexes
    assert fk == 1
    assert migrated is not None
    assert (migrated.bonus, migrated.installment_months) == (700, 12)


# ==================== OPP-09: долгосрочная дневная история ====================


def _insert_span(
    conn,
    identity: str,
    first_seen: str,
    last_seen: str,
    price: int,
    *,
    in_stock: int = 1,
) -> None:
    conn.execute(
        """INSERT INTO spans (identity, first_seen, last_seen, price, old_price, in_stock, stock_note)
           VALUES (?,?,?,?,?,?,?)""",
        (identity, first_seen, last_seen, price, None, in_stock, None),
    )


def test_prune_aggregates_removed_stock_spans_into_daily_prices(tmp_path):
    """Перед удалением старые отрезки в наличии дают дневные MIN/MAX.

    Снятые с продажи и битые цены в дневную историю не попадают; свежий
    отрезок не агрегируется, пока не выйдет из окна.
    """
    db = tmp_path / "daily.sqlite3"
    now_ = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    with connect(db) as conn:
        _insert_span(conn, "mechta:1", "2026-09-01T02:00:00+00:00", "2026-09-01T05:00:00+00:00", 100_000)
        _insert_span(conn, "mechta:1", "2026-09-01T08:00:00+00:00", "2026-09-01T10:00:00+00:00", 90_000)
        _insert_span(conn, "mechta:1", "2026-09-02T02:00:00+00:00", "2026-09-02T05:00:00+00:00", 80_000)
        _insert_span(conn, "mechta:1", "2026-09-01T02:00:00+00:00", "2026-09-01T05:00:00+00:00", 50_000, in_stock=0)
        _insert_span(conn, "mechta:1", "2026-09-01T02:00:00+00:00", "2026-09-01T05:00:00+00:00", 0)
        _insert_span(conn, "mechta:1", "2026-11-20T02:00:00+00:00", "2026-11-20T05:00:00+00:00", 70_000)

        assert prune(conn, days=35, at=now_) == 5
        rows = [
            tuple(row)
            for row in conn.execute(
                "SELECT identity, day, min_price, max_price FROM daily_prices ORDER BY identity, day"
            )
        ]
    assert rows == [
        ("mechta:1", "2026-09-01", 90_000, 100_000),
        ("mechta:1", "2026-09-02", 80_000, 80_000),
    ]

    # Идемпотентно: повторный prune ничего не добавляет и не меняет.
    with connect(db) as conn:
        assert prune(conn, days=35, at=now_) == 0
        again = [
            tuple(row)
            for row in conn.execute(
                "SELECT identity, day, min_price, max_price FROM daily_prices ORDER BY identity, day"
            )
        ]
    assert again == rows


def test_prune_upserts_daily_min_max_and_drops_rows_older_than_year(tmp_path):
    """ON CONFLICT обновляет MIN/MAX при повторной агрегации того же дня;
    дневные строки старше long_retention_days удаляются."""
    db = tmp_path / "daily_upsert.sqlite3"
    now_ = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO daily_prices (identity, day, min_price, max_price) VALUES (?,?,?,?)",
            ("mechta:1", "2024-01-01", 5_000, 6_000),
        )
        _insert_span(conn, "mechta:1", "2026-09-01T02:00:00+00:00", "2026-09-01T05:00:00+00:00", 100_000)
        prune(conn, days=35, at=now_)
        # Второй старый отрезок того же дня: min/max должны расшириться.
        _insert_span(conn, "mechta:1", "2026-09-01T08:00:00+00:00", "2026-09-01T09:00:00+00:00", 80_000)
        _insert_span(conn, "mechta:1", "2026-09-01T10:00:00+00:00", "2026-09-01T11:00:00+00:00", 120_000)
        prune(conn, days=35, at=now_)

        row = conn.execute(
            "SELECT min_price, max_price FROM daily_prices WHERE identity = ? AND day = ?",
            ("mechta:1", "2026-09-01"),
        ).fetchone()
        old = conn.execute(
            "SELECT COUNT(*) FROM daily_prices WHERE day < ?",
            ((now_ - timedelta(days=365)).date().isoformat(),),
        ).fetchone()[0]
    assert (row["min_price"], row["max_price"]) == (80_000, 120_000)
    assert old == 0


def test_daily_prices_for_shop_returns_sorted_rows_only_for_shop(tmp_path):
    """Хелпер отдаёт только свой магазин, сортирует по дню и фильтрует since_day."""
    db = tmp_path / "daily_shop.sqlite3"
    rows = [
        ("mechta:1", "2026-09-02", 80_000, 90_000),
        ("mechta:1", "2026-09-01", 90_000, 100_000),  # нарочно не по порядку
        ("mechta:2", "2026-09-03", 50_000, 60_000),
        ("shopkz:1", "2026-09-01", 10_000, 20_000),
        ("mechta:1", "2023-01-01", 1_000, 2_000),  # старше since_day
    ]
    with connect(db) as conn:
        conn.executemany(
            "INSERT INTO daily_prices (identity, day, min_price, max_price) VALUES (?,?,?,?)",
            rows,
        )
        got = daily_prices_for_shop(conn, "mechta", "2026-09-01")
    assert got == {
        "mechta:1": [
            ("2026-09-01", 90_000, 100_000),
            ("2026-09-02", 80_000, 90_000),
        ],
        "mechta:2": [("2026-09-03", 50_000, 60_000)],
    }
