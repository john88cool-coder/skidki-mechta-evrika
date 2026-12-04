"""Каталог v2: весь наблюдаемый каталог и история цен по магазинам пакетами.

Витрина (latest.json) показывает только скидки; карточка товара Stage 2
должна открываться и без скидки, поэтому каждому магазину с успешным
обходом выпускаются стабильные файлы: catalog-v2/<shop>/index.json и история,
разложенная по бакетам catalog-v2/<shop>/history/<bucket>.json (64 бакета,
бакет = первый байт SHA-256(sku) % 64). Монолитный history.json больше не
выпускается: он доходил до 8+ МБ, и карточка тянула его целиком ради одного
SKU. manifest.json связывает SHA-256 каждого ресурса (индекс — один хеш,
история — history_shard_sha256 по бакетам), время последнего обхода и счётчики
качества покрытия (quality) по всему каталогу магазина. Файлы магазинов
завершаются первыми, манифест заменяется атомарно: читатель не видит манифест,
ссылающийся на недописанный ресурс. Пути стабильны, устаревшие бакеты
удаляются, поэтому публикация с keep_files: true не копит файлы между выпусками.

Контракт на диске: схема — целое 2, время — UTC ISO 8601 (суффикс Z),
цена — положительное целое число тенге, отсутствующее значение — JSON null.
Хеши считаются ровно по записываемым UTF-8 байтам.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import Thresholds
from .evaluate import weighted_median
from .export import SHOPS, _product_to_dict, _selected_shops, fair_reference_from_spans
from .matching import exact_offer_key
from .storage import (
    Span,
    catalog_products_for_shop,
    daily_prices_for_shop,
    first_seen_map,
    histories_for_shop,
    last_successful_crawl,
)

SCHEMA_VERSION = 2
# Долгосрочная дневная история — до года (retention spans короче). На график
# «За год» отдаём не больше ~120 точек: больше не читается на телефоне.
LONG_RETENTION_DAYS = 365
MAX_LONG_POINTS = 120
# Хвост карточки: пять видимых наблюдений и стоящее перед ними наблюдение —
# база сравнения. Не даунсемплить: проценты на карточке сравнивают соседние цены.
RECENT_OBSERVATIONS = 6
# История шардируется на 64 бакета ("00".."3f"): один history.json крупнейшего
# магазина перевалил за 8 МБ, и карточка тянула его целиком ради одного SKU.
# Бакет = первый байт SHA-256(sku) % 64. Формула продублирована во фронтенде
# (historyShardForSku) и закреплена общим тестовым вектором.
HISTORY_SHARDS = 64


def history_shard(sku: str, shards: int = HISTORY_SHARDS) -> str:
    """Бакет истории для SKU — детерминированно и одинаково в Python и TS.

    Первый байт SHA-256(utf8(sku)) по модулю `shards`, два hex-символа нижнего
    регистра. Обе стороны обязаны считать одно и то же, иначе карточка
    запросит несуществующий бакет; совпадение закреплено тестовым вектором.
    """
    digest = hashlib.sha256(sku.encode("utf-8")).digest()
    return f"{digest[0] % shards:02x}"


def _quality(rows: list[dict]) -> dict:
    """Счётчики качества покрытия по всему v2 каталогу магазина.

    Числитель и знаменатель каждой пары относятся к одному набору строк:
    available_* считаются по доступным позициям, advertised_* — по позициям
    с заявленной скидкой магазина. Для checked/painted — тот же критерий
    вердикта, что в интерфейсе (verdict.ts): fair_discount null — «unknown»
    (проверить нечем), fair_discount <= 0 — «painted». Ноль оценок —
    диагностический показатель, а не вывод о качестве магазина.
    """
    available = [r for r in rows if r["product"]["in_stock"]]
    advertised = [r for r in rows if r["product"]["discount_pct"]]
    checked = [r for r in advertised if r["fair_discount"] is not None]
    return {
        "catalog_rows": len(rows),
        "available_rows": len(available),
        "available_with_baseline": sum(
            1 for r in available if r["base_price"] is not None
        ),
        "available_with_rating": sum(
            1 for r in available if (r["product"]["rating"] or 0) > 0
        ),
        "advertised_rows": len(advertised),
        "advertised_checked": len(checked),
        "advertised_painted": sum(1 for r in checked if r["fair_discount"] <= 0),
    }


def _iso_z(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _z(value: str) -> str:
    """Метку времени из базы — в единый формат catalog-v2 (UTC ISO 8601, Z)."""
    return _iso_z(datetime.fromisoformat(value.replace("Z", "+00:00")))


def export_moment(conn: sqlite3.Connection, *, shops: Sequence[str] | None = None) -> datetime:
    """Момент выпуска catalog-v2 — из данных, а не из часов экспортёра.

    Последний успешный обход по экспортируемым магазинам (`shops=None` — по
    всем): пока новых наблюдений нет, содержимое не меняется и хеши стабильны
    между запусками — манифест остаётся честным детектором изменений, а
    публикации не дёргают gh-pages. Учитывать чужой магазин нельзя: его
    обновление сдвигало бы момент и пересчитывало хеши файлов, которых в
    выпуске нет. Fallback — конец последнего отрезка (успешных обходов не
    было, манифест и так пуст); на совсем пустой базе — текущее время (вывод
    от него не зависит).
    """
    selected = _selected_shops(shops)
    if not selected:  # пустой фильтр — манифест пуст, содержимого нет
        return datetime.now(UTC)
    if len(selected) == len(SHOPS):  # все магазины реестра — без лишних фильтров
        row = conn.execute("SELECT MAX(started_at) FROM crawls WHERE ok = 1").fetchone()
    else:
        placeholders = ", ".join("?" * len(selected))
        row = conn.execute(
            f"SELECT MAX(started_at) FROM crawls WHERE ok = 1 AND shop IN ({placeholders})",
            selected,
        ).fetchone()
    stamp = row[0] if row else None
    if not stamp:
        # Fallback — по последнему наблюдению тех же магазинов (identity = shop:sku).
        prefixes = [f"{shop}:%" for shop in selected]
        row = conn.execute(
            "SELECT MAX(last_seen) FROM spans WHERE "
            + " OR ".join(["identity LIKE ?"] * len(prefixes)),
            prefixes,
        ).fetchone()
        stamp = row[0] if row else None
    if not stamp:
        return datetime.now(UTC)
    return datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))


def _write(path: Path, payload: dict) -> bytes:
    """Пишет JSON и возвращает ровно те байты, которые оказались в файле."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path.write_bytes(body)
    return body


