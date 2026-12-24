// Просмотр без входа для рядового пользователя, оформление «Ночной атлас»: карта профессии, требования, где учиться, обучение в регионе.
// Профессия, регион и период хранятся только в памяти страницы. В браузере запоминается лишь выбор светлой или тёмной темы.
import { ref, reactive, computed, watch, onMounted, nextTick } from '/static/vendor/vue.esm-browser.prod.js';
import { api, ApiError } from '/static/api.js';
import { themeColors, axisStyle, useChart, num, percent, formatDate, shortDate } from '/static/charts.js';
import { Help } from '/static/ui.js';
import { PeriodPicker } from '/static/period.js';

const rub = (v) => v === null || v === undefined ? '–' : `${num(Math.round(v / 100) * 100)} ₽`;
const params = (o) => new URLSearchParams(o).toString();
// Параметры запроса с выбранным периодом. Без дат сервер берёт весь период
const withPeriod = (choice, o) => params(choice.from ? { ...o, from: choice.from, to: choice.to } : o);
const bigAxis = (c) => { const a = axisStyle(c); return { ...a, axisLabel: { ...a.axisLabel, fontSize: 14 } }; };
const known = (v) => v !== null && v !== undefined;
// Профессия, с которой открывается страница. Если её нет среди частых, берётся первая из списка
const FIRST_PROFESSION = 'Медицинская сестра';

// Простыми словами о видах требований
const REQUIREMENT_TEXT = {
  'повышение_квалификации': 'Короткая программа от 16 часов по уже имеющейся профессии',
  'переподготовка': 'Программа от 250 часов, даёт право на новый вид работы',
  'сертификат_специалиста': 'Допуск к медицинской или фармацевтической работе',
  'дпо': 'Работодатель просит дополнительное обучение, вид не уточнён',
  'медицинская_должность': 'По закону нужна аккредитация, в тексте вакансии она не названа',
  'удостоверение': 'Документ о рабочей профессии или разряде',
  'группа_допуска': 'Проверка знаний и допуск к определённым работам',
  'аттестация': 'Проверка для сварочных работ и опасных производств',
  'профобучение': 'Обучение рабочей профессии',
};

const REQUIREMENT_NAME = { 'медицинская_должность': 'Аккредитация по закону', 'дпо': 'Дополнительное образование' };

const METRICS = {
  salary: { name: 'Зарплата', value: (r) => r.salary_median, big: (s) => rub(s.salary_median), format: rub, text: 'типичная зарплата' },
  vacancies: { name: 'Вакансии', value: (r) => r.vacancies, big: (s) => num(s.vacancies), format: (v) => num(v), text: 'вакансий за период' },
  share: { name: 'Нужно обучение', value: (r) => r.required_share, big: (s) => percent(s.required_share, 0), format: (v) => percent(v, 0), text: 'вакансий требуют обучение или допуск' },
};

// Цвета карты от меньшего к большему, для каждой темы свои
const RAMPS = { dark: [[24, 84, 92], [92, 158, 150], [255, 176, 124]], light: [[250, 226, 203], [235, 155, 100], [160, 52, 10]] };
const mix = (ramp, t) => {
  const [a, b, k] = t < 0.5 ? [ramp[0], ramp[1], t * 2] : [ramp[1], ramp[2], t * 2 - 1];
  return `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * k)).join(' ')})`;
};

// Контуры субъектов в километрах, ось y направлена вверх. Мелкие рисуются поверх крупных, иначе Москву не нажать
let shapes = null;
function loadPaths() {
  shapes = shapes || api('GET', '/static/regions.geo.json').then((geo) => geo.features.map((f) => {
    const polygons = f.geometry.type === 'MultiPolygon' ? f.geometry.coordinates : [f.geometry.coordinates];
    let size = 0;
    const d = polygons.flat().map((ring) => {
      size += Math.abs(ring.reduce((s, [x, y], i) => { const [px, py] = ring.at(i - 1); return s + px * y - x * py; }, 0)) / 2;
      return `M${ring.map(([x, y]) => `${Math.round(x)} ${Math.round(-y)}`).join('L')}Z`;
    }).join('');
    return { code: f.properties.name, d, size };
  }).sort((a, b) => b.size - a.size)).catch((e) => { shapes = null; throw e; });
  return shapes;
}

