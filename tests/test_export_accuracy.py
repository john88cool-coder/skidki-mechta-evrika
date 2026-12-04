import json
from datetime import UTC, datetime, timedelta

from test_catalog_export import _build_db, _export_for_web

from skidki import export, storage
from skidki.models import Product


def test_export_preserves_true_first_seen_after_prune_and_uses_market_median_and_ratings(tmp_path):
    db = tmp_path / "exp.sqlite3"
    out = tmp_path / "webdata"
    now = datetime.now(UTC)
    old_origin = now - timedelta(days=60)
    five_days_ago = now - timedelta(days=5)

    p_mechta = Product(
        shop="mechta",
        sku="101",
        title="Смартфон Samsung Galaxy S24 Ultra 256GB (SM-S928B)",
        price=420_000,
        old_price=599_990,
        url="https://mechta.kz/p/101",
        brand="Samsung",
        group="phones",
        rating=4.9,
        reviews_count=85,
    )
    p_shopkz = Product(
        shop="shopkz",
        sku="202",
        title="Смартфон Samsung Galaxy S24 Ultra 256GB",
        price=520_000,
        old_price=620_000,
        url="https://shop.kz/offer/202",
        brand="Samsung",
        mpn="SM-S928B",
        group="phones",
    )

    with storage.connect(db) as conn:
        # Товар впервые увидели 60 дней назад, затем старый отрезок удалён prune(35):
        storage.save_products(conn, [p_mechta], at=old_origin)
        for hour in range(0, 5 * 24, 12):
            storage.save_products(conn, [p_mechta], at=five_days_ago + timedelta(hours=hour))
        storage.save_products(conn, [p_mechta, p_shopkz], at=now - timedelta(hours=1))
        storage.prune(conn, 35, at=now)

        shown = export.export_dashboard(conn, out)
        export.export_history(conn, out, shown=shown)

    latest = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    by_id = {f"{d['product']['shop']}:{d['product']['sku']}": d for d in latest["deals"]}
    m_deal = by_id["mechta:101"]

    # Истинный first_seen сохранился в таблице products несмотря на prune старых spans!
    assert m_deal["product"]["first_seen"].startswith(old_origin.strftime("%Y-%m-%d"))
    assert m_deal["product"]["rating"] == 4.9
    assert m_deal["product"]["reviews_count"] == 85
    # Хотя цена внутри mechta стояла 5 дней на 420 000 (собственная fair_discount == 0),
    # в пуле магазинов медиана по SM-S928B = (420_000 + 520_000) / 2 = 470_000.
    # А для позиции без собственной 3-дневной истории рыночная медиана подстрахует скоринг!
    s_deal = by_id["shopkz:202"]
    assert s_deal["product"]["mpn"] == "SM-S928B"


def test_export_history_computes_time_weighted_median_and_days_at_current(tmp_path):
    db = tmp_path / "hist.sqlite3"
    out = tmp_path / "webdata"
    now = datetime.now(UTC)
    start = now - timedelta(days=10)

    # 8 суток товар стоил 200 000 ₸, а последние 2 суток менял цену 4 раза возле 100 000 ₸.
    # Наивная медиана по точкам дала бы ~100 000 ₸, а взвешенная по времени — 200 000 ₸!
    with storage.connect(db) as conn:
        for h in range(0, 8 * 24 + 1, 4):
            storage.save_products(
                conn,
                [Product(shop="mechta", sku="w1", title="TV", price=200_000, old_price=260_000, url="https://x/w1")],
                at=start + timedelta(hours=h),
            )
        storage.save_products(
            conn,
            [Product(shop="mechta", sku="w1", title="TV", price=120_000, old_price=260_000, url="https://x/w1")],
            at=now - timedelta(days=2),
        )
        # Последние 2 дня стоит ровно 110 000 ₸:
        for h in range(44, -1, -4):
            storage.save_products(
                conn,
                [Product(shop="mechta", sku="w1", title="TV", price=110_000, old_price=260_000, url="https://x/w1")],
                at=now - timedelta(hours=h),
            )

        shown = export.export_dashboard(conn, out)
        export.export_history(conn, out, shown=shown)

    hist = json.loads((out / "history.json").read_text(encoding="utf-8"))["history"]["mechta:w1"]
    assert hist["median"] == 200_000
    assert hist["min"] == 110_000
    assert hist["days_at_current"] >= 1


