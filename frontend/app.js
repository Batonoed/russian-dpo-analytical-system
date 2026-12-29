import { createApp, reactive, ref, onMounted, onUnmounted, computed, watch } from '/static/vendor/vue.esm-browser.prod.js';
import { api, ApiError, formatDateTime, firstLoad } from '/static/api.js';
import { SourcesTab, PipelineTab, LogsTab } from '/static/etl.js';
import { DataTab } from '/static/data.js';
import { QualityTab, QuarantineTab, FormVersionsTab } from '/static/quality.js';
import { MarkerReviewTab } from '/static/marker_review.js';
import { BackupTab } from '/static/backup.js';
import { ForecastTab } from '/static/forecast.js';
import { SubjectDashboardTab, OpsDashboardTab } from '/static/dashboards.js';
import { RegionMapTab } from '/static/region_map.js';
import { LineageTab } from '/static/lineage.js';
import { PkTab } from '/static/pk.js';
import { GuestView } from '/static/guest.js';
import { readRoute, writeRoute } from '/static/route.js';
import { CompareTab } from '/static/compare.js';
import { ThemeToggle } from '/static/theme.js';
import { SettingsMenu } from '/static/settings.js';
import { serverOffset } from '/static/time.js';
import { ask, ConfirmHost, PasswordInput, usePinnedHead } from '/static/ui.js';

// Первичная настройка
const SetupView = {
  components: { ThemeToggle, SettingsMenu, PasswordInput },
  emits: ['done'],
  setup(_, { emit }) {
    const form = reactive({ login: '', password: '', confirm: '' });
    const error = ref('');
    const busy = ref(false);
    async function submit() {
      error.value = '';
      if (form.password !== form.confirm) { error.value = 'Пароли не совпадают'; return; }
      busy.value = true;
      try {
        emit('done', await api('POST', '/api/setup', { login: form.login, password: form.password }));
      } catch (e) { error.value = e.message; } finally { busy.value = false; }
    }
    return { form, error, busy, submit };
  },
  template: `
    <div class="center-screen"><div class="corner"><ThemeToggle /><SettingsMenu kind="login" /></div>
      <form class="card auth-card" @submit.prevent="submit">
        <h1>Первый запуск</h1>
        <p class="muted">Создайте учётную запись администратора.</p>
        <label>Логин<input v-model.trim="form.login" autocomplete="username" required autofocus></label>
        <label>Пароль<PasswordInput v-model="form.password" autocomplete="new-password" required /></label>
        <label>Повторите пароль<PasswordInput v-model="form.confirm" autocomplete="new-password" required /></label>
        <p class="hint">Логин из латинских букв и цифр, пароль от 8 символов.</p>
        <p v-if="error" class="error">{{ error }}</p>
        <button class="primary" :disabled="busy">Создать и войти</button>
      </form>
    </div>`,
};

// Вход
const LoginView = {
  components: { ThemeToggle, SettingsMenu, PasswordInput },
  props: { notice: { type: String, default: '' } },
  emits: ['done', 'guest'],
  setup(_, { emit }) {
    const form = reactive({ login: '', password: '' });
    const error = ref('');
    const busy = ref(false);
    const guest = ref(false);
    onMounted(async () => { try { guest.value = (await api('GET', '/api/guest/status')).enabled; } catch { /* кнопка не показывается */ } });
    async function submit() {
      error.value = '';
      busy.value = true;
      try { emit('done', await api('POST', '/api/auth/login', form)); }
      catch (e) { error.value = e.message; form.password = ''; }
      finally { busy.value = false; }
    }
    return { form, error, busy, guest, submit };
  },
  template: `
    <div class="center-screen"><div class="corner"><ThemeToggle /><SettingsMenu kind="login" /></div>
      <form class="card auth-card" @submit.prevent="submit">
        <h1>ДПО Аналитика</h1>
        <p class="muted">Прогнозно-аналитическая система соответствия ДПО потребностям рынка труда</p>
        <label>Логин<input v-model.trim="form.login" autocomplete="username" required autofocus></label>
        <label>Пароль<PasswordInput v-model="form.password" autocomplete="current-password" required /></label>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <p v-else-if="notice" class="hint">{{ notice }}</p>
        <button class="primary" :disabled="busy">{{ busy ? 'Вход…' : 'Войти' }}</button>
        <template v-if="guest">
          <button type="button" @click="$emit('guest')">Посмотреть без входа</button>
          <p class="hint">Вакансии, зарплаты и обучение по профессии, без пароля.</p>
        </template>
      </form>
    </div>`,
};