const AtlasMap = {
  props: { regions: { type: Array, required: true }, metric: { type: String, required: true }, selected: { type: String, default: '' }, theme: { type: String, required: true } },
  emits: ['pick', 'error'],
  setup(props, { emit }) {
    const paths = ref([]);
    const west = ref(false);
    const tip = ref(null);
    const byCode = computed(() => Object.fromEntries(props.regions.map((r) => [r.code, r])));
    const scale = computed(() => {
      const values = props.regions.map(METRICS[props.metric].value).filter(known).sort((a, b) => a - b);
      if (!values.length) return null;
      // Крайние 5 % не растягивают шкалу
      const low = values[Math.floor(values.length * 0.05)];
      const high = values[Math.ceil(values.length * 0.95) - 1];
      return { low, high: high > low ? high : low + 1, flat: high <= low };
    });
    const fill = (code) => {
      const r = byCode.value[code];
      const v = r ? METRICS[props.metric].value(r) : null;
      if (!known(v) || !scale.value) return null;
      const { low, high } = scale.value;
      return mix(RAMPS[props.theme], Math.min(1, Math.max(0, (v - low) / (high - low))));
    };
    const drawn = computed(() => paths.value.map((p) => ({ ...p, fill: fill(p.code) })));
    const outline = computed(() => paths.value.find((p) => p.code === props.selected)?.d || '');
    const gradient = computed(() => `linear-gradient(90deg, ${RAMPS[props.theme].map((c) => `rgb(${c.join(' ')})`).join(', ')})`);
    function move(event) {
      const r = byCode.value[event.target.dataset?.code];
      if (!r) { tip.value = null; return; }
      const box = event.currentTarget.getBoundingClientRect();
      const x = event.clientX - box.left;
      tip.value = { r, x, y: event.clientY - box.top, left: x > box.width - 260 };
    }
    function click(event) { const r = byCode.value[event.target.dataset?.code]; if (r?.vacancies) emit('pick', r.code); }
    onMounted(async () => { try { paths.value = await loadPaths(); } catch { emit('error', 'Карта не загрузилась. Обновите страницу'); } });
    return { drawn, outline, west, tip, scale, gradient, move, click, METRICS, num, rub, percent };
  },
  template: `
    <div class="atlas-map" @pointermove="move" @pointerleave="tip = null" @click="click">
      <svg :class="{ west }" :viewBox="west ? '-4600 -2950 3500 2650' : '-4620 -3500 8380 4480'" role="img" aria-label="Карта субъектов Российской Федерации. Те же данные есть в списке регионов ниже">
        <path v-for="p in drawn" :key="p.code" :data-code="p.code" :d="p.d" :class="{ empty: !p.fill }" :style="{ fill: p.fill }" />
        <path v-if="outline" class="atlas-outline" :d="outline" />
      </svg>
      <div v-if="tip" class="atlas-tip" :class="{ left: tip.left }" :style="{ left: tip.x + 'px', top: tip.y + 'px' }">
        <b>{{ tip.r.name }}</b>
        <template v-if="tip.r.vacancies"><span>Зарплата {{ rub(tip.r.salary_median) }}</span><span>Вакансий {{ num(tip.r.vacancies) }}</span><span>Требуют обучение {{ percent(tip.r.required_share, 0) }}</span></template>
        <span v-else>Меньше 10 вакансий</span>
      </div>
      <div class="atlas-legend" @click.stop>
        <span v-if="regions.length && !scale">Ни в одном регионе нет 10 вакансий{{ metric === 'salary' ? ' с зарплатой' : '' }}</span>
        <template v-if="scale"><span>{{ METRICS[metric].format(scale.low) }}</span><template v-if="!scale.flat"><i :style="{ background: gradient }"></i><span>{{ METRICS[metric].format(scale.high) }}</span></template></template>
        <button type="button" :aria-pressed="west" @click="west = !west">{{ west ? 'Вся страна' : 'Приблизить запад' }}</button>
      </div>
    </div>`,
};

