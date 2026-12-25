// Предметный дашборд (аналитик) и операционный дашборд (инженер данных).
import { ref, reactive, computed, watch, onMounted, onUnmounted, nextTick } from '/static/vendor/vue.esm-browser.prod.js';
import { api, cronText, formatDateTime, formatMark, latest } from '/static/api.js';
import { withZone } from '/static/time.js';
import { themeColors, useChart, axisStyle, axisDay, num, percent, place, plural, change, gain, formatDate, monthYear, shortDate, bytes, hours } from '/static/charts.js';
import { initial, writeRoute } from '/static/route.js';
import { StatusBadge, formatDuration } from '/static/etl.js';
import { PkUploadDialog } from '/static/pk_upload.js';
import { Help, usePageParts } from '/static/ui.js';
import { onThemeChange } from '/static/theme.js';
import { ADJ_HELP, neighbours, placeIn, side, coverageText, coverageShort, coverageClass, adjShort, adjClass, adjTitle } from '/static/region_map.js';

const FORECAST_COLOR = '#d97706';
// Сокращения видов требований для оси графика
const REQUIREMENT_ABBR = {
  повышение_квалификации: 'ПК', переподготовка: 'ПП', сертификат_специалиста: 'СА', дпо: 'ДПО', медицинская_должность: 'МД',
  удостоверение: 'УП', группа_допуска: 'ЭБ', аттестация: 'НАКС', профобучение: 'ПО',
};
const SOURCE_COLORS = ['#1f6feb', '#2e7d32', '#8e44ad', '#d97706', '#0f9aa8', '#c62828'];

// Предметный дашборд
const sentence = (s) => s.charAt(0).toUpperCase() + s.slice(1);

// Краткие названия разделов ОКВЭД для подписей графиков, полные – в справке
const SECTION_SHORT = {
  A: 'Сельское хозяйство', B: 'Добыча ископаемых', C: 'Промышленность', D: 'Энергетика', E: 'Водоснабжение и отходы',
  F: 'Строительство', G: 'Торговля', H: 'Транспорт', I: 'Гостиницы и питание', J: 'ИТ и связь', K: 'Финансы и страхование',
  L: 'Недвижимость', M: 'Наука и проф. услуги', N: 'Административные услуги', O: 'Госуправление', P: 'Образование',
  Q: 'Здравоохранение и соцуслуги', R: 'Культура и спорт', S: 'Прочие услуги',
};

// Доли в процентах, сверху разделы, где спрос больше обучения. Разделы, где обе доли меньше 1 %, складываются в одну строку
function structureRows(alignment) {
  const all = alignment.filter((r) => r.trained || r.dpo_vacancies)
    .map((r) => ({ section: r.okved_section, name: sentence(r.name), label: SECTION_SHORT[r.okved_section] || r.okved_section,
                   demand: (r.demand_share || 0) * 100, training: (r.training_share || 0) * 100,
                   dpo_vacancies: r.dpo_vacancies || 0, trained: r.trained || 0 }));
  const small = all.filter((r) => r.demand < 1 && r.training < 1);
  if (small.length < 2) return all.sort((a, b) => (b.demand - b.training) - (a.demand - a.training));
  const total = (key) => small.reduce((s, r) => s + r[key], 0);
  const rest = { section: '', name: `Остальные разделы: ${small.map((r) => r.label).join(', ')}`, label: `Остальные (${small.length})`,
                 demand: total('demand'), training: total('training'), dpo_vacancies: total('dpo_vacancies'), trained: total('trained') };
  return [...all.filter((r) => !small.includes(r)).sort((a, b) => (b.demand - b.training) - (a.demand - a.training)), rest];
}

