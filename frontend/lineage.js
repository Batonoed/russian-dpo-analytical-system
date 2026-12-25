// Схема происхождения показателей.
import { ref, computed, onMounted, nextTick, watch } from '/static/vendor/vue.esm-browser.prod.js';
import { api, formatDateTime } from '/static/api.js';
import { themeColors, useChart, num } from '/static/charts.js';
import { initial, writeRoute } from '/static/route.js';
import { onThemeChange } from '/static/theme.js';

export const LAYERS = {
  source: { title: 'Источник', color: '#1f6feb' },
  raw: { title: 'Сырой слой', color: '#6b7280' },
  stg: { title: 'Промежуточный слой', color: '#0f9aa8' },
  core: { title: 'Ядро', color: '#2e7d32' },
  meta: { title: 'Журнал, контроль качества', color: '#b7791f' },
  mart: { title: 'Витрина', color: '#8e44ad' },
  indicator: { title: 'Показатель', color: '#d97706' },
  dashboard: { title: 'Дашборд', color: '#c62828' },
};
const STATUS = { success: 'успешно', partial: 'с отклонениями', failed: 'ошибка', cancelled: 'отменена', running: 'выполняется', queued: 'в очереди' };

// Слой – полоса столбцов, столбец внутри слоя – длина пути по связям внутри слоя.
// Порядок в столбце – по среднему положению соседей
export function layout(nodes, edges) {
  const parents = Object.fromEntries(nodes.map(n => [n.code, []]));
  const children = Object.fromEntries(nodes.map(n => [n.code, []]));
  for (const e of edges) { parents[e.to_code].push(e.from_code); children[e.from_code].push(e.to_code); }
  const layerOrder = Object.keys(LAYERS);
  const layerOf = Object.fromEntries(nodes.map(n => [n.code, n.layer]));
  const local = {};
  const visit = (code, stack = new Set()) => {
    if (local[code] !== undefined) return local[code];
    if (stack.has(code)) return 0; // защита от цикла
    stack.add(code);
    const same = parents[code].filter(p => layerOf[p] === layerOf[code]);
    local[code] = same.length ? Math.max(...same.map(p => visit(p, stack) + 1)) : 0;
    return local[code];
  };
  nodes.forEach(n => visit(n.code));
  const offset = {};
  let next = 0;
  for (const layer of layerOrder) {
    const members = nodes.filter(n => n.layer === layer);
    if (!members.length) continue;
    offset[layer] = next;
    next += 1 + Math.max(...members.map(n => local[n.code]));
  }
  const depth = Object.fromEntries(nodes.map(n => [n.code, offset[n.layer] + local[n.code]]));

  const columns = [];
  for (const n of nodes) (columns[depth[n.code]] ||= []).push(n.code);
  const byCode = Object.fromEntries(nodes.map(n => [n.code, n]));
  const pos = {};
  const seed = (col) => col.sort((a, b) => layerOrder.indexOf(byCode[a].layer) - layerOrder.indexOf(byCode[b].layer) || a.localeCompare(b));
  columns.forEach((col, i) => { seed(col); col.forEach((code, j) => { pos[code] = j; }); });
  const avg = (list) => list.length ? list.reduce((s, c) => s + pos[c], 0) / list.length : null;
  const reorder = (col, neighbours) => {
    const keyed = col.map((code, j) => ({ code, key: avg(neighbours(code)) ?? j }));
    keyed.sort((a, b) => a.key - b.key);
    keyed.forEach((k, j) => { pos[k.code] = j; col[j] = k.code; });
  };
  for (let pass = 0; pass < 3; pass++) {
    for (let i = 1; i < columns.length; i++) if (columns[i]) reorder(columns[i], c => parents[c]);
    for (let i = columns.length - 2; i >= 0; i--) if (columns[i]) reorder(columns[i], c => children[c]);
  }
  const rows = Math.max(...Array.from(columns, c => (c || []).length));
  const coords = {};
  columns.forEach((col, i) => (col || []).forEach((code, j) => {
    coords[code] = { x: i, y: j + (rows - col.length) / 2 };
  }));
  return { coords, columns: columns.length, rows, parents, children };
}

function closure(start, next) {
  const seen = new Set([start]);
  const queue = [start];
  while (queue.length) for (const n of next[queue.shift()] || []) if (!seen.has(n)) { seen.add(n); queue.push(n); }
  return seen;
}

