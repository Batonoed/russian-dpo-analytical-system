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
export function coverageText(log2, zero = false) {
  if (zero) return 'обученных по 1-ПК нет';
  if (log2 === null || log2 === undefined) return '–';
  const f = 2 ** log2;
  if (Math.abs(log2) < 0.263) return 'на уровне типичного субъекта';
  const n = Number((f < 1 ? 1 / f : f).toFixed(1));
  return `в ${num(n, 1)} ${Number.isInteger(n) && n > 4 ? 'раз' : 'раза'} ${f < 1 ? 'меньше' : 'больше'} типичного субъекта`;
}
export const coverageShort = (r) => r.coverage_zero ? '0' : r.coverage_log2 === null || r.coverage_log2 === undefined ? '–' : `×${num(2 ** r.coverage_log2, 2)}`;
export const coverageClass = (v) => v === null || v === undefined ? '' : v < -0.263 ? 'text-danger' : v > 0.263 ? 'text-ok' : '';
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

// Шкала обеспеченности симметрична
const METRICS = {
  coverage: { name: 'Обеспеченность', value: (r) => r.coverage_zero ? -99 : r.coverage_log2, ratio: true },
  adjusted: { name: 'С поправкой', value: (r) => r.adj_zero ? -99 : r.adj_log2, ratio: true },
  dpo_share: { name: 'Доля ДПО', value: (r) => r.dpo_share, format: (v) => percent(v) },
  dpo_28d: { name: 'ДПО за 28 дн.', value: (r) => r.dpo_28d, format: (v) => num(v) },
};

// Число и доля: на тёмном фоне больше – светлее, на светлом – темнее, иначе наибольшие значения сливаются с фоном
const SEQUENCE = { dark: ['#1d3b5c', '#3f83c9', '#d6e9fb'], light: ['#dbe9f6', '#6baed6', '#08519c'] };

let shapes = null;
// Контуры субъектов загружаются один раз при первом показе карты
export function loadShapes() {
  shapes = shapes || fetch('/static/regions.geo.json').then((r) => {
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  }).then((geo) => { window.echarts.registerMap('regions', geo); }).catch((e) => { shapes = null; throw e; });
  return shapes;
}

function mapOption(regions, metricKey, chosenCode, europe, el) {
  const c = themeColors();
  const metric = METRICS[metricKey];
  const rows = regions.filter((r) => r.code !== '98');
  const byCode = Object.fromEntries(rows.map((r) => [r.code, r]));
  const sorted = rows.map(metric.value).filter((v) => v !== null && v !== undefined && v !== -99).sort((a, b) => a - b);
  // верхние 5 % не растягивают шкалу
  const top = sorted[Math.floor((sorted.length - 1) * 0.95)] || 1;
  const [low, high] = metric.ratio ? [-3, 3] : [0, top];
  const area = (r) => {
    const v = metric.value(r);
    const itemStyle = r.code === chosenCode ? { borderColor: c.text, borderWidth: 2.5 } : {};
    // штриховка – отличие от типичного субъекта в пределах погрешности
    if (metricKey === 'adjusted' && r.adj_significant === false) {
      itemStyle.decal = { symbol: 'rect', color: 'rgba(0,0,0,0.45)', dashArrayX: [1, 0], dashArrayY: [1.5, 5], rotation: -Math.PI / 4 };
    }
    return { name: r.code, value: v === null || v === undefined ? NaN : Math.min(high, Math.max(low, v)), itemStyle };  // за краями шкалы – крайний цвет
  };
  // Размеры в км: вся страна 8200 × 4400, европейская часть 3600 × 2600
  const [w, h] = [el.clientWidth - 16, el.clientHeight - 48];
  const europeZoom = Math.min(w / 3600, h / 2600) / Math.min(w / 8200, h / 4400);
  return {
    animation: false,
    tooltip: { trigger: 'item', confine: true, formatter: (p) => {
      const r = byCode[p.name];
      if (!r) return '';
      const covered = r.coverage_zero || r.coverage_log2 !== null;
      return `<b>${r.name}</b><br>ДПО-вакансий за 28 дней ${num(r.dpo_28d)}, доля ${percent(r.dpo_share)}<br>`
        + (covered ? `Обеспеченность ${coverageShort(r)}${r.rank_in_section ? `, ${place(r.rank_in_section)}` : ''}` : 'Обеспеченность не рассчитана')
        + (r.adj_zero || r.adj_log2 !== null ? `<br>С поправкой на охват портала ${adjShort(r)}${r.adj_significant === false ? ', отличие в пределах погрешности' : ''}` : '');
    } },
    visualMap: {
      type: 'continuous', calculable: false, hoverLink: false, backgroundColor: c.surface, padding: [6, 12], orient: 'horizontal', left: 'center', bottom: 0, itemHeight: 160, itemWidth: 12,
      min: low, max: high, textStyle: { color: c.muted },
      text: metric.ratio ? ['×8 и больше', '÷8 и меньше'] : [`${metric.format(top)} и больше`, '0'],
      inRange: { color: metric.ratio ? ['#b2182b', '#ef8a62', '#e6e6e6', '#67a9cf', '#2166ac'] : SEQUENCE[theme.value] },
      outOfRange: { color: c.surface },
    },
    series: [{ type: 'map', map: 'regions', aspectScale: 1, roam: 'move',
      ...(europe ? { zoom: europeZoom, center: [-3150, 1450] } : { zoom: 1 }), selectedMode: false,
      top: 8, bottom: 40, left: 8, right: 8, label: { show: false }, emphasis: { label: { show: false }, itemStyle: { areaColor: '#f6c344' } },
      itemStyle: { areaColor: c.surface, borderColor: c.muted, borderWidth: 0.5 }, data: rows.map(area) }],
  };
}

