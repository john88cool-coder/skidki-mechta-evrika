"""alser.kz: POST /api/v2/mobapi-v3-get-catalog (разведка 2026-09-15).

Сайт — Nuxt; в SSR кладут только 8 витринных карточек, полный листинг категории
клиент получает POST'ом (проверено по network):

    POST https://alser.kz/api/v2/mobapi-v3-get-catalog
    Content-Type: application/json
    {"c_keyword": "<категория>", "page": N, "limit": 50,
     "location_id": 8, "only_local": false}

Ответ: `data.products[]` (id, sku, title, keyword, price, price_old, brand,
stocks_quantity, non_showcase, link_url) и `data.pagination` {page, perPage,
total, pageCount, hasNext}. Список категорий — из сайтмапа
https://alser.kz/uploads/sitemap/categories/root-categories.xml (страницы
/c/<keyword>/); это всегда актуально, новые категории подхватываются сами.

Вне браузера POST отвечает 404 на сайт-роуты Nitro, поэтому сначала заходят на
страницу сайта ради cookies, дальше — context.request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING

from ..config import ALSER_GROUPS
from ..browser import goto_with_retry
from ..matching import bracket_article
from ..models import PartialCrawl, Product, new_products

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page

    from ..config import Settings

SHOP = "alser"
BASE = "https://alser.kz"
API = f"{BASE}/api/v2/mobapi-v3-get-catalog"
# Алматы — location_id из клиентского запроса сайта.
LOCATION_ID = 8
LIMIT = 50
MAX_PAGES = 50  # предохранитель: категорийный максимум — несколько страниц
CATEGORIES_SITEMAP = f"{BASE}/uploads/sitemap/categories/root-categories.xml"
CATEGORY_URL = re.compile(f"{BASE}/c/([a-z0-9-]+)</loc>")
REQUEST_PAUSE_S = 0.3

# Запасной путь, если context.request.get получает 403 (IP GitHub Actions):
# fetch из самой страницы идёт с cookies и TLS браузера.
SITEMAP_FETCH_JS = """async (u) => {
    try {
        const r = await fetch(u, {credentials: 'include'});
        return {status: r.status, body: await r.text()};
    } catch (e) {
        return {status: 0, body: String(e)};
    }
}"""

log = logging.getLogger(__name__)


def _group(keyword: str) -> str:
    lowered = keyword.casefold()
    for needle, group in ALSER_GROUPS:
        if needle in lowered:
            return group
    return "other"


def parse_categories(sitemap_xml: str) -> list[str]:
    """Ключи категорий /c/<keyword>/ из сайтмапа (без бренд-фильтров /f/)."""
    seen: set[str] = set()
    keywords: list[str] = []
    for match in CATEGORY_URL.finditer(sitemap_xml):
        keyword = match.group(1)
        if keyword not in seen:
            seen.add(keyword)
            keywords.append(keyword)
    return keywords


def _installment_months(item: dict) -> int | None:
    """Максимальный срок рассрочки из credits.loansData[].month_count."""
    credits = item.get("credits")
    if not isinstance(credits, dict):
        return None
    months: list[int] = []
    for loan in credits.get("loansData") or []:
        if not isinstance(loan, dict):
            continue
        try:
            value = int(loan.get("month_count"))
        except (TypeError, ValueError):
            continue
        if value >= 2:
            months.append(value)
    return max(months) if months else None


def parse(data: dict, group: str, category: str | None = None) -> list[Product]:
    payload = data.get("data") or {}
    crumbs = payload.get("breadcrumbs") or []
    crumb_cat = crumbs[-1].get("title") if crumbs and isinstance(crumbs[-1], dict) else None
    resolved_cat = crumb_cat or category
    products: list[Product] = []
    for item in payload.get("products") or []:
        price = item.get("price")
        sku = item.get("sku")
        title = item.get("title")
        link = item.get("link_url")
        if not (price and sku and title and link):
            continue
        price = int(price)
        old = item.get("price_old") or item.get("oldPrice")
        stocks = item.get("stocks_quantity")
        # non_showcase=True → товар доступен онлайн (не витрина).
        # non_showcase=False → только офлайн/витрина; stocks при этом тоже 0.
        showcase_only = not bool(item.get("non_showcase"))
        rating_raw = item.get("rating")
        rev_raw = item.get("feedbackCount")
        products.append(Product(
            shop=SHOP,
            sku=str(sku),
            title=" ".join(str(title).split()),
            price=price,
            url=link,
            brand=item.get("brand") or None,
            category=resolved_cat,
            old_price=int(old) if old and int(old) > price else None,
            # В наличии: онлайн-товар (non_showcase=True) с положительным запасом
            # или без информации о складе; офлайн/витрина — in_stock=False.
            in_stock=bool(stocks is None or stocks > 0) and not showcase_only,
            stock_note="на витрине" if showcase_only else None,
            group=group,
            image=item.get("image") or None,
            # Артикул в скобках названия: (NH.QZ7ER.001), (SM-S928BZKDSKZ).
            mpn=bracket_article(" ".join(str(title).split())),
            rating=round(float(rating_raw), 2) if rating_raw and float(rating_raw) > 0 else None,
            reviews_count=int(rev_raw) if rev_raw is not None else None,
            installment_months=_installment_months(item),
        ))
    return products


def _parse_sitemap(text: str) -> list[str]:
    keywords = parse_categories(text)
    if not keywords:
        raise RuntimeError("сайтмап категорий пуст — сменилась разметка?")
    return keywords


async def _categories(context: BrowserContext, page: Page | None = None) -> list[str]:
    response = await context.request.get(CATEGORIES_SITEMAP, timeout=45_000)
    if response.status == 200:
        return _parse_sitemap(await response.text())
    if response.status == 403 and page is not None:
        log.warning("alser: сайтмап категорий HTTP 403 — пробую fetch из браузера")
        try:
            result = await page.evaluate(SITEMAP_FETCH_JS, CATEGORIES_SITEMAP)
        except Exception as exc:  # noqa: BLE001 — браузерный fetch не должен маскировать 403
            log.warning("alser: браузерный fetch сайтмапа: %s", type(exc).__name__)
        else:
            if isinstance(result, dict) and result.get("status") == 200:
                return _parse_sitemap(str(result.get("body") or ""))
            status = result.get("status") if isinstance(result, dict) else "?"
            log.warning("alser: браузерный fetch сайтмапа: HTTP %s", status)
    raise RuntimeError(f"сайтмап категорий: HTTP {response.status}")


async def _post_page(context: BrowserContext, keyword: str, page: int, attempts: int = 3) -> dict:
    body = {
        "c_keyword": keyword,
        "page": page,
        "limit": LIMIT,
        "location_id": LOCATION_ID,
        "only_local": False,
    }
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = await context.request.post(
                API, data=json.dumps(body, ensure_ascii=False),
                headers={"Content-Type": "application/json"},
                timeout=45_000,
            )
            if response.status == 200:
                return await response.json()
            last_error = RuntimeError(f"HTTP {response.status}")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        log.warning("alser %s p%d: %s (попытка %d)", keyword, page, last_error, attempt + 1)
        if attempt < attempts - 1:
            await asyncio.sleep(5 * (attempt + 1))
    raise last_error or RuntimeError(f"{API}: не загрузилось")


async def fetch(context: BrowserContext, config: Settings) -> list[Product]:
    # Cookies сайта: без них POST на /api/v2/... отдаёт 404 Nitro-роута.
    # Страницу держим открытой до чтения сайтмапа: через неё же идёт
    # запасной браузерный fetch категорий, если context.request получил 403.
    page = await context.new_page()
    try:
        await goto_with_retry(
            page, BASE, wait_until="domcontentloaded", timeout=config.page_timeout_ms
        )
        keywords = await _categories(context, page)
    finally:
        await page.close()
    log.info("alser: %d категорий из сайтмапа", len(keywords))

    seen: set[str] = set()
    products: list[Product] = []
    errors: list[str] = []
    for keyword in keywords:
        group = _group(keyword)
        try:
            first = await _post_page(context, keyword, 1)
            pagination = (first.get("data") or {}).get("pagination") or {}
            total = int(pagination.get("total") or 0)
            if total:
                products.extend(new_products(parse(first, group, keyword), seen))
            pages = min(int(pagination.get("pageCount") or 1), MAX_PAGES)
            for number in range(2, pages + 1):
                data = await _post_page(context, keyword, number)
                products.extend(new_products(parse(data, group, keyword), seen))
                await asyncio.sleep(REQUEST_PAUSE_S)
        except Exception as exc:  # noqa: BLE001 — категория не должна ронять обход
            log.warning("alser %s: %s", keyword, exc)
            errors.append(keyword)
        await asyncio.sleep(REQUEST_PAUSE_S)

    if not products:
        raise RuntimeError(f"ни одной позиции; упали категории: {len(errors)}")
    if len(errors) > len(keywords) * 0.1:
        raise PartialCrawl(products, f"не загрузились категории: {len(errors)} из {len(keywords)}")
    return products
