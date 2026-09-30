// Вкладки инженера данных. Источники, конвейер, логи.
import { ref, reactive, computed, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { api, formatDateTime } from '/static/api.js';
import { ForecastRunsCard } from '/static/forecast.js';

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

export function usePolling(fn, ms) {
  let timer = null;
  onMounted(() => { fn(); timer = setInterval(fn, ms); });
  onUnmounted(() => clearInterval(timer));
}

export const StatusBadge = {
  props: ['status'],
  template: `<span v-if="status" class="status" :class="STATUS[status]?.cls">{{ STATUS[status]?.title || status }}</span><span v-else class="muted">–</span>`,
  setup() { return { STATUS }; },
};

// Источники
export const SourcesTab = {
  components: { StatusBadge },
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
          text: 'Без параметра загружается только последний опубликованный год. Доступны 2019–2025 (ZIP).' },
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
    usePolling(load, 10000);
    return { sources, error, notice, editing, run, toggle, startEdit, saveSchedule, formatDateTime, ACCESS,
             paramsFor, startParams, runWithParams, PARAM_HINTS, paramText };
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
            <tr v-for="s in sources" :key="s.code" :class="{ disabled: !s.is_enabled }">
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
          </tbody>
        </table>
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
  components: { StatusBadge, ForecastRunsCard },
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
    return { runs, sources, filter, selected, error, load, open, cancel, summary, formatDateTime, formatDuration, TRIGGER, STATUS };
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
          <thead><tr><th>№</th><th>Источник</th><th>Запуск</th><th>Статус</th><th>Начало</th><th>Длительность</th><th>Получено</th><th>Новых</th><th>Изменено</th><th>Отклонено</th></tr></thead>
          <tbody>
            <tr v-for="r in runs" :key="r.id" class="clickable" :class="{ selected: selected && selected.id === r.id }" @click="open(r)">
              <td>{{ r.id }}</td><td>{{ r.source_name }}</td>
              <td class="nowrap">{{ TRIGGER[r.trigger_type] }}<div class="hint" v-if="r.requested_by">{{ r.requested_by }}</div></td>
              <td><StatusBadge :status="r.status" /></td>
              <td class="nowrap">{{ formatDateTime(r.started_at || r.queued_at) }}</td>
              <td class="nowrap">{{ formatDuration(r.duration_sec) }}</td>
              <td>{{ r.records_received }}</td><td>{{ r.records_inserted }}</td><td>{{ r.records_updated }}</td><td>{{ r.records_rejected }}</td>
            </tr>
            <tr v-if="!runs.length"><td colspan="10" class="muted">Запусков пока не было. Запустите загрузку на вкладке «Источники».</td></tr>
          </tbody>
        </table>
      </div>
      <div v-if="selected" class="card">
        <div class="section-head"><h3>Запуск №{{ selected.id }}, {{ selected.source_name }}</h3>
          <div class="buttons">
            <button v-if="selected.status === 'running' || selected.status === 'queued'" class="danger" @click="cancel(selected)">Отменить</button>
            <button @click="selected = null">Закрыть</button>
          </div>
        </div>
        <dl class="props">
          <dt>Статус</dt><dd><StatusBadge :status="selected.status" /></dd>
          <dt>Метка до / после</dt><dd>{{ selected.watermark_before || '–' }} → {{ selected.watermark_after || '–' }}</dd>
          <dt>Без изменений</dt><dd>{{ selected.records_unchanged }}</dd>
          <dt v-if="Object.keys(selected.params).length">Параметры</dt><dd v-if="Object.keys(selected.params).length"><code>{{ JSON.stringify(selected.params) }}</code></dd>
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
