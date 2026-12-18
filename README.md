# skidki-mechta-evrika

> 📖 **[Полная инструкция по ИС с визуальной демонстрацией](docs/instruction.html)** · [Карта рынка KZ](docs/KZ_MARKET_2026.md) · [Метрика лучшего товара](docs/RANKING_2026.md)

Бот следит за ценами в шести магазинах Казахстана и пишет в Telegram о новых
скидках магазина от −20% (цена от 20 000 ₸) и о падениях цены по собственной
истории.

- **mechta.kz** — все товары 6 разделов (~7 600), JSON API каталога через Playwright.
- **evrika.com** — ~150 листовых категорий тех же разделов, SSR-карточки каталога и RSC-поток (App Router) через Playwright.
- **shop.kz** — 38 разделов /offers/<slug>/ (Битрикс, SSR), карточки в `data-product` JSON.
- **sulpak.kz** — 50 категорий /f/<className>/, SSR + AJAX /Filter/LoadProducts.
- **technodom.kz** — 6 корней каталога через API katalog/api/v2 (сортировка по скидке),
  ~9 200 позиций.
- **alser.kz** — все категории из сайтмапа через POST mobapi-v3-get-catalog, ~900 позиций.

Сигналы: новая скидка магазина от `deal_pct`% (первый обход молча запоминает
текущие) · цена ниже медианы за 14 дней на `drop_pct`% · минимум за 30 дней ·
цель из `rules.toml` · возврат в наличие позиции с целью. Одна сводка на обход — по группам, с кнопкой настройки групп.

## Запуск на домашнем ПК (Планировщик Windows)

mechta и alser блокируют IP дата-центров GitHub: Cloudflare отвечает 403 на
mechta, а сайтмап alser с 2026-12-10 стабильно отдаёт 403 раннерам Actions.
Поэтому с домашнего ПК обходятся **mechta и alser**, а остальные четыре
магазина (evrika, shop.kz, sulpak, technodom) — в GitHub Actions.

1. Скопировать `.env.example` в `.env` и вписать `TELEGRAM_BOT_TOKEN`.
2. `pip install -e ".[dev]"` и `python -m playwright install chromium`.
3. `powershell -ExecutionPolicy Bypass -File deploy\install_task.ps1` — задача
   `skidki-crawl`: каждые 2 часа (в :17), пока вы в системе; пропущенный запуск
   выполняется при первой возможности.
4. Чтобы облачные обходы запускались каждые 2 часа даже когда GitHub
   пропускает scheduled-запуски, создайте fine-grained PAT
   (Settings → Developer settings → Personal access tokens → Fine-grained
   tokens) с правом **Actions: Read and write** только на репозиторий
   `john88cool-coder/skidki-mechta-evrika` и впишите его в `.env`:
   `GITHUB_DISPATCH_TOKEN=...`. Без токена `skidki trigger-cloud` просто
   пропускается и завершается с кодом 0.

После локального обхода `deploy\run_crawl.cmd` вызывает
`python -m skidki.cli trigger-cloud` (best-effort, даже если локальный обход
или публикация завершились ошибкой): команда проверяет последний запуск
`crawl.yml` и не создаёт дубль, если он ещё идёт или был менее 90 минут назад.

Логи — `logs\crawl-ДАТА.log` (14 дней), база — `data\skidki.sqlite3`.
Удалить задачу: `Unregister-ScheduledTask -TaskName skidki-crawl -Confirm:$false`.

Пороги и цели — в [`rules.toml`](rules.toml), код не нужен.

### Сводка и группы уведомлений

Одна сводка на обход: находки по шести группам (разделы mechta; категории evrika
разложены по ним же), у каждой — процент, цена, старая цена и ссылка на товар.
Кнопка «⚙️ Группы уведомлений» под сводкой и команда `/groups` включают и выключают
группы; `/status` — когда были обходы и сколько находок в очереди.

Команды слушателя:

| Команда | Что делает |
|---|---|
| `/groups` | включает и выключает группы уведомлений |
| `/status` | свежесть обходов и размер очереди находок |
| `/search <запрос>` | поиск товара по базе с лучшей ценой |
| `/watch <запрос> <цена>` | подписка на цену («айфон 16 450к», «1 200 000 ₸») |
| `/watches` | список подписок и точных целей |
| `/watchitem <код>` | точная цель из карточки товара (подтверждение кнопкой) |

