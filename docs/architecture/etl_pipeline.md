# Работа ETL-конвейера

Справочный документ: как устроен конвейер загрузки и обработки данных, от запуска программы до
пересчитанных витрин и прогноза. Написан по фактическому коду (`src/dpo_monitor/etl/`,
`src/dpo_monitor/forecast/`, `sql/05_procedures.sql`), а не по замыслу — при расхождении с кодом
актуален код.

## 1. Архитектура

Конвейер работает внутри процесса программы: отдельного сервиса или демона нет. Планировщик и
исполнитель загрузок — фоновые потоки внутри того же процесса, что и веб-сервер.

```mermaid
flowchart TB
    subgraph proc["Процесс DPOAnalytics.exe"]
        launcher["launcher.py<br/>точка входа"]
        pg["EmbeddedPostgres<br/>встроенный PostgreSQL 16"]
        pool["db/pool.py<br/>пул подключений (dpo_app → SET ROLE)"]
        api["FastAPI<br/>src/dpo_monitor/api/*"]
        sched["Scheduler<br/>etl/scheduler.py<br/>(APScheduler, фоновый поток)"]
        runner["Runner<br/>etl/runner.py<br/>очередь + пул потоков (2 воркера)"]
        sources["Источники<br/>etl/sources/*.py<br/>cbr_key_rate, minobr_1pk,<br/>trudvsem_vacancies, prod_calendar,<br/>rosstat_labour, rosstat_vacant"]
        forecast["forecast/service.py<br/>forecast/labour.py"]
        quality["meta.run_quality_checks<br/>mart.refresh_all()"]
    end
    browser["Браузер<br/>интерфейс Vue"]

    launcher --> pg
    launcher --> pool
    launcher --> api
    launcher --> sched
    browser <-- HTTP --> api
    api -- очередь запуска --> runner
    sched -- по расписанию / автопроверка --> runner
    runner --> sources
    sources -- raw / stg / core --> pg
    runner -- после успешной загрузки --> quality
    runner -- вакансии / рынок труда --> forecast
    quality --> pg
    forecast --> pg
    pool <-- SQL --> pg
```

Слои хранения в базе (схемы PostgreSQL): `raw` (сырые ответы источников), `stg` (разобранные,
но не приведённые к общей модели данные), `core` (нормализованная предметная область — вакансии,
своды 1-ПК, территории), `mart` (витрины для дашбордов и прогноза), `meta` (служебное — журналы
загрузок, правила качества, карантин, версии словаря, прогонов прогноза).

## 2. Запуск программы

При каждом запуске выполняется последовательность действий, часть которых — не первый запуск
в обычном смысле, а «докатка» состояния системы до согласованного вида: если программу закрыли
в неудачный момент, конвейер сам восстанавливается, а не остаётся сломанным до вмешательства
инженера.

```mermaid
sequenceDiagram
    participant L as launcher.main()
    participant PG as EmbeddedPostgres
    participant M as db.migrate
    participant P as db.pool
    participant S as etl.service
    participant R as Runner
    participant Sch as Scheduler

    L->>PG: start() + wait_ready()
    L->>M: ensure_database() / apply_scripts()
    Note over M: применяются недостающие<br/>или изменённые (04,05,08,10,15…) скрипты
    L->>P: open_pool(dsn)
    L->>S: start(applied_scripts)
    S->>R: sync_sources()
    Note over R: регистрирует источники в meta.sources,<br/>не трогает расписание, заданное инженером
    S->>R: recover_interrupted()
    Note over R: запуски status=running → cancelled;<br/>прогнозы status=running → failed;<br/>удаляются недописанные *.part файлы
    S->>Sch: scheduler.start()
    S->>Sch: check_on_startup()
    Note over Sch: пропущенные загрузки по расписанию +<br/>новые файлы сборщика вакансий
    S->>R: after_upgrade(applied_scripts)
    Note over R: словарь признаков изменился → пересчёт признаков;<br/>иначе новые скрипты БД → пересчёт витрин/прогноза
    L->>L: открывает браузер, печатает адрес
```

