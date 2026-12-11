// Вкладки инженера данных. Источники, конвейер, логи.
import { ref, reactive, computed, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { api, formatDateTime } from '/static/api.js';
import { ForecastRunsCard } from '/static/forecast.js';
import { PkUploadDialog } from '/static/pk_upload.js';

export const STATUS = {
  queued: { title: 'В очереди', cls: 'st-queued' },
  running: { title: 'Выполняется', cls: 'st-running' },
  success: { title: 'Успешно', cls: 'st-success' },
  partial: { title: 'С отклонениями', cls: 'st-partial' },
  failed: { title: 'Ошибка', cls: 'st-failed' },
  cancelled: { title: 'Отменена', cls: 'st-queued' },
};
const ACCESS = { api: 'API', file_archive: 'Архив файлов', file: 'Файл' };
const TRIGGER = { manual: 'Вручную', schedule: 'По расписанию' };

export function formatDuration(sec) {
  if (sec == null) return '–';
  const s = Math.round(sec);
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
  return `${value.toFixed(digits).replace('.', ',')} ${units[i]}`;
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
  components: { StatusBadge, PkUploadDialog },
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
      notice.value = `Загрузка ${s.name} поставлена в очередь (запуск №${run_id}). Ход выполнения можно посмотреть на вкладке «ETL-конвейер».`;
    });
    // Готовые варианты параметров запуска
    const PARAM_HINTS = {
      rosstat_labour: [
        { params: { force: true }, title: 'Разобрать книги Росстата повторно',
          text: 'Когда файлы на сайте не менялись, но обновилась программа (исправлен разбор или справочник территорий). Без параметра неизменившийся файл пропускается.' },
      ],
      trudvsem_vacancies: [
        { params: { import_dir: 'C:\\User Data\\Универ\\4-ый курс\\Проект\\dpo-monitor\\data\\collector\\trudvsem' }, title: 'Импорт файлов сборщика',
          text: 'Загружает файлы, накопленные внешним сборщиком. Уже загруженные файлы пропускаются, поэтому папку можно указывать каждый раз целиком. Укажите путь к папке trudvsem со сборщиком.' },
        { params: { full: true }, title: 'Полный срез',
          text: 'Все опубликованные вакансии (около 5 часов). Нужен для закрытия исчезнувших вакансий. Сам выполняется раз в 30 дней.' },
        { params: { date_from: '2026-09-16T10:00:00', date_to: '2026-09-16T11:00:00' }, title: 'Выборочное окно',
          text: 'Вакансии, изменённые за указанный период (время UTC). Подходит для проверки и досборки. Метку загрузки не сдвигает.' },
        { params: { reclassify: true }, title: 'Пересчитать признаки',
          text: 'Заново определяет требования ДПО и профобучения у всех загруженных вакансий, не обращаясь к порталу. После обновления словаря выполняется само при следующей загрузке.' },
      ],
      minobr_1pk: [
        { params: { years: [2024, 2025] }, title: 'Своды за выбранные годы',
          text: 'Без параметра загружается только последний опубликованный год. Доступны своды с 2014 года. Проще загрузить год в блоке «Своды 1-ПК по годам» под таблицей.' },
        { params: { force: true }, title: 'Обработать архив повторно', text: 'Когда архив не менялся, но обновилась программа.' },
      ],
      cbr_key_rate: [
        { params: { date_from: '2024-01-01', date_to: '2024-12-31' }, title: 'Перезагрузка периода',
          text: 'Повторно получает ставку за указанные даты. Метку загрузки не сдвигает.' },
      ],
      prod_calendar: [
        { params: { years: [2026, 2027] }, title: 'Календарь выбранных лет',
          text: 'Без параметра загружаются недостающие годы, текущий и следующий.' },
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
    const toggle = (s) => act(() => api('PATCH', `/api/etl/sources/${s.code}`, { is_enabled: !s.is_enabled }),
      s.is_enabled ? `Источник ${s.name} отключён` : `Источник ${s.name} включён`);
    function startEdit(s) { editing.value = { code: s.code, name: s.name, cron: s.schedule_cron || '' }; }
    async function saveSchedule() {
      const e = editing.value;
      const body = e.cron.trim() ? { schedule_cron: e.cron } : { clear_schedule: true };
      if (await act(() => api('PATCH', `/api/etl/sources/${e.code}`, body), 'Расписание сохранено')) editing.value = null;
    }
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
                    label: `${y}${loaded.has(y) ? ' – загружен' : onSite === false ? ' – нет на сайте' : ''}` });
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
        pkRun.value = { year, state: 'error', text: r.error_message || 'Загрузка завершилась ошибкой. Подробности на вкладке «ETL-конвейер».' };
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
    return { sources, error, notice, editing, run, toggle, startEdit, saveSchedule, formatDateTime, ACCESS,
             paramsFor, startParams, runWithParams, PARAM_HINTS, paramText,
             pk, pkYear, pkYears, pkRun, pkLoadedText, loadPkYear, pkUpload, openPkUpload, pkUploadStarted };
  },
  template: `
    <section>
      <h2>Источники</h2>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>
      <div class="table-wrap">
        <table class="sources">
          <thead><tr><th class="col-source">Источник</th><th class="col-access">Получение</th><th>Расписание</th><th>Последняя загрузка</th><th>Загружено до</th><th></th></tr></thead>
          <tbody>
            <template v-for="s in sources" :key="s.code">
            <tr :class="{ disabled: !s.is_enabled, 'has-failure': s.failure }">
              <td class="col-source"><div>{{ s.name }}</div><div class="hint">{{ s.description }}</div></td>
              <td class="col-access">{{ ACCESS[s.access_method] }}, {{ s.data_format.toUpperCase() }}<div class="hint">{{ s.update_frequency }}</div></td>
              <td class="nowrap">
                <code v-if="s.schedule_cron">{{ s.schedule_cron }}</code><span v-else class="muted">{{ s.auto_check ? 'автоимпорт' : 'вручную' }}</span>
                <div class="hint" v-if="s.auto_check">{{ s.auto_check }}</div>
                <div class="hint" v-if="s.is_enabled && s.next_run_at">{{ s.schedule_cron ? 'следующий запуск' : 'следующая проверка' }} {{ formatDateTime(s.next_run_at) }}</div>
                <div class="hint" v-if="!s.is_enabled">источник отключён</div>
              </td>
              <td class="nowrap"><StatusBadge :status="s.last_status" /><div class="hint">{{ formatDateTime(s.last_finished_at) }}</div></td>
              <td class="nowrap">{{ s.watermark || '–' }}</td>
              <td class="actions">
                <button class="primary" :disabled="!s.is_enabled || s.last_status === 'running' || s.last_status === 'queued'" @click="run(s)">Запустить</button>
                <button :disabled="!s.is_enabled || s.last_status === 'running' || s.last_status === 'queued'" @click="startParams(s)" title="Запуск с параметрами">…</button>
                <button @click="startEdit(s)">Расписание</button>
                <button @click="toggle(s)">{{ s.is_enabled ? 'Отключить' : 'Включить' }}</button>
              </td>
            </tr>
            <tr v-if="s.failure" class="failure-row">
              <td colspan="6">
                <div class="failure-note" :class="s.failure.retry_mode === 'retry' ? 'lvl-warning' : 'lvl-error'">
                  <div>{{ s.failure.message }}</div>
                  <div class="hint details" v-if="s.failure.error">Запуск №{{ s.failure.run_id }}. {{ s.failure.error }}</div>
                </div>
              </td>
            </tr>
            </template>
          </tbody>
        </table>
      </div>
      <div v-if="pk" class="card pk-years">
        <h3>Своды 1-ПК по годам</h3>
        <p class="hint">Новый свод система проверяет сама раз в месяц. Свод за другой год можно загрузить здесь.
          Доступны своды с {{ pk.min_year }} года. Своды 2014–2017 годов опубликованы только по Российской Федерации, без округов и субъектов.</p>
        <p>Загружены своды за годы {{ pkLoadedText }}.
          <span class="hint" v-if="pk.site_years">На сайте Минобрнауки при проверке {{ formatDateTime(pk.site_checked_at) }} найдены своды за {{ Math.min(...pk.site_years) }}–{{ Math.max(...pk.site_years) }} годы.</span></p>
        <form class="inline-form" @submit.prevent="loadPkYear">
          <label>Год<select v-model.number="pkYear" :disabled="pkRun && pkRun.state === 'running'">
            <option v-for="y in pkYears" :key="y.year" :value="y.year">{{ y.label }}</option>
          </select></label>
          <button class="primary" :disabled="!pkYear || (pkRun && pkRun.state === 'running')">Загрузить свод</button>
        </form>
        <p v-if="pkRun" :class="{ error: pkRun.state === 'error', notice: pkRun.state === 'done', hint: pkRun.state === 'running' }">{{ pkRun.text }}</p>
        <div v-if="pk.blocked && pk.blocked.year && !(pkRun && pkRun.state === 'running')" class="notice-block">
          <p class="error">Свод за {{ pk.blocked.year }} год: данные не доступны (загрузка №{{ pk.blocked.run_id }}). Попробуйте скачать вручную.</p>
          <button class="primary" @click="openPkUpload(pk.blocked.year, pk.blocked.run_id)">Скачать вручную</button>
        </div>
        <button v-else-if="pkRun && pkRun.state === 'error' && pkRun.year" @click="openPkUpload(pkRun.year)">Скачать вручную</button>
        <PkUploadDialog v-if="pkUpload" :year="pkUpload.year" :run-id="pkUpload.runId" @close="pkUpload = null" @started="pkUploadStarted" />
      </div>
      <form v-if="paramsFor" class="card form-grid" @submit.prevent="runWithParams">
        <h3>Запуск «{{ paramsFor.source.name }}» с параметрами</h3>
        <label style="grid-column: 1 / -1">Параметры (JSON)<input v-model="paramsFor.text"></label>
        <div v-if="PARAM_HINTS[paramsFor.source.code]" class="param-hints">
          <div v-for="h in PARAM_HINTS[paramsFor.source.code]" :key="h.title" class="param-hint">
            <div><b>{{ h.title }}.</b> {{ h.text }}<div><code>{{ paramText(h.params) }}</code></div></div>
            <button type="button" @click="paramsFor.text = paramText(h.params); paramsFor.error = ''">Подставить</button>
          </div>
        </div>
        <p v-else class="hint">Параметры для этого источника не предусмотрены. Запускайте кнопкой «Запустить».</p>
        <p v-if="paramsFor.error" class="error">{{ paramsFor.error }}</p>
        <div class="buttons"><button class="primary">Запустить</button><button type="button" @click="paramsFor = null">Отмена</button></div>
      </form>
      <form v-if="editing" class="card form-grid" @submit.prevent="saveSchedule">
        <h3>Расписание «{{ editing.name }}»</h3>
        <label>Выражение cron<input v-model="editing.cron" placeholder="пусто, если только вручную"></label>
        <p class="hint">Пять полей по порядку – минута, час, день месяца, месяц, день недели. Например, <code>30 16 * * 1-5</code> означает запуск в 16:30 по будням.</p>
        <div class="buttons"><button class="primary">Сохранить</button><button type="button" @click="editing = null">Отмена</button></div>
      </form>
    </section>`,
};

