// Вкладки инженера данных. Источники, конвейер, логи.
import { ref, reactive, computed, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { api, cronBuild, cronParts, cronText, formatDateTime, formatMark } from '/static/api.js';
import { logLine, serverOffset, withZone, zone, zoneName } from '/static/time.js';
import { decimal, num, word } from '/static/charts.js';
import { Help, Drawer, MoreMenu, ask } from '/static/ui.js';
import { ForecastRunsCard } from '/static/forecast.js';
import { PkUploadDialog } from '/static/pk_upload.js';

export const STATUS = {
  queued: { title: 'В очереди', cls: 'st-queued' },
  running: { title: 'Выполняется', cls: 'st-running' },
  success: { title: 'Успешно', cls: 'st-success' },
  partial: { title: 'С отклонениями', cls: 'st-partial' },
  failed: { title: 'Ошибка', cls: 'st-failed' },
  cancelled: { title: 'Отменена', cls: 'st-queued' },
  // Внешний сборщик: полный срез идёт частями несколько дней, прерванный сбор продолжается со скачанных частей
  paused: { title: 'Продолжится', cls: 'st-queued' }, interrupted: { title: 'Прервана', cls: 'st-queued' },
};
const ACCESS = { api: 'API', file_archive: 'Архив файлов', file: 'Файл' };
const TRIGGER = { manual: 'Вручную', schedule: 'По расписанию' };

export function formatDuration(sec) {
  if (sec == null) return '–';
  const s = Math.round(sec);
  if (s >= 3600) return `${Math.floor(s / 3600)} ч ${Math.floor(s % 3600 / 60)} мин`;
  return s < 60 ? `${s} с` : `${Math.floor(s / 60)} мин ${s % 60} с`;
}

// Объём с единицей по величине, чтобы запись помещалась в узкую колонку
export function formatBytes(bytes) {
  if (bytes == null || !(bytes > 0)) return '–';
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let value = Number(bytes);
  let i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i += 1; }
  const digits = i === 0 || value >= 100 ? 0 : 1;
  return `${decimal(value.toFixed(digits))} ${units[i]}`;
}

export function formatSpeed(bps) {
  return bps > 0 ? `${formatBytes(bps)}/с` : '–';
}

function formatTotal(run) {
  if (!(run.bytes_total > 0)) return '–';
  return (run.bytes_total_estimated ? '≈ ' : '') + formatBytes(run.bytes_total);
}

export function usePolling(fn, ms) {
  let timer = null;
  onMounted(() => { fn(); timer = setInterval(fn, ms); });
  onUnmounted(() => clearInterval(timer));
}

// Загрузка, прерванная остановкой программы, хранится как отменённая с этим сообщением
export const INTERRUPTED = 'Прервано остановкой системы';

export const StatusBadge = {
  props: ['status', 'message'],
  template: `<span v-if="status" class="status" :class="STATUS[status]?.cls">{{ title }}</span><span v-else class="muted">–</span>`,
  setup(props) {
    const title = computed(() => (props.status === 'cancelled' && props.message === INTERRUPTED
      ? 'Прервана' : STATUS[props.status]?.title || props.status));
    return { STATUS, title };
  },
};

