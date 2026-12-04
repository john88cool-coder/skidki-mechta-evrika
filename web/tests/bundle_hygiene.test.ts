import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

test('package.json does not carry unused icon/UI/adapter packages', () => {
	const pkg = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'));
	const allDeps = { ...(pkg.dependencies ?? {}), ...(pkg.devDependencies ?? {}) };
	assert.equal('lucide-svelte' in allDeps, false, 'use @lucide/svelte only');
	assert.equal('daisyui' in allDeps, false, 'daisyui is unused');
	assert.equal('@sveltejs/adapter-auto' in allDeps, false, 'adapter-static is used');
	assert.equal('@lucide/svelte' in allDeps, true);
	assert.equal('@sveltejs/adapter-static' in allDeps, true);
});

test('PriceChart lazily loads the modular echarts runtime instead of the monolithic barrel', () => {
	const src = fs.readFileSync(path.join(root, 'src/lib/components/PriceChart.svelte'), 'utf8');
	assert.equal(/import\s+\*\s+as\s+echarts\s+from\s+['"]echarts['"]/.test(src), false);
	// Ленивость: единственный вход в ECharts — динамический импорт рантайма.
	assert.equal(src.includes("import('#lib/utils/echarts-runtime.js')"), true, 'нет ленивого импорта рантайма');
	assert.equal(src.includes('ResizeObserver'), true);
});

test('echarts runtime uses static named imports (tree-shaking) and nothing else', () => {
	const runtimePath = path.join(root, 'src/lib/utils/echarts-runtime.ts');
	assert.ok(fs.existsSync(runtimePath), 'нет src/lib/utils/echarts-runtime.ts');
	const runtime = fs.readFileSync(runtimePath, 'utf8');

	// Namespace-импорт ('echarts/charts' и т.п.) отключает tree-shaking:
	// в бандл попадали candlestick, sankey, treemap, funnel, pictorialBar.
	for (const mod of ['echarts', 'echarts/core', 'echarts/charts', 'echarts/components', 'echarts/renderers']) {
		const ns = new RegExp(`import\\s+\\*\\s+as\\s+\\w+\\s+from\\s+['"]${mod}['"]`);
		assert.equal(ns.test(runtime), false, `namespace-импорт из ${mod}`);
	}
	// Только line-рантайм: ровно те модули, что рисует цена.
	for (const used of [
		"import { init, use, graphic, type EChartsType } from 'echarts/core'",
		"import { LineChart } from 'echarts/charts'",
		"import { CanvasRenderer } from 'echarts/renderers'"
	]) {
		assert.equal(runtime.includes(used), true, `нет статического импорта: ${used}`);
	}
	for (const component of ['GridComponent', 'TooltipComponent', 'LegendComponent', 'MarkLineComponent']) {
		assert.equal(runtime.includes(component), true, `нет компонента ${component}`);
	}
	assert.equal(runtime.includes('use(['), true, 'модули не зарегистрированы через use()');
});

test('PriceChart no longer imports echarts namespace chunks dynamically', () => {
	const src = fs.readFileSync(path.join(root, 'src/lib/components/PriceChart.svelte'), 'utf8');
	// `typeof import('echarts/core')` в аннотациях типов и упоминания в
	// комментариях в бандл не попадают — проверяем только код.
	const code = src
		.split('\n')
		.filter((line) => {
			const t = line.trim();
			return !t.startsWith('//') && !t.startsWith('*') && !t.startsWith('/*') && !line.includes('typeof import(');
		})
		.join('\n');
	for (const mod of ['echarts/core', 'echarts/charts', 'echarts/components', 'echarts/renderers']) {
		assert.equal(code.includes(`import('${mod}')`), false, `динамический namespace-импорт ${mod} в PriceChart`);
	}
});
