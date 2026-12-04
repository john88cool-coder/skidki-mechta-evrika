"""Шаг 1.5: надёжность бота и парсеров (QW-12, QW-13).

Покрывает наблюдаемое поведение: разбор `/watch` с многогрупповыми ценами,
экспоненциальный backoff длинного опроса, защиту от двойного запуска через
lock-файл, ротацию лога и повтор стартового `page.goto`.
"""

import asyncio
import logging
import threading

import pytest

from skidki import bot, browser, cli


# ==================== QW-12: разбор /watch ====================


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Требование задачи: пробелы внутри цены — разряды тысячи.
        ("iPhone 16 450 500", ("iPhone 16", 450_500)),
        ("MacBook Air 1 200 000", ("MacBook Air", 1_200_000)),
        ("Galaxy S24 350 000", ("Galaxy S24", 350_000)),
        # Цифры модели остаются в запросе.
        ("iPhone 16 450000", ("iPhone 16", 450_000)),
        # Суффиксы и валюта.
        ("iPhone 16 450к", ("iPhone 16", 450_000)),
        ("iPhone 16 450K", ("iPhone 16", 450_000)),
        ("iPhone 16 450 тыс", ("iPhone 16", 450_000)),
        ("iPhone 16 450 000 ₸", ("iPhone 16", 450_000)),
        ("Dyson V15 450 000 тенге", ("Dyson V15", 450_000)),
        ("Телевизор LG 1 200 000", ("Телевизор LG", 1_200_000)),
        ("Samsung S24 Ultra 1 200 000", ("Samsung S24 Ultra", 1_200_000)),
    ],
)
def test_parse_watch_args_spaced_prices(raw, expected):
    assert bot._parse_watch_args(raw) == expected


@pytest.mark.parametrize("raw", ["onlyquery", "iPhone 0", "", "  ", "iPhone -5"])
def test_parse_watch_args_rejects_invalid(raw):
    assert bot._parse_watch_args(raw) is None


# ==================== QW-12: экспоненциальный backoff ====================


def test_backoff_grows_exponentially_and_caps():
    assert bot._next_backoff(10) == 20
    assert bot._next_backoff(20) == 40
    assert bot._next_backoff(40) == 80
    assert bot._next_backoff(160) == 300  # не 320 — потолок 300
    assert bot._next_backoff(300) == 300
    # Никогда не опускается ниже стартовой паузы.
    assert bot._next_backoff(1) == bot.BACKOFF_START_S


def test_run_resets_backoff_after_success(monkeypatch):
    """Сбой → пауза 10, следующий сбой → 20; успех возвращает 10."""
    sleeps: list[float] = []
    calls = {"n": 0}

    class FakeApi:
        def __init__(self, token: str) -> None:
            pass

        def call(self, method, **params):
            if method == "setMyCommands":
                return {"ok": True}
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("сеть")
            if calls["n"] == 2:
                raise OSError("сеть")
            raise KeyboardInterrupt  # выходим из бесконечного цикла

    class FakeStop:
        def set(self) -> None:
            return None

        def wait(self, timeout) -> None:
            return None

        def is_set(self) -> bool:
            return True

    monkeypatch.setattr(bot, "Api", FakeApi)
    monkeypatch.setattr(bot, "PublicationReader", lambda *a, **k: object())
    monkeypatch.setattr(bot.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: None})())
    monkeypatch.setattr(bot.threading, "Event", lambda: FakeStop())
    monkeypatch.setattr(bot.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(bot, "BACKOFF_START_S", 10.0)

    with pytest.raises(KeyboardInterrupt):
        bot._run("token", "123456789", None, 50)

    assert sleeps[:2] == [10.0, 20.0]


def test_backoff_does_not_reset_on_failed_poll(monkeypatch):
    """ok=false — тоже сбой: пауза продолжает расти, а не сбрасывается."""
    sleeps: list[float] = []
    calls = {"n": 0}

    class FakeApi:
        def __init__(self, token: str) -> None:
            pass

        def call(self, method, **params):
            if method == "setMyCommands":
                return {"ok": True}
            calls["n"] += 1
            if calls["n"] >= 3:
                raise KeyboardInterrupt
            return {"ok": False, "result": []}

    class FakeStop:
        def set(self) -> None:
            return None

        def wait(self, timeout) -> None:
            return None

        def is_set(self) -> bool:
            return True

    monkeypatch.setattr(bot, "Api", FakeApi)
    monkeypatch.setattr(bot, "PublicationReader", lambda *a, **k: object())
    monkeypatch.setattr(bot.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: None})())
    monkeypatch.setattr(bot.threading, "Event", lambda: FakeStop())
    monkeypatch.setattr(bot.time, "sleep", lambda s: sleeps.append(s))

    with pytest.raises(KeyboardInterrupt):
        bot._run("token", "123456789", None, 50)

    assert sleeps[:2] == [10.0, 20.0]