// Администратор
const ROLE_OPTIONS = [
  { code: 'engineer', name: 'Инженер данных' },
  { code: 'methodist', name: 'Методист по качеству' },
  { code: 'analyst', name: 'Аналитик' },
];

const UsersTab = {
  props: ['me'],
  setup(props) {
    const users = ref([]);
    const error = ref('');
    const notice = ref('');
    const createForm = reactive({ login: '', password: '', role: 'analyst' });
    const editing = ref(null);

    async function load() {
      try { users.value = await api('GET', '/api/admin/users'); } catch (e) { error.value = e.message; }
    }
    async function run(action, message) {
      error.value = ''; notice.value = '';
      try { await action(); notice.value = message; await load(); return true; }
      catch (e) { error.value = e.message; return false; }
    }
    async function create() {
      const ok = await run(() => api('POST', '/api/admin/users', createForm), `Учётная запись «${createForm.login}» создана`);
      if (ok) Object.assign(createForm, { login: '', password: '', role: 'analyst' });
    }
    function startEdit(user) {
      editing.value = { id: user.id, login: user.login, password: '', role: user.role, is_active: user.is_active, original: user };
    }
    async function saveEdit() {
      const e = editing.value;
      const body = {};
      if (e.login !== e.original.login) body.login = e.login;
      if (e.password) body.password = e.password;
      if (e.role !== e.original.role) body.role = e.role;
      if (e.is_active !== e.original.is_active) body.is_active = e.is_active;
      if (await run(() => api('PATCH', `/api/admin/users/${e.id}`, body), 'Изменения сохранены')) editing.value = null;
    }
    async function remove(user) {
      if (!(await ask({ title: `Удалить учётную запись «${user.login}»?`, text: 'Вернуть её нельзя. Записи журнала аудита останутся.', action: 'Удалить', danger: true }))) return;
      await run(() => api('DELETE', `/api/admin/users/${user.id}`), `Учётная запись «${user.login}» удалена`);
    }
    function status(user) {
      if (!user.is_active) return 'Заблокирована';
      if (user.locked_until && new Date(user.locked_until) > new Date()) return 'Временно заблокирована';
      return 'Активна';
    }
    onMounted(load);
    return { users, error, notice, createForm, editing, create, startEdit, saveEdit, remove, status, formatDateTime, ROLE_OPTIONS };
  },
  template: `
    <section>
      <h2>Пользователи</h2>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>
      <div v-if="users.length === 1" class="card">
        <h3>С чего начать</h3>
        <ol class="steps">
          <li>Создайте учётную запись инженера данных. Он загрузит источники.</li>
          <li>Создайте методиста, он разбирает спорные записи, и аналитика, он смотрит дашборды и прогноз.</li>
          <li>Просмотр без пароля для рядовых пользователей включается на вкладке «Настройки».</li>
        </ol>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Логин</th><th>Роль</th><th>Статус</th><th>Последний вход</th><th></th></tr></thead>
          <tbody>
            <tr v-for="u in users" :key="u.id">
              <td>{{ u.login }}</td>
              <td>{{ u.role_name }}</td>
              <td>{{ status(u) }}</td>
              <td>{{ formatDateTime(u.last_login_at) }}</td>
              <td class="actions">
                <template v-if="u.role !== 'admin'">
                  <button @click="startEdit(u)">Изменить</button>
                  <button class="danger" @click="remove(u)">Удалить</button>
                </template>
                <span v-else class="muted">это вы</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <form v-if="editing" class="card form-grid" @submit.prevent="saveEdit">
        <h3>Изменение учётной записи</h3>
        <label>Логин<input v-model.trim="editing.login" required></label>
        <label>Новый пароль<input v-model="editing.password" type="password" autocomplete="new-password" placeholder="не менять"></label>
        <label>Роль
          <select v-model="editing.role"><option v-for="r in ROLE_OPTIONS" :value="r.code">{{ r.name }}</option></select>
        </label>
        <label class="checkbox"><input type="checkbox" v-model="editing.is_active"> Учётная запись активна</label>
        <div class="buttons"><button class="primary">Сохранить</button><button type="button" @click="editing = null">Отмена</button></div>
      </form>

      <form class="card form-grid" @submit.prevent="create">
        <h3>Новая учётная запись</h3>
        <label>Логин<input v-model.trim="createForm.login" required></label>
        <label>Пароль<input v-model="createForm.password" type="password" autocomplete="new-password" required></label>
        <label>Роль
          <select v-model="createForm.role"><option v-for="r in ROLE_OPTIONS" :value="r.code">{{ r.name }}</option></select>
        </label>
        <div class="buttons"><button class="primary">Создать</button></div>
      </form>
    </section>`,
};

