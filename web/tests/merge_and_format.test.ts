import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mergeSnapshots } from '../src/lib/utils/merge.ts';
import { effectivePrice, groupLabel, installmentLabel, safeExternalUrl, kaspiSearchUrl } from '../src/lib/utils/format.ts';

test('groupLabel translates "other" to Russian label instead of raw slug', () => {
	assert.equal(groupLabel('other'), '🗂 Прочее');
	assert.equal(groupLabel('phones'), '📱 Смартфоны');
});

test('mergeSnapshots ranks real drops with null drop_pct and computes honest avg_discount', () => {
	const cloud = {
		updated_at: '2026-11-12T10:00:00Z',
		deals: [
			{
				product: { shop: 'evrika', sku: 'e-deal', title: 'Наушники', price: 80_000, url: '#', in_stock: true },
				signal: 'deal' as const,
				drop_pct: 20,
				fair_discount: 10,
				value_score: 55,
				badges: []
			}
		],
		shops: [{ name: 'evrika', label: 'Эврика', last_crawl: '2026-11-12T10:00:00Z', item_count: 3000, status: 'ok' as const }],
		stats: { total_products: 3000, total_deals: 1, avg_discount: 20 }
	};
	const local = {
		updated_at: '2026-11-12T10:30:00Z',
		deals: [
			{
				product: { shop: 'mechta', sku: 'm-drop', title: 'Ноутбук', price: 280_000, url: '#', in_stock: true },
				signal: 'drop' as const,
				drop_pct: null,
				fair_discount: 35,
				value_score: 82,
				badges: ['Выбор ИС', 'Честная скидка']
			}
		],
		shops: [{ name: 'mechta', label: 'Мечта', last_crawl: '2026-11-12T10:30:00Z', item_count: 7500, status: 'ok' as const }],
		stats: { total_products: 7500, total_deals: 1, avg_discount: 35 }
	};

	const merged = mergeSnapshots(cloud, local)!;
	// Реальное снижение цены без старого ценника (value_score=82, fair_discount=35) должно быть первым, а не падать в 0!
	assert.deepEqual(merged.deals.map((d) => d.product.sku), ['m-drop', 'e-deal']);
	// Медиана эффективных скидок [10, 35] -> 35 (а не [0, 20] -> 20)
	assert.equal(merged.stats.avg_discount, 35);
});

test('safeExternalUrl пропускает только http(s)', () => {
	for (const ok of [
		'https://www.mechta.kz/product/a17/',
		'http://shop.kz/offer/77/',
		'  https://alser.kz/p/x  ' // пробелы обрезаются
	]) {
		assert.ok(safeExternalUrl(ok), `должна пройти: ${ok}`);
	}
	assert.equal(safeExternalUrl('https://www.mechta.kz/product/a17/'), 'https://www.mechta.kz/product/a17/');
});

test('safeExternalUrl отбрасывает опасные и пустые значения', () => {
	for (const bad of [
		'javascript:alert(1)',
		'JavaScript:alert(1)',
		'data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==',
		'#',
		'#/deals',
		'',
		'   ',
		null,
		undefined,
		'not a url',
		'//evil.example/x', // протокол-относительная без базы не http(s)
		'ftp://example.com/f',
		'file:///etc/passwd'
	]) {
		assert.equal(safeExternalUrl(bad as string | null | undefined), null, `не должна пройти: ${String(bad)}`);
	}
});

test('kaspiSearchUrl кодирует название и ведёт на поиск Kaspi.kz', () => {
	const url = kaspiSearchUrl('iPhone 16 128GB');
	assert.equal(url, 'https://kaspi.kz/shop/search/?text=iPhone%2016%20128GB');
	// Спецсимволы не ломают URL и не открывают инъекцию параметра.
	const tricky = kaspiSearchUrl('Телевизор & "кавычки" #1');
	assert.ok(tricky.startsWith('https://kaspi.kz/shop/search/?text='));
	// encodeURIComponent экранирует & и #: название не разрывает строку запроса.
	assert.equal(tricky, 'https://kaspi.kz/shop/search/?text=' + encodeURIComponent('Телевизор & "кавычки" #1'));
	assert.equal(new URL(tricky).searchParams.get('text'), 'Телевизор & "кавычки" #1');
});