export const SubjectDashboardTab = {
  components: { Help },
  emits: ['open'],
  setup() {
    const TAB = 'subject-dashboard';
    const territory = ref(initial(TAB, 'territory', 'dpo.subject.territory', 'RU'));
    const weeks = ref([12, 26, 52].find((w) => String(w) === initial(TAB, 'weeks', null, '26')) || 26);
    const data = ref(null);
    const error = ref('');
    const busy = ref(false);
    const ratingLevel = ref('region');
    const sort = reactive({ key: 'dpo_28d', desc: true });
    const section = ref(Number(initial(TAB, 'section', 'dpo.subject.section', '')) || null);
    const breakdownDays = ref(90);
    const profFeature = ref('dpo');
    const trendEl = ref(null);
    const okvedEl = ref(null);
    const coverageEl = ref(null);
    const requirementsEl = ref(null);
    const drawTrend = useChart(trendEl);
    const drawOkved = useChart(okvedEl);
    const drawCoverage = useChart(coverageEl);
    const drawRequirements = useChart(requirementsEl);

    const begin = latest();
    async function load() {
      const actual = begin();
      error.value = ''; busy.value = true;
      try {
        const sectionParam = section.value ? `&section=${section.value}` : '';
        const answer = await api('GET', `/api/dashboards/subject?territory=${encodeURIComponent(territory.value)}&weeks=${weeks.value}`
          + `${sectionParam}&breakdown_days=${breakdownDays.value}`);
        if (!actual()) return;
        data.value = answer;
        section.value = data.value.section ?? null;
        writeRoute(TAB, { territory: territory.value, weeks: weeks.value === 26 ? null : weeks.value, section: section.value });
        try {
          localStorage.setItem('dpo.subject.territory', territory.value);
          if (section.value) localStorage.setItem('dpo.subject.section', String(section.value));
        } catch { /* недоступно */ }
        await nextTick();
        draw();
      } catch (e) {
        if (!actual()) return;
        if (e.status === 404 && territory.value !== 'RU') { territory.value = 'RU'; return load(); }
        error.value = e.message;
      } finally { if (actual()) busy.value = false; }
    }
    // Недели до начала ежедневного сбора собраны из среза портала, где закрытых вакансий уже нет
    const restoredTo = computed(() => {
      const d = data.value;
      const start = d?.state?.collection_start_day;
      return start && d.weekly?.length && d.weekly[0].week_start < start ? start : null;
    });
    const stale = computed(() => (data.value?.lag_days ?? 0) >= 4);
    function select(code) { territory.value = code; window.scrollTo({ top: 0, behavior: 'smooth' }); load(); }

    function draw() {
      const d = data.value;
      if (!d?.ready) return;
      const c = themeColors();
      const ax = axisStyle(c);
      const facts = d.weekly.map(w => [w.week_start, w.dpo_vacancies]);
      const series = [
        { name: 'ДПО-вакансии за неделю', type: 'bar', data: facts, itemStyle: { color: c.accent }, barMaxWidth: 26 },
        { name: 'из них переразмещения', type: 'line', symbol: 'none', data: d.weekly.map(w => [w.week_start, w.dpo_reposts]),
          lineStyle: { width: 1.5, type: 'dashed', color: c.accent }, itemStyle: { color: c.accent } },
        { name: 'Профобучение и допуски', type: 'bar', data: d.weekly.map(w => [w.week_start, w.training_vacancies]),
          itemStyle: { color: c.training, opacity: 0.75 }, barMaxWidth: 26 },
        { name: 'Доля ДПО, %', type: 'line', yAxisIndex: 1, symbol: 'none', data: d.weekly.map(w => [w.week_start, w.dpo_share === null ? null : w.dpo_share * 100]),
          lineStyle: { width: 2, color: c.ok }, itemStyle: { color: c.ok } },
      ];
      if (d.forecast?.weeks.length) {
        series.push({ name: 'Прогноз', type: 'bar', data: d.forecast.weeks.map(w => [w.week_start, Math.round(w.dpo_vacancies)]),
          itemStyle: { color: FORECAST_COLOR, opacity: 0.6 }, barMaxWidth: 26 });
      }
      if (restoredTo.value) {
        series[0].markArea = { silent: true, itemStyle: { color: c.muted, opacity: 0.13 }, label: { color: c.muted, position: 'insideTop' },
          data: [[{ name: 'неполные данные', xAxis: 'min' }, { xAxis: restoredTo.value }]] };
      }
      drawTrend({
        animation: false,
        grid: { left: 56, right: 48, top: 64, bottom: 36 },
        legend: { top: 0, type: 'scroll', textStyle: { color: c.text }, pageTextStyle: { color: c.muted }, selected: { 'Профобучение и допуски': false } },
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
          formatter: (items) => {
            const start = items[0].value[0];
            const end = new Date(new Date(start).getTime() + 6 * 864e5).toISOString().slice(0, 10);
            return [`${formatDate(start)} – ${formatDate(end)}`, ...items.filter(i => i.value[1] !== null && i.value[1] !== undefined)
              .map(i => `${i.marker}${i.seriesName} ${num(i.value[1], i.seriesName.includes('%') ? 1 : 0)}`)].join('<br>');
          } },
        xAxis: { type: 'time', ...ax, splitLine: { show: false }, axisLabel: { color: c.muted, formatter: axisDay } },
        yAxis: [{ type: 'value', name: 'вакансий в неделю', ...ax, nameTextStyle: { color: c.muted, align: 'left', padding: [0, 0, 0, -48] } }, { type: 'value', name: '%', ...ax, splitLine: { show: false } }],
        series,
      });

      const req = [...d.breakdown.requirements].reverse();
      const featureTotal = (f) => f === 'dpo' ? d.breakdown.totals.dpo : d.breakdown.totals.training;
      drawRequirements({
        animation: false,
        grid: { left: 8, right: 64, top: 8, bottom: 8, containLabel: true },
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
          formatter: (items) => {
            const r = req[items[0].dataIndex];
            const total = featureTotal(r.feature);
            return `<b>${r.name}</b><br>${num(r.vacancies)} вакансий`
              + (total ? `, это ${percent(r.vacancies / total)} вакансий с требованием ${r.feature === 'dpo' ? 'ДПО' : 'профобучения или допуска'}` : '');
          } },
        xAxis: { type: 'value', ...ax, minInterval: 1, axisLabel: { show: false } },
        yAxis: { type: 'category', ...ax, splitLine: { show: false },
          axisLabel: { color: c.muted, fontWeight: 600 }, data: req.map(r => REQUIREMENT_ABBR[r.code] || r.code) },
        series: [{ type: 'bar', barMaxWidth: 20,
          data: req.map(r => ({ value: r.vacancies, itemStyle: { color: r.feature === 'dpo' ? c.accent : c.training } })),
          label: { show: true, position: 'right', color: c.text, formatter: (p) => num(p.value) } }],
      });

      // «Гантель»: две точки раздела соединены, длина линии – разрыв долей
      const rows = structureRows(d.alignment);
      const pp = (v) => { const n = Number(v.toFixed(1)); return `${n > 0 ? '+' : n < 0 ? '−' : ''}${num(Math.abs(n), 1)}`; };
      const short = window.innerWidth < 700;
      const dot = (key, name, color) => ({ name, type: 'scatter', symbolSize: 13, z: 3, cursor: 'default',
        itemStyle: { color, borderColor: c.surface, borderWidth: 2 }, data: rows.map((r, i) => [r[key], i]) });
      drawOkved({
        animation: false,
        grid: { left: 24, right: short ? 48 : 90, top: 40, bottom: 8, containLabel: true },
        legend: { top: 0, left: 0, textStyle: { color: c.text }, data: ['Спрос на ДПО', 'Обучение (1-ПК)'], selectedMode: false },
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow', shadowStyle: { color: c.muted, opacity: 0.12 } }, confine: true,
          formatter: (items) => {
            const r = rows[items.find((x) => x.seriesType === 'scatter').data[1]];
            return `<b>${r.section ? r.section + '. ' : ''}${r.name}</b><br>Спрос ${num(r.demand, 1)} % (${num(r.dpo_vacancies)} ДПО-вакансий)<br>`
              + `Обучение ${num(r.training, 1)} % (${num(r.trained)} чел.)<br>Разрыв ${pp(r.demand - r.training)} п.п.`;
          } },
        xAxis: { type: 'value', min: 0, ...ax, axisLabel: { color: c.muted, formatter: (v) => `${num(v, 1)} %` } },
        yAxis: [
          { type: 'category', inverse: true, ...ax, splitLine: { show: false }, axisTick: { show: false }, axisLine: { show: false },
            axisLabel: { color: c.text, fontSize: 13, interval: 0 }, data: rows.map((r) => short && r.section ? r.section : r.label) },
          { type: 'category', inverse: true, position: 'right', axisTick: { show: false }, axisLine: { show: false }, splitLine: { show: false },
            axisLabel: { color: c.muted, interval: 0 }, data: rows.map((r) => pp(r.demand - r.training) + (short ? '' : ' п.п.')) },
        ],
        series: [
          { type: 'custom', silent: true, z: 2, data: rows.map((r, i) => [i, r.demand, r.training]),
            encode: { x: [1, 2], y: 0 },
            renderItem: (_, a2) => {
              const [x1, y] = a2.coord([a2.value(1), a2.value(0)]);
              const [x2] = a2.coord([a2.value(2), a2.value(0)]);
              return { type: 'line', shape: { x1, y1: y, x2, y2: y }, style: { stroke: c.muted, lineWidth: 3, opacity: 0.45 } };
            } },
          dot('demand', 'Спрос на ДПО', c.accent),
          dot('training', 'Обучение (1-ПК)', '#d97706'),
        ],
      });

      // Обеспеченность в log2 отношения к типичному субъекту, без обученных – полоса на левой границе
      const cov = [...(d.coverage || [])].reverse();
      // График в скрытом контейнере получил бы нулевую ширину
      if (!cov.length) return;
      // запас слева для подписи самой длинной полосы
      const floor = Math.min(-3, ...cov.filter(r => r.log2_ratio !== null).map(r => Math.floor(r.log2_ratio) - 1));
      const coverageChart = drawCoverage({
        animation: false,
        grid: { left: 24, right: 48, top: 8, bottom: 8, containLabel: true },  // справа место подписи полосы до края шкалы
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
          formatter: (items) => {
            const r = cov[items[0].dataIndex];
            return `<b>${r.okved_section}. ${r.name}</b><br>${coverageText(r.log2_ratio, r.trained === 0)}<br>`
              + `Обученных на ДПО-вакансию ${num(r.trained_per_vacancy, 1)}, у типичного субъекта ${num(r.base_per_vacancy, 1)}<br>`
              + `${num(r.trained)} обученных, ${num(r.dpo_vacancies)} ДПО-вакансий`
              + (r.rank_in_section ? `<br>${place(r.rank_in_section, r.regions_in_section)}` : '')
              + (r.adj_log2 !== null ? `<br>С поправкой на охват портала ${adjShort(r)}, ${place(r.adj_rank, r.adj_regions)}` : '');
          } },
        xAxis: { type: 'value', min: floor, max: (v) => Math.max(3, Math.ceil(v.max)), interval: 1, ...ax,
          axisLabel: { color: c.muted, formatter: (v) => v === 0 ? '×1' : v > 0 ? `×${2 ** v}` : `÷${2 ** -v}` } },
        yAxis: { type: 'category', ...ax, splitLine: { show: false },
          data: cov.map(r => SECTION_SHORT[r.okved_section] || r.okved_section) },
        series: [{ name: 'Обеспеченность', type: 'bar', barMaxWidth: 22,
          data: cov.map(r => ({ value: r.log2_ratio === null ? floor : +r.log2_ratio.toFixed(3),
            itemStyle: { color: r.log2_ratio === null ? c.danger : [c.danger, c.muted, c.more][side(r.log2_ratio) + 1] },
            label: { show: true, position: r.log2_ratio !== null && r.log2_ratio >= 0 ? 'right' : 'left', color: c.text,
                     formatter: () => r.trained === 0 ? 'нет обученных' : `×${num(2 ** r.log2_ratio, r.log2_ratio < -3.3 ? 2 : 1)}` } })) }],
      });
      coverageChart?.resize();
    }

    const mainCoverage = computed(() => data.value?.coverage?.[0] || null);
    // Подробности карточки «Обеспеченность обучением», на самой карточке только число
    const coverageHelp = computed(() => {
      const r = mainCoverage.value;
      const lines = ['Число обученных по 1-ПК на одну ДПО-вакансию, делённое на то же число у типичного субъекта (медианы). Берётся раздел ОКВЭД с наибольшим спросом.',
        'Обучение учтено там, где находится учебная организация. Низкое значение говорит о малом объёме местного обучения. Нехватку обученных работников оно не доказывает, они могли учиться в другом регионе.'];
      if (r) {
        lines.push(`Раздел ${r.okved_section}. ${sentence(r.name)}`);
        lines.push(`Обучения ${coverageText(r.log2_ratio, r.trained === 0)}` + (r.rank_in_section ? `, ${place(r.rank_in_section, r.regions_in_section)}.` : '.'));
        if (r.adj_log2 !== null) lines.push(`С поправкой на охват портала ${adjShort(r)}, ${place(r.adj_rank, r.adj_regions)}. ${sentence(adjTitle(r))}.`);
      }
      return lines.join('\n\n');
    });
    const professions = computed(() => {
      const b = data.value?.breakdown;
      if (!b) return null;
      const p = b.professions[profFeature.value];
      const total = profFeature.value === 'dpo' ? b.totals.dpo : b.totals.training;
      const max = Math.max(1, ...p.top.map(r => r.vacancies));
      return { ...p, total, rows: p.top.map(r => ({ ...r, share: total ? r.vacancies / total : null, width: 100 * r.vacancies / max })) };
    });
    function setBreakdownDays(days) { breakdownDays.value = days; load(); }
    // Расшифровка букв разделов на графике обеспеченности
    const coverageLegend = computed(() => '\n\n' + [...(data.value?.coverage || [])]
      .sort((a, b) => a.okved_section.localeCompare(b.okved_section)).map(r => `${r.okved_section} – ${sentence(r.name)}`).join('\n'));
    const okvedHelp = computed(() => 'Полные названия разделов ОКВЭД\n\n' + [...(data.value?.alignment || [])]
      .filter(r => r.trained || r.dpo_vacancies).sort((a, b) => a.okved_section.localeCompare(b.okved_section))
      .map(r => `${r.okved_section} – ${sentence(r.name)}`).join('\n'));
    const mainRequirement = computed(() => {
      const b = data.value?.breakdown;
      const top = b ? [...b.requirements].filter(r => r.feature === 'dpo').sort((x, y) => y.vacancies - x.vacancies)[0] : null;
      return top && top.vacancies && b.totals.dpo ? { ...top, share: top.vacancies / b.totals.dpo } : null;
    });
    const topProfession = computed(() => {
      const b = data.value?.breakdown;
      const top = b?.professions.dpo.top[0];
      return top && b.totals.dpo ? { ...top, share: top.vacancies / b.totals.dpo } : null;
    });
    const sectionName = computed(() => {
      const s = data.value?.sections?.find(x => x.okved_row_no === data.value.section);
      return s ? `${s.okved_section}. ${s.name}` : '';
    });
    const sectionLetter = computed(() => sectionName.value.split('.')[0]);

    // Страница длинная: строка с территорией и разделами закреплена вверху
    const PARTS = [['part-kpi', 'Показатели'], ['part-trend', 'Динамика'], ['part-needs', 'Требования'],
                   ['part-salary', 'Зарплаты'], ['part-rating', 'Территории'], ['part-gap', 'Отрасли']];
    const { part, goTo } = usePageParts(PARTS.map(([id]) => id));
    const find = ref('');
    const rating = computed(() => {
      if (!data.value?.ready) return [];
      const wanted = find.value.trim().toLowerCase().replace(/ё/g, 'е');
      const rows = (ratingLevel.value === 'region' ? data.value.regions : data.value.districts)
        .filter(r => !wanted || r.name.toLowerCase().replace(/ё/g, 'е').includes(wanted));
      const k = sort.key;
      return [...rows].map(r => ({ ...r, change_28d: r.dpo_prev_28d ? (r.dpo_28d - r.dpo_prev_28d) / r.dpo_prev_28d : null,
                                   coverage_sort: r.coverage_zero ? -99 : r.coverage_log2, adj_sort: r.adj_zero ? -99 : r.adj_log2 }))
        .sort((a, b) => {
          const x = a[k]; const y = b[k];
          if (x === null || x === undefined) return 1;
          if (y === null || y === undefined) return -1;
          const res = typeof x === 'string' ? x.localeCompare(y, 'ru') : x - y;
          return sort.desc ? -res : res;
        });
    });
    // Обеспеченность сортируется по возрастанию, сначала дефицит обучения
    function sortBy(key) { if (sort.key === key) sort.desc = !sort.desc; else { sort.key = key; sort.desc = key !== 'name'; } }
    const arrow = (key) => sort.key === key ? (sort.desc ? ' ↓' : ' ↑') : '';
    const deltaClass = (v) => v === null || v === undefined ? '' : v > 0 ? 'up' : v < 0 ? 'down' : '';

    // Края списка, профессии с наибольшей и наименьшей надбавкой
    const premiumRows = computed(() => {
      const rows = data.value?.premium || [];
      return rows.length > 10 ? [...rows.slice(0, 6), ...rows.slice(-4)] : rows;
    });

    const reportUrl = computed(() => `/api/dashboards/report?territory=${territory.value}&weeks=${weeks.value}`
                                     + `&breakdown_days=${breakdownDays.value}`
                                     + (data.value?.section ? `&section=${data.value.section}` : ''));
    const print = () => window.print();

    watch(ratingLevel, () => { sort.key = 'dpo_28d'; sort.desc = true; });
    onMounted(load);
    onThemeChange(draw);
    return { territory, weeks, section, data, error, busy, load, select, restoredTo, stale, place, plural, neighbours, sectionLetter, find, PARTS, part, goTo, monthYear, ratingLevel, rating, sortBy, arrow, sort, deltaClass,
             reportUrl, print, premiumRows,
             ADJ_HELP, placeIn, coverageText, coverageShort, coverageClass, adjShort, adjClass, adjTitle, mainCoverage, sectionName,
             breakdownDays, setBreakdownDays, profFeature, professions, mainRequirement, topProfession, REQUIREMENT_ABBR, okvedHelp, coverageHelp, coverageLegend, sentence,
             trendEl, okvedEl, coverageEl, requirementsEl, num, percent, change, gain, formatDate, formatDateTime };
  },
  template: `
    <section>
      <div class="section-head wrap">
        <h2>Спрос на ДПО<template v-if="data"> – {{ data.territory.name }}</template></h2>
        <div class="filters compact">
          <a v-if="data && data.ready" class="button" :href="reportUrl" download>Выгрузить в Excel</a>
          <button v-if="data && data.ready" @click="print">Версия для печати</button>
          <button v-if="data && data.ready && data.territory.kind === 'region'" @click="$emit('open', 'compare', { codes: neighbours(data.regions, territory), section })" title="Рядом с соседями по федеральному округу">Сравнить</button>
        </div>
      </div>
      <div class="page-bar">
        <label><span class="sr-only">Территория</span><select v-model="territory" @change="load" :disabled="busy" title="Территория">
          <option v-for="t in data?.territories || []" :key="t.code" :value="t.code">{{ t.kind === 'region' ? '– ' : '' }}{{ t.name }}</option>
        </select></label>
        <label><span class="sr-only">Период</span><select v-model.number="weeks" @change="load" :disabled="busy" title="Период графиков">
          <option :value="12">12 недель</option><option :value="26">26 недель</option><option :value="52">52 недели</option>
        </select></label>
        <nav v-if="data && data.ready" aria-label="Разделы страницы"><button v-for="[id, title] in PARTS" :key="id" type="button" :class="{ active: part === id }" @click="goTo(id)">{{ title }}</button></nav>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
      <div v-if="data && !data.ready" class="card">Данных о вакансиях пока нет. Дашборд заполнится после загрузки «Работы России» и пересчёта витрин.</div>

      <template v-if="data && data.ready">
        <p class="print-only hint">Графики за {{ weeks }} недель, вакансии по {{ formatDate(data.state.vacancies_last_complete_day) }}.</p>
        <p v-if="stale" class="card stale-note">Вакансии собраны по {{ formatDate(data.state.vacancies_last_complete_day) }}, {{ plural(data.lag_days, 'день', 'дня', 'дней') }} назад. Показатели за неделю и 28 дней заканчиваются этой датой. Обновление проверяет инженер данных.</p>
        <div class="kpi-groups" id="part-kpi">
          <section class="kpi-group wide"><h3>Спрос на ДПО</h3><div class="kpi-cards">
          <div class="kpi-card">
            <div class="kpi-title">ДПО-вакансии за неделю</div>
            <div class="kpi-value">{{ num(data.kpi.dpo_week) }}</div>
            <div class="kpi-sub"><span class="delta" :class="deltaClass(data.kpi.dpo_week_change)">{{ change(data.kpi.dpo_week_change) }}</span> к прошлой неделе</div>
            <div class="kpi-sub muted" v-if="data.kpi.dpo_week">из них переразмещено {{ percent(data.kpi.dpo_week_reposts / data.kpi.dpo_week) }}</div>
            <div class="kpi-sub muted">{{ formatDate(data.kpi.week_start) }} – {{ formatDate(data.kpi.week_end) }}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-title">ДПО-вакансии за 28 дней&nbsp;<Help text="Устойчивее недельного показателя. Место считается среди субъектов или округов по числу ДПО-вакансий." /></div>
            <div class="kpi-value">{{ num(data.kpi.dpo_28d) }}</div>
            <div class="kpi-sub"><span class="delta" :class="deltaClass(data.kpi.dpo_28d_change)">{{ change(data.kpi.dpo_28d_change) }}</span> к прошлым 28 дням</div>
            <div class="kpi-sub muted" v-if="data.kpi.dpo_28d_rank">{{ place(data.kpi.dpo_28d_rank, data.kpi.dpo_28d_peers) }} {{ data.territory.kind === 'region' ? 'субъектов' : 'округов' }}</div>
            <div class="kpi-sub muted" v-else>все субъекты</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-title">Доля вакансий с требованием ДПО</div>
            <div class="kpi-value">{{ percent(data.kpi.dpo_share_week) }}</div>
            <div class="kpi-sub muted">неделей ранее {{ percent(data.kpi.dpo_share_prev_week) }}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-title">Все новые вакансии за неделю&nbsp;<Help text="Все новые вакансии на портале, с требованием обучения и без него." /></div>
            <div class="kpi-value">{{ num(data.kpi.vacancies_week) }}</div>
            <div class="kpi-sub"><span class="delta" :class="deltaClass(data.kpi.vacancies_week_change)">{{ change(data.kpi.vacancies_week_change) }}</span> к прошлой неделе</div>
            <div class="kpi-sub muted">портал «Работа России»</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-title">Профобучение и допуски за неделю&nbsp;<Help text="Удостоверения рабочих профессий, группа по электробезопасности, аттестация НАКС и по промышленной безопасности. Вакансии, где требуется и ДПО, не учитываются." /></div>
            <div class="kpi-value">{{ num(data.kpi.training_week) }}</div>
            <div class="kpi-sub muted">{{ percent(data.kpi.training_share_week) }} вакансий, неделей ранее {{ num(data.kpi.training_prev_week) }}</div>
          </div>
          </div></section>
          <section class="kpi-group"><h3>Прогноз</h3><div class="kpi-cards">
          <div class="kpi-card">
            <div class="kpi-title">Прогноз на 7 дней</div>
            <template v-if="data.forecast">
              <div class="kpi-value forecast">{{ num(data.forecast.next_7) }}</div>
              <div class="kpi-sub" v-if="data.forecast.weeks.length">с {{ formatDate(data.forecast.weeks[0].week_start) }} по {{ formatDate(data.forecast.weeks[0].week_end) }}</div>
              <div class="kpi-sub muted">на 28 дней {{ num(data.forecast.next_28) }}</div>
              <div class="kpi-sub muted">{{ data.forecast.model_name }}, ошибка на 1–7 дн. {{ percent(data.forecast.wape_1_7, 0) }}</div>
            </template>
            <template v-else><div class="kpi-value muted">–</div><div class="kpi-sub muted">прогноз строится для РФ, округов и крупных субъектов</div></template>
          </div>
          <div class="kpi-card">
            <div class="kpi-title">Ошибка прогноза&nbsp;<Help text="На сколько процентов недельная сумма прогноза расходилась с фактом при проверке на истории (WAPE). Чем меньше, тем лучше. Ниже – выигрыш выбранной модели против базовой." /></div>
            <template v-if="data.forecast && data.forecast.wape_week !== null">
              <div class="kpi-value">{{ percent(data.forecast.wape_week, 0) }}</div>
              <div class="kpi-sub">в среднем за неделю</div>
              <div class="kpi-sub muted" v-if="data.forecast.skill_week !== null">
                <span class="delta words" :class="deltaClass(data.forecast.skill_week)">{{ gain(data.forecast.skill_week, ' базовой') }}</span></div>
            </template>
            <template v-else><div class="kpi-value muted">–</div><div class="kpi-sub muted">прогноз строится для РФ, округов и крупных субъектов</div></template>
          </div>
          </div></section>
          <section class="kpi-group"><h3>Обучение и рынок труда</h3><div class="kpi-cards">
          <div class="kpi-card">
            <div class="kpi-title">Обеспеченность обучением&nbsp;<Help :text="coverageHelp" /></div>
            <template v-if="mainCoverage">
              <div class="kpi-value" :class="coverageClass(mainCoverage.trained === 0 ? -99 : mainCoverage.log2_ratio)">{{ mainCoverage.trained === 0 ? '0' : '×' + num(2 ** mainCoverage.log2_ratio, 2) }}</div>
              <div class="kpi-sub">к типичному субъекту, раздел {{ mainCoverage.okved_section }}</div>
              <div class="kpi-sub muted" v-if="mainCoverage.adj_log2 !== null || mainCoverage.adj_zero">с поправкой на охват <b :class="adjClass(mainCoverage)">{{ adjShort(mainCoverage) }}</b><Help :text="ADJ_HELP" /></div>
            </template>
            <template v-else-if="data.territory.kind === 'country' && data.adjusted?.significant">
              <div class="kpi-value">{{ data.adjusted.significant.below + data.adjusted.significant.above }} из {{ data.adjusted.significant.regions }}</div>
              <div class="kpi-sub">субъектов отличаются от типичного</div>
              <div class="kpi-sub muted">ниже {{ data.adjusted.significant.below }}, выше {{ data.adjusted.significant.above }}, раздел {{ sectionLetter }}</div>
            </template>
            <template v-else>
              <div class="kpi-value muted">–</div>
              <div class="kpi-sub muted">Мало ДПО-вакансий или нет данных 1-ПК</div>
            </template>
          </div>
          <div class="kpi-card" v-if="data.labour.latest">
            <div class="kpi-title">Уровень безработицы (Росстат)</div>
            <div class="kpi-value">{{ num(data.labour.latest.value, 1) }} %</div>
            <div class="kpi-sub" v-if="data.labour.latest.previous !== null">
              <span class="delta" :class="deltaClass(data.labour.latest.previous - data.labour.latest.value)">{{ (data.labour.latest.value - data.labour.latest.previous > 0 ? '+' : '') + num(data.labour.latest.value - data.labour.latest.previous, 1) }} п.п.</span> к прошлому месяцу
            </div>
            <div class="kpi-sub muted">{{ monthYear(data.labour.latest.period) }}<template v-if="data.labour.forecast">, прогноз {{ num(data.labour.forecast.yhat, 1) }} % на {{ monthYear(data.labour.forecast.day) }}</template></div>
          </div>
          </div></section>
          <section class="kpi-group"><h3>Чего ждут работодатели</h3><div class="kpi-cards">
          <div class="kpi-card">
            <div class="kpi-title">Главный вид требования&nbsp;<Help text="Самое частое требование среди ДПО-вакансий за период блока «Что требуют работодатели». Вакансия с несколькими требованиями учитывается по каждому." /></div>
            <template v-if="mainRequirement">
              <div class="kpi-value">{{ percent(mainRequirement.share, 0) }}</div>
              <div class="kpi-sub">{{ mainRequirement.name }}</div>
              <div class="kpi-sub muted">{{ num(mainRequirement.vacancies) }} ДПО-вакансий за {{ data.breakdown.days }} дней</div>
            </template>
            <template v-else><div class="kpi-value muted">–</div><div class="kpi-sub muted">нет ДПО-вакансий за период</div></template>
          </div>
          <div class="kpi-card">
            <div class="kpi-title">Востребованная профессия&nbsp;<Help text="Профессия с наибольшим числом ДПО-вакансий за период блока «Что требуют работодатели»." /></div>
            <template v-if="topProfession">
              <div class="kpi-value">{{ percent(topProfession.share, 1) }}</div>
              <div class="kpi-sub">{{ topProfession.profession }}</div>
              <div class="kpi-sub muted">{{ num(topProfession.vacancies) }} ДПО-вакансий за {{ data.breakdown.days }} дней</div>
            </template>
            <template v-else><div class="kpi-value muted">–</div><div class="kpi-sub muted">нет ДПО-вакансий за период</div></template>
          </div>
          </div></section>
        </div>

        <div class="card" id="part-trend">
          <h3>Новые вакансии с требованием ДПО по неделям</h3>
          <div ref="trendEl" class="chart"></div>
          <p class="hint">Недели по {{ formatDate(data.state.vacancies_last_complete_day) }}.<template v-if="data.forecast"> Прогноз от {{ formatDateTime(data.forecast.finished_at) }}.</template><Help text="Неделя равна 7 дням, последняя заканчивается последним полным днём публикаций. Прогноз показан по выбранной модели, подробности на вкладке «Прогноз»." /><template v-if="restoredTo"> Серым отмечены недели до {{ formatDate(restoredTo) }}, когда ежедневного сбора ещё не было.<Help text="Вакансии этих недель взяты из среза портала. Те, что закрылись до среза, в него не попали, поэтому чем дальше в прошлое, тем сильнее занижены столбцы." /></template></p>
        </div>

        <div class="section-head wrap" id="part-needs">
          <h3>Что требуют работодатели</h3>
          <div class="segmented">
            <button v-for="d in [28, 90, 365]" :key="d" :class="{ active: breakdownDays === d }" :disabled="busy" @click="setBreakdownDays(d)">{{ d }} дней</button>
          </div>
        </div>
        <div class="dash-grid">
          <div class="card">
            <h3>Виды требований</h3>
            <div ref="requirementsEl" class="chart"></div>
            <ul class="abbr-list">
              <li v-for="r in data.breakdown.requirements" :key="r.code"><b :class="r.feature">{{ REQUIREMENT_ABBR[r.code] }}</b> – {{ r.name }}</li>
            </ul>
            <p class="hint chart-note">С {{ formatDate(data.breakdown.from) }} по {{ formatDate(data.breakdown.to) }}: ДПО {{ num(data.breakdown.totals.dpo) }} ({{ percent(data.breakdown.totals.vacancies ? data.breakdown.totals.dpo / data.breakdown.totals.vacancies : null) }}), профобучение {{ num(data.breakdown.totals.training) }}.<Help text="Синим отмечено ДПО, фиолетовым профобучение и допуски. Вакансия с несколькими требованиями учитывается по каждому." /><template v-if="data.rules_quality"> Точность признака ДПО {{ percent(data.rules_quality.precision) }}.<Help :text="'Признак ДПО проверен вручную на ' + data.rules_quality.labelled + ' вакансиях, словарь версии ' + data.rules_quality.version + '. Точность ' + percent(data.rules_quality.precision) + ' (' + data.rules_quality.precision_ci.map(v => percent(v)).join(' – ') + '), полнота ' + percent(data.rules_quality.recall) + ' (' + data.rules_quality.recall_ci.map(v => percent(v)).join(' – ') + '). Профобучение и допуски определяются хуже, словарь находит ' + percent(data.rules_quality.training_recall) + ' таких вакансий.'" /></template></p>
          </div>
          <div class="card">
            <div class="section-head"><h3>Профессии<span class="print-only hint">{{ profFeature === 'dpo' ? 'Вакансии с требованием ДПО' : 'Вакансии с требованием профобучения или допуска' }}</span></h3>
              <div class="segmented">
                <button :class="{ active: profFeature === 'dpo' }" @click="profFeature = 'dpo'">ДПО</button>
                <button :class="{ active: profFeature === 'training' }" @click="profFeature = 'training'">Профобучение и допуски</button>
              </div>
            </div>
            <div class="table-scroll" v-if="professions && professions.rows.length">
              <table class="compact professions">
                <thead><tr><th>Профессия</th><th class="num">Вакансий</th><th class="num">Доля</th></tr></thead>
                <tbody>
                  <tr v-for="r in professions.rows" :key="r.profession">
                    <td><div class="bar-cell" :class="profFeature" :style="{ width: r.width + '%' }"></div><span>{{ r.profession }}</span></td>
                    <td class="num">{{ num(r.vacancies) }}</td>
                    <td class="num">{{ percent(r.share) }}</td>
                  </tr>
                  <tr v-if="professions.other" class="muted">
                    <td>Остальные ({{ num(professions.distinct - professions.rows.length) }} профессий)</td>
                    <td class="num">{{ num(professions.other) }}</td>
                    <td class="num">{{ percent(professions.total ? professions.other / professions.total : null) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p class="hint" v-else>Нет вакансий с таким требованием за период.</p>
            <p class="hint chart-note">Доля от вакансий с этим требованием на территории.<Help text="Профессия берётся из типовой должности портала. Если она не указана, используется название вакансии без разряда, ставки и уточнений в скобках." /></p>
          </div>
        </div>

        <div class="dash-grid" id="part-salary">
          <div class="card">
            <h3>Надбавка к зарплате за требование ДПО</h3>
            <div class="table-scroll" v-if="premiumRows.length">
              <table class="compact">
                <thead><tr><th>Профессия</th><th class="num">С ДПО</th><th class="num">Без требований</th><th class="num">Разница</th></tr></thead>
                <tbody>
                  <tr v-for="r in premiumRows" :key="r.profession">
                    <td><span>{{ r.profession }}</span><div class="hint">вакансий {{ num(r.vacancies_dpo) }} и {{ num(r.vacancies_base) }}</div></td>
                    <td class="num">{{ num(r.median_dpo) }}</td>
                    <td class="num">{{ num(r.median_base) }}</td>
                    <td class="num"><span class="delta" :class="deltaClass(r.premium)">{{ change(r.premium) }}</span></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p class="hint" v-else>Для территории нет профессий, где за год набралось хотя бы по 10 вакансий с требованием ДПО и без требований обучения.</p>
            <p class="hint chart-note" v-if="premiumRows.length">Медианы зарплат одной профессии с ДПО и без требований.<Help text="Зарплата берётся как середина вилки. Показаны профессии с наибольшей и наименьшей разницей, в каждой группе не менее 10 вакансий за год. Сравнение описательное. Оно не доказывает, что надбавку даёт само обучение. Работодатели, требующие ДПО, отличаются и другим." /></p>
          </div>
          <div class="card">
            <h3>Сигналы об аномалиях спроса</h3>
            <div class="table-scroll" v-if="data.anomalies.items.length">
              <table class="compact">
                <thead><tr><th>День</th><th class="num">Факт</th><th class="num">Ожидалось</th><th class="num">Отклонение</th></tr></thead>
                <tbody>
                  <tr v-for="a in data.anomalies.items" :key="a.day">
                    <td class="nowrap">{{ formatDate(a.day) }}<div class="hint">{{ a.direction === 'above' ? 'выше интервала' : 'ниже интервала' }}</div></td>
                    <td class="num">{{ num(a.actual) }}</td>
                    <td class="num">{{ num(Math.round(a.yhat)) }}<div class="hint">{{ num(Math.round(a.yhat_lower)) }} – {{ num(Math.round(a.yhat_upper)) }}</div></td>
                    <td class="num"><span class="delta" :class="deltaClass(a.deviation)">{{ change(a.deviation) }}</span></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p class="hint" v-else-if="data.anomalies.checked_days">За последние {{ data.anomalies.checked_days }} рабочих дней спрос не выходил за интервал прогноза.</p>
            <p class="hint" v-else>Сравнивать пока не с чем. Сигналы появятся, когда прогноз будет построен и пройдёт хотя бы один день после него.</p>
            <p class="hint chart-note" v-if="data.anomalies.checked_days">Проверено рабочих дней {{ data.anomalies.checked_days }}, вне интервала {{ data.anomalies.items.length }}.<Help text="Факт каждого рабочего дня сравнивается с интервалом прогноза, построенного до этого дня. Выходные и праздники не проверяются, вакансий в них почти нет. День вне интервала означает повод разобраться (крупный работодатель, кампания найма, сбой загрузки), а не ошибку системы." /></p>
          </div>
        </div>

        <div id="part-rating" :class="{ 'dash-grid': data.territory.kind !== 'country' }">
          <div class="card fill" v-show="data.territory.kind !== 'country'">
            <h3>Обеспеченность обучением по разделам ОКВЭД</h3>
            <div v-show="data.coverage.length" ref="coverageEl" class="chart"></div>
            <p class="hint chart-note" v-if="data.coverage.length">Обученные на одну ДПО-вакансию, ×1 у типичного субъекта.<Help :text="'Число обученных по 1-ПК на одну ДПО-вакансию сравнивается с типичным субъектом (медианой субъектов) в том же разделе. ÷2 означает вдвое меньше. Учитываются разделы, где за год не менее ' + (data.state.coverage_min_vacancies || 30) + ' ДПО-вакансий и таких субъектов по России не менее 5. Сверху разделы с наибольшим спросом.' + coverageLegend" /></p>
            <p class="hint" v-else>Для территории нет разделов с достаточным числом ДПО-вакансий или данных 1-ПК.</p>
          </div>
          <div class="card rating">
            <div class="section-head"><h3>Территории<Help :text="'Щелчок по строке открывает территорию. Обеспеченность показана в разделе «' + sectionName + '». Цвета те же, что на карте: красный – меньше типичного субъекта более чем на 20 %, синий – больше, серый – отличие в пределах погрешности. Прочерк означает, что в разделе за год меньше ' + (data.state.coverage_min_vacancies || 30) + ' ДПО-вакансий.'" /></h3>
              <div class="segmented">
                <button :class="{ active: ratingLevel === 'region' }" @click="ratingLevel = 'region'">Субъекты</button>
                <button :class="{ active: ratingLevel === 'federal_district' }" @click="ratingLevel = 'federal_district'">Округа</button>
              </div>
            </div>
            <label v-if="data.sections.length">Обеспеченность в разделе
              <select v-model.number="section" @change="load" :disabled="busy">
                <option v-for="s in data.sections" :key="s.okved_row_no" :value="s.okved_row_no">{{ s.okved_section }}. {{ s.name }} ({{ s.regions }} субъ.)</option>
              </select></label>
            <input v-if="ratingLevel === 'region'" v-model="find" type="search" class="table-find" placeholder="Найти субъект" aria-label="Найти субъект в таблице">
            <div class="table-scroll">
              <table class="compact">
                <thead><tr>
                  <th class="clickable" @click="sortBy('name')">Территория{{ arrow('name') }}</th>
                  <th class="clickable num" @click="sortBy('dpo_28d')">ДПО за 28 дн.{{ arrow('dpo_28d') }}</th>
                  <th class="clickable num" @click="sortBy('change_28d')">Изм.{{ arrow('change_28d') }}</th>
                  <th class="clickable num" @click="sortBy('dpo_share')">Доля ДПО{{ arrow('dpo_share') }}</th>
                  <th class="clickable num" @click="sortBy('coverage_sort')" title="Обученных на ДПО-вакансию относительно типичного субъекта в выбранном разделе">Обеспеч.{{ arrow('coverage_sort') }}</th>
                  <th class="clickable num" v-if="data.adjusted && ratingLevel === 'region'" @click="sortBy('adj_sort')" :title="ADJ_HELP">С попр.{{ arrow('adj_sort') }}</th>
                </tr></thead>
                <tbody>
                  <tr v-for="r in rating" :key="r.code" class="clickable" :class="{ selected: r.code === territory }" @click="select(r.code)">
                    <td>{{ r.name }}<div class="hint" v-if="ratingLevel === 'region'">{{ r.federal_district_name }}</div></td>
                    <td class="num" :title="placeIn(r.dpo_28d_rank, r.dpo_28d_of)">{{ num(r.dpo_28d) }}</td>
                    <td class="num nowrap">{{ change(r.change_28d) }}</td>
                    <td class="num" :title="placeIn(r.dpo_share_rank, r.dpo_share_of)">{{ percent(r.dpo_share) }}</td>
                    <td class="num" :class="coverageClass(r.coverage_zero ? -99 : r.coverage_log2)"
                        :title="r.coverage_log2 === null && !r.coverage_zero ? 'Мало ДПО-вакансий в разделе или нет данных 1-ПК' : coverageText(r.coverage_log2, r.coverage_zero) + (r.rank_in_section ? ', ' + place(r.rank_in_section, r.regions_in_section) : '')">{{ coverageShort(r) }}</td>
                    <td class="num" v-if="data.adjusted && ratingLevel === 'region'" :class="adjClass(r)" :title="r.adj_rank ? place(r.adj_rank, r.adj_regions) + '. ' + sentence(adjTitle(r)) : adjTitle(r)">{{ adjShort(r) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>

        <div class="card" id="part-gap">
          <h3>Где спрос на ДПО расходится с обучением</h3>
          <p class="hint">Доля отрасли в ДПО-вакансиях и среди обученных. Справа разница в процентных пунктах, плюс означает перевес спроса, минус – перевес обучения.<Help :text="okvedHelp" /></p>
          <div ref="okvedEl" class="chart structure"></div>
          <p class="hint chart-note" v-if="data.index">Различие структур {{ data.index.mismatch_index === null ? '–' : num(data.index.mismatch_index, 2) }} (0 совпадают, 1 не пересекаются).<Help :text="'Спрос взят по ДПО-вакансиям с ' + formatDate(data.index.demand_from) + ' по ' + formatDate(data.index.demand_to) + '. Обучение взято из свода 1-ПК за ' + data.index.training_year + ' год (повышение квалификации и переподготовка). Доли разделов отражают прежде всего практику составления вакансий. В здравоохранении требование аккредитации указывается почти всегда, в других отраслях требование ДПО пишут редко.'" /></p>
          <p class="hint" v-else>Нет данных 1-ПК для территории.</p>
        </div>

        <p class="hint">Вакансии по {{ formatDate(data.state.vacancies_last_complete_day) }}, 1-ПК за {{ data.state.training_year || '–' }} г. Витрины обновлены {{ formatDateTime(data.refreshed_at) }}.</p>
        <details class="card">
          <summary>Методика</summary>
          <p>Повторные публикации и неподтверждённые нарушения из витрин исключены.</p>
          
          <p><b>Обеспеченность обучением</b> – число обученных по 1-ПК на одну ДПО-вакансию за год в субъекте (округе), делённое на то же число у типичного субъекта (медианы субъектов) в том же разделе ОКВЭД.
            Показатель сравнивает субъекты только внутри раздела, потому что в разных отраслях требование ДПО указывают с разной частотой. База сравнения – типичный субъект, а не Россия в целом.</p>
          <p><b>Что показывает обеспеченность</b>. Обучение учтено по месту организации, а не по месту работы слушателя. Московские организации, например, отчитываются за работников со всей страны.
            Низкое значение говорит о малом объёме местного обучения. Причиной может быть выезд слушателей, дистанционное обучение в других регионах, пробел в сводах или нехватка программ. Дефицита обученных работников оно не доказывает.
            По отчётам работодателей за 2020 год в здравоохранении обучались 21–26 человек на 100 работников у половины субъектов, по 1-ПК от 16 до 45.</p>
          <p><b>Поправка на охват портала</b>. «Работа России» охватывает субъекты по-разному, Москва представлена в несколько раз слабее типичного субъекта. Поэтому спрос оценивается как вакантные места по данным Росстата, умноженные на долю вакансий портала с требованием ДПО. Обучение и вакантные места берутся в среднем за одни и те же три года, так как отчётность 1-ПК меняется от года к году.
            <template v-if="data.adjusted">Обучение и вакантные места за {{ data.adjusted.training_from }}–{{ data.adjusted.training_to }} годы, вакансии портала с {{ formatDate(data.adjusted.demand_from) }} по {{ formatDate(data.adjusted.demand_to) }}.</template>
            Росстат не обследует малый бизнес, ошибка обследования в интервал не входит. Показатель считается для субъектов.</p>
          <p><b>Погрешность и проверка</b>. Интервал 95 % учитывает колебания обучения и вакантных мест по годам, различия между работодателями и ошибку самой медианы. Если он включает типичный субъект, отличие считается недоказанным. Число в таблице тогда серое, субъект на карте заштрихован.
            <template v-if="data.adjusted?.significant">В разделе «{{ sectionName }}» рассчитано {{ data.adjusted.significant.regions }} субъектов. Обеспеченность ниже типичной доказана для {{ data.adjusted.significant.below }}, выше типичной для {{ data.adjusted.significant.above }}. С поправкой на число сравнений остаётся {{ data.adjusted.significant.confirmed }} отличий.</template>
            <template v-if="data.adjusted?.check"> Доля вакансий с требованием ДПО взята за полные недели ежедневного сбора. Для проверки показатель пересчитан по вакансиям за год, с {{ formatDate(data.adjusted.check.check_from) }} по {{ formatDate(data.adjusted.check.check_to) }}, корреляция рангов {{ num(data.adjusted.check.rank_corr, 2) }} (1 – порядок совпал).</template></p>
          <p><b>Различие структуры обучения и спроса</b> – половина суммы модулей разностей долей разделов ОКВЭД в спросе на ДПО и в обучении. Показывается справочно.
            Около 80 % ДПО-вакансий приходится на здравоохранение, поэтому показатель отражает в основном долю медицины в спросе, а не нехватку обучения.</p>
          <p v-if="data.state.collection_start_day"><b>Ограничение данных.</b> Вакансии собираются ежедневно с {{ formatDate(data.state.collection_start_day) }}. Более ранние взяты из первого среза портала, где закрытых вакансий уже не было, и занижены тем сильнее, чем дальше в прошлое.
            Поэтому рост относительно периодов до этой даты завышен.</p>
        </details>
      </template>
    </section>`,
};

