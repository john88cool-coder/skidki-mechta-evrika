from datetime import datetime, timezone

from skidki.matching import (
    bracket_article,
    exact_offer_key,
    extract_mpn,
    marketplace_medians,
    model_key,
)
from skidki.models import Product
from skidki.storage import active_catalog_products, connect, save_products


def test_extract_mpn_handles_samsung_apple_and_asus_codes_without_false_positives():
    assert extract_mpn("Смартфон Samsung Galaxy S24 Ultra 256GB (SM-S928BZKDSKZ)") == "SM-S928B"
    assert extract_mpn("Смартфон Apple iPhone 16 Pro 256GB MYNF3HX/A Black") == "MYNF3"
    assert extract_mpn("Ноутбук ASUS ROG Strix G16", explicit_mpn="G614JV-N4071") == "G614JV-N4071"
    # Объёмы памяти и стандарты связи не должны приниматься за заводской артикул:
    assert extract_mpn("Смартфон 128GB WIFI6 120HZ IP68") is None


def test_marketplace_medians_clusters_across_at_least_two_shops():
    items = [
        Product(
            shop="mechta",
            sku="1",
            title="Смартфон Samsung Galaxy S24 Ultra 12/256GB Titanium Black (SM-S928BZKDSKZ)",
            price=490_000,
            url="https://mechta.kz/1",
            brand="Samsung",
        ),
        Product(
            shop="shopkz",
            sku="2",
            title="Смартфон Samsung Galaxy S24 Ultra 256GB Gray",
            price=510_000,
            url="https://shop.kz/2",
            brand="SAMSUNG",
            mpn="SM-S928BZADSKZ",
        ),
        Product(
            shop="technodom",
            sku="3",
            title="Смартфон Samsung Galaxy S24 Ultra 256GB (SM-S928B)",
            price=530_000,
            url="https://technodom.kz/3",
            brand="Samsung",
        ),
        # Одиночный товар только в одном магазине — медианы рынка нет:
        Product(
            shop="alser",
            sku="99",
            title="Эксклюзивный чехол Alser Case 9000X",
            price=5_000,
            url="https://alser.kz/99",
            brand="Alser",
        ),
    ]
    keys = [model_key(p) for p in items[:3]]
    assert keys[0] == keys[1] == keys[2] == "samsung:mpn:SM-S928B"

    medians = marketplace_medians(items)
    assert medians["mechta:1"] == 510_000
    assert medians["shopkz:2"] == 510_000
    assert medians["technodom:3"] == 510_000
    assert "alser:99" not in medians


def test_signature_fallback_matches_clean_model_and_storage_without_mpn():
    a = Product(
        shop="evrika",
        sku="10",
        title="Смартфон Apple iPhone 16 Pro 256GB Black Titanium",
        price=619_990,
        url="https://evrika.com/10",
        brand="Apple",
    )
    b = Product(
        shop="sulpak",
        sku="20",
        title="Смартфон Apple iPhone 16 Pro 256 ГБ Синий Титановый",
        price=639_990,
        url="https://sulpak.kz/20",
        brand="APPLE",
    )
    assert model_key(a) == model_key(b)
    medians = marketplace_medians([a, b])
    assert medians["evrika:10"] == 629_990


def test_active_catalog_products_returns_in_stock_items(tmp_path):
    db = tmp_path / "cat.sqlite3"
    t0 = datetime(2026, 11, 12, 10, 0, tzinfo=timezone.utc)
    with connect(db) as conn:
        save_products(
            conn,
            [
                Product(shop="mechta", sku="1", title="A", price=50_000, url="https://x/1", in_stock=True),
                Product(shop="mechta", sku="2", title="B", price=60_000, url="https://x/2", in_stock=False),
            ],
            at=t0,
        )
        active = active_catalog_products(conn)
    assert [p.identity for p in active] == ["mechta:1"]


