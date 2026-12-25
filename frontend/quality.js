// Вкладки методиста. Проверки качества, карантин, версии бланка 1-ПК.
import { ref, reactive, computed, watch, onMounted } from '/static/vendor/vue.esm-browser.prod.js';
import { api, formatDateTime } from '/static/api.js';
import { decimal, formatDate, hours, percent, plural } from '/static/charts.js';
import { Help, Drawer, ask } from '/static/ui.js';

export const CHECK_TYPES = {
  completeness: 'Полнота', uniqueness: 'Уникальность', validity: 'Допустимость значений', type: 'Соответствие типов',
  range: 'Диапазоны', referential: 'Ссылочная целостность', freshness: 'Актуальность', control_ratio: 'Контрольные соотношения',
};
const RESULT = {
  passed: { title: 'Пройдена', cls: 'st-success' }, failed: { title: 'Нарушения', cls: 'st-failed' },
  warning: { title: 'Предупреждение', cls: 'st-partial' }, skipped: { title: 'Нет данных', cls: 'st-queued' },
};
export const Q_STATUS = {
  new: { title: 'Новый', cls: 'st-running' }, in_review: { title: 'В работе', cls: 'st-partial' },
  accepted: { title: 'Принят', cls: 'st-success' }, corrected: { title: 'Исправлен', cls: 'st-success' },
  rejected: { title: 'Отклонён', cls: 'st-failed' }, resolved: { title: 'Устранён', cls: 'st-queued' },
};

const Badge = {
  props: ['map', 'value'],
  template: `<span v-if="value && map[value]" class="status" :class="map[value].cls">{{ map[value].title }}</span><span v-else class="muted">–</span>`,
};

function num(value) {
  if (value === null || value === undefined) return '–';
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString('ru-RU', { maximumFractionDigits: 4 }) : String(value);
}

// Значение проверки с единицей измерения. Смысл числа задан правилом
const SHARE_RULES = ['vac_region_missing', 'vac_creation_date_missing', 'vac_duplicates', 'vac_reposts', 'load_type_conformity'];
function measured(code, value) {
  if (value === null || value === undefined) return '–';
  if (SHARE_RULES.includes(code)) return percent(value, 2);
  if (code === 'fresh_1pk') return `${Number(value)} год`;
  if (code.startsWith('fresh_')) return `${hours(value)} назад`;
  if (code === 'pk_regions_complete') return `${num(value)} субъектов`;
  if (code === 'key_rate_range') return `${num(value)} %`;
  return num(value);
}
// Название правила с годами бланка: у разных редакций формы № 1-ПК названия соотношений совпадают
const ruleTitle = (name, years) => (years ? `${name}, бланк ${years}` : name);
// Подробности проверки словами. Служебные поля без подписи не показываются
const DETAILS = { note: 'Пояснение', not_compared: 'Не сравнивались, нет ИНН или адреса', year: 'Год свода', loaded_regions: 'Загружено сводов субъектов',
                  blank_as_zero: 'Пустых полей принято за ноль', unmapped: 'Нет в справочнике', unexpected: 'Неожиданные значения',
                  rejected_share_by_source: 'Доля отклонённых записей по источникам', reason: 'Причина' };
function detailLines(details) {
  return Object.entries(DETAILS).filter(([key]) => details?.[key] !== undefined && details[key] !== null)
    .map(([key, title]) => {
      const value = details[key];
      if (typeof value !== 'object') return { title, text: key === 'year' || typeof value === 'string' ? String(value).replace(/ \(core\.[\w.]+\)/, '') : num(value) };
      const pairs = Object.entries(value).map(([k, v]) => `${k} – ${key === 'rejected_share_by_source' ? percent(v, 2) : num(v)}`);
      return { title, text: pairs.length ? pairs.join(', ') : 'нет' };
    });
}
// Запись, попавшая в карантин, словами
const SNAPSHOT = { job_name: 'Должность', employer_name: 'Работодатель', creation_date: 'Опубликована', territory_code: 'Код территории', region_code: 'Код региона',
                   work_places: 'Рабочих мест', salary_min: 'Зарплата от, руб.', salary_max: 'Зарплата до, руб.', vacancy_url: 'Вакансия',
                   total: 'Итог', sum_parts: 'Сумма слагаемых', value_aggregate: 'Значение свода', value: 'Значение', period: 'Период', indicator_code: 'Показатель' };
function snapshotLines(snapshot) {
  return Object.entries(SNAPSHOT).filter(([key]) => snapshot?.[key] !== undefined && snapshot[key] !== null && snapshot[key] !== '')
    .map(([key, title]) => {
      const value = snapshot[key];
      if (key === 'vacancy_url') return { title, link: /^https?:/.test(value) ? value : null, text: value };
      if (key === 'creation_date' || key === 'period') return { title, text: formatDate(value) };
      return { title, text: typeof value === 'number' ? num(value) : value };
    });
}
// Витрины пересчитываются в фоне, одним расчётом на серию решений
const REFRESH_NOTE = 'Витрины обновятся через несколько минут.';