**`recover_interrupted()`** — важный шаг для устойчивости. Если программу закрыли во время загрузки,
запись о ней осталась бы в статусе «выполняется» навсегда и блокировала бы повторный запуск того же
источника (уникальное ограничение — не больше одного активного запуска на источник). Такие записи
помечаются отменёнными. Так же для прогноза: расчёт, прерванный закрытием программы, отмечается
`failed`, а не остаётся «выполняется» — иначе кнопка пересчёта в интерфейсе была бы заблокирована
навсегда.

**`after_upgrade()`** решает, что́ нужно пересчитать после обновления программы, без участия
пользователя:
- если версия словаря признаков вакансий (`RULES_VERSION` в `etl/vacancy_rules.py`) изменилась —
  в очередь ставится загрузка вакансий с `{"reclassify": true}` (пересчитает признаки уже
  загруженных вакансий, затем сама пересчитает проверки качества, витрины и прогноз);
- иначе, если применялись новые или изменённые SQL-скрипты, — асинхронно вызывается
  `_catch_up_derived(force_marts=True)`.

**`_catch_up_derived()`** сравнивает время последней успешной загрузки с временем последнего
пересчёта витрин и последнего расчёта прогноза (`stale_derived()`). Если витрины старше данных —
например, программу закрыли посреди пересчёта — они пересчитываются на старте, до того как
пользователь это заметит.

## 3. Один запуск загрузки

Инженер запускает загрузку вручную либо она приходит по расписанию/автопроверке — путь один и тот же,
дальше в `Runner`.

```mermaid
flowchart TD
    Q["queue(source_code, trigger_type, params)"] --> Ins["INSERT в meta.load_runs<br/>(unique: не больше одного<br/>active-запуска на источник)"]
    Ins -->|уже есть активный| Err["RunAlreadyActive"]
    Ins --> Sub["executor.submit(_execute, run_id)"]
    Sub --> Exec["_execute_run(run_id)"]
    Exec --> Run["source.run(ctx)<br/>конкретный загрузчик источника"]

    Run -->|успех, есть отклонённые записи| Partial["status = partial"]
    Run -->|успех| Success["status = success"]
    Run -->|RunCancelled| Cancelled["status = cancelled<br/>незавершённая запись откатана"]
    Run -->|SourceUnavailable /<br/>любое исключение| Failed["status = failed<br/>ошибка в meta.run_log"]

    Success --> Refresh["_refresh_marts(ctx)"]
    Partial --> Refresh
    Cancelled --> Ops["mart.refresh_ops()<br/>сбой виден на дашборде сразу"]
    Failed --> Ops

    Refresh --> QC["meta.run_quality_checks()<br/>(карантин: новые случаи /<br/>устранённые)"]
    QC --> MR["mart.refresh_all()"]
    MR -->|источник = вакансии| FC["run_forecast('after_load')"]
    MR -->|источник = Росстат| FL["run_labour_forecast('after_load')"]
```

Особенности этого пути:

- **Счётчики фиксируются всегда**, даже при сбое — сколько записей получено, добавлено, изменено,
  отклонено. Это видно в журнале загрузки независимо от итогового статуса.
- **Проверки качества и пересчёт витрин — отдельная транзакция от загрузки** и защищены общей
  блокировкой `_marts_lock`: одновременно выполняется только один пересчёт, даже если параллельно
  завершились две загрузки разных источников.
- **Сбой пересчёта витрин или прогноза не отменяет успешную загрузку** — это разные шаги, ошибка
  каждого просто пишется в журнал, данные источника при этом уже сохранены.
- **`mart.refresh_ops()` вызывается и при неуспехе** — операционный дашборд инженера должен увидеть
  сбой загрузки сразу, не дожидаясь следующей успешной.

## 4. Автопроверки при каждом запуске (планировщик)

Отдельный от загрузок механизм — устройство описано в `etl/scheduler.py` и README (раздел
«Автоматические загрузки»). Работает **внутри** процесса программы, поэтому нет отдельной службы
или системного планировщика (кроме задания Windows для внешнего сборщика — оно вне программы).

