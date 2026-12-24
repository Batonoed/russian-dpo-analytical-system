// Выбор периода по календарю. Даты – строки ГГГГ-ММ-ДД, пустые значения означают весь период данных.
import { ref, computed, watch, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { formatDate } from '/static/charts.js';

const DAY = 86400000;
const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
const ms = (day) => Date.parse(`${day}T00:00:00Z`);
export const addDays = (day, n) => iso(ms(day) + n * DAY);
export const daysBetween = (from, to) => Math.round((ms(to) - ms(from)) / DAY) + 1;
const MONTHS = ['Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь', 'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь'];
const PRESETS = [7, 30, 60];

// Недели месяца с понедельника, чужие дни – null
export function monthDays(month) {
  const first = ms(`${month}-01`);
  const [y, m] = month.split('-').map(Number);
  const count = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const lead = (new Date(first).getUTCDay() + 6) % 7;
  return [...Array(lead).fill(null), ...Array.from({ length: count }, (_, i) => iso(first + i * DAY))];
}
export function shiftMonth(month, n) {
  const [y, m] = month.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1 + n, 1)).toISOString().slice(0, 7);
}

export const PeriodPicker = {
  props: { from: { type: String, default: '' }, to: { type: String, default: '' }, min: { type: String, required: true }, max: { type: String, required: true } },
  emits: ['change'],
  setup(props, { emit }) {
    const root = ref(null);
    const open = ref(false);
    const start = ref('');           // первый щелчок, пока не выбран конец
    const over = ref('');
    const month = ref('');           // правый из двух месяцев
    const begin = computed(() => props.from || props.min);
    const end = computed(() => props.to || props.max);
    const whole = computed(() => begin.value === props.min && end.value === props.max);
    const months = computed(() => [shiftMonth(month.value, -1), month.value].map((m) => {
      const [y, n] = m.split('-').map(Number);
      return { key: m, title: `${MONTHS[n - 1]} ${y}`, days: monthDays(m) };
    }));
    const shown = computed(() => {
      if (!start.value) return [begin.value, end.value];
      const other = over.value || start.value;
      return start.value <= other ? [start.value, other] : [other, start.value];
    });
    const presets = computed(() => PRESETS.filter((n) => n < daysBetween(props.min, props.max)));
    function toggle() {
      open.value = !open.value;
      start.value = ''; over.value = '';
      if (open.value) month.value = end.value.slice(0, 7);
    }
    function close() { open.value = false; start.value = ''; }
    // Весь период хранится пустым, чтобы он расширялся вместе с данными
    function apply(from, to) { emit('change', from === props.min && to === props.max ? { from: '', to: '' } : { from, to }); close(); }
    function click(day) {
      if (!start.value) { start.value = day; over.value = day; return; }
      const [a, b] = start.value <= day ? [start.value, day] : [day, start.value];
      apply(a, b);
    }
    const dayClass = (day) => ({ picked: day === shown.value[0] || day === shown.value[1], inside: day > shown.value[0] && day < shown.value[1] });
    const outside = (event) => { if (open.value && root.value && !root.value.contains(event.target)) close(); };
    onMounted(() => document.addEventListener('mousedown', outside));
    onUnmounted(() => document.removeEventListener('mousedown', outside));
    return { root, open, start, over, month, begin, end, whole, months, presets, toggle, close, apply, click, dayClass, shiftMonth, addDays, formatDate };
  },
  template: `
    <div class="period" ref="root" @keydown.esc="close">
      <span class="period-label">Период</span>
      <button type="button" class="period-button" :aria-expanded="open" @click="toggle">
        <span>{{ whole ? 'Весь период' : formatDate(begin) + ' – ' + formatDate(end) }}</span><span class="muted" aria-hidden="true">▾</span></button>
      <div v-if="open" class="period-panel" role="dialog" aria-label="Выбор периода">
        <div class="period-presets">
          <button type="button" :class="{ active: whole }" @click="apply(min, max)">Весь период</button>
          <button v-for="n in presets" :key="n" type="button" :class="{ active: end === max && begin === addDays(max, 1 - n) }" @click="apply(addDays(max, 1 - n), max)">{{ n }} дней</button>
        </div>
        <p class="hint">{{ start ? 'Теперь выберите последний день' : 'Выберите первый день. Данные с ' + formatDate(min) + ' по ' + formatDate(max) }}</p>
        <div class="period-months">
          <div v-for="(m, i) in months" :key="m.key" class="period-month">
            <div class="period-head">
              <button v-if="i === 0" type="button" aria-label="Предыдущий месяц" :disabled="m.key <= min.slice(0, 7)" @click="month = shiftMonth(month, -1)">‹</button><span v-else></span>
              <b>{{ m.title }}</b>
              <button v-if="i === 1" type="button" aria-label="Следующий месяц" :disabled="m.key >= max.slice(0, 7)" @click="month = shiftMonth(month, 1)">›</button><span v-else></span>
            </div>
            <div class="period-days">
              <span v-for="d in ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']" :key="d" class="muted">{{ d }}</span>
              <template v-for="(day, k) in m.days" :key="k">
                <span v-if="!day"></span>
                <button v-else type="button" :class="dayClass(day)" :disabled="day < min || day > max" :aria-label="formatDate(day)"
                        @click="click(day)" @mouseenter="over = day" @focus="over = day">{{ Number(day.slice(8)) }}</button>
              </template>
            </div>
          </div>
        </div>
      </div>
    </div>`,
};