// Источники
export const SourcesTab = {
  components: { StatusBadge, PkUploadDialog, Help, Drawer, MoreMenu },
  setup() {
    const sources = ref([]);
    const error = ref('');
    const notice = ref('');
    const editing = ref(null);

    async function load() {
      try { sources.value = await api('GET', '/api/etl/sources'); } catch (e) { error.value = e.message; }
    }
    async function act(fn, message) {
      error.value = ''; notice.value = '';
      try { await fn(); if (message) notice.value = message; await load(); return true; }
      catch (e) { error.value = e.message; return false; }
    }
    const paramsFor = ref(null);
    const run = (s, params = {}) => act(async () => {
      const { run_id } = await api('POST', `/api/etl/sources/${s.code}/runs`, { params });
      notice.value = `Загрузка поставлена в очередь, запуск №${run_id}.`;
    });
    // Готовые варианты параметров запуска. Папку сборщика подставляет сервер
    const hints = (s) => (PARAM_HINTS[s.code] || []).concat(s.collector_directory
      ? [{ params: { import_dir: s.collector_directory }, title: 'Импорт файлов сборщика', text: 'Импорт файлов сборщика, загруженные пропускаются.' }] : []);
    const PARAM_HINTS = {
      rosstat_labour: [
        { params: { force: true }, title: 'Разобрать книги Росстата повторно',
          text: 'Повторный разбор файла после обновления программы.' },
      ],
      rosstat_vacant: [
        { params: { years: [2024, 2025] }, title: 'Вакантные места за выбранные годы',
          text: 'Кварталы указанных лет, в ЕМИСС с 2017 года.' },
      ],
      trudvsem_vacancies: [
        { params: { full: true }, title: 'Полный срез',
          text: 'Все вакансии портала, около 5 часов.' },
        { params: { date_from: '2026-09-16T10:00:00', date_to: '2026-09-16T11:00:00' }, title: 'Выборочное окно',
          text: 'Вакансии за период (UTC), метка не сдвигается.' },
        { params: { reclassify: true }, title: 'Пересчитать признаки',
          text: 'Пересчёт признаков ДПО без обращения к порталу.' },
      ],
      minobr_1pk: [
        { params: { years: [2024, 2025] }, title: 'Своды за выбранные годы',
          text: 'Своды за указанные годы.' },
        { params: { force: true }, title: 'Обработать архив повторно', text: 'Повторный разбор архива после обновления программы.' },
      ],
      cbr_key_rate: [
        { params: { date_from: '2024-01-01', date_to: '2024-12-31' }, title: 'Перезагрузка периода',
          text: 'Ставка за указанные даты.' },
      ],
      prod_calendar: [
        { params: { years: [2026, 2027] }, title: 'Календарь выбранных лет',
          text: 'Недостающие, текущий и следующий годы.' },
      ],
    };
    const paramText = (params) => JSON.stringify(params);
    function startParams(s) { paramsFor.value = { source: s, text: '{}', error: '' }; }
    async function runWithParams() {
      let params;
      try { params = JSON.parse(paramsFor.value.text || '{}'); }
      catch { paramsFor.value.error = 'Параметры должны быть в формате JSON'; return; }
      const source = paramsFor.value.source;
      paramsFor.value = null;
      await run(source, params);
    }
    async function toggle(s) {
      if (s.is_enabled && !(await ask({ title: `Отключить источник «${s.name}»?`, danger: true, action: 'Отключить',
        text: 'Загрузки по расписанию и вручную остановятся, загруженные данные останутся.' }))) return;
      act(() => api('PATCH', `/api/etl/sources/${s.code}`, { is_enabled: !s.is_enabled }),
        s.is_enabled ? `Источник «${s.name}» отключён.` : `Источник «${s.name}» включён.`);
    }
    function startEdit(s) { editing.value = { code: s.code, name: s.name, ...cronParts(s.schedule_cron) }; }
    const cronDraft = computed(() => (editing.value ? cronBuild(editing.value) : ''));
    const cronHint = computed(() => {
      const clock = `по часам компьютера (${zoneName(serverOffset.value ?? zone.value * 60)})`;
      if (editing.value.mode === 'custom') return `Минута, час, день, месяц, день недели ${clock}.`;
      if (cronDraft.value === null) return `Этот запуск ${clock} приходится на другой месяц. Выберите другое число или время.`;
      return cronDraft.value ? `Загрузка будет запускаться ${cronText(cronDraft.value)} (${zoneName(zone.value * 60)}).` : 'Источник загружается только вручную.';
    });
    async function saveSchedule() {
      const e = editing.value;
      if (cronDraft.value === null) return;
      const body = cronDraft.value ? { schedule_cron: cronDraft.value } : { clear_schedule: true };
      if (await act(() => api('PATCH', `/api/etl/sources/${e.code}`, body), `Расписание источника «${e.name}» сохранено.`)) editing.value = null;
    }
    const active = (s) => s.last_status === 'running' || s.last_status === 'queued';
    const more = (s) => [
      ...(s.is_enabled && !active(s) ? [{ title: 'Запустить с параметрами', run: () => startParams(s) }] : []),
      { title: 'Изменить расписание', run: () => startEdit(s) },
      { title: s.is_enabled ? 'Отключить источник' : 'Включить источник', run: () => toggle(s), danger: s.is_enabled }];
    const nothingLoaded = computed(() => sources.value.length > 0 && sources.value.every(s => !s.last_success_at));
    // Своды 1-ПК по годам. Загрузка выбранного года и её итог, ошибки параметров приходят сразу, отсутствие свода – по итогу загрузки
    const pk = ref(null);
    const pkYear = ref(null);
    const pkRun = ref(null);
    let pkTimer = null;
    async function loadPk() {
      try {
        pk.value = await api('GET', '/api/etl/sources/minobr_1pk/years');
        if (pkYear.value === null) {
          const missing = pkYears.value.find(y => !y.loaded && y.onSite !== false);
          pkYear.value = (missing || pkYears.value[0])?.year ?? null;
        }
      } catch { pk.value = null; }
    }
    const pkYears = computed(() => {
      const p = pk.value;
      if (!p) return [];
      const loaded = new Map(p.loaded.map(r => [r.year, r]));
      const list = [];
      for (let y = p.max_year; y >= p.min_year; y--) {
        const onSite = p.site_years ? p.site_years.includes(y) : null;
        list.push({ year: y, loaded: loaded.get(y) || null, onSite,
                    label: `${y}${y <= 2017 ? ' (только РФ)' : ''}${loaded.has(y) ? ' – загружен' : onSite === false ? ' – нет на сайте' : ''}` });
      }
      return list;
    });
    const pkLoadedText = computed(() => {
      const years = (pk.value?.loaded || []).map(r => r.year);
      return years.length ? years.join(', ') : 'нет';
    });
    async function loadPkYear() {
      const year = pkYear.value;
      clearInterval(pkTimer);
      pkRun.value = { year, state: 'running', text: `Загрузка свода за ${year} год. Обычно она занимает 2–3 минуты.` };
      try {
        const { run_id } = await api('POST', '/api/etl/sources/minobr_1pk/runs', { params: { years: [year] } });
        pkTimer = setInterval(() => watchPkRun(run_id, year), 3000);
      } catch (e) {
        pkRun.value = { year, state: 'error', text: e.message };
      }
    }
    async function watchPkRun(runId, year) {
      let r;
      try { r = await api('GET', `/api/etl/runs/${runId}`); } catch { return; }
      if (['queued', 'running'].includes(r.status)) return;
      clearInterval(pkTimer);
      if (r.status === 'success' || r.status === 'partial') {
        const changed = r.records_inserted + r.records_updated;
        pkRun.value = { year, state: 'done', text: changed
          ? `Свод за ${year} год загружен. Новых значений ${r.records_inserted.toLocaleString('ru-RU')}, изменённых ${r.records_updated.toLocaleString('ru-RU')}. Витрины пересчитаны.`
          : `Свод за ${year} год уже загружен, архив на сайте не менялся.` };
      } else {
        pkRun.value = { year, state: 'error', text: `Свод 1-ПК за ${year} г. не загружен. ${r.error_title || 'Ошибка программы.'} Подробности в журнале загрузок.` };
      }
      loadPk();
      load();
    }
    // «Скачать вручную»: год из упавшей загрузки или выбранный в блоке
    const pkUpload = ref(null);
    function openPkUpload(year, runId = null) { pkUpload.value = { year, runId }; }
    function pkUploadStarted(runId) {
      const year = pkUpload.value.year;
      pkUpload.value = null;
      clearInterval(pkTimer);
      pkRun.value = { year, state: 'running', text: `Свод за ${year} год из файла поставлен в загрузку №${runId}. Разбор обычно занимает 2–3 минуты.` };
      pkTimer = setInterval(() => watchPkRun(runId, year), 3000);
    }
    onMounted(loadPk);
    onUnmounted(() => clearInterval(pkTimer));

    usePolling(load, 10000);
    return { sources, error, notice, editing, run, more, active, nothingLoaded, cronHint, saveSchedule, withZone, formatDateTime, formatMark, ACCESS,
             cronText, paramsFor, runWithParams, hints, paramText,
             pk, pkYear, pkYears, pkRun, pkLoadedText, loadPkYear, pkUpload, openPkUpload, pkUploadStarted };
  },
  template: `
    <section>
      <h2>Источники</h2>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>
      <div v-if="nothingLoaded" class="card">
        <h3>С чего начать</h3>
        <ol class="steps">
          <li>Запустите «Производственный календарь» и «Ключевую ставку», они загружаются за секунды.</li>
          <li>Запустите «Своды формы № 1-ПК», затем догрузите прошлые годы в блоке «Своды 1-ПК по годам».</li>
          <li>Запустите «Вакантные места» и «Рынок труда».</li>
          <li>Запустите «Вакансии Работы России». Первая загрузка идёт несколько часов, её можно прерывать.</li>
        </ol>
        <p class="hint">Дальше источники обновляются сами по расписанию.</p>
      </div>
      <div class="table-wrap">
        <table class="sources">
          <thead><tr><th class="col-source">Источник</th><th class="col-access">Получение</th><th>Расписание</th><th>Последняя загрузка</th><th>Загружено до</th><th></th></tr></thead>
          <tbody>
            <template v-for="s in sources" :key="s.code">
            <tr :class="{ disabled: !s.is_enabled, 'has-failure': s.failure }">
              <td class="col-source"><div>{{ s.name }}<Help v-if="s.notes" :text="s.notes" /></div><div class="hint">{{ s.description }}</div></td>
              <td class="col-access">{{ ACCESS[s.access_method] }}, {{ s.data_format.toUpperCase() }}<div class="hint">{{ s.update_frequency }}</div></td>
              <td class="nowrap">
                <span v-if="s.schedule_cron" :title="s.schedule_cron">{{ cronText(s.schedule_cron) }}</span><span v-else class="muted">{{ s.auto_check ? 'автоимпорт' : 'вручную' }}</span>
                <div class="hint" v-if="s.auto_check">{{ s.auto_check }}</div>
                <div class="hint" v-if="s.is_enabled && s.next_run_at">{{ s.schedule_cron ? 'следующий запуск' : 'следующая проверка' }} {{ formatDateTime(s.next_run_at) }}</div>
                <div class="hint" v-if="!s.is_enabled">источник отключён</div>
              </td>
              <td class="nowrap"><StatusBadge :status="s.last_status" /><div class="hint">{{ formatDateTime(s.last_finished_at) }}</div></td>
              <td class="nowrap">{{ formatMark(s.watermark, s.code) }}</td>
              <td class="actions">
                <button class="primary" :disabled="!s.is_enabled || active(s)" @click="run(s)">{{ active(s) ? 'Идёт загрузка' : 'Запустить' }}</button>
                <MoreMenu :items="more(s)" :label="'Ещё действия: ' + s.name" />
              </td>
            </tr>
            <tr v-if="s.failure" class="failure-row">
              <td colspan="6">
                <div class="failure-note" :class="'lvl-' + s.failure.level">
                  <span>{{ withZone(s.failure.message) }}</span>
                  <button v-if="s.failure.upload_year" class="primary" @click="openPkUpload(s.failure.upload_year, s.failure.run_id)">Скачать вручную</button>
                </div>
              </td>
            </tr>
            </template>
          </tbody>
        </table>
      </div>
      <div v-if="pk" class="card pk-years">
        <h3>Своды 1-ПК по годам</h3>
        <p class="hint">Новые своды система ищет сама раз в месяц.</p>
        <p>Загружено: {{ pkLoadedText }}.<span v-if="pk.site_years"> На сайте: {{ Math.min(...pk.site_years) }}–{{ Math.max(...pk.site_years) }}.</span></p>
        <form class="inline-form" @submit.prevent="loadPkYear">
          <label>Год<select v-model.number="pkYear" :disabled="pkRun && pkRun.state === 'running'">
            <option v-for="y in pkYears" :key="y.year" :value="y.year">{{ y.label }}</option>
          </select></label>
          <button class="primary" :disabled="!pkYear || (pkRun && pkRun.state === 'running')">Загрузить свод</button>
        </form>
        <p v-if="pkRun && !(pkRun.state === 'error' && pk.blocked && pk.blocked.year === pkRun.year)"
           :class="{ error: pkRun.state === 'error', notice: pkRun.state === 'done', hint: pkRun.state === 'running' }">{{ pkRun.text }}</p>
        <button v-if="pkRun && pkRun.state === 'error' && pkRun.year && !(pk.blocked && pk.blocked.year === pkRun.year)"
                @click="openPkUpload(pkRun.year)">Скачать вручную</button>
        <PkUploadDialog v-if="pkUpload" :year="pkUpload.year" :run-id="pkUpload.runId" @close="pkUpload = null" @started="pkUploadStarted" />
      </div>
      <Drawer v-if="paramsFor" :title="'Запуск с параметрами: ' + paramsFor.source.name" @close="paramsFor = null"><form class="form-grid" @submit.prevent="runWithParams">
        <label style="grid-column: 1 / -1">Параметры (JSON)<input v-model="paramsFor.text"></label>
        <div v-if="hints(paramsFor.source).length" class="param-hints">
          <div v-for="h in hints(paramsFor.source)" :key="h.title" class="param-hint">
            <div><b>{{ h.title }}.</b> {{ h.text }}<div><code>{{ paramText(h.params) }}</code></div></div>
            <button type="button" @click="paramsFor.text = paramText(h.params); paramsFor.error = ''">Подставить</button>
          </div>
        </div>
        <p v-else class="hint">Параметров нет.</p>
        <p v-if="paramsFor.error" class="error">{{ paramsFor.error }}</p>
        <div class="buttons"><button class="primary">Запустить</button><button type="button" @click="paramsFor = null">Отмена</button></div>
      </form></Drawer>
      <Drawer v-if="editing" :title="'Расписание: ' + editing.name" @close="editing = null"><form class="form-grid" @submit.prevent="saveSchedule">
        <label>Как часто<select v-model="editing.mode">
          <option value="none">только вручную</option><option value="daily">каждый день</option><option value="workdays">по будням</option>
          <option value="weekly">раз в неделю</option><option value="monthly">раз в месяц</option><option value="custom">своё выражение cron</option>
        </select></label>
        <label v-if="editing.mode === 'weekly'">День<select v-model="editing.weekday">
          <option v-for="(d, i) in ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье']" :key="d" :value="String((i + 1) % 7)">{{ d }}</option>
        </select></label>
        <label v-if="editing.mode === 'monthly'">Число<select v-model.number="editing.day"><option v-for="d in 28" :key="d" :value="d">{{ d }}</option></select></label>
        <label v-if="['daily', 'workdays', 'weekly', 'monthly'].includes(editing.mode)">Время<input type="time" v-model="editing.time" required></label>
        <label v-if="editing.mode === 'custom'" style="grid-column: 1 / -1">Выражение cron<input v-model="editing.cron" placeholder="30 16 * * 1-5" required></label>
        <p class="hint">{{ cronHint }}</p>
        <p v-if="error" class="error">{{ error }}</p>
        <div class="buttons"><button class="primary">Сохранить</button><button type="button" @click="editing = null">Отмена</button></div>
      </form></Drawer>
    </section>`,
};

