// Вкладка администратора «Резервные копии».
import { ref, reactive, computed, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { api, formatDateTime } from '/static/api.js';

function size(bytes) {
  if (bytes === null || bytes === undefined) return '–';
  const mb = bytes / 1024 / 1024;
  return mb >= 1024 ? (mb / 1024).toFixed(1).replace('.', ',') + ' ГБ' : Math.round(mb).toLocaleString('ru-RU') + ' МБ';
}

export const BackupTab = {
  setup() {
    const data = ref({ items: [], job: null, directory: '', database_size: null });
    const form = reactive({ note: '' });
    const error = ref('');
    const notice = ref('');
    const unreachable = ref(false);
    let timer = null;

    async function load() {
      try {
        data.value = await api('GET', '/api/admin/backups');
        unreachable.value = false;
        error.value = '';
      } catch (e) {
        // Во время восстановления база недоступна, опрос продолжается
        if (running.value) unreachable.value = true; else error.value = e.message;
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
    async function restore(item) {
      error.value = ''; notice.value = '';
      if (!confirm(`Восстановить данные из копии ${item.name}?\n\nТекущие данные будут заменены. Перед восстановлением система сама снимет копию текущего состояния. Загрузки остановятся, интерфейс на несколько минут станет недоступен.`)) return;
      try {
        await api('POST', `/api/admin/backups/${encodeURIComponent(item.name)}/restore`);
        await load();
      } catch (e) { error.value = e.message; }
    }
    async function remove(item) {
      error.value = ''; notice.value = '';
      if (!confirm(`Удалить копию ${item.name}? Файл будет удалён с диска.`)) return;
      try {
        await api('DELETE', `/api/admin/backups/${encodeURIComponent(item.name)}`);
        notice.value = 'Копия удалена';
        await load();
      } catch (e) { error.value = e.message; }
    }
    onMounted(load);
    onUnmounted(() => clearTimeout(timer));
    return { data, form, error, notice, unreachable, job, running, load, create, restore, remove, size, formatDateTime };
  },
  template: `
    <section>
      <div class="section-head"><h2>Резервные копии</h2><button @click="load" :disabled="running">Обновить</button></div>
      <p class="hint">Копия снимается штатными средствами PostgreSQL, которые поставляются с программой. В неё входит вся база – учётные записи, вакансии, своды 1-ПК, витрины, прогнозы, карантин и журналы. Сырые файлы источников и архив внешнего сборщика вакансий в копию не входят, они нужны только для повторного разбора.</p>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>

      <div class="card form-grid">
        <label style="grid-column: 1 / -1">Примечание к копии, необязательно<input v-model="form.note" placeholder="например, перед переносом на другой компьютер" :disabled="running"></label>
        <div class="buttons"><button class="primary" :disabled="running" @click="create">Создать копию</button></div>
        <p class="hint">Размер базы сейчас {{ size(data.database_size) }}. Копия сжимается, обычно она в несколько раз меньше. На время создания копии система продолжает работать.</p>
      </div>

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
              <td>{{ size(item.size) }}</td>
              <td class="nowrap">{{ formatDateTime(item.created_at) }}</td>
              <td>{{ item.version || '–' }}</td>
              <td class="details">{{ item.note || (item.known ? '' : 'файл добавлен в папку вручную') }}</td>
              <td class="actions">
                <a class="button" :href="'/api/admin/backups/' + encodeURIComponent(item.name)" download>Скачать</a>
                <button :disabled="running" @click="restore(item)">Восстановить</button>
                <button class="danger" :disabled="running" @click="remove(item)">Удалить</button>
              </td>
            </tr>
            <tr v-if="!data.items.length"><td colspan="6" class="muted">Копий пока нет</td></tr>
          </tbody>
        </table>
      </div>

      <div class="card">
        <h3>Перенос на другой компьютер</h3>
        <p class="hint">Порядок такой. На этом компьютере создайте копию и скачайте её. На другом компьютере распакуйте папку программы, запустите её один раз (создастся пустая база), затем положите файл копии в папку <code>{{ data.directory }}</code>, обновите список и нажмите «Восстановить». Файлы, положенные в папку вручную, видны в списке наравне с созданными здесь.</p>
        <p class="hint">Что нужно знать о восстановлении. Текущие данные заменяются целиком, поэтому система сначала снимает копию текущего состояния – если восстановление сорвётся, она вернёт всё как было. Загрузки на это время останавливаются, а после восстановления база приводится к версии программы. Учётные записи берутся из копии, поэтому может потребоваться повторный вход.</p>
        <p class="hint">Архив внешнего сборщика вакансий переносится отдельно, обычным копированием его папки. Без него система соберёт только вакансии, открытые на момент первой загрузки.</p>
      </div>
    </section>`,
};
