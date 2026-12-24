// Общие элементы интерфейса. Подсказка «?» убирает пояснения с экрана: текст виден при наведении и фокусе.
// Перевод строки в тексте сохраняется. У правого края окна подсказка раскрывается влево.
export const Help = {
  props: { text: { type: String, required: true } },
  methods: {
    place(event) {
      const mark = event.currentTarget;
      mark.classList.remove('to-left');
      const tip = mark.querySelector('.help-tip').getBoundingClientRect();
      mark.classList.toggle('to-left', tip.right > document.documentElement.clientWidth - 8);
    },
  },
  template: `<span class="help" tabindex="0" role="note" :aria-label="text" @mouseenter="place" @focus="place">?<span class="help-tip">{{ text }}</span></span>`,
};
