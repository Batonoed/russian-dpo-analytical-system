"""Английский интерфейс. Отдельных экранов нет: по адресам /static/en/ отдаются те же файлы frontend/*.js, русские
тексты в них заменяются по словарю frontend/lang/en.json. Чего нет в словаре, остаётся на русском.

Словарь: texts – тексты экранов, files – то же для одного файла, если слово значит в нём другое. Ключ со знаком «=»
в начале сравнивается вместе с пробелами по краям («= с» – секунды, «с» – предлог). Перевод, который начинается или
кончается знаком «~», убирает пробел со своей стороны («1-ПК за 2025 г.» – «1-PK for 2025.»). Поля answers, patterns
и fields нужны для ответов сервера, их читает frontend/lang.js."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

# Текст в кавычках, между тегами и подстановками. Внутри него не бывает символов, которыми он ограничен
RUN = re.compile(r"[^<>{}`'\"\n]*[А-Яа-яЁё][^<>{}`'\"\n]*")
EDGES = re.compile(r"^((?:\s|&nbsp;)*)(.*?)((?:\s|&nbsp;)*)$", re.S)
COMMENT = re.compile(r"(?m)(^|\s)//\s.*$")
MODULE = re.compile(r"'/static/([\w-]+\.js)'")
PERCENT = re.compile(r"\} %(?=[<`'\"\s.,;)]|$)", re.M)


def split_run(run: str, following: str = "") -> tuple[str, str, str]:
    """Отделяет от текста пробелы по краям и знак $ перед подстановкой ${…}."""
    dollar = "$" if following == "{" and run.endswith("$") else ""
    lead, text, tail = EDGES.match(run[: len(run) - len(dollar)]).groups()
    return lead, text, tail + dollar


def phrases(source: str) -> list[tuple[str, str]]:
    """Русские тексты файла по порядку, без комментариев: вместе с пробелами по краям и без них."""
    code = COMMENT.sub("", source)
    found = []
    for match in RUN.finditer(code):
        lead, text, tail = split_run(match.group(0), code[match.end():match.end() + 1])
        found.append((lead + text + tail.rstrip("$"), text))
    return list(dict.fromkeys(found))


def translate(source: str, texts: dict[str, str]) -> str:
    def swap(match: re.Match) -> str:
        lead, text, tail = split_run(match.group(0), source[match.end():match.end() + 1])
        exact = texts.get("=" + lead + text + tail.rstrip("$"))
        if exact is not None:
            return exact + ("$" if tail.endswith("$") else "")
        new = texts.get(text)
        if new is None:
            return match.group(0)
        if new.startswith("~"):
            lead, new = "", new[1:]
        if new.endswith("~"):
            new, tail = new[:-1], tail.lstrip()
        return lead + new + tail

    # Числа, проценты и кавычки по-английски, модули ссылаются на свои английские версии
    text = PERCENT.sub("}%", RUN.sub(swap, source)).replace("' %'", "'%'").replace("«", "“").replace("»", "”")
    return MODULE.sub(r"'/static/en/\1'", text).replace("'ru-RU'", "'en-GB'")


@lru_cache(maxsize=1)
def _dictionary(path: Path, changed: int) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=64)
def _module(path: Path, changed: int, dictionary: Path, dictionary_changed: int) -> str:
    words = _dictionary(dictionary, dictionary_changed)
    return translate(path.read_text(encoding="utf-8"), words["texts"] | words["files"].get(path.name, {}))


def english_module(frontend: Path, name: str) -> str | None:
    """Английская версия файла интерфейса. Пересобирается, когда меняется сам файл или словарь."""
    path, dictionary = frontend / name, frontend / "lang" / "en.json"
    if not path.is_file() or not dictionary.is_file():
        return None
    return _module(path, path.stat().st_mtime_ns, dictionary, dictionary.stat().st_mtime_ns)
