"""Запуск облачного `crawl.yml` с домашнего ПК.

GitHub Actions `schedule` — best-effort: при нагрузке запуски задерживаются
или пропускаются. Поэтому Планировщик Windows после локального обхода mechta
дёргает облачный workflow через `workflow_dispatch`. Защита от дублей: если
последний запуск ещё идёт или был меньше `min_interval_minutes` назад, dispatch
не отправляется.

Токен — опциональный fine-grained PAT с правом `Actions: Read and write`
только на этот репозиторий. Значение токена не попадает ни в логи, ни в
сообщения об ошибках. Если GitHub отдаёт заголовок
`github-authentication-token-expiration`, `skidki trigger-cloud` заранее
напомнит в Telegram об истечении (не чаще раза в сутки).
"""

from __future__ import annotations

import logging
import math
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from .config import DB_PATH

if TYPE_CHECKING:
    from .notify import Notifier

log = logging.getLogger(__name__)

DEFAULT_REPO = "john88cool-coder/skidki-mechta-evrika"
DEFAULT_WORKFLOW = "crawl.yml"
DEFAULT_REF = "main"
ACTIVE_STATUSES = frozenset({"queued", "in_progress", "waiting"})
API = "https://api.github.com"
TIMEOUT_S = 15.0
TOKEN_EXPIRY_HEADER = "github-authentication-token-expiration"
ALERT_STATE_FILENAME = "pat_alert.ts"
ALERT_INTERVAL = timedelta(hours=24)


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def _headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _parse_token_expiration(raw: str | None) -> datetime | None:
    """Разобрать `github-authentication-token-expiration` в aware UTC.

    GitHub отдаёт `YYYY-MM-DD HH:MM:SS UTC`, `...Z`, `...+0000` или
    `...+00:00`. Невалидная/пустая строка — None.
    """
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    text = re.sub(r"\s+UTC$", "+00:00", text, flags=re.IGNORECASE)
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    text = re.sub(r"\s+([+-]\d{2}:?\d{2})$", r"\1", text)
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _resolve_state_path(state_path: Path | None) -> Path:
    """Маркер последнего напоминания — рядом с БД, схему SQLite не трогаем."""
    return Path(state_path) if state_path is not None else DB_PATH.with_name(ALERT_STATE_FILENAME)


def _alert_recently_sent(state_path: Path) -> bool:
    try:
        raw = state_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return False
    except OSError as exc:
        log.warning("trigger-cloud: маркер напоминания не читается: %s", type(exc).__name__)
        return False
    if not raw:
        return False
    try:
        last = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        log.warning("trigger-cloud: некорректный маркер напоминания")
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return (datetime.now(UTC) - last) < ALERT_INTERVAL


def _mark_alert_sent(state_path: Path) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(datetime.now(UTC).isoformat(), encoding="utf-8")
    except OSError as exc:
        log.warning("trigger-cloud: не удалось записать маркер напоминания: %s", type(exc).__name__)


def _reset_alert_state(state_path: Path) -> None:
    try:
        state_path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("trigger-cloud: не удалось сбросить маркер напоминания: %s", type(exc).__name__)


def _notify_once(
    message: str, *, notifier: Notifier | None, state_path: Path
) -> None:
    """Отправить напоминание не чаще раза в 24 ч; ошибки Telegram не роняют триггер."""
    if notifier is None:
        return
    if _alert_recently_sent(state_path):
        log.info("trigger-cloud: напоминание о токене уже отправлено за 24 ч — пропуск")
        return
    try:
        notifier.send(message)
    except Exception as exc:  # noqa: BLE001 — Telegram не должен ронять триггер
        log.warning("trigger-cloud: напоминание не отправлено: %s", type(exc).__name__)
        return
    _mark_alert_sent(state_path)


def _token_rejected_message(status_code: int) -> str:
    return (
        f"🔑 Токен GitHub (GITHUB_DISPATCH_TOKEN) отклонён (HTTP {status_code}) — "
        "вероятно, истёк срок или не хватает права Actions: Read and write. "
        "Обновите его в .env."
    )


def _handle_token_expiration(
    response: httpx.Response,
    *,
    warn_days: int,
    notifier: Notifier | None,
    state_path: Path,
) -> None:
    """Предупредить об истечении PAT или сбросить маркер, если токен обновили."""
    expires = _parse_token_expiration(response.headers.get(TOKEN_EXPIRY_HEADER))
    if expires is None:
        return
    now = datetime.now(UTC)
    if expires > now + timedelta(days=warn_days):
        _reset_alert_state(state_path)
        return
    days = max(0, math.ceil((expires - now).total_seconds() / 86400))
    _notify_once(
        f"⏳ Токен GitHub (GITHUB_DISPATCH_TOKEN) истекает через {days} дн. "
        f"({expires.astimezone(UTC).date().isoformat()}). Обновите его в .env, "
        "чтобы 2-часовой триггер облачного обхода не остановился.",
        notifier=notifier,
        state_path=state_path,
    )


