# skidki — веб-панель

Статическая панель мониторинга скидок (SvelteKit + Tailwind + ECharts),
публикуется на GitHub Pages. Бэкенда нет: все данные — JSON-срезы, которые
готовит обход (`skidki export`) в `web/static/data`, а workflow `crawl` кладёт
на ветку `gh-pages`.

## Быстрый старт

```bash
cd web
npm ci                   # зависимости по lock-файлу
python -m skidki.export  # данные из локальной базы в web/static/data
npm run dev              # http://localhost:5173
```

## Проверки

```bash
npm test        # node --test: юнит-тесты и кросс-контрактные с бэкендом
npm run check   # svelte-check: типы и a11y-предупреждения (0 errors/warnings)
npm run build   # production-сборка в build/
```

`npm test` включает сравнение констант окон (`TREND_WINDOW_DAYS` и др.) с
живыми `Thresholds` Python-бэкенда. Исполнитель перебирается автоматически:
`uv` → `python3` → `py -3` → `python`; если Python в системе нет, этот один
тест помечается skipped, остальные идут.

Проверить собранную версию и CSP:

```bash
npm run build
npm run preview          # http://localhost:4173
```

## Данные на диске

- `data/latest.json` — витрина: сделки, статусы магазинов, статистика;
- `data/history.json` — legacy-история для карточек;
- `data/catalog-v2/<shop>/index.json` — весь каталог магазина;
- `data/catalog-v2/<shop>/history/<bucket>.json` — история по 64 бакетам
  (бакет = первый байт SHA-256(sku) % 64); формула продублирована в
  `src/lib/utils/catalog-source.ts` и закреплена общим тестовым вектором;
- `data/catalog-v2/manifest.json` — SHA-256 каждого ресурса;
- `data/deals.xml` — публичный RSS подтверждённых снижений.

`data/local/` — срез домашнего ПК (mechta), который панель подмешивает к
облачному. Сторона выбирается по свежести `last_crawl` (см. `merge.ts`).

## Устройство

- `src/lib/utils/catalog-source.ts` — загрузчик catalog-v2: выбор стороны,
  проверка хешей, ленивые бакеты истории, ограниченный кэш;
- `src/lib/utils/merge.ts` — слияние облачного и локального срезов;
- `src/lib/utils/catalog-search.ts` — поиск: SKU/URL, алиасы брендов
  (`айфон → iphone`) и транслитерация кириллицы;
- `src/lib/components/PriceChart.svelte` — график; ECharts грузится лениво
  отдельным чанком (`utils/echarts-runtime.ts`, tree-shaken);
- `src/app.html` — CSP (только свои ресурсы + шрифты Google) и RSS-discovery.
