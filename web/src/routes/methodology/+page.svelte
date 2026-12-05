<script lang="ts">
	import { base } from '#lib/utils/paths.js';
	import { formatPrice } from '#lib/utils/format.js';
	import { INFLATION_GAP, verdictLabel } from '#lib/utils/verdict.js';
	import {
		LOW_WINDOW_DAYS,
		MIN_HISTORY_DAYS,
		PUMP_GAP,
		RETENTION_DAYS,
		TREND_WINDOW_DAYS,
		daysLabel
	} from '#lib/utils/quality.js';
	import { locale } from '#lib/stores/locale.svelte.js';
	import { ArrowLeft } from '@lucide/svelte';

	/**
	 * Пример воспроизводит тест накрутки (tests/test_pump_baseline.py):
	 * 16 дней по 300 000 → 9 дней по 525 000 → 3 дня по 200 000, зачёркнутая
	 * цена 599 990. Проценты считаются здесь же из этих цен — не готовые числа.
	 */
	const example = {
		former: 300_000,
		pumped: 525_000,
		sale: 200_000,
		paintedOld: 599_990,
		daysFormer: 16,
		daysPumped: 9,
		daysSale: 3
	};
	const claimedPct = Math.round((1 - example.sale / example.paintedOld) * 100);
	const realPct = Math.round((1 - example.sale / example.former) * 100);
	const pumpGapPct = Math.round(PUMP_GAP * 100);
</script>

<svelte:head><title>{locale.t('methodology_title')}</title></svelte:head>

<a href="{base}/shops" class="inline-flex items-center gap-1.5 text-sm font-medium mb-5" style="color:var(--ink-3)">
	<ArrowLeft size={14} /> {locale.t('methodology_back')}
</a>

<div class="mb-6">
	<p class="page-eyebrow">{locale.t('methodology_eyebrow')}</p>
	<h1 class="page-heading">{locale.t('methodology_heading_before')}<em>{locale.t('methodology_heading_accent')}</em></h1>
	<p class="page-description">
		{locale.t('methodology_description')}
	</p>
</div>

<div class="grid gap-4">
	<section class="m-card">
		<h2>{locale.t('methodology_median_title', { days: daysLabel(TREND_WINDOW_DAYS, locale.current) })}</h2>
		<p>
			{locale.t('methodology_median_text', {
				days: daysLabel(TREND_WINDOW_DAYS, locale.current),
				gap: INFLATION_GAP,
				inflated: verdictLabel('inflated', locale.current).toLowerCase()
			})}
		</p>
	</section>

	<section class="m-card">
		<h2>{locale.t('methodology_pump_title')}</h2>
		<p>
			{locale.t('methodology_pump_text', {
				days: daysLabel(LOW_WINDOW_DAYS, locale.current),
				gap: pumpGapPct,
				pumped: verdictLabel('pumped', locale.current)
			})}
		</p>
		<div class="m-example">
			<p class="m-example-title">{locale.t('methodology_example_title')}</p>
			<p class="m-line">
				{locale.t('methodology_example_series', {
					days1: daysLabel(example.daysFormer, locale.current),
					price1: formatPrice(example.former),
					days2: daysLabel(example.daysPumped, locale.current),
					price2: formatPrice(example.pumped),
					days3: daysLabel(example.daysSale, locale.current),
					price3: formatPrice(example.sale)
				})}
			</p>
			<p class="m-line">
				{locale.t('methodology_example_painted_before')} <del>{formatPrice(example.paintedOld)}</del>
				<strong>−{claimedPct}%</strong> {locale.t('methodology_example_painted_after')}
			</p>
			<p class="m-line">
				{locale.t('methodology_example_median_pumped', {
					days: daysLabel(TREND_WINDOW_DAYS, locale.current),
					price: formatPrice(example.pumped)
				})}
			</p>
			<p class="m-line">
				{locale.t('methodology_example_median_former', {
					days: daysLabel(LOW_WINDOW_DAYS, locale.current),
					price: formatPrice(example.former)
				})}
			</p>
			<p class="m-line">
				{locale.t('methodology_example_drop_before')} <strong>−{realPct}%</strong> {locale.t('methodology_example_drop_after', { pumped: verdictLabel('pumped', locale.current) })}
			</p>
		</div>
	</section>

	<section class="m-card">
		<h2>{locale.t('methodology_coverage_title')}</h2>
		<p>
			{locale.t('methodology_coverage_text', {
				min_days: daysLabel(MIN_HISTORY_DAYS, locale.current),
				retention_days: daysLabel(RETENTION_DAYS, locale.current)
			})}
		</p>
	</section>

	<section class="m-card">
		<h2>{locale.t('methodology_unknown_title', { unknown: verdictLabel('unknown', locale.current) })}</h2>
		<p>
			{locale.t('methodology_unknown_text', {
				unknown: verdictLabel('unknown', locale.current),
				min_days: daysLabel(MIN_HISTORY_DAYS, locale.current)
			})}
		</p>
	</section>

	<section class="m-card">
		<h2>{locale.t('methodology_matching_title')}</h2>
		<p>
			{locale.t('methodology_matching_text')}
		</p>
	</section>

	<section class="m-card">
		<h2>{locale.t('methodology_verdicts_title')}</h2>
		<ul class="m-verdicts">
			<li><b>{verdictLabel('honest', locale.current)}</b> {locale.t('methodology_verdict_honest')}</li>
			<li><b>{verdictLabel('inflated', locale.current)}</b> {locale.t('methodology_verdict_inflated', { gap: INFLATION_GAP })}</li>
			<li><b>{verdictLabel('pumped', locale.current)}</b> {locale.t('methodology_verdict_pumped')}</li>
			<li><b>{verdictLabel('painted', locale.current)}</b> {locale.t('methodology_verdict_painted')}</li>
			<li><b>{verdictLabel('unknown', locale.current)}</b> {locale.t('methodology_verdict_unknown', { min_days: daysLabel(MIN_HISTORY_DAYS, locale.current) })}</li>
		</ul>
	</section>
</div>

<style>
	.m-card {
		border-radius: var(--radius);
		padding: 18px 20px;
		background: var(--surface);
		border: 1px solid var(--line);
	}
	.m-card h2 {
		font-size: 16px;
		font-weight: 700;
		letter-spacing: -0.01em;
		color: var(--ink);
	}
	.m-card p {
		margin-top: 8px;
		font-size: 14px;
		line-height: 1.55;
		color: var(--ink-2);
	}
	.m-example {
		margin-top: 12px;
		border-radius: 12px;
		padding: 12px 14px;
		background: var(--paper-2);
		border: 1px solid var(--line);
	}
	.m-example-title {
		margin-top: 0 !important;
		font-size: 12px !important;
		font-weight: 700;
		letter-spacing: 0.06em;
		text-transform: uppercase;
		color: var(--ink-4) !important;
	}
	.m-line {
		margin-top: 6px !important;
		font-family: var(--font-mono);
		font-size: 13px !important;
		color: var(--ink) !important;
	}
	.m-line strong {
		color: var(--success);
	}
	.m-verdicts {
		margin-top: 8px;
		display: grid;
		gap: 6px;
		font-size: 14px;
		line-height: 1.5;
		color: var(--ink-2);
		list-style: none;
		padding: 0;
	}
	.m-verdicts b {
		color: var(--ink);
	}
</style>
