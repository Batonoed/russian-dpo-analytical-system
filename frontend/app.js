import { createApp, reactive, ref, onMounted, computed } from '/static/vendor/vue.esm-browser.prod.js';
import { api, ApiError, formatDateTime } from '/static/api.js';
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

// Первичная настройка
const SetupView = {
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
    <div class="center-screen">
      <form class="card auth-card" @submit.prevent="submit">
        <h1>Первый запуск</h1>
        <p class="muted">Создайте учётную запись администратора.</p>
        <label>Логин<input v-model.trim="form.login" autocomplete="username" required autofocus></label>
        <label>Пароль<input v-model="form.password" type="password" autocomplete="new-password" required></label>
        <label>Повторите пароль<input v-model="form.confirm" type="password" autocomplete="new-password" required></label>
        <p class="hint">Логин из латинских букв и цифр, пароль от 8 символов.</p>
        <p v-if="error" class="error">{{ error }}</p>
        <button class="primary" :disabled="busy">Создать и войти</button>
      </form>
    </div>`,
};

// Вход
const LoginView = {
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
    <div class="center-screen">
      <form class="card auth-card" @submit.prevent="submit">
        <h1>ДПО Аналитика</h1>
        <p class="muted">Прогнозно-аналитическая система соответствия ДПО потребностям рынка труда</p>
        <label>Логин<input v-model.trim="form.login" autocomplete="username" required autofocus></label>
        <label>Пароль<input v-model="form.password" type="password" autocomplete="current-password" required></label>
        <p v-if="error" class="error">{{ error }}</p>
        <button class="primary" :disabled="busy">Войти</button>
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
      if (!confirm(`Удалить учётную запись «${user.login}»? Действие необратимо.`)) return;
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

const AuditTab = {
  setup() {
    const rows = ref([]);
    const error = ref('');
    const ACTIONS = {
      'setup.admin_created': 'Создан администратор', 'auth.login': 'Вход', 'auth.logout': 'Выход',
      'auth.login_failed': 'Неудачный вход', 'auth.login_locked': 'Вход при блокировке',
      'user.created': 'Создана учётная запись', 'user.updated': 'Изменена учётная запись', 'user.deleted': 'Удалена учётная запись',
      'account.updated': 'Изменена своя учётная запись', 'settings.updated': 'Изменены настройки',
      'source.updated': 'Изменён источник', 'run.started': 'Запущена загрузка', 'run.cancelled': 'Отменена загрузка', 'data.exported': 'Выгрузка данных',
      'quality_rule.updated': 'Изменено правило качества', 'quality.checks_started': 'Запущены проверки качества', 'forecast.started': 'Запущен расчёт прогноза',
      'quarantine.decision': 'Решение по карантину', 'quarantine.bulk_decision': 'Групповое решение по карантину',
    };
    const OBJECTS = { user: 'Пользователь', setting: 'Настройка', source: 'Источник', run: 'Запуск' };
    const objectLabel = (r) => r.object_type ? `${OBJECTS[r.object_type] || r.object_type} ${r.object_id || ''}` : '–';
    async function load() {
      try { rows.value = await api('GET', '/api/admin/audit?limit=300'); } catch (e) { error.value = e.message; }
    }
    onMounted(load);
    // Подробности кратко: до трёх полей, полный JSON по «Подробнее»
    const brief = (d) => Object.entries(d || {}).slice(0, 3)
      .map(([k, v]) => `${k}: ${typeof v === 'object' && v !== null ? JSON.stringify(v) : v}`).join(', ').slice(0, 90);
    return { rows, error, load, ACTIONS, objectLabel, formatDateTime, JSON, brief };
  },
  template: `
    <section>
      <div class="section-head"><h2>Журнал аудита</h2><button @click="load">Обновить</button></div>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Время</th><th>Пользователь</th><th>Действие</th><th>Объект</th><th>Подробности</th><th>IP</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td class="nowrap">{{ formatDateTime(r.occurred_at) }}</td>
              <td>{{ r.user_login || '–' }}</td>
              <td>{{ ACTIONS[r.action] || r.action }}</td>
              <td>{{ objectLabel(r) }}</td>
              <td class="details"><details v-if="Object.keys(r.details).length" class="more"><summary>{{ brief(r.details) }}</summary><div>{{ JSON.stringify(r.details) }}</div></details></td>
              <td>{{ r.client_ip }}</td>
            </tr>
          </tbody>
        </table>
      </div>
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
  'subject-dashboard': SubjectDashboardTab, 'region-map': RegionMapTab, forecast: ForecastTab, lineage: LineageTab, pk: PkTab,
};

const ShellView = {
  props: ['me'],
  emits: ['logout', 'relogin', 'refresh'],
  setup(props) {
    const saved = (() => { try { return localStorage.getItem('dpo.tab.' + props.me.role); } catch { return null; } })();
    const activeId = ref(props.me.tabs.some(t => t.id === saved) ? saved : props.me.tabs[0]?.id);
    const active = computed(() => props.me.tabs.find(t => t.id === activeId.value));
    function select(id) {
      activeId.value = id;
      try { localStorage.setItem('dpo.tab.' + props.me.role, id); } catch { /* недоступно */ }
    }
    const component = computed(() => TAB_COMPONENTS[activeId.value] || PlaceholderTab);
    return { activeId, active, select, component };
  },
  template: `
    <div class="shell">
      <header class="topbar">
        <div class="brand">ДПО Аналитика</div>
        <div class="user">
          <span>{{ me.login }}</span><span class="badge">{{ me.role_name }}</span>
          <button @click="$emit('logout')">Выйти</button>
        </div>
      </header>
      <nav class="tabs">
        <button v-for="t in me.tabs" :key="t.id" :class="{ active: t.id === activeId }" @click="select(t.id)">{{ t.title }}</button>
      </nav>
      <main class="content">
        <component :is="component" :key="activeId" :me="me" :tab="active" @open="select" @relogin="$emit('relogin')" @refresh="$emit('refresh')" />
      </main>
    </div>`,
};

// Приложение
createApp({
  components: { SetupView, LoginView, ShellView, GuestView },
  setup() {
    const state = ref('loading');
    const me = ref(null);
    const message = ref('');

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
        message.value = e.message; state.value = 'error';
      }
    }
    function signedIn(user) { me.value = user; state.value = 'app'; }
    async function logout() {
      try { await api('POST', '/api/auth/logout'); } catch { /* сессия уже завершена */ }
      me.value = null; state.value = 'login';
    }
    function openGuest() { history.replaceState(null, '', '#guest'); state.value = 'guest'; }
    function closeGuest() { history.replaceState(null, '', location.pathname); init(); }
    function relogin() { me.value = null; state.value = 'login'; }
    onMounted(init);
    return { state, me, message, signedIn, logout, relogin, init, openGuest, closeGuest };
  },
  template: `
    <div v-if="state === 'loading'" class="center-screen muted">Загрузка…</div>
    <div v-else-if="state === 'error'" class="center-screen"><div class="card">Не удалось подключиться к серверу. {{ message }}</div></div>
    <SetupView v-else-if="state === 'setup'" @done="signedIn" />
    <LoginView v-else-if="state === 'login'" @done="signedIn" @guest="openGuest" />
    <GuestView v-else-if="state === 'guest'" @login="closeGuest" />
    <ShellView v-else :me="me" @logout="logout" @relogin="relogin" @refresh="init" />`,
}).mount('#app');

// Ответ 401 возвращает на экран входа
window.addEventListener('unhandledrejection', (event) => {
  if (event.reason instanceof ApiError && event.reason.status === 401) location.reload();
});
