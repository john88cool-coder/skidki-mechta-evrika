"""`skidki trigger-cloud`: защита от дублей и аккуратные ошибки без токена."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from skidki import cli, trigger

TOKEN = "github_pat_SECRET_VALUE"


@pytest.fixture(autouse=True)
def _isolate_github_env(monkeypatch):
    """GitHub Actions сам выставляет GITHUB_WORKFLOW/GITHUB_REF — тесты не должны их подхватывать."""
    for name in ("GITHUB_REPO", "GITHUB_WORKFLOW", "GITHUB_REF"):
        monkeypatch.delenv(name, raising=False)


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _run(status: str, minutes_ago: int | None) -> dict:
    run: dict = {"status": status}
    if minutes_ago is not None:
        created = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        run["created_at"] = created.isoformat().replace("+00:00", "Z")
    return run


def _expiry_header(days: int) -> dict[str, str]:
    expires = datetime.now(UTC) + timedelta(days=days)
    return {
        trigger.TOKEN_EXPIRY_HEADER: expires.strftime("%Y-%m-%d %H:%M:%S UTC"),
    }


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, text: str, buttons=None) -> None:
        self.sent.append(text)


def test_trigger_skips_without_token(monkeypatch, caplog):
    monkeypatch.delenv("GITHUB_DISPATCH_TOKEN", raising=False)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500)

    with caplog.at_level(logging.INFO, logger="skidki.trigger"):
        with _client(handler) as client:
            result = trigger.trigger_cloud_crawl(client=client)

    assert result == "skipped_no_token"
    assert calls == []
    assert "GITHUB_DISPATCH_TOKEN не задан — пропуск триггера" in caplog.text


@pytest.mark.parametrize("status", sorted(trigger.ACTIVE_STATUSES))
def test_trigger_skips_active_run(status, caplog):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"workflow_runs": [_run(status, 600)]})

    with caplog.at_level(logging.INFO, logger="skidki.trigger"):
        with _client(handler) as client:
            result = trigger.trigger_cloud_crawl(token=TOKEN, client=client)

    assert result == "skipped_recent"
    assert len(calls) == 1
    assert f"статусе {status}" in caplog.text


def test_trigger_skips_recent_completed_run(caplog):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"workflow_runs": [_run("completed", 30)]})

    with caplog.at_level(logging.INFO, logger="skidki.trigger"):
        with _client(handler) as client:
            result = trigger.trigger_cloud_crawl(token=TOKEN, client=client)

    assert result == "skipped_recent"
    assert len(calls) == 1
    assert "последний запуск 30 мин назад" in caplog.text


def test_trigger_dispatches_old_completed_run():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"workflow_runs": [_run("completed", 120)]})
        assert request.method == "POST"
        return httpx.Response(204)

    with _client(handler) as client:
        result = trigger.trigger_cloud_crawl(token=TOKEN, client=client)

    assert result == "triggered"
    assert len(calls) == 2
    get, post = calls
    assert get.url.path == (
        "/repos/john88cool-coder/skidki-mechta-evrika/actions/workflows/"
        "crawl.yml/runs"
    )
    assert get.url.params["per_page"] == "1"
    assert get.headers["Authorization"] == f"Bearer {TOKEN}"
    assert get.headers["Accept"] == "application/vnd.github+json"
    assert get.headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert post.url.path.endswith("/dispatches")
    assert json.loads(post.content) == {"ref": "main"}


def test_trigger_uses_repo_workflow_and_ref_from_env(monkeypatch):
    monkeypatch.setenv("GITHUB_REPO", "owner/repo")
    monkeypatch.setenv("GITHUB_WORKFLOW", "custom.yml")
    monkeypatch.setenv("GITHUB_REF", "release")
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"workflow_runs": [_run("completed", 120)]})
        return httpx.Response(204)

    with _client(handler) as client:
        assert trigger.trigger_cloud_crawl(token=TOKEN, client=client) == "triggered"

    assert calls[0].url.path == (
        "/repos/owner/repo/actions/workflows/custom.yml/runs"
    )
    assert calls[1].url.path.endswith("/workflows/custom.yml/dispatches")
    assert json.loads(calls[1].content) == {"ref": "release"}


def test_trigger_ignores_empty_run_list():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"workflow_runs": []}) if request.method == "GET" else httpx.Response(204)

    with _client(handler) as client:
        assert trigger.trigger_cloud_crawl(token=TOKEN, client=client) == "triggered"
    assert [r.method for r in calls] == ["GET", "POST"]


def test_trigger_skips_unparseable_timestamp():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"workflow_runs": [{"status": "completed", "created_at": "вчера"}]},
        )

    with _client(handler) as client:
        assert trigger.trigger_cloud_crawl(token=TOKEN, client=client) == "skipped_recent"


def test_trigger_returns_error_on_check_http_error(caplog):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500)

    with caplog.at_level(logging.WARNING, logger="skidki.trigger"):
        with _client(handler) as client:
            assert trigger.trigger_cloud_crawl(token=TOKEN, client=client) == "error"

    assert len(calls) == 1
    assert "HTTP 500" in caplog.text
    assert TOKEN not in caplog.text


def test_trigger_returns_error_on_dispatch_http_error(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"workflow_runs": [_run("completed", 120)]})
        return httpx.Response(503)

    with caplog.at_level(logging.WARNING, logger="skidki.trigger"):
        with _client(handler) as client:
            assert trigger.trigger_cloud_crawl(token=TOKEN, client=client) == "error"

    assert "HTTP 503" in caplog.text
    assert TOKEN not in caplog.text


def test_trigger_returns_error_on_network_failure_without_token_in_log(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with caplog.at_level(logging.WARNING, logger="skidki.trigger"):
        with _client(handler) as client:
            assert trigger.trigger_cloud_crawl(token=TOKEN, client=client) == "error"

    assert "ConnectError" in caplog.text
    assert TOKEN not in caplog.text


def test_cli_trigger_cloud_exit_codes(monkeypatch):
    seen: dict = {}

    def fake(**kwargs) -> str:
        seen.update(kwargs)
        return "skipped_recent"

    monkeypatch.setattr(trigger, "trigger_cloud_crawl", fake)
    assert cli.main(["trigger-cloud", "--min-interval-minutes", "45"]) == 0
    assert seen["min_interval_minutes"] == 45
    assert "notifier" in seen

    monkeypatch.setattr(trigger, "trigger_cloud_crawl", lambda **kwargs: "error")
    assert cli.main(["trigger-cloud"]) == 1

    monkeypatch.setattr(trigger, "trigger_cloud_crawl", lambda **kwargs: "triggered")
    assert cli.main(["trigger-cloud"]) == 0


# ==================== напоминание об истечении PAT ====================


def test_parse_token_expiration_formats():
    expected = datetime(2027, 3, 6, 9, 47, tzinfo=UTC)
    assert trigger._parse_token_expiration("2027-03-06 09:47:00 UTC") == expected
    assert trigger._parse_token_expiration("2027-03-06T09:47:00Z") == expected
    assert trigger._parse_token_expiration("2027-03-06 09:47:00 +0000") == expected
    assert trigger._parse_token_expiration("2027-03-06 09:47:00+00:00") == expected
    assert trigger._parse_token_expiration(None) is None
    assert trigger._parse_token_expiration("   ") is None
    assert trigger._parse_token_expiration("вчера") is None
    assert trigger._parse_token_expiration("2027-99-99 99:99:99 UTC") is None


def test_token_expiring_soon_alerts_once_per_day(tmp_path):
    state = tmp_path / "pat_alert.ts"
    notifier = FakeNotifier()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"workflow_runs": [_run("completed", 120)]},
                headers=_expiry_header(5),
            )
        return httpx.Response(204)

    with _client(handler) as client:
        first = trigger.trigger_cloud_crawl(
            token=TOKEN, notifier=notifier, state_path=state, client=client
        )
        second = trigger.trigger_cloud_crawl(
            token=TOKEN, notifier=notifier, state_path=state, client=client
        )

    assert first == second == "triggered"
    assert len(notifier.sent) == 1
    text = notifier.sent[0]
    assert "истекает через 5 дн." in text
    assert "Обновите его в .env" in text
    assert TOKEN not in text
    assert state.exists()


def test_token_refreshed_resets_alert_marker(tmp_path):
    state = tmp_path / "pat_alert.ts"
    state.write_text(datetime.now(UTC).isoformat(), encoding="utf-8")
    notifier = FakeNotifier()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"workflow_runs": [_run("completed", 120)]},
                headers=_expiry_header(30),
            )
        return httpx.Response(204)

    with _client(handler) as client:
        result = trigger.trigger_cloud_crawl(
            token=TOKEN, notifier=notifier, state_path=state, client=client
        )

    assert result == "triggered"
    assert notifier.sent == []
    assert not state.exists()


@pytest.mark.parametrize("status_code", [401, 403])
def test_token_rejected_alerts_once_per_day(status_code, tmp_path):
    state = tmp_path / "pat_alert.ts"
    notifier = FakeNotifier()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code)

    with _client(handler) as client:
        first = trigger.trigger_cloud_crawl(
            token=TOKEN, notifier=notifier, state_path=state, client=client
        )
        second = trigger.trigger_cloud_crawl(
            token=TOKEN, notifier=notifier, state_path=state, client=client
        )

    assert first == second == "error"
    assert len(notifier.sent) == 1
    text = notifier.sent[0]
    assert f"HTTP {status_code}" in text
    assert "GITHUB_DISPATCH_TOKEN" in text
    assert "Actions: Read and write" in text
    assert TOKEN not in text


def test_dispatch_rejected_alerts_and_does_not_spam(tmp_path):
    state = tmp_path / "pat_alert.ts"
    notifier = FakeNotifier()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"workflow_runs": [_run("completed", 120)]})
        return httpx.Response(403)

    with _client(handler) as client:
        result = trigger.trigger_cloud_crawl(
            token=TOKEN, notifier=notifier, state_path=state, client=client
        )

    assert result == "error"
    assert len(notifier.sent) == 1
    assert "HTTP 403" in notifier.sent[0]
    assert TOKEN not in notifier.sent[0]


def test_expiry_header_on_dispatch_alerts(tmp_path):
    state = tmp_path / "pat_alert.ts"
    notifier = FakeNotifier()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"workflow_runs": [_run("completed", 120)]})
        return httpx.Response(204, headers=_expiry_header(3))

    with _client(handler) as client:
        result = trigger.trigger_cloud_crawl(
            token=TOKEN, notifier=notifier, state_path=state, client=client
        )

    assert result == "triggered"
    assert len(notifier.sent) == 1
    assert "через 3 дн." in notifier.sent[0]


def test_notifier_failure_does_not_break_trigger(tmp_path, caplog):
    state = tmp_path / "pat_alert.ts"

    class BrokenNotifier:
        def send(self, text: str, buttons=None) -> None:
            raise RuntimeError("telegram down")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"workflow_runs": [_run("completed", 120)]},
                headers=_expiry_header(5),
            )
        return httpx.Response(204)

    with caplog.at_level(logging.WARNING, logger="skidki.trigger"):
        with _client(handler) as client:
            result = trigger.trigger_cloud_crawl(
                token=TOKEN, notifier=BrokenNotifier(), state_path=state, client=client
            )

    assert result == "triggered"
    assert not state.exists()
    assert "напоминание не отправлено" in caplog.text
    assert TOKEN not in caplog.text
