import { test } from 'node:test';
import assert from 'node:assert/strict';
import { KK, RU, t } from '../src/lib/i18n/messages.ts';

const keys = Object.keys(RU) as (keyof typeof RU)[];

function placeholders(text: string): string[] {
	return [...new Set([...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]))].sort();
}

test('RU и KK полностью совпадают по набору ключей', () => {
	assert.deepEqual(Object.keys(KK).sort(), keys.slice().sort());
});

test('все переводы непустые, без пробельных заглушек', () => {
	for (const key of keys) {
		assert.ok(RU[key].trim(), `пустой RU: ${key}`);
		assert.ok(KK[key].trim(), `пустой KK: ${key}`);
	}
});

test('наборы {placeholder} совпадают в RU и KK для каждого ключа', () => {
	for (const key of keys) {
		assert.deepEqual(placeholders(KK[key]), placeholders(RU[key]), `плейсхолдеры: ${key}`);
	}
});

test('t() выбирает язык и подставляет параметры', () => {
	assert.equal(t('nav_home', 'ru'), 'Сегодня');
	assert.equal(t('nav_home', 'kk'), 'Бүгін');
	assert.equal(t('region_note', 'ru'), 'Цены и наличие: Алматы');
	assert.equal(t('region_note', 'kk'), 'Бағалар мен қолжетімділік: Алматы');

	assert.equal(t('home_kicker', 'ru', { shops: 6 }), 'Казахстан · 6 магазинов · история каждой цены');
	assert.equal(t('home_kicker', 'kk', { shops: 6 }), 'Қазақстан · 6 дүкен · әр бағаның тарихы');

	assert.equal(t('deals_show_more', 'ru', { count: 24 }), 'Показать ещё 24');
	assert.equal(t('deals_show_more', 'kk', { count: 24 }), 'Тағы 24 көрсету');

	assert.equal(t('item_stat_min_year', 'ru', { price: '70 000 ₸' }), 'Минимум за год: 70 000 ₸');
	assert.equal(t('item_stat_min_year', 'kk', { price: '70 000 ₸' }), 'Жылдық минимум: 70 000 ₸');
});

test('t() по умолчанию — русский, неизвестный плейсхолдер остаётся', () => {
	assert.equal(t('nav_deals'), 'Каталог');
	assert.equal(t('home_kicker', 'ru', {}), 'Казахстан · {shops} магазинов · история каждой цены');
});

test('ключевые строки переведены, а не скопированы с русского', () => {
	for (const key of ['nav_home', 'verdict_honest', 'item_back', 'search_button', 'favorites_empty'] as const) {
		assert.notEqual(KK[key], RU[key], `KK не переведён: ${key}`);
	}
});