// Журнал загрузок
export const PipelineTab = {
  components: { StatusBadge, ForecastRunsCard, PkUploadDialog, Drawer },
  setup() {
    const runs = ref([]);
    const sources = ref([]);
    const filter = reactive({ source: '', status: '' });
    const selected = ref(null);
    const error = ref('');

    async function load() {
      try {
        const q = new URLSearchParams();
        if (filter.source) q.set('source', filter.source);
        if (filter.status) q.set('status', filter.status);
        runs.value = await api('GET', `/api/etl/runs?${q}`);
        if (selected.value) selected.value = await api('GET', `/api/etl/runs/${selected.value.id}`);
      } catch (e) { error.value = e.message; }
    }
    async function open(run) {
      try { selected.value = await api('GET', `/api/etl/runs/${run.id}`); } catch (e) { error.value = e.message; }
    }
    async function cancel(run) {
      if (!(await ask({ title: `Отменить запуск №${run.id}?`, text: 'Незаконченная запись данных будет отменена, сохранённые части останутся.',
        action: 'Отменить запуск', danger: true }))) return;
      try { await api('POST', `/api/etl/runs/${run.id}/cancel`); await load(); } catch (e) { error.value = e.message; }
    }
    onMounted(async () => { try { sources.value = await api('GET', '/api/etl/sources'); } catch { /* список фильтра */ } });
    usePolling(load, 3000);
    const summary = computed(() => {
      // Медиана успешных загрузок. Среднее портят редкие долгие загрузки и прерванные запуски
      const done = runs.value.filter(r => ['success', 'partial'].includes(r.status)).map(r => Number(r.duration_sec || 0)).sort((a, b) => a - b);
      return {
        total: runs.value.length,
        failed: runs.value.filter(r => r.status === 'failed').length,
        active: runs.value.filter(r => r.status === 'running' || r.status === 'queued').length,
        usual: done.length ? (done[(done.length - 1) >> 1] + done[done.length >> 1]) / 2 : null,
      };
    });
    // Год свода для «Скачать вручную»: у плановой загрузки – год, на котором она остановилась
    const uploadYear = computed(() => {
      const r = selected.value;
      if (!r || r.source_code !== 'minobr_1pk' || r.status !== 'failed' || r.error_kind !== 'blocked') return null;
      return r.params.failed_year || (Array.isArray(r.params.years) ? r.params.years[0] : null);
    });
    const uploading = ref(false);
    async function uploadStarted(runId) {
      uploading.value = false;
      await load();
      open({ id: runId });
    }
    return { runs, sources, filter, selected, error, load, open, cancel, summary, num, word, formatDateTime, formatMark, formatDuration, formatBytes,
             formatSpeed, formatTotal, TRIGGER, STATUS, uploadYear, uploading, uploadStarted };
  },
  template: `
    <section>
      <div class="section-head"><h2>ETL-конвейер</h2><button @click="load">Обновить</button></div>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="filters">
        <label>Источник<select v-model="filter.source" @change="load"><option value="">все</option><option v-for="s in sources" :value="s.code">{{ s.name }}</option></select></label>
        <label>Статус<select v-model="filter.status" @change="load"><option value="">все</option><option v-for="(v, k) in STATUS" :value="k">{{ v.title }}</option></select></label>
        <div class="kpi"><span>{{ summary.total }}</span>{{ word(summary.total, 'запуск', 'запуска', 'запусков') }}</div>
        <div class="kpi"><span>{{ summary.active }}</span>{{ word(summary.active, 'активный', 'активных', 'активных') }}</div>
        <div class="kpi"><span :class="{ 'text-danger': summary.failed }">{{ summary.failed }}</span>с ошибкой</div>
        <div class="kpi" title="Медиана успешных загрузок. Половина короче, половина дольше"><span>{{ formatDuration(summary.usual) }}</span>обычная длительность</div>
      </div>
      <div class="table-wrap">
        <table class="runs">
          <thead><tr><th>№</th><th>Источник</th><th>Запуск</th><th>Статус</th><th>Начало</th><th>Длительность</th><th class="num" title="Скачано из полного объёма и скорость. «≈» – оценка объёма по скачанной части. Во время загрузки скорость текущая, после неё – средняя">Скачано</th><th class="num">Получено</th><th class="num">Новых</th><th class="num">Изменено</th><th class="num">Отклонено</th></tr></thead>
          <tbody>
            <tr v-for="r in runs" :key="r.id" class="clickable" :class="{ selected: selected && selected.id === r.id }" @click="open(r)">
              <td>{{ r.id }}</td><td>{{ r.source_name }}</td>
              <td class="nowrap">{{ TRIGGER[r.trigger_type] }}<div class="hint" v-if="r.requested_by">{{ r.requested_by }}</div></td>
              <td><StatusBadge :status="r.status" :message="r.error_message" /><div class="hint" v-if="r.error_title">{{ r.error_title }}</div></td>
              <td class="nowrap">{{ formatDateTime(r.started_at || r.queued_at) }}</td>
              <td class="nowrap">{{ formatDuration(r.duration_sec) }}</td>
              <td class="num">{{ formatBytes(r.bytes_received) }}<template v-if="r.bytes_total > 0 && Math.abs(r.bytes_total - r.bytes_received) > r.bytes_total / 100"> из {{ formatTotal(r) }}</template><div class="hint" v-if="r.speed_bps > 0">{{ formatSpeed(r.speed_bps) }}</div></td>
              <td class="num">{{ num(r.records_received) }}</td><td class="num">{{ num(r.records_inserted) }}</td><td class="num">{{ num(r.records_updated) }}</td><td class="num">{{ num(r.records_rejected) }}</td>
            </tr>
            <tr v-if="!runs.length"><td colspan="11" class="muted empty">Запусков пока не было.</td></tr>
          </tbody>
        </table>
      </div>
      <PkUploadDialog v-if="selected && uploading && uploadYear" :year="uploadYear" :run-id="selected.id" @close="uploading = false" @started="uploadStarted" />
      <Drawer v-if="selected" :title="'Запуск №' + selected.id + ', ' + selected.source_name" @close="selected = null">
        <div class="buttons" v-if="uploadYear || selected.status === 'running' || selected.status === 'queued'">
          <button v-if="uploadYear" class="primary" @click="uploading = true">Скачать вручную</button>
          <button v-if="selected.status === 'running' || selected.status === 'queued'" class="danger" @click="cancel(selected)">Отменить запуск</button>
        </div>
        <dl class="props">
          <dt>Статус</dt><dd><StatusBadge :status="selected.status" :message="selected.error_message" /></dd>
          <dt>Метка до / после</dt><dd>{{ formatMark(selected.watermark_before, selected.source_code) }} → {{ formatMark(selected.watermark_after, selected.source_code) }}</dd>
          <dt>Без изменений</dt><dd>{{ num(selected.records_unchanged) }}</dd>
          <dt v-if="Object.keys(selected.params).length">Параметры</dt><dd v-if="Object.keys(selected.params).length"><code>{{ JSON.stringify(selected.params) }}</code></dd>
          <dt v-if="selected.error_title">Причина</dt><dd v-if="selected.error_title">{{ selected.error_title }}</dd>
          <dt v-if="selected.error_action">Что делать</dt><dd v-if="selected.error_action">{{ selected.error_action }}</dd>
          <dt v-if="selected.error_message">Ошибка</dt><dd v-if="selected.error_message">
            <span v-if="!selected.error_title" class="text-danger">{{ selected.error_message }}</span>
            <details v-else class="more"><summary>Подробнее</summary><div class="details">{{ selected.error_message }}</div></details></dd>
        </dl>
        <div class="log">
          <div v-for="(l, i) in selected.log" :key="i" :class="'lvl-' + l.level"><span class="muted">{{ formatDateTime(l.logged_at) }}</span> {{ l.message }}</div>
        </div>
      </Drawer>
      <ForecastRunsCard />
    </section>`,
};

