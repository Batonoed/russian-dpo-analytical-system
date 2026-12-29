// Карта субъектов – вкладка аналитика.
import { ref, computed, watch, onMounted, nextTick } from '/static/vendor/vue.esm-browser.prod.js';
import { api, latest } from '/static/api.js';
import { themeColors, useChart, num, percent, place, formatDate } from '/static/charts.js';
import { Help } from '/static/ui.js';
import { initial, writeRoute } from '/static/route.js';
import { theme, onThemeChange } from '/static/theme.js';

const stored = (key) => { try { return localStorage.getItem(key); } catch { return null; } };
const store = (key, value) => { try { localStorage.setItem(key, value); } catch { /* недоступно */ } };

// Обеспеченность хранится как log2 отношения к типичному субъекту. В пределах ±20 % – «на уровне типичного субъекта»
export const side = (log2) => log2 < Math.log2(0.8) ? -1 : log2 > Math.log2(1.2) ? 1 : 0;
export function coverageText(log2, zero = false) {
  if (zero) return 'обученных по 1-ПК нет';
  if (log2 === null || log2 === undefined) return '–';
  const f = 2 ** log2;
  if (!side(log2)) return 'на уровне типичного субъекта';
  const n = Number((f < 1 ? 1 / f : f).toFixed(1));
  return `в ${num(n, 1)} ${Number.isInteger(n) && n > 4 ? 'раз' : 'раза'} ${f < 1 ? 'меньше' : 'больше'} типичного субъекта`;
}
export const coverageShort = (r) => r.coverage_zero ? '0' : r.coverage_log2 === null || r.coverage_log2 === undefined ? '–' : `×${num(2 ** r.coverage_log2, 2)}`;
// Красный и синий те же, что на карте
export const coverageClass = (v) => v === null || v === undefined ? '' : ['text-danger', '', 'text-more'][side(v) + 1];
export const adjShort = (r) => r.adj_zero ? '0' : r.adj_log2 === null || r.adj_log2 === undefined ? '–' : `×${num(2 ** r.adj_log2, 2)}`;
// Интервал 95 % в разах, границы хранятся в единицах log2
export const adjInterval = (r) => r.adj_low === null || r.adj_low === undefined ? ''
  : `от ×${num(2 ** r.adj_low, 2)} до ×${num(2 ** r.adj_high, 2)}`;
// Без цвета, если отличие от типичного субъекта в пределах погрешности
export const adjClass = (r) => r.adj_significant === false ? 'muted' : coverageClass(r.adj_zero ? -99 : r.adj_log2);
export const adjTitle = (r) => {
  if (r.adj_zero) return coverageText(null, true);
  if (r.adj_log2 === null || r.adj_log2 === undefined) return 'Мало ДПО-вакансий или нет данных Росстата';
  return (r.adj_significant === false ? 'Отличие от типичного субъекта в пределах погрешности' : coverageText(r.adj_log2))
    + (adjInterval(r) ? `, интервал 95 % ${adjInterval(r)}` : '')
    + (r.adj_check !== null && r.adj_check !== undefined ? `. По вакансиям за год ×${num(2 ** r.adj_check, 2)}` : '');
};

// Субъекты для вкладки «Сравнение»: выбранный и два соседа по округу с наибольшим спросом
export function neighbours(regions, code) {
  const own = regions.find((r) => r.code === code);
  if (!own) return '';
  const near = regions.filter((r) => r.code !== code && r.federal_district_code === own.federal_district_code)
    .sort((a, b) => b.dpo_28d - a.dpo_28d).slice(0, 2);
  return [own, ...near].map((r) => r.code).join(',');
}

// Место с числом субъектов: «69-е место из 69». Первое у самого высокого значения, пусто, если показатель не рассчитан
export const placeIn = (n, of) => n ? place(n, of) : '';
const withPlace = (text, n, of) => n ? `${text}, ${place(n, of)}` : text;

