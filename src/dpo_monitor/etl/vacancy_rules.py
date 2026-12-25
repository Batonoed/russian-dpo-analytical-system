"""Удаление персональных данных из вакансии и признаки требований к обучению.

Два признака, по закону это разные виды обучения. «Требуется ДПО» (requires_dpo), включая медицинские
должности, где аккредитация обязательна, и «требуется профобучение или допуск» (requires_training).
При изменении словаря увеличивается RULES_VERSION, и признаки загруженных вакансий пересчитываются.
"""
from __future__ import annotations

import re

RULES_VERSION = "2026-12-25"
# Проверка признака «требуется ДПО» ручной разметкой (docs/research/dpo_marker_validation, раунд 4), интервалы 95 %.
# Оценка получена для версии 2026-12-23 на вакансиях, которые при настройке не использовались. Две ошибки, найденные при
# проверке, исправлены уже после неё и на оценку не повлияли. Показывается на дашборде, пока версия совпадает со словарём
RULES_QUALITY = {"version": "2026-12-25", "labelled": 280, "precision": 0.937, "precision_ci": [0.855, 0.989],
                 "recall": 0.938, "recall_ci": [0.858, 1.0], "training_recall": 0.389}

_I = re.I

# Код маркера → регулярное выражение
DPO_MARKERS: dict[str, re.Pattern] = {
    "повышение_квалификации": re.compile(r"повышени\w*\s+(сво\w+\s+)?квалификаци(?!\w*\s+(рабоч|кадр|персонал|работник|сотрудник|педагог|воспитател|учител))", _I),
    "переподготовка": re.compile(r"переподготовк(?!\w*\s+рабоч)", _I),
    "дпо": re.compile(r"дополнительн\w*\s+профессиональн\w*\s+(образовани|программ|обучени)|\bдпо\b|"
                      # «высшее и дополнительное профильное», слово «образование» часто пропускают. Поля вакансии
                      # склеены через пробел, поэтому конец поля виден по заглавной букве, цифре или знаку списка
                      r"дополнительн(ое|ого|ым|ом)\s+профильн(ое|ого|ым|ом)\b"
                      r"(?=\s*($|[.,;:)/]|и\b|или\b|образован|обучен)|\s+(?-i:[А-ЯЁ0-9•–-]))", _I),
    "сертификат_специалиста": re.compile(
        r"сертификат\w*\s+(специалист|аккредитаци|по\s+специальност)|свидетельств\w*\s+об\s+аккредитаци|"
        r"(?<!государственн\w\w\s)аккредитаци\w*\s+(специалист|по\s+специальност)|периодическ\w*\s+аккредитаци|"
        r"сертификат\w*\s*(/|или)\s*аккредитаци|аккредитаци\w*\s*(/|или)\s*сертификат", _I),
}

# Сертификат или аккредитация без уточнения считаются ДПО только в медицинском контексте
GENERIC_CERT = re.compile(r"(?<!государственн\w\w\s)(?<!государственной\s)\bаккредитаци|"
                          r"(действующ|наличи)\w*\s+(\w+\s+)?сертификат|сертификат\w*\s+(по\s+\w+|[«\"])", _I)
MEDICAL_CONTEXT = re.compile(r"медицин|врач|сестр|фельдшер|фармац|провизор|лечебн|сестринск|педиатр|терапи|"
                             r"стоматолог|акушер|массаж|здравоохранени|пациент", _I)

MEDICAL_POSITION = re.compile(
    r"врач|фельдшер|медицинск\w*\s+(сестр|брат)|мед\.?\s*сестр|медсестр|медбрат|акушер|провизор|фармацевт|"
    r"лаборант\w*\s+(медицинск|клинико|клиническ)|медицинск\w*\s+(лабораторн\w*\s+)?техник|рентгенолаборант|"
    r"зубн\w*\s+(врач|техник)|стоматолог|медицинск\w*\s+статистик|инструктор\w*\s*-?\s*методист\w*\s+по\s+лечебн", _I)
# Улица в адресе магазина («…в Гипермаркет (Ульяновск, Врача Сурова, 2А)»), а не должность
STREET = re.compile(r"\bВрача\s+[А-ЯЁ][а-яё]+(?:[оеё]ва|[иы]на|[сц]кого)\b")
NOT_MEDICAL_POSITION = re.compile(r"ветерин|ветврач|младш\w*\s+медицинск|санитар|регистратор", _I)