// Карта с выбором показателя и масштаба. Слот – отбор справа от переключателей
const RegionMap = {
  components: { Help },
  props: { regions: { type: Array, required: true }, sectionName: { type: String, default: '' }, selected: { type: String, default: '' } },
  emits: ['select'],
  setup(props, { emit }) {
    const el = ref(null);
    const metric = ref(METRICS[stored('dpo.map.metric')] ? stored('dpo.map.metric') : 'coverage');
    const europe = ref(false);
    const error = ref('');
    const draw = useChart(el);
    async function render() {
      try { await loadShapes(); error.value = ''; } catch { error.value = 'Контуры субъектов не загрузились. Обновите страницу'; return; }
      await nextTick();
      if (!el.value) return;
      const chart = draw(mapOption(props.regions, metric.value, props.selected, europe.value, el.value),
                         { click: (p) => { if (p.name) emit('select', p.name); } });
      chart?.resize();
    }
    watch(metric, (v) => store('dpo.map.metric', v));
    watch([metric, europe, () => props.regions, () => props.selected], render);
    onMounted(render);
    onThemeChange(render);
    return { el, metric, europe, error, theme, METRICS };
  },
  template: `
    <div class="card">
      <div class="section-head wrap"><h3>Карта субъектов</h3>
        <div class="segmented">
          <button v-for="(m, key) in METRICS" :key="key" :class="{ active: metric === key }" @click="metric = key">{{ m.name }}</button>
        </div>
        <div class="segmented">
          <button :class="{ active: !europe }" @click="europe = false">Вся страна</button>
          <button :class="{ active: europe }" @click="europe = true">Европейская часть</button>
        </div>
        <slot></slot>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
      <p class="print-only hint">Показатель «{{ METRICS[metric].name }}».</p>
      <div ref="el" class="chart map"></div>
      <p class="hint chart-note"><template v-if="METRICS[metric].ratio">Раздел {{ sectionName }}. Красный – обучения меньше, чем у типичного субъекта, синий – больше.<template v-if="metric === 'adjusted'"> Штриховка – отличие в пределах погрешности.</template></template><template v-else>Чем {{ theme === 'dark' ? 'светлее' : 'темнее' }}, тем больше.</template> Без заливки – нет данных.<Help text="Щелчок выбирает субъект, карту можно двигать мышью. Обучение учтено там, где находится учебная организация, поэтому красный цвет говорит о малом объёме местного обучения. Нехватку обученных работников он не доказывает. Обеспеченность не рассчитывается, если ДПО-вакансий меньше 30 или нет свода 1-ПК. Федеральная территория «Сириус» есть только в таблице дашборда. Контуры – Natural Earth." /></p>
    </div>`,
};

// Вкладка «Карта субъектов» во всю ширину окна
export const RegionMapTab = {
  components: { RegionMap },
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
             num, percent, place, formatDate, coverageText, coverageShort, coverageClass, adjShort, adjInterval, adjClass };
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
              <dt>ДПО-вакансий за 28 дней</dt><dd>{{ num(region.dpo_28d) }}</dd>
              <dt>Доля ДПО в вакансиях</dt><dd>{{ percent(region.dpo_share) }}</dd>
              <dt>Обеспеченность обучением</dt>
              <dd><b :class="coverageClass(region.coverage_zero ? -99 : region.coverage_log2)">{{ coverageShort(region) }}</b>
                <div class="hint" v-if="region.coverage_zero || region.coverage_log2 !== null">{{ coverageText(region.coverage_log2, region.coverage_zero) }}<template v-if="region.rank_in_section">, {{ place(region.rank_in_section) }}</template></div>
                <div class="hint" v-else>мало ДПО-вакансий в разделе или нет данных 1-ПК</div></dd>
              <template v-if="data.adjusted">
                <dt>С поправкой на охват портала</dt>
                <dd><b :class="adjClass(region)">{{ adjShort(region) }}</b>
                  <div class="hint" v-if="region.adj_log2 !== null">{{ region.adj_significant === false ? 'отличие в пределах погрешности' : coverageText(region.adj_log2) }}<template v-if="adjInterval(region)"><br>интервал 95 % {{ adjInterval(region) }}</template></div>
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