const AccountTab = {
  props: ['me'],
  emits: ['relogin', 'refresh'],
  setup(props, { emit }) {
    const form = reactive({ login: props.me.login, new_password: '', confirm: '', current_password: '' });
    const error = ref('');
    const notice = ref('');
    async function submit() {
      error.value = ''; notice.value = '';
      if (form.new_password !== form.confirm) { error.value = 'Новые пароли не совпадают'; return; }
      try {
        const result = await api('PATCH', '/api/admin/account', {
          current_password: form.current_password,
          login: form.login !== props.me.login ? form.login : null,
          new_password: form.new_password || null,
        });
        if (result.relogin) { emit('relogin'); return; }
        notice.value = 'Изменения сохранены';
        form.current_password = '';
        emit('refresh');
      } catch (e) { error.value = e.message; }
    }
    return { form, error, notice, submit };
  },
  template: `
    <section>
      <h2>Моя учётная запись</h2>
      <form class="card form-grid" @submit.prevent="submit">
        <label>Логин<input v-model.trim="form.login" autocomplete="username" required></label>
        <label>Новый пароль<input v-model="form.new_password" type="password" autocomplete="new-password" placeholder="не менять"></label>
        <label>Повторите новый пароль<input v-model="form.confirm" type="password" autocomplete="new-password"></label>
        <label>Текущий пароль<input v-model="form.current_password" type="password" autocomplete="current-password" required></label>
        <p class="hint">После смены пароля потребуется войти заново.</p>
        <p v-if="error" class="error">{{ error }}</p>
        <p v-if="notice" class="notice">{{ notice }}</p>
        <div class="buttons"><button class="primary">Сохранить</button></div>
      </form>
    </section>`,
};