def _thin_points(points: list[dict], limit: int = MAX_LONG_POINTS) -> list[dict]:
    """Равномерное прореживание длинного ряда: первый и последний дни сохраняются.

    Детерминированно и без зависимости от порядка обхода словарей — иначе
    повторный экспорт тех же данных давал бы другие байты.
    """
    if len(points) <= limit:
        return points
    step = (len(points) - 1) / (limit - 1)
    indexes = sorted({round(i * step) for i in range(limit)})
    return [points[i] for i in indexes]


def _long_history(
    daily: Sequence[tuple[str, int, int]],
    points: list[dict],
    min_35d: int | None,
) -> tuple[list[dict], int | None]:
    """Долгосрочные дневные точки и минимум за год или ([], None).

    Берём только дни строго раньше первой точки 35-дневного графика: день,
    уже попавший в `points`, не дублируется. `min_365d` считается по всем
    дневным min, а не по прореженной выборке, иначе годовой минимум мог бы
    потеряться при прореживании.
    """
    if not daily or not points:
        return [], None
    first_day = points[0]["date"]
    eligible = sorted(
        (item for item in daily if item[0] < first_day), key=lambda item: item[0]
    )
    if not eligible:
        return [], None
    full = [
        {"date": day, "price": min_price, "old_price": None}
        for day, min_price, _max_price in eligible
    ]
    prices = [point["price"] for point in full]
    if min_35d is not None:
        prices.append(min_35d)
    return _thin_points(full), min(prices)


