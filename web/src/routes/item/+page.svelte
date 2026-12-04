<script lang="ts">
	import { page } from '$app/state';
	import { dashboard, loadCatalogItem } from '#lib/stores/data.svelte.js';
	import { itemBackHref, priceViewOf, baseDelta, recentPrices, formatChange, historyPointsForRange, type ItemCard, type PriceRange } from '#lib/utils/history.js';
	import PriceChart from '#lib/components/PriceChart.svelte';
	import { formatPrice, formatDate, shopLabel, safeExternalUrl, kaspiSearchUrl, effectivePrice, installmentLabel, stockNote } from '#lib/utils/format.js';
	import { verdictOf } from '#lib/utils/verdict.js';
	import { locale } from '#lib/stores/locale.svelte.js';
	import { relatedDeals } from '#lib/utils/related.js';
import { partialOffers, offersVisibleFor, type OffersState } from '#lib/utils/catalog-offers.js';
import {
	encodeWatchPayload,
	loadOwnerSetting,
	ownerWatchReady,
	parseTargetPrice,
	safeStorage,
	saveOwnerSetting,
	validBotUsername,
	watchCopyCommand,
	watchShopAllowed,
	watchStartLink
} from '#lib/utils/watch-link.js';
import VerdictChip from '#lib/components/VerdictChip.svelte';
import { getSnapshot } from '#lib/utils/snapshots.js';
import { ArrowLeft, ExternalLink, ArrowDown, TrendingDown, Heart, Share2, Copy, Check, ArrowRightLeft, BellRing } from '@lucide/svelte';
	import { favorites, favId } from '#lib/stores/favorites.svelte.js';
	import { catalog } from '#lib/stores/catalog.svelte.js';
	import type { CatalogIndex } from '#lib/types.js';
	import { base } from '#lib/utils/paths.js';

	let shop = $derived(page.url.searchParams.get('shop') ?? '');
	let sku = $derived(page.url.searchParams.get('sku') ?? '');
	/** Возврат — только явные пути приложения (/ , /deals, /search под base); внешние ссылки ведут к каталогу. */
	let backHref = $derived(itemBackHref(page.url.searchParams.get('from'), base, page.url.origin));

		/** Карточка товара: catalog-v2, старый срез или снимок избранного. */
	let card = $state<ItemCard | null>(null);
	/** Внешние ссылки — только http(s); javascript:/data: из среза не исполняем. */
	let storeUrl = $derived(safeExternalUrl(card?.product.url));
	let kaspiUrl = $derived(card ? kaspiSearchUrl(card.product.title) : null);

	let failed = $state<{ kind: 'missing' } | { kind: 'unavailable'; reason: string | null } | null>(null);
	let loading = $state(true);
	let retryTick = $state(0);
	/** Диапазон графика: по умолчанию окно 35 дней, «За год» — при long_points. */
	let chartRange = $state<PriceRange>('35d');
	let chartPoints = $derived(card ? historyPointsForRange(card, chartRange) : []);
	/** Кэшбэк/рассрочка — только валидные значения, иначе бейджей нет. */
	let bonusEffective = $derived(card ? effectivePrice(card.product.price, card.product.bonus) : null);
	let installmentText = $derived(card ? installmentLabel(card.product.price, card.product.installment_months, locale.current) : null);

	$effect(() => {
		const tick = retryTick; // повтор по кнопке перезапускает загрузку того же товара
		if (!shop || !sku) { loading = false; card = null; failed = null; return; }
		loading = true;
		// Быстрый переход A → B: старое содержимое убираем сразу, ответ применим
		// только для активной пары (запоздавший ответ получает stale и отбрасывается).
		card = null;
		failed = null;
		chartRange = '35d'; // новый товар открывается в окне 35 дней
		offersState = null; // блок офферов предыдущего товара не показываем
		offersError = null;
		offersForIdentity = null;
		watchPriceRaw = '';
		watchCopied = false;
		watchCopyFallback = false;
		let cancelled = false;
		loadCatalogItem(shop, sku, () => !cancelled).then((res) => {
			if (cancelled || res.status === 'stale') return;
			if (res.status === 'found') {
				card = res.card;
				watchPriceRaw = String(res.card.product.price); // цель по умолчанию — текущая цена
			}
			else if (res.status === 'missing') failed = { kind: 'missing' };
			else failed = { kind: 'unavailable', reason: res.reason };
			loading = false;
		}).catch((e) => {
			if (cancelled) return;
			failed = { kind: 'unavailable', reason: e instanceof Error ? e.message : String(e) };
			loading = false;
		});
		return () => { cancelled = true; };
	});

	let fav = $derived(card ? favorites.has(favId(card.product.shop, card.product.sku)) : false);
	let copiedItem = $state(false);
	let copiedLink = $state(false);
	function toggleFav() { if (!card) return; favorites.toggle(favId(card.product.shop, card.product.sku), card.product); }
	function copyLink() { navigator.clipboard.writeText(location.href).catch(()=>{}); copiedLink=true; setTimeout(()=>copiedLink=false,1400); }
	async function shareItem() {
		if (!card) return;
		const url = location.href;
		try { if (navigator.share) { await navigator.share({ title: card.product.title, url }); return; } } catch {}
		navigator.clipboard.writeText(url).catch(()=>{}); copiedItem=true; setTimeout(()=>copiedItem=false,1400);
	}
	let dealForItem = $derived(dashboard.deals.find(d => d.product.shop === (card?.product.shop ?? shop) && d.product.sku === (card?.product.sku ?? sku)) ?? null);
	/** Общий view model цены: одна база и один вывод для витрины и карточки каталога. */
	let view = $derived.by(() => {
		if (!card) return null;
		return priceViewOf({
			price: card.product.price,
			basePrice: card.basePrice,
			coverageDays: card.coverageDays,
			firstSeen: card.firstStocked ?? card.points[0]?.date ?? null,
			lastSeen: card.lastSeen,
			available: card.product.in_stock !== false,
			deal: dealForItem
		}, locale.current);
	});
	let verdict = $derived(view?.verdict ?? null);
	/** Совет покупателю — вывод из вердикта, а не ещё одна цифра. */
	let advice = $derived.by(() => {
		if (!verdict) return null;
		if (verdict.kind === 'honest') return { tone: 'good', title: locale.t('item_advice_honest'), text: verdict.hint };
		if (verdict.kind === 'inflated') return { tone: 'warn', title: locale.t('item_advice_inflated'), text: verdict.hint };
		if (verdict.kind === 'pumped') return { tone: 'warn', title: locale.t('item_advice_pumped'), text: verdict.hint };
		if (verdict.kind === 'painted') return { tone: 'bad', title: locale.t('item_advice_painted'), text: verdict.hint + locale.t('item_advice_painted_note') };
		return { tone: 'muted', title: locale.t('item_advice_unknown'), text: verdict.hint };
	});
	/** Выгода считается от той же «обычной цены», что и вердикт: одна база на всю страницу. */
	let saving = $derived.by(() => {
		if (!card) return null;
		if (verdict?.real) return baseDelta(card.product.price, dealForItem?.base_price);
		// Позиция без акции, но дешевле своей обычной цены — отклонение в тенге.
		if (view?.kind === 'below' && view.deviation != null && view.percent != null) {
			return { delta: view.deviation, pct: view.percent };
		}
		return null;
	});
	/** «обычно X» — база выше текущей цены; база позиции со скидкой приоритетна. */
	let baseLine = $derived.by(() => {
		if (!card) return null;
		const price = card.product.price;
		if (dealForItem?.base_price && dealForItem.base_price > price * 1.01) return dealForItem.base_price;
		if (dealForItem) return null;
		if (view && view.kind !== 'delisted' && view.basePrice != null && view.basePrice > price * 1.01) return view.basePrice;
		return null;
	});

	/* ===== Предложения той же комплектации в других магазинах (задача 6) ===== */

	type OffersResult =
		| { kind: 'hidden' } // без подтверждённого артикула блок скрыт
		| { kind: 'ready'; state: OffersState }
		| { kind: 'empty'; partial: boolean }; // совпадений нет
	let offersState = $state<OffersResult | null>(null); // null — блок ещё не запрашивали
	let offersLoading = $state(false);
	/** Сбой загрузки офферов: виден сам по себе, даже если состояние ещё не установлено. */
	let offersError = $state<string | null>(null);
	/** Товар, для которого собраны офферы: ответ запоздавшего запроса не применяется. */
	let offersForIdentity = $state<string | null>(null);

	async function comparePrices() {
		if (!card || card.source !== 'catalog-v2' || offersLoading) return;
		const requested = `${card.product.shop}:${card.product.sku}`;
		offersLoading = true;
		offersError = null;
		try {
			const ownShop = card.product.shop;
			// Свой индекс уже в кэше поиска (карточка грузилась через loadIndex):
			// строка цели даёт exact_model, не делая нового запроса.
			const own = await catalog.loadIndex(ownShop);
			if (`${card.product.shop}:${card.product.sku}` !== requested) return; // A → B
			const target = own?.rows.find((r) => r.product.sku === card!.product.sku) ?? null;
			if (!target) {
				offersState = { kind: 'hidden' };
				offersForIdentity = requested;
				return;
			}
			// К сравнению годятся магазины с catalog-v2 (запись в манифесте);
			// их индексы грузятся по запросу и остаются в общем кэше поиска.
			const otherShops = [...new Set(dashboard.shops.map((s) => s.name))].filter((name) => name !== ownShop);
			const comparable: string[] = [];
			for (const name of otherShops) {
				const binding = await catalog.getSource(name);
				if (binding?.entry) comparable.push(name);
			}
			const indexes = new Map<string, CatalogIndex>();
			for (const name of [ownShop, ...comparable]) {
				const index = await catalog.loadIndex(name).catch(() => null);
				if (`${card.product.shop}:${card.product.sku}` !== requested) return; // A → B
				if (index) indexes.set(name, index);
			}
			const state = partialOffers(target, indexes, [ownShop, ...comparable]);
			offersForIdentity = requested;
			if (!state) offersState = { kind: 'hidden' };
			else if (state.offers.length) offersState = { kind: 'ready', state };
			else offersState = { kind: 'empty', partial: state.partial };
		} catch (e) {
			offersError = e instanceof Error ? e.message : String(e);
			offersForIdentity = requested; // ошибка относится к этому товару — блок видим
		} finally {
			offersLoading = false;
		}
	}
	/** Блок офферов показывается только для товара, чей запрос его собрал;
	 * сбой загрузки виден и без собранного состояния (с «Повторить»). */
	let offersVisible = $derived(
		offersVisibleFor(
			card ? `${card.product.shop}:${card.product.sku}` : null,
			{ ownerIdentity: offersForIdentity, state: offersState, error: offersError }
		)
	);

	/* ===== Точная ценовая цель владельцу бота (задача 8) ===== */

	/** Сохранённая настройка владельца в этом браузере: по умолчанию выключена. */
	const initialOwner = loadOwnerSetting(safeStorage());
	let owner = $state(initialOwner);
	/**
	 * Черновик формы отделён от `owner`: связанные напрямую `bind:value` /
	 * `bind:checked` включали CTA ещё до нажатия «Сохранить» — форма
	 * размонтировалась, и настройка не попадала в localStorage (CRIT-04).
	 */
	let draftUsername = $state(initialOwner.username);
	let draftEnabled = $state(initialOwner.enabled);
	let watchSetupOpen = $state(false);
	let watchPriceRaw = $state('');
	let watchCopied = $state(false);
	let watchCopyFallback = $state(false);

	/** Владелец уже настроен (из localStorage) — секция и CTA показываются. */
	let ownerConfigured = $derived(ownerWatchReady(owner));
	/** Режим владельца открыт явно: `?owner=1` или кнопка «Настроить» на странице. */
	let ownerMode = $state(page.url.searchParams.get('owner') === '1');
	/**
	 * Публичный посетитель на GitHub Pages не должен видеть приглашение
	 * настраивать личного бота: `bot.py` отвечает только владельцу
	 * (TELEGRAM_CHAT_ID). Секция видна настроенному владельцу и тому, кто
	 * открыл режим владельца явно.
	 */
	let watchSectionVisible = $derived(watchShopAllowed(card?.product.shop ?? '') && (ownerConfigured || ownerMode));

	function openWatchSetup() {
		draftUsername = owner.username;
		draftEnabled = owner.enabled;
		watchSetupOpen = true;
	}

	function saveWatchSettings() {
		// Запись только по клику: до него CTA-состояние не меняется.
		owner = { username: draftUsername.trim(), enabled: draftEnabled };
		saveOwnerSetting(safeStorage(), owner);
		watchSetupOpen = false;
	}

	/** Цель вводится целым числом ₸ 1..999999999. */
	let watchPrice = $derived(parseTargetPrice(watchPriceRaw));
	/** Payload только из публичных данных: магазин, точный SKU, целевая цена. */
	let watchPayload = $derived.by(() => {
		if (!card || !ownerWatchReady(owner) || watchPrice == null) return null;
		return encodeWatchPayload(card.product.shop, card.product.sku, watchPrice);
	});
	let watchLink = $derived(watchPayload ? watchStartLink(owner.username, watchPayload) : null);
	let watchEncodeFailed = $derived(
		card != null && ownerWatchReady(owner) && watchPrice != null && watchPayload === null
	);

	async function copyWatchCommand() {
		if (!watchPayload) return;
		try {
			if (navigator.clipboard?.writeText) {
				// «Скопировано» подтверждаем только после разрешения Clipboard API
				await navigator.clipboard.writeText(watchCopyCommand(watchPayload));
				watchCopied = true;
				setTimeout(() => (watchCopied = false), 1500);
				return;
			}
		} catch {
			// доступ запрещён — покажем выделяемый текст
		}
		watchCopyFallback = true;
	}