TRAINING_MARKERS: dict[str, re.Pattern] = {
    "удостоверение": re.compile(
        r"удостоверени\w*\s+(о(?!\s+повышени)|об|на|по|стропальщик|тракторист|машинист|водител\w*\s+(погрузчик|электропогрузчик)|"
        r"электромонт|сварщик|рабоч|оператор|крановщик|частн|установленного)|"
        r"наличи\w*\s+(\w+\s+)?удостоверени|(квалификационн|стропальн|профессиональн|действующ)\w*\s+удостоверени|корочк", _I),
    "группа_допуска": re.compile(
        r"(групп\w*|гр\.)\s+(допуска\s+)?(по\s+)?(электро)?безопасност|групп\w*\s+допуска|"
        r"допуск\w*\s+(к\s+работ\w*\s+(на\s+высот|в\s+электроустановк)|по\s+электробезопасност|к\s+верхолаз)", _I),
    "аттестация": re.compile(
        r"аттестаци\w*\s+(в\s+области|по\s+промышленн|ростехнадзор|накс|пнаэ)|\bнакс\b|аттестованн\w*\s+сварщик", _I),
    "профобучение": re.compile(
        r"профессиональн\w*\s+обучени|свидетельств\w*\s+о\s+(профессии|присвоении\s+квалификации)|"
        r"(переподготовк|повышени\w*\s+квалификаци)\w*\s+рабоч|профессиональной\s+подготовки\s+по\s+професси|"
        r"квалификационн\w*\s+свидетельств|свидетельств\w*\s+о\s+(прохождении|подготовк)|документ\w*\s+о\s+квалификаци", _I),
}

# Повышение квалификации и переподготовка по профессиям рабочих и должностям служащих – профессиональное
# обучение (ст. 73 закона 273-ФЗ), не ДПО. Вид определяется по программе в том же предложении или по должности
WORKER_PROGRAM = re.compile(
    r"профессиональн\w*\s+обучени|подготовк\w*\s+по\s+професси|"
    r"программ\w*\s+(профессиональн\w*\s+)?подготовки(?!\s+(\w+\s+)?(специалист|кадр|бакалавр|магистр|рабочих\s+кадр))", _I)
WORKER_AFTER = re.compile(r"^\w*\s+(по\s+)?(професси\w*\s+)?рабочих", _I)
# Повышение квалификации как обязанность, качество работника или обещание работодателя – не условие приёма
NOT_CONDITION_BEFORE = re.compile(
    r"((?<![\"«\w])(организаци(?!\w*\s+(здравоохран|сестрин))|реализаци|планировани|формировани|проведени|разработк)\w*\s[^.;:\"«»]{0,70}|"
    r"(способност|готовност|стремлени|возможност)\w*\s[^.;:]{0,40}|"
    r"семинар\w*\s+(по\s+)?|участи\w*\s+в\s+(\w+\s+){0,2}|"
    r"(постоянн|систематическ|непрерывн|регулярн)\w*\s+(\w+\s+и\s+)?|"
    r"(форм|мест|потребност|план)\w*\s+(\w+[,\s]+){0,4})[(\s]*$", _I)
NOT_CONDITION_AFTER = re.compile(
    r"^\w*(\s*[,;]?\s*(и\s+)?(профессиональн\w*\s+)?развити|"
    r"\W+(для\s+)?((?!(в|во|по|на|управлени\w*)\s)\w+\s+){0,4}(персонал|сотрудник|работник|должностных\s+лиц|коллег))", _I)
# Документ, курсы или периодичность говорят об условии приёма
CONDITION = re.compile(r"(удостоверени|свидетельств|сертификат|документ|диплом|наличи|курс)\w*\s+(о\s+|об\s+)?(\w+\s+){0,2}$", _I)
PERIODIC = re.compile(r"^\w*\s+(не\s+реже|\d+\s*раз|кажд)", _I)
DOCUMENT = re.compile(r"(удостоверени|свидетельств|сертификат|документ|диплом|наличи)\w*[,\s]+(\w+\s+){0,4}$", _I)
OWN_QUALIFICATION = re.compile(r"\sсво\w+\s", _I)
DPO_PHRASE = re.compile(r"дополнительн\w*\s+профессиональн", _I)
WORKER_POSITION = re.compile(
    r"\d\s*-?\s*(го|й|ый|ого)?\s*разряд|слесар|сварщик|машинист|крановщик|стропальщик|электромонт[её]р|токар|фрезеровщик|"
    r"станочник|монтажник|водител|тракторист|аппаратчик|бетонщик|каменщик|штукатур|маляр|плотник|столяр|кровельщик|"
    r"бурильщик|проходчик|лифт[её]р|грузчик|\bповар|кондитер|\bпекар|парикмахер|\bшве[яй]|охранник|"
    r"оператор\w*\s+(станк|котельн|котл|заправ|машинн)", _I)
