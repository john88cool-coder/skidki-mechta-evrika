<script lang="ts">
	import { base } from '#lib/utils/paths.js';
	import { dashboard, fetchHistory } from '#lib/stores/data.svelte.js';
	import DealCard from '#lib/components/DealCard.svelte';
	import PriceChart from '#lib/components/PriceChart.svelte';
	import SkeletonCard from '#lib/components/SkeletonCard.svelte';
	import TruthMeter from '#lib/components/TruthMeter.svelte';
	import { formatPrice, shopLabel, groupLabel, timeAgo } from '#lib/utils/format.js';
	import { verdictOf, realRank, countVerdicts, isReal } from '#lib/utils/verdict.js';
	import type { ProductHistory } from '#lib/types.js';
	import { ArrowRight, Ban, TrendingDown, Search } from '@lucide/svelte';
	import { favorites } from '#lib/stores/favorites.svelte.js';
	import { locale } from '#lib/stores/locale.svelte.js';
	import { goto } from '$app/navigation';

	let checkQuery = $state('');

	/** Подписанная форма «Проверить товар или ссылку» → /search?q=… через URLSearchParams. */
	function submitCheck(e: SubmitEvent) {
		e.preventDefault();
		const value = checkQuery.trim();
		if (!value) return;
		goto(`${base}/search?${new URLSearchParams({ q: value })}`);
	}

	let featured = $state<ProductHistory | null>(null);

	/** Реальные снижения — главное, ради чего существует ИС. */
	let realDeals = $derived(
		dashboard.deals
			.filter((d) => isReal(verdictOf(d).kind))
			.sort((a, b) => realRank(b) - realRank(a))
	);
	/** Скидки на ценнике, которые история не подтверждает, — от самых «громких». */
	let painted = $derived(
		dashboard.deals.filter((d) => verdictOf(d).kind === 'painted').sort((a, b) => (b.drop_pct ?? 0) - (a.drop_pct ?? 0))
	);
	/** Витрина «по ценнику»: только позиции с зачёркнутой ценой — их и проверяем. */
	let claimedDeals = $derived(dashboard.deals.filter((d) => d.drop_pct));
	let counts = $derived(countVerdicts(claimedDeals));
	let best = $derived(realDeals[0] ?? null);

	$effect(() => {
		const target = best;
		if (!target) { featured = null; return; }
		void dashboard.data?.updated_at;
		let cancelled = false;
		fetchHistory(target.product.shop, target.product.sku).then((data) => { if (!cancelled) featured = data; });
		return () => { cancelled = true; };
	});

	/** Честность магазина: доля нарисованных среди его скидок на ценнике (с историей). */
	let honesty = $derived.by(() => {
		const rows = new Map<string, { checked: number; painted: number; real: number }>();
		for (const d of dashboard.deals) {
			const k = verdictOf(d).kind;
			const row = rows.get(d.product.shop) ?? { checked: 0, painted: 0, real: 0 };
			if (d.drop_pct && k !== 'unknown') { row.checked += 1; if (k === 'painted') row.painted += 1; }
			if (isReal(k)) row.real += 1;
			rows.set(d.product.shop, row);
		}
		return [...rows.entries()]
			.map(([shop, r]) => ({ shop, ...r, share: r.checked ? r.painted / r.checked : null }))
			.sort((a, b) => (a.share ?? 2) - (b.share ?? 2));
	});
	let byGroup = $derived.by(() => {
		const acc = new Map<string, number>();
		for (const d of realDeals) acc.set(d.product.group ?? 'other', (acc.get(d.product.group ?? 'other') ?? 0) + 1);
		return [...acc.entries()].sort((a, b) => b[1] - a[1]);
	});
	let maxGroup = $derived(Math.max(1, ...byGroup.map(([, n]) => n)));

	let updatedAt = $derived(dashboard.freshness.oldest);
	let stale = $derived(dashboard.freshness.stale);
</script>

<svelte:head>
	<title>{locale.t('home_title')}</title>
	<meta name="description" content={locale.t('home_description')} />
</svelte:head>