// Поиск профессии: список подсказок с числом вакансий
const ProfessionSearch = {
  props: { choice: { type: Object, required: true } },
  setup(props) {
    const text = ref('');
    const items = ref([]);
    const open = ref(false);
    const asked = ref('');
    let timer = null;
    let turn = 0;
    async function find() {
      const mine = ++turn;
      const query = text.value.trim();
      try {
        const answer = (await api('GET', '/api/guest/professions?' + withPeriod(props.choice, { q: query, territory: props.choice.territory }))).items;
        if (mine === turn) { items.value = answer; asked.value = query; }
      } catch { if (mine === turn) items.value = []; }
    }
    function typed() { open.value = true; clearTimeout(timer); timer = setTimeout(find, 200); }
    function focus() { open.value = true; if (!items.value.length) find(); }
    function pick(item) { turn += 1; text.value = ''; items.value = []; asked.value = ''; props.choice.profession = item.profession; open.value = false; }
    async function first() { clearTimeout(timer); if (!text.value.trim()) return; await find(); if (items.value.length) pick(items.value[0]); }
    function leave() { setTimeout(() => { open.value = false; }, 150); }
    // Числа вакансий в списке относятся к прежнему периоду
    watch(() => [props.choice.from, props.choice.to, props.choice.territory], () => { items.value = []; });
    return { text, items, open, asked, typed, focus, pick, first, leave, num };
  },
  template: `
    <form class="atlas-search" role="search" @submit.prevent="first">
      <input v-model="text" @input="typed" @focus="focus" @blur="leave" @keydown.esc="open = false" maxlength="100" autocomplete="off"
             aria-label="Найти профессию" placeholder="Найти свою профессию">
      <ul v-if="open && items.length">
        <li v-for="i in items" :key="i.profession"><button type="button" @mousedown.prevent="pick(i)"><span>{{ i.profession }}</span><span class="muted">{{ num(i.vacancies) }} вак.</span></button></li>
      </ul>
      <ul v-else-if="open && asked && asked === text.trim()"><li class="atlas-none">Ничего не найдено. Попробуйте другое название или одно слово из него</li></ul>
    </form>`,
};

const RegionSelect = {
  props: { choice: { type: Object, required: true }, territories: { type: Array, required: true } },
  setup(props) {
    const groups = computed(() => [
      ['', props.territories.filter((t) => t.kind === 'country')],
      ['Субъекты', props.territories.filter((t) => t.kind === 'region')],
      ['Федеральные округа', props.territories.filter((t) => t.kind === 'federal_district')]]);
    return { groups };
  },
  template: `
    <select v-model="choice.territory" aria-label="Регион">
      <template v-for="[title, list] in groups" :key="title">
        <optgroup v-if="title" :label="title"><option v-for="t in list" :key="t.code" :value="t.code">{{ t.name }}</option></optgroup>
        <option v-else v-for="t in list" :key="t.code" :value="t.code">{{ t.name }}</option>
      </template>
    </select>`,
};

