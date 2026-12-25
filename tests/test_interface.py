"""Интерфейс: английский словарь покрывает все тексты экранов, английские модули собираются, время и расписания
переводятся в выбранный часовой пояс. Проверки JavaScript выполняет Node.js, без него они пропускаются."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dpo_monitor.api.translate import english_module, phrases, translate  # noqa: E402

FRONTEND = ROOT / "frontend"
WORDS = json.loads((FRONTEND / "lang" / "en.json").read_text(encoding="utf-8"))
# boot.js и theme-init.js подключает index.html, в английскую версию они не входят
MODULES = sorted(p for p in FRONTEND.glob("*.js") if p.name not in ("boot.js", "theme-init.js"))
CYRILLIC = re.compile("[А-Яа-яЁё]")
# Не тексты: коды требований, части регулярных выражений, комментарии, адреса, название языка на нём самом
CODE = re.compile(r"^(,? ?[а-я]+(_[а-я]+)?:|[а-я]+_[а-я]+|переподготовка|удостоверение|аттестация|профобучение|дпо|е|Русский|https://\S+"
                  r"|/\*.*|.*\.replace\(.*|.*\[[аА]-[яЯ].*|\) МСК/g,|АО|обл\.|Медицинская сестра)$")
# Русская ветка функций, у которых для английского есть своя
BRANCH = {"api.js": {"-го числа", "квартал"}, "charts.js": {"-е место", "из"}}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_every_text_has_translation(path):
    texts = WORDS["texts"] | WORDS["files"].get(path.name, {})
    missing = [text for raw, text in phrases(path.read_text(encoding="utf-8"))
               if "=" + raw not in texts and text not in texts and not CODE.match(text) and text not in BRANCH.get(path.name, ())]
    assert missing == [], "Добавьте перевод в frontend/lang/en.json"


def test_translations_do_not_break_code():
    values = [*WORDS["texts"].values(), *(v for f in WORDS["files"].values() for v in f.values())]
    assert [v for v in values if re.search(r"['\"`{}<>]", v)] == []
    assert [v for v in [*values, *WORDS["answers"].values()] if CYRILLIC.search(v) and not re.search("Медицинская сестра|ПК – |МСК", v)] == []
    for ru, en in WORDS["patterns"]:
        assert sorted(re.findall(r"\{\d\}", ru)) == sorted(re.findall(r"\{\d\}", en)), ru
    # Одна и та же строка в экране и в ответе сервера переводится одинаково, иначе сравнения в коде перестанут работать
    assert not set(WORDS["answers"]) & set(WORDS["texts"])


def test_spaces_and_scopes():
    texts = {"с": "from", "= с": " s", "г.": "~.", "Свод за": "Summary for"}
    source = "`с ${a} · ${b} с`; '<p>Свод за {{ y }} г.</p>' // Свод за\nimport x from '/static/api.js'; n.toLocaleString('ru-RU'); `${p} %`; '«а»'"
    result = translate(source, texts)
    assert "`from ${a} · ${b} s`" in result and "<p>Summary for {{ y }}.</p>" in result
    assert "'/static/en/api.js'" in result and "'en-GB'" in result and "`${p}%`" in result and "“а”" in result


NODE = shutil.which("node")


def run_node(folder: Path, script: str) -> list:
    done = subprocess.run([NODE, "--input-type=module"], input=script, cwd=folder, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


@pytest.fixture
def modules(tmp_path):
    """Модули без браузера: абсолютные адреса заменены соседними файлами, Vue – заглушкой."""
    (tmp_path / "vue.mjs").write_text("export const ref = (value) => ({ value });", encoding="utf-8")
    (tmp_path / "en.json").write_text(json.dumps(WORDS), encoding="utf-8")
    for name in ("api", "time", "lang"):
        text = (FRONTEND / f"{name}.js").read_text(encoding="utf-8")
        text = text.replace("'/static/vendor/vue.esm-browser.prod.js'", "'./vue.mjs'")
        (tmp_path / f"{name}.mjs").write_text(re.sub(r"'/static/(\w+)\.js'", r"'./\1.mjs'", text), encoding="utf-8")
    return tmp_path


@pytest.mark.skipif(NODE is None, reason="нужен Node.js")
def test_english_modules_are_valid(tmp_path):
    for path in MODULES:
        target = tmp_path / path.with_suffix(".mjs").name
        target.write_text(english_module(FRONTEND, path.name), encoding="utf-8")
        checked = subprocess.run([NODE, "--check", str(target)], capture_output=True, text=True, encoding="utf-8")
        assert checked.returncode == 0, checked.stderr[:500]
    assert english_module(FRONTEND, "нет.js") is None


@pytest.mark.skipif(NODE is None, reason="нужен Node.js")
def test_time_zone_and_schedule(modules):
    seen = run_node(modules, """
        globalThis.window = { addEventListener() {} }; globalThis.localStorage = { getItem: () => null, setItem() {} };
        globalThis.document = { documentElement: { lang: 'ru' } };
        const t = await import('./time.mjs'); const a = await import('./api.mjs'); const out = [];
        out.push(t.formatDateTime('2026-12-25T00:49:58Z'), t.withZone('Сбор 24.12.2026 18:00 МСК не удался'));
        t.serverOffset.value = 360;  // часы компьютера UTC+6, на экране UTC+3
        for (const c of ['30 16 * * 1-5', '0 2 * * 1-5', '0 2 * * 1', '0 6 1 * *', '0 2 1 * *', '15 1 * * *']) out.push(a.cronText(c));
        out.push(['30 16 * * 1-5', '45 7 * * 1', '0 6 1 * *', '0 2 1 * *', '*/30 * * * *'].every((c) => a.cronBuild(a.cronParts(c)) === c));
        out.push(a.cronBuild({ mode: 'monthly', time: '22:00', day: 28 }), t.logLine('2026-12-25 10:08:31,575 INFO x'));
        console.log(JSON.stringify(out));""")
    assert seen == ["25.12.2026 03:49", "Сбор 24.12.2026 18:00 не удался", "по будням в 13:30", "с воскресенья по четверг в 23:00",
                    "по воскресеньям в 23:00", "1-го числа в 03:00", "1-го числа в 02:00 (UTC+6)", "каждый день в 22:15", True, None,
                    "2026-12-25 07:08:31,575 INFO x"]


@pytest.mark.skipif(NODE is None, reason="нужен Node.js")
def test_source_marks(modules):
    """У рядов Росстата отметка – первый день месяца или квартала, на экране показан сам период."""
    seen = run_node(modules, """
        globalThis.window = { addEventListener() {} }; globalThis.localStorage = { getItem: () => null, setItem() {} };
        globalThis.document = { documentElement: { lang: 'ru' } };
        const { formatMark } = await import('./api.mjs');
        console.log(JSON.stringify([['2026-09-01', 'rosstat_labour'], ['2026-04-01', 'rosstat_vacant'], ['2026-10-01', 'rosstat_vacant'],
          ['2026-12-25', 'cbr_key_rate'], ['2025', 'minobr_1pk'], [null, 'rosstat_vacant']].map((x) => formatMark(...x))));""")
    assert seen == ["сентябрь 2026", "2 квартал 2026", "4 квартал 2026", "25.12.2026", "2025", "–"]


@pytest.mark.skipif(NODE is None, reason="нужен Node.js")
def test_server_answers_in_english(modules):
    seen = run_node(modules, """
        import fs from 'fs';
        globalThis.document = { documentElement: { lang: 'en' } };
        globalThis.fetch = async () => ({ json: async () => JSON.parse(fs.readFileSync('en.json', 'utf8')) });
        const { translated } = await import('./lang.mjs');
        const say = async (text, key = 'message') => (await translated('/api/x', { [key]: text }))[key];
        console.log(JSON.stringify([
          await say('Файл не найден. Файл не опубликован или перенесён. Система повторит загрузку 11.11.2026 17:26 МСК.'),
          await say('Правил уровня «ошибка» с нарушениями 2 (Свежесть вакансий, Дата публикации указана…)'),
          await say('Пароль должен содержать не менее 8 символов. Пароль должен содержать буквы и цифры', 'detail'),
          await say('Администратор', 'name'), await say('Администратор', 'profession'),
          await translated('/api/data/tables/mart.dim_territory?limit=1', { rows: [{ name: 'Москва' }] })]));""")
    assert seen == ["The file was not found. The file has not been published or was moved. The system will repeat the load on 11.11.2026 17:26 МСК.",
                    "“Error” rules with violations: 2 (Freshness of vacancies, Publication date is given…)",
                    "The password must contain at least 8 characters. The password must contain letters and digits",
                    "Administrator", "Администратор", {"rows": [{"name": "Москва"}]}]