// Справка о поправке, общая для карты, дашборда и сравнения
export const ADJ_HELP = ['Обеспеченность с учётом охвата портала. На «Работе России» размещают вакансии не все работодатели, и доля таких вакансий в субъектах разная. Где их на портале мало, обычная обеспеченность завышена.',
  'Спрос здесь оценён по вакантным местам Росстата, умноженным на долю вакансий портала с требованием ДПО. ×2 означает вдвое больше обученных при том же спросе, чем у типичного субъекта.',
  'Серым цветом и штриховкой отмечены отличия в пределах погрешности.'].join('\n\n');

// Шкала обеспеченности симметрична и зависит от раздела ОКВЭД. text – значение, rank – место, line – строка подсказки, help – справка
const METRICS = {
  coverage: { name: 'Обеспеченность', help: 'Обученные по 1-ПК на одну ДПО-вакансию портала за год. Число сравнивается с типичным субъектом (медианой) в выбранном разделе ОКВЭД. ×2 означает вдвое больше, ×0,5 вдвое меньше.', value: (r) => r.coverage_zero ? -99 : r.coverage_log2, ratio: true, text: (r) => coverageShort(r), rank: (r) => r.rank_in_section,
    line: (r) => r.coverage_zero || r.coverage_log2 !== null ? withPlace(`Обеспеченность ${coverageShort(r)}`, r.rank_in_section, r.regions_in_section) : 'Обеспеченность не рассчитана' },
  adjusted: { name: 'С поправкой', help: ADJ_HELP, value: (r) => r.adj_zero ? -99 : r.adj_log2, ratio: true, text: (r) => adjShort(r), rank: (r) => r.adj_rank,
    line: (r) => r.adj_zero || r.adj_log2 !== null ? withPlace(`С поправкой на охват портала ${adjShort(r)}`, r.adj_rank, r.adj_regions) + (r.adj_significant === false ? ', отличие в пределах погрешности' : '') : '' },
  dpo_share: { name: 'Доля ДПО', help: 'Доля вакансий с требованием ДПО среди всех вакансий субъекта за последние 28 дней. Отрасли учтены все вместе.', value: (r) => r.dpo_share, format: (v) => percent(v), text: (r) => percent(r.dpo_share), rank: (r) => r.dpo_share_rank,
    line: (r) => withPlace(`Доля ДПО ${percent(r.dpo_share)}`, r.dpo_share_rank, r.dpo_share_of) },
  dpo_28d: { name: 'ДПО за 28 дн.', help: 'Вакансии с требованием ДПО, опубликованные за последние 28 дней. Отрасли учтены все вместе.', value: (r) => r.dpo_28d, format: (v) => num(v), text: (r) => num(r.dpo_28d), rank: (r) => r.dpo_28d_rank,
    line: (r) => withPlace(`ДПО-вакансий за 28 дней ${num(r.dpo_28d)}`, r.dpo_28d_rank, r.dpo_28d_of) },
};

// Число и доля: на тёмном фоне больше – светлее, на светлом – темнее, иначе наибольшие значения сливаются с фоном
const SEQUENCE = { dark: ['#1d3b5c', '#3f83c9', '#d6e9fb'], light: ['#dbe9f6', '#6baed6', '#08519c'] };
const RATIO = ['#b2182b', '#ef8a62', '#e6e6e6', '#67a9cf', '#2166ac'];
// Округа, которые целиком или почти целиком видны в виде «Европейская часть»
const WEST = new Set(['FD-CEN', 'FD-NW', 'FD-S', 'FD-NC', 'FD-VOL']);

// Середина контура, чтобы субъект из топа оказался в центре карты
function middle(code) {
  const xs = []; const ys = [];
  const walk = (a) => typeof a[0] === 'number' ? (xs.push(a[0]), ys.push(a[1])) : a.forEach(walk);
  walk(window.echarts.getMap('regions').geoJson.features.find((f) => f.properties.name === code).geometry.coordinates);
  return [xs, ys].map((v) => (v.reduce((a, b) => Math.min(a, b)) + v.reduce((a, b) => Math.max(a, b))) / 2);
}

