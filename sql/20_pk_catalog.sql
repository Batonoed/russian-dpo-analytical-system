-- ДПО Аналитика. Контур свода 1-ПК. Разметка ячеек бланка, справочник показателей, витрины для СППР.
-- «Х» – ячейка, защищённая в книге, показателя в ней нет. Пустое поле ввода – ноль.
-- Ячейки прежних версий бланка сопоставляются с показателями по подписям (etl/pk_catalog.py)

-- Бурятия и Забайкальский край входят в Дальневосточный округ с 03.11.2018 (Указ Президента РФ № 632).
-- Ошибку нашла сверка «округ = сумма его субъектов»
update core.territories set parent_code = 'FD-FE' where code in ('03', '75') and parent_code = 'FD-SIB';

-- Разметка ячеек бланка
create table core.form_cells (
    version_id   bigint  not null,
    section_code text    not null,
    row_no       integer not null,
    col_no       integer not null,
    is_input     boolean not null,
    primary key (version_id, section_code, row_no, col_no),
    foreign key (version_id, section_code, row_no) references core.form_rows (version_id, section_code, row_no) on delete cascade,
    foreign key (version_id, section_code, col_no) references core.form_columns (version_id, section_code, col_no) on delete cascade
);

comment on table core.form_cells is 'Ячейки бланка 1-ПК: поле ввода или «Х» (закрытая для заполнения ячейка)';
comment on column core.form_cells.is_input is 'Поле ввода. false – ячейка «Х», показатель в ней не существует';

-- Справочник показателей
create table core.pk_indicators (
    code               text primary key,
    section_code       text    not null,
    row_no             integer not null,
    col_no             integer not null,
    defined_version_id bigint  not null references core.form_versions (id) on delete cascade,
    section_title      text    not null,
    row_name           text    not null,
    col_caption        text    not null,
    name               text    not null,
    unit               text,
    is_additive        boolean not null default true,
    created_at         timestamptz not null default now(),
    constraint pk_indicators_code_chk check (code ~ '^s[0-9_]+_r[0-9]+_c[0-9]+(_v[0-9]{4})?$')
);

comment on table core.pk_indicators is 'Справочник показателей 1-ПК: показатель не зависит от версии бланка';
comment on column core.pk_indicators.code is 'Код показателя. Раздел, строка и графа в версии, где он определён, для прекращённых показателей – с годом версии';
comment on column core.pk_indicators.is_additive is 'Показатель складывается по территориям (проверяется соотношениями между уровнями)';

create table core.pk_indicator_cells (
    version_id     bigint  not null,
    section_code   text    not null,
    row_no         integer not null,
    col_no         integer not null,
    indicator_code text    not null references core.pk_indicators (code) on update cascade on delete cascade,
    match_method   text    not null,
    primary key (version_id, section_code, row_no, col_no),
    foreign key (version_id, section_code, row_no, col_no) references core.form_cells (version_id, section_code, row_no, col_no) on delete cascade,
    constraint pk_indicator_cells_method_chk check (match_method in ('defined', 'same', 'label', 'leaf', 'new'))
);

create unique index pk_indicator_cells_version_uq on core.pk_indicator_cells (version_id, indicator_code);
create index pk_indicator_cells_indicator_idx on core.pk_indicator_cells (indicator_code);

comment on table core.pk_indicator_cells is 'Соответствие «версия, раздел, строка, графа – показатель»';
comment on column core.pk_indicator_cells.match_method is 'defined – показатель определён этой ячейкой, same – та же позиция и подписи, label – строка или графа перенумерована, leaf – графа совпала по нижнему уровню шапки, new – сопоставления нет';

-- Витрины
create table mart.dim_pk_indicator (
    code          text primary key,
    section_code  text    not null,
    section_title text    not null,
    row_no        integer not null,
    col_no        integer not null,
    row_name      text    not null,
    col_caption   text    not null,
    name          text    not null,
    unit          text,
    first_year    integer,
    last_year     integer,
    years         integer not null default 0
);

comment on table mart.dim_pk_indicator is 'Показатели 1-ПК с годами, за которые они есть в загруженных сводах';

