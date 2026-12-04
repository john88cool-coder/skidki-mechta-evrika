/**
 * ECharts только с нужными модулями — единственное место, где собирается рантайм.
 *
 * Почему отдельным модулем: динамические namespace-импорты
 * (`import('echarts/charts')`) отключают tree-shaking — в клиентскую сборку
 * попадали candlestick, sankey, treemap, funnel и pictorialBar (~1 МБ в пяти
 * чанках), хотя рисуется одна линия. Статические именованные импорты ниже
 * позволяют бандлеру выбросить всё неиспользуемое, а ленивым остаётся сам
 * модуль: PriceChart загружает его через `import('#lib/utils/echarts-runtime.js')`
 * только на /item, где график действительно нужен.
 */
import { init, use, graphic, type EChartsType } from 'echarts/core';
import { LineChart } from 'echarts/charts';
import {
	GridComponent,
	TooltipComponent,
	LegendComponent,
	MarkLineComponent
} from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { EChartsOption } from 'echarts';

use([LineChart, GridComponent, TooltipComponent, LegendComponent, MarkLineComponent, CanvasRenderer]);

export { init, graphic, type EChartsOption, type EChartsType };