// Границы и цвета шкалы, общие для карты и топа. Верхние 5 % шкалу не растягивают
function scaleOf(rows, metric) {
  if (metric.ratio) return { low: -3, high: 3, colors: RATIO };
  const sorted = rows.map(metric.value).filter((v) => v !== null && v !== undefined).sort((a, b) => a - b);
  return { low: 0, high: sorted[Math.floor((sorted.length - 1) * 0.95)] || 1, colors: SEQUENCE[theme.value] };
}

const colorOf = (v, { low, high, colors }) => window.echarts.color.lerp((Math.min(high, Math.max(low, v)) - low) / (high - low), colors);

// Топ по показателю: место, субъект, значение и цвет, которым он окрашен на карте
function topRows(regions, metricKey) {
  const metric = METRICS[metricKey];
  const scale = scaleOf(regions.filter((r) => r.code !== '98'), metric);
  return regions.filter((r) => metric.rank(r)).sort((a, b) => metric.rank(a) - metric.rank(b) || a.name.localeCompare(b.name, 'ru'))
    .map((r) => ({ code: r.code, name: r.name, place: metric.rank(r), text: metric.text(r), weak: metricKey === 'adjusted' && r.adj_significant === false,
                   color: colorOf(metric.value(r), scale) }));
}

let shapes = null;
// Контуры субъектов загружаются один раз при первом показе карты
export function loadShapes() {
  shapes = shapes || fetch('/static/regions.geo.json').then((r) => {
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  }).then((geo) => { window.echarts.registerMap('regions', geo); }).catch((e) => { shapes = null; throw e; });
  return shapes;
}

// Место карты в блоке и увеличение европейской части. Стороны заданы в км контуров (вся страна и её запад): карта
// вписывается целиком и не растягивается под размер окна. Снизу остаётся полоса для шкалы
const COUNTRY = [8230, 4410];
const EUROPE = [3600, 2600];
export function mapBox(width, height) {
  const [w, h] = [Math.max(width - 16, 1), Math.max(height - 48, 1)];
  const scale = ([x, y]) => Math.min(w / x, h / y);
  const size = COUNTRY.map((km) => km * scale(COUNTRY));
  return { left: 8 + (w - size[0]) / 2, top: 8 + (h - size[1]) / 2, width: size[0], height: size[1], zoom: scale(EUROPE) / scale(COUNTRY) };
}

function mapOption(regions, metricKey, chosenCode, europe, center, el) {
  const c = themeColors();
  const metric = METRICS[metricKey];
  const rows = regions.filter((r) => r.code !== '98');
  const byCode = Object.fromEntries(rows.map((r) => [r.code, r]));
  const scale = scaleOf(rows, metric);
  const { low, high, colors } = scale;
  const area = (r) => {
    const v = metric.value(r);
    const known = v !== null && v !== undefined;
    const itemStyle = {};
    // штриховка – отличие от типичного субъекта в пределах погрешности
    if (metricKey === 'adjusted' && r.adj_significant === false) {
      itemStyle.decal = { symbol: 'rect', color: 'rgba(0,0,0,0.45)', dashArrayX: [1, 0], dashArrayY: [1.5, 5], rotation: -Math.PI / 4 };
    }
    const item = { name: r.code, value: known ? Math.min(high, Math.max(low, v)) : NaN, itemStyle };  // за краями шкалы – крайний цвет
    // выбранный субъект рисуется поверх соседей в своём цвете и светится по контуру
    if (r.code === chosenCode) Object.assign(item, { selected: true, select: { label: { show: false }, itemStyle: { areaColor: known ? colorOf(v, scale) : c.surface, borderColor: c.text, borderWidth: 2.5, shadowColor: c.accent, shadowBlur: 22 } } });
    return item;
  };
  const { zoom, ...box } = mapBox(el.clientWidth, el.clientHeight);
  return {
    animation: false,
    tooltip: { trigger: 'item', confine: true, formatter: (p) => {
      const r = byCode[p.name];
      if (!r) return '';
      // выбранный показатель первым, под названием: по нему окрашена карта
      const keys = [metricKey, ...Object.keys(METRICS).filter((k) => k !== metricKey)];
      const [first, ...rest] = keys.map((k) => METRICS[k].line(r));
      return [`<b>${r.name}</b>`, first && `<b>${first}</b>`, ...rest].filter(Boolean).join('<br>');
    } },
    visualMap: {
      type: 'continuous', calculable: false, hoverLink: false, backgroundColor: c.surface, padding: [6, 12], orient: 'horizontal', left: 'center', bottom: 0, itemHeight: Math.min(160, Math.max(60, el.clientWidth - 210)), itemWidth: 12,
      min: low, max: high, textStyle: { color: c.muted },
      text: metric.ratio ? ['×8 и больше', '÷8 и меньше'] : [`${metric.format(high)} и больше`, '0'],
      inRange: { color: colors },
      outOfRange: { color: c.surface },
    },
    series: [{ type: 'map', map: 'regions', aspectScale: 1, roam: 'move',
      zoom: europe ? zoom : 1, center: center || (europe ? [-3150, 1450] : undefined), selectedMode: 'single',
      ...box, label: { show: false },
      emphasis: { label: { show: false }, itemStyle: { areaColor: 'inherit', borderColor: c.text, borderWidth: 2 } },  // цвет шкалы под курсором остаётся
      itemStyle: { areaColor: c.surface, borderColor: c.muted, borderWidth: 0.5 }, data: rows.map(area) }],
  };
}

