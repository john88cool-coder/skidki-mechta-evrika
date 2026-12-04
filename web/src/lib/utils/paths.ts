import { resolve } from '$app/paths';

/**
 * База приложения без хвостового слэша: '' локально или '/skidki-…' на Pages.
 *
 * SvelteKit 3 убрал `base` из публичного `$app/paths`; `resolve('/')` даёт
 * ровно `base + '/'`, поэтому старые шаблоны `{base}/deals` остаются валидными.
 */
export const base = resolve('/').replace(/\/$/, '');
