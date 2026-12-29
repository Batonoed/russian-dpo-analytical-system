// Вкладка аналитика «Прогноз» и журнал расчётов прогноза для инженера.
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from '/static/vendor/vue.esm-browser.prod.js';
import { api, formatDateTime, latest } from '/static/api.js';
import { Help } from '/static/ui.js';
import { themeColors, useChart, axisDay, axisMonth, timeLabels, gain, formatDate, monthYear, percent } from '/static/charts.js';
import { initial, writeRoute } from '/static/route.js';
import { onThemeChange } from '/static/theme.js';

const MODEL_COLORS = { naive: '#a0a7b4', seasonal_naive: '#8a94a6', sarimax: '#1f6feb', sarimax_m: '#1f6feb',
                       gbm: '#d97706', ets: '#2e7d32', blend: '#8e44ad' };
const BUCKET_TITLES = { '1-7': '1–7 дн.', '8-14': '8–14 дн.', '15-21': '15–21 дн.', '22-28': '22–28 дн.',
                        '1-3': '1–3 мес.', '4-6': '4–6 мес.', all: 'всего' };

function fmt(value, digits = 3) {
  if (value === null || value === undefined) return '–';
  return Number(value).toLocaleString('ru-RU', { maximumFractionDigits: digits });
}
export const ForecastTab = {
  components: { Help },
  setup() {
    const data = ref(null);
    const target = ref(initial('forecast', 'target', 'dpo.forecast.target', ''));
    const territory = ref(initial('forecast', 'territory', null, 'RU'));
    const shown = ref({});
    const view = ref('forecast');
    const origin = ref('');
    const error = ref('');
    const chartEl = ref(null);
    const render = useChart(chartEl);

    const begin = latest();
    async function load() {
      const actual = begin();
      error.value = '';
      try {
        const query = new URLSearchParams({ territory: territory.value });
        if (target.value) query.set('target', target.value);
        const answer = await api('GET', `/api/forecast/latest?${query}`);
        if (!actual()) return;
        data.value = answer;
        target.value = data.value.target.code;
        try { localStorage.setItem('dpo.forecast.target', target.value); } catch { /* недоступно */ }
        territory.value = data.value.territory || territory.value;
        writeRoute('forecast', { target: target.value, territory: territory.value });
        if (data.value.run) {
          const models = [...new Set(data.value.forecast.map(f => f.model_code))];
          shown.value = Object.fromEntries(models.map(m => [m, shown.value[m] ?? (m === data.value.selected_model || m === data.value.baseline_model)]));
          const origins = [...new Set(data.value.backtest.map(b => b.origin_day))];
          if (!origins.includes(origin.value)) origin.value = origins[origins.length - 1] || '';
        }
        await nextTick();
        draw();
      } catch (e) { if (actual()) error.value = e.message; }
    }

    const skillClass = (row) => {
      const v = Number(row?.skill_vs_baseline);
      return !row || !Number.isFinite(v) || Math.abs(v) < 1e-9 ? '' : v > 0 ? 'up' : 'down';
    };
    async function changeTarget() { territory.value = 'RU'; shown.value = {}; origin.value = ''; await load(); }
    const modelName = (code) => data.value?.models.find(m => m.code === code)?.name || code;
    const usedModels = computed(() => [...new Set((data.value?.forecast || []).map(f => f.model_code))]);
    const buckets = computed(() => {
      const list = [...new Set((data.value?.metrics || []).map(m => m.horizon_bucket))].filter(b => b !== 'week' && b !== 'all');
      list.sort((a, b) => Number(a.split('-')[0]) - Number(b.split('-')[0]));
      return [...list, 'all'];
    });
    const isMonthly = computed(() => data.value?.run?.frequency === 'month');
    // История на графике прогноза: 12 недель или 3 года. Более ранняя нужна виду «Проверка на истории»
    const recent = computed(() => (data.value?.actual || []).slice(isMonthly.value ? -36 : -84));
    // Ряд с поправкой показан, только если на графике есть дни до начала ежедневного сбора
    const corrected = computed(() => !isMonthly.value && view.value === 'forecast' && recent.value
      .some(a => a.observed !== undefined && Math.abs(a.value - a.observed) > 0.5));
    const horizonTitle = computed(() => isMonthly.value ? `${data.value.run.horizon_days} мес.` : `${data.value.run.horizon_days} дней`);
    // Ошибка выбранной модели и выигрыш против базовой
    const summary = computed(() => {
      const d = data.value;
      if (!d?.run) return null;
      const find = (bucket, model) => d.metrics.find(m => m.territory_code === d.territory && m.model_code === model && m.horizon_bucket === bucket)
        || d.metrics.find(m => m.territory_code === 'ALL' && m.model_code === model && m.horizon_bucket === bucket);
      return { all: find('all', d.selected_model), week: find('week', d.selected_model), baseline: find('all', d.baseline_model) };
    });
    const metricRows = computed(() => {
      if (!data.value?.metrics) return [];
      const rows = {};
      for (const m of data.value.metrics) {
        const key = `${m.territory_code}|${m.model_code}`;
        (rows[key] ||= { territory: m.territory_code, model: m.model_code })[m.horizon_bucket] = m;
      }
      return Object.values(rows).sort((a, b) => (a.territory === 'ALL') - (b.territory === 'ALL') || Number(a.all?.wape) - Number(b.all?.wape));
    });
    const origins = computed(() => [...new Set((data.value?.backtest || []).map(b => b.origin_day))]);

    function draw() {
      const d = data.value;
      if (!d?.run) return;
      const c = themeColors();
      const series = [];
      const actual = recent.value.map(a => [a.day, a.value]);
      if (view.value === 'forecast') {
        series.push({ name: corrected.value ? 'Факт (восстановленный)' : 'Факт', type: 'line', data: actual, symbol: 'none',
          lineStyle: { width: 2, color: c.text }, itemStyle: { color: c.text } });
        if (corrected.value) {
          // уровень дня в первом полном срезе, без поправки
          series.push({ name: 'Наблюдалось в срезе', type: 'line', symbol: 'none', data: recent.value.map(a => [a.day, a.observed]),
            lineStyle: { width: 1, type: 'dotted', color: c.muted }, itemStyle: { color: c.muted } });
        }
        for (const code of usedModels.value) {
          if (!shown.value[code]) continue;
          const rows = d.forecast.filter(f => f.model_code === code);
          const selected = code === d.selected_model;
          series.push({ name: modelName(code) + (selected ? ' (выбрана)' : ''), type: 'line', symbol: 'none',
            data: rows.map(r => [r.day, Number(r.yhat)]), itemStyle: { color: MODEL_COLORS[code] },
            lineStyle: { width: selected ? 2.5 : 1.5, type: selected ? 'solid' : 'dashed', color: MODEL_COLORS[code] } });
          if (selected) {
            // полоса интервала – прозрачная нижняя граница и разность границ поверх
            series.push({ name: 'interval-low', type: 'line', stack: 'band', symbol: 'none', lineStyle: { opacity: 0 },
              data: rows.map(r => [r.day, Number(r.yhat_lower)]), tooltip: { show: false } });
            series.push({ name: `Интервал ${Math.round((d.run.params.interval_coverage || 0.8) * 100)} %`, type: 'line', stack: 'band', symbol: 'none',
              lineStyle: { opacity: 0 }, areaStyle: { color: MODEL_COLORS[code], opacity: 0.15 }, itemStyle: { color: MODEL_COLORS[code] },
              data: rows.map(r => [r.day, Number(r.yhat_upper) - Number(r.yhat_lower)]), tooltip: { show: false } });
          }
        }
      } else {
        const bt = d.backtest.filter(b => b.origin_day === origin.value);
        const facts = bt.filter(b => b.model_code === d.selected_model).map(b => [b.day, Number(b.actual)]);
        // на проверке ряд без поправки, как при расчёте метрик
        const history = d.actual.filter(a => a.day <= origin.value).slice(isMonthly.value ? -24 : -42)
          .map(a => [a.day, a.observed ?? a.value]);
        series.push({ name: 'Факт', type: 'line', symbol: 'none', data: [...history, ...facts], lineStyle: { width: 2, color: c.text }, itemStyle: { color: c.text } });
        for (const code of usedModels.value) {
          if (!shown.value[code]) continue;
          series.push({ name: modelName(code), type: 'line', symbol: 'none', itemStyle: { color: MODEL_COLORS[code] },
            lineStyle: { width: code === d.selected_model ? 2.5 : 1.5, type: code === d.selected_model ? 'solid' : 'dashed', color: MODEL_COLORS[code] },
            data: bt.filter(b => b.model_code === code).map(b => [b.day, Number(b.yhat)]) });
        }
      }
      render({
        animation: false,
        // подпись оси ниже легенды, чтобы не перекрывались
        grid: { left: 56, right: 16, top: 72, bottom: 40 },
        legend: { top: 0, type: 'scroll', textStyle: { color: c.text }, pageTextStyle: { color: c.muted },
                  data: series.map(s => s.name).filter(n => n !== 'interval-low') },
        tooltip: { trigger: 'axis', valueFormatter: v => v === undefined || v === null ? '–' : Number(v).toLocaleString('ru-RU', { maximumFractionDigits: isMonthly.value ? 2 : 0 }) },
        xAxis: { type: 'time', axisLabel: timeLabels(c.muted, isMonthly.value ? axisMonth : axisDay), axisLine: { lineStyle: { color: c.border } } },
        yAxis: { type: 'value', name: d.target.unit, nameGap: 14, scale: isMonthly.value, nameTextStyle: { color: c.muted, align: 'left' }, axisLabel: { color: c.muted, formatter: (v) => fmt(v, 2) }, splitLine: { lineStyle: { color: c.border } } },
        markLine: undefined,
        series: series.map((s, i) => i === 0 && view.value === 'backtest' ? { ...s, markLine: { symbol: 'none', label: { formatter: 'точка отсчёта', color: c.muted }, lineStyle: { color: c.muted, type: 'dotted' }, data: [{ xAxis: origin.value }] } } : s),
      });
    }

    watch([shown, view, origin], draw, { deep: true });
    onMounted(load);
    onThemeChange(draw);
    return { data, target, changeTarget, territory, shown, view, origin, origins, error, chartEl, load, metricRows, modelName, skillClass,
             usedModels, buckets, isMonthly, corrected, horizonTitle, summary, fmt, gain, percent, formatDate, monthYear, BUCKET_TITLES, formatDateTime, MODEL_COLORS };
  },
  template: `
    <section>
      <h2>Прогноз<template v-if="data"> – {{ data.target.name }}</template></h2>
      <p v-if="error" class="error">{{ error }}</p>
      <div v-if="data" class="filters">
        <label>Показатель<select v-model="target" @change="changeTarget">
          <option v-for="t in data.targets" :key="t.code" :value="t.code">{{ t.name }} ({{ t.source }})</option>
        </select></label>
        <template v-if="data.run">
          <label>Территория<select v-model="territory" @change="load">
            <option v-for="t in data.territories" :key="t.code" :value="t.code">{{ t.kind === 'region' ? '– ' : '' }}{{ t.name }}</option>
          </select></label>
          <label>Вид<select v-model="view">
            <option value="forecast">Прогноз на {{ horizonTitle }}</option>
            <option value="backtest">Проверка на истории</option>
          </select></label>
          <label v-if="view === 'backtest'">Точка отсчёта<select v-model="origin"><option v-for="o in origins" :key="o" :value="o">{{ formatDate(o) }}</option></select></label>
          <label v-for="code in usedModels" :key="code" class="checkbox"><input type="checkbox" v-model="shown[code]">
            <span :style="{ color: MODEL_COLORS[code] }">■</span> {{ modelName(code) }}</label>
        </template>
      </div>
      <div v-if="data && !data.run" class="card">
        <p>Прогноз по этому показателю ещё не рассчитан.</p>
        <p v-if="data.last_attempt" class="hint">Последняя попытка {{ formatDateTime(data.last_attempt.finished_at) }}. {{ data.last_attempt.message }}</p>
        <p v-else class="hint">Нужны данные источника {{ data.target.source }}. Запустите загрузку и расчёт на вкладке инженера данных.</p>
      </div>
      <template v-if="data && data.run">
        <div class="kpi-cards">
          <div class="kpi-card">
            <div class="kpi-title">Выбранная модель</div>
            <div class="kpi-value" style="font-size: 20px">{{ modelName(data.selected_model) }}</div>
            <div class="kpi-sub muted">наименьшая ошибка на проверке для этой территории</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-title">Ошибка (WAPE{{ isMonthly ? ', месяц' : ', сутки' }})</div>
            <div class="kpi-value">{{ percent(summary.all?.wape) }}</div>
            <div class="kpi-sub" v-if="data.selected_model !== data.baseline_model"><span class="delta words" :class="skillClass(summary.all)">{{ gain(summary.all?.skill_vs_baseline, ' базовой') }}</span> ({{ modelName(data.baseline_model) }})</div>
            <div class="kpi-sub muted" v-else>это базовая модель, основные модели её не обогнали</div>
          </div>
          <div class="kpi-card" v-if="summary.week">
            <div class="kpi-title">Ошибка на недельных суммах</div>
            <div class="kpi-value">{{ percent(summary.week.wape) }}</div>
            <div class="kpi-sub"><span class="delta words" :class="skillClass(summary.week)">{{ gain(summary.week.skill_vs_baseline, ' базовой') }}</span></div>
          </div>
          <div class="kpi-card" v-if="data.interval_check && data.interval_check.days">
            <div class="kpi-title">Попадание в интервал 80 %</div>
            <div class="kpi-value">{{ Math.round(data.interval_check.coverage * 100) }} %</div>
            <div class="kpi-sub muted">из {{ data.interval_check.days }} последних дней, вне интервала {{ data.interval_check.outside }}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-title">Последний факт</div>
            <div class="kpi-value" style="font-size: 20px">{{ isMonthly ? monthYear(data.run.last_actual_day) : formatDate(data.run.last_actual_day) }}</div>
            <div class="kpi-sub muted">рядов в расчёте {{ data.run.series_count }}</div>
          </div>
        </div>
        <div class="card"><div ref="chartEl" class="chart"></div>
          <p class="hint">Расчёт от {{ formatDateTime(data.run.finished_at) }}.<template v-if="corrected"> Пунктиром показаны наблюдения среза.</template><Help :text="'Источник – ' + data.target.source + ', единица измерения – ' + data.target.unit + '. Интервал построен по относительным ошибкам выбранной модели на проверке. Попадание означает долю прошедших дней внутри интервала прогноза, сделанного до них.' + (corrected ? ' Дни до ' + formatDate(data.collection_start_day) + ' восстановлены по кривой дожития вакансий, потому что в первом полном срезе закрытые вакансии уже отсутствовали.' : '')" /></p>
        </div>
        <h3>Качество моделей на проверке ({{ data.run.backtest_origins }} точек отсчёта, горизонт {{ horizonTitle }})</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Ряд</th><th>Модель</th><th v-for="b in buckets" :key="b">WAPE {{ BUCKET_TITLES[b] || b }}</th>
              <th v-if="!isMonthly">WAPE недель</th><th>MAE</th><th>MASE</th><th>Смещение</th><th>Против базовой</th></tr></thead>
            <tbody>
              <tr v-for="r in metricRows" :key="r.territory + r.model" :class="{ selected: r.territory !== 'ALL' && r.model === data.selected_model }">
                <td>{{ r.territory === 'ALL' ? 'все ряды' : 'эта территория' }}</td>
                <td><span :style="{ color: MODEL_COLORS[r.model] }">■</span> {{ modelName(r.model) }}</td>
                <td v-for="b in buckets" :key="b" class="nowrap">{{ percent(r[b]?.wape) }}</td>
                <td v-if="!isMonthly" class="nowrap">{{ percent(r.week?.wape) }}</td>
                <td>{{ fmt(r.all?.mae, 1) }}</td><td>{{ fmt(r.all?.mase, 2) }}</td><td>{{ fmt(r.all?.bias, 1) }}</td>
                <td class="nowrap" :class="{ 'text-danger': Number(r.all?.skill_vs_baseline) < 0 }">{{ r.model === data.baseline_model ? 'базовая' : gain(r.all?.skill_vs_baseline) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <details class="card">
          <summary>Как читать метрики и ограничения</summary>
          <p><b>WAPE</b> – сумма абсолютных ошибок, делённая на сумму фактических значений (доля «промаха» от объёма).
            <b>WAPE недель</b> – то же для недельных сумм. Суточные значения сильно шумят, а решения принимаются по недельному объёму.
            <b>MASE</b> – ошибка относительно наивного прогноза внутри истории ряда. Значение меньше 1 означает, что модель лучше простого повтора.
            <b>Смещение</b> – средняя ошибка (плюс – завышение). <b>Против базовой</b> – насколько модель снижает WAPE
            относительно базовой. Это главный показатель качества, потому что низкий WAPE сам по себе бывает и у базовой модели.</p>
          <p>Проверка выполняется на расширяющемся окне. Модель обучается только на данных до точки отсчёта и прогнозирует
            следующие периоды. Будущие значения ей недоступны.</p>
          <p v-if="!isMonthly"><b>Ограничение данных.</b> История до начала ежедневного сбора собрана из полного среза, где закрытых вакансий уже нет.
            Уровень восстановлен по кривой дожития вакансий, оценённой на архиве портала за 2018–2021 годы. На самом архиве такая поправка
            снижает ошибку восстановленной истории по недельным суммам с 70 до 20 %. Остаточная неточность в старых днях сохраняется,
            поэтому выводы по абсолютным значениям прошлых месяцев делайте осторожно (<code>docs/research/forecastability_sources.md</code>).</p>
          <p v-else>Ряды субъектов Росстата – выборочное обследование с заметной погрешностью, поэтому прогнозируются только
            Российская Федерация и федеральные округа.</p>
          <p v-for="m in data.models" :key="m.code" v-show="usedModels.includes(m.code)"><b>{{ m.name }}.</b> {{ m.description }}</p>
        </details>
      </template>
    </section>`,
};

