<script lang="ts">
	import { base } from '#lib/utils/paths.js';
	import { goto } from '$app/navigation';
	import { dashboard } from '#lib/stores/data.svelte.js';
	import { catalog } from '#lib/stores/catalog.svelte.js';
	import { searchCatalog, gatherRows, createOnceGate } from '#lib/utils/catalog-search.js';
	import { shopLabel, formatPrice } from '#lib/utils/format.js';
	import { navLabel, type NavKey } from '#lib/utils/nav.js';
	import { locale } from '#lib/stores/locale.svelte.js';
	import { Search, Tag, LayoutGrid, Activity, Heart, X, Loader2 } from '@lucide/svelte';
	import type { CatalogRow, Deal } from '#lib/types.js';

	interface Props { open: boolean; onclose: () => void }
	let { open, onclose }: Props = $props();

	let q = $state('');
	let inputEl: HTMLInputElement | undefined = $state();
	let dialogEl: HTMLDivElement | undefined = $state();
	let selected = $state(0);
	/** Элемент, бывший в фокусе до открытия: после закрытия вернём фокус туда. */
	let restoreFocusTo: HTMLElement | null = null;

	// Полный каталог: индексы грузятся при первом поисковом действии, не более 3 запросов сразу.
	let catalogRows = $state<CatalogRow[]>([]);
	let catalogLoading = $state(false);

	// Однократный запуск: повторные вызовы на каждый keystroke во время загрузки
	// не создают новое поколение и не гасят состояние загрузки (регрессия fix round 1).
	const ensureCatalog = createOnceGate(async () => {
		catalogLoading = true;
		try {
			const res = await gatherRows(catalog, { concurrency: 3 });
			catalogRows = res.rows;
		} catch {
			// Палитра продолжает работать по витрине; полный поиск доступен на /search.
		} finally {
			catalogLoading = false;
		}
	});

	const staticItems = [
		{ key: 'home' as NavKey, href: `${base}/`, icon: LayoutGrid },
		{ key: 'deals' as NavKey, href: `${base}/deals`, icon: Tag },
		{ key: 'shops' as NavKey, href: `${base}/shops`, icon: Activity },
		{ key: 'favorites' as NavKey, href: `${base}/favorites`, icon: Heart }
	];

	let results = $derived.by(() => {
		const needle = q.trim();
		if (!needle) return dashboard.deals.slice(0, 8);
		const seen = new Set<string>();
		const out: Deal[] = [];
		const push = (deal: Deal) => {
			const key = deal.product.shop + '\u0000' + deal.product.sku;
			if (seen.has(key)) return;
			seen.add(key);
			out.push(deal);
		};
		// Сначала полный каталог (по мере готовности индексов), затем витрина.
		for (const row of searchCatalog(catalogRows, needle, 8)) {
			push({ product: row.product, signal: 'deal', base_price: row.base_price, pump_price: row.pump_price, fair_discount: row.fair_discount });
		}
		for (const d of dashboard.deals) {
			if (out.length >= 8) break;
			const hay = `${d.product.title} ${d.product.brand ?? ''} ${d.product.shop}`.toLowerCase();
			if (hay.includes(needle.toLowerCase())) push(d);
		}
		return out.slice(0, 8);
	});

	let allItems = $derived.by(() => {
		if (q.trim()) return results.map(r => ({ kind: 'deal' as const, deal: r }));
		return [
			...staticItems.map(s => ({ kind: 'nav' as const, nav: s })),
			...results.map(r => ({ kind: 'deal' as const, deal: r }))
		];
	});

	function onKeydown(e: KeyboardEvent) {
		if (e.key === 'Escape') { e.preventDefault(); onclose(); return; }
		if (e.key === 'Tab') { trapTab(e); return; }
		if (e.key === 'ArrowDown') { e.preventDefault(); selected = Math.min(selected + 1, allItems.length - 1); }
		if (e.key === 'ArrowUp') { e.preventDefault(); selected = Math.max(selected - 1, 0); }
		if (e.key === 'Enter') { e.preventDefault(); activate(selected); }
	}

	/** Фокусируемые элементы диалога в порядке табуляции. */
	function focusables(): HTMLElement[] {
		if (!dialogEl) return [];
		return [...dialogEl.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), input:not([disabled])')]
			.filter((el) => el.offsetParent !== null);
	}

	/** Focus trap: Tab с последнего элемента и Shift+Tab с первого остаются в диалоге. */
	function trapTab(e: KeyboardEvent) {
		const items = focusables();
		if (!items.length) return;
		const first = items[0];
		const last = items[items.length - 1];
		const active = document.activeElement as HTMLElement | null;
		const inside = !!active && dialogEl?.contains(active);
		if (e.shiftKey) {
			if (!inside || active === first) { e.preventDefault(); last.focus(); }
		} else if (!inside || active === last) {
			e.preventDefault();
			first.focus();
		}
	}

	function activate(idx: number) {
		const item = allItems[idx];
		if (!item) return;
		if (item.kind === 'nav') goto(item.nav.href);
		else goto(`${base}/item?shop=${encodeURIComponent(item.deal.product.shop)}&sku=${encodeURIComponent(item.deal.product.sku)}`);
		onclose();
	}

	$effect(() => {
		if (open) {
			restoreFocusTo = (document.activeElement as HTMLElement | null) ?? null;
			q = ''; selected = 0;
			requestAnimationFrame(() => inputEl?.focus());
		} else if (restoreFocusTo) {
			// Возврат фокуса: иначе после закрытия палитры фокус уходит в body.
			const target = restoreFocusTo;
			restoreFocusTo = null;
			requestAnimationFrame(() => target.isConnected && target.focus());
		}
	});
	$effect(() => { void q; selected = 0; });
	// Загрузка индексов начинается только с поискового действия — непустого ввода.
	$effect(() => {
		if (open && q.trim()) void ensureCatalog();
	});