test('avg_discount игнорирует «Рисованную?» с большим drop_pct (IMP-01)', () => {
	const deal = (shop: string, sku: string, fair: number | null, drop: number | null, badges: string[] = []) => ({
		product: { shop, sku, title: sku, price: 1000, url: '#', in_stock: true },
		signal: 'deal' as const,
		drop_pct: drop,
		fair_discount: fair,
		badges
	});
	const cloud = {
		updated_at: '2026-12-01T10:00:00Z',
		deals: [
			// Честная подтверждённая скидка — единственный вклад в медиану.
			deal('evrika', 'honest', 20, 25),
			// «Рисованная?»: заявлено −90%, реально подтверждено 5 — не должно тянуть среднее.
			deal('evrika', 'painted', 5, 90, ['Рисованная?']),
			// Заявка без подтверждения истории — тоже мимо.
			deal('evrika', 'unknown', null, 80)
		],
		shops: [{ name: 'evrika', label: 'Эврика', last_crawl: '2026-12-01T10:00:00Z', item_count: 10, status: 'ok' as const }],
		stats: { total_products: 10, total_deals: 3, avg_discount: 90 }
	};
	// Тот же срез как local: merge пересчитывает stats (без merge — как есть).
	const merged = mergeSnapshots(cloud, cloud)!;
	// Медиана по [20] — painted 5 и unknown 80 отброшены, −90% не завышает.
	assert.equal(merged.stats.avg_discount, 20);
});

test('avg_discount = 0, когда подтверждённых скидок нет', () => {
	const cloud = {
		updated_at: '2026-12-01T10:00:00Z',
		deals: [
			{
				product: { shop: 'evrika', sku: 'p', title: 'p', price: 1000, url: '#', in_stock: true },
				signal: 'deal' as const,
				drop_pct: 80,
				fair_discount: 0,
				badges: ['Рисованная?']
			}
		],
		shops: [{ name: 'evrika', label: 'Эврика', last_crawl: '2026-12-01T10:00:00Z', item_count: 10, status: 'ok' as const }],
		stats: { total_products: 10, total_deals: 1, avg_discount: 80 }
	};
	assert.equal(mergeSnapshots(cloud, cloud)!.stats.avg_discount, 0);
});

test('effectivePrice: цена минус бонус только при 0 < bonus < price', () => {
	assert.equal(effectivePrice(150_000, 5_000), 145_000);
	assert.equal(effectivePrice(150_000, null), null);
	assert.equal(effectivePrice(150_000, undefined), null);
	assert.equal(effectivePrice(150_000, 0), null);
	assert.equal(effectivePrice(150_000, -5_000), null);
	assert.equal(effectivePrice(150_000, 150_000), null);
	assert.equal(effectivePrice(150_000, 200_000), null);
	assert.equal(effectivePrice(Number.NaN, 5_000), null);
});

test('installmentLabel: 0-0-N и платёж вверх до целого тенге', () => {
	const label = installmentLabel(450_000, 12);
	assert.ok(label);
	assert.equal(label!.replace(/\u00a0/g, ' '), '0-0-12 · от 37 500 ₸/мес');
	// 100 000 / 24 = 4166.67 → ceil 4167.
	assert.equal(installmentLabel(100_000, 24)!.replace(/\u00a0/g, ' '), '0-0-24 · от 4 167 ₸/мес');
	for (const months of [null, undefined, 0, 1, 1.5, -12]) {
		assert.equal(installmentLabel(450_000, months as number | null | undefined), null);
	}
	assert.equal(installmentLabel(0, 12), null);
	assert.equal(installmentLabel(-100_000, 12), null);
});
