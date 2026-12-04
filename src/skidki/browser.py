"""Общий браузер Playwright для обоих магазинов.

Настоящий Chromium проходит JS-челлендж Cloudflare, которым закрыты оба сайта,
но только если не выдаёт себя за автоматизацию. Смок 2026-09-13 на mechta:
старый headless с подменённым UA (Chrome/128 при движке 151, бренд
HeadlessChrome в Client Hints, navigator.webdriver = true) получал 200 на
первый запрос к API и 403 «Just a moment» на все следующие. Новый headless с
родным UA без «HeadlessChrome» и без флага автоматизации — 12 из 12.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, Route, async_playwright

log = logging.getLogger("skidki.browser")

# Картинки, шрифты и медиа данных не несут — не грузим их.
_BLOCKED_RESOURCES = frozenset({"image", "font", "media"})
_LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled"]
_HIDE_WEBDRIVER = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"


async def goto_with_retry(
    page: Page,
    url: str,
    *,
    attempts: int = 3,
    base_delay: float = 2.0,
    **kwargs: Any,
) -> Any:
    """`page.goto` с повтором при сетевых/таймаут-ошибках Playwright.

    Стартовый переход ставит cookies (Cloudflare, город, сессия), без которых
    API магазина отвечает 403/404 — один сетевой сбой стоил всего обхода.
    Пауза растёт: base_delay, 2×base_delay, … Последняя попытка пробрасывает
    исходное исключение: глотать его значило бы отдать пустой каталог как
    успешный обход.
    """
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return await page.goto(url, **kwargs)
        except Exception as exc:  # noqa: BLE001 — таймаут, обрыв, net::ERR: повторяем
            last_error = exc
            if attempt >= attempts:
                break
            delay = base_delay * 2 ** (attempt - 1)
            log.warning(
                "goto %s: %s — повтор %d/%d через %.1f с",
                url, type(exc).__name__, attempt, attempts - 1, delay,
            )
            await asyncio.sleep(delay)
    assert last_error is not None
    raise last_error


async def _block_heavy(route: Route) -> None:
    if route.request.resource_type in _BLOCKED_RESOURCES:
        await route.abort()
    else:
        await route.continue_()


async def _native_user_agent(browser: Browser) -> str:
    """Родной UA движка без «HeadlessChrome».

    Версия в UA обязана совпадать с Client Hints (sec-ch-ua): расхождение —
    готовый признак бота. Поэтому UA не придумываем, а только чистим.
    """
    page = await browser.new_page()
    try:
        agent = await page.evaluate("navigator.userAgent")
    finally:
        await page.close()
    return agent.replace("HeadlessChrome", "Chrome")


@asynccontextmanager
async def open_browser(headless: bool = True) -> AsyncIterator[tuple[Browser, str]]:
    """Единый процесс Chromium + его очищенный родной User-Agent."""
    async with async_playwright() as playwright:
        # channel="chromium" — новый headless (полный Chromium), а не headless shell,
        # который представляется брендом HeadlessChrome.
        browser = await playwright.chromium.launch(
            headless=headless, channel="chromium", args=_LAUNCH_ARGS
        )
        try:
            ua = await _native_user_agent(browser)
            yield browser, ua
        finally:
            await browser.close()


@asynccontextmanager
async def open_shop_context(browser: Browser, user_agent: str) -> AsyncIterator[BrowserContext]:
    """Изолированный контекст для одного магазина (свои cookies, storage и роуты)."""
    context = await browser.new_context(user_agent=user_agent, locale="ru-RU")
    try:
        await context.add_init_script(_HIDE_WEBDRIVER)
        await context.route("**/*", _block_heavy)
        yield context
    finally:
        await context.close()


@asynccontextmanager
async def open_context(headless: bool = True) -> AsyncIterator[BrowserContext]:
    async with open_browser(headless=headless) as (browser, ua):
        async with open_shop_context(browser, ua) as context:
            yield context
