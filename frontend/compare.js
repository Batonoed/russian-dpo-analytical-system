// Вкладка «Сравнение»: до четырёх субъектов рядом и типичный субъект (медиана).
import { ref, computed, watch, onMounted, nextTick } from '/static/vendor/vue.esm-browser.prod.js';
import { api, latest } from '/static/api.js';
import { themeColors, useChart, axisStyle, axisDay, num, percent, place, change, formatDate } from '/static/charts.js';
import { Help } from '/static/ui.js';
import { readRoute, writeRoute } from '/static/route.js';
import { onThemeChange } from '/static/theme.js';
import { ADJ_HELP, coverageShort, coverageClass, adjShort, adjClass, adjInterval, adjTitle } from '/static/region_map.js';

const MAX = 4;
const store = (key, value) => { try { localStorage.setItem(key, value); } catch { /* недоступно */ } };
const stored = (key) => { try { return localStorage.getItem(key) || ''; } catch { return ''; } };

export const CompareTab = {
  components: { Help },
  emits: ['open'],
  setup() {
    const route = readRoute();
    const query = route.tab === 'compare' ? route.query : {};
    // Место в палитре закреплено за субъектом: после удаления соседа цвета остальных не меняются
    const slots = ref([]);
    const start = (query.codes || stored('dpo.compare.codes')).split(',').filter(Boolean).slice(0, MAX);
    const section = ref(Number(query.section || stored('dpo.subject.section')) || null);
    const data = ref(null);
    const error = ref('');
    const busy = ref(false);
    const adding = ref('');
    const weeklyEl = ref(null);
    const kindsEl = ref(null);
    const drawWeekly = useChart(weeklyEl);
    const drawKinds = useChart(kindsEl);
    const begin = latest();
    const codes = computed(() => slots.value.filter(Boolean));

    async function load(wanted = codes.value) {
      const actual = begin();
      error.value = ''; busy.value = true;
      try {
        const q = new URLSearchParams();
        for (const code of wanted) q.append('codes', code);
        if (section.value) q.set('section', section.value);
        const answer = await api('GET', `/api/dashboards/compare?${q}`);
        if (!actual()) return;
        data.value = answer;
        if (!answer.ready) return;
        section.value = answer.section;
        const kept = Array.from({ length: MAX }, (_, i) => (answer.codes.includes(slots.value[i]) ? slots.value[i] : null));
        for (const code of answer.codes) if (!kept.includes(code)) kept[kept.indexOf(null)] = code;
        slots.value = kept;
        store('dpo.compare.codes', codes.value.join(','));
        writeRoute('compare', { codes: codes.value.join(','), section: section.value });
        await nextTick();
        draw();
      } catch (e) { if (actual()) error.value = e.message; } finally { if (actual()) busy.value = false; }
    }
    function add() {
      const free = slots.value.indexOf(null);
      if (!adding.value || free < 0) return;
      slots.value = slots.value.map((c, i) => (i === free ? adding.value : c));
      adding.value = '';
      load();
    }
    function remove(code) { slots.value = slots.value.map((c) => (c === code ? null : c)); load(); }

    const items = computed(() => slots.value.map((code, slot) => ({ slot, ...data.value?.items?.find((r) => r.code === code) })).filter((r) => r.code));
    const typical = computed(() => data.value?.typical);
    const others = computed(() => (data.value?.territories || []).filter((t) => !codes.value.includes(t.code)));
    const sectionName = computed(() => {
      const s = data.value?.sections?.find((x) => x.okved_row_no === data.value.section);
      return s ? `${s.okved_section}. ${s.name}` : '';
    });
    const growth = (r) => (r.dpo_prev_28d ? r.dpo_28d / r.dpo_prev_28d - 1 : null);
    const palette = () => { const css = getComputedStyle(document.documentElement); return [1, 2, 3, 4].map((n) => css.getPropertyValue(`--series-${n}`).trim()); };
    // «Республика Карелия» → «Карелия», «Ростовская область» → «Ростовская обл.»: подпись у линии короткая
    const short = (name) => name.replace(/^Республика /, '').replace(/ Республика$/, '').replace(/ автономная область$/, ' АО').replace(/ область$/, ' обл.').replace(/ автономный округ( – Югра)?$/, ' АО');

    function draw() {
      const d = data.value;
      if (!d?.ready) return;
      const c = themeColors();
      const ax = axisStyle(c);
      const color = palette();
      const share = (v) => (v === null || v === undefined ? null : +(v * 100).toFixed(2));
      const narrow = weeklyEl.value.clientWidth < 620;
      const line = (name, values, style, extra = {}) => ({ name, type: 'line', data: values.map((v, i) => [d.weeks[i], share(v)]), symbolSize: 5, showSymbol: false,
        lineStyle: { width: 2, ...style }, itemStyle: { color: style.color },
        endLabel: { show: !narrow, formatter: name, color: c.text, fontSize: 12 }, labelLayout: { moveOverlap: 'shiftY' }, ...extra });
      const startDay = d.state.collection_start_day;
      const restored = startDay && d.weeks[0] < startDay
        ? { markArea: { silent: true, itemStyle: { color: c.muted, opacity: 0.13 }, label: { color: c.muted, position: 'insideTop' },
            data: [[{ name: 'неполные данные', xAxis: 'min' }, { xAxis: startDay }]] } } : {};
      drawWeekly({
        animation: false, grid: { left: 44, right: narrow ? 16 : 150, top: 40, bottom: 28 },
        legend: { top: 0, type: 'scroll', textStyle: { color: c.text }, pageTextStyle: { color: c.muted } },
        tooltip: { trigger: 'axis', formatter: (points) => {
          const from = new Date(points[0].value[0]);
          return [`с ${formatDate(points[0].value[0])} по ${axisDay(from.getTime() + 6 * 864e5)}`,
            ...points.map((p) => `${p.marker}${p.seriesName} ${p.value[1] === null ? '–' : num(p.value[1], 1) + ' %'}`)].join('<br>');
        } },
        xAxis: { type: 'time', ...ax, splitLine: { show: false }, axisLabel: { color: c.muted, formatter: axisDay } },
        yAxis: { type: 'value', name: '%', ...ax },
        series: [line('Типичный субъект', d.typical.weekly, { color: c.muted, type: 'dashed' }, restored),
          ...items.value.map((r) => line(short(r.name), r.weekly, { color: color[r.slot] }))],
      });
      const kinds = [...d.requirements].reverse();
      const bar = (name, shares, fill) => ({ name, type: 'bar', barMaxWidth: 14, barGap: '15%', itemStyle: { color: fill, borderRadius: [0, 3, 3, 0] },
        data: kinds.map((k) => share(shares?.[k.code])), label: { show: true, position: 'right', color: c.muted, fontSize: 11, formatter: (p) => (p.value === null ? '' : `${num(p.value, 0)} %`) } });
      drawKinds({
        animation: false, grid: { left: 16, right: 44, top: 40, bottom: 8, containLabel: true },
        legend: { top: 0, type: 'scroll', textStyle: { color: c.text }, pageTextStyle: { color: c.muted } },
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v) => (v === null || v === undefined ? '–' : `${num(v, 1)} %`) },
        xAxis: { type: 'value', ...ax, axisLabel: { show: false }, splitLine: { show: false }, axisLine: { show: false } },
        yAxis: { type: 'category', ...ax, data: kinds.map((k) => k.name.replace(/ \(.*\)$/, '')), axisTick: { show: false },
                 axisLabel: { color: c.text, width: narrow ? 110 : 190, overflow: 'break' } },
        series: [...[...items.value].reverse().map((r) => bar(short(r.name), r.requirements, color[r.slot])), bar('Типичный субъект', d.typical.requirements, c.muted)].reverse(),
      });
    }

    onMounted(() => load(start));
    onThemeChange(draw);
    watch(section, (value, before) => { if (before && value !== data.value?.section) { store('dpo.subject.section', value); load(); } });
    return { MAX, data, error, busy, section, adding, others, codes, items, typical, sectionName, weeklyEl, kindsEl, add, remove, growth, short,
             num, percent, place, change, formatDate, coverageShort, coverageClass, adjShort, adjClass, adjInterval, adjTitle, ADJ_HELP };
  },
  template: `
    <section>
      <div class="section-head wrap">
        <h2>Сравнение субъектов</h2>
        <div class="filters compact" v-if="data && data.ready">
          <label>Добавить субъект<select v-model="adding" @change="add" :disabled="busy || codes.length >= MAX">
            <option value="">{{ codes.length >= MAX ? 'выбрано четыре' : 'выберите' }}</option>
            <option v-for="t in others" :key="t.code" :value="t.code">{{ t.name }}</option>
          </select></label>
          <label v-if="data.sections.length">Обеспеченность в разделе<select v-model.number="section" :disabled="busy">
            <option v-for="s in data.sections" :key="s.okved_row_no" :value="s.okved_row_no">{{ s.okved_section }}. {{ s.name }}</option>
          </select></label>
        </div>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
      <div v-if="data && !data.ready" class="card">Данных о вакансиях пока нет. Сравнение заполнится после загрузки «Работы России».</div>
      <template v-if="data && data.ready">
        <div class="table-wrap">
          <table class="compare">
            <thead><tr><th></th>
              <th v-for="r in items" :key="r.code"><span class="compare-name"><i :style="{ background: 'var(--series-' + (r.slot + 1) + ')' }"></i>
                <a href="#" @click.prevent="$emit('open', 'subject-dashboard', { territory: r.code, section })" title="Открыть предметный дашборд субъекта">{{ r.name }}</a>
                <button type="button" v-if="items.length > 1" @click="remove(r.code)" :aria-label="'Убрать: ' + r.name" title="Убрать из сравнения">×</button></span></th>
              <th>Типичный субъект<Help text="Медиана субъектов. У половины показатель больше, у половины меньше." /></th></tr></thead>
            <tbody>
              <tr><th>ДПО-вакансии за 28 дней</th>
                <td v-for="r in items" :key="r.code"><b>{{ num(r.dpo_28d) }}</b><div class="hint">{{ growth(r) === null ? 'за прошлые 28 дней не было' : change(growth(r)) + ' к прошлым 28 дням' }}</div>
                  <div class="hint" v-if="r.dpo_28d_rank">{{ place(r.dpo_28d_rank, r.dpo_28d_of) }}</div></td>
                <td>{{ num(typical.dpo_28d) }}</td></tr>
              <tr><th>Доля ДПО среди вакансий</th>
                <td v-for="r in items" :key="r.code"><b>{{ percent(r.dpo_share) }}</b><div class="hint">из {{ num(r.vacancies_28d) }} вакансий</div>
                  <div class="hint" v-if="r.dpo_share_rank">{{ place(r.dpo_share_rank, r.dpo_share_of) }}</div></td>
                <td>{{ percent(typical.dpo_share) }}</td></tr>
              <tr><th>Обучено за {{ data.state.training_year }} год, человек<Help text="Свод 1-ПК, повышение квалификации и переподготовка. Обучение учтено там, где находится учебная организация." /></th>
                <td v-for="r in items" :key="r.code"><b>{{ num(r.trained_total) }}</b>
                  <div class="hint" v-if="r.trained_total_rank">{{ place(r.trained_total_rank, r.trained_total_of) }}</div></td>
                <td>{{ num(typical.trained_total) }}</td></tr>
              <tr><th>Обеспеченность<Help :text="'Обученных на одну ДПО-вакансию относительно типичного субъекта. Раздел ' + sectionName + '.'" /></th>
                <td v-for="r in items" :key="r.code"><b :class="coverageClass(r.coverage_zero ? -99 : r.coverage_log2)">{{ coverageShort(r) }}</b>
                  <div class="hint" v-if="r.rank_in_section">{{ place(r.rank_in_section, r.regions_in_section) }}</div></td>
                <td>×1</td></tr>
              <tr v-if="data.adjusted"><th>С поправкой на охват портала<Help :text="ADJ_HELP" /></th>
                <td v-for="r in items" :key="r.code" :title="adjTitle(r)"><b :class="adjClass(r)">{{ adjShort(r) }}</b>
                  <div class="hint" v-if="adjInterval(r)">{{ adjInterval(r) }}</div>
                  <div class="hint" v-if="r.adj_rank">{{ place(r.adj_rank, r.adj_regions) }}</div></td>
                <td>×1</td></tr>
              <tr v-if="data.labour_period"><th>Безработица<Help :text="'Росстат, среднее за три месяца, период ' + formatDate(data.labour_period) + '.'" /></th>
                <td v-for="r in items" :key="r.code"><b>{{ r.unemployment === null ? '–' : num(r.unemployment, 1) + ' %' }}</b></td>
                <td>{{ typical.unemployment === null ? '–' : num(typical.unemployment, 1) + ' %' }}</td></tr>
              <tr><th>Кого ищут чаще с требованием ДПО<Help :text="'Доля профессии среди ДПО-вакансий субъекта за ' + data.days + ' дней.'" /></th>
                <td v-for="r in items" :key="r.code"><div v-for="p in r.professions" :key="p.profession">{{ p.profession }} <span class="hint nowrap">{{ percent(p.share, 0) }}</span></div>
                  <span v-if="!r.professions.length" class="muted">нет ДПО-вакансий</span></td>
                <td class="muted">–</td></tr>
            </tbody>
          </table>
        </div>
        <div class="card"><h3>Доля вакансий с требованием ДПО по неделям</h3><div ref="weeklyEl" class="chart"></div></div>
        <div class="card"><h3>Что требуют работодатели</h3>
          <p class="hint">Доля ДПО-вакансий с таким требованием за {{ data.days }} дней. Вакансия с несколькими требованиями учтена в каждом.</p>
          <div ref="kindsEl" class="chart compare-kinds"></div></div>
        <p class="hint">Вакансии по {{ formatDate(data.state.vacancies_last_complete_day) }}, 1-ПК за {{ data.state.training_year || '–' }} г. Щелчок по названию открывает дашборд субъекта.</p>
      </template>
    </section>`,
};