// Журнал аудита. Действия и подробности показываются словами
const ACTIONS = {
  'setup.admin_created': 'Создан администратор', 'auth.login': 'Вход', 'auth.logout': 'Выход',
  'auth.login_failed': 'Неудачный вход', 'auth.login_locked': 'Вход при блокировке',
  'user.created': 'Создана учётная запись', 'user.updated': 'Изменена учётная запись', 'user.deleted': 'Удалена учётная запись',
  'account.updated': 'Изменена своя учётная запись', 'settings.updated': 'Изменены настройки',
  'source.updated': 'Изменён источник', 'run.started': 'Запущена загрузка', 'run.cancelled': 'Отменена загрузка',
  'data.exported': 'Выгрузка данных', 'forecast.started': 'Запущен расчёт прогноза',
  'quality_rule.updated': 'Изменено правило качества', 'quality_rule.exception_added': 'Графа исключена из соотношения',
  'quality_rule.exception_removed': 'Графа возвращена в соотношение', 'quality.checks_started': 'Запущены проверки качества',
  'quarantine.decision': 'Решение по карантину', 'quarantine.bulk_decision': 'Решение по выбранным случаям',
  'quarantine.group_decision': 'Решение по группе случаев', 'quarantine.filter_decision': 'Решение по отбору случаев',
  'marker_review.created': 'Начата проверка словаря', 'marker_review.finished': 'Завершена проверка словаря',
  'backup.started': 'Запущено создание копии', 'backup.created': 'Создана резервная копия', 'backup.deleted': 'Удалена резервная копия',
  'backup.restore_started': 'Запущено восстановление', 'backup.restored': 'База восстановлена из копии',
};
const ACTION_GROUPS = [
  { title: 'Вход и выход', value: 'auth.' }, { title: 'Учётные записи', value: 'user.,account.,setup.' },
  { title: 'Загрузки и источники', value: 'run.,source.' }, { title: 'Качество данных', value: 'quality,quarantine.,marker_review.' },
  { title: 'Прогноз', value: 'forecast.' }, { title: 'Выгрузка данных', value: 'data.' },
  { title: 'Резервные копии и настройки', value: 'backup.,settings.' },
];
const OBJECTS = {
  user: 'Пользователь', setting: 'Настройка', source: 'Источник', run: 'Запуск', table: 'Таблица', quality_rule: 'Правило',
  quality_run: 'Проверка', quarantine: 'Случай', forecast_run: 'Расчёт', marker_review: 'Раунд', backup: 'Копия',
};
const DETAILS = {
  login: 'логин', role: 'роль', role_code: 'роль', failed_logins: 'неудачных входов', locked_until: 'блокировка до', password: 'пароль', is_active: 'активна', login_changed: 'логин изменён', password_changed: 'пароль изменён',
  value: 'значение', is_enabled: 'включено', schedule_cron: 'расписание', source: 'источник', params: 'параметры', target: 'показатель',
  format: 'формат', filter: 'отбор', action: 'решение', comment: 'комментарий', count: 'случаев', corrected_value: 'исправлено на',
  cause: 'причина', index: 'графа', closed: 'закрыто случаев', size: 'размер', strata: 'слоёв', rules_version: 'версия словаря',
  labelled: 'размечено', name: 'файл', note: 'примечание', duration_sec: 'длительность, с', rules_checked: 'правил', rules_failed: 'с нарушениями',
  new_quarantine: 'новых случаев', resolved_quarantine: 'устранено', size_bytes: 'размер, байт', years: 'годы', safety_copy: 'страховочная копия',
};
const ROLE_NAMES = { admin: 'администратор', engineer: 'инженер данных', methodist: 'методист', analyst: 'аналитик' };
const DECISIONS = { take: 'взять в работу', return: 'вернуть в очередь', accept: 'принять', reject: 'отклонить', correct: 'исправить' };

const AuditTab = {
  setup() {
    const rows = ref([]);
    const logins = ref([]);
    const hasMore = ref(false);
    const filter = reactive({ group: '', login: '' });
    const error = ref('');
    const objectLabel = (r) => r.object_type ? `${OBJECTS[r.object_type] || r.object_type} ${r.object_id || ''}` : '–';
    async function load(more = false) {
      error.value = '';
      const q = new URLSearchParams({ limit: 100 });
      if (filter.group) q.set('group', filter.group);
      if (filter.login) q.set('login', filter.login);
      if (more && rows.value.length) q.set('before', rows.value.at(-1).id);
      try {
        const answer = await api('GET', `/api/admin/audit?${q}`);
        rows.value = more ? rows.value.concat(answer.rows) : answer.rows;
        logins.value = answer.logins;
        hasMore.value = answer.has_more;
      } catch (e) { error.value = e.message; }
    }
    onMounted(() => load());
    function valueText(key, value) {
      if (value === true) return 'да';
      if (value === false) return 'нет';
      if (key === 'action') return DECISIONS[value] || value;
      if (key === 'role' || key === 'role_code') return ROLE_NAMES[value] || value;
      return typeof value === 'object' ? JSON.stringify(value) : value;
    }
    const pairs = (d) => Object.entries(d || {}).filter(([, v]) => v !== null && v !== undefined && JSON.stringify(v) !== '{}')
      .map(([k, v]) => `${DETAILS[k] || k}: ${valueText(k, v)}`);
    // Кратко до трёх полей, остальное по нажатию
    function brief(d) { const text = pairs(d).slice(0, 3).join(', '); return text.length > 90 ? text.slice(0, 90) + '…' : text; }
    const hidden = (d) => pairs(d).length > 3 || pairs(d).join(', ').length > 90;
    return { rows, logins, hasMore, filter, error, load, ACTIONS, ACTION_GROUPS, objectLabel, formatDateTime, pairs, brief, hidden };
  },
  template: `
    <section>
      <div class="section-head"><h2>Журнал аудита</h2><button @click="load()">Обновить</button></div>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="filters">
        <label>Действия<select v-model="filter.group" @change="load()"><option value="">все</option><option v-for="g in ACTION_GROUPS" :key="g.value" :value="g.value">{{ g.title }}</option></select></label>
        <label>Пользователь<select v-model="filter.login" @change="load()"><option value="">все</option><option v-for="l in logins" :key="l" :value="l">{{ l }}</option></select></label>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Время</th><th>Пользователь</th><th>Действие</th><th>Объект</th><th>Подробности</th><th>IP</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td class="nowrap">{{ formatDateTime(r.occurred_at) }}</td>
              <td>{{ r.user_login || '–' }}</td>
              <td>{{ ACTIONS[r.action] || r.action }}</td>
              <td>{{ objectLabel(r) }}</td>
              <td><details v-if="hidden(r.details)" class="more"><summary>{{ brief(r.details) }}</summary><div v-for="p in pairs(r.details)" :key="p" class="hint wrap-anywhere">{{ p }}</div></details><span v-else class="hint">{{ brief(r.details) }}</span></td>
              <td>{{ r.client_ip }}</td>
            </tr>
            <tr v-if="!rows.length"><td colspan="6" class="muted empty">Записей нет</td></tr>
          </tbody>
        </table>
      </div>
      <div class="buttons" v-if="hasMore"><button @click="load(true)">Показать более ранние</button></div>
    </section>`,
};

