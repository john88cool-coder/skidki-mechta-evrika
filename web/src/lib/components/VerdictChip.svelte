<script lang="ts">
	import type { Verdict } from '#lib/utils/verdict.js';
	import { verdictLabel } from '#lib/utils/verdict.js';
	import { locale } from '#lib/stores/locale.svelte.js';
	import { ShieldCheck, TriangleAlert, TrendingUp, Ban, Hourglass } from '@lucide/svelte';

	interface Props { verdict: Verdict; size?: 'sm' | 'md' }
	let { verdict, size = 'sm' }: Props = $props();
	const ICONS = { honest: ShieldCheck, inflated: TriangleAlert, pumped: TrendingUp, painted: Ban, unknown: Hourglass };
	let Icon = $derived(ICONS[verdict.kind]);
</script>

<span class="verdict-chip {verdict.kind} {size}" title={verdict.hint}>
	<Icon size={size === 'md' ? 14 : 12} aria-hidden="true" />{verdictLabel(verdict.kind, locale.current)}
</span>