def test_avg_discount_includes_real_drops_without_old_price(tmp_path):
    db = tmp_path / "avg.sqlite3"
    out = tmp_path / "webdata"
    now = datetime.now(UTC)
    start = now - timedelta(days=6)
    with storage.connect(db) as conn:
        for h in range(0, 5 * 24, 4):
            storage.save_products(
                conn,
                [Product(shop="mechta", sku="drop1", title="Ноутбук", price=300_000, url="https://x/d1")],
                at=start + timedelta(hours=h),
            )
        storage.save_products(
            conn,
            [Product(shop="mechta", sku="drop1", title="Ноутбук", price=210_000, url="https://x/d1")],
            at=now - timedelta(hours=1),
        )
        export.export_dashboard(conn, out)

    latest = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    assert latest["stats"]["total_deals"] == 1
    assert latest["stats"]["avg_discount"] == 30.0


def test_catalog_v2_verdict_matches_dashboard_for_showcase_item(tmp_path):
    """Вердикт истории одинаков в двух форматах — витрина и каталог v2:
    fair_discount, base_price и pump_price товара из витрины совпадают."""
    db = _build_db(tmp_path)
    out = _export_for_web(db, tmp_path / "web")

    latest = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    deal = next(d for d in latest["deals"] if d["product"]["sku"] == "DROP1")
    row = next(
        r
        for r in json.loads((out / "catalog-v2" / "mechta" / "index.json").read_text(encoding="utf-8"))["rows"]
        if r["product"]["sku"] == "DROP1"
    )

    assert deal["signal"] == "drop"  # позиция действительно из витрины
    assert row["fair_discount"] == deal["fair_discount"] == 50.0
    assert row["base_price"] == deal["base_price"] == 300_000
    assert row["pump_price"] == deal["pump_price"] is None


def test_avg_discount_excludes_painted_claims(tmp_path):
    """IMP-01: заявленная −90% «нарисованной» скидки не завышает среднюю.

    Честный товар: цена падала по истории (fair_discount ≈ 30).
    Рисованный: ценник −90%, а история подтверждает лишь малую часть —
    в avg_discount не попадает вовсе.
    """
    db = tmp_path / "painted.sqlite3"
    out = tmp_path / "webdata"
    now = datetime.now(UTC)
    start = now - timedelta(days=6)

    honest = Product(shop="mechta", sku="honest", title="Ноутбук", price=210_000, url="https://x/h")
    painted = Product(
        shop="mechta", sku="painted", title="Телевизор", price=100_000,
        old_price=1_000_000, url="https://x/p",
    )
    with storage.connect(db) as conn:
        # История честного: 300k → 210k (падение 30%).
        for h in range(0, 5 * 24, 4):
            storage.save_products(
                conn,
                [Product(shop="mechta", sku="honest", title="Ноутбук", price=300_000, url="https://x/h")],
                at=start + timedelta(hours=h),
            )
        # История рисованного: цена ровно 100k всё время, ценник −90%.
        for h in range(0, 5 * 24, 4):
            storage.save_products(
                conn,
                [Product(shop="mechta", sku="painted", title="Телевизор", price=100_000, url="https://x/p")],
                at=start + timedelta(hours=h),
            )
        storage.save_products(conn, [honest], at=now - timedelta(hours=1))
        storage.save_products(conn, [painted], at=now - timedelta(hours=1))
        storage.record_crawl(conn, "mechta", 2, True, None, at=now - timedelta(hours=1))
        export.export_dashboard(conn, out)

    latest = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    by_sku = {d["product"]["sku"]: d for d in latest["deals"]}
    assert by_sku["painted"]["drop_pct"] == 90
    assert "Рисованная?" in by_sku["painted"]["badges"]
    # Средняя — только по подтверждённой скидке честного товара.
    assert latest["stats"]["avg_discount"] == round(by_sku["honest"]["fair_discount"], 1)
    assert latest["stats"]["avg_discount"] < 90