```mermaid
flowchart LR
    Start["Запуск программы"] --> Check["scheduler.check_on_startup()"]
    Check --> Missed["Пропущенные загрузки по расписанию"]
    Check --> Files["Новые файлы сборщика вакансий"]

    Missed --> M1{"Источник загружался<br/>хотя бы раз?"}
    M1 -->|нет| M2["не догоняется —<br/>первую загрузку<br/>запускает инженер"]
    M1 -->|да| M3{"Время по cron<br/>наступало после<br/>последней попытки?"}
    M3 -->|да| M4["queue(source, 'schedule')"]
    M3 -->|нет| M5["ничего не делает"]

    Files --> F1["ищет *.jsonl.gz в папке<br/>сборщика, готовые<br/>(без .part), новее<br/>последнего импорта"]
    F1 --> F2{"есть новые?"}
    F2 -->|да| F3["queue('trudvsem_vacancies',<br/>params={import_dir})"]
    F2 -->|нет| F4["ничего не делает"]

    Later["каждые check_interval_minutes<br/>(по умолчанию 60)"] -.-> Files
```

Внешний сборщик вакансий (`tools/trudvsem_collector`) — отдельная программа, запускается заданием
Планировщика Windows раз в сутки, в саму программу не входит. Конвейер только читает результат его
работы (готовые `.jsonl.gz` файлы) и импортирует их — сам сбор с портала не выполняет.

## 5. Проверки качества и карантин внутри пересчёта витрин

`mart.refresh_all()` строит витрины не по сырым данным `core.*`, а по представлениям
`core.vacancies_effective` / `core.form_1pk_values_effective`, которые учитывают решения по
карантину. Поэтому порядок важен: сначала проверки качества (могут поместить новые записи в
карантин или снять устаревшие случаи), потом пересчёт.

```mermaid
flowchart TD
    A["meta.run_quality_checks(load_run_id)"] --> B["правила по 7 типам:<br/>полнота, уникальность, диапазоны,<br/>контрольные соотношения 1-ПК и т.д."]
    B --> C{"нарушение и<br/>creates_quarantine?"}
    C -->|да| D["INSERT в meta.quarantine<br/>(если такого открытого<br/>случая ещё нет)"]
    C -->|нет| E["только запись в meta.quality_results"]
    D --> F["случай ждёт решения методиста:<br/>принять / отклонить / исправить"]
    B --> G{"случай был открыт,<br/>но нарушение больше<br/>не подтверждается?"}
    G -->|да| H["status = resolved"]
    E --> I["mart.refresh_all()"]
    F --> I
    H --> I
    I --> J["core.vacancies_effective /<br/>core.form_1pk_values_effective"]
    J --> K["витрины mart.*<br/>(дашборды читают только их)"]
```

Правила важности «ошибка» исключают вакансию из действующих данных до решения методиста;
«предупреждение» — вакансия остаётся в витринах, случай ждёт разбора. Подробности — README,
раздел «Контроль качества», и `docs/research/quality_first_results.md`.

## 6. Пересчёт прогноза

Запускается после загрузки вакансий (`new_dpo_vacancies`) или показателей рынка труда
(`rosstat_labour`) — это два независимых контура с общей блокировкой (`forecast/labour.py`:
«расчёты обоих контуров не идут одновременно»). Схема проверки и метрики — общие, модели разные
(суточный контур: сезонная наивная / SARIMAX / бустинг; месячный: наивная / сезонная наивная / ETS /
SARIMAX). Подробно — `docs/research/forecast_first_results.md`.

```mermaid
flowchart TD
    Trig["После успешной загрузки<br/>(или вручную инженером)"] --> Lock{"forecast._lock<br/>свободен?"}
    Lock -->|занят| Skip["ForecastAlreadyRunning —<br/>пересчёт пропущен, предупреждение в журнал"]
    Lock -->|свободен| BT["run_backtest():<br/>6 точек отсчёта, шаг 7 дней,<br/>горизонт 28 дней"]
    BT --> Met["metrics(): WAPE, MASE,<br/>bias по моделям / рядам / корзинам горизонта"]
    Met --> Sel["по каждому ряду —<br/>модель с наименьшим WAPE"]
    Sel --> Fit["финальное обучение<br/>выбранной модели на всей истории"]
    Fit --> Int["интервал прогноза —<br/>эмпирические квантили ошибок<br/>на проверке (80%)"]
    Int --> Save["mart.forecast_values,<br/>mart.forecast_metrics,<br/>meta.forecast_runs.status=success"]
```

