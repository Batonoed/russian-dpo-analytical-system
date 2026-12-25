// Общие элементы интерфейса.
import { ref, nextTick, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';

// Подсказка «?» убирает пояснения с экрана: текст виден при наведении и фокусе.
// Перевод строки в тексте сохраняется. Подсказка стоит в координатах окна: блоки с прокруткой её не обрезают,
// у правого края она сдвигается влево, у нижнего открывается вверх
function placeTip(mark) {
  const at = mark.getBoundingClientRect();
  const tip = mark.querySelector('.help-tip');
  const { width, height } = tip.getBoundingClientRect();
  const { clientWidth, clientHeight } = document.documentElement;
  const below = at.bottom + 6;
  tip.style.left = `${Math.max(8, Math.min(at.left - 8, clientWidth - width - 8))}px`;
  tip.style.top = `${below + height <= clientHeight - 8 ? below : Math.max(8, at.top - height - 6)}px`;
}
window.addEventListener('scroll', () => document.querySelectorAll('.help:hover, .help:focus').forEach(placeTip), { capture: true, passive: true });

export const Help = {
  props: { text: { type: String, required: true } },
  methods: { place(event) { placeTip(event.currentTarget); } },
  template: `<span class="help" tabindex="0" role="note" :aria-label="text" @mouseenter="place" @focus="place">?<span class="help-tip">{{ text }}</span></span>`,
};

// Боковая панель с подробностями. Список остаётся на экране, щелчок по другой строке меняет содержимое панели.
// Закрывается крестиком и клавишей Esc, фокус возвращается туда, где был
export const Drawer = {
  props: { title: { type: String, required: true } },
  emits: ['close'],
  setup(props, { emit }) {
    const box = ref(null);
    let before = null;
    const onKey = (e) => { if (e.key === 'Escape' && !document.querySelector('.modal-backdrop')) emit('close'); };
    onMounted(() => { before = document.activeElement; window.addEventListener('keydown', onKey); box.value.focus({ preventScroll: true }); });
    onUnmounted(() => { window.removeEventListener('keydown', onKey); before?.focus?.({ preventScroll: true }); });
    return { box };
  },
  template: `
    <Teleport to="body">
      <aside class="drawer" role="dialog" :aria-label="title" tabindex="-1" ref="box">
        <header class="drawer-head"><h3>{{ title }}</h3><button type="button" class="close" aria-label="Закрыть" title="Закрыть, Esc" @click="$emit('close')">×</button></header>
        <div class="drawer-body"><slot></slot></div>
      </aside>
    </Teleport>`,
};

// Вопрос перед действием: if (!(await ask({ title, text, action, danger }))) return;
// На кнопке написано само действие, а не «ОК»
const question = ref(null);
export function ask(options) {
  return new Promise((resolve) => { question.value = { text: '', action: 'Продолжить', danger: false, ...options, resolve }; });
}
export const ConfirmHost = {
  setup() {
    const box = ref(null);
    function answer(yes) { const { resolve } = question.value; question.value = null; resolve(yes); }
    const onKey = (e) => { if (question.value && e.key === 'Escape') { e.stopPropagation(); answer(false); } };
    onMounted(() => window.addEventListener('keydown', onKey, true));
    onUnmounted(() => window.removeEventListener('keydown', onKey, true));
    // Опасное действие не должно срабатывать от случайного Enter, поэтому фокус на «Отмене»
    const focus = (el) => { if (el) nextTick(() => el.querySelector(question.value?.danger ? '.cancel' : '.confirm-yes')?.focus()); };
    return { question, answer, box, focus };
  },
  template: `
    <div v-if="question" class="modal-backdrop" @click.self="answer(false)">
      <div class="modal card confirm" role="alertdialog" aria-modal="true" :aria-label="question.title" :ref="focus">
        <h3>{{ question.title }}</h3>
        <p v-if="question.text">{{ question.text }}</p>
        <div class="buttons"><button type="button" class="confirm-yes" :class="question.danger ? 'danger-fill' : 'primary'" @click="answer(true)">{{ question.action }}</button>
          <button type="button" class="cancel" @click="answer(false)">Отмена</button></div>
      </div>
    </div>`,
};

// Разделы длинной страницы: какой сейчас на экране и переход к нему
// Закреплённая шапка. Её видимая высота записана в --pinned, под неё встают закреплённые строки страницы.
// На телефоне остаются только вкладки, верхняя строка уезжает
const pinned = () => parseFloat(document.documentElement.style.getPropertyValue('--pinned')) || 0;
export function usePinnedHead(head) {
  const style = document.documentElement.style;
  const phone = matchMedia('(max-width: 760px)');
  let observer = null;
  function measure() {
    const box = head.value?.getBoundingClientRect();
    if (!box) return;
    const nav = phone.matches && head.value.querySelector('nav');
    style.setProperty('--head', `${box.height}px`);
    style.setProperty('--pinned', `${nav ? box.bottom - nav.getBoundingClientRect().top : box.height}px`);
  }
  // При смене ширины окна строки шапки меняются местами, высота при этом может остаться прежней
  const later = () => requestAnimationFrame(measure);
  onMounted(() => { observer = new ResizeObserver(measure); observer.observe(head.value); window.addEventListener('resize', later); measure(); });
  onUnmounted(() => {
    observer?.disconnect();
    window.removeEventListener('resize', later);
    style.removeProperty('--head');
    style.removeProperty('--pinned');
  });
}

export function usePageParts(ids) {
  const part = ref(ids[0]);
  let waiting = false;
  function update() {
    waiting = false;
    const seen = ids.filter((id) => { const el = document.getElementById(id); return el && el.getBoundingClientRect().top < pinned() + 140; });
    part.value = seen.at(-1) || ids[0];
  }
  const onScroll = () => { if (!waiting) { waiting = true; requestAnimationFrame(update); } };
  onMounted(() => window.addEventListener('scroll', onScroll, { passive: true }));
  onUnmounted(() => window.removeEventListener('scroll', onScroll));
  const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
  function goTo(id) { document.getElementById(id)?.scrollIntoView({ behavior: calm() ? 'auto' : 'smooth', block: 'start' }); }
  return { part, goTo };
}

// Поле пароля с показом введённого
export const PasswordInput = {
  inheritAttrs: false,
  props: { modelValue: { type: String, default: '' } },
  emits: ['update:modelValue'],
  setup() { return { shown: ref(false) }; },
  template: `
    <span class="password"><input v-bind="$attrs" :type="shown ? 'text' : 'password'" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)">
      <button type="button" :aria-pressed="shown" :aria-label="shown ? 'Скрыть пароль' : 'Показать пароль'" :title="shown ? 'Скрыть пароль' : 'Показать пароль'" @click.prevent="shown = !shown">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12z"/><circle cx="12" cy="12" r="2.8"/><path v-if="shown" d="M4 20 20 4"/></svg></button></span>`,
};

// Второстепенные действия строки за кнопкой «⋯»: items – [{ title, run, danger }]
export const MoreMenu = {
  props: { items: { type: Array, required: true }, label: { type: String, default: 'Ещё действия' } },
  setup() {
    const open = ref(false);
    const root = ref(null);
    const outside = (e) => { if (!root.value?.contains(e.target)) open.value = false; };
    const onKey = (e) => { if (e.key === 'Escape') open.value = false; };
    onMounted(() => { document.addEventListener('click', outside); document.addEventListener('keydown', onKey); });
    onUnmounted(() => { document.removeEventListener('click', outside); document.removeEventListener('keydown', onKey); });
    return { open, root };
  },
  template: `
    <span class="more-menu" ref="root"><button type="button" aria-haspopup="menu" :aria-expanded="open" :aria-label="label" :title="label" @click="open = !open">⋯</button>
      <span v-if="open" class="menu" role="menu"><button v-for="i in items" :key="i.title" type="button" role="menuitem" :class="{ danger: i.danger }" @click="open = false; i.run()">{{ i.title }}</button></span></span>`,
};
