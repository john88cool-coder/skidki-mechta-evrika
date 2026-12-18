import asyncio
import logging
from datetime import timedelta

import pytest
from conftest import T0, product

from skidki import crawler, storage
from skidki.config import Rules, Settings, Thresholds


def test_collapsed_crawl_marks_crawl_not_ok_and_preserves_baseline(conn):
    storage.record_crawl(conn, "mechta", 100, True, None, T0)
    collapsed = [product(10_000 * i, sku=str(i)) for i in range(1, 11)]  # 10 < 100 * 0.5

    _, breakages_1 = crawler.process(
        conn, [("mechta", collapsed, None)], Rules(), Thresholds(), T0 + timedelta(hours=2)
    )
    assert len(breakages_1) == 1
    assert storage.last_crawl_ok(conn, "mechta") is False
    # Эталон 100 позиций НЕ должен затереться значением 10!
    assert storage.previous_item_count(conn, "mechta") == 100

    # Пока обход остаётся схлопнутым (12 позиций < 100 * 0.5), повторной тревоги нет,
    # и эталон всё ещё 100 (раньше 12 >= 10 * 0.5 молча считалось «нормой»!).
    still_collapsed = [product(10_000 * i, sku=str(i)) for i in range(1, 13)]
    _, breakages_2 = crawler.process(
        conn, [("mechta", still_collapsed, None)], Rules(), Thresholds(), T0 + timedelta(hours=4)
    )
    assert breakages_2 == []
    assert storage.last_crawl_ok(conn, "mechta") is False
    assert storage.previous_item_count(conn, "mechta") == 100


def test_fetch_shop_enforces_per_shop_timeout_and_redacts_bot_token(monkeypatch):
    class HangingShop:
        @staticmethod
        async def fetch(context, config):
            await asyncio.sleep(5)
            return []

    class LeakingShop:
        @staticmethod
        async def fetch(context, config):
            raise RuntimeError("GET https://api.telegram.org/bot123456789:AAH_secretToken-99/sendMessage failed")

    monkeypatch.setitem(crawler.REGISTRY, "hang", HangingShop)
    monkeypatch.setitem(crawler.REGISTRY, "leak", LeakingShop)

    cfg = Settings(shop_timeout_s=0.05)
    name, items, err = asyncio.run(crawler._fetch_shop(None, "hang", cfg))
    assert name == "hang" and items == []
    assert err is not None and "TimeoutError" in err

    _, _, leak_err = asyncio.run(crawler._fetch_shop(None, "leak", cfg))
    assert leak_err is not None
    assert "AAH_secretToken" not in leak_err
    assert "bot<REDACTED>" in leak_err


def test_run_once_skips_compact_when_nothing_pruned(tmp_path, monkeypatch):
    db = tmp_path / "nocompact.sqlite3"
    compact_calls: list[object] = []

    async def fake_collect(shops, config):
        return [("mechta", [product(100_000)], None)]

    class DummyNotifier:
        confirms_delivery = False

        def send(self, text, buttons=None):
            pass

    monkeypatch.setattr(crawler, "collect", fake_collect)
    monkeypatch.setattr(crawler, "load_rules", lambda: Rules())
    monkeypatch.setattr(crawler, "compact", lambda path=None: compact_calls.append(path) or 0)

    crawler.run_once(DummyNotifier(), shops=["mechta"], db_path=db)
    assert compact_calls == []


# ==================== IMP-02: VACUUM только когда он оправдан ====================


def test_compact_skipped_for_single_pruned_row_on_healthy_db(tmp_path, monkeypatch):
    """Одна удалённая строка не повод переписывать всю базу (было: любой removed)."""
    db = tmp_path / "one_row.sqlite3"
    compact_calls: list[object] = []

    async def fake_collect(shops, config):
        return [("mechta", [product(100_000)], None)]

    class DummyNotifier:
        confirms_delivery = False

        def send(self, text, buttons=None):
            pass

    monkeypatch.setattr(crawler, "collect", fake_collect)
    monkeypatch.setattr(crawler, "load_rules", lambda: Rules())
    monkeypatch.setattr(crawler, "prune", lambda conn, days, at=None: 1)
    monkeypatch.setattr(crawler, "compact", lambda path=None: compact_calls.append(path) or 0)

    crawler.run_once(DummyNotifier(), shops=["mechta"], db_path=db)
    assert compact_calls == []


def test_compact_runs_when_many_rows_pruned(tmp_path, monkeypatch):
    """>= 1000 удалённых строк — VACUUM оправдан."""
    db = tmp_path / "many_rows.sqlite3"
    compact_calls: list[object] = []

    async def fake_collect(shops, config):
        return [("mechta", [product(100_000)], None)]

    class DummyNotifier:
        confirms_delivery = False

        def send(self, text, buttons=None):
            pass

    monkeypatch.setattr(crawler, "collect", fake_collect)
    monkeypatch.setattr(crawler, "load_rules", lambda: Rules())
    monkeypatch.setattr(crawler, "prune", lambda conn, days, at=None: 1_500)
    monkeypatch.setattr(crawler, "compact", lambda path=None: compact_calls.append(path) or 0)

    crawler.run_once(DummyNotifier(), shops=["mechta"], db_path=db)
    assert compact_calls == [db]


