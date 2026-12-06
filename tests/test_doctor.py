"""`skidki doctor`: диагностика установки без записи и без утечки секретов."""

from __future__ import annotations

import io
from datetime import timedelta
from pathlib import Path

from skidki import doctor, storage
from skidki.models import Product

SECRET_TOKEN = "123456:AAH_secretTOKENvalue"
SECRET_CHAT = "987654321"


def _report(db: Path, web_data: Path | None = None) -> tuple[int, str]:
    stream = io.StringIO()
    code, _checks = doctor.run_doctor(db_path=db, web_data_dir=web_data, out=stream)
    return code, stream.getvalue()


def _seed_db(path: Path) -> Path:
    with storage.connect(path) as conn:
        storage.save_products(
            conn, [Product(shop="mechta", sku="1", title="Т", price=100_000, url="https://x/1")]
        )
        storage.record_crawl(conn, "mechta", 1, True, None, storage.now())
    return path


def test_doctor_healthy_db_has_no_failures_and_exit_zero(tmp_path):
    db = _seed_db(tmp_path / "ok.sqlite3")
    code, text = _report(db)

    assert code == 0, text
    assert "[OK  ] SQLite quick_check" in text
    assert "[OK  ] PRAGMA foreign_keys" in text
    assert "[OK  ] Индексы запросов" in text
    assert "[OK  ] Нулевые цены в spans" in text
    assert "[OK  ] Обход mechta" in text
    # У пяти магазинов обходов не было — это WARN, но не FAIL.
    assert "[WARN] Обход evrika" in text
    assert "[FAIL]" not in text


def test_doctor_missing_db_is_fail_and_exit_one(tmp_path):
    code, text = _report(tmp_path / "нет.sqlite3")

    assert code == 1
    assert "[FAIL] SQLite" in text
    assert "файла нет" in text
    # Без базы обходы не проверяются — иначе отчёт был бы шумом.
    assert "Обход mechta" not in text


def test_doctor_warns_on_zero_prices_and_stale_crawl(tmp_path):
    db = tmp_path / "warn.sqlite3"
    with storage.connect(db) as conn:
        storage.save_products(
            conn, [Product(shop="mechta", sku="1", title="Т", price=100_000, url="https://x/1")]
        )
        # Нулевая цена пишется напрямую в spans: save_products её отбрасывает.
        conn.execute(
            """INSERT INTO spans (identity, first_seen, last_seen, price, old_price, in_stock, stock_note)
               VALUES (?,?,?,?,?,?,?)""",
            ("mechta:bad", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00", 0, None, 1, None),
        )
        storage.record_crawl(conn, "mechta", 1, True, None, storage.now() - timedelta(hours=10))

    code, text = _report(db)

    assert code == 0  # WARN не валит команду
    assert "[WARN] Нулевые цены в spans" in text
    assert "1 строк" in text
    assert "[WARN] Обход mechta" in text
    assert "10.0 ч назад" in text


def test_doctor_warns_on_oversized_index(tmp_path):
    db = _seed_db(tmp_path / "db.sqlite3")
    web_data = tmp_path / "data"
    shop_dir = web_data / "catalog-v2" / "mechta"
    shop_dir.mkdir(parents=True)
    index = shop_dir / "index.json"
    # Разреженный файл больше 75% от лимита читателя (24 МБ → порог 18 МБ).
    index.write_bytes(b"{}")
    with index.open("r+b") as handle:
        handle.truncate(19 * 1024 * 1024)

    code, text = _report(db, web_data)

    assert code == 0
    assert "[WARN] catalog-v2/mechta/index.json" in text
    assert "75%" in text


def test_doctor_reports_small_indexes_ok(tmp_path):
    db = _seed_db(tmp_path / "db.sqlite3")
    web_data = tmp_path / "data"
    shop_dir = web_data / "catalog-v2" / "mechta"
    shop_dir.mkdir(parents=True)
    (shop_dir / "index.json").write_bytes(b'{"schema":2,"shop":"mechta","rows":[]}')

    code, text = _report(db, web_data)
    assert code == 0
    assert "[OK  ] catalog-v2/mechta/index.json" in text


def test_doctor_never_prints_secrets(tmp_path, monkeypatch):
    """Токен и chat_id — только «задан/не задан», значения не утекают."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", SECRET_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", SECRET_CHAT)
    db = _seed_db(tmp_path / "db.sqlite3")

    _code, text = _report(db)

    assert "[OK  ] TELEGRAM_BOT_TOKEN: задан" in text
    assert "[OK  ] TELEGRAM_CHAT_ID: задан" in text
    assert SECRET_TOKEN not in text
    assert SECRET_CHAT not in text
    # Даже фрагмент токена (после «:») не должен появляться.
    assert "AAH_secretTOKENvalue" not in text


def test_doctor_reports_missing_secrets_as_warn(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    db = _seed_db(tmp_path / "db.sqlite3")

    code, text = _report(db)
    assert code == 0
    assert "[WARN] TELEGRAM_BOT_TOKEN: не задан" in text
    assert "[WARN] TELEGRAM_CHAT_ID: не задан" in text


def test_doctor_github_dispatch_token_is_optional_and_not_printed(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_DISPATCH_TOKEN", raising=False)
    code, text = _report(_seed_db(tmp_path / "no-token.sqlite3"))
    assert code == 0
    assert "[OK  ] GITHUB_DISPATCH_TOKEN: не задан (опционально)" in text

    dispatch_secret = "github_pat_DISPATCH_SECRET"
    monkeypatch.setenv("GITHUB_DISPATCH_TOKEN", dispatch_secret)
    code, text = _report(_seed_db(tmp_path / "with-token.sqlite3"))
    assert code == 0
    assert "[OK  ] GITHUB_DISPATCH_TOKEN: задан" in text
    assert dispatch_secret not in text


def test_cli_doctor_returns_exit_code(tmp_path, monkeypatch, capsys):
    from skidki import cli

    db = _seed_db(tmp_path / "cli.sqlite3")
    # CLI зовёт doctor без db_path — подменяем путь по умолчанию в его модуле.
    monkeypatch.setattr(doctor, "DB_PATH", db)

    code = cli.main(["doctor", "--web-data", str(tmp_path / "нет-каталога")])
    captured = capsys.readouterr().out
    assert "skidki doctor" in captured
    assert "catalog-v2" in captured  # WARN о каталоге не валит код
    assert code == 0
