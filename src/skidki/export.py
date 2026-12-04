"""Экспорт данных из SQLite в JSON для веб-панели skidki-dashboard.

Панель статична (GitHub Pages): бэкенда нет, поэтому обход после каждой
итерации выгружает срез данных в `web/static/data`, а workflow публикует его
в ветку gh-pages рядом со сборкой фронтенда.
"""

from __future__ import annotations

import json
import os
import sqlite3
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from statistics import median
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from .config import ROOT, Thresholds
from .evaluate import coverage_days, honest_baseline, returned_to_earlier, weighted_median
from .matching import marketplace_medians
from .models import Product
from .scoring import score_product
from .storage import (
    _SQL_CHUNK,
    Span,
    active_catalog_products,
    connect,
    current_deals,
    first_seen_map,
    histories_for_identities,
    history as spans_history,
    last_successful_crawl,
    previous_item_count,
    price_drop_candidates,
)

# Только включённые парсеры: каркасы (kaspi, wb, ozon, satu, dns) висели на
# панели красными «ошибками», хотя их никто не обходит.
from .parsers import REGISTRY  # noqa: E402

SHOPS = tuple(REGISTRY)

# Куда пишется срез: SvelteKit копирует static/ в сборку как есть.
# В CI пакет установлен в site-packages, там ROOT — не репозиторий, поэтому
# путь можно переопределить переменной SKIDKI_WEB_DATA (задаёт crawl.yml).
WEB_DATA = Path(os.environ.get("SKIDKI_WEB_DATA") or ROOT / "web" / "static" / "data")

# Порог для топа панели: мягче сигналов владельца (rules.toml — от 20% и
# 20 000 ₸), иначе панель почти пуста. Скидки ≤ 90% — ошибки цены, отсекаем.
DASHBOARD_MIN_PCT = 15
DASHBOARD_MIN_PRICE = 10_000
DASHBOARD_MAX_PCT = 90.0
DASHBOARD_LIMIT = 50  # на магазин
# Всего в срезе: 50 на всю панель отдавали топ одному магазину (mechta — 34 из
# 50 с её «−80%»), shop.kz и Алсер не попадали вовсе.
DASHBOARD_TOTAL = 150
DASHBOARD_PER_SHOP_MIN = 10
# Лента «реальных снижений»: цена ниже собственной медианы за 14 дней,
# независимо от того, рисует ли магазин зачёркнутую цену. На живых данных
# 2026-09-23 147 из 150 «скидок» витрины оказались обычной ценой, а в одной
# только Мечте 399 позиций реально подешевели на 10%+ — и на сайт не попадали.
REAL_DROP_PREFILTER_PCT = 8
REAL_DROP_PER_SHOP = 40
REAL_DROP_TOTAL = 150


def _first_seen(conn: sqlite3.Connection, identity: str) -> str | None:
    """Когда позиция впервые появилась в мониторинге (переживает prune spans)."""
    row = conn.execute(
        "SELECT first_seen FROM products WHERE identity = ?", (identity,)
    ).fetchone()
    if row and row[0]:
        return row[0]
    fallback = conn.execute(
        "SELECT MIN(first_seen) FROM spans WHERE identity = ?", (identity,)
    ).fetchone()
    return fallback[0] if fallback and fallback[0] else None