def test_exact_offer_key_same_model_in_two_sources_shares_key():
    """Одна модель в двух источниках — один ключ: полный код с вариантным
    хвостом подтверждает комплектацию сам; регистр нормирован."""
    mechta = Product(
        shop="mechta",
        sku="1",
        title="Смартфон Samsung Galaxy S24 Ultra 12/256GB Titanium Black (SM-S928BZKDSKZ)",
        price=490_000,
        url="https://mechta.kz/1",
        brand="Samsung",
    )
    shopkz = Product(
        shop="shopkz",
        sku="2",
        title="Смартфон Samsung Galaxy S24 Ultra 256GB Black",
        price=510_000,
        url="https://shop.kz/2",
        brand="SAMSUNG",
        mpn="sm-s928bzkdskz",
    )
    assert exact_offer_key(mechta) == exact_offer_key(shopkz) == "samsung:SM-S928BZKDSKZ"
    # Другой вариантный хвост (другой цвет) — другая комплектация, ключ другой:
    gray = Product(
        shop="technodom",
        sku="3",
        title="Смартфон Samsung Galaxy S24 Ultra 256GB Gray",
        price=530_000,
        url="https://technodom.kz/3",
        brand="Samsung",
        mpn="SM-S928BZADSKZ",
    )
    gray_key = exact_offer_key(gray)
    assert gray_key == "samsung:SM-S928BZADSKZ"
    assert gray_key != exact_offer_key(mechta)


def test_exact_offer_key_differs_for_different_storage_on_shared_base_code():
    """Разные объёмы памяти при общем базовом коде семейства — разные ключи:
    базовый код без варианта не подтверждает конкретную комплектацию."""
    a = Product(
        shop="mechta",
        sku="1",
        title="Смартфон Samsung Galaxy S25 256GB (SM-S931B)",
        price=400_000,
        url="https://mechta.kz/1",
        brand="Samsung",
    )
    b = Product(
        shop="shopkz",
        sku="2",
        title="Смартфон Samsung Galaxy S25 512GB (SM-S931B)",
        price=480_000,
        url="https://shop.kz/2",
        brand="Samsung",
    )
    a_key, b_key = exact_offer_key(a), exact_offer_key(b)
    assert a_key is not None and b_key is not None
    assert a_key != b_key


def test_exact_offer_key_regional_suffix_preserved():
    """Региональный суффикс значим: полные коды с разными суффиксами не склеиваются."""
    a = Product(
        shop="mechta",
        sku="1",
        title="Ноутбук ASUS ROG Strix G16 (G614JV-N4071)",
        price=700_000,
        url="https://mechta.kz/1",
        brand="ASUS",
        mpn="G614JV-N4071",
    )
    b = Product(
        shop="shopkz",
        sku="2",
        title="Ноутбук ASUS ROG Strix G16 (G614JV-N5101)",
        price=750_000,
        url="https://shop.kz/2",
        brand="ASUS",
        mpn="G614JV-N5101",
    )
    a_key, b_key = exact_offer_key(a), exact_offer_key(b)
    assert a_key is not None and b_key is not None
    assert a_key != b_key
    # Тот же артикул в другом магазине и регистре — тот же ключ.
    c = Product(
        shop="alser",
        sku="3",
        title="Ноутбук ASUS ROG Strix G16",
        price=720_000,
        url="https://alser.kz/3",
        brand="asus",
        mpn="g614jv-n4071",
    )
    assert exact_offer_key(c) == a_key


def test_exact_offer_key_laptops_with_different_configs_differ():
    """Ноутбуки одной линейки с разной конфигурацией: одинаковый бренд и серия,
    но разные артикулы — разные ключи; одиночный CPU-суффикс без полного
    артикула модель не подтверждает."""
    a = Product(
        shop="mechta",
        sku="1",
        title="Ноутбук ASUS TUF Gaming F15 FX506LHB-HN323W",
        price=450_000,
        url="https://mechta.kz/1",
        brand="ASUS",
    )
    b = Product(
        shop="shopkz",
        sku="2",
        title="Ноутбук ASUS TUF Gaming F15 FX506LHB-HN324W",
        price=470_000,
        url="https://shop.kz/2",
        brand="ASUS",
    )
    a_key, b_key = exact_offer_key(a), exact_offer_key(b)
    assert a_key is not None and b_key is not None
    assert a_key != b_key