def test_should_compact_uses_freelist_ratio(conn):
    """Даже при малом removed — если свободна десятая часть страниц, чистим."""
    import sqlite3

    assert crawler._should_compact(conn, 0) is False
    assert crawler._should_compact(conn, crawler.COMPACT_MIN_REMOVED) is True
    assert crawler._should_compact(conn, crawler.COMPACT_MIN_REMOVED - 1) is False

    # Фейковое соединение с известными PRAGMA: 2 свободные из 10 страниц.
    class FakeConn:
        def execute(self, sql):
            if "freelist_count" in sql:
                return type("R", (), {"fetchone": staticmethod(lambda: (2,))})()
            return type("R", (), {"fetchone": staticmethod(lambda: (10,))})()

    assert crawler._should_compact(FakeConn(), 1) is True

    class TightConn:
        def execute(self, sql):
            if "freelist_count" in sql:
                return type("R", (), {"fetchone": staticmethod(lambda: (0,))})()
            return type("R", (), {"fetchone": staticmethod(lambda: (10,))})()

    assert crawler._should_compact(TightConn(), 1) is False
    assert isinstance(conn, sqlite3.Connection)


# ==================== IMP-03: поломка не срывает сводку ====================


def test_breakage_send_failure_does_not_block_digest(tmp_path, monkeypatch):
    """Сетевой сбой на тревоге о поломке — предупреждение, а сводка уходит."""
    db = tmp_path / "breakage.sqlite3"
    sent: list[str] = []

    class Notifier:
        confirms_delivery = False

        def send(self, text, buttons=None):
            if "сломался" in text or "подозрительно" in text:
                raise RuntimeError("telegram down on breakage")
            sent.append(text)

    async def fake_collect(shops, config):
        # Первый обход — база; второй — подозрительно мало позиций (поломка).
        return [("mechta", [product(50_000, sku="1", old_price=100_000)], None)]

    monkeypatch.setattr(crawler, "collect", fake_collect)
    monkeypatch.setattr(crawler, "load_rules", lambda: Rules())

    with storage.connect(db) as conn:
        storage.record_crawl(conn, "mechta", 1_000, True, None, storage.now() - timedelta(hours=2))

    # Поломка: 1 позиция вместо 1000 при пороге breakage_ratio.
    crawler.run_once(Notifier(), shops=["mechta"], db_path=db)
    # Тревога о поломке упала, но сводка находок всё равно ушла.
    assert len(sent) == 1
    assert "Новые скидки" in sent[0]
    with storage.connect(db) as conn:
        assert storage.queue_size(conn) == 1  # находка в очереди


# ==================== наблюдаемость поломок парсеров (OBS-01) ====================


class _SilentNotifier:
    confirms_delivery = False

    def send(self, text, buttons=None):
        pass


def test_run_once_logs_shop_statuses_and_github_annotation(tmp_path, monkeypatch, capsys, caplog):
    db = tmp_path / "observability.sqlite3"

    async def fake_collect(shops, config):
        return [
            ("evrika", [product(100_000, shop="evrika", sku="1")], None),
            ("shopkz", [], "не загрузилось страниц: 10 из 10"),
            ("sulpak", [], None),
        ]

    monkeypatch.setattr(crawler, "collect", fake_collect)
    monkeypatch.setattr(crawler, "load_rules", lambda: Rules())
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    with caplog.at_level(logging.INFO, logger="skidki"):
        crawler.run_once(
            _SilentNotifier(), shops=["evrika", "shopkz", "sulpak"], db_path=db
        )

    assert "итог обхода: evrika=OK, shopkz=FAIL, sulpak=FAIL" in caplog.text
    out = capsys.readouterr().out
    assert "::warning title=Сбой парсера::shopkz: не загрузилось страниц: 10 из 10" in out
    assert "::warning title=Сбой парсера::sulpak: 0 позиций" in out
    assert "evrika" not in out


def test_run_once_without_github_actions_does_not_print_annotations(tmp_path, monkeypatch, capsys):
    db = tmp_path / "no_annotation.sqlite3"

    async def fake_collect(shops, config):
        return [("alser", [], "RuntimeError: HTTP 403")]

    monkeypatch.setattr(crawler, "collect", fake_collect)
    monkeypatch.setattr(crawler, "load_rules", lambda: Rules())

    crawler.run_once(_SilentNotifier(), shops=["alser"], db_path=db)
    assert capsys.readouterr().out == ""


def test_run_once_fail_on_error_raises_only_after_recording(tmp_path, monkeypatch):
    db = tmp_path / "fail_on_error.sqlite3"

    async def fake_collect(shops, config):
        return [("alser", [], "RuntimeError: HTTP 403")]

    monkeypatch.setattr(crawler, "collect", fake_collect)
    monkeypatch.setattr(crawler, "load_rules", lambda: Rules())

    with pytest.raises(crawler.CrawlFailed, match="alser: RuntimeError: HTTP 403"):
        crawler.run_once(
            _SilentNotifier(), shops=["alser"], db_path=db, fail_on_error=True
        )

    with storage.connect(db) as conn:
        assert storage.last_crawl_ok(conn, "alser") is False
        assert storage.last_crawl_ok(conn, "alser") is not None
