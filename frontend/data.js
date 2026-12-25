// Вкладки «Данные» (инженер) и «Витрины» (аналитик), просмотр и выгрузка таблиц.
import { ref, reactive, computed, onMounted } from '/static/vendor/vue.esm-browser.prod.js';
import { api, formatDateTime } from '/static/api.js';

const PAGE = 100;
// Столбцы витрин с кодами показываются названиями, сам код – во всплывающей подсказке
const TERRITORY_COLUMNS = ['territory_code', 'federal_district_code', 'district_code'];
const OKVED_COLUMNS = ['okved_row_no', 'top_deficit_okved'];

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
  setup(props) {
    const tables = ref([]);
    const selected = ref('');
    const result = ref(null);
    const error = ref('');
    const busy = ref(false);
    const query = reactive({ offset: 0, filterColumn: '', filterValue: '', orderBy: '', desc: false });

    const find = ref('');
    // Поиск по имени и описанию: аналитик ищет «обеспеченность», а не training_coverage
    const groups = computed(() => {
      const wanted = find.value.trim().toLowerCase().replace(/ё/g, 'е');
      const byLayer = {};
      for (const t of tables.value) {
        if (wanted && !`${t.name} ${t.description || ''}`.toLowerCase().replace(/ё/g, 'е').includes(wanted)) continue;
        (byLayer[t.layer] ||= []).push(t);
      }
      return byLayer;
    });
    const current = computed(() => tables.value.find(t => `${t.schema}.${t.name}` === selected.value));

    function params(extra = {}) {
      const q = new URLSearchParams();
      if (query.filterColumn && query.filterValue) {
        q.set('filter_column', query.filterColumn);
        q.set('filter_value', codeOf(query.filterColumn, query.filterValue.trim()));
        if (dictionary(query.filterColumn)) q.set('filter_exact', true);
      }
      if (query.orderBy) { q.set('order_by', query.orderBy); q.set('desc', query.desc); }
      for (const [k, v] of Object.entries(extra)) q.set(k, v);
      return q;
    }
    const names = reactive({ territory: {}, okved: {} });
    async function loadNames() {
      const read = async (table) => (await api('GET', `/api/data/tables/mart.${table}?limit=300`)).rows;
      try {
        for (const r of await read('dim_territory')) names.territory[r.code] = r.name;
        for (const r of await read('dim_okved')) names.okved[r.row_no] = `${r.okved_section}. ${r.name}`;
      } catch { /* останутся коды */ }
    }
    // В самих справочниках код нужен рядом с названием, поэтому там он не заменяется
    const dictionary = (column) => (!props.tab || props.tab.id !== 'marts' || selected.value.startsWith('mart.dim_') ? null
      : TERRITORY_COLUMNS.includes(column) ? names.territory : OKVED_COLUMNS.includes(column) ? names.okved : null);
    function cell(value, column) {
      const known = dictionary(column.name)?.[value];
      return known ? { text: known, title: `код ${value}` } : { text: formatCell(value, column.type), title: null };
    }
    // Отбор по названию: «Карелия» превращается в код территории
    function codeOf(column, text) {
      const book = dictionary(column);
      if (!book) return text;
      const same = (s) => s.toLowerCase().replace(/ё/g, 'е');
      const found = Object.entries(book).filter(([code, name]) => same(name).includes(same(text)) || code === text);
      const exact = found.find(([code, name]) => same(name) === same(text) || code === text);
      if (exact) return exact[0];
      if (found.length === 1) return found[0][0];
      if (found.length) throw new Error(`Подходит несколько названий: ${found.slice(0, 5).map(([, name]) => name).join(', ')}. Уточните`);
      return text;
    }
    async function load() {
      if (!selected.value) return;
      busy.value = true; error.value = '';
      try {
        result.value = await api('GET', `/api/data/tables/${selected.value}?${params({ limit: PAGE, offset: query.offset })}`);
      } catch (e) { error.value = e.message; }  // прежние строки и отбор остаются, чтобы его поправить
      finally { busy.value = false; }
    }
    function open(name) {
      selected.value = name;
      result.value = null;
      Object.assign(query, { offset: 0, filterColumn: '', filterValue: '', orderBy: '', desc: false });
      load();
    }
    function sort(column) {
      if (query.orderBy === column) query.desc = !query.desc; else { query.orderBy = column; query.desc = false; }
      query.offset = 0; load();
    }
    function applyFilter() { query.offset = 0; load(); }
    function page(delta) { query.offset = Math.max(0, query.offset + delta * PAGE); load(); }
    async function download(fmt) {
      error.value = '';
      const url = `/api/data/tables/${selected.value}/export?`;
      try {
        // На лист Excel помещается миллион строк, проверка до скачивания
        if (fmt === 'xlsx') { busy.value = true; await api('GET', url + params({ fmt, check: true })); }
        // Скачивание обычной ссылкой: файл может быть большим и формируется потоком
        location.href = url + params({ fmt });
      } catch (e) { error.value = e.message; } finally { busy.value = false; }
    }
    onMounted(async () => {
      if (props.tab?.id === 'marts') loadNames();
      try { tables.value = await api('GET', '/api/data/tables'); } catch (e) { error.value = e.message; }
    });
    return { tables, groups, find, selected, current, result, error, busy, query, open, sort, applyFilter, page, download, cell, PAGE };
  },
  template: `
    <section>
      <h2>{{ tab.title }}</h2>
      <p v-if="error" class="error">{{ error }}</p>
      <div class="data-layout">
        <aside class="card table-list">
          <input v-model="find" type="search" class="table-find" placeholder="Найти по названию или описанию" aria-label="Найти таблицу">
          <p v-if="!tables.length" class="muted empty">Нет доступных таблиц.</p>
          <p v-else-if="!Object.keys(groups).length" class="muted">Ничего не найдено.</p>
          <div v-for="(items, layer) in groups" :key="layer">
            <div class="layer">{{ layer }}</div>
            <button v-for="t in items" :key="t.schema + t.name" :class="{ active: selected === t.schema + '.' + t.name }"
                    @click="open(t.schema + '.' + t.name)" :title="t.description || ''">
              <span>{{ t.name }}<span v-if="tab.id === 'marts' && t.description" class="table-about">{{ t.description }}</span></span><span class="hint nowrap">{{ t.is_view ? 'представление' : t.estimated_rows == null ? '–' : '≈' + t.estimated_rows.toLocaleString('ru-RU') }}</span>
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
              <label>Столбец<select v-model="query.filterColumn"><option value="">–</option><option v-for="c in result.columns" :value="c.name">{{ c.name }}{{ c.description ? ' – ' + c.description.split('.')[0].slice(0, 60) : '' }}</option></select></label>
              <label>Содержит<input v-model="query.filterValue" placeholder="текст"></label>
              <button class="primary">Применить</button>
              <span class="hint" v-if="result.total_filtered !== null">найдено строк {{ result.total_filtered.toLocaleString('ru-RU') }}</span>
            </form>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th v-for="c in result?.columns || []" :key="c.name" @click="sort(c.name)" class="clickable" :title="c.type">
                  {{ c.name }}<span v-if="query.orderBy === c.name">{{ query.desc ? ' ↓' : ' ↑' }}</span>
                  <div v-if="c.description" class="col-note" :title="c.description">{{ c.description }}</div>
                </th></tr></thead>
                <tbody>
                  <tr v-for="(row, i) in result?.rows || []" :key="i">
                    <td v-for="c in result.columns" :key="c.name" :title="cell(row[c.name], c).title">{{ cell(row[c.name], c).text }}</td>
                  </tr>
                  <tr v-if="result && !result.rows.length"><td :colspan="result.columns.length" class="muted empty">Нет строк</td></tr>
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
