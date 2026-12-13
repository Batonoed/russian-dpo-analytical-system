// Общие элементы интерфейса. Подсказка «?» убирает пояснения с экрана: текст виден при наведении и фокусе.
export const Help = {
  props: { text: { type: String, required: true } },
  template: `<span class="help" tabindex="0" role="note" :aria-label="text">?<span class="help-tip">{{ text }}</span></span>`,
};