// Карта с выбором показателя и масштаба. Слот – раздел ОКВЭД, нужен только обеспеченности
const RegionMap = {
  components: { Help },
  props: { regions: { type: Array, required: true }, sectionName: { type: String, default: '' }, selected: { type: String, default: '' } },
  emits: ['select'],
  setup(props, { emit }) {
    const el = ref(null);
    const metric = ref(METRICS[stored('dpo.map.metric')] ? stored('dpo.map.metric') : 'coverage');
    const view = ref('country');  // country, europe или top
    const error = ref('');
    const top = computed(() => view.value === 'top' && theme.value ? topRows(props.regions, metric.value) : []);
    let spot = '';                // субъект из топа, на котором откроется подсказка
    let center = null;            // сдвиг карты мышью или к субъекту из топа
    let chart = null;
    const draw = useChart(el, () => render());
    async function render() {
      try { await loadShapes(); error.value = ''; } catch { error.value = 'Контуры субъектов не загрузились. Обновите страницу'; return; }
      await nextTick();
      if (!el.value) return;
      chart = draw(mapOption(props.regions, metric.value, props.selected, view.value === 'europe', center, el.value),
                   { click: (p) => { if (p.name) emit('select', p.name); }, georoam: () => { center = chart.getOption().series[0].center; } });
      chart?.resize();
      if (chart && spot) { chart.dispatchAction({ type: 'showTip', seriesIndex: 0, name: spot }); spot = ''; }
    }
    function show(next) { view.value = next; center = null; }
    // Субъект из топа: карта открывается в том виде, где он крупнее, и подсвечивает его
    function locate(row) {
      const west = WEST.has(props.regions.find((x) => x.code === row.code).federal_district_code);
      show(west ? 'europe' : 'country');
      spot = row.code; center = west ? middle(row.code) : null;
      emit('select', row.code);
    }
    watch(metric, (v) => store('dpo.map.metric', v));
    watch([metric, view, () => props.regions, () => props.selected], render);
    onMounted(render);
    onThemeChange(render);
    return { el, metric, view, show, top, locate, error, theme, METRICS };
  },
  template: `
    <div class="card">
      <div class="section-head wrap"><h3>Карта субъектов</h3>
        <div class="with-help"><div class="segmented">
          <button v-for="(m, key) in METRICS" :key="key" :class="{ active: metric === key }" :title="m.help" @click="metric = key">{{ m.name }}</button>
        </div><Help :text="METRICS[metric].help" /></div>
        <div class="segmented">
          <button :class="{ active: view === 'country' }" @click="show('country')">Вся страна</button>
          <button :class="{ active: view === 'europe' }" @click="show('europe')">Европейская часть</button>
          <button :class="{ active: view === 'top' }" @click="show('top')">Топ субъектов</button>
        </div>
        <slot v-if="METRICS[metric].ratio"></slot>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
      <p class="print-only hint">Показатель «{{ METRICS[metric].name }}».</p>
      <div v-if="view === 'top'" class="map-top"><ol>
        <li v-for="r in top" :key="r.code"><button type="button" :class="{ active: r.code === selected }" :title="r.name" @click="locate(r)">
          <span>{{ r.place }}</span><i :style="{ background: r.color }"></i><span>{{ r.name }}</span><b :class="{ muted: r.weak }">{{ r.text }}</b></button></li>
      </ol></div>
      <div v-else ref="el" class="chart map"></div>
      <p v-if="view === 'top'" class="hint chart-note"><template v-if="METRICS[metric].ratio">Раздел {{ sectionName }}. </template>Щелчок показывает субъект на карте.<template v-if="metric === 'adjusted'"> Серым – отличие в пределах погрешности.</template></p>
      <p v-else class="hint chart-note"><template v-if="METRICS[metric].ratio">Раздел {{ sectionName }}. Красный – обучения меньше, чем у типичного субъекта, синий – больше.<template v-if="metric === 'adjusted'"> Штриховка – отличие в пределах погрешности.</template></template><template v-else>Чем {{ theme === 'dark' ? 'светлее' : 'темнее' }}, тем больше.</template> Без заливки – нет данных.<Help text="Щелчок выбирает субъект, карту можно двигать мышью. Первое место занимает субъект с самым высоким значением показателя. Обучение учтено там, где находится учебная организация, поэтому красный цвет говорит о малом объёме местного обучения. Нехватку обученных работников он не доказывает. Обеспеченность не рассчитывается, если ДПО-вакансий меньше 30 или нет свода 1-ПК. Федеральная территория «Сириус» есть только в таблице дашборда. Контуры – Natural Earth." /></p>
    </div>`,
};

