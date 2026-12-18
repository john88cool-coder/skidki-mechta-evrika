import logging

from skidki import cli


def test_http_client_logs_never_carry_bot_token(caplog):
    # httpx на INFO логирует полный URL, а в URL Bot API — токен бота.
    cli._configure_logging(verbose=True)
    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("httpx").info("POST https://api.telegram.org/bot123:SECRET/sendMessage")
    assert "SECRET" not in caplog.text


def test_cli_crawl_fail_on_error_default_is_off(monkeypatch):
    captured: dict = {}

    def fake_run_once(notifier, shops=None, config=None, db_path=None, fail_on_error=False):
        captured["fail_on_error"] = fail_on_error
        return 0

    monkeypatch.setattr(cli, "run_once", fake_run_once)
    assert cli.main(["crawl", "--console", "--shop", "mechta"]) == 0
    assert captured["fail_on_error"] is False


def test_cli_crawl_fail_on_error_returns_1(monkeypatch):
    def fake_run_once(notifier, shops=None, config=None, db_path=None, fail_on_error=False):
        assert fail_on_error is True
        raise cli.CrawlFailed("обход завершился с ошибками: alser: RuntimeError: HTTP 403")

    monkeypatch.setattr(cli, "run_once", fake_run_once)
    assert cli.main(["crawl", "--console", "--fail-on-error", "--shop", "alser"]) == 1
