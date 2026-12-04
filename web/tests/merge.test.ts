import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mergeSnapshots } from '../src/lib/utils/merge.ts';

const shop = (name: string, last_crawl: string | null, item_count = 10) => ({
	name, label: name, last_crawl, item_count, status: last_crawl ? 'ok' as const : 'error' as const
});
const deal = (shopName: string, sku: string, drop_pct: number, badges: string[] = []) => ({
	product: { shop: shopName, sku, title: sku, price: 100, url: '#', in_stock: true },
	signal: 'deal' as const, drop_pct, badges
});

const cloud = {
	updated_at: '2026-09-23T00:00:00+00:00',
	deals: [deal('evrika', 'e1', 40), deal('mechta', 'stale', 90)],
	shops: [shop('mechta', null, 0), shop('evrika', '2026-09-23T00:00:00+00:00', 3772)],
	stats: { total_products: 3772, total_deals: 2, avg_discount: 65 }
};
const local = {
	updated_at: '2026-09-23T01:00:00+00:00',
	deals: [deal('mechta', 'm1', 60), deal('mechta', 'fake', 80, ['Рисованная?']), deal('evrika', 'old', 99)],
	shops: [shop('mechta', '2026-09-23T01:00:00+00:00', 7717), shop('evrika', null, 0)],
	stats: { total_products: 7717, total_deals: 3, avg_discount: 60 }
};

test('local snapshot replaces only the shops the PC actually crawled', () => {
	const merged = mergeSnapshots(cloud, local)!;
	assert.deepEqual(merged.shops.map((s) => [s.name, s.item_count]), [['mechta', 7717], ['evrika', 3772]]);
	// evrika — из облака, mechta — из ПК; «old» evrika из локального среза отброшен.
	assert.deepEqual(merged.deals.map((d) => d.product.sku), ['m1', 'e1', 'fake']);
	assert.equal(merged.stats.total_products, 7717 + 3772);
	assert.equal(merged.updated_at, local.updated_at);
});

test('missing snapshots degrade gracefully', () => {
	assert.equal(mergeSnapshots(cloud, null), cloud);
	assert.equal(mergeSnapshots(null, local), local);
	assert.equal(mergeSnapshots(null, null), null);
});

test('older local last_crawl does not overwrite fresher cloud (CRIT-01)', () => {
	// Локальная база ПК сохранила 4-дневный срез чужих сетей: магазин есть в
	// local.shops с last_crawl, но облако обошло его на 2 часа назад.
	const cloudFresh = {
		updated_at: '2026-12-01T12:00:00+00:00',
		deals: [deal('evrika', 'cloud-fresh', 40), deal('sulpak', 'sulpak-fresh', 30)],
		shops: [
			shop('evrika', '2026-12-01T12:00:00+00:00', 3772),
			shop('sulpak', '2026-12-01T12:00:00+00:00', 2100),
			shop('mechta', null, 0)
		],
		stats: { total_products: 5872, total_deals: 2, avg_discount: 35 }
	};
	const localStale = {
		updated_at: '2026-11-27T09:00:00+00:00',
		deals: [deal('evrika', 'local-stale', 99), deal('sulpak', 'sulpak-stale', 88), deal('mechta', 'm1', 60)],
		shops: [
			shop('evrika', '2026-11-27T09:00:00+00:00', 3000),
			shop('sulpak', '2026-11-27T09:00:00+00:00', 1900),
			shop('mechta', '2026-11-27T09:00:00+00:00', 7717)
		],
		stats: { total_products: 12617, total_deals: 3, avg_discount: 60 }
	};
	const merged = mergeSnapshots(cloudFresh, localStale)!;
	// Статусы evrika и sulpak — облачные (свежие), mechta — локальная.
	assert.deepEqual(merged.shops.map((s) => [s.name, s.last_crawl]), [
		['evrika', '2026-12-01T12:00:00+00:00'],
		['sulpak', '2026-12-01T12:00:00+00:00'],
		['mechta', '2026-11-27T09:00:00+00:00']
	]);
	// Сделки: чужие сети — из облака, локальный срез их не перекрывает.
	assert.deepEqual(merged.deals.map((d) => d.product.sku), ['m1', 'cloud-fresh', 'sulpak-fresh']);
	assert.equal(merged.stats.total_products, 3772 + 2100 + 7717);
});

test('fresher or equal local last_crawl still wins for its shop', () => {
	const cloudData = {
		updated_at: '2026-12-01T12:00:00+00:00',
		deals: [deal('evrika', 'cloud-evrika', 40)],
		shops: [shop('evrika', '2026-12-01T12:00:00+00:00', 3772)],
		stats: { total_products: 3772, total_deals: 1, avg_discount: 40 }
	};
	const localData = (stamp: string) => ({
		updated_at: '2026-12-01T13:00:00+00:00',
		deals: [deal('evrika', 'local-evrika', 45), deal('mechta', 'local-mechta', 60)],
		shops: [
			shop('evrika', stamp, 3800),
			shop('mechta', stamp, 7717)
		],
		stats: { total_products: 11517, total_deals: 2, avg_discount: 55 }
	});
	// local новее облака — побеждает по обоим магазинам, сделки его.
	const fresher = mergeSnapshots(cloudData, localData('2026-12-01T13:00:00+00:00'))!;
	assert.deepEqual(fresher.shops.map((s) => [s.name, s.item_count]), [['evrika', 3800], ['mechta', 7717]]);
	assert.deepEqual(fresher.deals.map((d) => d.product.sku), ['local-mechta', 'local-evrika']);
	// точное равенство — тоже local (обратная совместимость гибрида).
	const equal = mergeSnapshots(cloudData, localData('2026-12-01T12:00:00+00:00'))!;
	assert.deepEqual(equal.shops.map((s) => [s.name, s.item_count]), [['evrika', 3800], ['mechta', 7717]]);
	assert.deepEqual(equal.deals.map((d) => d.product.sku), ['local-mechta', 'local-evrika']);
});

test('invalid or empty last_crawl counts as missing', () => {
	const cloudData = {
		updated_at: '2026-12-01T12:00:00+00:00',
		deals: [deal('evrika', 'cloud-only', 40)],
		shops: [shop('evrika', '2026-12-01T12:00:00+00:00', 3772)],
		stats: { total_products: 3772, total_deals: 1, avg_discount: 40 }
	};
	const localBroken = {
		updated_at: '2026-12-01T13:00:00+00:00',
		deals: [deal('evrika', 'local-broken', 99)],
		shops: [
			{ ...shop('evrika', 'не-дата', 10) },
			{ ...shop('mechta', '', 0) }
		],
		stats: { total_products: 10, total_deals: 1, avg_discount: 99 }
	};
	const merged = mergeSnapshots(cloudData, localBroken)!;
	assert.deepEqual(merged.shops.map((s) => [s.name, s.item_count]), [['evrika', 3772]]);
	assert.deepEqual(merged.deals.map((d) => d.product.sku), ['cloud-only']);
});

test('shop status ages with the snapshot', async () => {
	const { withFreshness } = await import('../src/lib/utils/merge.ts');
	const now = Date.parse('2026-09-23T10:00:00Z');
	const data = { ...cloud, shops: [shop('evrika', '2026-09-23T01:00:00Z'), shop('mechta', '2026-09-23T09:00:00Z')] };
	assert.deepEqual(withFreshness(data, now).shops.map((s) => s.status), ['warning', 'ok']);
});
