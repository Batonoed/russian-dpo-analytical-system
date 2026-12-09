// Вкладки «Данные» (инженер) и «Витрины» (аналитик), просмотр и выгрузка таблиц.
import { ref, reactive, computed, onMounted } from '/static/vendor/vue.esm-browser.prod.js';
import { api, formatDateTime } from '/static/api.js';

const PAGE = 100;

function formatCell(value, type) {
  if (value === null || value === undefined) return '';
  if (type && type.startsWith('timestamp')) return formatDateTime(value);
  if (Array.isArray(value)) return value.join(', ');
  if (typeof value === 'object') return JSON.stringify(value);
  const text = String(value);
  return text.length > 300 ? text.slice(0, 300) + '…' : text;
}

export const DataTab = {
  props: ['tab'],
  setup() {
    const tables = ref([]);
    const selected = ref('');
    const result = ref(null);
    const error = ref('');
    const busy = ref(false);
    const query = reactive({ offset: 0, filterColumn: '', filterValue: '', orderBy: '', desc: false });

    const groups = computed(() => {
      const byLayer = {};
      for (const t of tables.value) (byLayer[t.layer] ||= []).push(t);
      return byLayer;
    });
    const current = computed(() => tables.value.find(t => `${t.schema}.${t.name}` === selected.value));

    function params(extra = {}) {
      const q = new URLSearchParams();
      if (query.filterColumn && query.filterValue) { q.set('filter_column', query.filterColumn); q.set('filter_value', query.filterValue); }
      if (query.orderBy) { q.set('order_by', query.orderBy); q.set('desc', query.desc); }
      for (const [k, v] of Object.entries(extra)) q.set(k, v);
      return q;
    }
    async function load() {
      if (!selected.value) return;
      busy.value = true; error.value = '';
      try {
        result.value = await api('GET', `/api/data/tables/${selected.value}?${params({ limit: PAGE, offset: query.offset })}`);
      } catch (e) { error.value = e.message; result.value = null; }
      finally { busy.value = false; }
    }
    function open(name) {
      selected.value = name;
      Object.assign(query, { offset: 0, filterColumn: '', filterValue: '', orderBy: '', desc: false });
      load();
    }
    function sort(column) {
      if (query.orderBy === column) query.desc = !query.desc; else { query.orderBy = column; query.desc = false; }
      query.offset = 0; load();
    }
    function applyFilter() { query.offset = 0; load(); }
    function page(delta) { query.offset = Math.max(0, query.offset + delta * PAGE); load(); }
    function download(fmt) {
      // Скачивание обычной ссылкой: файл может быть большим и формируется потоком
      location.href = `/api/data/tables/${selected.value}/export?${params({ fmt })}`;
    }
    onMounted(async () => {
      try { tables.value = await api('GET', '/api/data/tables'); } catch (e) { error.value = e.message; }
    });
    return { tables, groups, selected, current, result, error, busy, query, open, sort, applyFilter, page, download, formatCell, PAGE };
  },
  template: `
    <section>
      <h2>{{ tab.title }}</h2>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="data-layout">
        <aside class="card table-list">
          <p v-if="!tables.length" class="muted">Нет доступных таблиц.</p>
          <div v-for="(items, layer) in groups" :key="layer">
            <div class="layer">{{ layer }}</div>
            <button v-for="t in items" :key="t.schema + t.name" :class="{ active: selected === t.schema + '.' + t.name }"
                    @click="open(t.schema + '.' + t.name)" :title="t.description || ''">
              <span>{{ t.name }}</span><span class="hint">{{ t.is_view ? 'представление' : t.estimated_rows == null ? '–' : '≈' + t.estimated_rows.toLocaleString('ru-RU') }}</span>
            </button>
          </div>
        </aside>
        <div class="data-view">
          <div v-if="!selected" class="card muted">Выберите таблицу слева.</div>
          <template v-else>
            <div class="section-head">
              <div><h3>{{ selected }}</h3><div class="hint">{{ current?.description }}</div></div>
              <div class="buttons"><button @click="download('csv')">Скачать CSV</button><button @click="download('xlsx')">Скачать XLSX</button></div>
            </div>
            <form class="filters" @submit.prevent="applyFilter" v-if="result">
              <label>Столбец<select v-model="query.filterColumn"><option value="">–</option><option v-for="c in result.columns" :value="c.name">{{ c.name }}</option></select></label>
              <label>Содержит<input v-model="query.filterValue" placeholder="текст"></label>
              <button class="primary">Применить</button>
              <span class="hint" v-if="result.total_filtered !== null">найдено строк {{ result.total_filtered.toLocaleString('ru-RU') }}</span>
            </form>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th v-for="c in result?.columns || []" :key="c.name" @click="sort(c.name)" class="clickable" :title="c.type">
                  {{ c.name }}<span v-if="query.orderBy === c.name">{{ query.desc ? ' ↓' : ' ↑' }}</span>
                </th></tr></thead>
                <tbody>
                  <tr v-for="(row, i) in result?.rows || []" :key="i">
                    <td v-for="c in result.columns" :key="c.name">{{ formatCell(row[c.name], c.type) }}</td>
                  </tr>
                  <tr v-if="result && !result.rows.length"><td :colspan="result.columns.length" class="muted">Нет строк</td></tr>
                </tbody>
              </table>
            </div>
            <div class="buttons" v-if="result">
              <button :disabled="query.offset === 0 || busy" @click="page(-1)">← Назад</button>
              <span class="hint">строки {{ query.offset + 1 }}–{{ query.offset + result.rows.length }}</span>
              <button :disabled="!result.has_more || busy" @click="page(1)">Вперёд →</button>
            </div>
          </template>
        </div>
      </div>
    </section>`,
};