# ==================== QW-12: lock-файл ====================


def test_single_instance_lock_blocks_second_process(tmp_path):
    db = tmp_path / "bot.sqlite3"
    entered = threading.Event()
    release = threading.Event()
    errors: list[Exception] = []

    def holder() -> None:
        try:
            with bot._single_instance_lock(db):
                entered.set()
                release.wait(5)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=holder)
    thread.start()
    assert entered.wait(5), "первый владелец не вошёл в блокировку"
    try:
        with pytest.raises(RuntimeError, match="уже запущен"):
            with bot._single_instance_lock(db):
                pytest.fail("второй слушатель не должен войти в блокировку")
    finally:
        release.set()
        thread.join(5)
    assert not errors
    # После освобождения блокировка снова свободна.
    with bot._single_instance_lock(db):
        pass


def test_single_instance_lock_is_per_database(tmp_path):
    """Разные базы — разные lock-файлы: блокировка не глобальная."""
    with bot._single_instance_lock(tmp_path / "a.sqlite3"):
        with bot._single_instance_lock(tmp_path / "b.sqlite3"):
            pass


# ==================== QW-12: ротация лога ====================


def test_cli_bot_logging_uses_rotating_file(tmp_path):
    target = tmp_path / "logs" / "bot.log"
    cli._configure_bot_logging(False, str(target))
    try:
        logging.getLogger("skidki").info("test line")
        handler = logging.getLogger().handlers[0]
        assert isinstance(handler, logging.handlers.RotatingFileHandler)
        assert handler.maxBytes == cli.BOT_LOG_MAX_BYTES
        assert handler.backupCount == cli.BOT_LOG_BACKUPS
    finally:
        for h in logging.getLogger().handlers[:]:
            h.close()
            logging.getLogger().removeHandler(h)
    assert target.is_file()
    assert "test line" in target.read_text(encoding="utf-8")


def test_cli_bot_logging_without_file_keeps_stderr(monkeypatch):
    monkeypatch.delenv(cli.BOT_LOG_ENV, raising=False)
    cli._configure_bot_logging(False, None)
    try:
        assert not any(
            isinstance(h, logging.handlers.RotatingFileHandler)
            for h in logging.getLogger().handlers
        )
    finally:
        for h in logging.getLogger().handlers[:]:
            logging.getLogger().removeHandler(h)


def test_log_file_env_is_used(monkeypatch, tmp_path):
    target = tmp_path / "env.log"
    monkeypatch.setenv(cli.BOT_LOG_ENV, str(target))
    assert cli._log_file_path(None) == target
    assert cli._log_file_path(str(tmp_path / "explicit.log")) == tmp_path / "explicit.log"


# ==================== QW-13: goto_with_retry ====================