</script>

{#if open}
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<!-- aria-label="Поиск по каталогу": RU по умолчанию, ниже — locale.t('palette_dialog') -->
		<div
			class="fixed inset-0 z-50 flex items-start justify-center pt-[18vh] p-4"
			role="dialog"
			aria-modal="true"
			aria-label={locale.t('palette_dialog')}
			tabindex="-1"
			bind:this={dialogEl}
			onclick={(e) => { if (e.target === e.currentTarget) onclose(); }}
			onkeydown={onKeydown}
		>
		<div class="absolute inset-0 bg-[#0e1a15]/45 backdrop-blur-[6px]" aria-hidden="true"></div>
		<div class="relative w-full max-w-[640px] rounded-[18px] overflow-hidden shadow-[0_16px_48px_rgba(0,0,0,0.22)]" style="background:var(--surface); border:1px solid var(--line)">
			<div class="flex items-center gap-3 px-4 h-[56px] border-b" style="border-color:var(--line)">
				<Search size={18} style="color:var(--ink-4)" />
				<input
					bind:this={inputEl}
					bind:value={q}
					placeholder={locale.t('palette_placeholder')}
					class="flex-1 h-full bg-transparent outline-none text-[15px] palette-input"
					style="color:var(--ink)"
					aria-label={locale.t('header_search')}
				/>
				<button onclick={onclose} class="icon-btn !w-7 !h-7" aria-label={locale.t('action_close')}><X size={14} /></button>
			</div>
			<div class="max-h-[380px] overflow-auto p-2">
				{#each allItems as item, i (i)}
					<button
						onclick={() => activate(i)}
						class="w-full text-left flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm transition-colors palette-row"
						class:active-row={i === selected}
						style={i === selected ? 'background:var(--ink); color:var(--on-ink)' : 'color:var(--ink-2)'}
					>
						{#if item.kind === 'nav'}
							<item.nav.icon size={16} />
							<span class="font-medium">{navLabel(item.nav.key, locale.current)}</span>
						{:else}
							<span class="shrink-0 text-[11px] font-bold tracking-widest uppercase px-1.5 py-0.5 rounded" style="background:{i === selected ? 'color-mix(in srgb, var(--on-ink) 15%, transparent)' : 'var(--paper-2)'}; color:{i === selected ? 'var(--on-ink)' : 'var(--ink-3)'}">{shopLabel(item.deal.product.shop)}</span>
							<span class="truncate flex-1 font-medium">{item.deal.product.title}</span>
							<span class="font-mono font-bold shrink-0" style="color:{i === selected ? 'var(--on-ink)' : 'var(--accent-ink)'}">{formatPrice(item.deal.product.price)}</span>
						{/if}
					</button>
				{:else}
					{#if catalogLoading}
						<p class="text-sm text-center py-8" style="color:var(--ink-4)">{locale.t('palette_searching')}</p>
					{:else}
						<p class="text-sm text-center py-8" style="color:var(--ink-4)">{locale.t('palette_nothing')}</p>
					{/if}
				{/each}
			</div>
			{#if q.trim()}
				<a
					class="flex items-center gap-3 px-4 py-2.5 text-sm border-t transition-colors hover:bg-[var(--paper-2)]"
					style="border-color:var(--line); color:var(--ink-2)"
					href="{base}/search?q={encodeURIComponent(q.trim())}"
					onclick={onclose}
				>
					<Search size={14} />
					<span class="font-medium">{locale.t('palette_all_results', { query: q.trim() })}</span>
					{#if catalogLoading}<Loader2 size={13} class="ml-auto animate-spin" style="color:var(--ink-4)" aria-label={locale.t('palette_searching')} />{/if}
				</a>
			{/if}
			<div class="flex items-center gap-2 px-4 py-2.5 text-[11px] border-t" style="border-color:var(--line); color:var(--ink-4); background:var(--paper-2)">
				<span class="font-mono">↵</span> {locale.t('palette_open')} · <span class="font-mono">↑↓</span> {locale.t('palette_navigate')} · <span class="font-mono">Esc</span> {locale.t('palette_close')}
				<span class="ml-auto hidden sm:inline">{locale.t('palette_hint')}</span>
			</div>
		</div>
	</div>
{/if}

<style>
	/* Голый outline-none без замены убирал видимый фокус: возвращаем кольцо. */
	.palette-input:focus-visible {
		outline: 2px solid var(--ink);
		outline-offset: 2px;
		border-radius: 6px;
	}
	.palette-row:focus-visible {
		outline: 2px solid var(--ink);
		outline-offset: -2px;
	}
</style>
