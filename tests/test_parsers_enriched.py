import json

from conftest import FIXTURES

from skidki.parsers import alser, evrika, mechta, shopkz, sulpak, technodom


def test_mechta_extracts_rating_and_reviews():
    raw = {
        "products": [
            {
                "id": 10,
                "code": "88990",
                "name": "Наушники Sony WH-1000XM5",
                "slug": "sony-wh-1000xm5",
                "availability": "available",
                "prices": {"basePrice": 199990, "finalPrice": 149990},
                "metrics": {"brand": "SONY", "category": "Наушники"},
                "rating": {"averageRating": 4.8, "reviewsCount": 26},
                "images": ["https://pi.mdev.kz/1.jpg"],
            }
        ]
    }
    items = mechta.parse(raw, group="audio")
    assert len(items) == 1
    assert items[0].rating == 4.8
    assert items[0].reviews_count == 26


def test_technodom_normalizes_100_scale_rating_and_stock_notes():
    raw = {
        "payload": [
            {
                "sku": "273887",
                "title": "Смарт-часы Huawei Watch GT4",
                "uri": "smart-chasy-gt4",
                "price": 59990,
                "old_price": 99990,
                "brand": "HUAWEI",
                "categories_ru": ["Смартфоны и гаджеты", "Смарт часы"],
                "rating": 98,
                "reviews": 77,
                "is_preorder": False,
                "showcase": True,
                "images": ["abc"],
            }
        ]
    }
    items = technodom.parse(raw, group="phones")
    assert len(items) == 1
    assert items[0].rating == 4.9
    assert items[0].reviews_count == 77
    assert items[0].stock_note == "на витрине"


def test_evrika_guards_equal_old_price_and_infers_brand():
    # Разметка карточек — как в реальном SSR (классы, которые матчат regexes
    # CARD_ANCHOR/CURRENT_PRICE/OLD_PRICE; см. fixtures/evrika_category.html).
    html = (
        '<script>self.__next_f.push([1,"{\\"state\\":{\\"data\\":1}}"])</script>'
        '<div class="productCard-ui">'
        '<a class="productCard__titleOfProduct" href="/catalog/smartfony/samsung-s24/p55001"><span>Смартфон Samsung Galaxy S24 256GB</span></a>'
        '<span class="productCard__currentPrice ">350 000 ₸</span>'
        '<span class="productCard__oldPrice ">350 000 ₸</span>'
        "</div>"
        '<div class="productCard-ui">'
        '<a class="productCard__titleOfProduct" href="/catalog/smartfony/apple-16/p55002"><span>Смартфон Apple iPhone 16 128GB</span></a>'
        '<span class="productCard__currentPrice ">420 000 ₸</span>'
        '<span class="productCard__oldPrice ">499 990 ₸</span>'
        "</div>"
    )
    items, _ = evrika.parse_page(html, group="phones", category="smartfony")
    assert len(items) == 2
    assert items[0].old_price is None
    assert items[0].brand == "Samsung"
    assert items[1].old_price == 499_990
    assert items[1].brand == "Apple"


def test_sulpak_passes_category_slug():
    html = (
        '<div class="product__item product__item-js" data-code="771" '
        'data-name="Пылесос Dyson V15" data-price="329990" data-brand="Dyson">'
        '<a href="/g/dyson-v15">Dyson</a>'
        "</div>"
    )
    items = sulpak.parse_blocks(html, group="home", category="piylesosiy")
    assert len(items) == 1
    assert items[0].category == "piylesosiy"


def test_alser_handles_camel_case_old_price_breadcrumbs_and_showcase_note():
    # non_showcase=True → товар доступен онлайн (не витрина).
    raw = {
        "data": {
            "breadcrumbs": [{"title": "Каталог"}, {"title": "Смартфоны"}],
            "products": [
                {
                    "sku": "1537980",
                    "title": "Смартфон Xiaomi 14T",
                    "price": 219990,
                    "oldPrice": 269990,
                    "brand": "Xiaomi",
                    "stocks_quantity": 3,
                    "non_showcase": True,
                    "rating": 5,
                    "feedbackCount": 12,
                    "link_url": "https://alser.kz/p/xiaomi-14t",
                }
            ],
        }
    }
    items = alser.parse(raw, group="phones", category="smartfony")
    assert len(items) == 1
    got = items[0]
    assert got.old_price == 269_990
    assert got.category == "Смартфоны"
    assert got.in_stock is True      # non_showcase=True → доступен онлайн
    assert got.stock_note is None
    assert got.rating == 5.0
    assert got.reviews_count == 12


def test_alser_showcase_only_when_non_showcase_false():
    # non_showcase=False → только витрина/офлайн → in_stock=False.
    raw = {
        "data": {
            "products": [
                {
                    "sku": "9999",
                    "title": "Телевизор тест",
                    "price": 150000,
                    "stocks_quantity": 0,
                    "non_showcase": False,
                    "link_url": "https://alser.kz/p/test-tv",
                }
            ]
        }
    }
    items = alser.parse(raw, group="tv")
    assert len(items) == 1
    got = items[0]
    assert got.in_stock is False
    assert got.stock_note == "на витрине"


