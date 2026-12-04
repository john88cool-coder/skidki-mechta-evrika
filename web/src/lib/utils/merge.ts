import type { DashboardData, ShopSource, ShopStatus } from '../types';

function median(values: number[]): number {
	if (!values.length) return 0;
	const sorted = [...values].sort((a, b) => a - b);
	return sorted[Math.floor(sorted.length / 2)];
}

/** Метка обхода в миллисекундах; пустая или невалидная строка — данных нет. */
export function crawlMillis(value: string | null | undefined): number | null {
	if (!value) return null;
	const parsed = Date.parse(value);
	return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Сторона с более свежим last_crawl — общее правило mergeSnapshots и
 * selectShopSources. Метка есть только у одной стороны — она и побеждает;
 * у обеих — более поздняя; при равенстве — local (гибридный режим: ПК
 * публикует те же магазины и его срез считается основным). Обе метки
 * отсутствуют — cloud: локальному срезу нечем доказать свежесть.
 */
export function pickFresherSide(
	cloudCrawl: string | null | undefined,
	localCrawl: string | null | undefined
): ShopSource {
	const cloud = crawlMillis(cloudCrawl);
	const local = crawlMillis(localCrawl);
	if (local === null) return 'cloud';
	if (cloud === null) return 'local';
	return local >= cloud ? 'local' : 'cloud';
}

/**
 * Облачный срез + срез домашнего ПК (data/local/). mechta обходится только
 * с ПК: облачный срез её не знает и помечал «требует проверки». Сторона
 * выбирается по магазину и по свежести last_crawl: разовый локальный обход
 * чужих сетей оставлял в локальной базе 4-дневный срез, который затирал
 * свежий 2-часовой облачный (CRIT-01). Статус и сделки берутся строго от
 * победившей для магазина стороны.
 */
export function mergeSnapshots(cloud: DashboardData | null, local: DashboardData | null): DashboardData | null {
	if (!local) return cloud;
	if (!cloud) return local;
	const localShops = new Map(local.shops.map((s) => [s.name, s]));
	const sides = new Map<string, ShopSource>();
	for (const s of cloud.shops) sides.set(s.name, pickFresherSide(s.last_crawl, localShops.get(s.name)?.last_crawl));
	for (const s of local.shops) if (!sides.has(s.name)) sides.set(s.name, pickFresherSide(null, s.last_crawl));
	const localWins = new Set([...sides].filter(([, side]) => side === 'local').map(([name]) => name));
	if (!localWins.size) return cloud;
	const shops = cloud.shops.map((s) => (localWins.has(s.name) ? localShops.get(s.name)! : s));
	for (const s of local.shops) if (localWins.has(s.name) && !shops.some((x) => x.name === s.name)) shops.push(s);
	const suspicious = (d: DashboardData['deals'][number]) => (d.badges ?? []).includes('Рисованная?');
	const effectivePct = (d: DashboardData['deals'][number]) =>
		(d.fair_discount ?? 0) > 0 ? d.fair_discount! : (d.drop_pct ?? 0);
	const deals = [
		...cloud.deals.filter((d) => sides.get(d.product.shop) !== 'local'),
		...local.deals.filter((d) => sides.get(d.product.shop) === 'local')
	].sort(
		(a, b) =>
			Number(suspicious(a)) - Number(suspicious(b)) ||
			(b.value_score ?? -1) - (a.value_score ?? -1) ||
			effectivePct(b) - effectivePct(a)
	);
	// IMP-01: средняя скидка — только подтверждённые историей и не «Рисованная?».
	// Заявленный процент painted-скидки её завышал и расходился с бэкендом
	// (export.py: fair_discount > 0 без бейджа «Рисованная?»).
	const discounts = deals
		.filter((d) => (d.fair_discount ?? 0) > 0 && !suspicious(d))
		.map((d) => d.fair_discount!);
	return {
		updated_at: cloud.updated_at > local.updated_at ? cloud.updated_at : local.updated_at,
		deals,
		shops,
		stats: {
			total_products: shops.reduce((sum, s) => sum + (s.item_count ?? 0), 0),
			total_deals: deals.length,
			avg_discount: median(discounts)
		}
	};
}


/** Статус «актуально» считается при выгрузке и стареет вместе со срезом:
 * облачный срез 9-часовой давности всё ещё говорил «актуально». */
export function withFreshness(data: DashboardData, now = Date.now(), staleAfterMs = 6 * 3600_000): DashboardData {
	return {
		...data,
		shops: data.shops.map((s) =>
			s.status === 'ok' && s.last_crawl && now - new Date(s.last_crawl).getTime() > staleAfterMs
				? { ...s, status: 'warning' as const }
				: s
		)
	};
}

export interface Freshness {
	/** Самый давний успешный обход среди магазинов — по нему судим о свежести панели. */
	oldest: string | null;
	newest: string | null;
	stale: boolean;
}

/** Свежесть панели — по самому старому магазину: один свежий срез не делает свежими остальные. */
export function freshnessOf(shops: Pick<ShopStatus, 'last_crawl'>[], now = Date.now(), staleAfterMs = 6 * 3600_000): Freshness {
	const times = shops
		.map((s) => s.last_crawl)
		.filter((t): t is string => !!t && Number.isFinite(Date.parse(t)))
		.sort((a, b) => Date.parse(a) - Date.parse(b));
	if (!times.length) return { oldest: null, newest: null, stale: true };
	return { oldest: times[0], newest: times[times.length - 1], stale: now - Date.parse(times[0]) > staleAfterMs };
}
