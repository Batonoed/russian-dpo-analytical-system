// Тема одна для рабочих экранов и просмотра без входа. По умолчанию тёмная, выбор хранится в браузере.
import { ref, watch, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';

export const theme = ref(document.documentElement.dataset.theme === 'light' ? 'light' : 'dark');

function apply(value) {
  document.documentElement.dataset.theme = value;  // раньше значения: графики читают цвета из стилей
  theme.value = value;
}

export function toggleTheme() {
  apply(theme.value === 'dark' ? 'light' : 'dark');
  try { localStorage.setItem('dpo.theme', theme.value); } catch { /* выбор действует до закрытия страницы */ }
}

// Графики нарисованы на холсте и сами цвет не меняют, поэтому перерисовываются сразу при смене темы
export function onThemeChange(draw) { watch(theme, () => draw(), { flush: 'sync' }); }

// На бумаге светлая тема независимо от выбранной
let chosen = null;
window.addEventListener('beforeprint', () => { chosen = theme.value; if (chosen === 'dark') apply('light'); });
window.addEventListener('afterprint', () => { if (chosen) apply(chosen); chosen = null; });

// Выбор, сделанный в соседней вкладке браузера, действует и здесь
const follow = (e) => { if (e.key === 'dpo.theme' && !chosen) apply(e.newValue === 'light' ? 'light' : 'dark'); };

export const ThemeToggle = {
  setup() {
    onMounted(() => window.addEventListener('storage', follow));
    onUnmounted(() => window.removeEventListener('storage', follow));
    return { theme, toggleTheme };
  },
  template: `
    <button type="button" class="theme-toggle" role="switch" :aria-checked="theme === 'dark'" aria-label="Тёмная тема"
            :title="theme === 'dark' ? 'Включить светлую тему' : 'Включить тёмную тему'" @click="toggleTheme">
      <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M18.7 5.3l-2.1 2.1M7.4 16.6l-2.1 2.1"/></svg>
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/></svg><i></i></button>`,
};