</script>

<svelte:head><title>{card?.product.title ?? locale.t('item_chart_history')} — skidki</title></svelte:head>

<a href={backHref} class="inline-flex items-center gap-1.5 text-sm font-medium mb-5" style="color:var(--ink-3)">
	<ArrowLeft size={14} /> {locale.t('item_back')}
</a>

{#if loading}
	<div class="flex h-64 items-center justify-center"><span class="h-8 w-8 animate-spin rounded-full border-[3px] border-[var(--line)] border-t-[var(--accent)]"></span></div>
{:else if failed?.kind === 'missing'}
	<div class="rounded-2xl p-12 text-center" style="background:var(--surface); border:1px solid var(--line); color:var(--ink-3)">
		<h1 class="text-lg font-bold mb-1" style="color:var(--ink)">{locale.t('item_not_found')}</h1>
		<p>{locale.t('item_not_found_hint')}</p>
	</div>
{:else if failed?.kind === 'unavailable'}
	<div class="rounded-2xl p-12 text-center" style="background:var(--surface); border:1px solid var(--line); color:var(--ink-3)">
		<h1 class="text-lg font-bold mb-1" style="color:var(--ink)">{locale.t('item_load_failed')}</h1>
		<p>{locale.t('item_load_failed_hint', { reason: failed.reason ? ` — ${failed.reason}` : '' })}</p>
		<button class="item-btn" style="margin-top:14px" onclick={() => (retryTick += 1)}>{locale.t('action_retry')}</button>
	</div>
{:else if card}
	<div class="item-head flex gap-4 mb-6">
		{#if card.product.image}
			<img src={card.product.image} alt={card.product.title} loading="lazy" referrerpolicy="no-referrer" class="h-28 w-28 shrink-0 rounded-2xl object-contain p-3" style="background:var(--surface); border:1px solid var(--line)" />
		{/if}
		<div class="min-w-0 flex-1">
			<div class="flex flex-wrap items-center gap-2">
				<span class="meta-pill">{shopLabel(card.product.shop)}</span>
				{#if card.product.brand}<span class="text-xs" style="color:var(--ink-4)">{card.product.brand}</span>{/if}
				{#if card.product.category}<span class="text-xs" style="color:var(--ink-4)">· {card.product.category}</span>{/if}
				{#if card.product.rating && card.product.rating > 0}
					<span class="text-xs font-mono" style="color:var(--ink-3)">★ {card.product.rating.toFixed(1)}{card.product.reviews_count ? ` (${card.product.reviews_count})` : ''}</span>
				{/if}
				{#if card.product.in_stock && card.product.stock_note}
					<!-- Уточнение наличия от магазина: «на витрине», «осталось мало». -->
					<span class="stock-note">{stockNote(card.product.stock_note, locale.current)}</span>
				{/if}
			</div>
			<h1 class="mt-2 text-xl font-bold tracking-tight leading-tight" style="color:var(--ink)">{card.product.title}</h1>
			{#if view}
				<div style="margin-top:10px">
					{#if view.kind === 'deal' && verdict}
						<VerdictChip {verdict} size="md" />
					{:else}
						<span class="state-pill" data-kind={view.kind}>{view.label}{#if view.kind === 'thin-history' && view.firstSeen} · {locale.t('item_observed_since', { date: formatDate(view.firstSeen) })}{/if}</span>
					{/if}
				</div>
			{/if}
			<div class="mt-3 flex flex-wrap items-baseline gap-3">
				<span class="font-mono text-3xl font-black tracking-tight" style="color:var(--ink)">{formatPrice(card.product.price)}</span>
				{#if view?.kind === 'delisted' && view.lastSeen}
					<span class="text-sm" style="color:var(--ink-4)">{locale.t('item_price_at', { date: formatDate(view.lastSeen) })}</span>
				{/if}
				{#if saving}
					<span class="inline-flex items-center gap-1 text-sm font-semibold px-2.5 py-1 rounded-full" style="background:var(--success-bg); color:var(--success)">
						<ArrowDown size={14} />
						{formatPrice(saving.delta)} (−{Math.round(saving.pct)}%)
					</span>
				{/if}
				{#if baseLine}
					<span class="font-mono text-sm" style="color:var(--ink-4)">{locale.t('item_usual', { price: formatPrice(baseLine) })}</span>
				{:else if card.product.old_price && card.product.old_price > card.product.price}
					<del class="font-mono text-sm" style="color:var(--ink-4)" title={locale.t('item_strikethrough')}>{formatPrice(card.product.old_price)}</del>
				{/if}
			</div>
			<div class="perk-row">
				{#if bonusEffective != null && card.product.bonus != null}
					<span class="perk-badge">{locale.t('item_bonus_badge', { bonus: formatPrice(card.product.bonus), effective: formatPrice(bonusEffective) })}</span>
				{/if}
				{#if installmentText}
					<span class="perk-badge">{installmentText}</span>
				{/if}
				<span class="city-note">{locale.t('region_note')}</span>
			</div>
			<div class="item-actions mt-4 flex flex-wrap gap-2">
				{#if view?.kind !== 'delisted' && storeUrl}
					<a href={storeUrl} target="_blank" rel="noopener noreferrer" class="item-btn primary"><ExternalLink size={14} /> {locale.t('action_go_shop')}</a>
				{/if}
				{#if kaspiUrl}
					<a href={kaspiUrl} target="_blank" rel="noopener noreferrer" class="item-btn">{locale.t('action_kaspi')}</a>
				{/if}
				{#if card.source === 'catalog-v2'}
					<button onclick={comparePrices} class="item-btn" disabled={offersLoading}>
						<ArrowRightLeft size={14} /> {offersLoading ? locale.t('action_loading') : locale.t('action_compare_prices')}
					</button>
				{/if}
				<button onclick={toggleFav} class="item-btn" class:on={fav} aria-pressed={fav}><Heart size={14} fill={fav ? 'currentColor' : 'none'} /> {fav ? locale.t('action_favorite_added') : locale.t('action_favorite_add')}</button>
				<button onclick={shareItem} class="item-btn">{#if copiedItem}<Check size={14} /> {locale.t('action_copied')}{:else}<Share2 size={14} /> {locale.t('action_share')}{/if}</button>
				<button onclick={copyLink} class="item-btn">{#if copiedLink}<Check size={14} />{:else}<Copy size={14} />{/if} {locale.t('action_link')}</button>
			</div>
		</div>
	</div>

	{#if advice}
		<section class="advice {advice.tone}">
			<p class="advice-title">{advice.title}</p>
			<p class="advice-text">{advice.text}</p>
			<a href="{base}/methodology" class="advice-link">{locale.t('item_advice_link')}</a>
		</section>
	{/if}

	{#if card && watchSectionVisible}
		<section class="rounded-2xl p-5 mb-5" style="background:var(--surface); border:1px solid var(--line)">
			<h2 class="font-bold tracking-tight flex items-center gap-2" style="color:var(--ink)"><BellRing size={14} /> {locale.t('item_watch_title')}</h2>
			<p class="text-xs mt-1" style="color:var(--ink-4)">{locale.t('item_watch_hint')}</p>
			{#if !ownerConfigured}
				<button class="item-btn" style="margin-top:12px" onclick={openWatchSetup}>{locale.t('item_watch_setup')}</button>
				{#if watchSetupOpen}
					<div class="mt-3 grid gap-2" style="max-width:440px">
						<input class="watch-input" type="text" bind:value={draftUsername} placeholder={locale.t('item_watch_username_placeholder')} autocomplete="off" spellcheck="false" aria-label={locale.t('item_watch_username')} />
						{#if draftUsername && !validBotUsername(draftUsername)}
							<p class="text-xs" style="color:var(--bad)">{locale.t('item_watch_username_error')}</p>
						{/if}
						<label class="flex items-center gap-2 text-sm" style="color:var(--ink-2)">
							<input type="checkbox" bind:checked={draftEnabled} /> {locale.t('item_watch_enable')}
						</label>
						<div><button class="item-btn" onclick={saveWatchSettings}>{locale.t('action_save')}</button></div>
					</div>
				{/if}
			{:else if view?.kind !== 'delisted'}
				<div class="mt-3 flex flex-wrap items-center gap-2">
					<input class="watch-input" style="max-width:220px" inputmode="numeric" bind:value={watchPriceRaw} placeholder={locale.t('item_watch_target')} autocomplete="off" />
					{#if watchLink}
						<a class="item-btn primary" href={watchLink} target="_blank" rel="noopener">{locale.t('item_watch_open_bot')}</a>
					{:else if watchPayload}
						<button class="item-btn primary" onclick={copyWatchCommand}>
							{#if watchCopied}<Check size={14} /> {locale.t('action_copied')}{:else}<Copy size={14} /> {locale.t('item_watch_copy_command')}{/if}
						</button>
					{/if}
				</div>
				{#if watchPriceRaw.length > 0 && watchPrice == null}
					<p class="text-xs mt-2" style="color:var(--bad)">{locale.t('item_watch_target_error')}</p>
				{/if}
				{#if watchEncodeFailed}
					<p class="text-xs mt-2" style="color:var(--bad)">{locale.t('item_watch_sku_too_long')}</p>
				{:else if watchPayload && !watchLink}
					<p class="text-xs mt-2" style="color:var(--ink-4)">{locale.t('item_watch_no_link')}</p>
				{/if}
				{#if watchCopyFallback && watchPayload}
					<p class="text-xs mt-2" style="color:var(--ink-3)">{locale.t('item_watch_fallback')}</p>
					<input class="watch-input" style="width:100%; margin-top:6px" readonly value={watchCopyCommand(watchPayload)} onfocus={(e) => e.currentTarget.select()} />
				{/if}
			{:else}
				<p class="text-xs mt-2" style="color:var(--ink-4)">{locale.t('item_watch_unavailable')}</p>
			{/if}
		</section>
	{/if}

	{#if offersVisible}
		<section class="rounded-2xl p-5 mb-5" style="background:var(--surface); border:1px solid var(--line)">
			<h2 class="font-bold tracking-tight flex items-center gap-2" style="color:var(--ink)"><ArrowRightLeft size={14} /> {locale.t('item_offers_title')}</h2>
			{#if offersError}
				<p class="text-sm mt-2" style="color:var(--bad)">{locale.t('item_offers_failed', { reason: offersError ? ` — ${offersError}` : '' })}</p>
				<button class="item-btn" style="margin-top:10px" onclick={comparePrices}>{locale.t('action_retry')}</button>
			{:else if offersState!.kind === 'empty'}
				<p class="text-sm mt-2" style="color:var(--ink-3)">{locale.t('item_offers_empty', { partial: offersState!.partial ? locale.t('item_offers_partial') : '' })}</p>
			{:else if offersState!.kind === 'ready'}
				{#if offersState!.state.note}
					<p class="text-xs mt-1" style="color:var(--ink-4)">{locale.t('item_offers_note', { note: offersState!.state.note })}</p>
				{/if}
				<div class="grid gap-2 mt-3">
					{#each offersState!.state.offers as o (o.product.shop + ':' + o.product.sku)}
						{@const offerUrl = safeExternalUrl(o.product.url)}
						{#if offerUrl}
						<a href={offerUrl} target="_blank" rel="noopener noreferrer" class="related-row">
							<span class="min-w-0">
								<span class="text-sm font-medium" style="color:var(--ink)">{shopLabel(o.product.shop)}</span>
								{#if o.exact_model}<span class="text-xs ml-2" style="color:var(--ink-4)">· {o.exact_model}</span>{/if}
								{#if o.last_seen}<span class="text-xs ml-2" style="color:var(--ink-4)">· {formatDate(o.last_seen)}</span>{/if}
							</span>
							{#if o.product.price < card!.product.price}
								<span class="text-xs font-semibold px-2 py-0.5 rounded-full" style="background:var(--success-bg); color:var(--success)">−{formatPrice(card!.product.price - o.product.price)}</span>
							{/if}
							<span class="font-mono text-sm font-bold shrink-0" style="color:var(--ink)">{formatPrice(o.product.price)}</span>
						</a>
						{/if}
					{/each}
				</div>
			{/if}
		</section>
	{/if}

	{#if card.stats}
		<section class="stat-grid" style="margin-bottom:20px">
			<div class="stat-card"><p>{locale.t('item_stat_usual')}</p><p style="color:var(--ink)">{view?.basePrice != null ? formatPrice(view.basePrice) : '—'}</p></div>
			<div class="stat-card">
				<p>{locale.t('item_stat_min35')}</p>
				<p style="color:var(--success)">{card.stats.min90d != null ? formatPrice(card.stats.min90d) : '—'}</p>
				{#if card.min365d != null && card.min365d !== card.stats.min90d}
					<p class="stat-note">{locale.t('item_stat_min_year', { price: formatPrice(card.min365d) })}</p>
				{/if}
			</div>
			<div class="stat-card"><p>{locale.t('item_stat_days')}</p><p style="color:var(--ink)">{card.stats.daysAtCurrent ?? '—'}</p></div>
		</section>
	{/if}

	{#if card.points.length}
		<section class="rounded-2xl p-5 mb-5" style="background:var(--surface); border:1px solid var(--line)">
			<div class="chart-head">
				<h2 class="text-sm font-bold tracking-tight flex items-center gap-2" style="color:var(--ink)"><TrendingDown size={14} /> {locale.t('item_chart_history')}</h2>
				{#if card.longPoints.length}
					<div class="range-switch" role="group" aria-label={locale.t('item_chart_range')}>
						<button type="button" class="range-btn" aria-pressed={chartRange === '35d'} onclick={() => (chartRange = '35d')}>{locale.t('item_range_35d')}</button>
						<button type="button" class="range-btn" aria-pressed={chartRange === 'year'} onclick={() => (chartRange = 'year')}>{locale.t('item_range_year')}</button>
					</div>
				{/if}
			</div>
			<div class="mt-4"><PriceChart data={chartPoints} height={260} labelFormatter={(d) => (d.length >= 10 ? formatDate(d) : d)} /></div>
		</section>

		<section class="rounded-2xl p-5 mb-5" style="background:var(--surface); border:1px solid var(--line)">
			<h2 class="font-bold tracking-tight" style="color:var(--ink)">{locale.t('item_recent_title')}</h2>
			<p class="text-xs mt-1" style="color:var(--ink-4)">{locale.t('item_recent_hint')}</p>
			<div class="overflow-x-auto mt-3">
				<table class="w-full text-left text-sm">
					<thead><tr class="text-xs" style="color:var(--ink-4); border-bottom:1px solid var(--line)"><th class="py-2 font-semibold">{locale.t('item_col_date')}</th><th class="font-semibold">{locale.t('item_col_price')}</th><th class="font-semibold">{locale.t('item_col_change')}</th></tr></thead>
					<tbody>
						{#each recentPrices(card.recent.length ? card.recent : card.points).reverse() as point}
							<tr style="border-bottom:1px solid var(--paper-2)"><td class="py-3" style="color:var(--ink-3)"><time datetime={point.date}>{formatDate(point.date)}</time></td><td class="font-mono font-medium" style="color:var(--ink)">{formatPrice(point.price)}</td><td class:price-down={point.change !== null && point.change < 0} class:price-up={point.change !== null && point.change > 0} class="font-mono text-sm">{formatChange(point.change)}</td></tr>
						{/each}
					</tbody>
				</table>
			</div>
		</section>
	{/if}

	{#if dealForItem}
	{@const related = relatedDeals(dealForItem, dashboard.deals)}
	{#if related.length}
	<section class="rounded-2xl p-5 mb-5" style="background:var(--surface); border:1px solid var(--line)">
		<h2 class="font-bold tracking-tight" style="color:var(--ink)">{locale.t('item_related')}</h2>
		<p class="text-xs mt-1" style="color:var(--ink-4)">{locale.t('item_related_hint')}</p>
		<div class="grid gap-2 mt-3">
			{#each related as r (r.product.shop + r.product.sku)}<a href="{base}/item?shop={encodeURIComponent(r.product.shop)}&sku={encodeURIComponent(r.product.sku)}" class="related-row"><span class="text-sm font-medium truncate" style="color:var(--ink)">{r.product.title}</span><VerdictChip verdict={verdictOf(r, locale.current)} /><span class="font-mono text-sm font-bold shrink-0" style="color:var(--ink)">{formatPrice(r.product.price)}</span></a>{/each}
		</div>
	</section>
		{/if}
	{/if}
{:else}
	<!-- Ссылка без shop/sku: страница без <h1> ломает структуру документа. -->
	<div class="rounded-2xl p-12 text-center" style="background:var(--surface); border:1px solid var(--line); color:var(--ink-3)">
		<h1 class="text-lg font-bold mb-1" style="color:var(--ink)">{locale.t('item_no_selection')}</h1>
		<p>{locale.t('item_no_selection_hint')}</p>
		<a href="{base}/deals" class="item-btn" style="margin-top:14px">{locale.t('item_to_catalog')}</a>
	</div>
{/if}

<style>
.stock-note {
	font-size: 11px;
	font-weight: 600;
	color: var(--warn);
	background: var(--warn-bg);
	border: 1px solid var(--warn-line);
	padding: 2px 8px;
	border-radius: 999px;
}
@media (max-width: 640px) {
	.item-head { flex-direction: column; }
	.item-head img { width: 100%; height: 180px; }
	.item-head :global(.item-actions) { display: grid !important; grid-template-columns: 1fr 1fr; }
	.item-btn { justify-content: center; }
}
.item-btn {
	display: inline-flex; align-items: center; gap: 6px; height: 38px; padding: 0 16px;
	border-radius: 999px; font-size: 13px; font-weight: 600; text-decoration: none;
	background: var(--surface); border: 1px solid var(--line); color: var(--ink-2);
}
.item-btn:hover { border-color: var(--ink-3); color: var(--ink); }
.item-btn.primary { background: var(--ink); border-color: var(--ink); color: var(--on-ink); }
.item-btn.on { background: var(--accent); border-color: var(--accent); color: #fff; }
.watch-input {
	height: 38px; padding: 0 14px; border-radius: 999px; font-size: 14px;
	background: var(--paper-2); border: 1px solid var(--line); color: var(--ink);
	font-family: inherit;
}
.watch-input:focus { outline: none; border-color: var(--ink-3); }
.chart-head {
	display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
}
.range-switch {
	display: inline-flex; gap: 2px; padding: 2px; border-radius: 999px;
	background: var(--paper-2); border: 1px solid var(--line);
}
.range-btn {
	border: 0; background: transparent; color: var(--ink-3); cursor: pointer;
	font: inherit; font-size: 12px; font-weight: 600; line-height: 1;
	padding: 6px 10px; border-radius: 999px;
}
.range-btn:hover { color: var(--ink); }
.range-btn[aria-pressed='true'] { background: var(--surface); color: var(--ink); box-shadow: 0 1px 2px rgb(0 0 0 / 0.08); }
.range-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.stat-note { font-size: 11px; margin-top: 4px; color: var(--ink-4); }
.perk-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; margin-top: 10px; }
.perk-badge {
	display: inline-flex; align-items: center; gap: 4px;
	padding: 5px 10px; border-radius: 999px;
	font-size: 12px; font-weight: 600; line-height: 1.2;
	background: var(--success-bg); color: var(--success);
	border: 1px solid color-mix(in srgb, var(--success) 22%, transparent);
}
.city-note { font-size: 12px; color: var(--ink-4); }
.state-pill {
	display: inline-flex; align-items: center; gap: 6px;
	font-size: 13px; font-weight: 600; padding: 6px 12px; border-radius: 999px;
	background: var(--paper-2); color: var(--ink-3); border: 1px solid var(--line);
}
.state-pill[data-kind='below'] { background: var(--success-bg); color: var(--success); border-color: color-mix(in srgb, var(--success) 22%, transparent); }
.state-pill[data-kind='above'] { background: var(--warn-bg); color: var(--warn); border-color: var(--warn-line); }
.state-pill[data-kind='delisted'] { background: var(--bad-bg); color: var(--bad); border-color: var(--bad-line); }
.advice { border-radius: var(--radius); padding: 16px 20px; margin-bottom: 20px; border: 1px solid; }
.advice-title { font-weight: 700; font-size: 16px; letter-spacing: -0.01em; }
.advice-text { font-size: 14px; margin-top: 4px; opacity: 0.9; }
.advice.good { background: var(--success-bg); color: var(--success); border-color: color-mix(in srgb, var(--success) 22%, transparent); }
.advice.warn { background: var(--warn-bg); color: var(--warn); border-color: var(--warn-line); }
.advice.bad { background: var(--bad-bg); color: var(--bad); border-color: var(--bad-line); }
.advice.muted { background: var(--paper-2); color: var(--ink-3); border-color: var(--line); }
.advice-link {
	display: inline-block; margin-top: 8px; font-size: 13px; font-weight: 600;
	color: inherit; opacity: 0.85; text-decoration: underline; text-underline-offset: 3px;
}
.advice-link:hover { opacity: 1; }
.related-row {
	display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: center; gap: 12px;
	padding: 12px; border-radius: 12px; border: 1px solid var(--line); text-decoration: none;
}
.related-row:hover { border-color: var(--ink-4); }
</style>
