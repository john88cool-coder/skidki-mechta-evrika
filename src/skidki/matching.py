"""Межмагазинное сопоставление моделей электроники и расчёт рыночной медианы.

Вместо недоступных без прокси маркетплейсов (Kaspi/WB/Ozon) ориентиром служит
собственный пул из 6 розничных сетей РК (`mechta`, `evrika`, `shopkz`, `sulpak`,
`technodom`, `alser`): если одна и та же модель найдена минимум в 2 магазинах,
медиана их минимальных цен в наличии даёт объективный рыночный ориентир.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from statistics import median

from .models import Product

# Samsung SM-S928BZKDSKZ / SM-A556E/DS -> базовый код модели SM-S928B / SM-A556E
_SAMSUNG_RE = re.compile(r"\b(SM-[A-Z]\d{3}[A-Z]?)[A-Z0-9/]*\b", re.I)
# Полный токен Samsung с вариантным хвостом и/или суффиксом /DS (для exact-ключа)
_SAMSUNG_TOKEN_RE = re.compile(r"\b(SM-[A-Z]\d{3}[A-Z0-9]*(?:/[A-Z0-9]{1,4})?)\b", re.I)
# Apple MPN вида MYNF3HX/A, MU793RU/A, MGN63 -> 5-символьная база MYNF3, MU793, MGN63
_APPLE_REGIONAL_RE = re.compile(r"\b([A-Z]{2}[A-Z0-9]{3})(?:[A-Z]{1,2}/A)\b")
# Полный Apple-артикул с региональным суффиксом (для exact-ключа)
_APPLE_TOKEN_RE = re.compile(r"\b([A-Z]{2}[A-Z0-9]{3}[A-Z]{1,2}/A)\b", re.I)
# Общий заводской партномер: непрерывная цепочка групп через дефис
# (G614JV-N4071, WH-1000XM5, RZ04-02950100-R381, CT-1801-60). Цепочку берём
# целиком: обрезка до первой группы склеивала разные модели (CT-1801-60 vs -50).
_GENERIC_MPN_RE = re.compile(r"\b([A-Z0-9]{2,8}(?:-[A-Z0-9]{2,10})+)\b")

# Заводской артикул в скобках — самый частый способ у сетей КЗ:
# (MYQY3ZM/A), (SM-A075), (NH.QZ7ER.001), (E1SD2EA). Высокая точность:
# в скобках магазины держат код модели, а не описание.
_BRACKET_RE = re.compile(r"[\(\[\{]([^\)\]\}]{3,40})[\)\]\}]")
# Мусор в скобках: объёмы, стандарты, разъёмы, разрешения, упаковки.
_BRACKET_NOISE_RE = re.compile(
    r"(?:^|[\s-])(?:GB|ГБ|TB|ТБ|MAH|МАЧ|HZ|ГЦ|HDMI|DISPLAYPORT|DP|USB|TYPE-C|PACK|"
    r"WIFI|BLUETOOTH|BT|LTE|5G|4G|RJ-?45|SATA|PCI|NVME|SSD|RAM|ROM|RPM|"
    r"\d{3,4}[X×]\d{3,4})(?:$|[\s-])",
    re.I,
)

# Артикулы бытовой техники, записанные без дефиса (в скобках их ловит
# _BRACKET_RE, но встречаются и в самом заголовке).
_SAMSUNG_APPLIANCE_RE = re.compile(
    r"\b((?:QE|UE|WW|WF|WD|DV|RF|RS|RT|TQ|QA)\d{2}[A-Z0-9]{4,10})\b", re.I
)
_LG_MODEL_RE = re.compile(r"\b((?:OLED|QNED|NANO)\d{2}[A-Z]\d[A-Z0-9]*)\b", re.I)
# Бытовая техника LG без дефиса: стиральные F2V5HS0W, F4V5VS2W и т.п.
# Проверяется только при явном упоминании LG — иначе слишком общая схема.
_LG_APPLIANCE_RE = re.compile(r"\b(F\d[A-Z0-9]\d[A-Z0-9]{2}\d[A-Z0-9])\b", re.I)
_TEFAL_MODEL_RE = re.compile(r"\b((?:FV|RG|KO|TF|BL|VC|SW)\d{4}[A-Z0-9]{0,3})\b")
# Dyson: полные коды SV47/HD16/TP07/AM07/PH05. Серию «V15» намеренно не ловим:
# это имя линейки, а Detect/Absolute — разные комплектации с общим «V15».
_DYSON_MODEL_RE = re.compile(r"\b((?:SV|HD|TP|AM|PH)\d{2}[A-Z0-9]{0,5})\b", re.I)
# Bosch: стиральные WGA242X4OE, холодильники KGN39VL316, посудомойки SMS/SPS…
# Без дефиса, поэтому общий партномер их не ловит; проверяем при упоминании Bosch.
_BOSCH_MODEL_RE = re.compile(
    r"\b((?:WGA|WAT|WAW|WAN|WTX|WTH|WTV|KGN|KGE|KGV|KIR|SMS|SPS|SBE|HBG|HBA|"
    r"PKE|PIE)\d{2}[A-Z0-9]{3,10})\b",
    re.I,
)
# ASUS-ноутбуки вида M3402QA, X515EA, UM3402YA. Схема не должна обрезать
# дефисный артикул: G614JV-N4071 — это G614JV-N4071, а не G614JV.
_ASUS_MODEL_RE = re.compile(r"\b([A-Z]{1,2}\d{3,4}[A-Z]{2,3})(?![-A-Z0-9])")
# Lenovo: 82XV00MVRI и подобные (8 + серия + конфигурация).
_LENOVO_MODEL_RE = re.compile(r"\b(8[0-9][A-Z]{2}[A-Z0-9]{4,10})\b", re.I)
# Номер модели Apple без регионального суффикса: A1502, A2337, A2681.
_APPLE_A_MODEL_RE = re.compile(r"\b(A\d{4})\b", re.I)
# Голый код Apple без регионального суффикса: MYX13, MTUW3, MC8G4.
# Пять символов M + 4 алфанумерик, минимум две буквы после M: иначе «MX350»
# (видеокарта) и «M3402» (Lenovo) становились бы артикулами Apple.
_APPLE_BARE_RE = re.compile(r"\b(M[A-Z0-9]{4})\b", re.I)
# Контекст, в котором голый M-код вообще может быть артикулом Apple.
_APPLE_CONTEXT_RE = re.compile(
    r"\b(?:apple|iphone|ipad|macbook|imac|mac\s+mini|mac\s+studio|airpods|"
    r"apple\s+watch|эпл)\b",
    re.I,
)

# Аксессуар никогда не должен склеиться с основным устройством, даже если
# в его названии упомянут код телефона («Чехол для Galaxy S24 (SM-S928B)»).
_ACCESSORY_RE = re.compile(
    r"^\s*(?:чехол|чехлы|стекло|защитн\w*\s+(?:стекло|плёнк|пленк)|плёнк|пленк|"
    r"кабель|зарядн\w*|зарядка|ремешок|насадк|мешок|фильтр|браслет|держател|"
    r"подставк|сумк|кейс|аккумулятор|пульт|переходник|адаптер\s+питания|"
    r"case|cover|glass|film|cable|charger|strap|filter|bag|mount)",
    re.I,
)

_IGNORE_MPN_PREFIXES = (
    "WI-FI",
    "WIFI",
    "USB-",
    "TYPE-C",
    "MICRO-",
    "MINI-",
    "HDMI-",
    "DDR4-",
    "DDR5-",
    "CORE-",
    "RYZEN-",
    "GEN-",
)
_SPEC_NOISE_RE = re.compile(
    r"^(?:\d+(?:GB|ГБ|TB|ТБ|MAH|МАЧ|HZ|ГЦ|W|ВТ|MM|ММ|MP|МП)|"
    r"\d+/\d+(?:GB|ГБ)?|WIFI\d*|BT\d*|IP\d{2}|DDR\d|HDR\d*|"
    r"FULLHD|ULTRAHD|UHD|USB-?C|TYPE-?C|4K|8K|5G|LTE|(?:19|20)\d{2})$",
    re.I,
)

# Класс-токены железа и стандартов: описывают категорию/характеристику, а не
# конкретную модель производителя. Два разных ноутбука с одной видеокартой или
# два разных роутера одного WiFi-класса не должны получать один exact-ключ.
# GPU: RTX-3050/GTX-1650/RX-6600; WiFi-стандарты: AX-3000/AX1800/AC-1200.
_CLASS_TOKEN_RE = re.compile(
    r"^(?:(?:RTX|GTX|ARC|RX|GT)[\s-]?\d{3,4}[A-Z]{0,2}|"
    r"(?:AX|AC|ADSL|WIFI)[\s-]?\d{3,5})$",
    re.I,
)

_STORAGE_RE = re.compile(r"(?:\b\d{1,2}\s*[/+]\s*)?(\d{1,4})\s*(GB|ГБ|TB|ТБ)\b", re.I)

# Комплектация для exact-ключа: ОЗУ/накопитель, диагональ, размер (часы, мм),
# мощность и цвет. Без этого «4/128GB» и «6/128GB» или 42mm и 46mm склеивались.
# Первая альтернатива — пара ОЗУ/накопитель в любой записи: 8/256, 8+256,
# 8GB/256GB, 8 ГБ / 256 ГБ; вторая — одиночный объём (256GB, 1 ТБ).
_VARIANT_STORAGE_RE = re.compile(
    r"(?:\b(\d{1,2})\s*(?:GB|ГБ)?\s*[/+]\s*(\d{1,4})\s*(GB|ГБ|TB|ТБ)\b)"
    r"|(?:\b(\d{1,4})\s*(GB|ГБ|TB|ТБ)\b)",
    re.I,
)
# ОЗУ отдельным словом: 8GB RAM / 8 ГБ ОЗУ.
_VARIANT_RAM_RE = re.compile(r"\b(\d{1,2})\s*(?:GB|ГБ)\s*(?:RAM|ОЗУ)\b", re.I)
_VARIANT_SCREEN_RE = re.compile(r'\b(\d{2}(?:[.,]\d)?)\s*(?:"|”|″|дюйм\w*|inch(?:es)?)', re.I)
_VARIANT_MM_RE = re.compile(r"\b(\d{2})\s*(?:MM|ММ)\b", re.I)
_VARIANT_POWER_RE = re.compile(r"\b(\d{3,4})\s*(?:W|ВТ)\b", re.I)

# Синонимы цветов RU↔EN → канонический токен. Группы намеренно узкие:
# graphite ≠ black, titanium ≠ silver — разные цвета не должны сливаться.
_COLOR_GROUPS: dict[str, frozenset[str]] = {
    "black": frozenset({"черный", "чёрный", "черная", "black", "midnight", "obsidian"}),
    "white": frozenset({"белый", "белая", "white", "starlight", "porcelain"}),
    "gray": frozenset({"серый", "серая", "gray", "grey"}),
    "silver": frozenset({"серебристый", "серебро", "silver"}),
    "graphite": frozenset({"графитовый", "графит", "graphite"}),
    "blue": frozenset({"синий", "синяя", "голубой", "blue", "navy"}),
    "green": frozenset({"зеленый", "зелёный", "зеленая", "green", "olive", "mint"}),
    "red": frozenset({"красный", "красная", "red", "coral"}),
    "pink": frozenset({"розовый", "розовая", "pink"}),
    "purple": frozenset({"фиолетовый", "сиреневый", "purple", "violet", "lavender"}),
    "gold": frozenset({"золотой", "золото", "gold"}),
    "titanium": frozenset({"титановый", "титан", "titanium", "natural", "desert"}),
    "beige": frozenset({"бежевый", "beige", "cream"}),
    "orange": frozenset({"оранжевый", "orange"}),
    "yellow": frozenset({"желтый", "жёлтый", "yellow"}),
}
_COLOR_WORDS = frozenset(word for group in _COLOR_GROUPS.values() for word in group)
# Для отпечатка комплектации связь значима (5G ≠ LTE, Wi-Fi ≠ LTE).
_CONNECTIVITY_WORDS = frozenset({"wifi", "5g", "4g", "lte", "bt"})

_STOP_WORDS = frozenset(
    {
        "смартфон", "телефон", "сотовый", "мобильный", "ноутбук", "ультрабук",
        "планшет", "телевизор", "наушники", "беспроводные", "проводные", "гарнитура",
        "смарт", "часы", "умные", "пылесос", "робот", "вертикальный", "холодильник",
        "стиральная", "машина", "кофемашина", "микроволновая", "печь", "кондиционер",
        "монитор", "игровой", "игровая", "консоль", "приставка", "колонка", "портативная",
        # Прочие типы товаров: описание категории, а не модель.
        "роутер", "маршрутизатор", "коммутатор", "клавиатура", "мышь", "коврик",
        "проектор", "объектив", "фотоаппарат", "камера", "принтер", "сканер", "мфу",
        "саундбар", "ресивер", "усилитель", "увлажнитель", "очиститель", "осушитель",
        "обогреватель", "вентилятор", "чайник", "утюг", "блендер", "соковыжималка",
        "вытяжка", "плита", "духовка", "посудомоечная", "сушильная", "морозильная",
        "кофеварка", "капучинатор", "мультиварка", "скороварка", "тостер", "фен",
        "триммер", "эпилятор", "щетка", "весы", "электрическая", "электрический",
        "ручной", "ручная", "аккумуляторный", "сетевой", "погружной", "стационарный",
        "черный", "чёрный", "белый", "серый", "синий", "голубой", "зеленый", "зелёный",
        "красный", "розовый", "желтый", "жёлтый", "фиолетовый", "сиреневый", "бежевый",
        "серебристый", "серебро", "золотой", "золото", "графитовый", "графит",
        "титановый", "титан", "темно", "тёмно", "светло", "небесно",
        "black", "white", "gray", "grey", "silver", "gold", "blue", "green", "pink",
        "purple", "violet", "yellow", "red", "midnight", "starlight", "graphite",
        "titanium", "natural", "desert", "space", "cosmic", "awesome", "phantom",
        "cream", "lavender", "mint", "coral", "navy", "olive", "obsidian", "porcelain",
        "dual", "sim", "esim", "5g", "4g", "lte", "wifi", "wi", "fi", "nfc",
        "galaxy", "redmi", "poco",
        "gb", "гб", "tb", "тб", "ram", "ssd", "hdd",
        # Единицы измерения: сами по себе модель не описывают, а запись
        # «27 дюймов» и «27"» должна давать одинаковый отпечаток.
        "дюйм", "дюйма", "дюймов", "дюймы", "вт", "кг", "гц", "мм", "mah", "мач",
    }
)


def _is_meaningless_compound(token: str) -> bool:
    """Токен целиком из служебных слов: «робот-пылесос», «wi-fi», «full-hd».

    Дефисные типы товаров не должны попадать в отпечаток модели: иначе
    «Робот-пылесос Dreame X40» и «Пылесос Dreame X40» не склеиваются.
    """
    parts = [part for part in re.split(r"[-.]", token) if part]
    return bool(parts) and all(
        part in _STOP_WORDS or _SPEC_NOISE_RE.match(part) for part in parts
    )


def _apple_bare_code(value: str) -> str | None:
    """Голый M-код Apple (MYX13, MTUW3, MC8G4) или None.

    5 символов, минимум две буквы после M: «MX350»/«M3402» не артикулы.
    """
    candidate = value.strip().upper()
    if not _APPLE_BARE_RE.fullmatch(candidate):
        return None
    if sum(ch.isalpha() for ch in candidate) < 3:
        return None
    return candidate


def _find_apple_bare_code(text: str) -> str | None:
    for match in _APPLE_BARE_RE.finditer(text.upper()):
        code = _apple_bare_code(match.group(1))
        if code:
            return code
    return None


def _is_strong_model_token(token: str) -> bool:
    """Короткий, но однозначный код модели: S10, X40, L10s, A55.

    Одиночный токен модели допустим, только если в нём есть и буквы, и цифры:
    «55» (диагональ) моделью не считается.
    """
    return (
        len(token) >= 3
        and any(ch.isalpha() for ch in token)
        and any(ch.isdigit() for ch in token)
        and not _SPEC_NOISE_RE.match(token)
        and not _CLASS_TOKEN_RE.match(token)
    )


def _is_accessory(title: str) -> bool:
    """Название начинается с типа аксессуара, а не с устройства."""
    return bool(_ACCESSORY_RE.match(title))


def _looks_like_article(value: str) -> bool:
    """Похоже ли содержимое скобок на артикул производителя.

    Требуем буквы И цифры, без пробелов, не объём/стандарт/разъём и не
    разрешение экрана — иначе «(Wi-Fi 6)», «(1920x1080)» и «(2-PACK)»
    становились бы «моделью».
    """
    candidate = value.strip().upper()
    if len(candidate) < 4 or any(ch.isspace() for ch in candidate):
        return False
    if not (any(ch.isalpha() for ch in candidate) and any(ch.isdigit() for ch in candidate)):
        return False
    if _BRACKET_NOISE_RE.search(candidate) or _SPEC_NOISE_RE.match(candidate):
        return False
    return True


def _bracket_article(title: str) -> str | None:
    """Первый артикул в скобках: (MYQY3ZM/A), (SM-A075), (NH.QZ7ER.001)."""
    for match in _BRACKET_RE.finditer(title):
        candidate = match.group(1).strip().upper()
        if _looks_like_article(candidate):
            return candidate
    return None


def bracket_article(title: str) -> str | None:
    """Артикул производителя в скобках из названия — для парсеров.

    Магазины кладут сюда заводской код: (MYQY3ZM/A), (SM-A075), (NH.QZ7ER.001).
    Возвращаем как записано (без канонизации): поле mpn хранит код магазина,
    а канонизация для сопоставления делается в extract_mpn.
    """
    if _is_accessory(title):
        return None
    return _bracket_article(title)


def _canonical_mpn(token: str) -> str:
    """Канонизация артикула: Samsung/Apple — база модели, остальное как есть."""
    upper = token.strip().upper()
    m_sam = _SAMSUNG_RE.search(upper)
    if m_sam:
        return m_sam.group(1).upper()
    m_app = _APPLE_REGIONAL_RE.search(upper)
    if m_app:
        return m_app.group(1).upper()
    return re.sub(r"\s+", "", upper)


def _article_token(raw: str) -> str | None:
    """Артикул из «грязного» поля: магазины пишут в mpn и «KN4N TITANIUM»,
    и «X688B 4+64GB». Берём код-токен, а не всю строку, иначе один и тот же
    товар у двух сетей получал разные ключи («KN4N» против «KN4N TITANIUM»).
    Samsung/Apple-коды ищутся по всей строке — они однозначны."""
    if not raw:
        return None
    text = re.sub(r"[\s_]+", " ", raw.strip()).upper()
    if not text:
        return None
    m = _SAMSUNG_TOKEN_RE.search(text)
    if m:
        return m.group(1).upper()
    m = _APPLE_TOKEN_RE.search(text)
    if m:
        return m.group(1).upper()
    for token in text.split(" "):
        if not _looks_like_article(token):
            continue
        if _CLASS_TOKEN_RE.match(token):
            continue
        return token
    return None


def _clean_explicit_mpn(raw: str) -> str | None:
    token = _article_token(raw)
    if token is None:
        return None
    return _canonical_mpn(token)


def extract_mpn(title: str, explicit_mpn: str | None = None) -> str | None:
    """Извлекает канонический заводской партномер из поля mpn или заголовка.

    Аксессуары (чехол, стекло, кабель…) артикулом устройства не считаются:
    иначе «Чехол для Galaxy S24 (SM-S928B)» склеился бы с самим смартфоном.
    """
    if _is_accessory(title):
        return None
    if explicit_mpn:
        explicit = _clean_explicit_mpn(explicit_mpn)
        if explicit:
            return explicit

    upper = title.upper()
    m_sam = _SAMSUNG_RE.search(upper)
    if m_sam:
        return m_sam.group(1).upper()

    m_app = _APPLE_REGIONAL_RE.search(upper)
    if m_app:
        return m_app.group(1).upper()

    # Артикул в скобках — самый точный источник после поля mpn.
    bracket = _bracket_article(title)
    if bracket:
        return _canonical_mpn(bracket)

    # Артикулы бытовой техники без дефиса.
    for pattern in (_SAMSUNG_APPLIANCE_RE, _LG_MODEL_RE, _TEFAL_MODEL_RE):
        m = pattern.search(upper)
        if m:
            return m.group(1).upper()
    lowered = title.casefold()
    # Брендовые схемы без дефиса проверяем только при явном упоминании бренда:
    # схемы слишком общие, чтобы срабатывать на чужой технике.
    if re.search(r"\blg\b", lowered):
        m = _LG_APPLIANCE_RE.search(upper)
        if m:
            return m.group(1).upper()
    if "bosch" in lowered or "бош" in lowered:
        m = _BOSCH_MODEL_RE.search(upper)
        if m:
            return m.group(1).upper()
    if re.search(r"\basus\b", lowered):
        m = _ASUS_MODEL_RE.search(upper)
        if m:
            return m.group(1).upper()
    if "lenovo" in lowered:
        m = _LENOVO_MODEL_RE.search(upper)
        if m:
            return m.group(1).upper()
    if _APPLE_CONTEXT_RE.search(title):
        m = _APPLE_A_MODEL_RE.search(upper)
        if m:
            return m.group(1).upper()
        bare = _find_apple_bare_code(upper)
        if bare:
            return bare
    # Dyson — только при явном упоминании бренда: «V15» сам по себе слишком общий.
    if "dyson" in lowered or "дайсон" in lowered:
        m = _DYSON_MODEL_RE.search(upper)
        if m:
            return m.group(1).upper()

    for match in _GENERIC_MPN_RE.finditer(upper):
        candidate = match.group(1)
        if candidate.startswith(_IGNORE_MPN_PREFIXES):
            continue
        if _SPEC_NOISE_RE.match(candidate) or _CLASS_TOKEN_RE.match(candidate):
            continue
        if any(ch.isalpha() for ch in candidate) and any(ch.isdigit() for ch in candidate):
            return candidate
    return None


def _normalize_brand(brand: str | None, title: str) -> str | None:
    if brand and brand.strip():
        b = brand.strip().casefold()
        if b in ("redmi", "xiaomi"):
            return "xiaomi"
        return re.sub(r"[^a-z0-9а-яё]+", "", b) or None
    lowered = title.casefold()
    for known in (
        "apple", "samsung", "xiaomi", "huawei", "honor", "asus", "lenovo",
        "sony", "lg", "dyson", "roborock", "dreame", "bosch", "tefal",
    ):
        if re.search(rf"\b{known}\b", lowered):
            return known
    return None


def _extract_storage_gb(title: str) -> int | None:
    matches = list(_STORAGE_RE.finditer(title))
    if not matches:
        return None
    # Берём наибольший объём (в записи 12/256GB или 16GB/512GB это накопитель, а не ОЗУ)
    values_gb: list[int] = []
    for m in matches:
        num = int(m.group(1))
        unit = m.group(2).upper()
        gb = num * 1024 if unit in ("TB", "ТБ") else num
        if gb >= 32:
            values_gb.append(gb)
    return max(values_gb) if values_gb else None


def model_key(product: Product) -> str | None:
    """Канонический ключ модели для группировки предложений разных магазинов."""
    if _is_accessory(product.title):
        return None
    brand = _normalize_brand(product.brand, product.title)
    if not brand:
        return None

    mpn = extract_mpn(product.title, product.mpn)
    if mpn:
        return f"{brand}:mpn:{mpn}"

    storage_gb = _extract_storage_gb(product.title)
    cleaned = re.sub(r"\b\d{1,2}\s*/\s*\d{2,4}\s*(?:GB|ГБ|TB|ТБ)\b", " ", product.title, flags=re.I)
    cleaned = _STORAGE_RE.sub(" ", cleaned)
    # Единицы без пробела (42mm, 1600W, 1600Вт) отделяем от числа: «42 мм» и
    # «42mm» должны давать один и тот же токен 42, а не «42» против «42mm».
    cleaned = re.sub(r"(?<=\d)\s*(?:MM|ММ|W|ВТ)\b", " ", cleaned, flags=re.I)
    raw_tokens = re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9+]+", cleaned.casefold())
    tokens = [
        tok
        for tok in raw_tokens
        if tok not in _STOP_WORDS
        and tok != brand
        and not _SPEC_NOISE_RE.match(tok)
    ]
    if len(tokens) > 6:
        return None
    if len(tokens) < 2:
        # Одиночный код модели (Roborock S10, Dreame X40) — валиден, но тогда
        # диагональ/мощность обязаны войти в ключ: иначе 55" и 65" одной серии
        # телевизоров слились бы в одну «модель».
        if not (len(tokens) == 1 and _is_strong_model_token(tokens[0])):
            return None
    if not any(any(ch.isdigit() for ch in tok) for tok in tokens):
        return None
    sig = "-".join(tokens[:5])
    suffix = f":{storage_gb}gb" if storage_gb else ""
    if len(tokens) == 1:
        for variant in _variant_tokens(product.title):
            if variant.endswith(("in", "mm", "w")):
                suffix += f"/{variant}"
    return f"{brand}:sig:{sig}{suffix}"


def marketplace_medians(products: Iterable[Product]) -> dict[str, int]:
    """Возвращает `identity -> рыночная медиана` для моделей из >= 2 магазинов."""
    clusters: dict[str, list[Product]] = {}
    for product in products:
        if not product.in_stock or product.price <= 0:
            continue
        key = model_key(product)
        if key:
            clusters.setdefault(key, []).append(product)

    medians_by_identity: dict[str, int] = {}
    for group in clusters.values():
        best_per_shop: dict[str, int] = {}
        for p in group:
            prev = best_per_shop.get(p.shop)
            if prev is None or p.price < prev:
                best_per_shop[p.shop] = p.price
        if len(best_per_shop) < 2:
            continue
        med = int(round(median(best_per_shop.values())))
        for p in group:
            medians_by_identity[p.identity] = med
    return medians_by_identity


def _title_article(brand: str, upper_title: str) -> str | None:
    """Полный артикул производителя, записанный в самом заголовке (поле mpn
    заполнено не у всех магазинов). Сначала — артикул в скобках (самый точный),
    затем брендовые схемы Samsung/Apple/LG/Bosch/ASUS/Lenovo/Tefal/Dyson,
    остальные — общий партномер с дефисом. Токены связи (WIFI6, DDR5-...) и
    объёмы памяти артикулом не считаются."""
    if brand == "samsung":
        m = _SAMSUNG_TOKEN_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    if brand == "apple":
        m = _APPLE_TOKEN_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    bracket = _bracket_article(upper_title)
    if bracket:
        if brand == "samsung":
            m = _SAMSUNG_TOKEN_RE.fullmatch(bracket)
            if m:
                return m.group(1).upper()
            return bracket if _SAMSUNG_APPLIANCE_RE.fullmatch(bracket) else None
        if brand == "apple":
            m = _APPLE_TOKEN_RE.fullmatch(bracket)
            if m:
                return m.group(1).upper()
            return _apple_bare_code(bracket)
        return bracket
    if brand == "samsung":
        m = _SAMSUNG_APPLIANCE_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    if brand == "apple":
        m = _APPLE_A_MODEL_RE.search(upper_title)
        if m:
            return m.group(1).upper()
        bare = _find_apple_bare_code(upper_title)
        if bare:
            return bare
    if brand == "lg":
        m = _LG_MODEL_RE.search(upper_title) or _LG_APPLIANCE_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    if brand == "bosch":
        m = _BOSCH_MODEL_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    if brand == "asus":
        m = _ASUS_MODEL_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    if brand == "lenovo":
        m = _LENOVO_MODEL_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    if brand == "tefal":
        m = _TEFAL_MODEL_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    if brand == "dyson":
        m = _DYSON_MODEL_RE.search(upper_title)
        if m:
            return m.group(1).upper()
    for match in _GENERIC_MPN_RE.finditer(upper_title):
        candidate = match.group(1)
        if candidate.startswith(_IGNORE_MPN_PREFIXES) or _SPEC_NOISE_RE.match(candidate):
            continue
        # Класс-токен (RTX-3050, AX-3000) — характеристика, а не артикул модели.
        if _CLASS_TOKEN_RE.match(candidate):
            continue
        if any(ch.isalpha() for ch in candidate) and any(ch.isdigit() for ch in candidate):
            return candidate
    return None


def _mpn_article(brand: str, mpn: str | None) -> str | None:
    """Полный артикул из поля mpn: безопасная нормировка регистра и пробелов,
    вариантные хвосты и региональные суффиксы сохраняются. Числовые SKU
    продавца, слова без цифр и класс-токены (RTX-3050, AX-3000) артикулом
    не считаются. «Грязное» поле («KN4N TITANIUM», «X688B 4+64GB») сводится
    к код-токену, чтобы код совпал с тем, что другая сеть пишет в скобках."""
    token = _article_token(mpn or "")
    if token is None:
        return None
    if brand == "samsung":
        m = _SAMSUNG_TOKEN_RE.fullmatch(token)
        if m:
            return m.group(1).upper()
        # Бытовая техника Samsung: WW80AGAS21AE и подобные — полный код SKU.
        if _SAMSUNG_APPLIANCE_RE.fullmatch(token):
            return token
        return None
    if brand == "apple":
        m = _APPLE_TOKEN_RE.fullmatch(token)
        if m:
            return m.group(1).upper()
        return _apple_bare_code(token)
    return token


def _variant_pinned(brand: str, code: str) -> bool:
    """Артикул сам различает варианты семейства: полный код Samsung и Apple
    несёт хвост цвета/региона (SM-S928BZKDSKZ, MYNF3HX/A). Запись вида
    SM-S931B — общий код семейства, комплектацию он не задаёт."""
    if brand == "samsung":
        m = _SAMSUNG_RE.fullmatch(code)
        # SM-S931B — общий код семейства (комплектацию не задаёт); полный
        # SM-S928BZKDSKZ и коды бытовой техники (WW80AGAS21AE) — задают.
        return not m or m.group(1).upper() != code
    if brand == "apple":
        m = _APPLE_TOKEN_RE.fullmatch(code)
        if m:
            return len(code) > 5
        # Голый код Apple (MYX13) — конкретный SKU, региональный суффикс не нужен.
        return _apple_bare_code(code) is not None
    return True


def _variant_tokens(title: str) -> list[str]:
    """Нормированные варианты комплектации: ram/storage/дюймы/мм/Вт/цвет.

    «8/256GB», «8+256», «256 ГБ», «1 ТБ» → одни и те же токены; «55"» и
    «55 дюймов» → «55in»; «черный» и «black» → «black». Это позволяет
    склеить один товар у сетей с русской и английской записью — и не даёт
    склеить 4/128GB с 6/128GB или 42mm с 46mm.
    """
    text = title.casefold()
    out: list[str] = []
    ram: int | None = None
    gb: int | None = None
    for match in _VARIANT_STORAGE_RE.finditer(text):
        if match.group(1):
            ram = int(match.group(1))
            num, unit = int(match.group(2)), match.group(3).upper()
        else:
            num, unit = int(match.group(4)), match.group(5).upper()
        size = num * 1024 if unit in ("TB", "ТБ") else num
        if size >= 32:
            gb = max(gb or 0, size)
    if ram is None:
        ram_match = _VARIANT_RAM_RE.search(text)
        if ram_match:
            ram = int(ram_match.group(1))
    if ram:
        out.append(f"ram{ram}")
    if gb:
        out.append(f"{gb}gb")
    screen = _VARIANT_SCREEN_RE.search(text)
    if screen:
        out.append(f"{screen.group(1).replace(',', '.')}in")
    mm = _VARIANT_MM_RE.search(title.upper())
    if mm:
        out.append(f"{mm.group(1)}mm")
    power = _VARIANT_POWER_RE.search(title.upper())
    if power:
        out.append(f"{power.group(1)}w")
    words = set(re.findall(r"[a-zа-яё]+", text))
    for color, synonyms in _COLOR_GROUPS.items():
        if words & synonyms:
            out.append(color)
            break
    return out


def _strict_signature(product: Product, brand: str) -> str | None:
    """Отпечаток модели и комплектации, когда артикула нет ни в mpn, ни в title.

    Требует совпадения ВСЕХ значимых токенов названия (модель, поколение,
    Pro/Max/Lite) и нормированных вариантов (память, диагональ, цвет).
    Свободнее, чем артикул, но строже signature-ключа: любые отличия —
    разные ключи. Поэтому не даёт склеить Pro и Pro Max, 128 и 256, 55" и 65".
    """
    title = product.title
    variants = _variant_tokens(title)
    cleaned = _BRACKET_RE.sub(" ", title)
    cleaned = re.sub(r"\b\d{1,2}\s*[/+]\s*\d{1,4}\s*(?:GB|ГБ|TB|ТБ)\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\b\d{1,4}\s*(?:GB|ГБ|TB|ТБ)\b", " ", cleaned, flags=re.I)
    # Диагональ/размер/мощность уже вошли в variants; в токенах они не нужны,
    # иначе «27"» и «27 дюймов» давали бы разные отпечатки.
    cleaned = _VARIANT_SCREEN_RE.sub(" ", cleaned)
    cleaned = _VARIANT_MM_RE.sub(" ", cleaned)
    cleaned = _VARIANT_POWER_RE.sub(" ", cleaned)
    tokens = [
        token
        for token in re.findall(
            r"[a-zA-Zа-яА-ЯёЁ0-9+]+(?:[-.][a-zA-Zа-яА-ЯёЁ0-9+]+)*", cleaned.casefold()
        )
        if (token.isdigit() or len(token) >= 2)
        and token not in _COLOR_WORDS
        and token != brand
        and (
            token in _CONNECTIVITY_WORDS
            or (token not in _STOP_WORDS and not _SPEC_NOISE_RE.match(token))
        )
        and not _is_meaningless_compound(token)
        and not _CLASS_TOKEN_RE.match(token)
    ]
    substantive = [token for token in tokens if token not in _CONNECTIVITY_WORDS]
    if not substantive:
        return None
    if len(tokens) < 2:
        # Одиночный код модели (Roborock S10, Dreame X40) допустим: в нём есть
        # и буквы, и цифры. «55» (диагональ) и «5g» (связь) — не модель.
        if not (len(substantive) == 1 and _is_strong_model_token(substantive[0])):
            return None
    if not any(any(ch.isdigit() for ch in token) for token in tokens):
        return None
    suffix = "/" + "/".join(variants) if variants else ""
    return f"{brand}:sig:" + "-".join(tokens) + suffix


def exact_offer_key(product: Product) -> str | None:
    """Подтверждённый ключ «той же комплектации» для публичного блока офферов.

    Приоритет — заводской артикул: полный код с вариантным хвостом
    (SM-S928BZKDSKZ, MYNF3HX/A) комплектацию задаёт сам; общий код семейства
    (SM-S931B) требует совпадения нормированной комплектации (память, ОЗУ,
    диагональ/размер, мощность, цвет — RU↔EN синонимы сводятся к одному
    токену). Если артикула нет ни в mpn, ни в заголовке, используется строгий
    отпечаток: все значимые слова модели и те же варианты. Любое отличие —
    разные ключи, поэтому Pro не склеится с Pro Max, 128 с 256, 55" с 65".

    Аксессуары ключа не получают: чехол с упомянутым кодом телефона не должен
    попадать в офферы самого телефона.
    """
    if _is_accessory(product.title):
        return None
    brand = _normalize_brand(product.brand, product.title)
    if not brand:
        return None
    upper = re.sub(r"\s+", " ", product.title).upper()
    t_code = _title_article(brand, upper)
    m_code = _mpn_article(brand, product.mpn)
    if t_code and m_code:
        # Два подтверждения: они должны описывать одну модель (одно — усечённая
        # запись другого); расходятся варианты — характеристики конфликтуют.
        if not (t_code == m_code or t_code.startswith(m_code) or m_code.startswith(t_code)):
            return None
        code = t_code if len(t_code) >= len(m_code) else m_code
    else:
        code = t_code or m_code
    if not code:
        return _strict_signature(product, brand)
    if _variant_pinned(brand, code):
        return f"{brand}:{code}"
    variants = _variant_tokens(product.title)
    if not variants:
        return None  # семейство с общим артикулом без варианта — не подтверждено
    return f"{brand}:{code}/" + "/".join(variants)