// Что требуют в вакансиях выбранной профессии
const Demand = {
  components: { Help },
  props: ['data', 'theme'],
  setup(props) {
    const el = ref(null);
    const draw = useChart(el);
    function drawDynamics() {
      if (!el.value) return;
      const c = themeColors(el.value);
      const weeks = props.data.dynamics;
      const daily = props.data.step === 1;
      const bar = { type: 'bar', stack: 'v', barMaxWidth: 44 };
      draw({
        animation: false, grid: { left: 6, right: 8, top: 40, bottom: 4, containLabel: true },
        legend: { top: 0, left: 0, textStyle: { color: c.text, fontSize: 14 } },
        tooltip: { trigger: 'axis', confine: true, backgroundColor: c.surface, borderColor: c.border, textStyle: { color: c.text }, formatter: (p) => {
          const w = weeks[p[0].dataIndex];
          return `${daily ? formatDate(w.period_end) : `${formatDate(w.period_start)} – ${formatDate(w.period_end)}`}<br>Новых вакансий ${num(w.vacancies)}<br>С требованием обучения ${num(w.required)}`;
        } },
        xAxis: { type: 'category', data: weeks.map((w) => shortDate(w.period_start)), ...bigAxis(c), splitLine: { show: false } },
        yAxis: { type: 'value', minInterval: 1, ...bigAxis(c) },
        series: [
          { ...bar, name: 'С требованием обучения', data: weeks.map((w) => w.required), itemStyle: { color: c.accent } },
          { ...bar, name: 'Без требования', data: weeks.map((w) => w.vacancies - w.required), itemStyle: { color: c.second, borderRadius: [3, 3, 0, 0] } }],
      });
    }
    const difference = computed(() => props.data.comparable ? props.data.stats.required_salary_median / props.data.stats.base_salary_median - 1 : null);
    // Единичные упоминания не показываются
    const requirements = computed(() => props.data.requirements.filter((r) => r.vacancies / props.data.stats.vacancies >= 0.01));
    onMounted(drawDynamics);
    watch(() => [props.data, props.theme], () => nextTick(drawDynamics));
    return { el, difference, requirements, REQUIREMENT_TEXT, REQUIREMENT_NAME, num, percent, rub, formatDate };
  },
  template: `
    <div class="atlas-facts">
      <div><big>{{ percent(data.stats.required_share, 0) }}</big><p>вакансий требуют обучение или допуск, {{ num(data.stats.required) }} из {{ num(data.stats.vacancies) }}</p></div>
      <div><big>{{ num(data.stats.vacancies) }}</big><p>вакансий с {{ formatDate(data.period.from) }} по {{ formatDate(data.period.to) }}</p></div>
      <div><big>{{ rub(data.stats.salary_median) }}</big>
        <p v-if="data.stats.salary_median !== null">типичная зарплата<Help text="Половина вакансий предлагает больше, половина меньше. Рядом наименьшая и наибольшая зарплата в вакансиях. Если указана вилка, берётся её середина." />, во всех вакансиях от {{ rub(data.stats.salary_min) }} до {{ rub(data.stats.salary_max) }}</p>
        <p v-else>мало вакансий с зарплатой</p></div>
    </div>
    <div class="atlas-band atlas-two">
      <div><h2>Какое обучение просят</h2>
        <ul v-if="requirements.length" class="atlas-bars">
          <li v-for="r in requirements" :key="r.code">
            <div><b>{{ REQUIREMENT_NAME[r.code] || r.name }}</b><span>{{ percent(r.vacancies / data.stats.vacancies, 0) }}</span></div>
            <i><u :style="{ width: 100 * r.vacancies / data.stats.vacancies + '%' }"></u></i>
            <p>{{ REQUIREMENT_TEXT[r.code] }}</p></li>
        </ul>
        <p v-else class="atlas-lead">В вакансиях по этой профессии требований к обучению почти нет.</p>
        <p v-if="requirements.length" class="hint">Доля от всех вакансий профессии. В одной вакансии может быть несколько требований.</p>
      </div>
      <div><h2>Платят ли больше</h2>
        <template v-if="data.comparable">
          <dl class="atlas-compare"><dt>С требованием обучения</dt><dd>{{ rub(data.stats.required_salary_median) }}</dd><dt>Без требования</dt><dd>{{ rub(data.stats.base_salary_median) }}</dd></dl>
          <p class="atlas-lead">{{ Math.abs(difference) < 0.03 ? 'Зарплаты почти одинаковы.' : 'С требованием обучения зарплата ' + (difference > 0 ? 'выше' : 'ниже') + ' на ' + percent(Math.abs(difference), 0) + '.' }}</p>
          <p class="hint">Это сравнение вакансий. Оно не означает, что после обучения зарплата изменится на столько же.</p>
        </template>
        <p v-else class="atlas-lead">Для сравнения нужно не меньше 10 вакансий с зарплатой в каждой группе.</p>
      </div>
      <div class="atlas-wide"><h2>Новые вакансии по {{ data.step === 1 ? 'дням' : 'неделям' }}</h2><div ref="el" class="atlas-chart"></div></div>
    </div>`,
};