// Операционный дашборд
const FRESHNESS = {
  ok: { title: 'в норме', cls: 'st-success' }, stale: { title: 'устарели', cls: 'st-failed' },
  never: { title: 'не загружались', cls: 'st-partial' }, disabled: { title: 'отключён', cls: 'st-queued' },
};
const LEVEL = { error: 'Ошибка', warning: 'Внимание', info: 'Сведения' };
const QUALITY_STATUS = { passed: 'пройдено', warning: 'предупреждение', failed: 'ошибка', skipped: 'пропущено' };
const FORECAST_STATUS = { running: 'выполняется', success: 'успешно', failed: 'ошибка', insufficient_data: 'недостаточно данных' };

// Скрытые пользователем уведомления хранятся в браузере. Ключ – уровень, раздел и текст,
// поэтому уведомление с изменившимся текстом (новый сбой, другое число случаев) показывается снова
const DISMISSED_KEY = 'dpo.ops.dismissed';
const NOTICE_STATUS = { ok: 'Система работает штатно', warning: 'Есть замечания', error: 'Требуется вмешательство' };
const noticeKey = (a) => `${a.level}|${a.area}|${a.text}`;

function readDismissed() {
  try { return new Set(JSON.parse(localStorage.getItem(DISMISSED_KEY) || '[]')); } catch { return new Set(); }
}

