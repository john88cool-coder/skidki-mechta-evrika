import { t, type Locale, type MessageKey } from '../i18n/messages.ts';

export function formatPrice(price: number): string {
	return price.toLocaleString('ru-RU').replace(/,/g, ' ') + ' ₸';
}

/**
 * Цена с учётом бонусов: price − bonus, только если бонус реально уменьшает
 * цену (0 < bonus < price). Иначе null — показывать нечего.
 */
export function effectivePrice(price: number, bonus: number | null | undefined): number | null {
	if (!Number.isFinite(price) || bonus == null || !Number.isFinite(bonus)) return null;
	return bonus > 0 && bonus < price ? price - bonus : null;
}

/**
 * Подпись рассрочки 0-0-N: «0-0-12 · от 37 500 ₸/мес». Срок — целое ≥ 2,
 * платёж округляется вверх до целого тенге.
 */
export function installmentLabel(
	price: number,
	months: number | null | undefined,
	lang: Locale = 'ru'
): string | null {
	if (!Number.isFinite(price) || price <= 0) return null;
	if (months == null || !Number.isInteger(months) || months < 2) return null;
	const perMonth = Math.ceil(price / months);
	return t('perk_installment', lang, { months, payment: formatPrice(perMonth) });
}

export function formatPct(pct: number): string {
	return `−${Math.round(pct)}%`;
}

/** 62.14 → «62,1»: русский десятичный разделитель, как в таблицах истории. */
export function formatPctValue(pct: number, digits = 1): string {
	return pct.toLocaleString('ru-RU', { maximumFractionDigits: digits, minimumFractionDigits: 0 });
}

/**
 * Русское склонение по числу: 1 товар / 2 товара / 5 товаров.
 * Формы — [одна, две, пять]; 11–14 всегда «пять» (11 товаров, не 11 товар).
 */
export function plural(n: number, one: string, few: string, many: string): string {
	const abs = Math.abs(Math.trunc(n));
	const mod100 = abs % 100;
	if (mod100 >= 11 && mod100 <= 14) return many;
	const mod10 = abs % 10;
	if (mod10 === 1) return one;
	if (mod10 >= 2 && mod10 <= 4) return few;
	return many;
}

/** «5 товаров», «1 товар», «22 товара». */
export function pluralize(n: number, one: string, few: string, many: string): string {
	return `${n} ${plural(n, one, few, many)}`;
}

export function formatDate(dateStr: string): string {
	const date = new Date(dateStr);
	return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' });
}

export function formatTime(dateStr: string): string {
	const date = new Date(dateStr);
	return date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
}

export function timeAgo(dateStr: string, lang: Locale = 'ru'): string {
	const date = new Date(dateStr);
	const now = new Date();
	const diff = Math.floor((now.getTime() - date.getTime()) / 1000);

	if (diff < 60) return t('time_just_now', lang);
	if (diff < 3600) return t('time_minutes', lang, { n: Math.floor(diff / 60) });
	if (diff < 86400) return t('time_hours', lang, { n: Math.floor(diff / 3600) });
	return t('time_days', lang, { n: Math.floor(diff / 86400) });
}

const SHOP_LABELS: Record<string, string> = {
	mechta: 'Мечта',
	evrika: 'Эврика',
	shopkz: 'Shop.kz',
	sulpak: 'Сулпак',
	technodom: 'Технодом',
	alser: 'Алсер',
	kaspi: 'Kaspi',
	wb: 'Wildberries',
	ozon: 'Ozon',
	satu: 'Satu.kz',
	dns: 'DNS'
};
export function shopLabel(shop: string): string {
	return SHOP_LABELS[shop] ?? shop;
}

/**
 * Внешняя ссылка только по http(s): `javascript:`, `data:`, `#` и мусор
 * отбрасываются. URL приходит из экспорта магазинов, но экспорт — не повод
 * доверять: подменённый `latest.json` иначе выполнял бы скрипт на странице.
 */
export function safeExternalUrl(url: string | null | undefined): string | null {
	if (!url) return null;
	const trimmed = url.trim();
	if (!trimmed) return null;
	let parsed: URL;
	try {
		parsed = new URL(trimmed);
	} catch {
		return null;
	}
	if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
	return parsed.href;
}

/** Поиск товара на Kaspi.kz: сверка цены «на стороне рынка» без своего парсера. */
export function kaspiSearchUrl(title: string): string {
	return `https://kaspi.kz/shop/search/?text=${encodeURIComponent(title)}`;
}

const GROUP_KEYS: Record<string, MessageKey> = {
	phones: 'group_phones',
	computers: 'group_computers',
	tv: 'group_tv',
	home: 'group_home',
	kitchen: 'group_kitchen',
	beauty: 'group_beauty',
	other: 'group_other'
};

export function groupLabel(group: string, lang: Locale = 'ru'): string {
	const key = GROUP_KEYS[group];
	return key ? t(key, lang) : group;
}

/** Наличие от магазина: известные формулировки переводим, прочие оставляем. */
export function stockNote(note: string | null | undefined, lang: Locale = 'ru'): string | null {
	if (!note) return null;
	const key: Record<string, MessageKey> = {
		'на витрине': 'item_stock_showcase',
		'осталось мало': 'item_stock_low',
		'предзаказ': 'item_stock_preorder'
	};
	return key[note] ? t(key[note], lang) : note;
}

export function badgeLabel(badge: string): string {
	const m: Record<string, string> = {
		'Выбор ИС': 'Лучший выбор',
		'Честная скидка': 'Честная скидка',
		'Топ-Бренд': 'Топ-бренд',
		'Рисованная?': 'Подозрительная скидка'
	};
	return m[badge] ?? badge;
}

export function badgeTone(badge: string): 'pick' | 'fair' | 'brand' | 'warn' {
	if (badge === 'Выбор ИС') return 'pick';
	if (badge === 'Честная скидка') return 'fair';
	if (badge === 'Топ-Бренд') return 'brand';
	return 'warn';
}
