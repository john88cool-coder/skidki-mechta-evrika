"""Публикация среза домашнего ПК на GitHub Pages.

Гибрид 2026-09-18: mechta обходится с домашнего ПК (Cloudflare режет IP
дата-центров), остальные магазины — в Actions. С 2026-12-18 на домашний ПК
перенесён и alser: с IP GitHub он 8 дней отвечал 403 на сайтмап категорий.
Облачный срез панели mechta не видел вовсе: на сайте она горела «требует
проверки», хотя данные были. Теперь ПК после обхода кладёт свой срез в
`data/local/` ветки gh-pages, а панель подмешивает его к облачному
(web/src/lib/stores/data.svelte.ts).

Ветка правится через отдельный worktree (`.pages/`), рабочая копия
репозитория не трогается. Облачный обход публикует с `keep_files: true`,
поэтому `data/local/` он не удаляет.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from .config import ROOT
from .export import export_for_web
from .storage import connect, export_prefs

log = logging.getLogger("skidki.publish")

BRANCH = "gh-pages"
WORKTREE = ROOT / ".pages"
TARGET = Path("data") / "local"
# Магазины, которые обходит домашний ПК. ПК не должен вывозить в data/local/
# чужие сети: разовый локальный обход всех магазинов 2026-11-27 оставил там
# 4-дневный срез, который перекрывал свежий облачный (CRIT-01). Переопределяется
# через SKIDKI_LOCAL_SHOPS (через запятую) или явным списком `shops`.
DEFAULT_LOCAL_SHOPS = ("mechta", "alser")
LOCAL_SHOPS_ENV = "SKIDKI_LOCAL_SHOPS"


def _git(*args: str, cwd: Path = ROOT, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=check, capture_output=True, text=True, encoding="utf-8"
    )


def local_shops(shops: list[str] | None = None) -> tuple[str, ...]:
    """Магазины локальной публикации: аргумент, SKIDKI_LOCAL_SHOPS или mechta, alser."""
    if shops:
        return tuple(shops)
    raw = os.environ.get(LOCAL_SHOPS_ENV, "")
    selected = tuple(part.strip() for part in raw.split(",") if part.strip())
    return selected or DEFAULT_LOCAL_SHOPS


def _ensure_worktree() -> None:
    _git("fetch", "--quiet", "origin", BRANCH)
    if not (WORKTREE / ".git").exists():
        _git("worktree", "prune")
        _git("worktree", "add", "--force", "--detach", str(WORKTREE), f"origin/{BRANCH}")
    _git("checkout", "--quiet", "--detach", f"origin/{BRANCH}", cwd=WORKTREE)
    _git("reset", "--quiet", "--hard", f"origin/{BRANCH}", cwd=WORKTREE)


def publish_local(
    db_path: Path | None = None, attempts: int = 3, shops: list[str] | tuple[str, ...] | None = None
) -> bool:
    """Выгружает срез локальной базы и публикует его. True — опубликовано.

    `shops` ограничивает выгрузку магазинами, которые обходит ПК (по
    умолчанию — SKIDKI_LOCAL_SHOPS или mechta, alser): остальные сети публикует
    облако, и локальный срез не должен их перекрывать.
    """
    selected = local_shops(list(shops) if shops else None)
    for attempt in range(1, attempts + 1):
        _ensure_worktree()
        out = WORKTREE / TARGET
        if out.exists():
            shutil.rmtree(out)
        export_for_web(db_path, out, shops=selected)
        with connect(db_path) as conn:
            prefs = export_prefs(conn)
        (out / "prefs.json").write_text(
            json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        _git("add", "--all", str(TARGET), cwd=WORKTREE)
        if not _git("status", "--porcelain", str(TARGET), cwd=WORKTREE).stdout.strip():
            log.info("срез не изменился — публиковать нечего")
            return False
        _git("commit", "--quiet", "-m", "data: срез домашнего ПК", cwd=WORKTREE)
        pushed = _git("push", "--quiet", "origin", f"HEAD:{BRANCH}", cwd=WORKTREE, check=False)
        if pushed.returncode == 0:
            log.info("срез опубликован в %s/%s", BRANCH, TARGET.as_posix())
            return True
        # Облачный обход успел запушить свой срез — берём свежую ветку и повторяем.
        log.warning("push отклонён (попытка %d/%d)", attempt, attempts)
    raise RuntimeError("не удалось опубликовать срез: ветка gh-pages всё время менялась")