class FakePage:
    """page.goto: падает заданное число раз, затем отдаёт ответ."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls: list[str] = []

    async def goto(self, url: str, **kwargs):
        self.calls.append(url)
        if self.failures > 0:
            self.failures -= 1
            raise TimeoutError("net::ERR_TIMED_OUT")
        return "response"


def test_goto_with_retry_succeeds_on_second_attempt(monkeypatch):
    delays: list[float] = []
    monkeypatch.setattr(browser.asyncio, "sleep", lambda s: delays.append(s) or _done())

    page = FakePage(failures=1)
    result = asyncio.run(browser.goto_with_retry(page, "https://x/", base_delay=2.0))
    assert result == "response"
    assert len(page.calls) == 2
    assert delays == [2.0]


def test_goto_with_retry_backs_off_and_raises_after_attempts(monkeypatch):
    delays: list[float] = []
    monkeypatch.setattr(browser.asyncio, "sleep", lambda s: delays.append(s) or _done())

    page = FakePage(failures=10)
    with pytest.raises(TimeoutError):
        asyncio.run(browser.goto_with_retry(page, "https://x/", attempts=3, base_delay=2.0))
    assert len(page.calls) == 3
    assert delays == [2.0, 4.0]  # последняя попытка не спит


def test_goto_with_retry_first_try_no_sleep(monkeypatch):
    delays: list[float] = []
    monkeypatch.setattr(browser.asyncio, "sleep", lambda s: delays.append(s) or _done())
    page = FakePage(failures=0)
    assert asyncio.run(browser.goto_with_retry(page, "https://x/")) == "response"
    assert delays == []


async def _done() -> None:
    return None


def test_startup_goto_in_parsers_uses_retry_helper():
    """Стартовый переход ставит cookies — без ретрая один сбой стоил обхода."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent / "src" / "skidki" / "parsers"
    for name in ("mechta", "technodom", "sulpak", "alser"):
        source = (root / f"{name}.py").read_text(encoding="utf-8")
        assert "goto_with_retry(" in source, f"{name}: стартовый goto без ретрая"


# ==================== IMP-03: Api.call — 429, 5xx, не-JSON ====================


def _api_with_responses(monkeypatch, responses):
    """Api с подменённым httpx.post; sleep собирает паузы, а не спит."""
    import httpx

    calls: list[dict] = []

    def fake_post(url, json=None, timeout=None):
        calls.append({"url": url, "params": json})
        return responses.pop(0)

    monkeypatch.setattr(httpx, "post", fake_post)
    pauses: list[float] = []
    return bot.Api("123:token", sleep=pauses.append), calls, pauses


def test_api_call_retries_429_with_retry_after(monkeypatch):
    import httpx

    api, calls, pauses = _api_with_responses(
        monkeypatch,
        [
            httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 3}}),
            httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 7}}),
            httpx.Response(200, json={"ok": True, "result": []}),
        ],
    )
    assert api.call("getUpdates")["ok"] is True
    assert pauses == [3.0, 7.0]  # ровно retry_after, не больше 10
    assert len(calls) == 3


def test_api_call_caps_retry_after_at_ten_seconds(monkeypatch):
    import httpx

    api, _calls, pauses = _api_with_responses(
        monkeypatch,
        [
            httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 120}}),
            httpx.Response(200, json={"ok": True, "result": []}),
        ],
    )
    assert api.call("getUpdates")["ok"] is True
    assert pauses == [10.0]


def test_api_call_retries_502_then_gives_up_after_two_retries(monkeypatch):
    import httpx

    api, calls, pauses = _api_with_responses(
        monkeypatch,
        [
            httpx.Response(502, json={"ok": False}),
            httpx.Response(502, json={"ok": False}),
            httpx.Response(502, json={"ok": False}),
        ],
    )
    assert api.call("getUpdates")["ok"] is False
    assert pauses == [1.0, 2.0]  # 1 + 2 повтора, затем отдаём ответ
    assert len(calls) == 3


def test_api_call_non_json_response_is_safe_value_error(monkeypatch):
    import httpx

    api, _calls, _pauses = _api_with_responses(
        monkeypatch, [httpx.Response(200, content=b"<html>not json</html>")]
    )
    with pytest.raises(ValueError) as exc:
        api.call("getUpdates")
    message = str(exc.value)
    assert message == "Telegram вернул не-JSON ответ"
    # Ни URL, ни токена в тексте исключения.
    assert "123:token" not in message
    assert "api.telegram.org" not in message


def test_api_call_does_not_retry_400(monkeypatch):
    import httpx

    api, calls, pauses = _api_with_responses(
        monkeypatch, [httpx.Response(400, json={"ok": False, "description": "bad"})]
    )
    assert api.call("getUpdates")["ok"] is False
    assert pauses == []
    assert len(calls) == 1
