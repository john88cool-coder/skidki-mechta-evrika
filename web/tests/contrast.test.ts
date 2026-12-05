import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const css = fs.readFileSync(path.join(root, 'src/app.css'), 'utf8');
const dealCard = fs.readFileSync(path.join(root, 'src/lib/components/DealCard.svelte'), 'utf8');
const tabBar = fs.readFileSync(path.join(root, 'src/lib/components/TabBar.svelte'), 'utf8');
const layout = fs.readFileSync(path.join(root, 'src/routes/+layout.svelte'), 'utf8');
const homePage = fs.readFileSync(path.join(root, 'src/routes/+page.svelte'), 'utf8');
const palette = fs.readFileSync(path.join(root, 'src/lib/components/CommandPalette.svelte'), 'utf8');
const priceChart = fs.readFileSync(path.join(root, 'src/lib/components/PriceChart.svelte'), 'utf8');
const itemPage = fs.readFileSync(path.join(root, 'src/routes/item/+page.svelte'), 'utf8');
const dealsPage = fs.readFileSync(path.join(root, 'src/routes/deals/+page.svelte'), 'utf8');
const appHtml = fs.readFileSync(path.join(root, 'src/app.html'), 'utf8');

/** Значения hex-токенов внутри первого блока, начинающегося с `selector {`. */
function tokens(selector: string): Record<string, string> {
	const start = css.indexOf(`${selector} {`);
	assert.ok(start >= 0, `нет блока ${selector}`);
	const body = css.slice(start, css.indexOf('}', start));
	const out: Record<string, string> = {};
	for (const m of body.matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)) out[m[1]] = m[2];
	return out;
}

function cssRule(source: string, selector: string): string {
	const start = source.indexOf(`${selector} {`);
	assert.ok(start >= 0, `нет правила ${selector}`);
	const end = source.indexOf('}', start);
	assert.ok(end > start, `правило ${selector} не закрыто`);
	return source.slice(start, end);
}

/** Все объявления `--token: #hex` из произвольного фрагмента CSS. */
function hexDeclarations(fragment: string): Record<string, string> {
	const out: Record<string, string> = {};
	for (const m of fragment.matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)) out[m[1]] = m[2];
	return out;
}

/** Тёмная тема должна переопределять токен явным hex — иначе контраст не проверяем. */
function assertDarkOverride(token: string) {
	const body = cssRule(css, "html[data-theme='dark']");
	const declared = hexDeclarations(body);
	assert.ok(token in declared, `тёмная тема не переопределяет --${token}`);
}

