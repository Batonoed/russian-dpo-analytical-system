// Меню настроек под шестернёй: язык у всех, время, пароль и выход у сотрудника, вход у рядового пользователя
import { ref, nextTick, onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { Icon } from '/static/icons.js';
import { LANGS, lang, setLang } from '/static/lang.js';
import { ZONES, zone, setZone } from '/static/time.js';

export const SettingsMenu = {
  components: { Icon },
  // staff – сотрудник, guest – просмотр без входа, login – страница входа
  props: { kind: { type: String, default: 'staff' } },
  emits: ['password', 'login', 'logout'],
  setup(props, { emit }) {
    const open = ref(false);
    const page = ref('main');
    const root = ref(null);
    const items = () => [...(root.value?.querySelectorAll('.settings-panel button') || [])];
    async function show(name) {
      page.value = name;
      open.value = true;
      await nextTick();
      (root.value?.querySelector('.settings-panel [aria-checked=true]') || items()[0])?.focus({ preventScroll: true });
    }
    function close() {
      open.value = false;
      root.value?.querySelector('.settings-button').focus({ preventScroll: true });
    }
    function choose(action) { open.value = false; emit(action); }
    function pick(value) { setZone(value); show('main'); }
    const language = LANGS.find(([code]) => code === lang)[1];
    function speak(code) { open.value = false; setLang(code); }
    // Пункт исчезает из меню раньше, чем щелчок дойдёт до документа, поэтому место щелчка берётся из его пути
    const outside = (e) => { if (open.value && !e.composedPath().includes(root.value)) open.value = false; };
    function onKey(e) {
      if (!open.value) return;
      if (e.key === 'Escape') { e.preventDefault(); if (page.value === 'main') close(); else show('main'); return; }
      const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const list = items();
      list[(list.indexOf(document.activeElement) + step + list.length) % list.length]?.focus();
    }
    onMounted(() => document.addEventListener('click', outside));
    onUnmounted(() => document.removeEventListener('click', outside));
    return { open, page, root, show, choose, pick, speak, language, onKey, LANGS, lang, ZONES, zone };
  },
  template: `
    <div class="settings-menu" ref="root" @keydown="onKey">
      <button type="button" class="settings-button" aria-haspopup="menu" :aria-expanded="open" aria-label="Мои настройки" title="Мои настройки"
              @click="open ? open = false : show('main')"><Icon name="settings" /></button>
      <div v-if="open" class="settings-panel" role="menu" aria-label="Мои настройки">
        <template v-if="page === 'main'">
          <button type="button" role="menuitem" @click="show('language')"><Icon name="language" />Язык<em>{{ language }}</em></button>
          <template v-if="kind === 'staff'">
            <button type="button" role="menuitem" @click="show('time')"><Icon name="time" />Время<em>UTC+{{ zone }}</em></button>
            <button type="button" role="menuitem" @click="choose('password')"><Icon name="password" />Сменить пароль</button>
            <button type="button" role="menuitem" @click="choose('logout')"><Icon name="logout" />Выйти</button>
          </template>
          <button v-if="kind === 'guest'" type="button" role="menuitem" @click="choose('login')"><Icon name="login" />Вход для сотрудника</button>
        </template>
        <template v-else-if="page === 'language'">
          <button type="button" role="menuitem" class="settings-back" @click="show('main')"><Icon name="back" />Язык</button>
          <button v-for="[code, title] in LANGS" :key="code" type="button" role="menuitemradio" :aria-checked="code === lang" @click="speak(code)"><Icon name="check" />{{ title }}</button>
        </template>
        <template v-else>
          <button type="button" role="menuitem" class="settings-back" @click="show('main')"><Icon name="back" />Время</button>
          <button v-for="[z, city] in ZONES" :key="z" type="button" role="menuitemradio" :aria-checked="z === zone" @click="pick(z)"><Icon name="check" />UTC+{{ z }}<em>{{ city }}</em></button>
        </template>
      </div>
    </div>`,
};