Кнопки обслуживает слушатель — отдельная задача Планировщика:
`powershell -ExecutionPolicy Bypass -File deploy\install_bot_task.ps1` (`skidki-bot`:
при входе в Windows, перезапуск после сбоя, лог — `logs\bot.log`).

## Веб-панель

Статическая панель на GitHub Pages: топ-скидки, графики истории цен, статус
обходов по магазинам, фильтры (магазин, группа, глубина скидки, поиск).

Stage 2 добавил каталог и карточку товара:

- **catalog-v2** — весь наблюдаемый каталог каждого магазина (`index.json`) и
  история, разложенная по 64 бакетам `history/<bucket>.json` (бакет — первый
  байт SHA-256(sku) % 64). Карточка тянет один бакет вместо 8+ МБ монолита;
- **карточка `/item`** — вердикт истории, график, предложения той же
  комплектации в других магазинах, кнопка «В магазин» и сверка
  «Kaspi.kz · сверить» (поиск по названию на kaspi.kz);
- **поиск** понимает русские названия брендов: `айфон` → iPhone, `дайсон` →
  Dyson, `сяоми` → Xiaomi, плюс транслитерация неизвестных названий;
- **RSS** — `data/deals.xml` с 50 сильнейшими подтверждёнными снижениями
  (ссылка в подвале и `<link rel="alternate">` в `<head>`).

- Адрес: `https://john88cool-coder.github.io/skidki-mechta-evrika/`
- Фронтенд — `web/` (SvelteKit + Tailwind + ECharts), сборка — workflow
  `dashboard`, данные — workflow `crawl` (папка `data/` на gh-pages)
- Срез для панели: `skidki export` (пишет `web/static/data/*.json`)
- Карточки показывают миниатюру товара: парсеры берут первый кадр из ответа
  магазина, где CDN умеет ресайз — просят уменьшенную версию (mechta `?w=400`:
  17 КБ вместо 115 КБ); картинки грузятся лениво и прямо с CDN магазинов,
  трафик панели их не кэширует

Локально:

```bash
cd web
npm install
python -m skidki.export   # данные из локальной базы в web/static/data
npm run dev
```

## Workflows

| Workflow | Когда | Что делает |
|---|---|---|
| crawl | по schedule (в :17) и `trigger-cloud` с ПК | обход 4 магазинов (evrika, shopkz, sulpak, technodom), Telegram, база → кэш Actions, данные → gh-pages |
| dashboard | push в `web/**` | сборка панели → gh-pages |
| watchdog | 06:00 и 18:00 UTC | тревога, если обходов нет дольше 6 часов |
| tests | push в main и PR | pytest + `npm test` / `npm run check` / `npm run build` |
| sample | вручную | пример карточек уведомлений на текущих скидках из базы |
| probe | вручную | проверка, пускает ли Cloudflare IP раннера |

База — SQLite в кэше Actions: каждый обход берёт свежую копию и сохраняет новую.
В кэш и в артефакт база кладётся **сжатой** (`data/skidki.sqlite3.gz`, ~в 3–4 раза
меньше): несжатые 57 МБ 12 раз в сутки вытесняли кэш. Первый запуск после
обновления подхватывает и старый несжатый кэш (`restore-keys: skidki-db-`).
Резервная копия — артефакт запуска на 7 дней (`gzip -dc skidki-db.gz > skidki.sqlite3`).
История хранится отрезками «цена держалась с … по …», 35 дней.

## Локально

```bash
pip install -e ".[dev]"
python -m playwright install chromium
pytest -q                       # бэкенд
skidki doctor                   # диагностика: база, обходы, секреты, индексы
skidki crawl --console --shop mechta --shop alser
```

Фронтенд проверяется отдельно:

```bash
cd web
npm ci
npm test        # юнит- и кросс-контрактные тесты
npm run check   # типы и a11y
npm run build
```

Разведка сайтов и решения — [RECON_2026-09-13.md](RECON_2026-09-13.md).