// Организации не оцениваются, даются только государственные ресурсы
const DOCUMENTS = [
  { title: 'Удостоверение', hours: '16', name: 'Повышение квалификации', goal: 'Обновить знания по своей профессии', who: 'Нужно среднее профессиональное или высшее образование, законченное или получаемое сейчас' },
  { title: 'Диплом о переподготовке', hours: '250', name: 'Переподготовка', goal: 'Начать новый вид работы', who: 'Нужно среднее профессиональное или высшее образование, законченное или получаемое сейчас' },
  { title: 'Свидетельство', hours: '', name: 'Профессиональное обучение', goal: 'Получить рабочую профессию или разряд', who: 'Диплом не нужен, срок зависит от профессии' },
];
const Where = {
  setup: () => ({ DOCUMENTS }),
  template: `
    <h2>Где учиться</h2>
    <p class="atlas-lead">Начните с документа, который нужен. Он определяет вид обучения, срок и требования к вам.</p>
    <div class="atlas-docs">
      <article v-for="d in DOCUMENTS" :key="d.title"><em v-if="d.hours">{{ d.hours }}<small>часов и больше</small></em><em v-else class="word">Разряд</em>
        <h3>{{ d.title }}</h3><p><b>{{ d.name }}.</b> {{ d.goal }}.</p><p>{{ d.who }}.</p></article>
    </div>
    <div class="atlas-links">
      <a href="https://trudvsem.ru" target="_blank" rel="noopener noreferrer"><b>Бесплатно от государства</b><span>Обучение отдельных категорий граждан оплачивает национальный проект «Кадры». Заявка подаётся на портале «Работа России», там же указаны категории и профессии</span></a>
      <a href="https://национальныепроекты.рф/new-projects/kadry/" target="_blank" rel="noopener noreferrer"><b>О проекте «Кадры»</b><span>Официальная страница национального проекта</span></a>
      <a href="https://islod.obrnadzor.gov.ru/rlic/" target="_blank" rel="noopener noreferrer"><b>Проверить лицензию</b><span>У организации должна быть лицензия с нужным видом обучения. Реестр Рособрнадзора ищет по названию или ИНН</span></a>
    </div>`,
};

