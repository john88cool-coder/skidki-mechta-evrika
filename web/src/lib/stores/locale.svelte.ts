import { t as translate, type Locale, type MessageKey } from '../i18n/messages.ts';

const STORAGE_KEY = 'skidki-lang';

function storedLocale(): Locale {
	if (typeof localStorage === 'undefined') return 'ru';
	try {
		return localStorage.getItem(STORAGE_KEY) === 'kk' ? 'kk' : 'ru';
	} catch {
		return 'ru';
	}
}

/**
 * Язык интерфейса. По умолчанию ru: SSR и все существующие тесты/URL не
 * зависят от localStorage. Выбор хранится в skidki-lang, `<html lang>`
 * обновляется сразу — скринридер и поисковик видят фактический язык.
 */
class LocaleStore {
	current = $state<Locale>('ru');

	init() {
		this.set(storedLocale());
	}

	set(lang: Locale) {
		this.current = lang;
		if (typeof document !== 'undefined') document.documentElement.lang = lang;
		if (typeof localStorage !== 'undefined') {
			try {
				localStorage.setItem(STORAGE_KEY, lang);
			} catch {
				// приватный режим/запрет хранилища: язык работает до перезагрузки
			}
		}
	}

	toggle() {
		this.set(this.current === 'ru' ? 'kk' : 'ru');
	}

	t(key: MessageKey, params?: Record<string, string | number>): string {
		return translate(key, this.current, params);
	}
}

export const locale = new LocaleStore();
