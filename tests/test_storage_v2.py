import sqlite3
from datetime import datetime, timedelta, timezone

from skidki import storage as storage_mod
from skidki.models import Product
from skidki.storage import (
    connect,
    enqueue,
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
    )
    with connect(db) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        assert mode == "wal"
        save_products(conn, [item], at=t0)
        enqueue(conn, item.identity, item.price, '[{"signal": "скидка магазина", "base": 99990}]', at=t0)
        queued = take_queue(conn, since=t0 - timedelta(hours=1))

    assert len(queued) == 1
    got = queued[0].product
    assert got.image == "https://api.technodom.kz/f3/api/v1/images/gt4.webp"
    assert got.mpn == "Phoinix-B19L"
    assert got.rating == 4.95
    assert got.reviews_count == 77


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
    assert {"grp", "image", "mpn", "rating", "reviews_count"} <= cols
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
    assert {"idx_products_shop", "idx_spans_last_seen", "idx_products_mpn"} <= indexes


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
    assert {"idx_products_shop", "idx_spans_last_seen", "idx_products_mpn"} <= indexes
    assert fk == 1