const PAGE = 100;  // строк на странице
const toTop = () => window.scrollTo(0, 0);  // кнопки листания под таблицей, новая страница читается сверху

// Проверки качества
export const QualityTab = {
  components: { Badge, Help, Drawer },
  setup() {
    const rules = ref([]);
    const runs = ref([]);
    const filter = reactive({ type: '', origin: '', problemsOnly: false });
    const from = ref(0);  // первая строка показанной страницы
    const selected = ref(null);
    const history = ref([]);
    const error = ref('');
    const notice = ref('');
    const busy = ref(false);

    async function load() {
      error.value = '';
      try {
        [rules.value, runs.value] = await Promise.all([api('GET', '/api/quality/rules'), api('GET', '/api/quality/runs?limit=10')]);
      } catch (e) { error.value = e.message; }
    }
    const violated = (r) => r.is_enabled && ['failed', 'warning'].includes(r.last_status);  // итог отключённого правила не действует
    const shown = computed(() => rules.value.filter((r) => (!filter.type || r.check_type === filter.type)
      && (!filter.origin || r.origin === filter.origin) && (!filter.problemsOnly || violated(r))));
    const page = computed(() => shown.value.slice(from.value, from.value + PAGE));
    watch(filter, () => { from.value = 0; });
    // Плитки считаются по всем правилам, отбор в таблице на них не влияет
    const byType = computed(() => {
      const acc = {};
      for (const r of rules.value) {
        if (!r.is_enabled) continue;
        const t = (acc[r.check_type] ||= { total: 0, failed: 0, tone: '' });
        t.total += 1;
        if (violated(r)) { t.failed += 1; if (t.tone !== 'text-danger') t.tone = r.last_status === 'failed' ? 'text-danger' : 'text-warn'; }
      }
      return acc;
    });
    async function runChecks() {
      busy.value = true; error.value = ''; notice.value = '';
      try {
        const s = await api('POST', '/api/quality/runs');
        notice.value = `Проверки выполнены за ${Math.round(s.duration_sec)} с. Правил проверено ${s.rules_checked}, с нарушениями ${s.rules_failed}, новых случаев в карантине ${s.new_quarantine}, устранено ${s.resolved_quarantine}. Витрины пересчитаны.`;
        await load();
      } catch (e) { error.value = e.message; } finally { busy.value = false; }
    }
    async function toggle(rule) {
      try { await api('PATCH', `/api/quality/rules/${rule.code}`, { is_enabled: !rule.is_enabled }); await load(); }
      catch (e) { error.value = e.message; }
    }
    async function open(rule) {
      selected.value = rule;
      try { history.value = await api('GET', `/api/quality/rules/${rule.code}/results?limit=20`); } catch (e) { error.value = e.message; }
    }
    onMounted(load);
    return { rules, runs, filter, shown, page, from, PAGE, toTop, byType, selected, history, error, notice, busy, load, runChecks, toggle, open,
             CHECK_TYPES, RESULT, formatDateTime, num, measured, ruleTitle, detailLines };
  },
  template: `
    <section>
      <div class="section-head"><h2>Проверки качества</h2>
        <div class="buttons"><button @click="load">Обновить</button><button class="primary" :disabled="busy" @click="runChecks">{{ busy ? 'Выполняются…' : 'Запустить проверки' }}</button></div>
      </div>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>
      <div class="kpi-row">
        <div v-for="(title, code) in CHECK_TYPES" :key="code" class="kpi clickable" :class="{ active: filter.type === code }"
             @click="filter.type = filter.type === code ? '' : code; filter.origin = ''">
          <span :class="byType[code]?.tone">{{ byType[code]?.failed ?? 0 }}</span>из {{ byType[code]?.total ?? 0 }} с нарушениями<b>{{ title }}</b>
        </div>
      </div>
      <div class="filters">
        <label>Происхождение<select v-model="filter.origin">
          <option value="">все правила</option><option value="builtin">встроенные</option><option value="form_caption">из подписей бланка 1-ПК</option>
        </select></label>
        <label class="checkbox"><input type="checkbox" v-model="filter.problemsOnly"> только с нарушениями</label>
      </div>
      <div class="table-wrap">
        <table class="runs">
          <thead><tr><th>Правило</th><th>Тип</th><th>Результат</th><th>Проверено</th><th>Нарушений</th><th>Значение</th><th>В карантине</th><th class="wide-only">Проверено в</th><th></th></tr></thead>
          <tbody>
            <tr v-for="r in page" :key="r.code" class="clickable" :class="{ disabled: !r.is_enabled, selected: selected && selected.code === r.code }" @click="open(r)">
              <td><div>{{ ruleTitle(r.name, r.form_years) }}</div><div class="hint">{{ r.code }}</div>
                <div class="hint text-warning" v-if="r.suspicion_text">⚠ {{ r.suspicion_text }}</div></td>
              <td>{{ CHECK_TYPES[r.check_type] }}</td>
              <td><Badge :map="RESULT" :value="r.last_status" /></td>
              <td>{{ num(r.checked_count) }}</td><td :class="{ 'text-danger': r.failed_count }">{{ num(r.failed_count) }}</td>
              <td class="nowrap">{{ measured(r.code, r.measured_value) }}</td><td>{{ r.open_quarantine || '' }}</td>
              <td class="nowrap wide-only">{{ formatDateTime(r.checked_at) }}</td>
              <td class="actions"><button @click.stop="toggle(r)">{{ r.is_enabled ? 'Отключить' : 'Включить' }}</button></td>
            </tr>
            <tr v-if="!shown.length"><td colspan="9" class="muted empty">Правил нет</td></tr>
          </tbody>
        </table>
      </div>
      <div class="buttons" v-if="shown.length > PAGE">
        <button :disabled="!from" @click="from -= PAGE; toTop()">← Назад</button>
        <button :disabled="from + PAGE >= shown.length" @click="from += PAGE; toTop()">Вперёд →</button>
        <span class="muted">{{ from + 1 }}–{{ Math.min(from + PAGE, shown.length) }} из {{ shown.length }}</span>
      </div>
      <Drawer v-if="selected" :title="ruleTitle(selected.name, selected.form_years)" @close="selected = null">
        <p>{{ selected.description }}</p>
        <dl class="props">
          <dt>Объект</dt><dd><code>{{ selected.target_object }}</code></dd>
          <dt>Важность</dt><dd>{{ selected.severity === 'error' ? 'ошибка' : 'предупреждение' }}</dd>
          <dt>При нарушении</dt><dd>{{ selected.creates_quarantine ? 'записи помещаются в карантин' : 'фиксируется результат проверки' }}</dd>
          <template v-for="d in detailLines(selected.details)" :key="d.title"><dt>{{ d.title }}</dt><dd>{{ d.text }}</dd></template>
        </dl>
        <div class="table-wrap">
          <table><thead><tr><th>Когда</th><th>Результат</th><th>Записей</th><th>Нарушений</th><th>Значение</th><th>Повод</th></tr></thead>
            <tbody><tr v-for="(h, i) in history" :key="i">
              <td class="nowrap">{{ formatDateTime(h.checked_at) }}</td><td><Badge :map="RESULT" :value="h.status" /></td>
              <td>{{ num(h.checked_count) }}</td><td>{{ num(h.failed_count) }}</td><td class="nowrap">{{ measured(selected.code, h.measured_value) }}</td>
              <td class="nowrap">{{ h.load_run_id ? 'загрузка №' + h.load_run_id : h.manual ? 'вручную' : 'при запуске' }}</td>
            </tr></tbody>
          </table>
        </div>
      </Drawer>
      <h3>Последние прогоны</h3>
      <div class="table-wrap">
        <table><thead><tr><th>№</th><th>Повод</th><th>Начало</th><th>Длительность</th><th>Правил<Help text="После загрузки проверяются только правила, которых касаются её данные. Все правила проверяются по кнопке «Запустить проверки» и после обновления программы." /></th><th>С нарушениями</th><th>Новых в карантине</th><th>Устранено</th></tr></thead>
          <tbody><tr v-for="r in runs" :key="r.id">
            <td>{{ r.id }}</td><td>{{ r.load_run_id ? 'Загрузка №' + r.load_run_id + ', ' + r.source_name : r.started_by ? 'Вручную, ' + r.started_by : 'При запуске программы' }}</td>
            <td class="nowrap">{{ formatDateTime(r.started_at) }}</td><td>{{ r.duration_sec != null ? Math.round(r.duration_sec) + ' с' : '–' }}</td>
            <td>{{ r.rules_checked }}</td><td>{{ r.rules_failed }}</td><td>{{ r.new_quarantine }}</td><td>{{ r.resolved_quarantine }}</td>
          </tr></tbody>
        </table>
      </div>
    </section>`,
};

