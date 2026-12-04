import type { Deal } from '../types';
import { formatPrice } from './format.ts';
import { t, type Locale, type MessageKey } from '../i18n/messages.ts';

/**
 * Вердикт ИС о скидке — единственный ответ на вопрос «настоящая ли она».
 *
 * Раньше карточка показывала одновременно «Честная скидка», «Подозрительная
 * скидка», «по истории −28%» и «value 66» — противоречиво и без вывода.
 * Теперь из тех же полей экспорта выводится ровно одно из пяти состояний.
 *
 * - honest   — история подтверждает падение, и оно близко к заявленному;
 * - inflated — цена правда упала, но магазин завышает процент;
 * - pumped   — цену подняли перед скидкой; падение считаем от прежней цены;
 * - painted  — по истории цена не двигалась: скидка нарисована от старой цены;
 * - unknown  — истории меньше 3 дней, судить рано.
 */
export type VerdictKind = 'honest' | 'inflated' | 'pumped' | 'painted' | 'unknown';

export interface Verdict {
	kind: VerdictKind;
	/** Короткая подпись для чипа. */
	label: string;
	/** Одно предложение: что это значит для покупателя. */
	hint: string;
	/** Заявленная магазином скидка, %. */
	claimed: number | null;
	/** Подтверждённая историей скидка, % (0 — не двигалась, null — неизвестно). */
	real: number | null;
}

/** Поля среза, из которых выводится вердикт. */
export type VerdictInput = Pick<Deal, 'drop_pct' | 'fair_discount' | 'pump_price'>;

/** Разница, начиная с которой заявленный процент считаем завышенным (п.п.). */
export const INFLATION_GAP = 15;

export const VERDICT_ORDER: VerdictKind[] = ['honest', 'inflated', 'pumped', 'painted', 'unknown'];

export const VERDICT_LABELS: Record<VerdictKind, string> = {
	honest: 'Честная',
	inflated: 'Завышена',
	pumped: 'Накрутка',
	painted: 'Нарисована',
	unknown: 'Без истории'
};

const VERDICT_KEYS: Record<VerdictKind, MessageKey> = {
	honest: 'verdict_honest',
	inflated: 'verdict_inflated',
	pumped: 'verdict_pumped',
	painted: 'verdict_painted',
	unknown: 'verdict_unknown'
};

export function verdictLabel(kind: VerdictKind, lang: Locale = 'ru'): string {
	return t(VERDICT_KEYS[kind], lang);
}

/** Цена действительно ниже прежней: такие позиции попадают в «реально подешевело». */
export function isReal(kind: VerdictKind): boolean {
	return kind === 'honest' || kind === 'inflated' || kind === 'pumped';
}

export function verdictOf(deal: VerdictInput, lang: Locale = 'ru'): Verdict {
	const claimed = deal.drop_pct ?? null;
	const real = deal.fair_discount ?? null;
	if (real === null) {
		return {
			kind: 'unknown', label: verdictLabel('unknown', lang), claimed, real,
			hint: t('verdict_hint_unknown', lang)
		};
	}
	if (real <= 0) {
		return {
			kind: 'painted', label: verdictLabel('painted', lang), claimed, real: 0,
			hint: t('verdict_hint_painted', lang)
		};
	}
	if (deal.pump_price) {
		return {
			kind: 'pumped', label: verdictLabel('pumped', lang), claimed, real,
			hint: t('verdict_hint_pumped', lang, {
				price: formatPrice(deal.pump_price),
				real: Math.round(real)
			})
		};
	}
	if (claimed !== null && claimed - real >= INFLATION_GAP) {
		return {
			kind: 'inflated', label: verdictLabel('inflated', lang), claimed, real,
			hint: t('verdict_hint_inflated', lang, {
				real: Math.round(real),
				claimed: Math.round(claimed)
			})
		};
	}
	return {
		kind: 'honest', label: verdictLabel('honest', lang), claimed, real,
		hint: t('verdict_hint_honest', lang, { real: Math.round(real) })
	};
}

/**
 * Ключ сортировки «по реальной выгоде»: сначала подтверждённое падение,
 * затем то, что проверить нельзя, в конце — нарисованные.
 */
export function realRank(deal: VerdictInput): number {
	const v = verdictOf(deal);
	if (isReal(v.kind)) return 1000 + (v.real ?? 0);
	if (v.kind === 'unknown') return 500 + (v.claimed ?? 0) / 10;
	return v.claimed ? -(100 - v.claimed) : -100;
}

export function countVerdicts(deals: VerdictInput[]): Record<VerdictKind, number> {
	const out: Record<VerdictKind, number> = { honest: 0, inflated: 0, pumped: 0, painted: 0, unknown: 0 };
	for (const d of deals) out[verdictOf(d).kind] += 1;
	return out;
}
