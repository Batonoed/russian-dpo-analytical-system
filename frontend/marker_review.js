// Вкладка методиста «Проверка словаря», слепая разметка выборки вакансий.
import { ref, reactive, computed, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { decimal } from '/static/charts.js';
import { api, formatDateTime } from '/static/api.js';
import { Help, ask } from '/static/ui.js';

const LABELS = [
  { code: 'dpo', title: 'ДПО', key: '1' },
  { code: 'training', title: 'Профобучение или допуск', key: '2' },
  { code: 'none', title: 'Нет требования', key: '3' },
  { code: 'unclear', title: 'Неясно', key: '4' },
];
const GUIDE = [
  ['Порядок', 'Сначала должность. Медицинские и фармацевтические сразу получают «ДПО», аккредитация для них обязательна по закону, даже если в тексте её нет. Потом требования и квалификация. Если об обучении там ничего не сказано, метка «Нет требования».'],
  ['ДПО', 'Обучение специалиста или руководителя. Это повышение квалификации (в том числе периодическое), профессиональная переподготовка, дополнительное профессиональное образование, сертификат специалиста или аккредитация. Само слово «ДПО» встречается редко.'],
  ['Профобучение или допуск', 'Обучение профессии рабочего или разрешение на опасную работу. Это программы по профессиям рабочих, удостоверение или разряд (сварщик, машинист, тракторист), группа по электробезопасности, аттестация Ростехнадзора или НАКС, пожарно-технический минимум.'],
  ['Вид не назван', 'Решает должность. «Повышение квалификации» у рабочей профессии относится к профобучению, у специалиста к ДПО. Рабочую профессию выдаёт разряд.'],
  ['Нет требования', 'Назван только уровень образования, опыт или навыки. Обучение обещает работодатель («обучение за счёт компании») или оно входит в будущую работу («повышать свою квалификацию»). Водительские права, медицинская книжка и категория учителя обучением не считаются.'],
  ['Желательно', '«Приветствуется», «рекомендуется», «будет преимуществом», «или переподготовка» считается требованием, метка по виду обучения.'],
  ['Неясно', 'Текст не позволяет решить (обрезан, противоречив). Поясните в комментарии.'],
  ['Если подходят две метки', 'Выбирайте «ДПО», если среди требований есть хотя бы одно требование ДПО.'],
];
const METRICS = [
  ['dpo_precision', 'Точность признака «требуется ДПО»'],
  ['dpo_recall', 'Полнота признака «требуется ДПО»'],
  ['dpo_true_share', 'Доля вакансий с требованием ДПО в совокупности'],
  ['dpo_flagged_share', 'Доля вакансий с признаком по словарю'],
  ['training_precision', 'Точность признака «требуется профобучение или допуск»'],
  ['training_recall', 'Полнота признака «требуется профобучение или допуск»'],
  ['any_precision', 'Точность любого требования обучения'],
  ['any_recall', 'Полнота любого требования обучения'],
];

function pct(value) {
  return value === null || value === undefined || Number.isNaN(value) ? '–' : decimal((value * 100).toFixed(1)) + ' %';
}
function interval(pair) {
  return pair ? `${pct(pair[0])} … ${pct(pair[1])}` : '–';
}

export const MarkerReviewTab = {
  components: { Help },
  setup() {
    const rounds = ref([]);
    const opened = ref(null);
    const item = ref(null);
    const progress = ref({ total: 0, labelled: 0 });
    const feedback = ref(null);
    const form = reactive({ comment: '', size: 240, note: '' });
    const labeling = ref(false);
    const busy = ref(false);
    const guideOpen = ref(false);
    const error = ref('');
    const notice = ref('');

    async function load() {
      error.value = '';
      try { rounds.value = await api('GET', '/api/quality/marker-reviews'); } catch (e) { error.value = e.message; }
    }
    async function open(round) {
      error.value = ''; labeling.value = false; item.value = null; feedback.value = null;
      try {
        opened.value = await api('GET', `/api/quality/marker-reviews/${round.id}`);
        progress.value = { total: opened.value.summary.total, labelled: opened.value.summary.labelled };
      } catch (e) { error.value = e.message; }
    }
    async function create() {
      busy.value = true; error.value = ''; notice.value = '';
      try {
        const r = await api('POST', '/api/quality/marker-reviews', { size: form.size });
        notice.value = `Выборка построена. Строк ${r.total}, слоёв ${r.strata}, совокупность ${r.population.toLocaleString('ru-RU')} вакансий.`;
        await load();
        await open({ id: r.id });
        await startLabeling();
      } catch (e) { error.value = e.message; } finally { busy.value = false; }
    }
    async function startLabeling() {
      labeling.value = true; feedback.value = null; previous.value = null;
      await nextItem();
    }
    // Без номера – следующая неразмеченная вакансия, с номером – уже размеченная, чтобы исправить метку
    async function nextItem(id = null) {
      error.value = '';
      try {
        const r = await api('GET', `/api/quality/marker-reviews/${opened.value.id}/next` + (id ? `?item_id=${id}` : ''));
        item.value = r.item; progress.value = r.progress; form.comment = r.item?.comment || '';
      } catch (e) { error.value = e.message; }
    }
    const previous = ref(null);
    function fixPrevious() { const id = previous.value; previous.value = null; feedback.value = null; nextItem(id); }
    async function label(code) {
      if (!item.value || busy.value) return;
      busy.value = true; error.value = '';
      try {
        const r = await api('POST', `/api/quality/marker-reviews/${opened.value.id}/items/${item.value.id}`,
                            { label: code, comment: form.comment || null });
        progress.value = r.progress;
        feedback.value = { agreed: r.agreed, decision: r.decision, dpo: r.dpo_markers, training: r.training_markers,
                           mine: LABELS.find(l => l.code === code).title };
        previous.value = item.value.id;
        await nextItem();
      } catch (e) { error.value = e.message; } finally { busy.value = false; }
    }
    async function finish() {
      error.value = ''; notice.value = '';
      if (!(await ask({ title: 'Завершить раунд?', text: 'Итог будет заморожен, метки после этого не меняются.', action: 'Завершить' }))) return;
      try {
        await api('POST', `/api/quality/marker-reviews/${opened.value.id}/finish`, { note: form.note || null });
        notice.value = 'Раунд завершён, итог сохранён.';
        labeling.value = false;
        await load();
        await open(opened.value);
      } catch (e) { error.value = e.message; }
    }
    function onKey(event) {
      if (!labeling.value || !item.value || event.target.tagName === 'INPUT') return;
      const found = LABELS.find(l => l.key === event.key);
      if (found) { event.preventDefault(); label(found.code); }
    }
    onMounted(() => { load(); window.addEventListener('keydown', onKey); });
    onUnmounted(() => window.removeEventListener('keydown', onKey));

    const decisionText = computed(() => {
      const f = feedback.value;
      if (!f) return '';
      const names = { dpo: 'к требованию ДПО', training: 'к требованию профобучения или допуска', none: 'к вакансиям без требования' };
      const markers = [...(f.dpo || []), ...(f.training || [])].join(', ');
      return `Ваша метка «${f.mine}». Словарь отнёс вакансию ${names[f.decision]}` + (markers ? `, маркеры ${markers}` : '') + '.';
    });
    const share = computed(() => progress.value.total ? Math.round(progress.value.labelled / progress.value.total * 100) : 0);
    return { rounds, opened, item, progress, feedback, form, labeling, busy, guideOpen, error, notice,
             load, open, create, startLabeling, label, finish, previous, fixPrevious, decisionText, share,
             LABELS, GUIDE, METRICS, pct, interval, formatDateTime };
  },
  template: `
    <section>
      <div class="section-head"><h2>Проверка словаря признаков<Help text="Признаки «требуется ДПО» и «требуется профобучение или допуск» система находит по словарю. Насколько он прав, показывает ручная разметка случайной выборки вакансий. Выборка стратифицированная. В неё входят вакансии с каждым маркером, пограничные и случайные без признаков, поэтому оценка переносится на все вакансии с весами слоёв. Разметка слепая, решение словаря видно только после вашей метки." /></h2><button @click="load">Обновить</button></div>
      <p class="hint">Слепая проверка словаря на случайной выборке.</p>
      <p v-if="error" class="error">{{ error }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>

      <div class="filters">
        <label>Объём выборки<select v-model.number="form.size">
          <option :value="120">120 вакансий, быстрая проверка</option>
          <option :value="240">240 вакансий, обычный раунд</option>
          <option :value="400">400 вакансий, подробный раунд</option>
        </select></label>
        <button class="primary" :disabled="busy" @click="create">{{ busy ? 'Строится…' : 'Начать проверку' }}</button>
      </div>
      <p class="hint">Выборка строится до минуты.</p>

      <div class="table-wrap">
        <table>
          <thead><tr><th>Раунд</th><th>Версия словаря</th><th>Размечено</th><th>Точность ДПО</th><th>Полнота ДПО</th><th>Состояние</th><th>Начат</th></tr></thead>
          <tbody>
            <tr v-for="r in rounds" :key="r.id" class="clickable" :class="{ selected: opened && opened.id === r.id }" @click="open(r)">
              <td><div>{{ r.name }}</div><div class="hint">{{ r.created_login }}</div></td>
              <td class="nowrap">{{ r.rules_version }}</td>
              <td>{{ r.labelled }} из {{ r.total }}</td>
              <td>{{ r.metrics ? pct(r.metrics.estimate.dpo_precision) : '–' }}</td>
              <td>{{ r.metrics ? pct(r.metrics.estimate.dpo_recall) : '–' }}</td>
              <td><span class="status" :class="r.status === 'done' ? 'st-success' : 'st-running'">{{ r.status === 'done' ? 'Завершён' : 'Идёт разметка' }}</span></td>
              <td class="nowrap">{{ formatDateTime(r.created_at) }}</td>
            </tr>
            <tr v-if="!rounds.length"><td colspan="7" class="muted empty">Проверок ещё не было</td></tr>
          </tbody>
        </table>
      </div>

      <div v-if="opened" class="card">
        <div class="section-head"><h3>{{ opened.name }}</h3>
          <div class="buttons">
            <button v-if="opened.status !== 'done'" :class="{ primary: !labeling || progress.labelled === progress.total }" @click="labeling ? finish() : startLabeling()">{{ !labeling ? 'Размечать' : progress.labelled === progress.total ? 'Завершить раунд' : 'Завершить досрочно' }}</button>
            <button @click="opened = null; labeling = false">Закрыть</button>
          </div>
        </div>
        <p>Размечено {{ progress.labelled }} из {{ progress.total }} ({{ share }} %).<Help :text="'Словарь версии ' + opened.rules_version + ', размер совокупности ' + (opened.summary.population || 0).toLocaleString('ru-RU') + '.'" /></p>

        <div v-if="labeling && item" class="card">
          <progress class="review-progress" :value="progress.labelled" :max="progress.total" :aria-label="'Размечено ' + share + ' %'"></progress>
          <div class="section-head"><h3>Вакансия {{ item.position }} из {{ progress.total }}</h3>
            <div class="buttons"><button v-if="previous" @click="fixPrevious">← Исправить предыдущую</button>
              <button @click="guideOpen = !guideOpen">{{ guideOpen ? 'Скрыть правила' : 'Правила разметки' }}</button></div></div>
          <dl v-if="guideOpen" class="props">
            <template v-for="g in GUIDE" :key="g[0]"><dt>{{ g[0] }}</dt><dd>{{ g[1] }}</dd></template>
          </dl>
          <p v-if="feedback" :class="feedback.agreed ? 'notice' : 'error'">{{ decisionText }}</p>
          <dl class="props">
            <dt>Должность</dt><dd>{{ item.job_name }}</dd>
            <dt v-if="item.specialisation">Сфера деятельности</dt><dd v-if="item.specialisation">{{ item.specialisation }}</dd>
            <dt v-if="item.territory">Территория</dt><dd v-if="item.territory">{{ item.territory }}</dd>
            <dt v-if="item.requirements">Требования к кандидату</dt><dd v-if="item.requirements" class="review-text">{{ item.requirements }}</dd>
            <dt v-if="item.qualification">Квалификация</dt><dd v-if="item.qualification" class="review-text">{{ item.qualification }}</dd>
            <dt v-if="item.duty">Обязанности</dt><dd v-if="item.duty" class="review-text">{{ item.duty }}</dd>
          </dl>
          <form class="form-grid" @submit.prevent>
            <label style="grid-column: 1 / -1">Комментарий, если нужен<input v-model="form.comment" placeholder="например, почему неясно"></label>
            <div class="buttons">
              <button v-for="l in LABELS" :key="l.code" :class="{ primary: item.label === l.code }" :disabled="busy" @click="label(l.code)"><kbd>{{ l.key }}</kbd> {{ l.title }}</button>
            </div>
            <p class="hint">{{ item.label ? 'Выделена ваша прежняя метка. ' : '' }}Метку можно поставить клавишей с её цифрой.</p>
          </form>
        </div>
        <p v-else-if="labeling" class="notice">Все строки выборки размечены. Завершите раунд, чтобы заморозить итог.</p>

        <h3>Оценки</h3>
        <p v-if="!opened.summary.counted" class="muted">Нет ни одной метки, кроме «Неясно».</p>
        <div v-else class="table-wrap">
          <table>
            <thead><tr><th>Показатель</th><th>Оценка</th><th>95 % интервал</th></tr></thead>
            <tbody><tr v-for="m in METRICS" :key="m[0]">
              <td>{{ m[1] }}</td><td>{{ pct(opened.summary.estimate[m[0]]) }}</td>
              <td class="nowrap">{{ interval(opened.summary.intervals[m[0]]) }}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-if="opened.summary.counted" class="hint">Учтено меток {{ opened.summary.counted }}, «Неясно» {{ opened.summary.unclear }}.<Help text="Интервалы построены бутстрепом внутри слоёв. При малом числе меток они широкие." /></p>

        <h3 v-if="opened.summary.markers && opened.summary.markers.length">Точность маркеров</h3>
        <div v-if="opened.summary.markers && opened.summary.markers.length" class="table-wrap">
          <table>
            <thead><tr><th>Маркер</th><th>Признак</th><th>Точность</th><th>Размечено вакансий</th></tr></thead>
            <tbody><tr v-for="m in opened.summary.markers" :key="m.feature + m.marker">
              <td>{{ m.marker }}</td><td>{{ m.feature }}</td>
              <td :class="{ 'text-danger': m.precision < 0.7 }">{{ pct(m.precision) }}</td><td>{{ m.labelled }}</td>
            </tr></tbody>
          </table>
        </div>

        <h3 v-if="opened.summary.mistakes && opened.summary.mistakes.length">Расхождения словаря с разметкой</h3>
        <div v-if="opened.summary.mistakes && opened.summary.mistakes.length" class="table-wrap">
          <table>
            <thead><tr><th>Вакансия</th><th>Расхождение</th><th>Ваша метка</th><th>Маркеры словаря</th><th>Комментарий</th></tr></thead>
            <tbody><tr v-for="m in opened.summary.mistakes" :key="m.vacancy_id">
              <td class="nowrap">{{ m.vacancy_id }}</td><td>{{ m.kind }}</td><td>{{ m.label }}</td>
              <td class="details">{{ [...m.dpo_markers, ...m.training_markers].join(', ') || '–' }}</td>
              <td class="details">{{ m.comment }}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-if="opened.summary.mistakes && opened.summary.mistakes.length" class="hint">Ошибки словаря для доработки.</p>

        <h3>Слои выборки</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Слой</th><th>В совокупности</th><th>В выборке</th><th>Размечено</th><th>ДПО</th><th>Профобучение</th><th>Нет требования</th></tr></thead>
            <tbody><tr v-for="s in opened.summary.strata" :key="s.stratum">
              <td>{{ s.stratum }}</td><td>{{ s.population.toLocaleString('ru-RU') }}</td><td>{{ s.sampled }}</td>
              <td>{{ s.labelled }}</td><td>{{ s.dpo }}</td><td>{{ s.training }}</td><td>{{ s.none }}</td>
            </tr></tbody>
          </table>
        </div>
        <template v-if="opened.status !== 'done'">
          <label style="display: block; margin-top: 12px">Вывод раунда, он сохранится вместе с итогом<input v-model="form.note" placeholder="например, слабое место – маркер профобучение"></label>
        </template>
        <p v-else-if="opened.note" class="notice">{{ opened.note }}</p>
      </div>
    </section>`,
};
