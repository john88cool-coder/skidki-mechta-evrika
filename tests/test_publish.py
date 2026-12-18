"""CRIT-01: локальная публикация вывозит только магазины домашнего ПК.

`publish_local` не должен экспортировать чужие сети: разовый локальный обход
2026-11-27 оставил в базе ПК 4-дневный срез 5 облачных магазинов, и
`data/local/` перекрывал свежий облачный срез. Список магазинов берётся из
аргумента, переменной SKIDKI_LOCAL_SHOPS или по умолчанию — mechta, alser.
"""

import json
from datetime import timedelta
from pathlib import Path

from skidki import publish, storage
from conftest import T0, product, seed

RESULT_DIR = Path("published")


def _fake_git(stdout: str):
    """Git-вызовы публикации: ветка gh-pages не настоящая, работа — локальная."""

    def _run(*args, **kwargs):
        return type("R", (), {"returncode": 0, "stdout": stdout, "stderr": ""})()

    return _run


def _prepare(tmp_path, monkeypatch, *, stdout: str = "M data/local/latest.json\n") -> Path:
    """Подменяет worktree и git, возвращает каталог опубликованного среза."""
    monkeypatch.setattr(publish, "_ensure_worktree", lambda: None)
    monkeypatch.setattr(publish, "_git", _fake_git(stdout))
    monkeypatch.setattr(publish, "WORKTREE", tmp_path / ".pages")
    monkeypatch.setattr(publish, "TARGET", RESULT_DIR)
    monkeypatch.delenv(publish.LOCAL_SHOPS_ENV, raising=False)
    return tmp_path / ".pages" / RESULT_DIR


def _seed_two_shops(db: Path) -> None:
    """Локальная база ПК: свои mechta/alser и чужая evrika с успешными обходами."""
    with storage.connect(db) as conn:
        for shop in ("mechta", "alser", "evrika"):
            seed(conn, product(50_000, old_price=100_000, sku="1", shop=shop), hours=4)
            storage.record_crawl(conn, shop, 1, True, None, T0 + timedelta(hours=4))


def test_local_shops_defaults_to_mechta_and_alser(monkeypatch):
    monkeypatch.delenv(publish.LOCAL_SHOPS_ENV, raising=False)
    assert publish.local_shops() == ("mechta", "alser")


def test_local_shops_reads_env_csv(monkeypatch):
    monkeypatch.setenv(publish.LOCAL_SHOPS_ENV, " mechta , evrika ,,")
    assert publish.local_shops() == ("mechta", "evrika")
    # Аргумент важнее переменной окружения, пустой список — тоже дефолт.
    assert publish.local_shops(["sulpak"]) == ("sulpak",)
    assert publish.local_shops([]) == ("mechta", "evrika")


def test_publish_local_exports_only_selected_shops(tmp_path, monkeypatch):
    """Сквозной путь: git подменён, экспорт — настоящий."""
    db = tmp_path / "local.sqlite3"
    out = _prepare(tmp_path, monkeypatch)
    _seed_two_shops(db)

    assert publish.publish_local(db) is True

    latest = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    assert [s["name"] for s in latest["shops"]] == ["mechta", "alser"]
    assert {d["product"]["shop"] for d in latest["deals"]} == {"mechta", "alser"}
    manifest = json.loads((out / "catalog-v2" / "manifest.json").read_text(encoding="utf-8"))
    assert list(manifest["shops"]) == ["mechta", "alser"]
    assert (out / "prefs.json").is_file()


def test_publish_local_honours_explicit_shops(tmp_path, monkeypatch):
    db = tmp_path / "local.sqlite3"
    out = _prepare(tmp_path, monkeypatch)
    _seed_two_shops(db)

    assert publish.publish_local(db, shops=["evrika"]) is True

    latest = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    assert [s["name"] for s in latest["shops"]] == ["evrika"]


def test_publish_local_reports_no_changes(tmp_path, monkeypatch):
    db = tmp_path / "local.sqlite3"
    out = _prepare(tmp_path, monkeypatch, stdout="")
    _seed_two_shops(db)

    assert publish.publish_local(db, attempts=1) is False
    assert (out / "latest.json").is_file()  # срез собран, но публиковать нечего


def test_cli_publish_local_passes_shop_flag(monkeypatch):
    from skidki import cli

    captured: dict = {}
    monkeypatch.setattr(
        "skidki.publish.publish_local",
        lambda **kwargs: captured.update(kwargs) or True,
    )
    assert cli.main(["publish-local", "--shop", "mechta"]) == 0
    assert captured == {"shops": ["mechta"]}
