// Вкладка аналитика «Своды 1-ПК». Параметры модели, структура обучения, ресурсы, показатели свода.
import { ref, computed, onMounted, nextTick } from '/static/vendor/vue.esm-browser.prod.js';
import { api, latest } from '/static/api.js';
import { Help, usePageParts } from '/static/ui.js';
import { themeColors, useChart, axisStyle, num, percent, change } from '/static/charts.js';
import { initial, writeRoute } from '/static/route.js';
import { onThemeChange } from '/static/theme.js';

const PROGRAMS = [{ id: 'all', name: 'Все программы' }, { id: 'pk', name: 'Повышение квалификации' }, { id: 'pp', name: 'Переподготовка' }];
const KEY_PARAMS = ['lambda_total', 'share_pp', 'duration_days', 'n_orgs', 'trained_per_org', 'trainees_per_teacher', 'income_dpo_per_trainee', 'share_elearning'];
const STATE_TITLES = { blank: 'поле ввода не заполнено (0 в суммах)', corrected: 'значение исправлено методистом', rejected: 'значение отклонено методистом' };

// Доли в процентах, остальное с разумной точностью
export function formatParam(value, unit) {
  if (value === null || value === undefined) return '–';
  if (unit === 'доля') return percent(value, 1);
  const abs = Math.abs(value);
  return num(value, abs >= 100 ? 0 : abs >= 10 ? 1 : 2);
}

