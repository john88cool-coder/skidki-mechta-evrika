<script lang="ts">
	import { base } from '#lib/utils/paths.js';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { untrack } from 'svelte';
	import { catalog } from '#lib/stores/catalog.svelte.js';
	import { searchCatalog, gatherRows, type GatherResult } from '#lib/utils/catalog-search.js';
	import { shopLabel, formatPrice } from '#lib/utils/format.js';
	import { locale } from '#lib/stores/locale.svelte.js';
	import { Search, SearchX, ArrowRight, RefreshCw } from '@lucide/svelte';
	import type { CatalogRow } from '#lib/types.js';

	const PAGE = 24;
	const CATALOG_SOURCES = '__catalog__';

	let q = $state(untrack(() => page.url.searchParams.get('q') ?? ''));
	let shown = $state(PAGE);
	// Генерация запроса: запоздавший результат предыдущего не замещает новый.
	let gen = $state(0);
	let loading = $state(false);
	let started = $state(false);
	let rows = $state<CatalogRow[]>([]);
	let failed = $state<string[]>([]);
	let showcaseOnly = $state<string[]>([]);

	async function runSearch() {
		const g = ++gen;
		loading = true;
		started = true;
		shown = PAGE;
		rows = [];
		failed = [];
		showcaseOnly = [];
		try {
			const apply = (res: GatherResult) => {
				if (g !== gen) return; // начат новый запрос — частичный результат устарел
				rows = res.rows;
				failed = res.failed;
				showcaseOnly = res.showcaseOnly;
			};
			const res = await gatherRows(catalog, { concurrency: 3, onPartial: apply });
			apply(res);
		} catch (e) {
			if (g !== gen) return;
			failed = [...failed, CATALOG_SOURCES];
		} finally {
			if (g === gen) loading = false;
		}
	}

	function submit(e: SubmitEvent) {
		e.preventDefault();
		// Enter — явное намерение: не ждём дебаунс, применяем сразу.
		applyNow();
		const trimmed = q.trim();
		const target = `${base}/search${trimmed ? `?${new URLSearchParams({ q: trimmed })}` : ''}`;
		if (target === page.url.pathname + page.url.search) void runSearch();
		else void goto(target);
	}

	// Поиск начинается с действия пользователя: переход на /search?q=… или отправка формы.
	let lastUrlQ = untrack(() => page.url.searchParams.get('q') ?? '');
	$effect(() => {
		const urlQ = page.url.searchParams.get('q') ?? '';
		if (urlQ === lastUrlQ) return;
		lastUrlQ = urlQ;
		q = urlQ;
		// Переход по ссылке меняет q — применять дебаунс незачем, это уже итог.
		applyNow();
		if (urlQ) void runSearch();
	});
	if (untrack(() => lastUrlQ)) void runSearch();

	/**
	 * Запрос, по которому реально ищем. С debounce: каждый keystroke иначе
	 * пересобирал нормализованный каталог (~40 тыс. строк) по два раза —
	 * отдельно для витрины и отдельно для счётчика (QW-14).
	 */
	let debouncedQ = $state(untrack(() => q));
	let debounceTimer: ReturnType<typeof setTimeout> | undefined;

	function applyNow() {
		if (debounceTimer !== undefined) {
			clearTimeout(debounceTimer);
			debounceTimer = undefined;
		}
		debouncedQ = q;
	}

	$effect(() => {
		const typed = q;
		// Уже задебаунсено (переход по URL или Enter) — второй таймер не нужен.
		if (typed === debouncedQ) return;
		debounceTimer = setTimeout(() => {
			debounceTimer = undefined;
			debouncedQ = typed;
		}, 150);
		return () => {
			if (debounceTimer !== undefined) {
				clearTimeout(debounceTimer);
				debounceTimer = undefined;
			}
		};
	});

	/** Все совпадения считаются один раз; срез для показа — из него же. */
	let allMatches = $derived.by(() => {
		const needle = debouncedQ.trim();
		if (!needle) return [];
		return searchCatalog(rows, needle, Infinity);
	});
	let total = $derived(allMatches.length);
	let results = $derived(allMatches.slice(0, shown));
	let canMore = $derived(results.length < total);
	let finished = $derived(started && !loading);
	let sourceName = (name: string) =>
		name === CATALOG_SOURCES ? locale.t('search_catalog_sources') : shopLabel(name);
</script>

<svelte:head><title>{locale.t('search_title')}</title></svelte:head>