def test_exact_offer_key_class_tokens_like_gpu_do_not_merge_laptops():
    """Класс-токен железа (RTX-3050) — не артикул производителя: два разных
    ноутбука ASUS с одной видеокартой не должны склеиваться в одну модель.
    При сомнении ключа нет (блок скрывается), а не рискованная склейка."""
    tuf = Product(
        shop="mechta",
        sku="1",
        title="Ноутбук ASUS TUF Gaming RTX-3050 144Hz",
        price=450_000,
        url="https://mechta.kz/1",
        brand="ASUS",
    )
    vivobook = Product(
        shop="shopkz",
        sku="2",
        title="Ноутбук ASUS VivoBook RTX-3050 Silver",
        price=430_000,
        url="https://shop.kz/2",
        brand="ASUS",
    )
    tuf_key, vivo_key = exact_offer_key(tuf), exact_offer_key(vivobook)
    # Склейки нет: разные ключи или оба None (блок скрыт — «при сомнении None»).
    assert tuf_key != vivo_key or (tuf_key is None and vivo_key is None)
    assert not (tuf_key is not None and tuf_key == vivo_key)
    # И по отдельности ключа у «модели», названной только классом GPU, нет:
    assert exact_offer_key(
        Product(
            shop="mechta",
            sku="3",
            title="Ноутбук ASUS RTX-3050",
            price=440_000,
            url="https://mechta.kz/3",
            brand="ASUS",
        )
    ) is None


def test_exact_offer_key_wifi_class_tokens_do_not_merge_routers():
    """Класс-токен WiFi-стандарта (AX-3000, AX1800) — не артикул: два разных
    роутера Xiaomi/Redmi с одинаковым классом не склеиваются; mpn-путь тоже
    не превращает стандарт в артикул."""
    redmi = Product(
        shop="mechta",
        sku="1",
        title="Роутер Xiaomi Redmi Router AX-3000",
        price=30_000,
        url="https://mechta.kz/1",
        brand="Redmi",
    )
    aiot = Product(
        shop="shopkz",
        sku="2",
        title="Роутер Xiaomi AIoT Router AX-3000",
        price=35_000,
        url="https://shop.kz/2",
        brand="Xiaomi",
    )
    redmi_key, aiot_key = exact_offer_key(redmi), exact_offer_key(aiot)
    # Склейки нет: разные ключи или оба None (блок скрыт — «при сомнении None»).
    assert redmi_key != aiot_key or (redmi_key is None and aiot_key is None)
    assert not (redmi_key is not None and redmi_key == aiot_key)
    # Стандарт связи в mpn-поле артикулом не становится:
    assert exact_offer_key(
        Product(
            shop="technodom",
            sku="3",
            title="Роутер Xiaomi",
            price=32_000,
            url="https://technodom.kz/3",
            brand="Xiaomi",
            mpn="AX-3000",
        )
    ) is None


def test_exact_offer_key_accessory_without_identifiers_is_none():
    """Аксессуар без бренд-артикула (одноимённый чехол) — ключа нет: блок скрыт."""
    case = Product(
        shop="mechta",
        sku="CASE01",
        title="Чехол Demo Phone",
        price=4_990,
        url="https://mechta.kz/CASE01",
        brand=None,
    )
    assert exact_offer_key(case) is None


def test_exact_offer_key_missing_mpn_and_seller_sku_alone_is_none():
    """Без подтверждённого артикула производителя ключа нет: обычный SKU
    продавца (числовой SKU shop.kz) сам по себе модель не подтверждает."""
    no_id = Product(
        shop="mechta",
        sku="GONE5",
        title="Demo Phone 512 GB",
        price=160_000,
        url="https://mechta.kz/GONE5",
        brand="Demo",
    )
    seller_sku_only = Product(
        shop="shopkz",
        sku="1741739",
        title="Bluetooth гарнитура Rombica MySound BH-T031, Echo White",
        price=25_000,
        url="https://shop.kz/1741739",
        brand="Rombica",
        mpn="BH-T031",
    )
    assert exact_offer_key(no_id) is None
    # MPN из варианта магазина подтверждается только вместе с брендом и полным кодом:
    # у Rombica это партномер — ключ допустим, а числовой SKU им не заменяется.
    assert exact_offer_key(seller_sku_only) is not None
    bare_sku = Product(
        shop="shopkz",
        sku="1741739",
        title="Bluetooth гарнитура Rombica MySound, Echo White",
        price=25_000,
        url="https://shop.kz/1741739",
        brand="Rombica",
    )
    assert exact_offer_key(bare_sku) is None


