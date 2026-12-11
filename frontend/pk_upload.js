// Окно «Скачать вручную». Свод 1-ПК из файла, когда сайт Минобрнауки не отдаёт данные.
// Принимается свод только того года, на котором остановилась загрузка или который выбран в блоке «Своды 1-ПК по годам».
import { ref, computed } from '/static/vendor/vue.esm-browser.prod.js';

const PAGE_URL = 'https://minobrnauki.gov.ru/action/stat/added/';

// В каком виде Минобрнауки публикует свод за год, как expected_types в загрузчике
export function expectedTypes(year) {
  if (year >= 2019) return { ext: ['.zip'], text: 'архив zip со 94 книгами (Россия, округа, субъекты)' };
  if (year === 2018) return { ext: ['.rar'], text: 'архив rar со 94 книгами (Россия, округа, субъекты)' };
  return { ext: ['.xlsx', '.xls'], text: 'одна книга Excel по Российской Федерации' };
}

export const PkUploadDialog = {
  props: { year: { type: Number, required: true }, runId: { type: Number, default: null } },
  emits: ['close', 'started'],
  setup(props, { emit }) {
    const file = ref(null);
    const over = ref(false);
    const busy = ref(false);
    const error = ref('');
    const expected = computed(() => expectedTypes(props.year));
    const accept = computed(() => expected.value.ext.join(','));

    function pick(f) {
      error.value = '';
      if (!f) return;
      const ext = f.name.slice(f.name.lastIndexOf('.')).toLowerCase();
      if (!expected.value.ext.includes(ext)) {
        error.value = `Свод за ${props.year} год – ${expected.value.text}, а выбран файл «${f.name}»`;
        file.value = null;
        return;
      }
      file.value = f;
    }
    function drop(e) { over.value = false; pick(e.dataTransfer.files[0]); }

    async function upload() {
      if (!file.value) return;
      busy.value = true; error.value = '';
      try {
        const url = `/api/etl/sources/minobr_1pk/upload?year=${props.year}&name=${encodeURIComponent(file.value.name)}`;
        const response = await fetch(url, { method: 'POST', credentials: 'same-origin', body: file.value,
          headers: { 'X-Requested-With': 'dpo-monitor', 'Content-Type': 'application/octet-stream' } });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || `Ошибка ${response.status}`);
        emit('started', data.run_id);
      } catch (e) {
        error.value = e.message;
      } finally {
        busy.value = false;
      }
    }
    const size = computed(() => file.value ? (file.value.size / 1048576).toFixed(1).replace('.', ',') + ' МБ' : '');
    return { file, over, busy, error, expected, accept, pick, drop, upload, size, PAGE_URL };
  },
  template: `
    <div class="modal-backdrop" @click.self="!busy && $emit('close')">
      <div class="modal card" role="dialog" aria-modal="true">
        <div class="section-head"><h3>Скачать вручную</h3><button :disabled="busy" @click="$emit('close')">Закрыть</button></div>
        <p class="modal-year">Свод 1-ПК за {{ year }} год</p>
        <p class="hint" v-if="runId">Год взят из загрузки №{{ runId }} (вкладка «ETL-конвейер»). Окно принимает свод только за {{ year }} год.</p>
        <p class="hint" v-else>Год выбран в блоке «Своды 1-ПК по годам» на вкладке «Источники». Окно принимает свод только за {{ year }} год.</p>
        <ol class="hint">
          <li>Откройте страницу <a :href="PAGE_URL" target="_blank" rel="noopener">сводов 1-ПК Минобрнауки</a> и скачайте свод за {{ year }} год.
            Если страница не открывает файл, скачайте его с компьютера в России.</li>
          <li>Перетащите файл в поле ниже. Ожидается {{ expected.text }}.</li>
        </ol>
        <label class="dropzone" :class="{ over, chosen: file }" @dragover.prevent="over = true" @dragleave="over = false" @drop.prevent="drop">
          <input type="file" :accept="accept" @change="pick($event.target.files[0])" :disabled="busy">
          <span v-if="file">{{ file.name }}, {{ size }}</span>
          <span v-else>Перетащите файл свода сюда или нажмите, чтобы выбрать</span>
        </label>
        <p class="hint">Система проверит формат и год в заголовке книги, затем разберёт свод так же, как скачанный с сайта:
          проверки качества, карантин, пересчёт витрин. Повторная загрузка того же файла дублей не создаёт.</p>
        <p v-if="error" class="error">{{ error }}</p>
        <div class="buttons"><button class="primary" :disabled="!file || busy" @click="upload">{{ busy ? 'Загрузка файла…' : 'Загрузить свод' }}</button></div>
      </div>
    </div>`,
};