export const OpsDashboardTab = {
  components: { StatusBadge, PkUploadDialog, Help },
  setup() {
    const days = ref(30);
    const data = ref(null);
    const error = ref('');
    const runsEl = ref(null);
    const durationEl = ref(null);
    const forecastEl = ref(null);
    const drawRuns = useChart(runsEl);
    const drawDuration = useChart(durationEl);
    const drawForecast = useChart(forecastEl);
    let timer = null;

    async function load() {
      try {
        data.value = await api('GET', `/api/dashboards/ops?days=${days.value}`);
        error.value = '';
        await nextTick();
        draw();
      } catch (e) { error.value = e.message; }
    }

    const sourceName = (code) => data.value?.sources.find(s => s.code === code)?.name || code;

    function draw() {
      const d = data.value;
      if (!d) return;
      const c = themeColors();
      const ax = axisStyle(c);
      const dayList = [];
      for (let t = new Date(d.since + 'T00:00:00Z'); dayList.length < d.days; t = new Date(t.getTime() + 864e5)) dayList.push(t.toISOString().slice(0, 10));
      const byDay = (fn) => dayList.map(day => d.daily.filter(r => r.day === day).reduce((a, r) => a + fn(r), 0));
      const base = { animation: false, grid: { left: 48, right: 16, top: 64, bottom: 28 },
        legend: { top: 0, type: 'scroll', textStyle: { color: c.text }, pageTextStyle: { color: c.muted } },
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
        xAxis: { type: 'category', data: dayList.map(shortDate), ...ax, splitLine: { show: false } } };
      drawRuns({ ...base,
        yAxis: { type: 'value', name: 'запусков', minInterval: 1, ...ax },
        series: [
          { name: 'Успешно', type: 'bar', stack: 'r', data: byDay(r => r.runs - r.failed - r.cancelled), itemStyle: { color: c.ok } },
          { name: 'Ошибка', type: 'bar', stack: 'r', data: byDay(r => r.failed), itemStyle: { color: c.danger } },
          { name: 'Отменено', type: 'bar', stack: 'r', data: byDay(r => r.cancelled), itemStyle: { color: '#8a94a6' } },
        ] });
      const codes = [...new Set(d.daily.map(r => r.source_code))];
      drawDuration({ ...base,
        tooltip: { ...base.tooltip, valueFormatter: v => `${num(v, 1)} мин` },
        yAxis: { type: 'value', name: 'минут', ...ax },
        series: codes.map((code, i) => ({ name: sourceName(code), type: 'bar', stack: 'd', itemStyle: { color: SOURCE_COLORS[i % SOURCE_COLORS.length] },
          data: dayList.map(day => { const r = d.daily.find(x => x.day === day && x.source_code === code); return r ? +(r.duration_sec / 60).toFixed(2) : 0; }) })) });
      // WAPE разных показателей несопоставимы, график по одному показателю
      const fr = d.forecast_runs.filter(r => r.status !== 'running' && r.target === forecastTarget.value);
      drawForecast({ ...base,
        grid: { left: 48, right: 48, top: 64, bottom: 28 },
        tooltip: { trigger: 'axis' },
        xAxis: { type: 'category', data: fr.map(r => `№${r.id}`), ...ax, splitLine: { show: false } },
        yAxis: [{ type: 'value', name: 'WAPE, %', ...ax }, { type: 'value', name: 'с', ...ax, splitLine: { show: false } }],
        series: [
          { name: 'WAPE выбранной модели', type: 'line', data: fr.map(r => r.wape_selected === null ? null : +(r.wape_selected * 100).toFixed(1)), itemStyle: { color: c.accent }, connectNulls: false },
          { name: 'WAPE базовой модели', type: 'line', data: fr.map(r => r.wape_baseline === null ? null : +(r.wape_baseline * 100).toFixed(1)), lineStyle: { type: 'dashed' }, itemStyle: { color: '#8a94a6' } },
          { name: 'Длительность', type: 'bar', yAxisIndex: 1, data: fr.map(r => Math.round(r.duration_sec)), itemStyle: { color: c.border }, barMaxWidth: 18 },
        ] });
    }

    const totals = computed(() => {
      const d = data.value;
      if (!d) return null;
      const runs = d.daily.reduce((a, r) => a + r.runs, 0);
      const failed = d.daily.reduce((a, r) => a + r.failed, 0);
      const finished = runs - d.daily.reduce((a, r) => a + r.cancelled, 0);
      const refresh = d.mart_refreshes;
      return {
        runs, failed, received: d.daily.reduce((a, r) => a + Number(r.received || 0), 0),
        successShare: finished ? (finished - failed) / finished : null,
        lastRefresh: refresh.length ? refresh[refresh.length - 1] : null,
        avgRefreshMs: refresh.length ? refresh.reduce((a, r) => a + r.duration_ms, 0) / refresh.length : null,
      };
    });
    // Сбор, который идёт сейчас, показывается первой строкой журнала сборщика
    const collectorRuns = computed(() => {
      const c = data.value?.collector;
      return c ? [...(c.running ? [c.running] : []), ...c.runs] : [];
    });
    const forecastTarget = ref('new_dpo_vacancies');
    const forecastTargets = computed(() => (data.value?.forecast_targets || [])
      .filter(t => data.value.forecast_runs.some(r => r.target === t.code)));
    const lastForecast = computed(() => data.value?.forecast_runs.filter(r => r.target === forecastTarget.value).at(-1) || null);
    watch(forecastTarget, () => nextTick(draw));
    watch(forecastTargets, (list) => {
      if (list.length && !list.some(t => t.code === forecastTarget.value)) forecastTarget.value = list[0].code;
    });
    const dismissed = ref(readDismissed());
    const menuFor = ref(null);
    const visibleAlerts = computed(() => (data.value?.alerts || []).filter(a => !dismissed.value.has(noticeKey(a))));
    const hiddenCount = computed(() => (data.value?.alerts || []).length - visibleAlerts.value.length);
    const status = computed(() => {
      const levels = visibleAlerts.value.map(a => a.level);
      return levels.includes('error') ? 'error' : levels.includes('warning') ? 'warning' : 'ok';
    });
    function storeDismissed(set) {
      dismissed.value = set;
      try { localStorage.setItem(DISMISSED_KEY, JSON.stringify([...set])); } catch { /* недоступно */ }
    }
    function toggleMenu(a) {
      const key = noticeKey(a);
      menuFor.value = menuFor.value === key ? null : key;
    }
    function dismiss(a) {
      storeDismissed(new Set([...dismissed.value, noticeKey(a)]));
      menuFor.value = null;
    }
    // «Восстановить» возвращает скрытые без запроса к серверу, «Актуализировать» запрашивает сразу
    function restore() { storeDismissed(new Set()); }
    async function refreshNow() {
      clearInterval(timer);
      await load();
      timer = setInterval(load, 30000);
    }
    const closeMenu = (e) => { if (!e.target.closest?.('.notice-item')) menuFor.value = null; };

    watch(days, load);
    onMounted(() => { load(); timer = setInterval(load, 30000); document.addEventListener('click', closeMenu); });
    onThemeChange(draw);
    onUnmounted(() => { clearInterval(timer); document.removeEventListener('click', closeMenu); });
    const pkUpload = ref(null);
    const pkUploadNote = ref('');
    function pkUploadStarted(runId) {
      pkUploadNote.value = `Свод за ${pkUpload.value.year} год из файла поставлен в загрузку №${runId}. Ход загрузки – на вкладке «ETL-конвейер».`;
      pkUpload.value = null;
      load();
    }
    return { pkUpload, pkUploadNote, pkUploadStarted, days, data, error, load, runsEl, durationEl, forecastEl, totals, collectorRuns, lastForecast, status, forecastTarget, forecastTargets,
             visibleAlerts, hiddenCount, dismissed, menuFor, toggleMenu, dismiss, restore, refreshNow, noticeKey, NOTICE_STATUS,
             FRESHNESS, LEVEL, QUALITY_STATUS, FORECAST_STATUS, plural, withZone, cronText, formatMark, num, percent, bytes, hours, formatDateTime, formatDate, formatDuration };
  },
  template: `
    <section>
      <div class="section-head wrap">
        <h2>Операционный дашборд</h2>
        <div class="filters compact">
          <label>Период<select v-model.number="days"><option :value="14">14 дней</option><option :value="30">30 дней</option><option :value="90">90 дней</option></select></label>
          <button @click="load">Обновить</button>
        </div>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
      <template v-if="data">
        <div class="card notices" :class="'notices-' + status">
          <div class="notices-head">
            <div>
              <h3>Уведомления<span v-if="visibleAlerts.length" class="count-badge">{{ visibleAlerts.length }}</span></h3>
              <div class="hint"><span :class="'notices-state notices-state-' + status">{{ NOTICE_STATUS[status] }}</span>
                · обновлено {{ formatDateTime(data.generated_at) }}</div>
            </div>
            <div class="notices-actions">
              <button @click="refreshNow" title="Запросить уведомления сейчас, скрытые останутся скрытыми">Актуализировать</button>
              <button @click="restore" :disabled="!dismissed.size" title="Вернуть все скрытые уведомления">Восстановить<template v-if="hiddenCount"> ({{ hiddenCount }})</template></button>
            </div>
          </div>
          <ul v-if="visibleAlerts.length" class="notice-list">
            <li v-for="a in visibleAlerts" :key="noticeKey(a)" class="notice-item" :class="['lvl-' + a.level, { open: menuFor === noticeKey(a) }]"
                tabindex="0" role="button" aria-haspopup="menu" :aria-expanded="menuFor === noticeKey(a)"
                @click="toggleMenu(a)" @keydown.enter.prevent="toggleMenu(a)" @keydown.esc="menuFor = null">
              <span class="dot"></span>
              <div class="notice-body"><div class="notice-area">{{ a.area }}</div><div>{{ withZone(a.text) }}</div>
                <div v-if="a.details" class="hint details">{{ a.details }}</div>
                <button v-if="a.upload" class="primary" @click.stop="pkUpload = a.upload">Скачать вручную</button></div>
              <div v-if="menuFor === noticeKey(a)" class="notice-menu" role="menu" @click.stop>
                <button role="menuitem" @click="dismiss(a)">Удалить</button>
              </div>
            </li>
          </ul>
          <PkUploadDialog v-if="pkUpload" :year="pkUpload.year" :run-id="pkUpload.run_id" @close="pkUpload = null" @started="pkUploadStarted" />
          <p v-if="pkUploadNote" class="notice">{{ pkUploadNote }}</p>
          <p v-else-if="hiddenCount" class="muted notices-empty">Все уведомления скрыты.</p>
          <p v-else-if="!visibleAlerts.length" class="muted notices-empty">Сбоев и нарушений нет.</p>
        </div>

        <div class="kpi-cards six">
          <div class="kpi-card"><div class="kpi-title">Запусков за {{ data.days }} дн.</div><div class="kpi-value">{{ num(totals.runs) }}</div>
            <div class="kpi-sub"><span :class="{ 'text-danger': totals.failed }">с ошибкой – {{ totals.failed }}</span></div></div>
          <div class="kpi-card"><div class="kpi-title">Доля успешных</div><div class="kpi-value">{{ percent(totals.successShare) }}</div>
            <div class="kpi-sub muted">отменённые не считаются сбоем</div></div>
          <div class="kpi-card"><div class="kpi-title">Получено записей</div><div class="kpi-value">{{ num(totals.received) }}</div>
            <div class="kpi-sub muted">за {{ data.days }} дн.</div></div>
          <div class="kpi-card"><div class="kpi-title">Открытые случаи карантина</div><div class="kpi-value">{{ num(data.quality.open_quarantine) }}</div>
            <div class="kpi-sub muted">правил с нарушениями {{ data.quality.counts.failed + data.quality.counts.warning }}</div></div>
          <div class="kpi-card"><div class="kpi-title">Пересчёт витрин</div><div class="kpi-value">{{ totals.lastRefresh ? num(totals.lastRefresh.duration_ms / 1000, 1) + ' с' : '–' }}</div>
            <div class="kpi-sub muted">{{ totals.lastRefresh ? formatDateTime(totals.lastRefresh.finished_at) : 'не выполнялся' }}</div></div>
          <div class="kpi-card"><div class="kpi-title">Объём данных</div><div class="kpi-value">{{ bytes(data.storage.db_bytes) }}</div>
            <div class="kpi-sub muted">база, ещё {{ bytes(data.storage.files.bytes) }} в файлах ({{ num(data.storage.files.count) }})</div>
            <div class="kpi-sub muted" v-if="data.storage.disk_free != null">свободно на диске {{ bytes(data.storage.disk_free) }}</div></div>
        </div>

        <h3>Источники</h3>
        <div class="table-wrap">
          <table class="runs">
            <thead><tr><th>Источник</th><th>Свежесть</th><th>Последний запуск</th><th class="num">Успешных за 30 дн.</th><th class="num">Получено / отклонено</th><th class="num">Средняя длительность</th><th>Загружено до</th></tr></thead>
            <tbody>
              <tr v-for="s in data.sources" :key="s.code" :class="{ disabled: !s.is_enabled }">
                <td>{{ s.name }}<div class="hint">{{ s.schedule_cron ? cronText(s.schedule_cron) : s.code === 'trudvsem_vacancies' && data.collector ? 'файлы сборщика раз в час' : 'вручную' }}</div></td>
                <td class="nowrap"><span class="status" :class="FRESHNESS[s.freshness].cls">{{ FRESHNESS[s.freshness].title }}</span>
                  <div class="hint" v-if="s.last_success_at">{{ hours(s.hours_since_success) }} назад, норма {{ hours(s.norm_hours) }}</div></td>
                <td class="nowrap"><StatusBadge :status="s.active_status || s.last_run_status" /><div class="hint">{{ formatDateTime(s.last_run_at) }}</div></td>
                <td class="num">{{ percent(s.success_share_30d, 0) }}<div class="hint">{{ plural(s.runs_30d, 'запуск', 'запуска', 'запусков') }}<template v-if="s.failed_30d">, <span class="text-danger">{{ s.failed_30d }} с ошибкой</span></template></div></td>
                <td class="num">{{ num(s.received_30d) }}<div class="hint" :class="{ 'text-danger': s.rejected_30d }">{{ num(s.rejected_30d) }} ({{ percent(s.rejected_share_30d, 2) }})</div></td>
                <td class="num">{{ formatDuration(s.avg_duration_sec_30d) }}</td>
                <td class="nowrap">{{ formatMark(s.watermark, s.code) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="card" v-if="data.collector">
          <div class="section-head wrap"><h3>Внешний сборщик вакансий</h3>
            <span class="hint" v-if="data.collector.last_success_at">последний успешный сбор {{ formatDateTime(data.collector.last_success_at) }}</span></div>
          <div class="table-scroll short" v-if="collectorRuns.length">
            <table class="compact">
              <thead><tr><th>Начало</th><th>Режим</th><th>Итог</th><th class="num">Записей</th><th class="num">Длительность</th><th>Ошибка</th></tr></thead>
              <tbody>
                <tr v-for="r in collectorRuns" :key="r.started_at + r.status">
                  <td class="nowrap">{{ formatDateTime(r.started_at) }}<span class="hint" v-if="r.attempt > 1"> (попытка {{ r.attempt }})</span></td>
                  <td>{{ { full: 'полный срез', window: 'досборка' }[r.mode] || 'изменения' }}</td>
                  <td><StatusBadge :status="r.status" /></td>
                  <td class="num">{{ num(r.records) }}<div class="hint" v-if="r.status === 'running'">скачано частей {{ r.windows }}</div><div class="hint" v-else-if="r.windows_total && !['success', 'partial'].includes(r.status)">частей {{ r.windows }} из {{ r.windows_total }}</div></td>
                  <td class="num">{{ formatDuration(r.duration_sec) }}</td>
                  <td class="details">{{ r.error || '' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="hint" v-else>Журнал сборщика пока пуст.</p>
          <p class="hint">Файлы сборщика импортируются каждый час.<Help :text="'Сборщик работает по заданию Планировщика Windows независимо от программы. Файлы импортируются при запуске программы и затем каждый час. Папка ' + data.collector.directory + '.'" /></p>
        </div>

        <div class="dash-grid">
          <div class="card"><h3>Запуски по дням</h3><div ref="runsEl" class="chart short"></div></div>
          <div class="card"><h3>Длительность загрузок по дням</h3><div ref="durationEl" class="chart short"></div></div>
        </div>

        <div class="dash-grid">
          <div class="card">
            <h3>Качество данных</h3>
            <div class="kpi-row">
              <div class="kpi"><span class="text-ok">{{ data.quality.counts.passed }}</span>пройдено</div>
              <div class="kpi"><span class="text-warn">{{ data.quality.counts.warning }}</span>предупреждений</div>
              <div class="kpi"><span class="text-danger">{{ data.quality.counts.failed }}</span>ошибок</div>
              <div class="kpi"><span>{{ data.quality.counts.skipped }}</span>пропущено</div>
            </div>
            <p class="hint" v-if="data.quality.last_run">Проверка {{ formatDateTime(data.quality.last_run.finished_at) }}, {{ num(data.quality.last_run.duration_sec, 0) }} с, новых случаев {{ data.quality.last_run.new_quarantine }}.</p>
            <div class="table-scroll short">
              <table class="compact">
                <thead><tr><th>Правило</th><th>Итог</th><th class="num">Нарушений</th><th class="num">В карантине</th></tr></thead>
                <tbody>
                  <tr v-for="q in data.quality.top" :key="q.rule_code">
                    <td>{{ q.rule_name }}</td>
                    <td><span class="status" :class="q.status === 'failed' ? 'st-failed' : 'st-partial'">{{ QUALITY_STATUS[q.status] }}</span></td>
                    <td class="num">{{ num(q.failed_count) }}<div class="hint">{{ percent(q.failed_share, 2) }}</div></td>
                    <td class="num">{{ num(q.open_quarantine) }}</td>
                  </tr>
                  <tr v-if="!data.quality.top.length"><td colspan="4" class="muted empty">Нарушений нет</td></tr>
                </tbody>
              </table>
            </div>
          </div>
          <div class="card">
            <div class="section-head wrap">
              <h3>Прогнозное ядро</h3>
              <label class="inline-select" v-if="forecastTargets.length">Показатель
                <select v-model="forecastTarget">
                  <option v-for="t in forecastTargets" :key="t.code" :value="t.code">{{ t.name }}</option>
                </select></label>
            </div>
            <p class="hint" v-if="lastForecast">Расчёт №{{ lastForecast.id }} {{ FORECAST_STATUS[lastForecast.status] }} {{ formatDateTime(lastForecast.started_at) }} за {{ formatDuration(lastForecast.duration_sec) }}.<Help
              :text="'Рядов ' + (lastForecast.series_count || '–') + (lastForecast.last_actual_day ? ', факт по ' + formatDate(lastForecast.last_actual_day) : '') + '. Рост WAPE выбранной модели от расчёта к расчёту говорит о деградации модели или изменении данных. WAPE сравнивается только внутри одного показателя.'" /></p>
            <p class="hint" v-else>Расчётов по этому показателю не было.</p>
            <div ref="forecastEl" class="chart short"></div>
          </div>
        </div>

        <div class="dash-grid">
          <div class="card">
            <h3>Последние сбои и отклонения</h3>
            <div class="table-scroll short">
              <table class="compact">
                <thead><tr><th>№</th><th>Источник</th><th>Итог</th><th>Время</th><th>Причина</th></tr></thead>
                <tbody>
                  <tr v-for="p in data.problems" :key="p.id">
                    <td>{{ p.id }}</td><td>{{ p.source_name }}</td><td><StatusBadge :status="p.status" :message="p.error_message" /></td>
                    <td class="nowrap">{{ formatDateTime(p.finished_at || p.queued_at) }}</td>
                    <td class="details">{{ p.error_message || (p.records_rejected ? 'отклонено записей ' + p.records_rejected : '') }}</td>
                  </tr>
                  <tr v-if="!data.problems.length"><td colspan="5" class="muted empty">Сбоев не было</td></tr>
                </tbody>
              </table>
            </div>
          </div>
          <div class="card">
            <h3>Крупнейшие таблицы</h3>
            <div class="table-scroll short">
              <table class="compact">
                <thead><tr><th>Таблица</th><th class="num">Строк</th><th class="num">Объём</th></tr></thead>
                <tbody><tr v-for="t in data.storage.tables" :key="t.name"><td><code>{{ t.name }}</code></td><td class="num">{{ num(t.rows) }}</td><td class="num">{{ bytes(t.bytes) }}</td></tr></tbody>
              </table>
            </div>
            <p class="hint" v-if="totals.avgRefreshMs !== null">Пересчёт витрин в среднем {{ num(totals.avgRefreshMs / 1000, 1) }} с.</p>
          </div>
        </div>
      </template>
    </section>`,
};