def test_exact_offer_key_requires_variant_match_for_shared_family_code():
    """Семейство с общим артикулом и вариантом (цвет/регион) в MPN: ключ даёт
    только совпадение полного кода; конфликт вариантов — None."""
    a = Product(
        shop="mechta",
        sku="1",
        title='Планшет Samsung Galaxy Tab A11+ 11" 128GB SM-X236BZAASKZ (GRAY)',
        price=120_000,
        url="https://mechta.kz/1",
        brand="Samsung",
    )
    b = Product(
        shop="evrika",
        sku="2",
        title='Планшет Samsung Galaxy Tab A11+ 11" 128GB Silver (SM-X236BZSASKZ)',
        price=125_000,
        url="https://evrika.kz/2",
        brand="Samsung",
    )
    assert exact_offer_key(a) == "samsung:SM-X236BZAASKZ"
    assert exact_offer_key(b) == "samsung:SM-X236BZSASKZ"
    assert exact_offer_key(a) != exact_offer_key(b)
    # Конфликт характеристик: заголовок называет один код, поле mpn — другой.
    conflicting = Product(
        shop="sulpak",
        sku="3",
        title='Планшет Samsung Galaxy Tab A11+ 11" 128GB (SM-X236BZAASKZ)',
        price=122_000,
        url="https://sulpak.kz/3",
        brand="Samsung",
        mpn="SM-X236BZSASKZ",
    )
    assert exact_offer_key(conflicting) is None

def test_extract_mpn_appliance_codes_without_hyphen():
    """Коды бытовой техники Samsung/LG/Bosch/Tefal/Dyson без дефиса — артикулы."""
    assert extract_mpn('Телевизор Samsung QE55Q70D 55" 4K') == "QE55Q70D"
    assert extract_mpn("Стиральная машина Samsung WW80AGAS21AE 8 кг") == "WW80AGAS21AE"
    assert extract_mpn("Проектор Samsung SP-LSP9TUAXCE") == "SP-LSP9TUAXCE"
    assert extract_mpn("Телевизор LG OLED55C4 55 дюймов") == "OLED55C4"
    assert extract_mpn("Стиральная машина LG F2V5HS0W") == "F2V5HS0W"
    assert extract_mpn("Холодильник LG GC-B509") == "GC-B509"
    assert extract_mpn("Стиральная машина Bosch WGA242X4OE") == "WGA242X4OE"
    assert extract_mpn("Холодильник Bosch KGN39VL316") == "KGN39VL316"
    assert extract_mpn("Пылесос Dyson SV47 V12") == "SV47"
    assert extract_mpn("Фен Dyson HD16") == "HD16"
    assert extract_mpn("Мультиварка Tefal RG9475WH") == "RG9475WH"
    assert extract_mpn("Утюг Tefal FV9845E0") == "FV9845E0"
    # Без упоминания бренда общие схемы не срабатывают: HD16/F2V5HS0W/KGN39VL316
    # сами по себе не артикулы.
    assert extract_mpn("Фен HD16") is None
    assert extract_mpn("Стиральная машина F2V5HS0W") is None
    assert extract_mpn("Холодильник KGN39VL316") is None


def test_extract_mpn_apple_bare_and_model_numbers():
    """Голые коды Apple MYX13/MTUW3/MC8G4 и номер модели A1502."""
    assert extract_mpn("Ноутбук Apple MacBook Air 13 MYX13") == "MYX13"
    assert extract_mpn("Смартфон Apple iPhone 15 MTUW3") == "MTUW3"
    assert extract_mpn("Ноутбук Apple MacBook Pro MC8G4") == "MC8G4"
    assert extract_mpn('Ноутбук Apple MacBook Pro 13" A1502') == "A1502"
    # Вне Apple-контекста голый M-код — не артикул; видеокарта MX350 — тоже.
    assert extract_mpn("Ноутбук MYX13") is None
    assert extract_mpn("Ноутбук Apple MacBook Air MX350") is None