create table mart.pk_panel (
    year           integer not null,
    territory_code text    not null,
    indicator_code text    not null,
    value          numeric,
    value_state    text    not null,
    primary key (year, territory_code, indicator_code),
    constraint pk_panel_state_chk check (value_state in ('reported', 'blank', 'corrected', 'rejected'))
);

create index pk_panel_indicator_idx on mart.pk_panel (indicator_code, territory_code);

comment on table mart.pk_panel is 'Панель 1-ПК «год × территория × показатель» по правилу пустых ячеек';
comment on column mart.pk_panel.value_state is 'reported – значение из свода, blank – пустое поле ввода (0), corrected – исправлено методистом, rejected – отклонено методистом (значение неизвестно)';

-- Правила расчёта витрин (заполняет sql/21_pk_measures.sql)
create table mart.dim_pk_measure (
    mart          text    not null,
    group_code    text    not null,
    group_name    text    not null,
    item_code     text    not null,
    item_name     text    not null,
    program       text    not null default 'all',
    unit          text    not null,
    sort_order    integer not null,
    plus_codes    text[]  not null,
    minus_codes   text[]  not null default '{}',
    den_codes     text[]  not null default '{}',
    scale         numeric not null default 1,
    description   text,
    primary key (mart, group_code, item_code, program),
    constraint dim_pk_measure_mart_chk check (mart in ('structure', 'resource', 'param')),
    constraint dim_pk_measure_program_chk check (program in ('all', 'pk', 'pp'))
);

comment on table mart.dim_pk_measure is 'Правила витрин 1-ПК: значение = scale × (Σ plus − Σ minus) / Σ den';

create table mart.pk_training_structure (
    year           integer not null,
    territory_code text    not null,
    dimension      text    not null,
    dimension_name text    not null,
    program        text    not null,
    category       text    not null,
    category_name  text    not null,
    trained        numeric,
    share          numeric,
    sort_order     integer not null,
    primary key (year, territory_code, dimension, program, category)
);

comment on table mart.pk_training_structure is 'Структура обучения по 1-ПК: виды программ, категории слушателей, финансирование, возраст, пол, образование, формы реализации';

create table mart.pk_org_resources (
    year             integer not null,
    territory_code   text    not null,
    resource_group   text    not null,
    group_name       text    not null,
    item_code        text    not null,
    item_name        text    not null,
    unit             text    not null,
    value            numeric,
    per_1000_trained numeric,
    sort_order       integer not null,
    primary key (year, territory_code, resource_group, item_code)
);

comment on table mart.pk_org_resources is 'Ресурсы организаций по 1-ПК: организации, персонал, ИТ, финансы, имущество';

create table mart.pk_model_params (
    year           integer not null,
    territory_code text    not null,
    param_code     text    not null,
    param_group    text    not null,
    param_name     text    not null,
    unit           text    not null,
    value          numeric,
    sort_order     integer not null,
    primary key (year, territory_code, param_code)
);

comment on table mart.pk_model_params is 'Параметры для имитационной модели, рассчитанные по 1-ПК (выгрузка в CSV)';

-- Витрины 1-ПК пересчитываются, только если изменился отпечаток исходных данных
create table meta.mart_fingerprints (
    mart         text primary key,
    fingerprint  text not null,
    refreshed_at timestamptz not null default now()
);

-- Права
grant select, insert, update, delete on core.form_cells, core.pk_indicators, core.pk_indicator_cells to dpo_etl;
grant select, insert, update, delete on mart.dim_pk_indicator, mart.pk_panel, mart.dim_pk_measure, mart.pk_training_structure,
    mart.pk_org_resources, mart.pk_model_params to dpo_etl;
grant select, insert, update on meta.mart_fingerprints to dpo_etl;
grant select on core.form_cells, core.pk_indicators, core.pk_indicator_cells to dpo_methodist, dpo_engineer;
grant select on mart.dim_pk_indicator, mart.pk_panel, mart.dim_pk_measure, mart.pk_training_structure,
    mart.pk_org_resources, mart.pk_model_params to dpo_analyst, dpo_engineer;
grant select on meta.mart_fingerprints to dpo_engineer;
grant execute on procedure mart.refresh_pk(boolean) to dpo_etl;