NOT_WORKER_POSITION = re.compile(
    r"инженер|мастер|преподават|педагог|учител|воспитател|начальник|специалист|руководител|механик|инструктор|"
    r"диспетчер|шеф|\bтехник|технолог|врач|сестр|заведующ|менеджер|эксперт", _I)

# Не требование – водительское удостоверение и удостоверение личности
NOT_TRAINING = re.compile(r"водительск|личност|прав\w*\s+управлени\w*\s+(автомоб|транспорт|тс\b|легков|грузов)|"
                          r"удостоверени\w*\s+водител(?!\w*\s+(погрузчик|электропогрузчик))|"
                          r"удостоверени\w*\s+о\s+(повышени|профессиональн\w*\s+переподготовк)", _I)
TRACTOR = re.compile(r"тракторист|самоходн|погрузчик", _I)

# Предложение работодателя или обязанность обучать других – не требование к кандидату
OFFER_BEFORE = re.compile(r"(для|возможн\w*|оплат\w*|оплачива\w*|за\s+сч[её]т\s+\w+|предоставля\w*|организ\w*|"
                          r"проход\w*\s+за\s+сч[её]т|обучени\w*\s+и|стремлени\w*|готовност\w*|способств\w*|обеспечива\w*|"
                          r"контрол\w*|проводит|в\s+целях|с\s+целью|работ\w*\s+по|обучим|поможем|получишь|получите|бесплатн\w*|проведени\w*)"
                          r"\s*(\w+\s+){0,2}$"
                          # обязанность работника, а не условие приёма
                          r"|(проходит|прохождени\w*|посеща\w*|посещени\w*)\s+(\w+\s+){0,3}курс\w*\s+$", _I)
OFFER_AFTER = re.compile(r"^\W*(\w+\s+){0,5}(за\s+сч[её]т\s+(работодател|компани|предприяти|организаци|средств)|"
                         r"бесплатн|оплачива)", _I)
# Последний заголовок раздела перед совпадением решает, требование это или условие работы
SECTION = re.compile(r"\b(требования(\s+к\s+кандидат\w*)?|мы\s+ожидаем|что\s+мы\s+ж[её]д[её]м(\s+от\s+\w+)?|"
                     r"условия(\s+работы)?|мы\s+предлагаем|предлагаем|преимуществ\w*(\s+работы)?(\s+\S+){0,4}|"
                     r"гарантируем|мы\s+да[её]м|льготы|бонусы)\s*:", _I)
OFFER_SECTION = re.compile(r"^(условия|мы\s+предлагаем|предлагаем|преимуществ|гарантируем|мы\s+да[её]м|льготы|бонусы)", _I)

EDUCATION_FIELDS = ("requirements", "qualification", "duty")


def _text(vacancy: dict) -> str:
    return " ".join(str(vacancy.get(field) or "") for field in EDUCATION_FIELDS)


def _duty_from(vacancy: dict, text: str) -> int:
    """Начало обязанностей в общем тексте, они идут последними."""
    return len(text) - len(str(vacancy.get("duty") or ""))


def _is_offer(text: str, start: int, end: int) -> bool:
    if OFFER_BEFORE.search(text[max(0, start - 60): start]) or OFFER_AFTER.search(text[end: end + 60]):
        return True
    sections = list(SECTION.finditer(text, 0, start))
    return bool(sections) and bool(OFFER_SECTION.match(sections[-1].group(0)))


def _find(patterns: dict[str, re.Pattern], text: str, exclude=None) -> list[str]:
    found = []
    for code, pattern in patterns.items():
        for match in pattern.finditer(text):
            if _is_offer(text, match.start(), match.end()):
                continue
            if exclude and exclude(code, match):
                continue
            found.append(code)
            break
    return found


def _worker_position(job: str) -> bool:
    return bool(WORKER_POSITION.search(job)) and not NOT_WORKER_POSITION.search(job)