export const LineageTab = {
  setup() {
    const data = ref(null);
    const error = ref('');
    const selected = ref(initial('lineage', 'node', null, ''));
    const chartEl = ref(null);
    const scrollEl = ref(null);
    const draw = useChart(chartEl);
    const COL_W = 190;
    const ROW_H = 46;

    const full = computed(() => data.value ? layout(data.value.nodes, data.value.edges) : null);
    // Для выбранного узла рисуется только его цепочка: на общей схеме она терялась среди сотни узлов
    const view = computed(() => {
      const rel = related.value;
      if (!rel) return data.value;
      return { nodes: data.value.nodes.filter(n => rel.has(n.code)),
               edges: data.value.edges.filter(e => rel.has(e.from_code) && rel.has(e.to_code)) };
    });
    const graph = computed(() => !view.value ? null : related.value ? layout(view.value.nodes, view.value.edges) : full.value);
    const byCode = computed(() => Object.fromEntries((data.value?.nodes || []).map(n => [n.code, n])));
    const targets = computed(() => (data.value?.nodes || []).filter(n => n.layer === 'indicator' || n.layer === 'dashboard')
      .sort((a, b) => (a.layer === 'dashboard') - (b.layer === 'dashboard') || a.name.localeCompare(b.name, 'ru')));
    // Поля в половину ячейки, чтобы крайние узлы не обрезались
    const size = computed(() => graph.value ? { width: graph.value.columns * COL_W, height: graph.value.rows * ROW_H } : { width: 0, height: 0 });

    // Для показателя и дашборда – цепочка до источников, для остальных – в обе стороны
    const related = computed(() => {
      const node = byCode.value[selected.value];
      if (!node || !full.value) return null;
      const up = closure(selected.value, full.value.parents);
      if (node.layer === 'indicator' || node.layer === 'dashboard') return up;
      return new Set([...up, ...closure(selected.value, full.value.children)]);
    });
    const chain = computed(() => {
      if (!related.value) return [];
      const g = graph.value;
      return data.value.edges.filter(e => related.value.has(e.from_code) && related.value.has(e.to_code))
        .sort((a, b) => g.coords[a.from_code].x - g.coords[b.from_code].x || g.coords[a.to_code].x - g.coords[b.to_code].x);
    });
    const incoming = computed(() => selected.value ? data.value.edges.filter(e => e.to_code === selected.value) : []);
    const outgoing = computed(() => selected.value ? data.value.edges.filter(e => e.from_code === selected.value) : []);

    function render() {
      const g = graph.value;
      if (!g) return;
      const c = themeColors();
      const chosen = Boolean(related.value);
      draw({
        animation: false,
        tooltip: { confine: true, formatter: (p) => p.dataType === 'edge'
          ? `${byCode.value[p.data.source].name} → ${byCode.value[p.data.target].name}<br><span style="white-space:normal">${p.data.transformation}</span>`
          : `<b>${p.data.fullName}</b><br>${LAYERS[p.data.layer].title}${p.data.description ? '<br>' + p.data.description : ''}` },
        series: [{
          type: 'graph', layout: 'none', roam: false, left: COL_W / 2, right: COL_W / 2, top: ROW_H / 2, bottom: ROW_H / 2,
          edgeSymbol: ['none', 'arrow'], edgeSymbolSize: 6,
          data: view.value.nodes.map(n => ({
            id: n.code, name: n.code, fullName: n.name, layer: n.layer, description: n.description,
            x: g.coords[n.code].x * COL_W, y: g.coords[n.code].y * ROW_H,
            symbol: 'roundRect', symbolSize: [COL_W - 22, 36],
            itemStyle: { color: LAYERS[n.layer].color, borderColor: n.code === selected.value ? c.text : 'transparent', borderWidth: 2 },
            label: { show: true, formatter: n.name, color: '#fff', fontSize: 11, lineHeight: 13, width: COL_W - 32, height: 26, overflow: 'break', lineOverflow: 'truncate' },
          })),
          links: view.value.edges.map(e => ({
            source: e.from_code, target: e.to_code, transformation: e.transformation,
            lineStyle: { color: chosen ? c.text : c.muted, opacity: chosen ? 0.6 : 0.45, width: chosen ? 1.4 : 1, curveness: 0.12 } })),
          emphasis: { disabled: true },
        }],
      }, { click: (p) => { if (p.dataType === 'node') selected.value = p.data.id === selected.value ? '' : p.data.id; } });
    }

    async function load() {
      try {
        data.value = await api('GET', '/api/dashboards/lineage');
        await show();
      } catch (e) { error.value = e.message; }
    }
    async function show() {
      await nextTick();
      render();
      // Источники стоят посередине первого столбца, общая схема открывается на них, а не на пустом углу
      const box = scrollEl.value;
      if (box) { box.scrollTop = (box.scrollHeight - box.clientHeight) / 2; box.scrollLeft = 0; }
    }
    watch(selected, () => { writeRoute('lineage', { node: selected.value }); show(); });
    onMounted(load);
    onThemeChange(render);
    return { data, error, selected, chartEl, scrollEl, size, targets, byCode, chain, incoming, outgoing, LAYERS, STATUS, num, formatDateTime };
  },
  template: `
    <section>
      <h2>Происхождение показателей</h2>
      <p v-if="error" class="error">{{ error }}</p>
      <template v-if="data">
        <div class="filters">
          <label>Показатель или дашборд<select v-model="selected">
            <option value="">– вся схема –</option>
            <option v-for="t in targets" :key="t.code" :value="t.code">{{ t.layer === 'dashboard' ? '▣ ' : '' }}{{ t.name }}</option>
          </select></label>
          <div class="legend"><span v-for="(l, k) in LAYERS" :key="k"><i :style="{ background: l.color }"></i>{{ l.title }}</span></div>
        </div>
        <div class="card lineage-card">
          <div class="lineage-scroll" ref="scrollEl"><div ref="chartEl" :style="{ width: size.width + 'px', height: size.height + 'px' }"></div></div>
          <p class="hint">Щелчок по узлу оставляет на схеме его цепочку от источников.<template v-if="selected"> <a href="#" @click.prevent="selected = ''">Показать всю схему</a></template></p>
        </div>
        <div v-if="selected && byCode[selected]" class="dash-grid">
          <div class="card">
            <h3>{{ byCode[selected].name }}</h3>
            <dl class="props">
              <dt>Слой</dt><dd>{{ LAYERS[byCode[selected].layer].title }}</dd>
              <dt v-if="byCode[selected].description">Описание</dt><dd v-if="byCode[selected].description">{{ byCode[selected].description }}</dd>
              <dt v-if="byCode[selected].object_ref">Объект</dt><dd v-if="byCode[selected].object_ref"><code>{{ byCode[selected].object_ref }}</code></dd>
              <dt v-if="byCode[selected].rows !== null && byCode[selected].rows !== undefined">Строк (оценка)</dt><dd v-if="byCode[selected].rows !== null && byCode[selected].rows !== undefined">{{ num(byCode[selected].rows) }}</dd>
              <dt v-if="byCode[selected].updated_at">Обновлено</dt><dd v-if="byCode[selected].updated_at">{{ formatDateTime(byCode[selected].updated_at) }}<template v-if="byCode[selected].last_status">, последний запуск – {{ STATUS[byCode[selected].last_status] || byCode[selected].last_status }}</template></dd>
            </dl>
            <h4 v-if="incoming.length">Получает данные из</h4>
            <ul class="links"><li v-for="e in incoming" :key="e.from_code"><a href="#" @click.prevent="selected = e.from_code">{{ byCode[e.from_code].name }}</a> – {{ e.transformation }}</li></ul>
            <h4 v-if="outgoing.length">Передаёт в</h4>
            <ul class="links"><li v-for="e in outgoing" :key="e.to_code"><a href="#" @click.prevent="selected = e.to_code">{{ byCode[e.to_code].name }}</a> – {{ e.transformation }}</li></ul>
          </div>
          <div class="card">
            <h3>Цепочка преобразований ({{ chain.length }})</h3>
            <div class="table-scroll">
              <table class="compact">
                <thead><tr><th>Откуда</th><th>Куда</th><th>Преобразование</th></tr></thead>
                <tbody><tr v-for="e in chain" :key="e.from_code + e.to_code">
                  <td><i class="layer-dot" :style="{ background: LAYERS[byCode[e.from_code].layer].color }"></i>{{ byCode[e.from_code].name }}</td>
                  <td><i class="layer-dot" :style="{ background: LAYERS[byCode[e.to_code].layer].color }"></i>{{ byCode[e.to_code].name }}</td>
                  <td>{{ e.transformation }}</td>
                </tr></tbody>
              </table>
            </div>
          </div>
        </div>
      </template>
    </section>`,
};
