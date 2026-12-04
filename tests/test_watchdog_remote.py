from datetime import UTC, datetime, timedelta

import httpx

from skidki import crawler, storage
from skidki.config import Rules, Settings
from skidki.models import Product


class FakeNotifier:
    confirms_delivery = False

    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, text, buttons=None):
        self.sent.append(text)


def test_watchdog_checks_remote_local_snapshot_for_mechta(tmp_path, monkeypatch):
    db = tmp_path / "wd.sqlite3"
    now = datetime.now(UTC)
    with storage.connect(db) as conn:
        storage.record_crawl(conn, "evrika", 3_000, True, None, now - timedelta(hours=1))

    stale_crawl = (now - timedelta(hours=11)).isoformat(timespec="seconds")

    def fake_get(url, **kwargs):
        payload = {
            "updated_at": stale_crawl,
            "shops": [{"name": "mechta", "last_crawl": stale_crawl, "item_count": 7500, "status": "ok"}],
            "deals": [],
            "stats": {"total_products": 7500, "total_deals": 0, "avg_discount": 0},
        }
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx, "get", fake_get)
    notifier = FakeNotifier()
    alerted = crawler.send_watchdog(
        notifier,
        max_age_hours=6.0,
        shops=["evrika"],
        db_path=db,
        remote_url="https://example.github.io/skidki/data/local/latest.json",
        remote_shops=["mechta"],
    )
    assert alerted is True
    assert len(notifier.sent) == 1
    assert "Мечта" in notifier.sent[0]


def test_run_once_imports_remote_prefs_before_evaluating_and_filtering_muted(tmp_path, monkeypatch):
    db = tmp_path / "cloud_sync.sqlite3"

    def fake_get(url, **kwargs):
        return httpx.Response(
            200,
            json={
                "muted": ["tv"],
                "watches": [{"id": 1, "query": "PlayStation 5", "max_price": 260_000, "shop": None, "created_at": "2026-11-12T00:00:00Z"}],
            },
        )

    async def fake_collect(shops, config):
        return [
            (
                "shopkz",
                [
                    Product(shop="shopkz", sku="ps5", title="Игровая приставка Sony PlayStation 5 Slim", price=249_990, url="https://shop.kz/ps5", group="other"),
                    Product(shop="shopkz", sku="tv1", title="Телевизор LG OLED55", price=400_000, old_price=600_000, url="https://shop.kz/tv1", group="tv"),
                ],
                None,
            )
        ]

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(crawler, "collect", fake_collect)
    monkeypatch.setattr(crawler, "load_rules", lambda: Rules())

    notifier = FakeNotifier()
    cfg = Settings(prefs_url="https://example.github.io/skidki/data/local/prefs.json")
    count = crawler.run_once(notifier, shops=["shopkz"], config=cfg, db_path=db)
    assert count >= 1
    assert len(notifier.sent) == 1
    # PS5 по watch попала в сводку, а выключенная группа tv отфильтрована!
    assert "PlayStation 5" in notifier.sent[0]
    assert "OLED55" not in notifier.sent[0]


# ==================== SEC-06: лимит размера удалённых ответов ====================


def test_remote_prefs_rejects_oversized_response(tmp_path, monkeypatch):
    """prefs.json больше 1 МБ не читается и не импортируется."""
    db = tmp_path / "big_prefs.sqlite3"
    body = b'{"muted": [' + b'"x",' * 400_000 + b'"y"]}'
    assert len(body) > crawler.REMOTE_PREFS_MAX_BYTES

    def fake_get(url, **kwargs):
        return httpx.Response(200, content=body, headers={"Content-Length": str(len(body))})

    monkeypatch.setattr(httpx, "get", fake_get)
    with storage.connect(db) as conn:
        assert crawler.sync_remote_prefs(conn, "https://example/prefs.json") is False
        assert conn.execute("SELECT COUNT(*) FROM muted").fetchone()[0] == 0


def test_remote_prefs_accepts_normal_payload(tmp_path, monkeypatch):
    db = tmp_path / "ok_prefs.sqlite3"

    def fake_get(url, **kwargs):
        return httpx.Response(200, json={"muted": ["tv"], "watches": []})

    monkeypatch.setattr(httpx, "get", fake_get)
    with storage.connect(db) as conn:
        assert crawler.sync_remote_prefs(conn, "https://example/prefs.json") is True
        assert "tv" in storage.muted_groups(conn)


def test_watchdog_remote_rejects_oversized_snapshot(tmp_path, monkeypatch):
    """Срез сторожа больше 4 МБ не разбирается: сторожа не заваливаем OOM."""
    db = tmp_path / "big_remote.sqlite3"
    body = b'{"shops": [' + b'{"name": "mechta"},' * 300_000 + b'{"name": "mechta"}]}'
    assert len(body) > crawler.WATCHDOG_REMOTE_MAX_BYTES

    now = datetime.now(UTC)
    with storage.connect(db) as conn:
        storage.record_crawl(conn, "evrika", 3_000, True, None, now - timedelta(hours=1))

    def fake_get(url, **kwargs):
        return httpx.Response(200, content=body, headers={"Content-Length": str(len(body))})

    monkeypatch.setattr(httpx, "get", fake_get)
    notifier = FakeNotifier()
    # evrika свежая; mechta в перегруженном срезе не разобрана — остаётся неизвестной.
    alerted = crawler.send_watchdog(
        notifier,
        max_age_hours=6.0,
        shops=["evrika"],
        db_path=db,
        remote_url="https://example/latest.json",
        remote_shops=["mechta"],
    )
    assert alerted is True
    assert "Мечта" in notifier.sent[0]


def test_bounded_json_streams_and_caps(monkeypatch):
    """Боевой путь: httpx.stream читается чанками, остаток при превышении не читается."""
    chunks_read: list[int] = []

    class FakeStream:
        status_code = 200
        headers: dict[str, str] = {}

        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self):
            for i in range(100):
                chunks_read.append(i)
                yield b"{" + b"x" * 1022 + b"}?,"  # >1 КБ за чанк

    monkeypatch.setattr(httpx, "stream", FakeStream)
    assert crawler._bounded_json("https://example/x.json", 4096, timeout=1.0) is None
    assert len(chunks_read) < 100


def test_content_length_check_is_not_swallowed_by_value_error(tmp_path, monkeypatch):
    """Объявленный Content-Length больше лимита — отказ даже при коротком теле.

    ResponseTooLarge наследует ValueError, поэтому проверка заголовка не должна
    стоять внутри `except ValueError` — иначе она молча пропускается.
    """
    db = tmp_path / "declared.sqlite3"

    def fake_get(url, **kwargs):
        # Тело маленькое, но заголовок обещает гигабайты: читать нечего.
        return httpx.Response(
            200, content=b'{"muted": []}', headers={"Content-Length": str(10**10)}
        )

    monkeypatch.setattr(httpx, "get", fake_get)
    with storage.connect(db) as conn:
        assert crawler.sync_remote_prefs(conn, "https://example/prefs.json") is False