def _worker_training(code: str, match: re.Match, job: str) -> bool:
    """Повышение квалификации или переподготовка по профессии рабочего."""
    if code not in ("повышение_квалификации", "переподготовка"):
        return False
    text = match.string
    sentence = re.split(r"[.;\n]", text[max(0, match.start() - 200): match.start()])[-1]
    if DPO_PHRASE.search(sentence):
        return False
    if WORKER_PROGRAM.search(sentence) or WORKER_AFTER.search(text[match.end(): match.end() + 60]):
        return True
    # «Профессиональная переподготовка» – вид ДПО и для рабочей должности
    return code == "повышение_квалификации" and _worker_position(job)


def _in_duties(text: str, start: int, duty_from: int) -> bool:
    """Позиция в поле обязанностей, если выше в нём нет заголовка «Требования»."""
    if start < duty_from:
        return False
    sections = list(SECTION.finditer(text, duty_from, start))
    return not (sections and re.match(r"требовани|мы\s+ожида|что\s+мы", sections[-1].group(0), _I))


def _not_condition(code: str, match: re.Match, duty_from: int) -> bool:
    """Повышение квалификации названо, но от кандидата не требуется."""
    if code not in ("повышение_квалификации", "переподготовка"):
        return False
    before, after = match.string[max(0, match.start() - 110): match.start()], match.string[match.end(): match.end() + 80]
    if OWN_QUALIFICATION.search(match.group(0)):
        return True
    if code == "повышение_квалификации" and _in_duties(match.string, match.start(), duty_from):
        return not (DOCUMENT.search(before) or PERIODIC.search(after))
    # «…или профессиональная переподготовка» – вариант образования
    if code == "переподготовка" and re.search(r"\b(или|либо)\s+(\w+\s+)?$", before, _I):
        return False
    if CONDITION.search(before) or PERIODIC.search(after):
        return False
    return bool(NOT_CONDITION_BEFORE.search(before) or NOT_CONDITION_AFTER.search(after))


def _job(vacancy: dict) -> str:
    return str(vacancy.get("job_name") or vacancy.get("job-name") or "")


def _not_training(code: str, match: re.Match) -> bool:
    if code != "удостоверение":
        return False
    window = match.string[max(0, match.start() - 25): match.end() + 80]
    return bool(NOT_TRAINING.search(window)) and not TRACTOR.search(window)


def detect_dpo(vacancy: dict) -> list[str]:
    text = _text(vacancy)
    job = STREET.sub(" ", _job(vacancy))
    duty_from = _duty_from(vacancy, text)
    found = _find(DPO_MARKERS, text, lambda code, m: _worker_training(code, m, job) or _not_condition(code, m, duty_from)) \
        if text.strip() else []
    if "сертификат_специалиста" not in found and text.strip() and MEDICAL_CONTEXT.search(text + " " + job):
        if any(not _is_offer(text, m.start(), m.end()) for m in GENERIC_CERT.finditer(text)):
            found.append("сертификат_специалиста")
    if MEDICAL_POSITION.search(job) and not NOT_MEDICAL_POSITION.search(job):
        found.append("медицинская_должность")
    return found


def detect_training(vacancy: dict) -> list[str]:
    text = _text(vacancy)
    if not text.strip():
        return []
    found = _find(TRAINING_MARKERS, text, _not_training)
    if "профобучение" not in found:
        job, duty_from = _job(vacancy), _duty_from(vacancy, text)
        if any(_worker_training(code, m, job) and not _not_condition(code, m, duty_from)
               and not _is_offer(text, m.start(), m.end()) for code in ("повышение_квалификации", "переподготовка")
               for m in DPO_MARKERS[code].finditer(text)):
            found.append("профобучение")
    return found


PII_FIELDS = ("contact_list", "contact_person")
PII_COMPANY_FIELDS = ("email", "phone", "contact_person")


def strip_pii(vacancy: dict) -> dict:
    """Удаляет контакты, у ИП также наименование и ИНН (данные физического лица)."""
    for field in PII_FIELDS:
        vacancy.pop(field, None)
    company = vacancy.get("company")
    if isinstance(company, dict):
        for field in PII_COMPANY_FIELDS:
            company.pop(field, None)
        inn = str(company.get("inn") or "")
        name = str(company.get("name") or "")
        if len(inn) == 12 or re.match(r"^\s*(ИП|индивидуальный предприниматель)\b", name, re.I):
            for field in ("inn", "name", "ogrn", "kpp", "site", "url", "companycode"):
                company.pop(field, None)
            company["is_individual_entrepreneur"] = True
    return vacancy