def test_extract_mpn_asus_lenovo_articles_not_truncated():
    """Артикулы ASUS/Lenovo: M3402QA, 82XV00MVRI; дефисный код не обрезается."""
    assert extract_mpn("Ноутбук ASUS Vivobook 14 M3402QA") == "M3402QA"
    assert extract_mpn("Ноутбук ASUS ROG Strix G16 G614JV-N4071") == "G614JV-N4071"
    assert extract_mpn("Ноутбук Lenovo IdeaPad Slim 3 82XV00MVRI") == "82XV00MVRI"
    assert extract_mpn("Ноутбук Lenovo IdeaPad 3 15IAU7") is None


def test_bracket_article_extracts_full_hyphen_chain_and_guards_accessories():
    assert bracket_article("Ноутбук ASUS TUF (G614JV-N4071)") == "G614JV-N4071"
    assert bracket_article("Смартфон Samsung Galaxy S24 (SM-S928B)") == "SM-S928B"
    # Аксессуар не получает артикул устройства, даже если код указан в скобках.
    assert bracket_article("Чехол для Samsung Galaxy S24 (SM-S928B)") is None


def test_model_key_and_exact_offer_key_share_appliance_code_across_shops():
    mechta = Product(
        shop="mechta",
        sku="1",
        title="Стиральная машина Samsung WW80AGAS21AE 8 кг",
        price=250_000,
        url="https://mechta.kz/1",
        brand="Samsung",
    )
    sulpak = Product(
        shop="sulpak",
        sku="2",
        title="Стиральная машина Samsung WW80AGAS21AE",
        price=260_000,
        url="https://sulpak.kz/2",
        brand="SAMSUNG",
    )
    assert model_key(mechta) == model_key(sulpak) == "samsung:mpn:WW80AGAS21AE"
    assert exact_offer_key(mechta) == exact_offer_key(sulpak) == "samsung:WW80AGAS21AE"


def test_exact_offer_key_normalizes_ram_storage_and_color_ru_en():
    """«8/256GB Черный», «8GB/256GB Black», «8+256 ГБ чёрный» — один ключ."""
    a = Product(
        shop="mechta",
        sku="1",
        title="Смартфон Samsung Galaxy A55 8/256GB Черный",
        price=150_000,
        url="https://mechta.kz/1",
        brand="Samsung",
    )
    b = Product(
        shop="shopkz",
        sku="2",
        title="Смартфон Samsung A55 8GB/256GB Black",
        price=155_000,
        url="https://shop.kz/2",
        brand="SAMSUNG",
    )
    c = Product(
        shop="sulpak",
        sku="3",
        title="Смартфон Samsung Galaxy A55 8+256 ГБ чёрный",
        price=152_000,
        url="https://sulpak.kz/3",
        brand="Samsung",
    )
    assert exact_offer_key(a) == exact_offer_key(b) == exact_offer_key(c)
    assert model_key(a) == model_key(b) == model_key(c)


def test_exact_offer_key_normalizes_terabyte_screen_and_power_units():
    """1 ТБ = 1TB, «27 дюймов» = 27", «1600 Вт» = 1600W."""
    tb_ru = Product(
        shop="mechta", sku="1", url="https://mechta.kz/1", price=400_000,
        title='Ноутбук ASUS VivoBook 15 16/1 ТБ 15.6"', brand="ASUS",
    )
    tb_en = Product(
        shop="shopkz", sku="2", url="https://shop.kz/2", price=410_000,
        title="Ноутбук ASUS VivoBook 15 16GB/1TB 15.6 дюймов", brand="ASUS",
    )
    screen_ru = Product(
        shop="mechta", sku="3", url="https://mechta.kz/3", price=100_000,
        title="Монитор Samsung Odyssey G5 27 дюймов", brand="Samsung",
    )
    screen_en = Product(
        shop="technodom", sku="4", url="https://technodom.kz/4", price=105_000,
        title='Монитор Samsung Odyssey G5 27"', brand="Samsung",
    )
    power_ru = Product(
        shop="alser", sku="5", url="https://alser.kz/5", price=90_000,
        title="Пылесос Samsung Jet 75 1600 Вт", brand="Samsung",
    )
    power_en = Product(
        shop="sulpak", sku="6", url="https://sulpak.kz/6", price=95_000,
        title="Пылесос Samsung Jet 75 1600W", brand="Samsung",
    )
    assert exact_offer_key(tb_ru) == exact_offer_key(tb_en)
    assert exact_offer_key(screen_ru) == exact_offer_key(screen_en)
    assert exact_offer_key(power_ru) == exact_offer_key(power_en)