def _history_row(
    spans: list[Span],
    at: datetime,
    window_since: datetime,
    daily: Sequence[tuple[str, int, int]] = (),
) -> dict:
    """HistoryRow магазина: график по дням и хвост исходных наблюдений.

    Точки строятся по наблюдениям в наличии, как в legacy-истории: последняя
    цена за день плюс окончание последнего отрезка. Медиана — взвешенная по
    времени, как в вердиктах. В байтах файла нет ни одного поля от момента
    выпуска: первое наблюдение в наличии пишется меткой first_stocked из той
    же выборки отрезков, что построила график (окно retention), — покрытие
    карточки фронтенд считает от времени оценки соответствующего среза.

    Долгосрочные поля добавляются только при наличии дневной истории старше
    первой точки окна: на чистых 35-дневных базах байты не меняются.
    """
    stocked = [s for s in spans if s.in_stock]
    by_day: dict[str, dict] = {}
    for span in stocked:
        day = span.first_seen.astimezone(UTC).date().isoformat()
        # Отрезки идут по времени: поздний отрезок дня перезаписывает ранний —
        # в графике остаётся последняя цена за день.
        by_day[day] = {"date": day, "price": span.price, "old_price": span.old_price}
    points = [by_day[day] for day in sorted(by_day)]

    last = stocked[-1] if stocked else None
    if last is not None:
        end = last.last_seen.astimezone(UTC).date().isoformat()
        # Окончание последнего отрезка: цена, державшаяся дни, — линия, а не точка.
        if not points or points[-1]["date"] != end:
            points.append({"date": end, "price": last.price, "old_price": last.old_price})

    prices = [s.price for s in stocked] + ([spans[-1].price] if spans else [])
    w_med = weighted_median(stocked, window_since, at)
    days_at_current = 0
    if last is not None:
        streak_start = last.first_seen
        for span in reversed(stocked):
            if span.price != last.price:
                break
            streak_start = span.first_seen
        days_at_current = max(
            0, int((last.last_seen - streak_start).total_seconds() // 86_400)
        )

    row = {
        "points": points,
        "recent_points": [
            {"date": _iso_z(s.first_seen), "price": s.price, "old_price": s.old_price}
            for s in stocked[-RECENT_OBSERVATIONS:]
        ],
        "min": min(prices) if prices else None,
        "median": w_med if w_med is not None else (sorted(prices)[len(prices) // 2] if prices else None),
        "days_at_current": days_at_current,
        "first_stocked": _iso_z(min(s.first_seen for s in stocked)) if stocked else None,
    }
    long_points, min_365d = _long_history(daily, points, row["min"])
    if long_points:
        row["long_points"] = long_points
        row["min_365d"] = min_365d
    return row


def export_catalog(
    conn: sqlite3.Connection,
    out_dir: Path,
    *,
    at: datetime,
    shops: Sequence[str] | None = None,
) -> Path:
    """Выпускает catalog-v2 в out_dir и возвращает каталог catalog-v2.

    `shops` ограничивает выпуск указанными магазинами (порядок — как в SHOPS);
    None — все магазины реестра. Файлы магазинов вне фильтра не пишутся, а
    манифест ссылается только на выпущенные: локальная публикация не должна
    вывозить в data/local/ чужие (устаревшие) магазины.

    Все чтения идут в одном снимке SQLite: обход, завершившийся параллельно,
    увидит следующий экспорт — манифест и файлы магазинов всегда согласованы.
    """
    th = Thresholds()
    window_since = at - timedelta(days=th.retention_days)
    fair_since = at - timedelta(days=th.low_window_days)
    year_since_day = (
        at.astimezone(UTC) - timedelta(days=LONG_RETENTION_DAYS)
    ).date().isoformat()
    catalog_dir = Path(out_dir) / "catalog-v2"
    catalog_dir.mkdir(parents=True, exist_ok=True)

    own_snapshot = not conn.in_transaction
    if own_snapshot:
        conn.execute("BEGIN")  # единый снимок WAL для всех чтений экспорта
    try:
        shops_entries: dict[str, dict] = {}
        for shop in _selected_shops(shops):  # стабильный порядок магазинов
            last_crawl = last_successful_crawl(conn, shop)
            if last_crawl is None:
                # Магазин без успешного обхода не получает запись манифеста.
                continue
            products = catalog_products_for_shop(conn, shop, window_since)
            histories = histories_for_shop(conn, shop, window_since)
            # Один пакетный запрос на магазин: длинная история не делает SQL на SKU.
            daily = daily_prices_for_shop(conn, shop, year_since_day)
            first_seen = first_seen_map(conn, (p.identity for p in products))
            shop_dir = catalog_dir / shop
            shop_dir.mkdir(parents=True, exist_ok=True)

            rows: list[dict] = []
            items: dict[str, dict] = {}
            for product in sorted(products, key=lambda p: p.sku):  # SKU лексикографически
                spans = histories.get(product.identity, [])
                # Fair-reference — по окну low_window_days, как legacy
                # `_fair_reference_and_age`: полоса между low-окном и retention
                # не влияет на вердикт. Retention остаётся окном графика.
                fair_spans = [s for s in spans if s.last_seen >= fair_since]
                fair, ref, _age, pump = fair_reference_from_spans(product, fair_spans, at, th)
                last_seen = spans[-1].last_seen if spans else None
                seen_first = first_seen.get(product.identity)
                rows.append(
                    {
                        "product": _product_to_dict(
                            product, _z(seen_first) if seen_first else None
                        ),
                        "last_seen": _iso_z(last_seen) if last_seen else None,
                        "base_price": ref,
                        "fair_discount": fair,
                        "pump_price": pump,
                        # Ключ той же комплектации для блока офферов (задача 6).
                        "exact_model": exact_offer_key(product),
                    }
                )
                items[product.sku] = _history_row(
                    spans, at, window_since, daily.get(product.identity, ())
                )

            index_body = _write(
                shop_dir / "index.json", {"schema": SCHEMA_VERSION, "shop": shop, "rows": rows}
            )
            # История — по бакетам: {bucket: {sku: row}}. Ключи внутри бакета
            # в том же порядке, в каком items собирались (SKU лексикографически),
            # — байты файла не зависят от порядка обхода словаря.
            by_bucket: dict[str, dict[str, dict]] = {}
            for sku, row in items.items():
                by_bucket.setdefault(history_shard(sku), {})[sku] = row

            history_dir = shop_dir / "history"
            history_dir.mkdir(parents=True, exist_ok=True)
            shard_hashes: dict[str, str] = {}
            for bucket in sorted(by_bucket):  # "00".."3f" — детерминизм манифеста
                body = _write(
                    history_dir / f"{bucket}.json",
                    {
                        "schema": SCHEMA_VERSION,
                        "shop": shop,
                        "shard": bucket,
                        "items": by_bucket[bucket],
                    },
                )
                shard_hashes[bucket] = hashlib.sha256(body).hexdigest()

            # keep_files: true и локальная папка не должны копить мусор: убираем
            # бакеты, которых в этом выпуске нет, и монолит прошлых версий.
            for stale in history_dir.glob("*.json"):
                if stale.stem not in shard_hashes:
                    stale.unlink()
            legacy = shop_dir / "history.json"
            if legacy.exists():
                legacy.unlink()
            if not shard_hashes:
                history_dir.rmdir()  # пустой магазин (успех без позиций)

            shops_entries[shop] = {
                "last_crawl": _iso_z(last_crawl),
                "count": len(rows),
                "index_sha256": hashlib.sha256(index_body).hexdigest(),
                # history_sha256 больше не выпускается: поле остаётся null для
                # явной схемы, а клиент читает history_shard_sha256.
                "history_sha256": None,
                "history_shards": HISTORY_SHARDS,
                "history_shard_sha256": shard_hashes,
                "quality": _quality(rows),
            }
    finally:
        if own_snapshot:
            conn.commit()

    # Файлы магазинов завершены — манифест заменяется атомарно.
    tmp = catalog_dir / "manifest.json.tmp"
    _write(tmp, {"schema": SCHEMA_VERSION, "shops": shops_entries})
    os.replace(tmp, catalog_dir / "manifest.json")
    return catalog_dir
