<script lang="ts">
	import '../app.css';
	import Header from '#lib/components/Header.svelte';
	import TabBar from '#lib/components/TabBar.svelte';
	import CommandPalette from '#lib/components/CommandPalette.svelte';
	import { onMount } from 'svelte';
	import { base } from '#lib/utils/paths.js';
	import { theme } from '#lib/stores/theme.svelte.js';
	import { favorites } from '#lib/stores/favorites.svelte.js';
	import { locale } from '#lib/stores/locale.svelte.js';
	import { dashboard, startAutoRefresh } from '#lib/stores/data.svelte.js';

	let { children } = $props();
	let paletteOpen = $state(false);

	onMount(() => {
		locale.init();
		theme.init();
		favorites.init();
		dashboard.refresh();
		const onKey = (e: KeyboardEvent) => {
			if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); paletteOpen = !paletteOpen; }
			if (e.key === '/' && !paletteOpen && !(e.target instanceof HTMLInputElement) && !(e.target instanceof HTMLTextAreaElement) && !(e.target instanceof HTMLSelectElement)) {
				// quick focus for search fields that use "/" convention
				e.preventDefault(); paletteOpen = true;
			}
		};
		window.addEventListener('keydown', onKey);
		const stop = startAutoRefresh(300_000);
		return () => { window.removeEventListener('keydown', onKey); stop(); };
	});
</script>

	<a href="#main-content" class="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-full focus:bg-[var(--ink)] focus:text-[var(--on-ink)] focus:px-4 focus:py-2 focus:text-sm">{locale.t('skip_to_content')}</a>
<div class="min-h-screen flex flex-col">
	<Header onsearch={() => (paletteOpen = true)} />
	<main class="app-main flex-1 w-full" id="main-content">
		{#if dashboard.error}
			<div role="alert" class="mb-4 rounded-2xl px-4 py-3 text-sm flex items-center gap-2" style="background:var(--accent-2); border:1px solid color-mix(in srgb, var(--accent) 22%, transparent); color:var(--accent-ink)">
				{locale.t('layout_error', { error: dashboard.error })}
			</div>
		{/if}
		{@render children()}
		<footer class="app-footer">
			<span><strong style="color:var(--ink)">skidki</strong> · {locale.t('footer_about')}</span>
			<span>₸ KZT · {locale.t('region_note')} · {locale.t('footer_check')} · <a href="{base}/methodology" style="color:var(--ink-3)">{locale.t('nav_methodology')}</a> · <a href="{base}/data/deals.xml" rel="external" type="application/rss+xml" style="color:var(--ink-3)">RSS</a></span>
		</footer>
	</main>
</div>

<TabBar />

<CommandPalette open={paletteOpen} onclose={() => (paletteOpen = false)} />
