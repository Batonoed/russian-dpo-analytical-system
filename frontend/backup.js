// Вкладка администратора «Резервные копии».
import { ref, reactive, computed, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { decimal } from '/static/charts.js';
import { api, formatDateTime } from '/static/api.js';
import { ask } from '/static/ui.js';

function size(bytes) {
  if (bytes === null || bytes === undefined) return '–';
  const mb = bytes / 1024 / 1024;
  return mb >= 1024 ? decimal((mb / 1024).toFixed(1)) + ' ГБ' : Math.round(mb).toLocaleString('ru-RU') + ' МБ';
}

export const BackupTab = {
  setup() {
    const data = ref({ items: [], job: null, directory: '', database_size: null });
    const form = reactive({ note: '' });
    const auto = reactive({ enabled: false, every_days: 7, keep: 3 });
    const autoNotice = ref('');
    let autoLoaded = false;  // опрос состояния не сбрасывает несохранённый выбор
    const error = ref('');
    const notice = ref('');
    const unreachable = ref(false);
    let timer = null;

    async function load() {
      try {
        data.value = await api('GET', '/api/admin/backups');
        unreachable.value = false;
        error.value = '';
        if (!autoLoaded) { Object.assign(auto, data.value.auto); autoLoaded = true; }
      } catch (e) {
        // Во время восстановления база недоступна, опрос продолжается
        if (running.value || e.status === 503) unreachable.value = true; else error.value = e.message;
      }
      schedule();
    }
    function schedule() {
      clearTimeout(timer);
      if (running.value || unreachable.value) timer = setTimeout(load, 3000);
    }
    const job = computed(() => data.value.job);
    const running = computed(() => job.value && job.value.status === 'running');

    async function create() {
      error.value = ''; notice.value = '';
      try {
        await api('POST', '/api/admin/backups', { note: form.note || null });
        form.note = '';
        await load();
      } catch (e) { error.value = e.message; }
    }
    async function saveAuto() {
      error.value = ''; autoNotice.value = '';
      try {
        await api('PUT', '/api/admin/backups/auto', { ...auto });
        autoNotice.value = auto.enabled ? 'Автоматические копии включены.' : 'Автоматические копии выключены.';
      } catch (e) { error.value = e.message; }
    }
    async function restore(item) {
      error.value = ''; notice.value = '';
      if (!(await ask({ title: 'Восстановить данные из копии?', danger: true, action: 'Восстановить',
        text: `${item.name}

Текущие данные будут заменены. Перед этим система сама сохранит их копию. Загрузки остановятся, интерфейс на несколько минут станет недоступен.` }))) return;
      try {
        await api('POST', `/api/admin/backups/${encodeURIComponent(item.name)}/restore`);
        await load();
      } catch (e) { error.value = e.message; }
    }
    async function remove(item) {
      error.value = ''; notice.value = '';
      if (!(await ask({ title: 'Удалить копию?', text: `${item.name}

Файл будет удалён с диска.`, action: 'Удалить', danger: true }))) return;
      try {
        await api('DELETE', `/api/admin/backups/${encodeURIComponent(item.name)}`);
        notice.value = 'Копия удалена';
        await load();
      } catch (e) { error.value = e.message; }
    }
    onMounted(load);
    onUnmounted(() => clearTimeout(timer));
    return { data, form, auto, autoNotice, saveAuto, error, notice, unreachable, job, running, load, create, restore, remove, size, formatDateTime };
  },
  template: `
    <section>
      <div class="section-head"><h2>Резервные копии</h2><button @click="load" :disabled="running">Обновить</button></div>
      <p class="hint">В копию входит вся база, файлы источников не входят.</p>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>

      <div class="card form-grid">
        <label style="grid-column: 1 / -1">Примечание к копии, необязательно<input v-model="form.note" placeholder="например, перед переносом на другой компьютер" :disabled="running"></label>
        <div class="buttons"><button class="primary" :disabled="running" @click="create">Создать копию</button></div>
        <p class="hint">Размер базы {{ size(data.database_size) }}, копия в несколько раз меньше.</p>
      </div>

      <form class="card form-grid" @submit.prevent="saveAuto">
        <h3>Автоматические копии</h3>
        <label class="checkbox"><input type="checkbox" v-model="auto.enabled"> Снимать копии по расписанию, пока программа открыта</label>
        <label>Как часто<select v-model.number="auto.every_days" :disabled="!auto.enabled"><option :value="1">каждый день</option><option :value="7">раз в неделю</option><option :value="30">раз в месяц</option></select></label>
        <label>Хранить последних<select v-model.number="auto.keep" :disabled="!auto.enabled"><option v-for="n in [1, 2, 3, 5, 10]" :key="n" :value="n">{{ n }}</option></select></label>
        <div class="buttons"><button class="primary">Сохранить</button></div>
        <p class="hint">Удаляются только старые автоматические копии, созданные вручную остаются.</p>
        <p v-if="autoNotice" class="notice">{{ autoNotice }}</p>
      </form>

      <p v-if="unreachable" class="notice">Идёт восстановление. База в это время недоступна, интерфейс вернётся сам через несколько минут.</p>
      <div v-else-if="job" class="card">
        <h3>{{ job.kind === 'backup' ? 'Создание копии' : 'Восстановление из копии' }}</h3>
        <p><span class="status" :class="job.status === 'running' ? 'st-running' : job.status === 'success' ? 'st-success' : 'st-failed'">{{ job.status === 'running' ? 'Выполняется' : job.status === 'success' ? 'Готово' : 'Ошибка' }}</span>
          {{ job.message }}</p>
        <p class="hint">Начато {{ formatDateTime(job.started_at) }}<template v-if="job.finished_at">, завершено {{ formatDateTime(job.finished_at) }}</template>. Запустил {{ job.login }}.</p>
      </div>

      <div class="table-wrap">
        <table>
          <thead><tr><th>Файл</th><th>Размер</th><th>Создана</th><th>Версия программы</th><th>Примечание</th><th></th></tr></thead>
          <tbody>
            <tr v-for="item in data.items" :key="item.name">
              <td class="nowrap">{{ item.name }}</td>
              <td class="nowrap">{{ size(item.size) }}</td>
              <td class="nowrap">{{ formatDateTime(item.created_at) }}</td>
              <td>{{ item.version || '–' }}</td>
              <td class="details">{{ item.note || (item.known ? '' : 'файл добавлен в папку вручную') }}</td>
              <td class="actions">
                <a class="button" :href="'/api/admin/backups/' + encodeURIComponent(item.name)" download>Скачать</a>
                <button :disabled="running" @click="restore(item)">Восстановить</button>
                <button class="danger" :disabled="running" @click="remove(item)">Удалить</button>
              </td>
            </tr>
            <tr v-if="!data.items.length"><td colspan="6" class="muted empty">Копий пока нет</td></tr>
          </tbody>
        </table>
      </div>

      <p class="hint">При восстановлении текущие данные будут заменены. Перед этим система сохранит их копию.</p>
      <details class="card more">
        <summary>Перенос на другой компьютер</summary>
        <ol class="hint">
          <li>На этом компьютере создайте копию и скачайте её.</li>
          <li>На другом компьютере распакуйте папку программы и запустите её один раз.</li>
          <li>Положите файл копии в папку <code>{{ data.directory }}</code>, обновите список и нажмите «Восстановить».</li>
          <li>Папку внешнего сборщика вакансий скопируйте отдельно.</li>
        </ol>
      </details>
    </section>`,
};