def test_exact_offer_key_never_merges_accessory_with_device():
    phone = Product(
        shop="mechta", sku="1", url="https://mechta.kz/1", price=490_000,
        title="Смартфон Samsung Galaxy S24 256GB Black (SM-S928BZKDSKZ)",
        brand="Samsung",
    )
    case = Product(
        shop="shopkz", sku="2", url="https://shop.kz/2", price=5_000,
        title="Чехол для Samsung Galaxy S24 256GB Black (SM-S928BZKDSKZ)",
        brand="Samsung",
    )
    assert exact_offer_key(phone) == "samsung:SM-S928BZKDSKZ"
    assert exact_offer_key(case) is None
    assert model_key(case) is None


def test_exact_offer_key_does_not_merge_storage_generation_or_pro_variants():
    def phone(title: str) -> Product:
        return Product(
            shop="mechta", sku=title, url="https://mechta.kz/x", price=500_000,
            title=title, brand="Apple",
        )

    base = phone("Смартфон Apple iPhone 15 256GB Black")
    small = phone("Смартфон Apple iPhone 15 128GB Black")
    next_gen = phone("Смартфон Apple iPhone 16 256GB Black")
    pro = phone("Смартфон Apple iPhone 15 Pro 256GB Black")
    pro_max = phone("Смартфон Apple iPhone 15 Pro Max 256GB Black")
    keys = [exact_offer_key(p) for p in (base, small, next_gen, pro, pro_max)]
    assert all(key is not None for key in keys)
    assert len(set(keys)) == 5


def test_exact_offer_key_does_not_merge_tv_diagonals():
    def tv(title: str) -> Product:
        return Product(
            shop="mechta", sku=title, url="https://mechta.kz/x", price=300_000,
            title=title, brand="LG",
        )

    small = tv('Телевизор LG NanoCell 8 55"')
    large = tv('Телевизор LG NanoCell 8 65"')
    assert exact_offer_key(small) != exact_offer_key(large)
    assert exact_offer_key(small) is not None and exact_offer_key(large) is not None


def test_single_token_model_names_get_keys_without_merging_variants():
    """S10 / X40 Ultra / L10s Pro — модельные имена без MPN: ключ строится по
    названию, но поколение и Pro-версия остаются разными ключами."""
    def product(shop: str, title: str) -> Product:
        return Product(
            shop=shop, sku=title, url=f"https://{shop}.kz/x", price=100_000,
            title=title, brand=None,
        )

    s10 = product("mechta", "Робот-пылесос Roborock S10")
    s10_pro = product("shopkz", "Робот-пылесос Roborock S10 Pro")
    x40 = product("mechta", "Робот-пылесос Dreame X40 Ultra")
    x40_other = product("sulpak", "Пылесос Dreame X40 Ultra")
    l10s = product("mechta", "Робот-пылесос Xiaomi L10s Pro")
    l10s_2 = product("shopkz", "Робот-пылесос Xiaomi L10s Pro 2")

    assert model_key(s10) == "roborock:sig:s10"
    assert exact_offer_key(s10) == "roborock:sig:s10"
    assert model_key(x40) == model_key(x40_other)
    assert exact_offer_key(x40) == exact_offer_key(x40_other)
    assert model_key(s10) != model_key(s10_pro)
    assert exact_offer_key(l10s) != exact_offer_key(l10s_2)


def test_plus_suffix_is_part_of_model_name():
    """S20+ и S20 — разные модели: «+» нельзя терять при токенизации."""
    plus = Product(
        shop="sulpak", sku="1", url="https://sulpak.kz/1", price=139_990,
        title="Робот-пылесос Xiaomi S20+ White", brand="Xiaomi",
    )
    base = Product(
        shop="technodom", sku="2", url="https://technodom.kz/2", price=129_990,
        title="Робот-пылесос Xiaomi S20 Белый", brand="Xiaomi",
    )
    assert exact_offer_key(plus) == "xiaomi:sig:s20+/white"
    assert exact_offer_key(base) == "xiaomi:sig:s20/white"
    assert exact_offer_key(plus) != exact_offer_key(base)