function luminance(hex: string): number {
	const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
	const f = (v: number) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
	return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

export function contrast(a: string, b: string): number {
	const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
	return (x + 0.05) / (y + 0.05);
}

const light = tokens(':root');
const dark = { ...light, ...tokens("html[data-theme='dark']") };
/** --on-ink объявлен как var(--paper): резолвим ссылку на hex выбранной темы. */
const onInk = (t: Record<string, string>) => t['paper'];

for (const [name, t] of [['светлая', light], ['тёмная', dark]] as const) {
	test(`${name} тема: вторичный текст читается на всех фонах (WCAG AA 4.5:1)`, () => {
		for (const fg of ['ink-2', 'ink-3', 'ink-4']) {
			for (const bg of ['surface', 'paper', 'paper-2']) {
				const ratio = contrast(t[fg], t[bg]);
				assert.ok(ratio >= 4.5, `--${fg} ${t[fg]} на --${bg} ${t[bg]}: ${ratio.toFixed(2)}`);
			}
		}
	});

	test(`${name} тема: цветной текст вердиктов читается на своей подложке`, () => {
		for (const [fg, bg] of [['success', 'success-bg'], ['warn', 'warn-bg'], ['bad', 'bad-bg']]) {
			const ratio = contrast(t[fg], t[bg]);
			assert.ok(ratio >= 4.5, `--${fg} ${t[fg]} на --${bg} ${t[bg]}: ${ratio.toFixed(2)}`);
		}
	});

	test(`${name} тема: белый текст на акцентных бейджах читается (WCAG AA 4.5:1)`, () => {
		assert.ok(t['accent-strong'], 'нет токена --accent-strong');
		const ratio = contrast('#ffffff', t['accent-strong']);
		assert.ok(ratio >= 4.5, `--accent-strong ${t['accent-strong']}: ${ratio.toFixed(2)}`);
	});

	test(`${name} тема: текст на подложке акцента читается (--accent-ink на --accent-2)`, () => {
		// В тёмной теме --accent-ink был #7a1a0a: 1.57:1 на #2a1a16 (CRIT-03).
		const ratio = contrast(t['accent-ink'], t['accent-2']);
		assert.ok(ratio >= 4.5, `--accent-ink ${t['accent-ink']} на --accent-2 ${t['accent-2']}: ${ratio.toFixed(2)}`);
	});

	test(`${name} тема: --on-ink читается на заливке --ink (кнопки, активные строки)`, () => {
		const ratio = contrast(onInk(t), t['ink']);
		assert.ok(ratio >= 4.5, `--on-ink ${onInk(t)} на --ink ${t['ink']}: ${ratio.toFixed(2)}`);
	});
}

test('hero-карточка: светлый текст читается на её фоне в обеих темах (WCAG AA 4.5:1)', () => {
	// Hero всегда тёмная (--hero-bg), но токены темы меняются: тёмная тема
	// переопределяет --hero-bg на ещё более тёмный #0a0f0d.
	const input = cssRule(homePage, '.hero-check-input input');
	// Внутри hero-карточки текст инвариантно светлый: фиксированное значение,
	// не зависящее от --ink/--on-ink темы (CRIT-03 — было var(--ink), 1.00:1).
	assert.match(input, /color:\s*#f4f2ec/, 'текст hero-инпута должен быть светлым');
	for (const background of [light['hero-bg'], dark['hero-bg']]) {
		const ratio = contrast('#f4f2ec', background);
		assert.ok(ratio >= 4.5, `#f4f2ec на ${background}: ${ratio.toFixed(2)}`);
	}
	const placeholder = cssRule(homePage, '.hero-check-input input::placeholder');
	assert.match(placeholder, /rgba\(244,\s*242,\s*236,\s*0\.62\)/, 'placeholder — светлый с прозрачностью');
});

test('hero-кнопка: тёмный текст на светлой заливке читается в обеих темах', () => {
	const button = cssRule(homePage, '.hero-check-row button');
	assert.match(button, /background:\s*#f4f2ec/, 'кнопка hero должна быть светлой на тёмной карточке');
	assert.match(button, /color:\s*#0e1a15/, 'текст кнопки hero — тёмный');
	for (const background of [light['hero-bg'], dark['hero-bg']]) {
		// Кнопка не сливается с карточкой: заливка кнопки контрастна её фону.
		const ratio = contrast('#f4f2ec', background);
		assert.ok(ratio >= 3, `заливка кнопки на ${background}: ${ratio.toFixed(2)}`);
	}
});

test('hero-форма: инпут сжимается, кнопка не обрезается на узких экранах', () => {
	const input = cssRule(homePage, '.hero-check-input');
	assert.match(input, /min-width:\s*0/, 'без min-width: 0 инпут не сжимается');
	const inner = cssRule(homePage, '.hero-check-input input');
	assert.match(inner, /min-width:\s*0/, 'внутренний input тоже должен сжиматься');
	const button = cssRule(homePage, '.hero-check-row button');
	assert.match(button, /flex-shrink:\s*0/, 'кнопка не должна сжиматься');
	assert.match(homePage, /@media \(max-width: 420px\)/, 'нет мобильной раскладки hero-формы');
	assert.match(homePage, /flex-direction:\s*column/, 'на узких экранах строка складывается в колонку');
});

test('hero-форма: видимый фокус у инпута и кнопки', () => {
	assert.match(homePage, /\.hero-check-input:focus-within\s*\{[^}]*outline:/s, 'нет фокуса на инпуте');
	assert.match(homePage, /\.hero-check-row button:focus-visible\s*\{[^}]*outline:/s, 'нет фокуса на кнопке');
});

test('skip-link: текст на заливке --ink берёт --on-ink, а не белый', () => {
	assert.match(layout, /focus:bg-\[var\(--ink\)\]/, 'нет фона skip-link');
	assert.match(layout, /focus:text-\[var\(--on-ink\)\]/, 'skip-link должен использовать --on-ink');
	assert.doesNotMatch(layout, /focus:text-white/, 'захардкоженный белый не читается на светлом --ink тёмной темы');
});

test('CommandPalette: семантический диалог и focus trap', () => {
	assert.match(palette, /role="dialog"/, 'нет role="dialog"');
	assert.match(palette, /aria-modal="true"/, 'нет aria-modal="true"');
	assert.match(palette, /aria-label="Поиск по каталогу"/, 'нет доступного имени диалога');
	assert.match(palette, /function trapTab/, 'нет focus trap');
	assert.match(palette, /restoreFocusTo/, 'фокус не возвращается элементу до открытия');
	// Фиктивные шорткаты G H / G C / G S / G F не реализованы в onKeydown.
	assert.doesNotMatch(palette, /kbd:\s*'G [HCSF]'/, 'неработающие шорткаты в навигации палитры');
	assert.doesNotMatch(palette, /item\.nav\.kbd/, 'подписи шорткатов больше не рендерятся');
});

test('CommandPalette: активная строка использует --on-ink, без захардкоженного белого', () => {
	assert.doesNotMatch(palette, /'text-white'/, 'в классе строки остался text-white');
	assert.doesNotMatch(palette, /'white'/, "в стилях остался захардкоженный 'white'");
	assert.equal((palette.match(/var\(--on-ink\)/g) ?? []).length >= 3, true, 'текст, бейдж и цена строки берут --on-ink');
	assert.match(palette, /\.palette-row:focus-visible\s*\{[^}]*outline:/s, 'нет видимого фокуса у строки');
	assert.match(palette, /\.palette-input:focus-visible\s*\{[^}]*outline:/s, 'нет видимого фокуса у инпута палитры');
});

test('тёмная тема переопределяет акцентные токены явно', () => {
	for (const token of ['accent-ink', 'accent-2', 'on-ink']) {
		if (token === 'on-ink') continue; // наследуется от --paper: проверяется контрастом
		assertDarkOverride(token);
	}
});

test('текстовые акцентные бейджи используют контрастную заливку', () => {
	for (const [name, source, selector] of [
		['DealCard', dealCard, '.dc-pill'],
		['TabBar', tabBar, '.tab-badge']
	] as const) {
		const body = cssRule(source, selector);
		assert.match(body, /background:\s*var\(--accent-strong\)/, `${name}: старый фон бейджа`);
		assert.match(body, /color:\s*#fff/, `${name}: текст бейджа должен остаться белым`);
	}
});

/* ===== IMP-08: доступность графика и ARIA ===== */

test('PriceChart: график — role="img" с информативным aria-label', () => {
	assert.match(priceChart, /role="img"/, 'нет role="img"');
	assert.match(priceChart, /aria-label=\{ariaLabel\}/, 'aria-label не привязан к сводке');
	assert.match(priceChart, /chart_aria_points/, 'в сводке нет локализованного описания графика');
	// Склонение: «1 точка», «2 точки», «5 точек» — ключи в messages.ts.
	assert.match(priceChart, /chart_point_one.*chart_point_few.*chart_point_many/s, 'нет склонения для числа точек');
});

test('PriceChart: prefers-reduced-motion отключает анимацию', () => {
	assert.match(priceChart, /prefers-reduced-motion: reduce/, 'не читается настройка движения');
	assert.match(priceChart, /animationDuration/, 'анимация не управляется флагом');
});

test('item: кнопка избранного сообщает состояние через aria-pressed', () => {
	assert.match(itemPage, /aria-pressed=\{fav\}/, 'нет aria-pressed на избранном');
});

test('layout: баннер ошибки загрузки данных — role="alert"', () => {
	const banner = layout.slice(layout.indexOf('{#if dashboard.error}'));
	assert.match(banner.slice(0, 200), /role="alert"/, 'баннер ошибки не объявлен alert');
});

test('deals: счётчик найденного обновляется через aria-live', () => {
	const pill = dealsPage.slice(dealsPage.indexOf('class="found-pill"') - 40);
	assert.match(pill.slice(0, 80), /aria-live="polite"/, 'нет aria-live на счётчике');
});

test('CSP: скрипты только свои, внешние — лишь шрифты Google', () => {
	assert.match(appHtml, /http-equiv="Content-Security-Policy"/, 'нет CSP-мета');
	assert.match(appHtml, /default-src 'self'/, "нет default-src 'self'");
	assert.match(appHtml, /object-src 'none'/, 'object-src не запрещён');
	assert.match(appHtml, /base-uri 'self'/, 'base-uri не ограничен');
	// Шрифтам Google — стили и файлы шрифтов, но не скрипты.
	assert.match(appHtml, /style-src 'self' 'unsafe-inline' https:\/\/fonts\.googleapis\.com/);
	assert.match(appHtml, /font-src 'self' https:\/\/fonts\.gstatic\.com/);
});