<section class="hero">
	<div class="hero-copy">
		<p class="hero-kicker">{locale.t('home_kicker', { shops: dashboard.shops.length || 6 })}</p>
		<h1 class="hero-title">{locale.t('home_hero_before')}<i>{locale.t('home_hero_accent')}</i>{locale.t('home_hero_after')}</h1>
		<p class="hero-text">
			{locale.t('home_hero_text')}
		</p>
		{#if claimedDeals.length}
			<TruthMeter {counts} total={claimedDeals.length} />
		{/if}
		<form class="hero-check" onsubmit={submitCheck}>
			<label class="hero-check-label" for="hero-check-q">{locale.t('home_check_label')}</label>
			<div class="hero-check-row">
				<div class="hero-check-input">
					<Search size={16} />
					<input
						id="hero-check-q"
						type="search"
						bind:value={checkQuery}
						placeholder={locale.t('home_check_placeholder')}
					/>
				</div>
				<button type="submit">{locale.t('home_check_button')}</button>
			</div>
		</form>
		<div class="hero-stats">
			<div class="hero-stat">
				<strong>{dashboard.stats.total_products ? dashboard.stats.total_products.toLocaleString('ru-RU') : '—'}</strong>
				<span>{locale.t('home_stat_positions')}</span>
			</div>
			<a class="hero-stat link" href="{base}/deals?v=real">
				<strong style="color:var(--hero-good)">{realDeals.length}</strong>
				<span>{locale.t('home_stat_real')}</span>
			</a>
		</div>
	</div>

	<div class="hero-card">
		<div class="hero-card-head">
			<h3>{locale.t('home_best_title')}</h3>
			{#if updatedAt}<span class="live-dot" class:stale title={locale.t('home_stale_title')}>{timeAgo(updatedAt, locale.current)}</span>{/if}
		</div>
		{#if best && featured}
			<a class="featured-title" href="{base}/item?shop={encodeURIComponent(best.product.shop)}&sku={encodeURIComponent(best.product.sku)}">
				{shopLabel(best.product.shop)} · {best.product.title}
			</a>
			<PriceChart data={featured.history} height={170} labelFormatter={(d) => (d.length >= 10 ? d.slice(8, 10) + '.' + d.slice(5, 7) : d)} />
			<div class="featured-stats">
				<div><p>{locale.t('home_chart_usual')}</p><p class="mono">{formatPrice(best.base_price ?? featured.stats.median_30d)}</p></div>
				<div class="now"><p>{locale.t('home_chart_now')}</p><p class="mono">{formatPrice(best.product.price)}</p></div>
				<div class="gain"><p>{locale.t('home_chart_real')}</p><p class="mono">−{Math.round(verdictOf(best).real ?? 0)}%</p></div>
			</div>
		{:else if dashboard.loading}
			<div class="featured-empty">{locale.t('home_loading_history')}</div>
		{:else}
			<div class="featured-empty">{locale.t('home_no_real')}</div>
		{/if}
	</div>
</section>

{#if dashboard.loading && !dashboard.data}
	<div class="product-grid">{#each Array(8) as _, i (i)}<SkeletonCard />{/each}</div>
{:else}
	<section class="block">
		<div class="section-head">
			<h2><TrendingDown size={20} class="inline -mt-1 mr-1" /> {locale.t('home_real_before')}<i>{locale.t('home_real_accent')}</i></h2>
			{#if realDeals.length}
				<a href="{base}/deals?v=real" class="section-link">{locale.t('home_all_count', { count: realDeals.length })} <ArrowRight size={14} /></a>
			{:else}
				<!-- «Все 0 →» — тупик: ведём к тому, что на витрине реально есть. -->
				<a href="{base}/deals" class="section-link">{locale.t('home_view_all')} <ArrowRight size={14} /></a>
			{/if}
		</div>
		{#if realDeals.length}
			<div class="product-grid">
				{#each realDeals.slice(0, 8) as deal (deal.product.shop + deal.product.sku)}<DealCard {deal} />{/each}
			</div>
		{:else}
			<div class="empty-state">
				<p style="color:var(--ink-3)">
					{#if dashboard.deals.length}
						{locale.t('home_empty_confirmed_deals')}
					{:else}
						{locale.t('home_empty_confirmed')}
					{/if}
				</p>
				{#if dashboard.deals.length}
					<a href="{base}/deals" class="empty-cta">{locale.t('home_cta_deals')} <ArrowRight size={14} /></a>
				{/if}
			</div>
		{/if}
	</section>

	{#if painted.length}
		<section class="block">
			<div class="section-head">
				<h2><Ban size={20} class="inline -mt-1 mr-1" /> {locale.t('home_painted_before')}<i>{locale.t('home_painted_accent')}</i></h2>
				<a href="{base}/deals?v=painted" class="section-link">{locale.t('home_all_count', { count: painted.length })} <ArrowRight size={14} /></a>
			</div>
			<p class="block-lead">{locale.t('home_painted_lead')}</p>
			<div class="painted-list">
				{#each painted.slice(0, 6) as d (d.product.shop + d.product.sku)}
					<a class="painted-row" href="{base}/item?shop={encodeURIComponent(d.product.shop)}&sku={encodeURIComponent(d.product.sku)}">
						<span class="painted-thumb">{#if d.product.image}<img src={d.product.image} alt="" loading="lazy" referrerpolicy="no-referrer" />{/if}</span>
						<span class="painted-title"><b>{d.product.title}</b><small>{shopLabel(d.product.shop)} · {locale.t('home_price_holds', { price: formatPrice(d.product.price) })}</small></span>
						<span class="painted-claim"><s>−{Math.round(d.drop_pct ?? 0)}%</s><small>{locale.t('home_on_label')}</small></span>
					</a>
				{/each}
			</div>
		</section>
	{/if}

	<div class="bottom-grid">
		<section class="panel">
			<h3>{locale.t('home_where_cheaper')}</h3>
			<p class="panel-sub">{locale.t('home_where_cheaper_sub')}</p>
			<div class="group-rows">
				{#each byGroup as [key, n] (key)}
					<a class="group-row" href="{base}/deals?v=real&group={key}">
						<span>{groupLabel(key, locale.current)}</span>
						<div class="group-bar"><i style="width:{(n / maxGroup) * 100}%"></i></div>
						<b>{n}</b>
					</a>
				{:else}
					<p class="panel-sub">{locale.t('home_no_data')}</p>
				{/each}
			</div>
		</section>
		<section class="panel">
			<div class="flex items-center justify-between">
				<h3>{locale.t('home_shops_honesty')}</h3>
				<a href="{base}/shops" class="panel-link">{locale.t('home_more')} <ArrowRight size={12} /></a>
			</div>
			<p class="panel-sub">{locale.t('home_honesty_sub')}</p>
			<div class="group-rows">
				{#each honesty as h (h.shop)}
					<div class="group-row static">
						<span>{shopLabel(h.shop)}</span>
						<div class="honesty-bar" title={locale.t('home_painted_ratio', { painted: h.painted, checked: h.checked })}>
							{#if h.share !== null}<i class="bad" style="width:{h.share * 100}%"></i>{/if}
						</div>
						<b>{h.share === null ? '—' : Math.round(h.share * 100) + '%'}</b>
					</div>
				{/each}
			</div>
		</section>
	</div>
{/if}

<style>
	.hero-check {
		margin-top: 20px;
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.hero-check-label {
		font-size: 12px;
		font-weight: 600;
		letter-spacing: 0.06em;
		text-transform: uppercase;
		color: var(--hero-ink-2);
	}
	.hero-check-row {
		display: flex;
		gap: 8px;
		min-width: 0;
	}
	/* Hero-карточка всегда тёмная (--hero-bg), независимо от темы: цвета
	   внутри инвариантно светлые. В светлой теме --ink тёмный, поэтому
	   прежний `color: var(--ink)` давал контраст 1.00:1 (CRIT-03). */
	.hero-check-input {
		flex: 1 1 auto;
		min-width: 0; /* иначе инпут не сжимается и кнопка уезжает за край на 390px */
		display: flex;
		align-items: center;
		gap: 8px;
		padding: 0 12px;
		height: 44px;
		border-radius: 12px;
		border: 1px solid color-mix(in srgb, #f4f2ec 22%, transparent);
		background: color-mix(in srgb, #f4f2ec 8%, transparent);
		color: #f4f2ec;
	}
	.hero-check-input :global(svg) {
		color: rgba(244, 242, 236, 0.95);
		flex-shrink: 0;
	}
	.hero-check-input:focus-within {
		outline: 2px solid var(--hero-ink);
		outline-offset: 2px;
	}
	.hero-check-input input {
		flex: 1 1 auto;
		min-width: 0;
		height: 100%;
		background: transparent;
		border: none;
		outline: none;
		font-size: 14px;
		color: #f4f2ec;
	}
	.hero-check-input input::placeholder {
		/* 0.62 на #0e1a15 — 4.6:1: placeholder остаётся читаемым (WCAG AA). */
		color: rgba(244, 242, 236, 0.62);
	}
	.hero-check-row button {
		height: 44px;
		padding: 0 18px;
		border-radius: 12px;
		font-weight: 600;
		font-size: 14px;
		flex-shrink: 0; /* кнопка не сжимается — сжимается инпут */
		background: #f4f2ec;
		color: #0e1a15;
	}
	.hero-check-row button:focus-visible {
		outline: 2px solid var(--hero-ink);
		outline-offset: 2px;
	}
	/* На узких экранах строка не помещается без обрезки — складываем в колонку. */
	@media (max-width: 420px) {
		.hero-check-row {
			flex-direction: column;
		}
		.hero-check-row button {
			width: 100%;
		}
	}
</style>