const SettingsTab = {
  setup() {
    const mode = ref('local');
    const guest = ref(false);
    const guestNotice = ref('');
    const guestError = ref('');
    const error = ref('');
    const notice = ref('');
    onMounted(async () => {
      try {
        const settings = await api('GET', '/api/admin/settings');
        mode.value = settings.access_mode; guest.value = settings.guest_enabled;
      } catch (e) { error.value = e.message; }
    });
    async function save() {
      error.value = ''; notice.value = '';
      try {
        const { restart_required } = await api('PUT', '/api/admin/settings', { access_mode: mode.value });
        notice.value = restart_required ? 'Сохранено. Изменение вступит в силу после перезапуска системы.' : 'Режим доступа не изменился.';
      } catch (e) { error.value = e.message; }
    }
    // Действует сразу, без перезапуска
    async function saveGuest() {
      guestError.value = ''; guestNotice.value = '';
      try {
        await api('PUT', '/api/admin/settings', { guest_enabled: guest.value });
        guestNotice.value = guest.value ? 'Просмотр без входа включён.' : 'Просмотр без входа выключен.';
      } catch (e) { guestError.value = e.message; guest.value = !guest.value; }
    }
    return { mode, error, notice, save, guest, guestNotice, guestError, saveGuest };
  },
  template: `
    <section>
      <h2>Настройки</h2>
      <form class="card form-grid" @submit.prevent="save">
        <h3>Доступ к системе</h3>
        <label class="checkbox"><input type="radio" value="local" v-model="mode"> Только с этого компьютера</label>
        <label class="checkbox"><input type="radio" value="lan" v-model="mode"> Из локальной сети (компьютер работает как сервер)</label>
        <p class="hint">Адреса для подключения показаны в окне запуска.</p>
        <p v-if="error" class="error">{{ error }}</p>
        <p v-if="notice" class="notice">{{ notice }}</p>
        <div class="buttons"><button class="primary">Сохранить</button></div>
      </form>
      <div class="card form-grid">
        <h3>Просмотр без входа</h3>
        <label class="checkbox"><input type="checkbox" v-model="guest" @change="saveGuest"> Разрешить просмотр рядовым пользователям без пароля</label>
        <p class="hint">Открываются четыре экрана: профессия, карта, обучение в регионе, где учиться. Видны только сводные данные, отдельные вакансии и работодатели не показываются. Другие компьютеры увидят просмотр, если разрешён доступ из локальной сети.</p>
        <p v-if="guestError" class="error">{{ guestError }}</p>
        <p v-if="guestNotice" class="notice">{{ guestNotice }} <a v-if="guest" href="/#guest" target="_blank">Открыть просмотр</a></p>
      </div>
    </section>`,
};