// Журнал загрузок
export const PipelineTab = {
  components: { StatusBadge, ForecastRunsCard, PkUploadDialog },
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
      if (!confirm(`Отменить запуск №${run.id}? Незавершённая запись данных будет откатана.`)) return;
      try { await api('POST', `/api/etl/runs/${run.id}/cancel`); await load(); } catch (e) { error.value = e.message; }
    }
    onMounted(async () => { try { sources.value = await api('GET', '/api/etl/sources'); } catch { /* список фильтра */ } });
    usePolling(load, 3000);
    const summary = computed(() => {
      const done = runs.value.filter(r => r.finished_at);
      return {
        total: runs.value.length,
        failed: runs.value.filter(r => r.status === 'failed').length,
        active: runs.value.filter(r => r.status === 'running' || r.status === 'queued').length,
        avg: done.length ? done.reduce((a, r) => a + Number(r.duration_sec || 0), 0) / done.length : null,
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
    return { runs, sources, filter, selected, error, load, open, cancel, summary, formatDateTime, formatDuration, formatBytes,
             formatSpeed, formatTotal, TRIGGER, STATUS, uploadYear, uploading, uploadStarted };
  },
  template: `
    <section>
      <div class="section-head"><h2>ETL-конвейер</h2><button @click="load">Обновить</button></div>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="filters">
        <label>Источник<select v-model="filter.source" @change="load"><option value="">все</option><option v-for="s in sources" :value="s.code">{{ s.name }}</option></select></label>
        <label>Статус<select v-model="filter.status" @change="load"><option value="">все</option><option v-for="(v, k) in STATUS" :value="k">{{ v.title }}</option></select></label>
        <div class="kpi"><span>{{ summary.total }}</span>запусков</div>
        <div class="kpi"><span>{{ summary.active }}</span>активных</div>
        <div class="kpi"><span :class="{ 'text-danger': summary.failed }">{{ summary.failed }}</span>с ошибкой</div>
        <div class="kpi"><span>{{ formatDuration(summary.avg) }}</span>средняя длительность</div>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>№</th><th>Источник</th><th>Запуск</th><th>Статус</th><th>Начало</th><th>Длительность</th><th title="Во время загрузки текущая, после – средняя за время скачивания">Скорость</th><th>Загружено</th><th title="Полный объём загрузки. «≈» – оценка по скачанной части">Объём</th><th>Получено</th><th>Новых</th><th>Изменено</th><th>Отклонено</th></tr></thead>
          <tbody>
            <tr v-for="r in runs" :key="r.id" class="clickable" :class="{ selected: selected && selected.id === r.id }" @click="open(r)">
              <td>{{ r.id }}</td><td>{{ r.source_name }}</td>
              <td class="nowrap">{{ TRIGGER[r.trigger_type] }}<div class="hint" v-if="r.requested_by">{{ r.requested_by }}</div></td>
              <td><StatusBadge :status="r.status" :message="r.error_message" /><div class="hint" v-if="r.error_title">{{ r.error_title }}</div></td>
              <td class="nowrap">{{ formatDateTime(r.started_at || r.queued_at) }}</td>
              <td class="nowrap">{{ formatDuration(r.duration_sec) }}</td>
              <td class="nowrap">{{ formatSpeed(r.speed_bps) }}</td>
              <td class="nowrap">{{ formatBytes(r.bytes_received) }}</td>
              <td class="nowrap">{{ formatTotal(r) }}</td>
              <td>{{ r.records_received }}</td><td>{{ r.records_inserted }}</td><td>{{ r.records_updated }}</td><td>{{ r.records_rejected }}</td>
            </tr>
            <tr v-if="!runs.length"><td colspan="13" class="muted">Запусков пока не было. Запустите загрузку на вкладке «Источники».</td></tr>
          </tbody>
        </table>
      </div>
      <div v-if="selected" class="card">
        <PkUploadDialog v-if="uploading && uploadYear" :year="uploadYear" :run-id="selected.id" @close="uploading = false" @started="uploadStarted" />
        <div class="section-head"><h3>Запуск №{{ selected.id }}, {{ selected.source_name }}</h3>
          <div class="buttons">
            <button v-if="selected.status === 'running' || selected.status === 'queued'" class="danger" @click="cancel(selected)">Отменить</button>
            <button v-if="uploadYear" class="primary" @click="uploading = true">Скачать вручную</button>
            <button @click="selected = null">Закрыть</button>
          </div>
        </div>
        <dl class="props">
          <dt>Статус</dt><dd><StatusBadge :status="selected.status" :message="selected.error_message" /></dd>
          <dt>Метка до / после</dt><dd>{{ selected.watermark_before || '–' }} → {{ selected.watermark_after || '–' }}</dd>
          <dt>Без изменений</dt><dd>{{ selected.records_unchanged }}</dd>
          <dt v-if="Object.keys(selected.params).length">Параметры</dt><dd v-if="Object.keys(selected.params).length"><code>{{ JSON.stringify(selected.params) }}</code></dd>
          <dt v-if="selected.error_title">Причина</dt><dd v-if="selected.error_title">{{ selected.error_title }}</dd>
          <dt v-if="selected.error_action">Что делать</dt><dd v-if="selected.error_action">{{ selected.error_action }}</dd>
          <dt v-if="selected.error_message">Ошибка</dt><dd v-if="selected.error_message" class="text-danger">{{ selected.error_message }}</dd>
        </dl>
        <div class="log">
          <div v-for="(l, i) in selected.log" :key="i" :class="'lvl-' + l.level"><span class="muted">{{ formatDateTime(l.logged_at) }}</span> {{ l.level }} {{ l.message }}</div>
        </div>
      </div>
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
    return { mode, level, rows, lines, error, load, formatDateTime };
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
              <td :class="'lvl-' + r.level">{{ r.level }}</td>
              <td>{{ r.source_name }}</td><td>№{{ r.run_id }}</td>
              <td class="details">{{ r.message }}</td>
            </tr>
            <tr v-if="!rows.length"><td colspan="5" class="muted">Сообщений нет</td></tr>
          </tbody>
        </table>
      </div>
      <div v-else class="log tall"><div v-for="(l, i) in lines" :key="i" :class="{ 'lvl-ERROR': l.includes(' ERROR '), 'lvl-WARNING': l.includes(' WARNING ') }">{{ l }}</div></div>
    </section>`,
};
