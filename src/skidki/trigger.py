"""Запуск облачного `crawl.yml` с домашнего ПК.

GitHub Actions `schedule` — best-effort: при нагрузке запуски задерживаются
или пропускаются. Поэтому Планировщик Windows после локального обхода mechta
дёргает облачный workflow через `workflow_dispatch`. Защита от дублей: если
последний запуск ещё идёт или был меньше `min_interval_minutes` назад, dispatch
не отправляется.

Токен — опциональный fine-grained PAT с правом `Actions: Read and write`
только на этот репозиторий. Значение токена не попадает ни в логи, ни в
сообщения об ошибках.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Any

import httpx

log = logging.getLogger(__name__)

DEFAULT_REPO = "john88cool-coder/skidki-mechta-evrika"
DEFAULT_WORKFLOW = "crawl.yml"
DEFAULT_REF = "main"
ACTIVE_STATUSES = frozenset({"queued", "in_progress", "waiting"})
API = "https://api.github.com"
TIMEOUT_S = 15.0


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def _headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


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
        if response.status_code != 200:
            log.warning("trigger-cloud: проверка запусков вернула HTTP %d", response.status_code)
            return "error"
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
        if response.status_code != 204:
            log.warning("trigger-cloud: dispatch вернул HTTP %d", response.status_code)
            return "error"
        log.info("trigger-cloud: запущен %s (%s)", workflow, ref)
        return "triggered"
    finally:
        if own_client:
            http.close()