// Журнал расчётов для вкладки «ETL-конвейер»
export const ForecastRunsCard = {
  setup() {
    const runs = ref([]);
    const error = ref('');
    const notice = ref('');
    let timer = null;
    const STATUS = { running: 'Выполняется', success: 'Успешно', failed: 'Ошибка', insufficient_data: 'Недостаточно данных' };
    const targets = ref([]);
    const target = ref('new_dpo_vacancies');
    async function load() {
      try {
        runs.value = await api('GET', '/api/forecast/runs?limit=8');
        if (!targets.value.length) targets.value = (await api('GET', '/api/forecast/latest')).targets || [];
      } catch (e) { error.value = e.message; }
    }
    async function start() {
      error.value = ''; notice.value = '';
      try {
        await api('POST', `/api/forecast/runs?target=${encodeURIComponent(target.value)}`);
        notice.value = 'Расчёт прогноза запущен (1–3 минуты)';
        await load();
      } catch (e) { error.value = e.message; }
    }
    onMounted(() => { load(); timer = setInterval(load, 5000); });
    onUnmounted(() => clearInterval(timer));
    const running = computed(() => runs.value.some(r => r.status === 'running'));
    const targetName = (code) => targets.value.find(t => t.code === code)?.name || code;
    return { runs, error, notice, start, running, STATUS, formatDateTime, formatDate, targets, target, targetName };
  },
  template: `
    <div class="card">
      <div class="section-head"><h3>Прогнозное ядро</h3>
        <div class="filters compact">
          <label>Показатель<select v-model="target"><option v-for="t in targets" :key="t.code" :value="t.code">{{ t.name }}</option></select></label>
          <button class="primary" :disabled="running" @click="start">{{ running ? 'Рассчитывается…' : 'Пересчитать прогноз' }}</button>
        </div>
      </div>
      <p class="hint">Пересчёт после загрузок вакансий и Росстата.</p>
      <p v-if="error" class="error">{{ error }}</p><p v-if="notice" class="notice">{{ notice }}</p>
      <div class="table-wrap"><table>
        <thead><tr><th>№</th><th>Показатель</th><th>Повод</th><th>Статус</th><th>Начало</th><th>Длительность</th><th>Рядов</th><th>Факт до</th><th>Модель</th><th>Итог</th></tr></thead>
        <tbody>
          <tr v-for="r in runs" :key="r.id">
            <td>{{ r.id }}</td><td>{{ targetName(r.target) }}</td>
            <td>{{ r.trigger_type === 'manual' ? 'вручную' + (r.requested_by ? ' (' + r.requested_by + ')' : '') : 'после загрузки №' + r.load_run_id }}</td>
            <td><span class="status" :class="{ 'st-success': r.status === 'success', 'st-failed': r.status === 'failed', 'st-running': r.status === 'running', 'st-partial': r.status === 'insufficient_data' }">{{ STATUS[r.status] }}</span></td>
            <td class="nowrap">{{ formatDateTime(r.started_at) }}</td><td>{{ Math.round(r.duration_sec) }} с</td>
            <td>{{ r.series_count ?? '–' }}</td><td>{{ formatDate(r.last_actual_day) }}</td><td>{{ r.selected_model_name || '–' }}</td>
            <td class="details">{{ r.message }}</td>
          </tr>
          <tr v-if="!runs.length"><td colspan="10" class="muted empty">Расчётов не было</td></tr>
        </tbody>
      </table></div>
    </div>`,
};
