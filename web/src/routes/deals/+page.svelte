<script lang="ts">
	import { page } from '$app/state';
	import { replaceState } from '$app/navigation';
	import { untrack } from 'svelte';
	import { dashboard } from '#lib/stores/data.svelte.js';
	import { favorites, favId } from '#lib/stores/favorites.svelte.js';
	import DealCard from '#lib/components/DealCard.svelte';
	import SkeletonCard from '#lib/components/SkeletonCard.svelte';
	import { shopLabel, groupLabel } from '#lib/utils/format.js';
	import { verdictOf, isReal, verdictLabel, type VerdictKind } from '#lib/utils/verdict.js';
	import { bySortKey, sortLabel, type SortKey } from '#lib/utils/sort.js';
	import { locale } from '#lib/stores/locale.svelte.js';
	import { countExtraFilters } from '#lib/utils/filters.js';
	import { brandKey, brandOptions } from '#lib/utils/brands.js';
	import { Search, X, SlidersHorizontal, ArrowUpDown, Heart, ChevronDown } from '@lucide/svelte';

	type VerdictFilter = 'all' | 'real' | VerdictKind;
	const SORTS: SortKey[] = ['real', 'new', 'claimed', 'price', 'price_desc', 'title'];
	const VERDICT_FILTERS: VerdictFilter[] = ['all', 'real', 'honest', 'inflated', 'pumped', 'painted', 'unknown'];
	const PAGE = 24;

	const initial = untrack(() => page.url.searchParams);
	let query = $state(initial.get('q') ?? '');
	let shop = $state<string>(initial.get('shop') ?? 'all');
	let group = $state<string>(initial.get('group') ?? 'all');
	let brand = $state<string>(brandKey(initial.get('brand')) || 'all');
	let minPct = $state(Math.max(0, Math.min(90, Number(initial.get('min')) || 0)));
	let priceMax = $state<string>(initial.get('pmax') ?? 'all');
	let inStockOnly = $state(initial.get('stock') === '1');
	let favOnly = $state(initial.get('fav') === '1');
	let verdictFilter = $state<VerdictFilter>(
		VERDICT_FILTERS.includes(initial.get('v') as VerdictFilter) ? (initial.get('v') as VerdictFilter) : 'all'
	);
	let sort = $state<SortKey>(SORTS.includes(initial.get('sort') as SortKey) ? (initial.get('sort') as SortKey) : 'real');
	let limit = $state(PAGE);
	// Дополнительные фильтры скрыты под кнопкой: поиск, сортировка и вердикт остаются сверху.
	let extraCount = $derived(
		countExtraFilters({ shop, group, brand, minPct, priceMax, inStockOnly, favOnly })
	);
	let moreOpen = $state(untrack(() => extraCount) > 0);

	let returnTo = $derived.by(() => {
		const filters: Record<string, string> = {};
		if (query) filters.q = query;
		if (shop !== 'all') filters.shop = shop;
		if (group !== 'all') filters.group = group;
		if (brand !== 'all') filters.brand = brand;
		if (minPct) filters.min = String(minPct);
		if (priceMax !== 'all') filters.pmax = priceMax;
		if (inStockOnly) filters.stock = '1';
		if (favOnly) filters.fav = '1';
		if (verdictFilter !== 'all') filters.v = verdictFilter;
		if (sort !== 'real') filters.sort = sort;
		return untrack(() => {
			const url = new URL(page.url.href);
			for (const k of [...url.searchParams.keys()]) url.searchParams.delete(k);
			for (const [k, v] of Object.entries(filters)) url.searchParams.set(k, v);
			return url.pathname + url.search;
		});
	});
	let filtersInitialized = false;
	$effect(() => {
		const url = returnTo;
		if (!filtersInitialized) { filtersInitialized = true; return; }
		// Новый набор фильтров — снова первая «страница».
		untrack(() => { limit = PAGE; replaceState(url, page.state); });
	});

	let shops = $derived(['all', ...new Set(dashboard.deals.map((d) => d.product.shop))]);
	let groups = $derived(['all', ...new Set(dashboard.deals.map((d) => d.product.group ?? 'other'))]);
	let brands = $derived(brandOptions(dashboard.deals));
	const priceBuckets = [
		{ value: 'all', key: 'deals_any' as const },
		{ value: '50000', key: 'deals_price_50' as const },
		{ value: '100000', key: 'deals_price_100' as const },
		{ value: '200000', key: 'deals_price_200' as const },
		{ value: '500000', key: 'deals_price_500' as const }
	];
	let filterLabels = $derived({
		all: locale.t('deals_all'),
		real: locale.t('deals_real'),
		honest: verdictLabel('honest', locale.current),
		inflated: verdictLabel('inflated', locale.current),
		pumped: verdictLabel('pumped', locale.current),
		painted: verdictLabel('painted', locale.current),
		unknown: verdictLabel('unknown', locale.current)
	});

	function matchesVerdict(kind: VerdictKind, filter: VerdictFilter): boolean {
		if (filter === 'all') return true;
		if (filter === 'real') return isReal(kind);
		return kind === filter;
	}

	/** Все фильтры, кроме вердикта: от них считаются счётчики на чипах вердикта. */
	let base = $derived.by(() => {
		const needle = query.trim().toLowerCase();
		const max = priceMax === 'all' ? Infinity : Number(priceMax);
		return dashboard.deals.filter((d) => {
			if (shop !== 'all' && d.product.shop !== shop) return false;
			if (group !== 'all' && (d.product.group ?? 'other') !== group) return false;
			if (brand !== 'all' && brandKey(d.product.brand) !== brand) return false;
			const v = verdictOf(d);
			if ((v.real || v.claimed || 0) < minPct) return false;
			if (d.product.price > max) return false;
			if (inStockOnly && !d.product.in_stock) return false;
			if (favOnly && !favorites.has(favId(d.product.shop, d.product.sku))) return false;
			if (needle) {
				const hay = `${d.product.title} ${d.product.brand ?? ''} ${d.product.category ?? ''}`.toLowerCase();
				if (!hay.includes(needle)) return false;
			}
			return true;
		});
	});
	let counts = $derived.by(() => {
		const out = Object.fromEntries(VERDICT_FILTERS.map((f) => [f, 0])) as Record<VerdictFilter, number>;
		for (const d of base) {
			const kind = verdictOf(d).kind;
			for (const f of VERDICT_FILTERS) if (matchesVerdict(kind, f)) out[f] += 1;
		}
		return out;
	});
	let filtered = $derived.by(() => {
		const rows = base.filter((d) => matchesVerdict(verdictOf(d).kind, verdictFilter));
		return rows.sort(bySortKey(sort));
	});
	let visible = $derived(filtered.slice(0, limit));

	function reset() {
		query = ''; shop = 'all'; group = 'all'; brand = 'all'; minPct = 0; priceMax = 'all';
		inStockOnly = false; favOnly = false; verdictFilter = 'all'; sort = 'real';
	}
	let hasFilters = $derived(
		query !== '' || shop !== 'all' || group !== 'all' || brand !== 'all' || minPct > 0 || priceMax !== 'all' ||
			inStockOnly || favOnly || verdictFilter !== 'all' || sort !== 'real'
	);