// Обученные по своду 1-ПК, данные годовые
const Training = {
  components: { RegionSelect },
  props: ['choice', 'territories', 'theme'],
  setup(props) {
    const data = ref(null);
    const error = ref('');
    const year = ref(null);
    const el = ref(null);
    const draw = useChart(el);
    let turn = 0;
    async function load() {
      const mine = ++turn;
      try {
        const answer = await api('GET', '/api/guest/training?' + params({ territory: props.choice.territory }));
        if (mine !== turn) return;
        data.value = answer; error.value = '';
        if (!answer.years.some((y) => y.year === year.value)) year.value = answer.last_year;
        await nextTick();
        render();
      } catch (e) { if (mine === turn) error.value = e.message; }
    }
    function render() {
      if (!el.value || !data.value?.years.length) return;
      const c = themeColors(el.value);
      const bar = { type: 'bar', stack: 'v', barMaxWidth: 46 };
      draw({
        animation: false, grid: { left: 6, right: 8, top: 40, bottom: 4, containLabel: true },
        legend: { top: 0, left: 0, textStyle: { color: c.text, fontSize: 14 } },
        tooltip: { trigger: 'axis', confine: true, backgroundColor: c.surface, borderColor: c.border, textStyle: { color: c.text }, valueFormatter: (v) => `${num(v)} чел.` },
        xAxis: { type: 'category', data: data.value.years.map((y) => String(y.year)), ...bigAxis(c), splitLine: { show: false } },
        yAxis: { type: 'value', ...bigAxis(c) },
        series: [{ ...bar, name: 'Повышение квалификации', data: data.value.years.map((y) => y.pk), itemStyle: { color: c.second } },
                 { ...bar, name: 'Переподготовка', data: data.value.years.map((y) => y.pp), itemStyle: { color: c.accent, borderRadius: [3, 3, 0, 0] } }],
      });
    }
    const last = computed(() => data.value?.years.find((y) => y.year === year.value) || null);
    const before = computed(() => data.value?.years.find((y) => y.year === last.value.year - 1) || null);
    const growth = computed(() => last.value && before.value ? (last.value.pk + last.value.pp) / (before.value.pk + before.value.pp) - 1 : null);
    const pick = (dimension) => (data.value?.details || []).filter((r) => r.dimension === dimension && r.year === year.value);
    const online = computed(() => pick('delivery').find((r) => r.category === 'elearning')?.share ?? null);
    const money = computed(() => pick('financing').filter((r) => r.share >= 0.005));
    onMounted(load);
    watch(() => props.choice.territory, load);
    watch(() => props.theme, () => nextTick(render));
    return { data, error, year, el, last, growth, online, money, num, percent };
  },
  template: `
    <div class="atlas-head"><h2>Сколько людей учится</h2>
      <div class="atlas-tools"><RegionSelect :choice="choice" :territories="territories" />
        <select v-if="data && data.years.length" v-model.number="year" aria-label="Год"><option v-for="y in [...data.years].reverse()" :key="y.year" :value="y.year">{{ y.year }} год</option></select></div></div>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="data && !last" class="atlas-lead">По этому региону данных об обучении нет.</p>
    <template v-if="last">
      <div class="atlas-facts four">
        <div><big>{{ num(last.pk + last.pp) }}</big><p>человек прошли обучение<template v-if="growth !== null">, {{ growth < 0 ? 'меньше' : 'больше' }} на {{ percent(Math.abs(growth), 0) }}, чем годом раньше</template></p></div>
        <div><big>{{ num(last.pk) }}</big><p>повысили квалификацию, программы от 16 часов</p></div>
        <div><big>{{ num(last.pp) }}</big><p>прошли переподготовку, программы от 250 часов</p></div>
        <div><big>{{ percent(online, 0) }}</big><p>учились онлайн, полностью или частично</p></div>
      </div>
      <div class="atlas-two">
        <div><h3>По годам</h3><div ref="el" class="atlas-chart"></div></div>
        <div><h3>Кто платил за обучение</h3>
          <ul class="atlas-bars"><li v-for="r in money" :key="r.category"><div><span>{{ r.category_name }}</span><span>{{ percent(r.share, 0) }}</span></div><i><u :style="{ width: 100 * r.share + '%' }"></u></i></li></ul></div>
      </div>
      <p class="hint">Источник – федеральное статистическое наблюдение, форма № 1-ПК. Эти данные собираются раз в год, поэтому выбирается год, а не произвольный период. Один человек мог пройти несколько программ.</p>
    </template>`,
};