// Вкладка «Карта субъектов» во всю ширину окна
export const RegionMapTab = {
  components: { RegionMap, Help },
  emits: ['open'],
  setup(props, { emit }) {
    const data = ref(null);
    const error = ref('');
    const busy = ref(false);
    const section = ref(Number(initial('region-map', 'section', 'dpo.subject.section', '')) || null);
    const selected = ref((() => { const t = initial('region-map', 'territory', 'dpo.subject.territory', ''); return t !== 'RU' ? t : ''; })());
    watch(selected, () => writeRoute('region-map', { territory: selected.value, section: section.value }));
    const begin = latest();
    async function load() {
      const actual = begin();
      busy.value = true;
      try {
        const answer = await api('GET', '/api/dashboards/map' + (section.value ? `?section=${section.value}` : ''));
        if (!actual()) return;
        data.value = answer;
        if (data.value.ready) { section.value = data.value.section; if (section.value) store('dpo.subject.section', section.value);
                                 writeRoute('region-map', { territory: selected.value, section: section.value }); }
        error.value = '';
      } catch (e) { if (actual()) error.value = e.message; } finally { if (actual()) busy.value = false; }
    }
    const region = computed(() => data.value?.regions?.find((r) => r.code === selected.value) || null);
    // Маленькие субъекты и города на карте трудно поймать мышью
    const named = computed(() => [...(data.value?.regions || [])].sort((a, b) => a.name.localeCompare(b.name, 'ru')));
    const sectionName = computed(() => {
      const s = data.value?.sections?.find((x) => x.okved_row_no === data.value.section);
      return s ? `${s.okved_section}. ${s.name}` : '';
    });
    // Дашборд открывается на выбранном субъекте
    function openCompare() { emit('open', 'compare', { codes: neighbours(data.value.regions, selected.value), section: section.value }); }
    function openDashboard() { emit('open', 'subject-dashboard', { territory: selected.value, section: section.value }); }
    onMounted(load);
    return { data, error, busy, section, selected, region, named, sectionName, load, openDashboard, openCompare,
             ADJ_HELP, num, percent, placeIn, formatDate, coverageText, coverageShort, coverageClass, adjShort, adjInterval, adjClass };
  },
  template: `
    <section class="region-map-tab">
      <p v-if="error" class="error">{{ error }}</p>
      <div v-if="data && !data.ready" class="card">Данных о вакансиях пока нет. Карта заполнится после загрузки «Работы России» и пересчёта витрин.</div>
      <div v-if="data && data.ready" class="map-layout">
        <RegionMap :regions="data.regions" :section-name="sectionName" :selected="selected" @select="selected = $event">
          <label v-if="data.sections.length" class="inline-select">Раздел
            <select v-model.number="section" @change="load" :disabled="busy">
              <option v-for="s in data.sections" :key="s.okved_row_no" :value="s.okved_row_no">{{ s.okved_section }}. {{ s.name }} ({{ s.regions }} субъ.)</option>
            </select></label>
        </RegionMap>
        <aside class="card map-side">
          <select v-model="selected" class="map-select" aria-label="Субъект">
            <option value="">выберите субъект</option>
            <option v-for="r in named" :key="r.code" :value="r.code">{{ r.name }}</option>
          </select>
          <template v-if="region">
            <p class="hint">{{ region.federal_district_name }}</p>
            <dl>
              <dt>ДПО-вакансий за 28 дней</dt>
              <dd><b>{{ num(region.dpo_28d) }}</b><div class="hint" v-if="region.dpo_28d_rank">{{ placeIn(region.dpo_28d_rank, region.dpo_28d_of) }}</div></dd>
              <dt>Доля ДПО в вакансиях</dt>
              <dd><b>{{ percent(region.dpo_share) }}</b><div class="hint" v-if="region.dpo_share_rank">{{ placeIn(region.dpo_share_rank, region.dpo_share_of) }}</div></dd>
              <dt>Обеспеченность обучением<div class="hint" v-if="sectionName">раздел {{ sectionName }}</div></dt>
              <dd><b :class="coverageClass(region.coverage_zero ? -99 : region.coverage_log2)">{{ coverageShort(region) }}</b>
                <div class="hint" v-if="region.coverage_zero || region.coverage_log2 !== null">{{ coverageText(region.coverage_log2, region.coverage_zero) }}<template v-if="region.rank_in_section"><br>{{ placeIn(region.rank_in_section, region.regions_in_section) }}</template></div>
                <div class="hint" v-else>мало ДПО-вакансий в разделе или нет данных 1-ПК</div></dd>
              <template v-if="data.adjusted">
                <dt>С поправкой на охват портала<Help :text="ADJ_HELP" /></dt>
                <dd><b :class="adjClass(region)">{{ adjShort(region) }}</b>
                  <div class="hint" v-if="region.adj_log2 !== null">{{ region.adj_significant === false ? 'отличие в пределах погрешности' : coverageText(region.adj_log2) }}<template v-if="region.adj_rank"><br>{{ placeIn(region.adj_rank, region.adj_regions) }}</template><template v-if="adjInterval(region)"><br>интервал 95 % {{ adjInterval(region) }}</template></div>
                  <div class="hint" v-else-if="!region.adj_zero">мало ДПО-вакансий или нет данных Росстата</div></dd>
                <template v-if="region.adj_check !== null">
                  <dt>То же по вакансиям за год</dt><dd>×{{ num(2 ** region.adj_check, 2) }}</dd>
                </template>
              </template>
            </dl>
            <div class="buttons"><button class="primary" @click="openDashboard">Открыть в дашборде</button><button @click="openCompare" title="Рядом с соседями по федеральному округу">Сравнить</button></div>
          </template>
          <p v-else class="muted">Щёлкните субъект на карте или выберите в списке, чтобы увидеть его показатели.</p>
          <p class="hint">Вакансии по {{ formatDate(data.state.vacancies_last_complete_day) }}, 1-ПК за {{ data.state.training_year || '–' }} г.</p>
        </aside>
      </div>
    </section>`,
};