export const PkTab = {
  components: { Help },
  setup() {
    const territory = ref(initial('pk', 'territory', 'dpo.pk.territory', 'RU'));
    const year = ref(Number(initial('pk', 'year', null, '')) || null);
    const program = ref('all');
    const data = ref(null);
    const error = ref('');
    const busy = ref(false);
    const flowEl = ref(null);
    const drawFlow = useChart(flowEl);

    const query = ref('');
    const section = ref('');
    const explorer = ref(null);
    const explorerBusy = ref(false);

    const begin = latest();
    const beginSearch = latest();
    async function load() {
      const actual = begin();
      error.value = ''; busy.value = true;
      try {
        const yearParam = year.value ? `&year=${year.value}` : '';
        const answer = await api('GET', `/api/pk/summary?territory=${encodeURIComponent(territory.value)}${yearParam}`);
        if (!actual()) return;
        data.value = answer;
        year.value = data.value.year ?? null;
        try { localStorage.setItem('dpo.pk.territory', territory.value); } catch { /* недоступно */ }
        writeRoute('pk', { territory: territory.value, year: year.value });
        await nextTick();
        draw();
        search();
      } catch (e) {
        if (!actual()) return;
        if (e.status === 404 && territory.value !== 'RU') { territory.value = 'RU'; return load(); }
        error.value = e.message;
      } finally { if (actual()) busy.value = false; }
    }

    async function search() {
      const actual = beginSearch();
      explorerBusy.value = true;
      try {
        const params = new URLSearchParams({ territory: territory.value, limit: '50' });
        if (query.value.trim()) params.set('q', query.value.trim());
        if (section.value) params.set('section', section.value);
        const answer = await api('GET', `/api/pk/indicators?${params}`);
        if (actual()) explorer.value = answer;
      } catch (e) { if (actual()) error.value = e.message; } finally { if (actual()) explorerBusy.value = false; }
    }

    const params = computed(() => Object.fromEntries((data.value?.params || []).map(p => [p.param_code, p])));
    const years = computed(() => data.value?.years || []);
    const keyParams = computed(() => KEY_PARAMS.map(code => params.value[code]).filter(Boolean).map(p => {
      const prev = p.series[String(data.value.year - 1)];
      return { ...p, change: prev ? p.value / prev - 1 : null, diff: prev !== undefined && prev !== null ? p.value - prev : null };
    }));
    const paramGroups = computed(() => {
      const groups = [];
      for (const p of data.value?.params || []) {
        let g = groups.find(x => x.code === p.param_group);
        if (!g) groups.push(g = { code: p.param_group, name: p.group_name, rows: [] });
        g.rows.push(p);
      }
      return groups;
    });
    const structure = computed(() => {
      const blocks = [];
      for (const s of data.value?.structure || []) {
        if (s.program !== program.value) continue;
        let b = blocks.find(x => x.dimension === s.dimension);
        if (!b) blocks.push(b = { dimension: s.dimension, name: s.dimension_name, rows: [] });
        b.rows.push(s);
      }
      for (const b of blocks) {
        const max = Math.max(0.0001, ...b.rows.map(r => r.share || 0));
        b.rows = b.rows.map(r => ({ ...r, width: 100 * (r.share || 0) / max }));
      }
      return blocks;
    });
    const resources = computed(() => {
      const groups = [];
      for (const r of data.value?.resources || []) {
        let g = groups.find(x => x.code === r.resource_group);
        if (!g) groups.push(g = { code: r.resource_group, name: r.group_name, rows: [] });
        g.rows.push({ ...r, change: r.previous ? r.value / r.previous - 1 : null });
      }
      return groups;
    });

    function draw() {
      const d = data.value;
      if (!d?.ready || !params.value.lambda_pk) return;
      const c = themeColors();
      const ax = axisStyle(c);
      const series = (code) => years.value.map(y => params.value[code]?.series[String(y)] ?? null);
      drawFlow({
        animation: false,
        grid: { left: 64, right: 56, top: 40, bottom: 28 },
        legend: { top: 0, textStyle: { color: c.text } },
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
          formatter: (items) => [`${items[0].axisValue} год`, ...items.filter(i => i.value !== null)
            .map(i => `${i.marker}${i.seriesName} ${i.seriesName.includes('дней') ? num(i.value, 1) : num(i.value)}`)].join('<br>') },
        xAxis: { type: 'category', data: years.value.map(String), ...ax, splitLine: { show: false } },
        yAxis: [{ type: 'value', name: 'человек', ...ax, axisLabel: { ...ax.axisLabel, formatter: (v) => (v >= 1e6 ? `${num(v / 1e6, 1)} млн` : num(v)) } }, { type: 'value', name: 'дней', ...ax, splitLine: { show: false } }],
        series: [
          { name: 'Повышение квалификации', type: 'bar', stack: 'flow', data: series('lambda_pk'), itemStyle: { color: c.accent }, barMaxWidth: 36 },
          { name: 'Переподготовка', type: 'bar', stack: 'flow', data: series('lambda_pp'), itemStyle: { color: c.training }, barMaxWidth: 36 },
          { name: 'Длительность обучения, дней', type: 'line', yAxisIndex: 1, data: series('duration_days'),
            lineStyle: { width: 2, color: '#d97706' }, itemStyle: { color: '#d97706' } },
        ],
      });
    }

    const csvUrl = (layout, delimiter = 'comma') => `/api/pk/params.csv?layout=${layout}&delimiter=${delimiter}`;
    const deltaClass = (v) => v === null || v === undefined ? '' : v > 0 ? 'up' : v < 0 ? 'down' : '';
    // В списке остаётся последняя часть заголовка раздела
    const sectionLabel = (s) => {
      const last = String(s.title || '').split(' / ').pop().replace(/^(Раздел\s+)?[\d.]+\s*/, '');
      const text = `${s.section_code}. ${last}`;
      return text.length > 60 ? text.slice(0, 59) + '…' : text;
    };
    // Изменение доли – в процентных пунктах
    const keyChange = (p) => p.unit === 'доля'
      ? `${p.diff > 0 ? '+' : p.diff < 0 ? '−' : ''}${num(Math.abs(p.diff * 100), 1)} п.п.` : change(p.change);
    const cellValue = (item, y) => item.values?.[String(y)] || null;
    const cellText = (cell, unit) => !cell ? '' : cell.state === 'blank' ? '0' : cell.value === null ? '–' : num(cell.value, unit === 'единиц' || unit === 'человек' ? 0 : 1);

    const PARTS = [['part-key', 'Показатели'], ['part-flow', 'Динамика'], ['part-structure', 'Структура'], ['part-resources', 'Ресурсы'],
                   ['part-params', 'Параметры'], ['part-explorer', 'Все показатели']];
    const { part, goTo } = usePageParts(PARTS.map(([id]) => id));
    onMounted(load);
    onThemeChange(draw);
    return { territory, year, program, data, error, busy, load, flowEl, keyParams, paramGroups, structure, resources, years,
             query, section, explorer, explorerBusy, search, csvUrl, deltaClass, cellValue, cellText, formatParam, sectionLabel, keyChange,
             PROGRAMS, STATE_TITLES, PARTS, part, goTo, num, percent, change };
  },
  template: `
    <section>
      <div class="section-head wrap">
        <h2>Свод 1-ПК<template v-if="data && data.territory"> – {{ data.territory.name }}</template></h2>
        <div class="filters compact">
          <a v-if="data && data.ready" class="button" :href="csvUrl('long')" download title="Все годы и территории, строка на параметр. Разделитель «,», десятичная точка">Параметры модели в CSV</a>
          <a v-if="data && data.ready" class="button" :href="csvUrl('wide', 'semicolon')" download title="Строка на год и территорию, параметры в столбцах. Разделитель «;», десятичная запятая">CSV для Excel</a>
          <a v-if="data && data.ready" class="button" :href="csvUrl('dictionary')" download title="Формулы параметров через коды показателей справочника">Справочник параметров</a>
        </div>
      </div>
      <div class="page-bar">
        <label><span class="sr-only">Территория</span><select v-model="territory" @change="load" :disabled="busy" title="Территория">
          <option v-for="t in data?.territories || []" :key="t.code" :value="t.code">{{ t.kind === 'region' ? '– ' : '' }}{{ t.name }}</option>
        </select></label>
        <label v-if="years.length"><span class="sr-only">Год</span><select v-model.number="year" @change="load" :disabled="busy" title="Год свода">
          <option v-for="y in [...years].reverse()" :key="y" :value="y">{{ y }} год</option>
        </select></label>
        <nav v-if="data && data.ready" aria-label="Разделы страницы"><button v-for="[id, title] in PARTS" :key="id" type="button" :class="{ active: part === id }" @click="goTo(id)">{{ title }}</button></nav>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
      <div v-if="data && !data.ready" class="card">Сводов 1-ПК пока нет. Вкладка заполнится после загрузки сводов Минобрнауки и пересчёта витрин.</div>

      <template v-if="data && data.ready">
        <div class="kpi-cards" id="part-key">
          <div class="kpi-card" v-for="p in keyParams" :key="p.param_code" :title="p.description || ''">
            <div class="kpi-title">{{ p.param_name }}</div>
            <div class="kpi-value">{{ formatParam(p.value, p.unit) }}</div>
            <div class="kpi-sub" v-if="p.diff !== null"><span class="delta" :class="deltaClass(p.diff)">{{ keyChange(p) }}</span> к {{ data.year - 1 }} году</div>
            <div class="kpi-sub muted">{{ p.unit === 'доля' ? 'доля' : p.unit }}</div>
          </div>
        </div>

        <div class="card" id="part-flow">
          <h3>Поток обучения по годам</h3>
          <div ref="flowEl" class="chart"></div>
          <p class="hint">Обученные по разделу 2.1, длительность по закону Литтла.<Help text="График показывает все загруженные годы и от выбранного года не зависит. Длительность обучения по закону Литтла равна среднегодовой численности обучающихся, делённой на число обученных за год. Показатели лет с прежними бланками приведены к текущему бланку справочником сопоставления. За 2014–2017 годы своды есть только по Российской Федерации." /></p>
          <p class="hint" v-if="years.length === 1">Динамики нет, загружен один год.</p>
        </div>

        <div class="section-head wrap" id="part-structure">
          <h3>Структура обучения, {{ data.year }}</h3>
          <div class="segmented">
            <button v-for="p in PROGRAMS" :key="p.id" :class="{ active: program === p.id }" @click="program = p.id">{{ p.name }}</button>
          </div>
        </div>
        <div class="dash-grid">
          <div class="card" v-for="b in structure" :key="b.dimension">
            <h3>{{ b.name }}</h3>
            <table class="compact professions">
              <thead><tr><th></th><th class="num">Человек</th><th class="num">Доля</th></tr></thead>
              <tbody>
                <tr v-for="r in b.rows" :key="r.category">
                  <td><div class="bar-cell dpo" :style="{ width: r.width + '%' }"></div><span>{{ r.category_name }}</span></td>
                  <td class="num">{{ num(r.trained) }}</td>
                  <td class="num">{{ percent(r.share) }}</td>
                </tr>
              </tbody>
            </table>
            <p class="hint chart-note" v-if="b.dimension === 'delivery'">Формы реализации пересекаются, доли в сумме не дают 100 %.</p>
          </div>
        </div>

        <div class="card" id="part-resources">
          <h3>Ресурсы организаций, {{ data.year }}</h3>
          <div class="table-scroll">
            <table class="compact">
              <thead><tr><th>Показатель</th><th class="num">Значение</th><th>Единица</th><th class="num">На 1000 обученных</th><th class="num">К прошлому году</th></tr></thead>
              <tbody>
                <template v-for="g in resources" :key="g.code">
                  <tr class="group-row"><td colspan="5"><b>{{ g.name }}</b></td></tr>
                  <tr v-for="r in g.rows" :key="r.item_code">
                    <td>{{ r.item_name }}</td>
                    <td class="num">{{ num(r.value) }}</td>
                    <td class="muted">{{ r.unit }}</td>
                    <td class="num">{{ num(r.per_1000_trained, 1) }}</td>
                    <td class="num"><span class="delta" :class="deltaClass(r.change)">{{ change(r.change) }}</span></td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
        </div>

        <div class="card" id="part-params">
          <h3>Параметры имитационной модели</h3>
          <div class="table-scroll">
            <table class="compact">
              <thead><tr><th>Параметр</th><th>Единица</th><th class="num" v-for="y in years" :key="y">{{ y }}</th></tr></thead>
              <tbody>
                <template v-for="g in paramGroups" :key="g.code">
                  <tr class="group-row"><td :colspan="2 + years.length"><b>{{ g.name }}</b></td></tr>
                  <tr v-for="p in g.rows" :key="p.param_code" :title="p.description || p.param_code">
                    <td>{{ p.param_name }} <span class="muted">{{ p.param_code }}</span></td>
                    <td class="muted">{{ p.unit }}</td>
                    <td class="num" v-for="y in years" :key="y" :class="{ active: y === data.year }">{{ formatParam(p.series[String(y)], p.unit) }}</td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <p class="hint">Формулы в справочнике параметров.<Help text="Параметр считается, только если за год есть все входящие в него показатели." /></p>
        </div>

        <div class="card" id="part-explorer">
          <div class="section-head wrap">
            <h3>Показатели свода</h3>
            <form class="filters compact" @submit.prevent="search">
              <label>Поиск<input v-model="query" placeholder="наименование или код, например s2_1_r01_c03" maxlength="100"></label>
              <label>Раздел<select v-model="section" @change="search" class="pk-section">
                <option value="">все разделы</option>
                <option v-for="s in explorer?.sections || []" :key="s.section_code" :value="s.section_code" :title="s.title">{{ sectionLabel(s) }}</option>
              </select></label>
              <button type="submit" :disabled="explorerBusy">Найти</button>
            </form>
          </div>
          <div class="table-scroll" v-if="explorer && explorer.items.length">
            <table class="compact">
              <thead><tr><th>Код</th><th>Показатель</th><th>Единица</th><th class="num" v-for="y in explorer.years" :key="y">{{ y }}</th></tr></thead>
              <tbody>
                <tr v-for="i in explorer.items" :key="i.code">
                  <td class="muted nowrap">{{ i.code }}</td>
                  <td>{{ i.name }}</td>
                  <td class="muted">{{ i.unit }}</td>
                  <td class="num" v-for="y in explorer.years" :key="y"
                      :class="{ muted: cellValue(i, y)?.state === 'blank', 'text-warn': cellValue(i, y)?.state === 'corrected' }"
                      :title="STATE_TITLES[cellValue(i, y)?.state] || (cellValue(i, y) ? '' : 'показателя нет в бланке этого года')">{{ cellText(cellValue(i, y), i.unit) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="hint" v-else-if="explorer">Ничего не найдено.</p>
          <p class="hint" v-if="explorer && explorer.has_more">Показаны первые 50 показателей, уточните поиск.</p>
          <p class="hint">Серые поля пусты в своде.<Help text="Серым отмечены пустые поля ввода, в суммах они равны нулю. Пустая ячейка таблицы значит, что показателя в бланке этого года нет (ячейка «Х» или другая версия бланка)." /></p>
        </div>
      </template>
    </section>`,
};