const SECTIONS = [['top', 'Профессия и карта'], ['demand', 'Требования'], ['where', 'Где учиться'], ['training', 'Обучение в регионе']];
const THEME_KEY = 'guest-theme';

function useTheme() {
  let saved = null;
  try { saved = localStorage.getItem(THEME_KEY); } catch { /* хранилище недоступно */ }
  const theme = ref(saved === 'light' || saved === 'dark' ? saved : matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
  function toggle() {
    theme.value = theme.value === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem(THEME_KEY, theme.value); } catch { /* выбор действует до закрытия страницы */ }
  }
  return { theme, toggle };
}

export const GuestView = {
  components: { AtlasMap, ProfessionSearch, RegionSelect, PeriodPicker, Demand, Where, Training },
  emits: ['login'],
  setup(_, { emit }) {
    const choice = reactive({ profession: '', territory: 'RU', from: '', to: '' });
    const { theme, toggle } = useTheme();
    const info = ref(null);
    const error = ref('');
    const mapError = ref('');
    const popular = ref([]);
    const data = ref(null);
    const regions = ref([]);
    const metric = ref('salary');
    let turn = 0;
    let mapTurn = 0;
    let popularTurn = 0;
    const get = (path, o) => api('GET', `/api/guest/${path}?` + withPeriod(choice, o));
    async function loadPopular() {
      const mine = ++popularTurn;
      let items = [];
      try {
        // В регионе за короткий период может не быть ни одной профессии с 10 вакансиями, тогда берётся вся страна
        for (const territory of new Set([choice.territory, 'RU'])) { if (!items.length) items = (await get('professions', { territory })).items; }
      } catch { items = []; }
      if (mine !== popularTurn) return;
      popular.value = items;
      if (!choice.profession && popular.value.length) choice.profession = (popular.value.find((p) => p.profession === FIRST_PROFESSION) || popular.value[0]).profession;
    }
    async function loadProfession() {
      if (!choice.profession) return;
      const mine = ++turn;
      try {
        const answer = await get('profession', { name: choice.profession, territory: choice.territory });
        if (mine === turn) { data.value = answer; error.value = ''; }
      } catch (e) { if (mine === turn) { data.value = null; error.value = e.message; } }
    }
    async function loadMap() {
      if (!choice.profession) return;
      const mine = ++mapTurn;
      try {
        const answer = await get('map', { name: choice.profession });
        if (mine === mapTurn) regions.value = answer.regions;
      } catch { if (mine === mapTurn) regions.value = []; }
    }
    const ranked = computed(() => {
      const value = METRICS[metric.value].value;
      return regions.value.filter((r) => r.vacancies && known(value(r))).sort((a, b) => value(b) - value(a));
    });
    // Длинное слово в названии профессии уменьшает заголовок, чтобы он не заходил на карту
    const longest = computed(() => Math.max(8, ...choice.profession.split(/[\s/-]+/).map((w) => w.length)));
    function setPeriod(range) { Object.assign(choice, range); }
    function go(id) { document.getElementById(`atlas-${id}`)?.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }); }
    function pick(code) { choice.territory = code; }
    onMounted(async () => {
      try { info.value = await api('GET', '/api/guest/start'); }
      catch (e) {
        // Администратор мог отключить просмотр, пока страница открыта
        if (e instanceof ApiError && e.status === 403) emit('login'); else error.value = e.message;
        return;
      }
      if (info.value.ready) loadPopular();
    });
    watch(() => [choice.profession, choice.territory, choice.from, choice.to], loadProfession);
    watch(() => [choice.profession, choice.from, choice.to], loadMap);
    watch(() => [choice.territory, choice.from, choice.to], loadPopular);
    return { SECTIONS, METRICS, choice, theme, toggle, info, error, mapError, popular, data, metric, regions, ranked, longest, setPeriod, go, pick, num, rub, percent };
  },
  template: `
    <div class="atlas" :data-theme="theme">
      <div class="atlas-first" id="atlas-top">
        <header class="atlas-bar"><b class="atlas-brand">ДПО Аналитика</b>
          <nav aria-label="Разделы"><button v-for="[id, title] in SECTIONS" :key="id" type="button" @click="go(id)">{{ title }}</button></nav>
          <PeriodPicker v-if="info && info.ready" :from="choice.from" :to="choice.to" :min="info.state.market_from" :max="info.state.market_to" @change="setPeriod" />
          <button type="button" class="atlas-theme" role="switch" :aria-checked="theme === 'dark'" aria-label="Тёмная тема" :title="theme === 'dark' ? 'Включить светлую тему' : 'Включить тёмную тему'" @click="toggle">
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M18.7 5.3l-2.1 2.1M7.4 16.6l-2.1 2.1"/></svg>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/></svg><i></i></button>
          <button type="button" class="atlas-login" @click="$emit('login')">Вход<span> для сотрудников</span></button></header>
        <AtlasMap v-if="info && info.ready" :regions="regions" :metric="metric" :selected="choice.territory" :theme="theme" @pick="pick" @error="mapError = $event" />
        <div class="atlas-say" aria-live="polite">
          <p v-if="info && !info.ready" class="atlas-lead">Данных о вакансиях пока нет. Зайдите позже.</p>
          <template v-if="choice.profession">
            <h1 :style="{ '--len': longest }">{{ choice.profession }}</h1>
            <template v-if="data"><strong>{{ METRICS[metric].big(data.stats) }}</strong>
              <p>{{ METRICS[metric].text }}, {{ data.territory.name }}</p>
              <p v-if="data.replaced" class="atlas-note">{{ data.asked.name }}: меньше 10 вакансий, поэтому показана {{ data.territory.kind === 'country' ? 'вся Россия' : 'статистика по округу' }}.</p></template>
          </template>
          <p v-if="error" class="error">{{ error }}{{ choice.from ? '. Попробуйте другой период или профессию' : '' }}</p>
          <p v-if="mapError" class="error">{{ mapError }}</p>
          <div v-if="info && info.ready" class="atlas-tools">
            <button v-for="(m, key) in METRICS" :key="key" type="button" :aria-pressed="metric === key" @click="metric = key">{{ m.name }}</button>
            <RegionSelect :choice="choice" :territories="info.territories" />
          </div>
        </div>
        <div v-if="info && info.ready" class="atlas-dock"><ProfessionSearch :choice="choice" />
          <div class="atlas-chips"><button v-for="p in popular" :key="p.profession" type="button" :aria-pressed="p.profession === choice.profession" @click="choice.profession = p.profession">{{ p.profession }}</button></div></div>
      </div>
      <section id="atlas-demand"><Demand v-if="data" :data="data" :theme="theme" />
        <details v-if="ranked.length" class="atlas-band atlas-regions"><summary>Все регионы по порядку</summary>
          <div class="atlas-scroll"><table><thead><tr><th>Регион</th><th>Зарплата</th><th>Вакансий</th><th>Нужно обучение</th></tr></thead>
            <tbody><tr v-for="r in ranked" :key="r.code" :class="{ on: r.code === choice.territory }"><td><button type="button" @click="pick(r.code)">{{ r.name }}</button></td><td>{{ rub(r.salary_median) }}</td><td>{{ num(r.vacancies) }}</td><td>{{ percent(r.required_share, 0) }}</td></tr></tbody></table></div></details></section>
      <section id="atlas-where" class="atlas-band atlas-deep"><Where /></section>
      <section id="atlas-training" class="atlas-band"><Training v-if="info" :choice="choice" :territories="info.territories" :theme="theme" /></section>
      <footer>Вакансии портала «Работа России». Требования к обучению определяются по тексту вакансии автоматически, возможны ошибки. На карте без заливки регионы, где меньше 10 вакансий.</footer>
    </div>`,
};