def _first_seen_map(conn: sqlite3.Connection, identities: Iterable[str]) -> dict[str, str]:
    """`first_seen` всех позиций пакетно — вместо `_first_seen` на каждый товар.

    Сначала products (там дата переживает prune), затем для отсутствующих —
    MIN(first_seen) по spans, как в одиночном варианте.
    """
    ids = list(dict.fromkeys(identities))
    found = first_seen_map(conn, ids)
    missing = [identity for identity in ids if identity not in found]
    for offset in range(0, len(missing), _SQL_CHUNK):
        chunk = missing[offset : offset + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT identity, MIN(first_seen) AS first_seen FROM spans
                WHERE identity IN ({placeholders}) GROUP BY identity""",
            chunk,
        ).fetchall()
        for row in rows:
            if row["first_seen"]:
                found[row["identity"]] = row["first_seen"]
    return found


def _preload_history(
    conn: sqlite3.Connection, identities: Iterable[str], at: datetime
) -> dict[str, tuple[list[Span], datetime | None]]:
    """Окно вердикта и последнее наблюдение — пакетно на весь выпуск.

    Возвращает identity -> (отрезки low_window_days, last_seen последнего
    отрезка). Раньше это был `spans_history` плюс отдельный SELECT на каждый
    товар; здесь — один запрос на пачку в _SQL_CHUNK позиций.

    Позиции без отрезков в окне retention добираются отдельной пачкой по
    MAX(last_seen) без ограничения срока — ровно как прежний одиночный
    fallback (последнее наблюдение могло остаться за окном).
    """
    th = Thresholds()
    low_since = at - timedelta(days=th.low_window_days)
    ids = list(dict.fromkeys(identities))
    spans = histories_for_identities(conn, ids, at - timedelta(days=th.retention_days))
    out: dict[str, tuple[list[Span], datetime | None]] = {
        identity: (
            [span for span in rows if span.last_seen >= low_since],
            rows[-1].last_seen if rows else None,
        )
        for identity, rows in spans.items()
    }
    missing = [identity for identity in ids if identity not in out]
    for offset in range(0, len(missing), _SQL_CHUNK):
        chunk = missing[offset : offset + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT identity, MAX(last_seen) AS last_seen FROM spans
                WHERE identity IN ({placeholders}) GROUP BY identity""",
            chunk,
        ).fetchall()
        for row in rows:
            if row["last_seen"]:
                moment = datetime.fromisoformat(str(row["last_seen"]).replace("Z", "+00:00"))
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=UTC)
                out[row["identity"]] = ([], moment)
    return out


def _product_to_dict(p: Product, first_seen: str | None = None) -> dict:
    return {
        "shop": p.shop,
        "sku": p.sku,
        "title": p.title,
        "price": p.price,
        "old_price": p.old_price,
        "url": p.url,
        "brand": p.brand.strip() if p.brand and p.brand.strip() else None,
        "category": p.category,
        "group": p.group,
        "in_stock": p.in_stock,
        # «на витрине»/«осталось мало»: парсеры это собирают, панель показывает.
        "stock_note": p.stock_note,
        "discount_pct": p.shop_discount_pct,
        "image": p.image,
        "mpn": p.mpn,
        "rating": p.rating,
        "reviews_count": p.reviews_count,
        # OPP-01: бонусы в тенге и срок рассрочки 0-0-N; null — магазин не отдал.
        "bonus": p.bonus,
        "installment_months": p.installment_months,
        "first_seen": first_seen,
    }


def fair_reference_from_spans(
    product: Product,
    window: list[Span],
    at: datetime,
    thresholds: Thresholds,
    *,
    last_seen: datetime | None = None,
) -> tuple[float | None, int | None, float | None, int | None]:
    """Чистый расчёт вердикта истории от готовых отрезков: без SQL.

    window — отрезки позиции не короче low_window_days; last_seen — последняя
    метка времени позиции для случая, когда окно не задевает ни одного
    отрезка (пакетный экспорт берёт её из общей истории, старый путь читает
    из базы). Возвращает (fair_discount, reference, age_hours, pump_price):
    reference — честная база (evaluate.honest_baseline); pump_price — цена,
    до которой товар поднимали перед скидкой (None, если накрутки не было).
    """
    trend_since = at - timedelta(days=thresholds.trend_window_days)
    all_spans = [s for s in window if s.last_seen >= trend_since]
    age_h: float | None = None
    if all_spans:
        age_h = max(0.0, (at - all_spans[-1].last_seen).total_seconds() / 3600.0)
    elif last_seen is not None:
        age_h = max(0.0, (at - last_seen).total_seconds() / 3600.0)

    spans = [s for s in all_spans if s.in_stock]
    baseline = honest_baseline(window, at, thresholds)
    ref = baseline.reference
    if not ref or coverage_days(spans, at) < thresholds.min_history_days:
        return None, None, age_h, None
    drop = (ref - product.price) / ref * 100
    earlier = [s for s in window if s.last_seen < trend_since]
    if returned_to_earlier(earlier, product.price):
        # Цена вернулась к прежнему уровню после временного подъёма — не скидка.
        return 0.0, ref, age_h, None
    if drop < thresholds.drop_pct or ref - product.price < thresholds.min_drop_tenge:
        # История есть, а падения нет: честная скидка — ноль, а не «неизвестно».
        return 0.0, ref, age_h, None
    return round(drop, 1), ref, age_h, baseline.pump_price


