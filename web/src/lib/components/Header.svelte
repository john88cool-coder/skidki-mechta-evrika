<script lang="ts">
	import { base } from '#lib/utils/paths.js';
	import { page } from '$app/state';
	import { dashboard } from '#lib/stores/data.svelte.js';
	import { favorites } from '#lib/stores/favorites.svelte.js';
	import { timeAgo } from '#lib/utils/format.js';
	import { NAV_ITEMS, isActive, navLabel } from '#lib/utils/nav.js';
	import { ArrowDownRight, LayoutGrid, Tag, Activity, Heart, Search, Sun, Moon, RefreshCw } from '@lucide/svelte';
	import { theme } from '#lib/stores/theme.svelte.js';
	import { locale } from '#lib/stores/locale.svelte.js';

	interface Props { onsearch?: () => void }
	let { onsearch }: Props = $props();

	const ICONS = { home: LayoutGrid, deals: Tag, shops: Activity, favorites: Heart };

	let freshTitle = $derived(
		dashboard.freshness.newest
			? locale.t('header_freshness_title', { time: timeAgo(dashboard.freshness.newest, locale.current) })
			: ''
	);
	let nextLocale = $derived(locale.current === 'ru' ? 'kk' : 'ru');
	let langLabel = $derived(
		locale.t(nextLocale === 'kk' ? 'lang_switch_kk' : 'lang_switch_ru')
	);
</script>

<header class="app-header">
	<div class="header-inner">
		<a href="{base}/" class="app-logo" aria-label={locale.t('header_logo_aria')}>
			<span class="logo-mark"><ArrowDownRight size={18} strokeWidth={2.5} /></span>
			<span class="logo-word">skidki</span>
			<span class="logo-sub hidden lg:inline">{locale.t('header_tagline')}</span>
		</a>

		<!-- На телефоне эти же разделы — в нижней панели (TabBar). -->
		<nav class="app-navigation" aria-label={locale.t('nav_main')}>
			{#each NAV_ITEMS as item (item.key)}
				{@const Icon = ICONS[item.key]}
				<a href="{base}{item.path}" aria-current={isActive(page.url.pathname, item.path, base) ? 'page' : undefined}>
					<Icon size={14} />{navLabel(item.key, locale.current)}
					{#if item.key === 'favorites' && favorites.count}<span class="fav-badge">{favorites.count}</span>{/if}
				</a>
			{/each}
		</nav>

		<div class="header-actions">
			<button class="icon-btn" onclick={() => onsearch?.()} aria-label={locale.t('header_search_aria')} title={locale.t('header_search_shortcut')}><Search size={16} /></button>
			<div class="freshness hidden lg:flex" title={freshTitle}>
				<span class="freshness-dot" class:stale={dashboard.freshness.stale} aria-hidden="true"></span>
				{#if dashboard.freshness.oldest}
					<span>{locale.t('header_updated')} <strong>{timeAgo(dashboard.freshness.oldest, locale.current)}</strong></span>
				{:else}
					<span>{dashboard.loading ? locale.t('header_loading') : locale.t('header_no_data')}</span>
				{/if}
			</div>
			<button class="icon-btn refresh-btn" onclick={() => dashboard.refresh()} disabled={dashboard.loading} aria-label={locale.t('header_refresh_data')} title={locale.t('action_refresh')}>
				<RefreshCw size={16} class={dashboard.loading ? 'animate-spin' : ''} />
			</button>
			<button class="lang-btn" onclick={() => locale.toggle()} aria-label={langLabel} title={langLabel}>
				{nextLocale === 'kk' ? 'ҚАЗ' : 'RU'}
			</button>
			<button class="icon-btn" onclick={() => theme.toggle()} aria-label={theme.current === 'dark' ? locale.t('header_theme_light') : locale.t('header_theme_dark')} title={theme.current === 'dark' ? locale.t('header_theme_light') : locale.t('header_theme_dark')}>
				{#if theme.current === 'dark'}<Sun size={16} />{:else}<Moon size={16} />{/if}
			</button>
		</div>
	</div>
</header>

<style>
	.lang-btn {
		height: 34px; min-width: 42px; padding: 0 8px; border-radius: 999px;
		font-family: var(--font-mono); font-size: 11px; font-weight: 700; letter-spacing: 0.04em;
		background: var(--surface); border: 1px solid var(--line); color: var(--ink-2);
	}
	.lang-btn:hover { border-color: var(--ink-3); color: var(--ink); }
	.fav-badge {
		min-width: 18px; height: 18px; padding: 0 5px;
		border-radius: 999px; display: inline-grid; place-items: center;
		font-family: var(--font-mono); font-size: 11px; font-weight: 700;
		background: var(--accent); color: white; line-height: 1;
	}
	.app-navigation a[aria-current='page'] .fav-badge { background: var(--paper); color: var(--ink); }
</style>