## 7. Остановка программы

```mermaid
flowchart TD
    Stop["Ctrl+C / закрытие окна консоли"] --> Cancel["активные загрузки:<br/>ctx.cancel_event.set()"]
    Cancel --> Wait{"идёт пересчёт витрин<br/>(_marts_lock занят)?"}
    Wait -->|да, обычная остановка| G30["ждём до 30 с"]
    Wait -->|да, закрытие окна консоли| G3["ждём до 3 с<br/>(Windows даёт ~5 с на процесс)"]
    Wait -->|нет| Now["сразу"]
    G30 --> Done["pool.close_pool()<br/>pg.stop()<br/>lock.release()"]
    G3 --> Done
    Now --> Done
```

Если пересчёт витрин не успел завершиться за отведённое время, он не прерывается насильно —
процесс просто закрывается, а недосчитанное досчитывается при следующем запуске (раздел 2,
`_catch_up_derived`). Так витрины никогда не остаются в частично пересчитанном состоянии.

## 8. Контур свода 1-ПК

Контур не зависит от остальных загрузок. Своды читаются из сохранённых архивов (`raw.files`), поэтому
перечитать год можно без сети (параметр `reparse`). В начале каждой загрузки 1-ПК досчитывается разметка
ячеек и справочник показателей для версий бланка, у которых их ещё нет.

```mermaid
flowchart TD
    Z["raw.files<br/>архив года, 94 книги"] --> P["etl/form1pk.py<br/>строка нумерации граф,<br/>защита ячейки → «Х»"]
    P --> S["stg.form_1pk_cells"]
    S --> V["core.form_versions<br/>сигнатура структуры"]
    S --> C["core.form_cells<br/>поле ввода или «Х»"]
    S --> F["core.form_1pk_values<br/>год, территория, раздел, строка, графа"]
    C --> K["etl/pk_catalog.py<br/>core.pk_indicators,<br/>core.pk_indicator_cells"]
    V --> R["meta.quality_rules<br/>правила из подписей бланка"]
    F --> Q["meta.run_quality_checks<br/>подписи бланка и сверки уровней<br/>РФ = Σ округов = Σ субъектов"]
    R --> Q
    C --> Q
    Q --> QR["meta.quarantine<br/>решения методиста"]
    F --> M["mart.refresh_pk()<br/>по отпечатку исходных данных"]
    K --> M
    QR --> M
    M --> PN["mart.pk_panel<br/>год × территория × показатель"]
    PN --> T["mart.pk_training_structure"]
    PN --> O["mart.pk_org_resources"]
    PN --> MP["mart.pk_model_params<br/>→ CSV для имитационной модели"]
```

Правило пустых ячеек. «Х» (ячейка, защищённая в книге) показателя не имеет и не сравнивается, число в ней
отклоняется. Пустое поле ввода равно нулю, в панели оно получает состояние `blank`. Подробно – README, раздел
«Контур свода 1-ПК», и `docs/research/1pk_form_structure.md`.

## Источники в коде

| Раздел документа | Файл |
|---|---|
| Точка входа, остановка | `src/dpo_monitor/launcher.py` |
| Жизненный цикл конвейера | `src/dpo_monitor/etl/service.py` |
| Очередь и исполнение загрузок | `src/dpo_monitor/etl/runner.py` |
| Контекст запуска, базовый класс источника | `src/dpo_monitor/etl/base.py` |
| Планировщик, автопроверки | `src/dpo_monitor/etl/scheduler.py` |
| Загрузчики источников | `src/dpo_monitor/etl/sources/*.py` |
| Проверки качества, пересчёт витрин | `sql/05_procedures.sql` (`meta.run_quality_checks`, `mart.refresh_all`) |
| Прогноз (суточный / месячный контур) | `src/dpo_monitor/forecast/service.py`, `labour.py` |
| Контур 1-ПК | `src/dpo_monitor/etl/form1pk.py`, `etl/pk_catalog.py`, `etl/sources/minobr_1pk.py`, `sql/20_pk_catalog.sql`, `sql/21_pk_measures.sql`, `mart.refresh_pk` в `sql/05_procedures.sql` |