// Смена своего пароля. У администратора для этого есть вкладка «Моя учётная запись»
const PasswordDialog = {
  components: { PasswordInput },
  emits: ['close', 'changed'],
  setup(props, { emit }) {
    const form = reactive({ current: '', password: '', confirm: '' });
    const error = ref('');
    const busy = ref(false);
    async function submit() {
      error.value = '';
      if (form.password !== form.confirm) { error.value = 'Новые пароли не совпадают'; return; }
      busy.value = true;
      try {
        await api('POST', '/api/auth/password', { current_password: form.current, new_password: form.password });
        emit('changed');
      } catch (e) { error.value = e.message; } finally { busy.value = false; }
    }
    return { form, error, busy, submit };
  },
  template: `
    <div class="modal-backdrop" @click.self="$emit('close')" @keydown.esc="$emit('close')">
      <form class="modal card form-grid" role="dialog" aria-modal="true" aria-label="Смена пароля" style="width: min(420px, 100%)" @submit.prevent="submit">
        <h3>Смена пароля</h3>
        <label style="grid-column: 1 / -1">Текущий пароль<PasswordInput v-model="form.current" autocomplete="current-password" required autofocus /></label>
        <label style="grid-column: 1 / -1">Новый пароль<PasswordInput v-model="form.password" autocomplete="new-password" required /></label>
        <label style="grid-column: 1 / -1">Повторите новый пароль<PasswordInput v-model="form.confirm" autocomplete="new-password" required /></label>
        <p class="hint">После смены потребуется войти заново на всех устройствах.</p>
        <p v-if="error" class="error">{{ error }}</p>
        <div class="buttons"><button class="primary" :disabled="busy">Сменить пароль</button><button type="button" @click="$emit('close')">Отмена</button></div>
      </form>
    </div>`,
};

// Оболочка
// Вкладка, которую сервер знает, а интерфейс ещё нет
const PlaceholderTab = {
  props: ['tab'],
  template: `<section><h2>{{ tab.title }}</h2><div class="card muted">Вкладка недоступна в этой версии интерфейса. Обновите страницу.</div></section>`,
};

const TAB_COMPONENTS = {
  users: UsersTab, account: AccountTab, audit: AuditTab, settings: SettingsTab, backups: BackupTab,
  sources: SourcesTab, pipeline: PipelineTab, logs: LogsTab, data: DataTab, marts: DataTab, 'ops-dashboard': OpsDashboardTab,
  quality: QualityTab, quarantine: QuarantineTab, 'form-versions': FormVersionsTab, 'marker-review': MarkerReviewTab,
  'subject-dashboard': SubjectDashboardTab, 'region-map': RegionMapTab, compare: CompareTab, forecast: ForecastTab, lineage: LineageTab, pk: PkTab,
};

const ShellView = {
  components: { PasswordDialog, ThemeToggle, SettingsMenu },
  props: ['me'],
  emits: ['logout', 'relogin', 'refresh'],
  setup(props) {
    firstLoad();
    const saved = (() => { try { return localStorage.getItem('dpo.tab.' + props.me.role); } catch { return null; } })();
    const known = (id) => props.me.tabs.some(t => t.id === id);
    // Адрес важнее запомненной вкладки. Вкладка чужой роли из ссылки не открывается
    const activeId = ref([readRoute().tab, saved].find(known) || props.me.tabs[0]?.id);
    const active = computed(() => props.me.tabs.find(t => t.id === activeId.value));
    // Возврат «назад» внутри одной вкладки пересоздаёт её с параметрами из адреса
    const visit = ref(0);
    if (readRoute().tab !== activeId.value) writeRoute(activeId.value);
    function remember(id) { try { localStorage.setItem('dpo.tab.' + props.me.role, id); } catch { /* недоступно */ } }
    function select(id, query) {
      firstLoad();
      writeRoute(id, query, true);
      if (id === activeId.value) visit.value += 1;
      activeId.value = id;
      remember(id);
    }
    function follow() {
      const { tab } = readRoute();
      if (!known(tab)) return;
      firstLoad();
      visit.value += 1;
      activeId.value = tab;
      remember(tab);
    }
    onMounted(() => window.addEventListener('popstate', follow));
    onUnmounted(() => window.removeEventListener('popstate', follow));
    const component = computed(() => TAB_COMPONENTS[activeId.value] || PlaceholderTab);
    // Название вкладки браузера: по нему различимы соседние вкладки и записи истории
    watch(active, (tab) => { document.title = tab ? `${tab.title} – ДПО Аналитика` : 'ДПО Аналитика'; window.scrollTo(0, 0); }, { immediate: true });
    onUnmounted(() => { document.title = 'ДПО Аналитика'; });
    const passwordOpen = ref(false);
    const head = ref(null);
    usePinnedHead(head);
    return { activeId, active, select, component, visit, passwordOpen, head };
  },
  template: `
    <div class="shell">
      <div class="shell-head" ref="head"><header class="topbar">
        <div class="brand">ДПО Аналитика</div>
        <div class="user">
          <span>{{ me.login }}</span><span class="badge">{{ me.role_name }}</span>
          <ThemeToggle /><SettingsMenu @password="passwordOpen = true" @logout="$emit('logout')" />
        </div>
      </header>
      <nav class="tabs">
        <button v-for="t in me.tabs" :key="t.id" :class="{ active: t.id === activeId }" @click="select(t.id)">{{ t.title }}</button>
      </nav></div>
      <PasswordDialog v-if="passwordOpen" @close="passwordOpen = false" @changed="$emit('relogin')" />
      <main class="content">
        <component :is="component" :key="activeId + visit" :me="me" :tab="active" @open="select" @relogin="$emit('relogin')" @refresh="$emit('refresh')" />
      </main>
    </div>`,
};

