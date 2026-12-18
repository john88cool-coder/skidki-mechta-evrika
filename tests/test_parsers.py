import asyncio
import json

import pytest
from conftest import FIXTURES

from skidki.config import ALSER_GROUPS, EVRIKA_ROOTS, SHOPKZ_SECTIONS, SULPAK_CATEGORIES, TECHNODOM_ROOTS
from skidki.parsers import alser, evrika, mechta, shopkz, sulpak, technodom


@pytest.fixture(scope="module")
def mechta_data():
    return json.loads((FIXTURES / "mechta_products.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def evrika_html():
    return (FIXTURES / "evrika_category.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def evrika_menu_html():
    return (FIXTURES / "evrika_menutree.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def technodom_data():
    return json.loads((FIXTURES / "technodom_products.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def shopkz_html():
    return (FIXTURES / "shopkz_listing.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def sulpak_html():
    return (FIXTURES / "sulpak_listing.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def sulpak_ajax():
    return json.loads((FIXTURES / "sulpak_ajax.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def alser_data():
    return json.loads((FIXTURES / "alser_catalog.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def alser_sitemap():
    return (FIXTURES / "alser_categories.xml").read_text(encoding="utf-8")


def test_mechta_parse(mechta_data):
    products = mechta.parse(mechta_data)
    raw = mechta_data["products"]
    assert len(products) == len(raw)
    first = products[0]
    assert first.shop == "mechta"
    assert first.sku == raw[0]["code"]
    assert first.price == raw[0]["prices"]["finalPrice"]
    assert first.url == f"https://www.mechta.kz/product/{raw[0]['slug']}/"
    assert first.brand and first.category
    assert all(p.old_price is None or p.old_price > p.price for p in products)
    assert any(p.old_price for p in products)
    assert mechta.total_pages(mechta_data) == mechta_data["meta"]["totalPages"]


def test_mechta_image_from_images(mechta_data):
    """Миниатюра — images[0] с ресайзом CDN (?w=400: 17 КБ вместо 115 КБ)."""
    products = mechta.parse(mechta_data)
    with_image = [p for p in products if p.image]
    assert with_image, "ни у одной позиции фикстуры нет картинки"
    first = with_image[0]
    assert first.image.startswith("https://pi.mdev.kz/")
    assert first.image.endswith("?w=400")


def test_evrika_image_from_card(evrika_html):
    """Миниатюра — data-original-src карточки (cdn.evrika.com)."""
    products, _ = evrika.parse_page(evrika_html)
    with_image = [p for p in products if p.image]
    assert with_image, "ни у одной позиции фикстуры нет картинки"
    assert with_image[0].image.startswith("https://cdn.evrika.com/storage/products/images/medium/")


def test_technodom_image_built_from_images(technodom_data):
    """Миниатюра — api.technodom.kz/f3/api/v1/images/<id>.webp (разведка 2026-09-18)."""
    products = technodom.parse(technodom_data)
    with_image = [p for p in products if p.image]
    assert with_image, "ни у одной позиции фикстуры нет картинки"
    assert with_image[0].image.startswith("https://api.technodom.kz/f3/api/v1/images/")
    assert with_image[0].image.endswith(".webp")


def test_shopkz_image_from_data_product(shopkz_html):
    """Миниатюра — поле image из JSON data-product (static.shop.kz)."""
    products = shopkz.parse_cards(shopkz_html, "phones")
    with_image = [p for p in products if p.image]
    assert with_image, "ни у одной карточки фикстуры нет картинки"
    assert with_image[0].image.startswith("https://static.shop.kz/")


def test_sulpak_image_from_block(sulpak_html):
    """Миниатюра — первый webp из srcset/source (object.pscloud.io)."""
    products = sulpak.parse_blocks(sulpak_html, "phones")
    with_image = [p for p in products if p.image]
    assert with_image, "ни у одной карточки фикстуры нет картинки"
    assert with_image[0].image.startswith("https://object.pscloud.io/")
    assert with_image[0].image.endswith(".webp")


def test_alser_image_from_field(alser_data):
    """Миниатюра — поле image (s3s.alser.kz, уже -w160.webp)."""
    products = alser.parse(alser_data, "computers")
    with_image = [p for p in products if p.image]
    assert with_image, "ни у одной позиции фикстуры нет картинки"
    assert with_image[0].image.startswith("https://s3s.alser.kz/")


def test_mechta_stock_flags(mechta_data):
    item = dict(mechta_data["products"][0], availability="not_available", lowStock=True)
    [parsed] = mechta.parse({"products": [item]})
    assert not parsed.in_stock
    assert parsed.stock_note == "осталось мало"


def test_mechta_skips_broken_items():
    assert mechta.parse({"products": [{"name": "без цены"}]}) == []


def test_mechta_api_url_respects_page_size_limit():
    assert "pageSize=50" in mechta.api_url("tv-audio-video", 3)
    assert "sort=" not in mechta.api_url("tv-audio-video", 3)  # robots.txt: Disallow *sort=*


def test_evrika_parse(evrika_html):
    products, last_page = evrika.parse_page(evrika_html, group="phones", category="Смарт-часы")
    assert last_page == 3
    assert len(products) == 2
    first = products[0]
    assert first.shop == "evrika"
    assert first.sku == "45216"
    assert first.price == 159_990
    assert first.old_price == 174_990
    assert first.group == "phones" and first.category == "Смарт-часы"
    assert first.url.startswith("https://evrika.com/catalog/") and f"/p{first.sku}" in first.url
    assert "\xa0" not in first.title
    # наличие — из JSON-LD: Apple Watch в наличии, Garmin — нет
    assert [p.in_stock for p in products] == [True, False]


def test_evrika_parse_empty_but_valid_page():
    """Пустая листовая категория: состояние react-query есть, карточек нет."""
    html = '<script>self.__next_f.push([1,"3:[\\"$\\",\\"$L1\\",null,{\\"state\\":{\\"mutations\\":[],\\"queries\\":[]}}])"])</script>'
    products, last_page = evrika.parse_page(html)
    assert products == [] and last_page == 1


def test_evrika_leaf_categories_from_rsc_tree(evrika_menu_html):
    """Дерево — реальное (282 узла, вырезка RSC-потока корневой категории)."""
    tree = evrika.menu_tree(evrika.flight_state(evrika_menu_html))
    assert len(tree) == 282
    leaves = evrika.leaf_categories(tree, {cid for cid, _ in EVRIKA_ROOTS})
    assert len(leaves) == 151  # 150 по разведке 2026-09-13 + 1 новая категория
    assert (310, "smart-chasy") in leaves


def test_evrika_leaf_categories_synthetic():
    tree = [
        {"id": 1, "parent_id": 0, "slug": "root"},
        {"id": 2, "parent_id": 1, "slug": "mid"},
        {"id": 3, "parent_id": 2, "slug": "leaf-a"},
        {"id": 4, "parent_id": 1, "slug": "leaf-b"},
        {"id": 5, "parent_id": 0, "slug": "other-root"},
        {"id": 6, "parent_id": 5, "slug": "other-leaf"},
    ]
    assert evrika.leaf_categories(tree, {1}) == [(3, "leaf-a"), (4, "leaf-b")]


def test_evrika_category_url():
    assert evrika.category_url(310, "smart-chasy") == "https://evrika.com/catalog/smart-chasy/c310"
    assert evrika.category_url(310, "smart-chasy", 2).endswith("/c310?page=2")


def test_evrika_challenge_page_is_an_error():
    with pytest.raises(ValueError):
        evrika.flight_state("<html><title>Just a moment...</title></html>")
    with pytest.raises(ValueError):
        evrika.parse_page("<html><title>Just a moment...</title></html>")


def test_technodom_parse(technodom_data):
    products = technodom.parse(technodom_data)
    raw = technodom_data["payload"]
    assert len(products) == len(raw)
    first = products[0]
    assert first.shop == "technodom"
    assert first.sku == raw[0]["sku"]
    assert first.price == int(raw[0]["price"])
    assert first.url == f"https://www.technodom.kz/p/{raw[0]['uri']}"
    assert first.brand == raw[0]["brand"]
    assert all(p.old_price is None or p.old_price > p.price for p in products)
    assert any(p.old_price for p in products)


def test_technodom_api_url_sorts_by_discount():
    url = technodom.api_url("smart-chasy", 2)
    assert url.startswith("https://api.technodom.kz/katalog/api/v2/products/category/smart-chasy?")
    assert "limit=50" in url and "page=2" in url
    assert "sorting=discount:desc" in url  # разрешённая сортировка API


def test_technodom_url_is_p_sku(technodom_data):
    """Карточка — /p/<uri>: /product/<uri> отдаёт 404 (нашли 2026-09-19)."""
    products = technodom.parse(technodom_data)
    assert products
    assert all(p.url.startswith("https://www.technodom.kz/p/") for p in products)


def test_technodom_roots_map_to_groups():
    assert set(TECHNODOM_ROOTS.values()) <= {"phones", "computers", "tv", "home", "kitchen", "beauty"}
    assert len(TECHNODOM_ROOTS) == 6


def test_shopkz_parse_cards(shopkz_html):
    products = shopkz.parse_cards(shopkz_html, "phones")
    assert len(products) == 2
    first = products[0]
    assert first.shop == "shopkz"
    assert first.url.startswith("https://shop.kz/offer/")
    assert first.title.startswith("Ноутбук")
    assert first.old_price is None or first.old_price > first.price
    assert first.in_stock


def test_shopkz_section_url_pagination():
    assert shopkz.section_url("noutbuki", 1) == "https://shop.kz/offers/noutbuki/"
    assert (
        shopkz.section_url("noutbuki", 3)
        == "https://shop.kz/offers/noutbuki/?PAGEN_1=3&PAGEN_2=3"
    )


def test_shopkz_last_page_supports_both_pagination_params():
    assert shopkz.last_page('<a href="/offers/noutbuki/?PAGEN_1=3">3</a>') == 3
    assert shopkz.last_page('<a href="/offers/noutbuki/?PAGEN_2=7">7</a>') == 7


def test_shopkz_sections_cover_all_groups():
    assert set(SHOPKZ_SECTIONS.values()) <= {"phones", "computers", "tv", "home", "kitchen", "beauty"}


def test_sulpak_parse_blocks(sulpak_html):
    products = sulpak.parse_blocks(sulpak_html, "phones")
    assert len(products) == 3
    first = products[0]
    assert first.shop == "sulpak"
    assert first.sku.isdigit()
    assert first.url.startswith("https://www.sulpak.kz/g/")
    assert first.title.startswith("Смартфон")
    # В фикстуре первая карточка: 749 890 зачёркнутая, 699 890 текущая.
    assert first.old_price == 749_890
    assert first.price == 699_890
    assert all(p.old_price is None or p.old_price > p.price for p in products)


def test_sulpak_pages_count(sulpak_ajax):
    assert sulpak.pages_count(sulpak_ajax["paginator"]) == 45


def test_sulpak_drops_zero_and_negative_price_cards():
    """CRIT-05: data-price="0" и "-100" — битые карточки, в историю не идут."""
    html = (
        '<div class="product__item product__item-js" data-code="1" '
        'data-name="Нулевая цена" data-price="0">'
        '<a href="/g/zero">Нулевая</a>'
        "</div>"
        '<div class="product__item product__item-js" data-code="2" '
        'data-name="Отрицательная цена" data-price="-100">'
        '<a href="/g/negative">Отрицательная</a>'
        "</div>"
        '<div class="product__item product__item-js" data-code="3" '
        'data-name="Живая карточка" data-price="329990">'
        '<a href="/g/alive">Живая</a>'
        "</div>"
    )
    products = sulpak.parse_blocks(html, group="home")
    assert [p.sku for p in products] == ["3"]
    assert products[0].price == 329_990


def test_sulpak_zero_price_does_not_shadow_old_price():
    """Нулевая цена не превращает зачёркнутую в «скидку 100%»."""
    html = (
        '<div class="product__item product__item-js" data-code="9" '
        'data-name="Битая" data-price="0">'
        '<a href="/g/x">Битая</a>'
        '<span class="product__item-price">149 990 ₸</span>'
        "</div>"
    )
    assert sulpak.parse_blocks(html) == []


def test_sulpak_dedupe_doubles(sulpak_html):
    # AJAX дублирует каждый блок (список + плитка) — _dedupe оставляет первые.
    parsed = sulpak.parse_blocks(sulpak_html, "phones")
    doubled = parsed + parsed
    unique = sulpak._dedupe(doubled)
    assert len(unique) == len(parsed)


def test_sulpak_categories_cover_all_groups():
    assert set(SULPAK_CATEGORIES.values()) <= {"phones", "computers", "tv", "home", "kitchen", "beauty"}


def test_alser_parse_categories(alser_sitemap):
    keywords = alser.parse_categories(alser_sitemap)
    # 173 /c/-URL сайтмапа минус 3 бренд-страницы /c/<kw>/f/brend/... (разведка 2026-09-15)
    assert len(keywords) == 170
    assert "vse-smartfony" in keywords
    # Бренд-страницы /f/brend/... в ключи категорий не попадают
    assert all("/f/" not in k for k in keywords)


def test_alser_group_mapping():
    assert alser._group("vse-smartfony") == "phones"
    assert alser._group("noutbuki") == "computers"
    assert alser._group("kofemashiniy") == "kitchen"
    assert alser._group("naushniki") == "phones"
    assert alser._group("aksessuariy_dlya_kofemashin") == "kitchen"  # подстрока
    unknown = alser._group("podarochniye_sertifikatiy")
    assert unknown == "other"


def test_alser_parse(alser_data):
    products = alser.parse(alser_data, "computers")
    raw = alser_data["data"]["products"]
    assert len(products) == len(raw)
    first = products[0]
    assert first.shop == "alser"
    assert first.sku == raw[0]["sku"]
    assert first.price == int(raw[0]["price"])
    assert first.url == raw[0]["link_url"]
    assert all(p.old_price is None or p.old_price > p.price for p in products)
    assert any(p.old_price for p in products)


def test_alser_groups_cover_all_groups():
    assert {g for _, g in ALSER_GROUPS} <= {"phones", "computers", "tv", "home", "kitchen", "beauty"}


# ==================== OPP-03: артикулы и рейтинги из живых ответов ====================


def test_mechta_extracts_mpn_from_bracketed_title(mechta_data):
    """Заводской код сети пишут в скобках названия: (MYQY3ZM/A)."""
    products = mechta.parse(mechta_data)
    with_mpn = [p for p in products if p.mpn]
    assert with_mpn, "ни у одной позиции фикстуры не извлечён mpn"
    assert with_mpn[0].mpn == "MYQY3ZM/A"
    # Числовой code магазина артикулом не становится.
    assert all(p.mpn != p.sku for p in products)


def test_technodom_extracts_mpn_from_bracketed_title(technodom_data):
    products = technodom.parse(technodom_data)
    with_mpn = [p for p in products if p.mpn]
    assert with_mpn, "ни у одной позиции фикстуры не извлечён mpn"
    assert with_mpn[0].mpn == "PHOINIX-B19L"


def test_sulpak_extracts_rating_and_reviews_from_stars(sulpak_ajax):
    """Звёзды в карточке — оценка из 5, подпись «N отзывов» — число отзывов."""
    products = sulpak.parse_blocks(sulpak_ajax["products"], "phones")
    assert products
    assert all(p.rating == 5.0 for p in products if p.rating is not None)
    assert any(p.rating for p in products)
    assert any(p.reviews_count for p in products)
    by_sku = {p.sku: p for p in products}
    assert by_sku["636801"].reviews_count == 30


def test_sulpak_no_stars_means_no_rating(sulpak_html):
    """Карточка без звёзд (нет отзывов) не получает выдуманную оценку."""
    products = sulpak.parse_blocks(sulpak_html, "phones")
    assert any(p.rating is None for p in products)
    assert all(p.rating is None or p.rating > 0 for p in products)


# ==================== устойчивость парсеров к зависаниям и лимитам ====================


def test_mechta_get_aborts_hanging_evaluate_and_reloads(monkeypatch):
    """page.evaluate завис → обрыв по timeout_s, reload и успех со 2-й попытки."""
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(mechta.asyncio, "sleep", fake_sleep)
    never = asyncio.Event()

    class FakePage:
        def __init__(self) -> None:
            self.evaluations = 0
            self.reloads: list[dict] = []

        async def evaluate(self, script, arg):
            self.evaluations += 1
            if self.evaluations == 1:
                await never.wait()
            return {"status": 200, "body": json.dumps({"meta": {"totalPages": 1}, "products": []})}

        async def reload(self, **kwargs):
            self.reloads.append(kwargs)

    page = FakePage()
    result = asyncio.run(
        mechta._get(page, "/api/v3/catalog/products?slug=test&page=1", "device", attempts=2, timeout_s=0.05)
    )

    assert result["meta"]["totalPages"] == 1
    assert page.evaluations == 2
    assert page.reloads == [{"wait_until": "domcontentloaded", "timeout": 30_000}]
    assert sleeps == [5]
    assert "AbortController" in mechta.FETCH_JS and "30000" in mechta.FETCH_JS


def test_shopkz_load_handles_429_retry_after(monkeypatch, caplog):
    """429 c Retry-After: пауза из заголовка и успешная загрузка со 2-й попытки."""
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    class FakeResponse:
        def __init__(self, status: int, body: str = "", headers: dict | None = None) -> None:
            self.status = status
            self._body = body
            self.headers = headers or {}

        async def text(self) -> str:
            return self._body

    class FakePage:
        def __init__(self) -> None:
            self.calls = 0

        async def goto(self, url, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return FakeResponse(429, headers={"retry-after": "7"})
            return FakeResponse(200, "<html>ok</html>")

    page = FakePage()
    with caplog.at_level("WARNING"):
        html = asyncio.run(
            shopkz._load(page, "https://shop.kz/offers/kofemolki/", 1000, sleep=fake_sleep)
        )

    assert html == "<html>ok</html>"
    assert page.calls == 2
    assert delays == [7]
    assert "HTTP 429" in caplog.text and "7" in caplog.text
    assert shopkz.SHOPKZ_CONCURRENCY == 2 and shopkz.REQUEST_PAUSE_S == 0.4


def test_shopkz_load_429_fallback_backoff_and_clamp():
    """Без числового Retry-After — 10*(attempt+1), число зажимается в 5..60."""
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    class FakeResponse:
        def __init__(self, status: int, headers: dict | None = None) -> None:
            self.status = status
            self.headers = headers or {}

        async def text(self) -> str:
            return "ok"

    class FakePage:
        def __init__(self, headers_list: list[dict]) -> None:
            self.headers_list = headers_list
            self.calls = 0

        async def goto(self, url, **kwargs):
            headers = self.headers_list[self.calls]
            self.calls += 1
            if headers is None:
                return FakeResponse(200)
            return FakeResponse(429, headers=headers)

    page = FakePage([{"Retry-After": "120"}, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, {"retry-after": "1"}, None])
    asyncio.run(shopkz._load(page, "https://shop.kz/offers/x/", 1000, attempts=4, sleep=fake_sleep))
    assert delays == [60, 20, 5]


def test_alser_categories_falls_back_to_browser_fetch_on_403(alser_sitemap):
    """403 от context.request.get — читаем сайтмап fetch'ем из страницы браузера."""
    class Response:
        status = 403

        async def text(self) -> str:
            return ""

    class Request:
        async def get(self, url, timeout=0):
            return Response()

    class Context:
        request = Request()

    class Page:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        async def evaluate(self, script, arg):
            self.calls.append((script, arg))
            return {"status": 200, "body": alser_sitemap}

    page = Page()
    keywords = asyncio.run(alser._categories(Context(), page))

    assert len(keywords) == 170
    assert "vse-smartfony" in keywords
    assert page.calls and page.calls[0][1] == alser.CATEGORIES_SITEMAP
    assert page.calls[0][0].startswith("async (u) =>")

    with pytest.raises(RuntimeError, match="HTTP 403"):
        asyncio.run(alser._categories(Context()))