// Карантин
export const QuarantineTab = {
  components: { Badge, Help, Drawer },
  setup() {
    const data = ref({ items: [], counts: {}, rules: [], years: [], found: 0, has_more: false });
    const groups = ref([]);
    const filter = reactive({ status: 'open', rule: '', cause: '', year: '', share: '', offset: 0 });
    const filterForm = reactive({ comment: '' });
    const selected = ref(null);
    const group = ref(null);
    const checked = ref(new Set());
    const form = reactive({ comment: '', corrected: '' });
    const groupForm = reactive({ comment: '' });
    const error = ref('');
    const notice = ref('');

    async function load() {
      error.value = '';
      try {
        const q = new URLSearchParams({ limit: PAGE, offset: filter.offset });
        if (filter.status) q.set('status', filter.status);
        if (filter.rule) q.set('rule', filter.rule);
        if (filter.cause) q.set('cause', filter.cause);
        if (filter.year) q.set('year', filter.year);
        if (filter.share) q.set('share', filter.share);
        [data.value, groups.value] = await Promise.all([
          api('GET', `/api/quality/quarantine?${q}`), api('GET', '/api/quality/quarantine/groups?limit=30')]);
        checked.value = new Set();
        if (group.value) group.value = groups.value.find(g => g.rule_code === group.value.rule_code && g.cause === group.value.cause) || null;
      } catch (e) { error.value = e.message; }
    }
    function openGroup(g) {
      group.value = group.value && group.value.cause === g.cause && group.value.rule_code === g.rule_code ? null : g;
      groupForm.comment = '';
    }
    function showGroup(g) {
      filter.rule = g.rule_code; filter.cause = g.cause; filter.status = 'open'; filter.offset = 0;
      load();
    }
    function shareText(share) {
      if (share === null || share === undefined) return '–';
      const pct = Number(share) * 100;
      return `${decimal(pct.toFixed(pct < 1 ? 2 : 1))} %`;
    }
    // Вопрос перед групповым решением: действие и число случаев на виду
    const VERBS = { accept: 'Принять', reject: 'Отклонить', take: 'Взять в работу' };
    const agree = (action, n, text) => ask({ title: `${VERBS[action]} ${plural(n, 'случай', 'случая', 'случаев')}?`, text,
      action: VERBS[action], danger: action === 'reject' });
    async function applyFilter(action) {
      error.value = ''; notice.value = '';
      if (action === 'reject' && !filterForm.comment) { error.value = 'Для отклонения укажите причину в комментарии'; return; }
      if (!(await agree(action, data.value.found, 'Решение получат все открытые случаи отбора.'))) return;
      try {
        const r = await api('POST', '/api/quality/quarantine/filter-decision', {
          rule: filter.rule || null, cause: filter.cause || null, year: filter.year ? Number(filter.year) : null,
          share: filter.share || null, action, comment: filterForm.comment || null });
        notice.value = `Обработано случаев ${r.updated}. ${REFRESH_NOTE}`;
        filterForm.comment = '';
        await load();
      } catch (e) { error.value = e.message; }
    }
    function causeText(g) {
      if (g.index !== null && g.index !== undefined) return `${g.unit || 'графа'} ${g.index}`;
      if (g.cause.startsWith('employer:')) return g.cause_label || 'работодатель не указан';
      return g.cause.split(':').slice(1).join(':');
    }
    async function applyGroup(action) {
      error.value = ''; notice.value = '';
      if (action === 'reject' && !groupForm.comment) { error.value = 'Для отклонения укажите причину в комментарии'; return; }
      if (!(await agree(action, group.value.open, 'Решение получат все открытые случаи этой причины.'))) return;
      try {
        const r = await api('POST', '/api/quality/quarantine/group',
                            { rule_code: group.value.rule_code, cause: group.value.cause, action, comment: groupForm.comment || null });
        notice.value = `Обработано случаев ${r.updated}. ${REFRESH_NOTE}`;
        await load();
      } catch (e) { error.value = e.message; }
    }
    async function excludeIndex() {
      error.value = ''; notice.value = '';
      const g = group.value;
      if (!groupForm.comment) { error.value = 'Укажите, почему расхождение в этой графе не считается ошибкой'; return; }
      if (!(await ask({ title: `Исключить ${causeText(g)} из соотношения?`, text: `${g.expression}\n\nПравило перестанет её проверять для всех лет и территорий.`,
        action: 'Исключить', danger: true }))) return;
      try {
        const r = await api('POST', `/api/quality/rules/${g.rule_code}/exceptions`, { index: g.index, comment: groupForm.comment });
        notice.value = `${causeText(g)} исключена из соотношения, случаев закрыто ${r.closed}. Правило больше не проверяет её.`;
        group.value = null;
        await load();
      } catch (e) { error.value = e.message; }
    }
    async function open(item) {
      try {
        selected.value = await api('GET', `/api/quality/quarantine/${item.id}`);
        form.comment = ''; form.corrected = '';
      } catch (e) { error.value = e.message; }
    }
    async function decide(action) {
      error.value = ''; notice.value = '';
      const body = { action, comment: form.comment || null };
      if (action === 'correct') body.corrected_value = form.corrected === '' ? null : Number(form.corrected.replace(',', '.'));
      try {
        await api('POST', `/api/quality/quarantine/${selected.value.id}/decision`, body);
        notice.value = ['take', 'return'].includes(action) ? 'Решение сохранено.' : `Решение сохранено. ${REFRESH_NOTE}`;
        const id = selected.value.id;
        await load();
        selected.value = await api('GET', `/api/quality/quarantine/${id}`);
      } catch (e) { error.value = e.message; }
    }
    function toggleCheck(id) {
      const s = new Set(checked.value);
      s.has(id) ? s.delete(id) : s.add(id);
      checked.value = s;
    }
    function toggleAll() {
      const open = data.value.items.filter(i => ['new', 'in_review'].includes(i.status)).map(i => i.id);
      checked.value = checked.value.size === open.length ? new Set() : new Set(open);
    }
    async function bulk(action) {
      if (action === 'reject' && !form.comment) { error.value = 'Для отклонения укажите причину в комментарии'; return; }
      if (!(await agree(action, checked.value.size, 'Решение получат отмеченные случаи.'))) return;
      try {
        const r = await api('POST', '/api/quality/quarantine/bulk', { ids: [...checked.value], action, comment: form.comment || null });
        notice.value = `Обработано случаев ${r.updated}. ${REFRESH_NOTE}`;
        await load();
      } catch (e) { error.value = e.message; }
    }
    const isOpen = (s) => ['new', 'in_review'].includes(s);
    // После решения методист сразу переходит к следующему открытому случаю списка
    const following = computed(() => {
      const items = data.value.items;
      const at = items.findIndex(i => i.id === selected.value?.id);
      return items.slice(at + 1).find(i => isOpen(i.status)) || items.find(i => isOpen(i.status) && i.id !== selected.value?.id) || null;
    });
    function keyText(item) {
      const k = item.record_key;
      if (k.vacancy_id) return `вакансия ${k.vacancy_id.slice(0, 8)}…`;
      if (k.section_code) return `${k.year} · ${k.territory_code} · разд. ${k.section_code}, стр. ${k.row_no}, гр. ${k.col_no}`;
      return JSON.stringify(k);
    }
    onMounted(load);
    return { data, groups, filter, selected, group, checked, form, groupForm, error, notice, load, open, decide, toggleCheck,
             toggleAll, bulk, isOpen, following, keyText, openGroup, showGroup, causeText, applyGroup, excludeIndex, shareText, applyFilter, filterForm,
             Q_STATUS, CHECK_TYPES, formatDateTime, num, ruleTitle, snapshotLines, PAGE, toTop };
  },
  template: `
    <section>
      <div class="section-head"><h2>Карантин<Help text="Записи, не прошедшие проверки, не удаляются. Вакансии по правилам важности «ошибка» исключены из витрин до решения, по «предупреждениям» остаются в витринах и ждут разбора. Отклонённые исключаются всегда. Значения 1-ПК как официальная статистика используются, пока их не отклонили или не исправили." /></h2><button @click="load">Обновить</button></div>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>
      <div class="filters">
        <label>Состояние<select v-model="filter.status" @change="filter.offset = 0; load()">
          <option value="open">открытые ({{ (data.counts.new || 0) + (data.counts.in_review || 0) }})</option>
          <option value="">все</option>
          <option v-for="(s, code) in Q_STATUS" :value="code">{{ s.title }} ({{ data.counts[code] || 0 }})</option>
        </select></label>
        <label>Правило<select v-model="filter.rule" @change="filter.cause = ''; filter.offset = 0; load()">
          <option value="">все</option><option v-for="r in data.rules" :value="r.code">{{ ruleTitle(r.name, r.form_years) }} (открыто {{ r.open }} из {{ r.total }})</option>
        </select></label>
        <label>Год<select v-model="filter.year" @change="filter.offset = 0; load()">
          <option value="">все</option><option v-for="y in data.years" :value="y">{{ y }}</option>
        </select></label>
        <label>Расхождение<select v-model="filter.share" @change="filter.offset = 0; load()">
          <option value="">любое</option><option value="le1">до 1 %</option><option value="le5">до 5 %</option><option value="gt5">больше 5 %</option>
        </select></label>
        <button v-if="filter.cause" @click="filter.cause = ''; filter.offset = 0; load()">Показаны случаи одной причины, снять отбор</button>
      </div>
      <div v-if="filter.status === 'open' && (filter.rule || filter.year || filter.share) && data.found" class="card form-grid">
        <h3>Все открытые случаи отбора, {{ data.found }}</h3>
        <p class="hint" style="grid-column: 1 / -1">Решение для всех {{ data.found }} случаев отбора.</p>
        <label style="grid-column: 1 / -1">Комментарий к решению<input v-model="filterForm.comment" placeholder="например, ошибка в опубликованном своде, исправить нельзя"></label>
        <div class="buttons"><button class="primary" @click="applyFilter('accept')">Принять все</button><button class="danger" @click="applyFilter('reject')">Отклонить все</button></div>
      </div>
      <div v-if="groups.length" class="card">
        <h3>Причины открытых случаев<Help text="Однотипные нарушения сведены по общей причине: графе бланка, работодателю, показателю. Графу, расхождение в которой является особенностью отчётности, методист может исключить из контрольного соотношения." /></h3>
          <p class="hint">Группа разбирается одним решением.</p>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Правило</th><th>Причина</th><th>Открытых</th><th>Всего</th><th>Территорий</th><th>Годы</th><th>Наибольшее отклонение</th><th></th></tr></thead>
            <tbody>
              <tr v-for="g in groups" :key="g.rule_code + g.cause" class="clickable"
                  :class="{ selected: group && group.rule_code === g.rule_code && group.cause === g.cause }" @click="openGroup(g)">
                <td><div>{{ ruleTitle(g.rule_name, g.form_years) }}</div><div class="hint">{{ CHECK_TYPES[g.check_type] }}</div>
                  <div class="hint text-warning" v-if="g.suspicion_text">⚠ {{ g.suspicion_text }}</div></td>
                <td><div>{{ causeText(g) }}</div>
                  <div class="hint details" v-if="g.index != null">{{ g.cause_label }}</div>
                  <div class="hint" v-else-if="g.cause.startsWith('employer:') && g.cause !== 'employer:?'">ИНН {{ g.cause.slice(9) }}</div></td>
                <td>{{ g.open }}</td><td>{{ g.total }}</td><td>{{ g.territories || '–' }}</td>
                <td class="nowrap">{{ g.year_min ? (g.year_min === g.year_max ? g.year_min : g.year_min + '–' + g.year_max) : '–' }}</td>
                <td>{{ num(g.max_deviation) }}</td>
                <td class="actions"><button @click.stop="showGroup(g)">Показать случаи</button></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="group" class="card">
          <div class="section-head"><h3>{{ causeText(group) }}, открытых случаев {{ group.open }}</h3><button @click="group = null">Закрыть</button></div>
          <p v-if="group.expression">Соотношение {{ group.expression }}</p>
          <p v-if="group.cause_label" class="details">{{ group.cause_label }}</p>
          <p class="details hint">Пример нарушения – {{ group.sample }}</p>
          <form class="form-grid" @submit.prevent>
            <label style="grid-column: 1 / -1">Комментарий к решению<input v-model="groupForm.comment" placeholder="обязателен для отклонения и для исключения графы"></label>
            <div class="buttons">
              <button @click="applyGroup('take')">Взять в работу</button>
              <button class="primary" @click="applyGroup('accept')">Принять все</button>
              <button class="danger" @click="applyGroup('reject')">Отклонить все</button>
              <button v-if="group.can_exclude" @click="excludeIndex">Исключить из соотношения</button>
            </div>
            <p v-if="group.can_exclude" class="hint">Графа исключается для всех лет и территорий. Отмена в «Версиях бланка».</p>
          </form>
        </div>
      </div>
      <div v-if="checked.size" class="card form-grid">
        <h3>Выбрано случаев {{ checked.size }}</h3>
        <label style="grid-column: 1 / -1">Комментарий к решению<input v-model="form.comment" placeholder="обязателен для отклонения"></label>
        <div class="buttons"><button @click="bulk('take')">Взять в работу</button><button class="primary" @click="bulk('accept')">Принять</button><button class="danger" @click="bulk('reject')">Отклонить</button></div>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th><input type="checkbox" @change="toggleAll" :checked="checked.size && checked.size === data.items.filter(i => isOpen(i.status)).length"></th>
            <th>Случай</th><th>Правило</th><th>Запись</th><th>Проблема</th><th>Отклонение</th><th title="Доля от большего из итога и суммы слагаемых">Доля</th><th>Состояние</th><th>Создан</th></tr></thead>
          <tbody>
            <tr v-for="i in data.items" :key="i.id" class="clickable" :class="{ selected: selected && selected.id === i.id }" @click="open(i)">
              <td @click.stop><input v-if="isOpen(i.status)" type="checkbox" :checked="checked.has(i.id)" @change="toggleCheck(i.id)"></td>
              <td>№{{ i.id }}</td>
              <td><div>{{ ruleTitle(i.rule_name, i.form_years) }}</div><div class="hint">{{ CHECK_TYPES[i.check_type] }}</div></td>
              <td class="nowrap" :title="i.record_key.vacancy_id || ''">{{ keyText(i) }}</td>
              <td>{{ i.problem }}</td>
              <td>{{ num(i.deviation) }}</td>
              <td class="nowrap">{{ shareText(i.deviation_share) }}</td>
              <td><Badge :map="Q_STATUS" :value="i.status" /><div class="hint" v-if="i.assigned_to && i.status === 'in_review'">{{ i.assigned_to }}</div></td>
              <td class="nowrap">{{ formatDateTime(i.created_at) }}</td>
            </tr>
            <tr v-if="!data.items.length"><td colspan="9" class="muted empty">Случаев нет</td></tr>
          </tbody>
        </table>
      </div>
      <div class="buttons">
        <button :disabled="filter.offset === 0" @click="filter.offset = Math.max(0, filter.offset - PAGE); load(); toTop()">← Назад</button>
        <button :disabled="!data.has_more" @click="filter.offset += PAGE; load(); toTop()">Вперёд →</button>
      </div>

      <Drawer v-if="selected" :title="'Случай №' + selected.id" @close="selected = null">
        <p class="hint">{{ selected.rule_name }}</p>
        <p>{{ selected.problem }}</p>
        <dl class="props">
          <dt>Состояние</dt><dd><Badge :map="Q_STATUS" :value="selected.status" /></dd>
          <template v-if="selected.context">
            <dt>Территория, год</dt><dd>{{ selected.context.territory }}, {{ selected.record_key.year }}</dd>
            <dt>Раздел</dt><dd>{{ selected.context.section_title }}</dd>
            <dt>Строка {{ selected.record_key.row_no }}</dt><dd>{{ selected.context.row_name }}</dd>
            <dt>Графа {{ selected.record_key.col_no }}</dt><dd>{{ selected.context.col_caption }}</dd>
            <dt>Значение сейчас</dt><dd>{{ num(selected.context.current_value) }}</dd>
            <dt v-if="selected.context.current_deviation !== null">Отклонение сейчас</dt><dd v-if="selected.context.current_deviation !== null">{{ num(selected.context.current_deviation) }}</dd>
          </template>
          <template v-for="s in snapshotLines(selected.record_snapshot)" :key="s.title"><dt>{{ s.title }}</dt>
            <dd><a v-if="s.link" :href="s.link" target="_blank" rel="noopener noreferrer">открыть на портале</a><template v-else>{{ s.text }}</template></dd></template>
          <dt>Правило</dt><dd>{{ selected.rule_description }}</dd>
          <template v-if="selected.decision_at">
            <dt>Решение</dt><dd>{{ selected.decision_login }}, {{ formatDateTime(selected.decision_at) }}</dd>
            <dt v-if="selected.decision_comment">Комментарий</dt><dd v-if="selected.decision_comment">{{ selected.decision_comment }}</dd>
            <dt v-if="selected.corrected_value !== null">Исправленное значение</dt><dd v-if="selected.corrected_value !== null">{{ num(selected.corrected_value) }}</dd>
          </template>
        </dl>
        <form v-if="isOpen(selected.status)" class="form-grid" @submit.prevent>
          <label style="grid-column: 1 / -1">Комментарий<input v-model="form.comment" placeholder="обязателен для отклонения"></label>
          <label v-if="selected.object_table === 'core.form_1pk_values'">Исправленное значение<input v-model="form.corrected" inputmode="decimal"></label>
          <div class="buttons">
            <button v-if="selected.status === 'new'" @click="decide('take')">Взять в работу</button>
            <button v-if="selected.status === 'in_review'" @click="decide('return')">Вернуть в очередь</button>
            <button class="primary" @click="decide('accept')">Принять</button>
            <button v-if="selected.object_table === 'core.form_1pk_values'" @click="decide('correct')">Исправить</button>
            <button class="danger" @click="decide('reject')">Отклонить</button>
          </div>
          <p class="hint">«Принять» означает, что запись верна. «Отклонить» исключает её из витрин.</p>
        </form>
        <div class="buttons" v-if="following"><button @click="open(following)">Следующий открытый случай →</button></div>
        <h3>История</h3>
        <div class="log"><div v-for="(h, i) in selected.history" :key="i">
          <span class="muted">{{ formatDateTime(h.changed_at) }}</span> {{ h.old_status ? Q_STATUS[h.old_status].title + ' → ' : '' }}{{ Q_STATUS[h.new_status].title }}
          <span v-if="h.changed_by">· {{ h.changed_by }}</span><span v-if="h.comment"> · {{ h.comment }}</span>
        </div></div>
      </Drawer>
    </section>`,
};