// Логи
export const LogsTab = {
  setup() {
    const mode = ref('runs');
    const level = ref('WARNING');
    const rows = ref([]);
    const lines = ref([]);
    const error = ref('');
    async function load() {
      error.value = '';
      try {
        if (mode.value === 'runs') rows.value = await api('GET', `/api/etl/logs?level=${level.value}`);
        else lines.value = (await api('GET', '/api/etl/system-log?lines=500')).lines.reverse();
      } catch (e) { error.value = e.message; }
    }
    usePolling(load, 10000);
    return { mode, level, rows, lines, error, load, formatDateTime, logLine };
  },
  template: `
    <section>
      <div class="section-head"><h2>Логи</h2><button @click="load">Обновить</button></div>
      <div class="filters">
        <label>Журнал<select v-model="mode" @change="load"><option value="runs">Сообщения загрузчиков</option><option value="system">Системный журнал</option></select></label>
        <label v-if="mode === 'runs'">Уровень<select v-model="level" @change="load">
          <option value="ERROR">Только ошибки</option><option value="WARNING">Предупреждения и ошибки</option><option value="INFO">Все сообщения</option>
        </select></label>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
      <div v-if="mode === 'runs'" class="table-wrap">
        <table>
          <thead><tr><th>Время</th><th>Уровень</th><th>Источник</th><th>Запуск</th><th>Сообщение</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td class="nowrap">{{ formatDateTime(r.logged_at) }}</td>
              <td :class="'lvl-' + r.level">{{ { INFO: 'Сведения', WARNING: 'Внимание', ERROR: 'Ошибка' }[r.level] || r.level }}</td>
              <td>{{ r.source_name }}</td><td>№{{ r.run_id }}</td>
              <td class="details">{{ r.message }}</td>
            </tr>
            <tr v-if="!rows.length"><td colspan="5" class="muted empty">Сообщений нет</td></tr>
          </tbody>
        </table>
      </div>
      <div v-else class="log tall"><div v-for="(l, i) in lines" :key="i" :class="{ 'lvl-ERROR': l.includes(' ERROR '), 'lvl-WARNING': l.includes(' WARNING ') }">{{ logLine(l) }}</div></div>
    </section>`,
};