// Приложение
createApp({
  components: { SetupView, LoginView, ShellView, GuestView, ConfirmHost },
  setup() {
    const state = ref('loading');
    const me = ref(null);
    const message = ref('');
    const notice = ref('');
    watch(me, (user) => { serverOffset.value = user?.utc_offset ?? null; }, { flush: 'sync' });

    async function init() {
      try {
        const { needs_setup } = await api('GET', '/api/setup/status');
        if (needs_setup) { state.value = 'setup'; return; }
        // Адрес с #guest открывает просмотр без входа, ссылку можно передать другим
        if (location.hash === '#guest' && (await api('GET', '/api/guest/status')).enabled) { state.value = 'guest'; return; }
        me.value = await api('GET', '/api/auth/me');
        state.value = 'app';
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) { state.value = 'login'; return; }
        // Пока база восстанавливается из копии, экран проверяет её сам и открывается без обновления страницы
        const restoring = e instanceof ApiError && e.status === 503;
        message.value = restoring ? e.message : `Не удалось подключиться к серверу. ${e.message}`;
        state.value = 'error';
        if (restoring) setTimeout(init, 5000);
      }
    }
    function signedIn(user) { me.value = user; notice.value = ''; state.value = 'app'; }
    function toLogin(text = '') { me.value = null; notice.value = text; state.value = 'login'; }
    async function logout() {
      try { await api('POST', '/api/auth/logout'); } catch { /* сессия уже завершена */ }
      history.replaceState(null, '', location.pathname);
      toLogin();
    }
    function openGuest() { history.replaceState(null, '', '#guest'); state.value = 'guest'; }
    function closeGuest() { history.replaceState(null, '', location.pathname); init(); }
    // Адрес экрана остаётся, после входа откроется то же место
    window.addEventListener('dpo:signed-out', () => { if (state.value === 'app') toLogin('Сеанс завершён. Войдите снова.'); });
    onMounted(init);
    return { state, me, message, notice, signedIn, logout, relogin: () => toLogin('Пароль изменён. Войдите снова.'), init, openGuest, closeGuest };
  },
  template: `
    <div v-if="state === 'loading'" class="center-screen muted">Загрузка…</div>
    <div v-else-if="state === 'error'" class="center-screen"><div class="card">{{ message }}</div></div>
    <SetupView v-else-if="state === 'setup'" @done="signedIn" />
    <LoginView v-else-if="state === 'login'" :notice="notice" @done="signedIn" @guest="openGuest" />
    <GuestView v-else-if="state === 'guest'" @login="closeGuest" />
    <ShellView v-else :me="me" @logout="logout" @relogin="relogin" @refresh="init" />
    <ConfirmHost />`,
}).mount('#app');

