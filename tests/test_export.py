import json
from datetime import UTC, datetime, timedelta

from conftest import T0, product, seed

from skidki import export, storage


def _export(conn, tmp_path):
    """Срез в tmp_path: тесты не должны писать в web/static/data."""
    out = tmp_path / "data"
    export.export_dashboard(conn, out)
    export.export_history(conn, out)
    return out


def _json(out, name):
    return json.loads((out / name).read_text(encoding="utf-8"))


def test_dashboard_lists_deals_and_shop_status(conn, tmp_path):
    cheap = product(50_000, sku="1", old_price=100_000)  # −50%
    shallow = product(90_000, sku="2", old_price=100_000)  # −10%, ниже порога
    seed(conn, cheap, hours=4)
    seed(conn, shallow, hours=4)

    data = _json(_export(conn, tmp_path), "latest.json")

    assert data["stats"]["total_deals"] == 1
    # IMP-01: avg_discount — только подтверждённые историей скидки. Здесь
    # история короткая (4 часа), fair_discount не подтверждён, поэтому в
    # среднюю заявленные −50% не попадают.
    assert data["stats"]["avg_discount"] == 0
    deal = data["deals"][0]
    assert deal["product"]["sku"] == "1"
    assert deal["drop_pct"] == 50
    assert deal["product"]["title"] == cheap.title
    # Дата первого появления — для сортировки по новизне на панели.
    assert deal["product"]["first_seen"].startswith("2026-09-01")


def test_dashboard_shop_status_marks_stale_and_broken(conn, tmp_path):
    storage.record_crawl(conn, "mechta", 1_000, True, None, T0)
    shops = {row["name"]: row for row in _json(_export(conn, tmp_path), "latest.json")["shops"]}

    # Обход был 5 суток назад (T0 фикстуры в прошлом) — магазин «устарел».
    assert shops["mechta"]["item_count"] == 1_000
    assert shops["mechta"]["status"] == "warning"
    # Обхода не было вовсе — «сломан».
    assert shops["evrika"]["status"] == "error"
    assert shops["evrika"]["item_count"] == 0


def test_history_keeps_points_and_stats(conn, tmp_path):
    # Окно истории = retention_days (35 суток): сеем внутри него, а не на T0.
    seed(conn, product(100_000, old_price=200_000), hours=24, start=datetime.now(UTC) - timedelta(days=2))
    row = _json(_export(conn, tmp_path), "history.json")["history"]["mechta:1"]

    assert row["min"] == row["median"] == 100_000
    assert row["points"][0]["price"] == 100_000
    assert row["points"][-1]["price"] == 100_000


def test_history_survives_price_change(conn, tmp_path):
    """Точки идут по отрезкам: график должен показать обе цены."""
    start = datetime.now(UTC) - timedelta(hours=5)
    storage.save_products(conn, [product(100_000, old_price=200_000)], start)
    storage.save_products(conn, [product(80_000, old_price=200_000)], start + timedelta(hours=2))

    row = _json(_export(conn, tmp_path), "history.json")["history"]["mechta:1"]
    prices = [point["price"] for point in row["points"]]

    assert prices[0] == 100_000 and prices[-1] == 80_000
    assert row["min"] == 80_000


def test_recent_prices_keep_exact_tail_despite_chart_downsampling(conn, tmp_path):
    prices = [100_000 - i * 100 for i in range(125)]
    start = datetime.now(UTC) - timedelta(hours=4)
    for i, price in enumerate(prices):
        storage.save_products(conn, [product(price, old_price=200_000)], start + timedelta(minutes=i))

    row = _json(_export(conn, tmp_path), "history.json")["history"]["mechta:1"]
    assert [point["price"] for point in row["recent_points"]] == prices[-6:]
    assert "T" in row["recent_points"][-1]["date"]
    assert len(row["points"]) < len(prices)


def test_recent_prices_do_not_pad_short_history(conn, tmp_path):
    seed(conn, product(50_000, old_price=100_000), hours=4, start=datetime.now(UTC) - timedelta(hours=6))
    row = _json(_export(conn, tmp_path), "history.json")["history"]["mechta:1"]
    assert len(row["recent_points"]) == 1
    assert row["recent_points"][0]["price"] == 50_000


def test_real_price_drop_reaches_dashboard_without_shop_discount(conn, tmp_path):
    """Цена упала по собственной истории, зачёркнутой цены нет — позиция всё
    равно на витрине с «обычной ценой» (раньше такие не попадали вовсе)."""
    start = datetime.now(UTC) - timedelta(days=6)
    seed(conn, product(300_000, sku="bork"), hours=24 * 5, start=start)
    storage.save_products(conn, [product(150_000, sku="bork")], start + timedelta(days=5, hours=2))
    seed(conn, product(99_000, sku="flat", old_price=199_000), hours=24 * 5, start=start)

    deals = {d["product"]["sku"]: d for d in _json(_export(conn, tmp_path), "latest.json")["deals"]}

    assert deals["bork"]["signal"] == "drop"
    assert deals["bork"]["drop_pct"] is None
    assert deals["bork"]["base_price"] == 300_000
    assert deals["bork"]["fair_discount"] == 50.0
    # Зачёркнутая −50% при цене, стоявшей все 5 дней, — честная скидка ноль.
    assert deals["flat"]["fair_discount"] == 0.0


def test_return_to_earlier_price_is_not_a_drop(conn, tmp_path):
    """115 000 → две недели 300 000 → снова 119 990: медиана 14 дней «видит»
    −59%, но цена лишь вернулась к прежней (живой случай 2026-10-29)."""
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    seed(conn, product(115_000, sku="vac"), hours=24 * 8, start=now - timedelta(days=28))
    seed(conn, product(300_000, sku="vac"), hours=24 * 13, start=now - timedelta(days=19))
    storage.save_products(conn, [product(119_990, sku="vac")], now - timedelta(hours=2))

    deals = {d["product"]["sku"]: d for d in _json(_export(conn, tmp_path), "latest.json")["deals"]}
    assert "vac" not in deals or not deals["vac"]["fair_discount"]