def test_shopkz_unescapes_entities_extracts_mpn_and_blocks_bitrix_static():
    html = (
        """<div data-product='{&quot;product_id&quot;:&quot;109988&quot;,&quot;item_name&quot;:&quot;Ноутбук ASUS &amp; ROG&quot;,&quot;item_brand&quot;:&quot;ASUS&quot;,&quot;item_category&quot;:&quot;Ноутбуки&quot;,&quot;item_variant&quot;:&quot;G614JV-N4071&quot;,&quot;price&quot;:699990,&quot;dimension3&quot;:&quot;available&quot;}'>"""
        '<link itemprop="url" href="/offer/asus-rog/">'
        '<div class="old_price"><span>799 990 ₸</span></div>'
        '<div class="current_price"><span>699 990 ₸</span></div>'
        "</div>"
    )
    items = shopkz.parse_cards(html, group="computers")
    assert len(items) == 1
    assert items[0].title == "Ноутбук ASUS & ROG"
    assert items[0].mpn == "G614JV-N4071"
    assert shopkz._should_abort_url("https://shop.kz/bitrix/cache/css/s1/template.css") is True
    assert shopkz._should_abort_url("https://mc.yandex.ru/metrika/tag.js") is True
    assert shopkz._should_abort_url("https://shop.kz/cdn-cgi/challenge-platform/scripts/main.js") is False
    assert shopkz._should_abort_url("https://shop.kz/offers/noutbuki/") is False


def test_alser_extracts_mpn_from_bracketed_title():
    raw = {
        "data": {
            "breadcrumbs": [{"title": "Каталог"}],
            "products": [
                {
                    "sku": "1459104",
                    "title": 'Ноутбук Acer Nitro V 15 ANV15-52-511K 15.6" Intel i5/16GB/512GB (NH.QZ7ER.001)',
                    "price": 429990,
                    "link_url": "https://alser.kz/p/acer-nitro",
                }
            ],
        }
    }
    items = alser.parse(raw, group="computers")
    assert len(items) == 1
    assert items[0].mpn == "NH.QZ7ER.001"


def test_evrika_infers_brand_from_title_when_missing_in_html():
    html = (
        '<div class="productCard-ui">'
        '<a class="styles__titleOfProduct" href="/catalog/ray-ban-meta/p45299">'
        "Смарт-очки Ray-Ban Meta Wayfarer, Gen 2</a>"
        '<span class="styles__currentPrice ">159 990 ₸</span>'
        "</div>"
        '<div class="productCard-ui">'
        '<a class="styles__titleOfProduct" href="/catalog/yandex-station/p45300">'
        "Умная колонка Яндекс Станция 3</a>"
        '<span class="styles__currentPrice ">49 990 ₸</span>'
        "</div>"
    )
    items, _ = evrika.parse_page(html, group="phones", category="gadgets")
    assert [p.brand for p in items] == ["Ray-Ban", "Яндекс"]
    # Артикул в скобках — если сеть его указала (в этих карточках — нет).
    assert all(p.mpn is None for p in items)


# ==================== OPP-01: бонусы и рассрочка в реальных фикстурах ====================


def test_technodom_fixture_extracts_cashback_and_0_0_24():
    data = json.loads((FIXTURES / "technodom_products.json").read_text(encoding="utf-8"))
    items = technodom.parse(data)
    assert [(p.sku, p.bonus, p.installment_months) for p in items] == [
        ("273887", 2_499, 24),
        ("281516", 749, None),
        ("284773", None, 24),
    ]
    assert all(p.bonus is None or 0 < p.bonus < p.price for p in items)


def test_mechta_fixture_extracts_credit_months():
    data = json.loads((FIXTURES / "mechta_products.json").read_text(encoding="utf-8"))
    items = mechta.parse(data)
    assert [p.installment_months for p in items] == [12, 12, None, 12, 12]
    # Бонусов в карточках mechta нет — ничего не выдумываем.
    assert all(p.bonus is None for p in items)


def test_alser_fixture_extracts_loan_months():
    data = json.loads((FIXTURES / "alser_catalog.json").read_text(encoding="utf-8"))
    items = alser.parse(data, group="computers")
    assert [p.installment_months for p in items] == [24, 24]
    assert all(p.bonus is None for p in items)


def test_shopkz_fixture_extracts_cashback_bonus():
    html = (FIXTURES / "shopkz_listing.html").read_text(encoding="utf-8")
    items = shopkz.parse_cards(html)
    assert [(p.sku, p.bonus) for p in items if p.bonus] == [
        ("1725967", 7_300),
        ("1725965", 6_900),
    ]
    assert all(p.bonus is None or 0 < p.bonus < p.price for p in items)
    assert all(p.installment_months is None for p in items)


def test_sulpak_and_evrika_fixtures_have_no_usable_bonus_or_installment():
    """sulpak отдаёт bonusModel.bonus=0/cashback=null и priceCredit без срока;
    evrika не отдаёт ни бонусов, ни рассрочки — поля остаются None."""
    listing = (FIXTURES / "sulpak_listing.html").read_text(encoding="utf-8")
    ajax = json.loads((FIXTURES / "sulpak_ajax.json").read_text(encoding="utf-8"))
    for products in (
        sulpak.parse_blocks(listing),
        sulpak.parse_blocks(ajax["products"]),
    ):
        assert products
        assert all(p.bonus is None and p.installment_months is None for p in products)

    evrika_html = (FIXTURES / "evrika_category.html").read_text(encoding="utf-8")
    evrika_items, _ = evrika.parse_page(evrika_html, group="phones")
    assert all(p.bonus is None and p.installment_months is None for p in evrika_items)