def _skip_reason(run: dict[str, Any], min_interval_minutes: int) -> str | None:
    """Почему dispatch не нужен; None — можно запускать."""
    status = str(run.get("status") or "")
    if status in ACTIVE_STATUSES:
        return f"последний запуск в статусе {status}"

    raw = run.get("created_at")
    if not raw:
        return "у последнего запуска нет created_at"
    try:
        created = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return "у последнего запуска некорректный created_at"
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    age_minutes = (datetime.now(UTC) - created).total_seconds() / 60
    if age_minutes < min_interval_minutes:
        return f"последний запуск {age_minutes:.0f} мин назад"
    return None


def trigger_cloud_crawl(
    *,
    min_interval_minutes: int = 90,
    warn_days: int = 7,
    notifier: Notifier | None = None,
    state_path: Path | None = None,
    token: str | None = None,
    repo: str | None = None,
    workflow: str | None = None,
    ref: str | None = None,
    client: httpx.Client | None = None,
) -> str:
    """Запустить `crawl.yml`, если нет свежего/активного запуска.

    Возвращает `skipped_no_token`, `skipped_recent`, `triggered` или `error`.
    `client` можно передать для тестов; иначе создаётся и закрывается свой.
    """
    token = token if token is not None else os.environ.get("GITHUB_DISPATCH_TOKEN", "")
    token = token.strip()
    if not token:
        log.info("GITHUB_DISPATCH_TOKEN не задан — пропуск триггера")
        return "skipped_no_token"

    repo = repo or _env("GITHUB_REPO", DEFAULT_REPO)
    workflow = workflow or _env("GITHUB_WORKFLOW", DEFAULT_WORKFLOW)
    ref = ref or _env("GITHUB_REF", DEFAULT_REF)
    base = f"{API}/repos/{repo}/actions/workflows/{workflow}"
    headers = _headers(token)
    state = _resolve_state_path(state_path)

    own_client = client is None
    http = client or httpx.Client(timeout=TIMEOUT_S)
    try:
        try:
            response = http.get(
                f"{base}/runs?per_page=1", headers=headers, timeout=TIMEOUT_S
            )
        except httpx.HTTPError as exc:
            log.warning("trigger-cloud: не удалось проверить запуски: %s", type(exc).__name__)
            return "error"
        if response.status_code in (401, 403):
            _notify_once(
                _token_rejected_message(response.status_code),
                notifier=notifier,
                state_path=state,
            )
            log.warning("trigger-cloud: проверка запусков вернула HTTP %d", response.status_code)
            return "error"
        if response.status_code != 200:
            log.warning("trigger-cloud: проверка запусков вернула HTTP %d", response.status_code)
            return "error"
        _handle_token_expiration(
            response, warn_days=warn_days, notifier=notifier, state_path=state
        )
        try:
            payload = response.json()
        except ValueError as exc:
            log.warning("trigger-cloud: некорректный JSON ответа: %s", type(exc).__name__)
            return "error"
        if not isinstance(payload, dict) or not isinstance(payload.get("workflow_runs"), list):
            log.warning("trigger-cloud: в ответе нет списка workflow_runs")
            return "error"

        runs = payload["workflow_runs"]
        if runs:
            latest = runs[0]
            if not isinstance(latest, dict):
                log.warning("trigger-cloud: некорректная запись последнего запуска")
                return "error"
            reason = _skip_reason(latest, min_interval_minutes)
            if reason:
                log.info("trigger-cloud: %s — пропуск", reason)
                return "skipped_recent"

        try:
            response = http.post(
                f"{base}/dispatches",
                headers=headers,
                json={"ref": ref},
                timeout=TIMEOUT_S,
            )
        except httpx.HTTPError as exc:
            log.warning("trigger-cloud: dispatch не отправлен: %s", type(exc).__name__)
            return "error"
        if response.status_code in (401, 403):
            _notify_once(
                _token_rejected_message(response.status_code),
                notifier=notifier,
                state_path=state,
            )
            log.warning("trigger-cloud: dispatch вернул HTTP %d", response.status_code)
            return "error"
        if response.status_code != 204:
            log.warning("trigger-cloud: dispatch вернул HTTP %d", response.status_code)
            return "error"
        _handle_token_expiration(
            response, warn_days=warn_days, notifier=notifier, state_path=state
        )
        log.info("trigger-cloud: запущен %s (%s)", workflow, ref)
        return "triggered"
    finally:
        if own_client:
            http.close()