// Версии бланка
export const FormVersionsTab = {
  components: { Help },
  setup() {
    const versions = ref([]);
    const version = ref(null);
    const sections = ref([]);
    const section = ref(null);
    const error = ref('');
    async function openVersion(v) {
      version.value = v; section.value = null;
      try { sections.value = await api('GET', `/api/quality/form-versions/${v.id}/sections`); } catch (e) { error.value = e.message; }
    }
    async function openSection(s) {
      try { section.value = await api('GET', `/api/quality/form-versions/${version.value.id}/sections/${s.section_code}`); } catch (e) { error.value = e.message; }
    }
    onMounted(async () => {
      try {
        versions.value = await api('GET', '/api/quality/form-versions');
        if (versions.value.length) await openVersion(versions.value[0]);
      } catch (e) { error.value = e.message; }
    });
    const rulesByRow = computed(() => {
      const acc = {};
      for (const r of section.value?.rules || []) {
        const m = r.code.match(/_(rows_sum|row_le)_(\d+)$/);
        if (m) (acc[Number(m[2])] ||= []).push(r);
      }
      return acc;
    });
    const rulesByCol = computed(() => {
      const acc = {};
      for (const r of section.value?.rules || []) {
        const m = r.code.match(/_(cols_sum|col_le)_(\d+)$/);
        if (m) (acc[Number(m[2])] ||= []).push(r);
      }
      return acc;
    });
    const unitOf = (rule) => (['cols_sum', 'col_le'].includes(rule.kind) ? 'строка' : 'графа');
    async function restore(rule, exception) {
      error.value = '';
      if (!(await ask({ title: `Вернуть ${unitOf(rule)} ${exception.index} в проверку?`, text: 'Правило снова будет её проверять, начиная со следующей проверки.', action: 'Вернуть' }))) return;
      try {
        await api('DELETE', `/api/quality/rules/${rule.code}/exceptions/${exception.index}`);
        await openSection(section.value);
      } catch (e) { error.value = e.message; }
    }
    // В бланке после приказа идут незаполненные строки «О внесении изменений (при наличии) от ____ № ____»
    const approved = (text) => (text || '').replace(/\s*О внесении изменений \(при наличии\).*$/s, '');
    return { versions, version, sections, section, error, openVersion, openSection, rulesByRow, rulesByCol, formatDateTime, approved,
             unitOf, restore };
  },
  template: `
    <section>
      <h2>Версии бланка формы № 1-ПК<Help text="Новая версия создаётся автоматически, когда при загрузке свода меняется состав разделов, строк или подписи граф. Значения прошлых лет остаются привязаны к своей версии. Контрольные соотношения извлекаются из подписей и исполняются как проверки качества." /></h2>
      <p class="hint">Версия создаётся сама при изменении бланка.</p>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="table-wrap">
        <table><thead><tr><th>Годы</th><th>Разделов</th><th>Строк</th><th>Граф</th><th>Контрольных соотношений</th><th>Сводов</th><th>Утверждена</th></tr></thead>
          <tbody><tr v-for="v in versions" :key="v.id" class="clickable" :class="{ selected: version && version.id === v.id }" @click="openVersion(v)">
            <td class="nowrap" :title="'Отпечаток состава бланка ' + v.signature"><b>{{ v.valid_from_year === v.valid_to_year ? v.valid_from_year : v.valid_from_year + '–' + v.valid_to_year }}</b></td>
            <td>{{ v.sections }}</td><td>{{ v.rows }}</td><td>{{ v.columns }}</td><td>{{ v.control_ratios }}</td><td>{{ v.submissions }}</td>
            <td class="hint">{{ approved(v.approved_by) }}</td>
          </tr><tr v-if="!versions.length"><td colspan="7" class="muted empty">Своды 1-ПК ещё не загружены</td></tr></tbody>
        </table>
      </div>
      <div v-if="version" class="data-layout">
        <aside class="card table-list">
          <button v-for="s in sections" :key="s.section_code" :class="{ active: section && section.section_code === s.section_code }" @click="openSection(s)" :title="s.title">
            <span>Раздел {{ s.section_code }}</span><span class="hint">{{ s.rules || '' }}</span>
          </button>
        </aside>
        <div class="data-view">
          <div v-if="!section" class="card muted">Выберите раздел.</div>
          <template v-else>
            <h3>{{ section.title }}</h3>
            <p class="hint">{{ section.units }}</p>
            <div class="table-wrap"><table>
              <thead><tr><th>№</th><th>Показатель (строка)</th><th>Контрольные соотношения</th></tr></thead>
              <tbody><tr v-for="r in section.rows" :key="r.row_no">
                <td>{{ String(r.row_no).padStart(2, '0') }}</td>
                <td :style="{ paddingLeft: (8 + r.indent * 4) + 'px' }">{{ r.name }}</td>
                <td class="details"><div v-for="rule in rulesByRow[r.row_no] || []" :key="rule.code">
                  <span :class="{ 'text-danger': rule.failed_count }">{{ rule.expression.replace(/^раздел [\\d.]+[:,] /, '') }}<span v-if="rule.failed_count"> – нарушений {{ rule.failed_count }}</span></span>
                  <div v-for="e in rule.exceptions || []" :key="e.index" class="hint">
                    {{ unitOf(rule) }} {{ e.index }} исключена, {{ e.comment }} ({{ e.by }})
                    <button @click="restore(rule, e)">Вернуть в проверку</button></div></div></td>
              </tr></tbody>
            </table></div>
            <div class="table-wrap"><table>
              <thead><tr><th>Графа</th><th>Подпись</th><th>Контрольные соотношения</th></tr></thead>
              <tbody><tr v-for="c in section.columns" :key="c.col_no">
                <td>{{ c.col_no }}</td><td>{{ c.caption }}</td>
                <td class="details"><div v-for="rule in rulesByCol[c.col_no] || []" :key="rule.code">
                  <span :class="{ 'text-danger': rule.failed_count }">{{ rule.expression.replace(/^раздел [\\d.]+[:,] /, '') }}<span v-if="rule.failed_count"> – нарушений {{ rule.failed_count }}</span></span>
                  <div v-for="e in rule.exceptions || []" :key="e.index" class="hint">
                    {{ unitOf(rule) }} {{ e.index }} исключена, {{ e.comment }} ({{ e.by }})
                    <button @click="restore(rule, e)">Вернуть в проверку</button></div></div></td>
              </tr></tbody>
            </table></div>
          </template>
        </div>
      </div>
    </section>`,
};