def _fair_reference_and_age(
    conn: sqlite3.Connection,
    product: Product,
    at: datetime,
    preloaded: tuple[list[Span], datetime | None] | None = None,
) -> tuple[float | None, int | None, float | None, int | None]:
    """(fair_discount, reference, age_hours, pump_price) по истории позиции.

    `preloaded` — окно и последнее наблюдение из `_preload_history`: в
    пакетном экспорте запросов на товар нет.
    """
    th = Thresholds()
    trend_since = at - timedelta(days=th.trend_window_days)
    if preloaded is not None:
        window, last_seen = preloaded
    else:
        window = spans_history(conn, product.identity, at - timedelta(days=th.low_window_days))
        last_seen = None
        if not any(s.last_seen >= trend_since for s in window):
            # Окно пусто: возраст позиции — по последнему отрезку из базы.
            last = conn.execute(
                "SELECT last_seen FROM spans WHERE identity = ? ORDER BY last_seen DESC, id DESC LIMIT 1",
                (product.identity,),
            ).fetchone()
            if last and last[0]:
                dt = datetime.fromisoformat(str(last[0]).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                last_seen = dt
    return fair_reference_from_spans(product, window, at, th, last_seen=last_seen)


def _deal_dict(
    conn: sqlite3.Connection,
    product: Product,
    now: datetime,
    signal: str,
    *,
    first_seen: str | None = None,
    market_median: int | None = None,
    history: tuple[list[Span], datetime | None] | None = None,
    first_seen_resolved: bool = False,
) -> dict:
    """Позиция витрины: заявленная скидка магазина + вердикт собственной истории и рынка."""
    fair, ref, age_h, pump_price = _fair_reference_and_age(conn, product, now, history)
    sc = score_product(
        product,
        fair_discount=fair,
        marketplace_median=market_median,
        rating=product.rating,
        reviews_count=product.reviews_count,
        age_hours=age_h,
    )
    # В пакетном проходе отсутствие записи — валидный результат (нет ни в
    # products, ни в spans), поэтому fallback на одиночный SELECT отключён.
    resolved_first = (
        first_seen if first_seen_resolved or first_seen is not None
        else _first_seen(conn, product.identity)
    )
    return {
        "product": _product_to_dict(product, resolved_first),
        "signal": signal,
        "drop_pct": product.shop_discount_pct,
        "fair_discount": fair,
        # Обычная цена — честная база evaluate.honest_baseline (для «обычно X ₸»).
        "base_price": ref,
        # Накрутка: до этой цены товар поднимали перед скидкой (иначе None).
        "pump_price": pump_price,
        "value_score": sc.value_score,
        "is_pick": sc.is_pick,
        "badges": list(sc.badges),
        "inflated_gap": sc.inflated_gap,
    }


def _shop_label(shop: str) -> str:
    labels = {
        "mechta": "Мечта",
        "evrika": "Эврика",
        "shopkz": "Shop.kz",
        "sulpak": "Сулпак",
        "technodom": "Технодом",
        "alser": "Алсер",
        "kaspi": "Kaspi",
        "wb": "Wildberries",
        "ozon": "Ozon",
        "satu": "Satu.kz",
        "dns": "DNS",
    }
    return labels.get(shop, shop)


def _selected_shops(shops: Sequence[str] | None) -> tuple[str, ...]:
    """Магазины выпуска в стабильном порядке SHOPS; None — все.

    Домашний ПК публикует только те сети, которые реально обходит
    (publish_local): разовый локальный обход чужих магазинов оставлял в
    data/local/ 4-дневный срез, перекрывавший свежее облако (CRIT-01).
    """
    if shops is None:
        return SHOPS
    wanted = set(shops)
    return tuple(shop for shop in SHOPS if shop in wanted)


def _dashboard_payload(
    conn: sqlite3.Connection, *, shops: Sequence[str] | None = None
) -> tuple[dict, list[Product]]:
    """Данные витрины и позиции для истории — без записи на диск.

    Вынесено из export_dashboard, чтобы один расчёт обслуживал и latest.json,
    и RSS-фид: второй проход по базе ради deals.xml не нужен.
    """
    selected = _selected_shops(shops)

    # Порог «давно не было обхода»: расписание — раз в 2 часа.
    now = datetime.now(UTC)
    stale_after = timedelta(hours=6)

    # Рыночные медианы по активному каталогу: скоринг видит кросс-магазинный контекст.
    market_medians = marketplace_medians(active_catalog_products(conn))

    deals = []
    picked: dict[str, Product] = {}
    candidates: list[Product] = []
    for shop in selected:
        candidates.extend(
            current_deals(
                conn,
                DASHBOARD_MIN_PCT,
                DASHBOARD_MIN_PRICE,
                DASHBOARD_MAX_PCT,
                DASHBOARD_LIMIT,
                shop,
            )
        )
    # Пакетная подгрузка вместо запроса на товар (IMP-02): окно вердикта,
    # последнее наблюдение и first_seen — один запрос на пачку позиций.
    fmap = _first_seen_map(conn, (p.identity for p in candidates))
    history = _preload_history(conn, (p.identity for p in candidates), now)
    for product in candidates:
        picked[product.identity] = product
        deals.append(
            _deal_dict(
                conn,
                product,
                now,
                "deal",
                first_seen=fmap.get(product.identity),
                first_seen_resolved=True,
                market_median=market_medians.get(product.identity),
                history=history.get(product.identity),
            )
        )
    # Подозрительные («Рисованная?») — в конец: витрина обещает скидки,
    # проверенные историей, а не самые большие зачёркнутые цены.
    rank = lambda deal: ("Рисованная?" in deal["badges"], -(deal["drop_pct"] or 0))  # noqa: E731
    deals.sort(key=rank)
    # Каждому магазину — минимум DASHBOARD_PER_SHOP_MIN мест, иначе магазины
    # со скромными, но честными скидками (Алсер: до −48%) вытеснялись целиком.
    guaranteed: list[dict] = []
    for shop in selected:
        guaranteed += [d for d in deals if d["product"]["shop"] == shop][:DASHBOARD_PER_SHOP_MIN]
    taken = {id(d) for d in guaranteed}
    rest = [d for d in deals if id(d) not in taken]
    deals = sorted([*guaranteed, *rest[: max(0, DASHBOARD_TOTAL - len(guaranteed))]], key=rank)
    shown_ids = {f'{d["product"]["shop"]}:{d["product"]["sku"]}' for d in deals}
    picked = {identity: product for identity, product in picked.items() if identity in shown_ids}

    # Реальные снижения по собственной истории — независимо от зачёркнутой цены.
    real: list[dict] = []
    since = now - timedelta(days=Thresholds().trend_window_days)
    # Сначала собираем кандидатов всех магазинов, затем один раз грузим их
    # историю и first_seen пачками.
    real_products: list[Product] = []
    for shop in selected:
        for product in price_drop_candidates(
            conn, since, REAL_DROP_PREFILTER_PCT, DASHBOARD_MIN_PRICE, REAL_DROP_PER_SHOP * 3, shop
        ):
            if product.identity not in shown_ids:
                real_products.append(product)
    real_first = _first_seen_map(conn, (p.identity for p in real_products))
    real_history = _preload_history(conn, (p.identity for p in real_products), now)
    for shop in selected:
        per_shop: list[dict] = []
        for product in real_products:
            if product.shop != shop:
                continue
            deal = _deal_dict(
                conn,
                product,
                now,
                "drop",
                first_seen=real_first.get(product.identity),
                first_seen_resolved=True,
                market_median=market_medians.get(product.identity),
                history=real_history.get(product.identity),
            )
            if (deal["fair_discount"] or 0) >= Thresholds().drop_pct:
                per_shop.append(deal)
                picked[product.identity] = product
        per_shop.sort(key=lambda d: -(d["fair_discount"] or 0))
        real += per_shop[:REAL_DROP_PER_SHOP]
    real.sort(key=lambda d: -(d["fair_discount"] or 0))
    real = real[:REAL_DROP_TOTAL]
    real_ids = {f'{d["product"]["shop"]}:{d["product"]["sku"]}' for d in real}
    picked = {i: p for i, p in picked.items() if i in shown_ids or i in real_ids}
    deals = [*deals, *real]

    shops: list[dict] = []
    for shop in selected:
        last = last_successful_crawl(conn, shop)
        count = previous_item_count(conn, shop) or 0

        if last is None:
            status = "error"
        elif now - last > stale_after:
            status = "warning"
        else:
            status = "ok"

        shops.append(
            {
                "name": shop,
                "label": _shop_label(shop),
                "last_crawl": last.isoformat() if last else None,
                "item_count": count,
                "status": status,
            }
        )

    # Статистика
    total_products = sum(s["item_count"] for s in shops)
    total_deals = len(deals)
    # IMP-01: средняя скидка — только по подтверждённым историей. Заявленный
    # drop_pct «нарисованных» скидок (бейдж «Рисованная?») её завышал: товар
    # с ценником −80% и реальной скидкой −5% тянул медиану вверх.
    effective_discounts = [
        float(d["fair_discount"])
        for d in deals
        if (d.get("fair_discount") or 0) > 0
        and "Рисованная?" not in (d.get("badges") or [])
    ]
    avg_discount = median(effective_discounts) if effective_discounts else 0.0

    data = {
        "updated_at": now.isoformat(),
        "deals": deals,
        "shops": shops,
        "stats": {
            "total_products": total_products,
            "total_deals": total_deals,
            "avg_discount": round(avg_discount, 1),
        },
    }

    # Позиции витрины — для истории: у каждой карточки должен быть график.
    shown = [
        picked[identity]
        for deal in deals
        if (identity := f'{deal["product"]["shop"]}:{deal["product"]["sku"]}') in picked
    ]
    return data, shown


def _write_latest(out_dir: Path, data: dict) -> None:
    with open(out_dir / "latest.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def export_dashboard(
    conn: sqlite3.Connection, out_dir: Path, *, shops: Sequence[str] | None = None
) -> list[Product]:
    """Главный JSON: топ-скидки по выбранным магазинам и состояние обходов."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data, shown = _dashboard_payload(conn, shops=shops)
    _write_latest(out_dir, data)
    return shown


def export_history(
    conn: sqlite3.Connection,
    out_dir: Path,
    limit: int = 300,
    shown: list[Product] | None = None,
    *,
    shops: Sequence[str] | None = None,
) -> None:
    """История цен одним файлом — только по самым интересным позициям.

    Раньше история лежала тысячью мелких JSON (по файлу на товар): ~10 тыс.
    файлов и ~5,6 МБ на каждые два часа — дорого для git и gh-pages.
    Поэтому берём `limit` позиций с самой глубокой скидкой и кладём всё в
    history.json (ключ — identity). Фронтенд грузит файл один раз и кэширует.
    """
    deals = []
    for shop in _selected_shops(shops):
        deals.extend(current_deals(conn, min_pct=15, min_price=10000, max_pct=90, limit=limit, shop=shop))
    deals.sort(key=lambda p: p.shop_discount_pct or 0, reverse=True)
    # Сначала — позиции витрины (их карточкам история нужна обязательно),
    # затем — самые глубокие скидки до лимита.
    if shown:
        seen = {p.identity for p in shown}
        deals = [*shown, *(p for p in deals if p.identity not in seen)]

    history: dict[str, dict] = {}
    now = datetime.now(UTC)
    th = Thresholds()
    window_since = now - timedelta(days=th.retention_days)
    since = window_since.isoformat(timespec="seconds")

    # IMP-02: отрезки всех позиций — пачками по _SQL_CHUNK вместо запроса
    # на товар. Строки берём как есть (без разбора в Span): даты графика —
    # те же байты из базы, что и раньше.
    wanted = deals[:limit]
    spans_by_identity: dict[str, list[sqlite3.Row]] = {}
    for offset in range(0, len(wanted), _SQL_CHUNK):
        chunk = [product.identity for product in wanted[offset : offset + _SQL_CHUNK]]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT first_seen, price, old_price, last_seen, identity FROM spans
                WHERE identity IN ({placeholders}) AND in_stock = 1 AND last_seen >= ?
                ORDER BY identity, first_seen""",
            (*chunk, since),
        ).fetchall()
        for row in rows:
            spans_by_identity.setdefault(row["identity"], []).append(row)

    for product in wanted:
        rows = spans_by_identity.get(product.identity, [])
        if not rows:
            continue

        step = max(1, len(rows) // 60)  # не больше ~60 точек на график
        points = [
            {"date": row[0][:10], "price": row[1], "old_price": row[2]}
            for row in rows[::step]
        ]
        # Последнее наблюдение — обязательно: график должен кончаться текущей ценой.
        if points and points[-1]["price"] != product.price:
            points.append({"date": rows[-1][0][:10], "price": product.price, "old_price": None})
        # Конец последнего отрезка: цена, державшаяся 10 дней, — линия, а не точка.
        last_seen = rows[-1][3][:10]
        if points and points[-1]["date"] != last_seen:
            points.append(
                {
                    "date": last_seen,
                    "price": points[-1]["price"],
                    "old_price": points[-1]["old_price"],
                }
            )

        span_objs = [
            Span(
                first_seen=datetime.fromisoformat(str(r[0]).replace("Z", "+00:00")),
                last_seen=datetime.fromisoformat(str(r[3]).replace("Z", "+00:00")),
                price=int(r[1]),
                in_stock=True,
                old_price=int(r[2]) if r[2] is not None else None,
            )
            for r in rows
        ]
        w_med = weighted_median(span_objs, window_since, now)
        all_prices = [int(r[1]) for r in rows] + [product.price]

        # Сколько дней подряд держится текущая цена в хвосте отрезков:
        streak_start = span_objs[-1].last_seen
        current_price = span_objs[-1].price
        for sp in reversed(span_objs):
            if sp.price != current_price:
                break
            streak_start = sp.first_seen
        days_at_current = max(
            0, int((span_objs[-1].last_seen - streak_start).total_seconds() // 86_400)
        )

        history[product.identity] = {
            "points": points,
            # Five visible observations plus their preceding baseline. Never
            # downsample this tail: card percentages compare adjacent prices.
            "recent_points": [
                {"date": row[0], "price": row[1], "old_price": row[2]}
                for row in rows[-6:]
            ],
            "min": min(all_prices),
            "median": w_med if w_med is not None else sorted(all_prices)[len(all_prices) // 2],
            "days_at_current": days_at_current,
        }

    with open(out_dir / "history.json", "w", encoding="utf-8") as f:
        json.dump({"updated_at": datetime.now(UTC).isoformat(timespec="seconds"), "history": history}, f, ensure_ascii=False)


DEFAULT_SITE_URL = "https://john88cool-coder.github.io/skidki-mechta-evrika/"
RSS_LIMIT = 50


def _tenge(amount: int | float | None) -> str:
    """Цена в формате «450 000 ₸» — без внешних зависимостей."""
    if amount is None:
        return "—"
    return f"{int(round(amount)):,}".replace(",", " ") + " ₸"


def _confirmed_deals(deals: list[dict]) -> list[dict]:
    """Только подтверждённые историей скидки: fair_discount > 0 и не «Рисованная?».

    То же правило, что у avg_discount: RSS обещает «реальные снижения», значит
    заявленный ценник без подтверждения в него не попадает.
    """
    return [
        deal
        for deal in deals
        if (deal.get("fair_discount") or 0) > 0
        and "Рисованная?" not in (deal.get("badges") or [])
    ]


def export_rss(
    out_dir: Path,
    deals: list[dict],
    *,
    site_url: str = DEFAULT_SITE_URL,
) -> Path:
    """RSS 2.0 самых сильных подтверждённых снижений → data/deals.xml.

    Публичный канал для читалок: до RSS_LIMIT позиций, отсортированных по
    честной скидке. XML собирает ElementTree — он экранирует &, <, > и
    кавычки сам, поэтому названия товаров с «&» не ломают документ.
    Ссылка ведёт на карточку панели, guid — стабильный shop:sku.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    base = site_url if site_url.endswith("/") else site_url + "/"

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "skidki — реальные снижения цен в Казахстане"
    ET.SubElement(channel, "link").text = base
    ET.SubElement(channel, "description").text = (
        "Подтверждённые историей снижения цен в магазинах Казахстана. "
        "Обновляется после каждого обхода."
    )
    ET.SubElement(channel, "language").text = "ru-kz"

    for deal in sorted(_confirmed_deals(deals), key=lambda d: float(d["fair_discount"]), reverse=True)[:RSS_LIMIT]:
        product = deal["product"]
        fair = float(deal["fair_discount"])
        title = product.get("title") or product.get("sku") or "Товар"
        shop = product["shop"]
        sku = str(product["sku"])
        link = f"{base}item?shop={quote(shop)}&sku={quote(sku, safe='')}"
        usual = deal.get("base_price") or product.get("old_price")
        description = f"Цена {_tenge(product.get('price'))}"
        if usual:
            description += f", обычно {_tenge(usual)}"
        description += f". Честная скидка −{fair:g}%."
        if product.get("url"):
            description += f' <a href="{product["url"]}">Открыть в магазине</a>'

        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = f"{title} — {_tenge(product.get('price'))} (−{fair:g}%)"
        ET.SubElement(item, "link").text = link
        # guid не является ссылкой: стабильный ключ позиции для дедупликации.
        ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = f"{shop}:{sku}"
        ET.SubElement(item, "description").text = description
        ET.SubElement(item, "category").text = _shop_label(shop)

    target = out_dir / "deals.xml"
    ET.ElementTree(rss).write(target, encoding="utf-8", xml_declaration=True)
    return target


def export_for_web(
    db_path: Path | None = None,
    out_dir: Path | None = None,
    *,
    shops: Sequence[str] | None = None,
) -> Path:
    """Генерирует все JSON для веб-панели.

    `shops` ограничивает выпуск указанными магазинами (порядок — как в SHOPS);
    None — все магазины реестра, как раньше. Данные других магазинов в
    latest.json, history.json и catalog-v2 не попадают вовсе.
    """
    out = out_dir or WEB_DATA
    out.mkdir(parents=True, exist_ok=True)

    with connect(db_path) as conn:
        # Один снимок SQLite для всего выпуска: BEGIN до первого чтения legacy,
        # иначе обход, закоммиченный между фазами, дал бы latest.json «до»,
        # а catalog-v2 «после». Импорт локальный: catalog_export использует
        # хелперы этого модуля (_product_to_dict, fair_reference_from_spans, SHOPS).
        conn.execute("BEGIN")
        data, shown = _dashboard_payload(conn, shops=shops)
        _write_latest(out, data)
        export_history(conn, out, shown=shown, shops=shops)
        # Публичный RSS — из тех же deals, что ушли в latest.json: второй
        # проход по базе не нужен, состав совпадает с витриной.
        export_rss(out, data["deals"])
        from .catalog_export import export_catalog, export_moment

        # Момент каталога — из данных (последний успешный обход): пока новых
        # наблюдений нет, хеши catalog-v2 не меняются между запусками.
        export_catalog(conn, out, at=export_moment(conn, shops=shops), shops=shops)

    return out


if __name__ == "__main__":
    target = export_for_web()
    print(f"экспортировано для веб-панели: {target}")