</script>

<svelte:head><title>{locale.t('deals_title')}</title></svelte:head>

<div class="flex flex-wrap items-end justify-between gap-4 mb-6">
	<div>
		<p class="page-eyebrow">{locale.t('deals_eyebrow')}</p>
		<h1 class="page-heading">{locale.t('deals_heading_before')}<em>{locale.t('deals_heading_accent')}</em></h1>
		<p class="page-description">
			{locale.t('deals_description')}
		</p>
	</div>
	<div class="found-pill" aria-live="polite">
		<span>{locale.t('deals_found')}</span><strong>{filtered.length}</strong><span>{locale.t('deals_of', { count: dashboard.deals.length })}</span>
	</div>
</div>

<div class="filters">
	<div class="filters-row">
		<label class="search-wrap">
			<Search size={16} />
			<input type="search" aria-label={locale.t('deals_search_aria')} bind:value={query} placeholder={locale.t('deals_search_placeholder')} />
		</label>
		<label class="select-wrap">
			<ArrowUpDown size={14} />
			<select aria-label={locale.t('deals_sort_aria')} bind:value={sort}>
				{#each SORTS as key (key)}<option value={key}>{sortLabel(key, locale.current)}</option>{/each}
			</select>
			<ChevronDown size={14} />
		</label>
		{#if hasFilters}
			<button onclick={reset} class="reset-btn"><X size={14} /> {locale.t('deals_reset')}</button>
		{/if}
		<button class="more-btn" onclick={() => (moreOpen = !moreOpen)} aria-expanded={moreOpen} aria-controls="more-filters">
			<SlidersHorizontal size={14} /> {locale.t('deals_filters')}{#if extraCount}<span class="more-count">{extraCount}</span>{/if}
		</button>
	</div>

	<div class="chip-row scroll-row" role="group" aria-label={locale.t('deals_verdict')}>
		<span class="chip-label">{locale.t('deals_verdict')}</span>
		{#each VERDICT_FILTERS as key (key)}
			<button onclick={() => (verdictFilter = key)} aria-pressed={verdictFilter === key} class="chip verdict-filter {key}" disabled={key !== 'all' && counts[key] === 0 && verdictFilter !== key}>
				{filterLabels[key]}<span class="chip-count">{counts[key]}</span>
			</button>
		{/each}
	</div>

	{#if moreOpen}
	<div class="filters-more" id="more-filters">
	<div class="chip-row" role="group" aria-label={locale.t('deals_shop')}>
		<span class="chip-label">{locale.t('deals_shop')}</span>
		{#each shops as name (name)}
			<button onclick={() => (shop = name)} aria-pressed={shop === name} class="chip">{name === 'all' ? locale.t('deals_all') : shopLabel(name)}</button>
		{/each}
	</div>
	<div class="chip-row" role="group" aria-label={locale.t('deals_group')}>
		<span class="chip-label">{locale.t('deals_group')}</span>
		{#each groups as key (key)}
			<button onclick={() => (group = key)} aria-pressed={group === key} class="chip">{key === 'all' ? locale.t('deals_all') : groupLabel(key, locale.current)}</button>
		{/each}
	</div>
	<div class="filters-foot">
		<label class="select-wrap compact">
			<span class="chip-label">{locale.t('deals_brand')}</span>
			<select aria-label={locale.t('deals_brand')} bind:value={brand}>
				<option value="all">{locale.t('deals_all_brands')}</option>
				{#each brands as b (b.key)}<option value={b.key}>{b.label} · {b.count}</option>{/each}
			</select>
			<ChevronDown size={14} />
		</label>
		<div class="range-wrap">
			<span class="chip-label">{locale.t('deals_discount_from')}</span>
			<input type="range" aria-label={locale.t('deals_min_discount')} min="0" max="80" step="5" bind:value={minPct} />
			<span class="range-val">{minPct ? `-${minPct}%` : locale.t('deals_any')}</span>
		</div>
		<div class="chip-row" role="group" aria-label={locale.t('deals_price')}>
			<span class="chip-label">{locale.t('deals_price')}</span>
			{#each priceBuckets as b (b.value)}
				<button onclick={() => (priceMax = b.value)} aria-pressed={priceMax === b.value} class="chip">{locale.t(b.key)}</button>
			{/each}
		</div>
		<button onclick={() => (inStockOnly = !inStockOnly)} aria-pressed={inStockOnly} class="chip">{locale.t('deals_in_stock')}</button>
		<button onclick={() => (favOnly = !favOnly)} aria-pressed={favOnly} class="chip"><Heart size={12} class="inline mr-1" />{locale.t('deals_favorites')}{favorites.count ? ` · ${favorites.count}` : ''}</button>
	</div>
	</div>
	{/if}
</div>

{#if dashboard.loading && !dashboard.data}
	<div class="product-grid">
		{#each Array(8) as _, i (i)}<SkeletonCard />{/each}
	</div>
{:else if filtered.length}
	<div class="product-grid">
		{#each visible as deal (deal.product.shop + deal.product.sku)}
			<DealCard {deal} {returnTo} />
		{/each}
	</div>
	{#if filtered.length > limit}
		<div class="more-row">
			<button class="section-link" onclick={() => (limit += PAGE)}>
				{locale.t('deals_show_more', { count: Math.min(PAGE, filtered.length - limit) })} <span style="color:var(--ink-4)">· {locale.t('deals_remaining', { count: filtered.length - limit })}</span>
			</button>
		</div>
	{/if}
{:else}
	<div class="empty-state">
		<p class="font-medium" style="color:var(--ink-2)">{locale.t('deals_empty')}</p>
		<p class="text-sm mt-1" style="color:var(--ink-4)">{locale.t('deals_empty_hint')}</p>
		{#if hasFilters}<button onclick={reset} class="section-link mt-4">{locale.t('deals_reset_filters')}</button>{/if}
	</div>
{/if}