<div class="mx-auto max-w-[880px] px-4 py-8">
	<p class="page-eyebrow">{locale.t('search_eyebrow')}</p>
	<h1 class="page-heading">{locale.t('search_heading_before')}<em>{locale.t('search_heading_accent')}</em></h1>
	<p class="page-description">
		{locale.t('search_description')}
	</p>

	<form class="search-form mt-6" onsubmit={submit}>
		<label class="search-wrap">
			<Search size={16} />
			<input
				type="search"
				bind:value={q}
				name="q"
				aria-label={locale.t('search_aria')}
				placeholder={locale.t('search_placeholder')}
			/>
		</label>
		<button class="search-btn" type="submit">{locale.t('search_button')}</button>
	</form>

	{#if loading}
		<p class="search-status" role="status">{locale.t('search_loading')}</p>
	{/if}

	{#if showcaseOnly.length && (started || results.length)}
		<p class="search-note" role="note">
			{locale.t('search_showcase_only', { shops: showcaseOnly.map(shopLabel).join(', ') })}
		</p>
	{/if}

	{#if failed.length}
		<p class="search-note warn" role="alert">
			{locale.t('search_failed', { shops: failed.map(sourceName).join(', ') })}<br />
			<button class="retry-btn" type="button" onclick={runSearch}><RefreshCw size={13} /> {locale.t('action_retry')}</button>
		</p>
	{/if}

	{#if results.length}
		<p class="found-pill mt-6"><span>{locale.t('search_found')}</span><strong>{total}</strong></p>
		<ul class="search-results">
			{#each results as r (r.product.shop + r.product.sku)}
				<li>
					<a
						class="search-row"
						href="{base}/item?shop={encodeURIComponent(r.product.shop)}&sku={encodeURIComponent(r.product.sku)}"
					>
						<span class="shrink-0 text-[11px] font-bold tracking-widest uppercase px-1.5 py-0.5 rounded" style="background:var(--paper-2); color:var(--ink-3)">{shopLabel(r.product.shop)}</span>
						<span class="truncate flex-1 font-medium">{r.product.title}</span>
						{#if !r.product.in_stock}<span class="text-[11px]" style="color:var(--ink-4)">{locale.t('search_out_of_stock')}</span>{/if}
						<span class="font-mono font-bold shrink-0" style="color:var(--accent)">{formatPrice(r.product.price)}</span>
						<ArrowRight size={14} class="shrink-0" style="color:var(--ink-4)" />
					</a>
				</li>
			{/each}
		</ul>
		{#if canMore}
			<button class="more-btn mt-4" type="button" onclick={() => (shown += PAGE)}>
				{locale.t('search_show_more', { count: total - results.length })}
			</button>
		{/if}
{:else if finished && debouncedQ.trim() && !failed.length}
	<div class="empty-state mt-8">
		<SearchX size={28} style="color:var(--ink-4)" />
		<p style="color:var(--ink-3)">{locale.t('search_empty')}</p>
	</div>
{:else if finished && debouncedQ.trim() && failed.length && !rows.length}
		<div class="empty-state mt-8">
			<p style="color:var(--ink-3)">{locale.t('search_unavailable')}</p>
		</div>
	{/if}
</div>

<style>
	.search-form {
		display: flex;
		gap: 0.5rem;
		align-items: stretch;
	}
	.search-form .search-wrap {
		flex: 1;
	}
	.search-btn {
		border-radius: 12px;
		padding: 0 1.25rem;
		font-weight: 600;
		background: var(--ink);
		color: var(--on-ink);
	}
	.search-status {
		margin-top: 1rem;
		font-size: 0.85rem;
		color: var(--ink-4);
	}
	.search-note {
		margin-top: 1rem;
		font-size: 0.85rem;
		color: var(--ink-3);
	}
	.search-note.warn {
		color: var(--accent-ink);
	}
	.retry-btn {
		display: inline-flex;
		align-items: center;
		gap: 0.35rem;
		margin-top: 0.35rem;
		font-size: 0.8rem;
		font-weight: 600;
		padding: 0.2rem 0.7rem;
		border-radius: 999px;
		border: 1px solid var(--line);
		color: var(--ink-2);
	}
	.search-results {
		margin-top: 0.75rem;
		display: flex;
		flex-direction: column;
		gap: 0.25rem;
	}
	.search-row {
		display: flex;
		align-items: center;
		gap: 0.75rem;
		padding: 0.65rem 0.75rem;
		border-radius: 12px;
		border: 1px solid var(--line);
		font-size: 0.9rem;
		color: var(--ink-2);
	}
	.search-row:hover {
		background: var(--paper-2);
	}
</style>
