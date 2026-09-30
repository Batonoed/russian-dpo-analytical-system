-- ДПО Аналитика. Структура базы данных, выполняется на пустой базе.

-- Слои хранения
create schema if not exists raw;    -- данные источников без изменений
create schema if not exists stg;    -- разобранные записи
create schema if not exists core;   -- справочники и факты
create schema if not exists mart;   -- витрины
create schema if not exists meta;   -- журналы, качество, происхождение данных

-- Учётные записи, сессии, аудит
create schema if not exists app;

create table app.roles (
    code        text primary key,
    name        text not null unique,
    description text not null
);

insert into app.roles (code, name, description) values
    ('admin',     'Администратор',        'Ведение учётных записей и настроек системы'),
    ('engineer',  'Инженер данных',       'Регистрация источников, запуск загрузок, технические журналы'),
    ('methodist', 'Методист по качеству', 'Разбор карантина, решения по записям, версии бланка формы'),
    ('analyst',   'Аналитик',             'Чтение витрин, прогнозов и происхождения показателей');

create table app.users (
    id                   bigint generated always as identity primary key,
    login                text        not null,
    password_hash        text        not null,
    role_code            text        not null references app.roles (code) on update cascade on delete restrict,
    is_active            boolean     not null default true,
    failed_logins        integer     not null default 0,
    locked_until         timestamptz,
    created_at           timestamptz not null default now(),
    updated_at           timestamptz not null default now(),
    last_login_at        timestamptz,
    constraint users_login_format_chk check (login ~ '^[A-Za-z0-9._-]{3,64}$'),
    constraint users_failed_logins_chk check (failed_logins >= 0)
);

-- Логин уникален без учёта регистра
create unique index users_login_uq on app.users (lower(login));
-- Администратор ровно один, его наличие обеспечивает триггер
create unique index users_single_admin_uq on app.users (role_code) where role_code = 'admin';

-- В БД хранится только хеш токена сессии
create table app.sessions (
    token_hash   text primary key,
    user_id      bigint      not null references app.users (id) on delete cascade,
    created_at   timestamptz not null default now(),
    last_seen_at timestamptz not null default now(),
    expires_at   timestamptz not null,
    client_ip    text,
    user_agent   text,
    constraint sessions_expiry_chk check (expires_at > created_at)
);

create index sessions_user_idx on app.sessions (user_id);

create table app.audit_log (
    id          bigint generated always as identity primary key,
    occurred_at timestamptz not null default now(),
    user_id     bigint references app.users (id) on delete set null,
    user_login  text,
    action      text        not null,
    object_type text,
    object_id   text,
    details     jsonb       not null default '{}'::jsonb,
    client_ip   text
);

create index audit_log_occurred_idx on app.audit_log (occurred_at desc);

create table app.settings (
    key        text primary key,
    value      jsonb       not null,
    updated_at timestamptz not null default now(),
    updated_by bigint references app.users (id) on delete set null
);

insert into app.settings (key, value) values
    ('server.access_mode', '"local"');

alter table app.settings
    add constraint settings_access_mode_chk
    check (key <> 'server.access_mode' or value in ('"local"'::jsonb, '"lan"'::jsonb));

-- Служебный контур конвейера

-- Реестр источников синхронизируется из кода загрузчиков, включение и расписание задаёт инженер
create table meta.sources (
    code             text primary key,
    name             text        not null unique,
    description      text        not null,
    access_method    text        not null,
    data_format      text        not null,
    update_frequency text        not null,
    schedule_cron    text,
    is_enabled       boolean     not null default true,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now(),
    constraint sources_code_chk check (code ~ '^[a-z][a-z0-9_]{2,40}$'),
    constraint sources_access_method_chk check (access_method in ('api', 'file_archive', 'file')),
    constraint sources_data_format_chk check (data_format in ('json', 'xml', 'xlsx', 'csv', 'html')),
    constraint sources_schedule_chk check (schedule_cron is null or schedule_cron ~ '^\S+( \S+){4}$')
);

create table meta.load_runs (
    id                bigint generated always as identity primary key,
    source_code       text        not null references meta.sources (code) on update cascade on delete restrict,
    trigger_type      text        not null,
    requested_by      bigint references app.users (id) on delete set null,
    status            text        not null default 'queued',
    params            jsonb       not null default '{}'::jsonb,
    queued_at         timestamptz not null default now(),
    started_at        timestamptz,
    finished_at       timestamptz,
    records_received  integer     not null default 0,
    records_inserted  integer     not null default 0,
    records_updated   integer     not null default 0,
    records_unchanged integer     not null default 0,
    records_rejected  integer     not null default 0,
    watermark_before  text,
    watermark_after   text,
    error_message     text,
    constraint load_runs_trigger_chk check (trigger_type in ('manual', 'schedule')),
    constraint load_runs_status_chk check (status in ('queued', 'running', 'success', 'partial', 'failed', 'cancelled')),
    constraint load_runs_counts_chk check (records_received >= 0 and records_inserted >= 0 and records_updated >= 0
                                           and records_unchanged >= 0 and records_rejected >= 0),
    constraint load_runs_times_chk check (finished_at is null or started_at is null or finished_at >= started_at),
    constraint load_runs_finished_chk check (status in ('queued', 'running') or finished_at is not null)
);

create index load_runs_source_idx on meta.load_runs (source_code, queued_at desc);
-- По источнику одновременно идёт не больше одной загрузки
create unique index load_runs_single_active_uq on meta.load_runs (source_code) where status in ('queued', 'running');

create table meta.run_log (
    id        bigint generated always as identity primary key,
    run_id    bigint      not null references meta.load_runs (id) on delete cascade,
    logged_at timestamptz not null default now(),
    level     text        not null,
    message   text        not null,
    constraint run_log_level_chk check (level in ('INFO', 'WARNING', 'ERROR'))
);

create index run_log_run_idx on meta.run_log (run_id, id);
create index run_log_level_idx on meta.run_log (level, logged_at desc) where level <> 'INFO';

create table meta.watermarks (
    source_code text primary key references meta.sources (code) on update cascade on delete cascade,
    value       text        not null,
    run_id      bigint references meta.load_runs (id) on delete set null,
    updated_at  timestamptz not null default now()
);

create table raw.api_payloads (
    id           bigint generated always as identity primary key,
    source_code  text        not null references meta.sources (code) on update cascade on delete restrict,
    run_id       bigint      not null references meta.load_runs (id) on delete restrict,
    request      jsonb       not null,
    http_status  integer     not null,
    content_type text,
    body         text        not null,
    body_sha256  text        not null,
    fetched_at   timestamptz not null default now(),
    constraint api_payloads_status_chk check (http_status between 100 and 599),
    constraint api_payloads_sha_chk check (body_sha256 ~ '^[0-9a-f]{64}$')
);

-- Одинаковый ответ хранится один раз
create unique index api_payloads_body_uq on raw.api_payloads (source_code, body_sha256);

-- Ключевая ставка
create table stg.cbr_key_rate (
    payload_id bigint       not null references raw.api_payloads (id) on delete cascade,
    rate_date  date         not null,
    rate       numeric(6, 2) not null,
    run_id     bigint       not null references meta.load_runs (id) on delete restrict,
    loaded_at  timestamptz  not null default now(),
    primary key (payload_id, rate_date)
);

create table core.key_rate (
    rate_date    date          primary key,
    rate         numeric(6, 2) not null,
    first_run_id bigint        not null references meta.load_runs (id) on delete restrict,
    last_run_id  bigint        not null references meta.load_runs (id) on delete restrict,
    created_at   timestamptz   not null default now(),
    updated_at   timestamptz   not null default now(),
    constraint key_rate_range_chk check (rate >= 0 and rate <= 100),
    constraint key_rate_date_chk check (rate_date >= date '2013-09-13')
);

-- Справочник территорий. Код субъекта – первые две цифры кода КЛАДР
create table core.territories (
    code        text primary key,
    kind        text not null,
    name        text not null unique,
    kladr_code  text unique,
    parent_code text references core.territories (code) on update cascade on delete restrict,
    constraint territories_kind_chk check (kind in ('country', 'federal_district', 'region', 'other')),
    constraint territories_kladr_chk check (kladr_code is null or kladr_code ~ '^\d{13}$'),
    constraint territories_parent_chk check ((kind = 'country') = (parent_code is null) or kind = 'other')
);

create table core.territory_aliases (
    alias          text primary key,
    territory_code text not null references core.territories (code) on update cascade on delete cascade,
    note           text
);

insert into core.territories (code, kind, name, kladr_code, parent_code) values
    ('RU', 'country', 'Российская Федерация', null, null);

insert into core.territory_aliases (alias, territory_code, note) values
    ('россия', 'RU', 'Наименование в сводах 1-ПК');

insert into core.territories (code, kind, name, kladr_code, parent_code) values
    ('FD-CEN', 'federal_district', 'Центральный федеральный округ', null, 'RU'),
    ('FD-NW', 'federal_district', 'Северо-Западный федеральный округ', null, 'RU'),
    ('FD-S', 'federal_district', 'Южный федеральный округ', null, 'RU'),
    ('FD-NC', 'federal_district', 'Северо-Кавказский федеральный округ', null, 'RU'),
    ('FD-VOL', 'federal_district', 'Приволжский федеральный округ', null, 'RU'),
    ('FD-URAL', 'federal_district', 'Уральский федеральный округ', null, 'RU'),
    ('FD-SIB', 'federal_district', 'Сибирский федеральный округ', null, 'RU'),
    ('FD-FE', 'federal_district', 'Дальневосточный федеральный округ', null, 'RU'),
    ('01', 'region', 'Республика Адыгея', '0100000000000', 'FD-S'),
    ('02', 'region', 'Республика Башкортостан', '0200000000000', 'FD-VOL'),
    ('03', 'region', 'Республика Бурятия', '0300000000000', 'FD-SIB'),
    ('04', 'region', 'Республика Алтай', '0400000000000', 'FD-SIB'),
    ('05', 'region', 'Республика Дагестан', '0500000000000', 'FD-NC'),
    ('06', 'region', 'Республика Ингушетия', '0600000000000', 'FD-NC'),
    ('07', 'region', 'Кабардино-Балкарская Республика', '0700000000000', 'FD-NC'),
    ('08', 'region', 'Республика Калмыкия', '0800000000000', 'FD-S'),
    ('09', 'region', 'Карачаево-Черкесская Республика', '0900000000000', 'FD-NC'),
    ('10', 'region', 'Республика Карелия', '1000000000000', 'FD-NW'),
    ('11', 'region', 'Республика Коми', '1100000000000', 'FD-NW'),
    ('12', 'region', 'Республика Марий Эл', '1200000000000', 'FD-VOL'),
    ('13', 'region', 'Республика Мордовия', '1300000000000', 'FD-VOL'),
    ('14', 'region', 'Республика Саха (Якутия)', '1400000000000', 'FD-FE'),
    ('15', 'region', 'Республика Северная Осетия — Алания', '1500000000000', 'FD-NC'),
    ('16', 'region', 'Республика Татарстан', '1600000000000', 'FD-VOL'),
    ('17', 'region', 'Республика Тыва', '1700000000000', 'FD-SIB'),
    ('18', 'region', 'Удмуртская Республика', '1800000000000', 'FD-VOL'),
    ('19', 'region', 'Республика Хакасия', '1900000000000', 'FD-SIB'),
    ('20', 'region', 'Чеченская Республика', '2000000000000', 'FD-NC'),
    ('21', 'region', 'Чувашская Республика — Чувашия', '2100000000000', 'FD-VOL'),
    ('22', 'region', 'Алтайский край', '2200000000000', 'FD-SIB'),
    ('23', 'region', 'Краснодарский край', '2300000000000', 'FD-S'),
    ('24', 'region', 'Красноярский край', '2400000000000', 'FD-SIB'),
    ('25', 'region', 'Приморский край', '2500000000000', 'FD-FE'),
    ('26', 'region', 'Ставропольский край', '2600000000000', 'FD-NC'),
    ('27', 'region', 'Хабаровский край', '2700000000000', 'FD-FE'),
    ('28', 'region', 'Амурская область', '2800000000000', 'FD-FE'),
    ('29', 'region', 'Архангельская область', '2900000000000', 'FD-NW'),
    ('30', 'region', 'Астраханская область', '3000000000000', 'FD-S'),
    ('31', 'region', 'Белгородская область', '3100000000000', 'FD-CEN'),
    ('32', 'region', 'Брянская область', '3200000000000', 'FD-CEN'),
    ('33', 'region', 'Владимирская область', '3300000000000', 'FD-CEN'),
    ('34', 'region', 'Волгоградская область', '3400000000000', 'FD-S'),
    ('35', 'region', 'Вологодская область', '3500000000000', 'FD-NW'),
    ('36', 'region', 'Воронежская область', '3600000000000', 'FD-CEN'),
    ('37', 'region', 'Ивановская область', '3700000000000', 'FD-CEN'),
    ('38', 'region', 'Иркутская область', '3800000000000', 'FD-SIB'),
    ('39', 'region', 'Калининградская область', '3900000000000', 'FD-NW'),
    ('40', 'region', 'Калужская область', '4000000000000', 'FD-CEN'),
    ('41', 'region', 'Камчатский край', '4100000000000', 'FD-FE'),
    ('42', 'region', 'Кемеровская область', '4200000000000', 'FD-SIB'),
    ('43', 'region', 'Кировская область', '4300000000000', 'FD-VOL'),
    ('44', 'region', 'Костромская область', '4400000000000', 'FD-CEN'),
    ('45', 'region', 'Курганская область', '4500000000000', 'FD-URAL'),
    ('46', 'region', 'Курская область', '4600000000000', 'FD-CEN'),
    ('47', 'region', 'Ленинградская область', '4700000000000', 'FD-NW'),
    ('48', 'region', 'Липецкая область', '4800000000000', 'FD-CEN'),
    ('49', 'region', 'Магаданская область', '4900000000000', 'FD-FE'),
    ('50', 'region', 'Московская область', '5000000000000', 'FD-CEN'),
    ('51', 'region', 'Мурманская область', '5100000000000', 'FD-NW'),
    ('52', 'region', 'Нижегородская область', '5200000000000', 'FD-VOL'),
    ('53', 'region', 'Новгородская область', '5300000000000', 'FD-NW'),
    ('54', 'region', 'Новосибирская область', '5400000000000', 'FD-SIB'),
    ('55', 'region', 'Омская область', '5500000000000', 'FD-SIB'),
    ('56', 'region', 'Оренбургская область', '5600000000000', 'FD-VOL'),
    ('57', 'region', 'Орловская область', '5700000000000', 'FD-CEN'),
    ('58', 'region', 'Пензенская область', '5800000000000', 'FD-VOL'),
    ('59', 'region', 'Пермский край', '5900000000000', 'FD-VOL'),
    ('60', 'region', 'Псковская область', '6000000000000', 'FD-NW'),
    ('61', 'region', 'Ростовская область', '6100000000000', 'FD-S'),
    ('62', 'region', 'Рязанская область', '6200000000000', 'FD-CEN'),
    ('63', 'region', 'Самарская область', '6300000000000', 'FD-VOL'),
    ('64', 'region', 'Саратовская область', '6400000000000', 'FD-VOL'),
    ('65', 'region', 'Сахалинская область', '6500000000000', 'FD-FE'),
    ('66', 'region', 'Свердловская область', '6600000000000', 'FD-URAL'),
    ('67', 'region', 'Смоленская область', '6700000000000', 'FD-CEN'),
    ('68', 'region', 'Тамбовская область', '6800000000000', 'FD-CEN'),
    ('69', 'region', 'Тверская область', '6900000000000', 'FD-CEN'),
    ('70', 'region', 'Томская область', '7000000000000', 'FD-SIB'),
    ('71', 'region', 'Тульская область', '7100000000000', 'FD-CEN'),
    ('72', 'region', 'Тюменская область', '7200000000000', 'FD-URAL'),
    ('73', 'region', 'Ульяновская область', '7300000000000', 'FD-VOL'),
    ('74', 'region', 'Челябинская область', '7400000000000', 'FD-URAL'),
    ('75', 'region', 'Забайкальский край', '7500000000000', 'FD-SIB'),
    ('76', 'region', 'Ярославская область', '7600000000000', 'FD-CEN'),
    ('77', 'region', 'Москва', '7700000000000', 'FD-CEN'),
    ('78', 'region', 'Санкт-Петербург', '7800000000000', 'FD-NW'),
    ('79', 'region', 'Еврейская автономная область', '7900000000000', 'FD-FE'),
    ('83', 'region', 'Ненецкий автономный округ', '8300000000000', 'FD-NW'),
    ('86', 'region', 'Ханты-Мансийский автономный округ — Югра', '8600000000000', 'FD-URAL'),
    ('87', 'region', 'Чукотский автономный округ', '8700000000000', 'FD-FE'),
    ('89', 'region', 'Ямало-Ненецкий автономный округ', '8900000000000', 'FD-URAL'),
    ('90', 'region', 'Запорожская область', '9000000000000', 'FD-S'),
    ('91', 'region', 'Республика Крым', '9100000000000', 'FD-S'),
    ('92', 'region', 'Севастополь', '9200000000000', 'FD-S'),
    ('93', 'region', 'Донецкая Народная Республика', '9300000000000', 'FD-S'),
    ('94', 'region', 'Луганская Народная Республика', '9400000000000', 'FD-S'),
    ('95', 'region', 'Херсонская область', '9500000000000', 'FD-S'),
    ('98', 'region', 'Федеральная территория «Сириус»', '9800000000000', 'FD-S'),
    ('99', 'other', 'Байконур', '9900000000000', null);

-- Свод формы № 1-ПК

-- Скачанные файлы лежат в рабочем каталоге, здесь метаданные и контрольная сумма
create table raw.files (
    id           bigint generated always as identity primary key,
    source_code  text        not null references meta.sources (code) on update cascade on delete restrict,
    run_id       bigint      not null references meta.load_runs (id) on delete restrict,
    url          text        not null,
    file_name    text        not null,
    period_label text,
    sha256       text        not null,
    size_bytes   bigint      not null,
    storage_path text        not null,
    fetched_at   timestamptz not null default now(),
    constraint files_sha_chk check (sha256 ~ '^[0-9a-f]{64}$'),
    constraint files_size_chk check (size_bytes > 0)
);

-- Файл с той же контрольной суммой повторно не загружается
create unique index files_sha_uq on raw.files (source_code, sha256);

create table core.form_versions (
    id              bigint generated always as identity primary key,
    form_code       text        not null,
    signature       text        not null,
    valid_from_year integer     not null,
    valid_to_year   integer     not null,
    approved_by     text,
    created_run_id  bigint      not null references meta.load_runs (id) on delete restrict,
    created_at      timestamptz not null default now(),
    constraint form_versions_signature_uq unique (form_code, signature),
    constraint form_versions_years_chk check (valid_to_year >= valid_from_year and valid_from_year >= 2000)
);

create table core.form_sections (
    version_id   bigint  not null references core.form_versions (id) on delete cascade,
    section_code text    not null,
    title        text    not null,
    units        text,
    sort_order   integer not null,
    primary key (version_id, section_code),
    constraint form_sections_code_chk check (section_code ~ '^\d+(\.\d+)*$')
);

create table core.form_rows (
    version_id   bigint  not null,
    section_code text    not null,
    row_no       integer not null,
    name         text    not null,
    indent       integer not null default 0,
    primary key (version_id, section_code, row_no),
    foreign key (version_id, section_code) references core.form_sections (version_id, section_code) on delete cascade,
    constraint form_rows_no_chk check (row_no > 0),
    constraint form_rows_indent_chk check (indent >= 0)
);

create table core.form_columns (
    version_id   bigint  not null,
    section_code text    not null,
    col_no       integer not null,
    caption      text    not null,
    primary key (version_id, section_code, col_no),
    foreign key (version_id, section_code) references core.form_sections (version_id, section_code) on delete cascade,
    constraint form_columns_no_chk check (col_no >= 3)
);

-- По году и территории действует один свод
create table core.form_submissions (
    year           integer     not null,
    territory_code text        not null references core.territories (code) on update cascade on delete restrict,
    version_id     bigint      not null references core.form_versions (id) on delete restrict,
    file_id        bigint      not null references raw.files (id) on delete restrict,
    workbook_name  text        not null,
    run_id         bigint      not null references meta.load_runs (id) on delete restrict,
    loaded_at      timestamptz not null default now(),
    primary key (year, territory_code),
    constraint form_submissions_year_chk check (year between 2000 and 2100)
);

create table stg.form_1pk_cells (
    file_id        bigint  not null references raw.files (id) on delete cascade,
    workbook_name  text    not null,
    territory_code text,
    year           integer not null,
    section_code   text    not null,
    row_no         integer not null,
    col_no         integer not null,
    value          numeric not null,
    run_id         bigint  not null references meta.load_runs (id) on delete restrict,
    primary key (file_id, workbook_name, section_code, row_no, col_no)
);

create table core.form_1pk_values (
    year           integer     not null,
    territory_code text        not null,
    section_code   text        not null,
    row_no         integer     not null,
    col_no         integer     not null,
    value          numeric     not null,
    version_id     bigint      not null,
    first_run_id   bigint      not null references meta.load_runs (id) on delete restrict,
    last_run_id    bigint      not null references meta.load_runs (id) on delete restrict,
    updated_at     timestamptz not null default now(),
    primary key (year, territory_code, section_code, row_no, col_no),
    foreign key (year, territory_code) references core.form_submissions (year, territory_code) on delete cascade,
    foreign key (version_id, section_code, row_no) references core.form_rows (version_id, section_code, row_no) on delete restrict,
    foreign key (version_id, section_code, col_no) references core.form_columns (version_id, section_code, col_no) on delete restrict,
    constraint form_1pk_values_nonneg_chk check (value >= 0)
);

create index form_1pk_values_section_idx on core.form_1pk_values (section_code, row_no, col_no, year);

-- Вакансии «Работы России»

-- Версия вакансии – идентификатор и время изменения. Персональные данные удалены до записи
create table stg.trudvsem_vacancies (
    vacancy_id       text        not null,
    date_modify      timestamptz not null,
    file_id          bigint      not null references raw.files (id) on delete cascade,
    fetched_at       timestamptz not null,
    creation_date    date,
    region_code_raw  text,
    territory_code   text,
    job_name         text,
    typical_position text,
    profession_code  text,
    specialisation   text,
    qualification    text,
    requirements     text,
    duty             text,
    education        text,
    experience_years integer,
    salary_min       numeric,
    salary_max       numeric,
    employment       text,
    schedule         text,
    work_places      integer,
    source_type      text,
    employer_inn     text,
    employer_name    text,
    employer_is_ie   boolean     not null default false,
    address          text,
    vacancy_url      text,
    requires_dpo     boolean     not null,
    dpo_markers      text[]      not null default '{}',
    run_id           bigint      not null references meta.load_runs (id) on delete restrict,
    primary key (vacancy_id, date_modify)
);

create table core.vacancies (
    vacancy_id       text primary key,
    date_modify      timestamptz not null,
    creation_date    date,
    territory_code   text references core.territories (code) on update cascade on delete restrict,
    job_name         text,
    typical_position text,
    profession_code  text,
    specialisation   text,
    qualification    text,
    education        text,
    experience_years integer,
    salary_min       numeric,
    salary_max       numeric,
    employment       text,
    schedule         text,
    work_places      integer,
    source_type      text,
    employer_inn     text,
    employer_name    text,
    employer_is_ie   boolean     not null default false,
    address          text,
    vacancy_url      text,
    requires_dpo     boolean     not null,
    dpo_markers      text[]      not null default '{}',
    -- Ссылка на первую публикацию той же вакансии
    duplicate_of     text references core.vacancies (vacancy_id) on delete set null,
    first_seen_at    timestamptz not null,
    last_seen_at     timestamptz not null,
    closed_at        timestamptz,
    first_run_id     bigint      not null references meta.load_runs (id) on delete restrict,
    last_run_id      bigint      not null references meta.load_runs (id) on delete restrict,
    updated_at       timestamptz not null default now(),
    constraint vacancies_salary_chk check ((salary_min is null or salary_min >= 0) and (salary_max is null or salary_max >= 0)),
    constraint vacancies_salary_order_chk check (salary_min is null or salary_max is null or salary_max >= salary_min),
    constraint vacancies_places_chk check (work_places is null or work_places >= 0),
    constraint vacancies_seen_chk check (last_seen_at >= first_seen_at),
    constraint vacancies_closed_chk check (closed_at is null or closed_at >= first_seen_at),
    -- Имя и ИНН индивидуального предпринимателя не хранятся
    constraint vacancies_ie_pii_chk check (not employer_is_ie or (employer_inn is null and employer_name is null)),
    constraint vacancies_duplicate_self_chk check (duplicate_of is null or duplicate_of <> vacancy_id)
);

create index vacancies_creation_idx on core.vacancies (territory_code, creation_date);
create index vacancies_dpo_idx on core.vacancies (creation_date) where requires_dpo;
create index vacancies_open_idx on core.vacancies (last_seen_at) where closed_at is null;

-- Описания таблиц
comment on table meta.sources is 'Реестр источников данных';
comment on table meta.load_runs is 'Журнал загрузок';
comment on table meta.run_log is 'Сообщения загрузчиков';
comment on table meta.watermarks is 'Метки инкрементальной загрузки';
comment on table raw.api_payloads is 'Ответы API без изменений';
comment on table raw.files is 'Скачанные и сохранённые файлы источников';
comment on table stg.cbr_key_rate is 'Ключевая ставка: разобранные ответы';
comment on table core.key_rate is 'Ключевая ставка Банка России по датам';
comment on table core.territories is 'Справочник территорий (РФ, федеральные округа, субъекты)';
comment on table core.territory_aliases is 'Синонимы наименований территорий';
comment on table core.form_versions is 'Версии бланка формы № 1-ПК';
comment on table core.form_sections is 'Разделы бланка 1-ПК';
comment on table core.form_rows is 'Строки (показатели) бланка 1-ПК';
comment on table core.form_columns is 'Графы бланка 1-ПК';
comment on table core.form_submissions is 'Поступившие своды 1-ПК по годам и территориям';
comment on table stg.form_1pk_cells is 'Значения сводов 1-ПК в длинном формате, как разобраны';
comment on table core.form_1pk_values is 'Значения показателей 1-ПК (год, территория, раздел, строка, графа)';
comment on table stg.trudvsem_vacancies is 'Версии вакансий «Работы России»';
comment on table core.vacancies is 'Вакансии «Работы России»: текущее состояние';

-- Сферы деятельности вакансий → разделы ОКВЭД бланка 1-ПК (экспертный справочник)
create table core.specialisation_okved (
    specialisation text primary key,
    okved_row_no   integer,
    note           text,
    constraint specialisation_okved_row_chk check (okved_row_no is null or okved_row_no between 2 and 22)
);

insert into core.specialisation_okved (specialisation, okved_row_no, note) values
    ('Сельское хозяйство, экология, ветеринария', 2, null),
    ('Добывающая промышленность', 3, null),
    ('Производство', 4, null),
    ('Пищевая промышленность', 4, null),
    ('Машиностроение', 4, null),
    ('Металлургия, металлообработка', 4, null),
    ('Легкая промышленность', 4, null),
    ('Химическая, нефтехимическая, топливная промышленность', 4, null),
    ('Лесная, деревообрабатывающая, целлюлозно-бумажная промышленность', 4, 'Лесозаготовки относятся к разделу A, переработка — к C; преобладает переработка'),
    ('Электроэнергетика', 5, null),
    ('ЖКХ, эксплуатация', 6, null),
    ('Строительство, ремонт, стройматериалы, недвижимость', 7, 'Операции с недвижимостью (раздел L) не выделяются'),
    ('Продажи, закупки, снабжение, торговля', 8, null),
    ('Транспорт, автобизнес, логистика, склад, ВЭД', 9, null),
    ('Туризм, гостиницы, рестораны', 10, null),
    ('Информационные технологии, телекоммуникации, связь', 11, null),
    ('Банки, кредит, страхование, пенсионное обеспечение', 12, null),
    ('Бухгалтерия, налоги, управленческий учет', 14, null),
    ('Юриспруденция', 14, null),
    ('Консалтинг, стратегическое развитие, управление', 14, null),
    ('Маркетинг, реклама, PR', 14, null),
    ('Административная работа, секретариат, АХО', 15, null),
    ('Безопасность, службы охраны', 15, 'Деятельность по обеспечению безопасности — раздел N'),
    ('Кадровая служба, управление персоналом', 15, 'Деятельность по трудоустройству и подбору персонала — раздел N'),
    ('Государственная служба, некоммерческие организации', 16, null),
    ('Образование, наука', 17, 'Научные исследования (раздел M) не выделяются'),
    ('Здравоохранение и социальное обеспечение', 18, null),
    ('Искусство, культура и развлечения', 19, null),
    ('Спорт, фитнес, салоны красоты', 19, 'Салоны красоты относятся к разделу S; преобладает спорт'),
    ('Развлечения, Мода, Шоу-бизнес', 19, null),
    ('Услуги населению, сервисное обслуживание', 20, null),
    ('Домашний персонал', 21, null),
    ('Рабочие специальности', null, 'Охватывает все отрасли'),
    ('Работы, не требующие квалификации', null, 'Охватывает все отрасли'),
    ('Высший менеджмент', null, 'Охватывает все отрасли');

-- Витрины, пересчитываются после каждой успешной загрузки
create table mart.dim_territory (
    code                  text primary key,
    name                  text not null,
    kind                  text not null,
    federal_district_code text,
    federal_district_name text
);

create table mart.dim_okved (
    row_no        integer primary key,
    okved_section char(1) not null,
    name          text    not null
);

create table mart.vacancy_daily (
    day                   date    not null,
    territory_code        text    not null,
    federal_district_code text,
    new_vacancies         integer not null,
    new_dpo_vacancies     integer not null,
    new_work_places       integer not null,
    new_dpo_work_places   integer not null,
    primary key (day, territory_code),
    constraint vacancy_daily_counts_chk check (new_dpo_vacancies <= new_vacancies and new_dpo_vacancies >= 0)
);

create table mart.vacancy_monthly_okved (
    month          date    not null,
    territory_code text    not null,
    okved_row_no   integer not null,
    vacancies      integer not null,
    dpo_vacancies  integer not null,
    primary key (month, territory_code, okved_row_no)
);

create table mart.training_okved (
    year           integer not null,
    territory_code text    not null,
    okved_row_no   integer not null,
    program_type   text    not null,
    programs       numeric not null,
    trained        numeric not null,
    primary key (year, territory_code, okved_row_no, program_type),
    constraint training_okved_type_chk check (program_type in ('ПК', 'ПП'))
);

create table mart.alignment_okved (
    territory_code text    not null,
    okved_row_no   integer not null,
    training_year  integer not null,
    demand_from    date    not null,
    demand_to      date    not null,
    trained        numeric not null,
    training_share numeric,
    dpo_vacancies  integer not null,
    demand_share   numeric,
    gap            numeric,
    primary key (territory_code, okved_row_no)
);

-- Половина суммы модулей разностей долей, 0 – структуры совпадают, 1 – не пересекаются
create table mart.alignment_index (
    territory_code        text primary key,
    training_year         integer not null,
    demand_from           date    not null,
    demand_to             date    not null,
    trained_total         numeric not null,
    dpo_vacancies_total   integer not null,
    mismatch_index        numeric,
    rank_desc             integer,
    top_deficit_okved     integer,
    constraint alignment_index_range_chk check (mismatch_index is null or mismatch_index between 0 and 1)
);

create table mart.key_rate_daily (
    day            date primary key,
    rate           numeric(6, 2) not null,
    is_change_day  boolean       not null
);

create table mart.source_health (
    source_code          text primary key,
    source_name          text        not null,
    is_enabled           boolean     not null,
    watermark            text,
    last_run_status      text,
    last_run_at          timestamptz,
    last_success_at      timestamptz,
    hours_since_success  numeric,
    runs_30d             integer     not null,
    failed_30d           integer     not null,
    success_share_30d    numeric,
    received_30d         bigint      not null,
    rejected_30d         bigint      not null,
    rejected_share_30d   numeric,
    avg_duration_sec_30d numeric
);

create table mart.load_runs_daily (
    day                date    not null,
    source_code        text    not null,
    runs               integer not null,
    failed             integer not null,
    cancelled          integer not null,
    received           bigint  not null,
    rejected           bigint  not null,
    total_duration_sec numeric not null,
    primary key (day, source_code)
);

create table mart.data_status (
    id                        integer primary key default 1,
    refreshed_at              timestamptz not null,
    vacancies_last_seen_at    timestamptz,
    vacancies_last_complete_day date,
    training_year             integer,
    demand_from               date,
    demand_to                 date,
    constraint data_status_single_chk check (id = 1)
);

create table meta.mart_refreshes (
    id          bigint generated always as identity primary key,
    started_at  timestamptz not null,
    finished_at timestamptz not null,
    duration_ms integer     not null,
    constraint mart_refreshes_duration_chk check (duration_ms >= 0)
);

-- Происхождение данных, состав задаёт sql/08_lineage.sql
create table meta.lineage_nodes (
    code        text primary key,
    layer       text not null,
    name        text not null,
    description text,
    object_ref  text,
    constraint lineage_nodes_layer_chk check (layer in ('source', 'raw', 'stg', 'core', 'meta', 'mart', 'indicator', 'dashboard'))
);

create table meta.lineage_edges (
    from_code      text not null references meta.lineage_nodes (code) on update cascade on delete cascade,
    to_code        text not null references meta.lineage_nodes (code) on update cascade on delete cascade,
    transformation text not null,
    primary key (from_code, to_code),
    constraint lineage_edges_self_chk check (from_code <> to_code)
);


comment on table core.specialisation_okved is 'Сопоставление сфер деятельности вакансий с разделами ОКВЭД (строки 1-ПК)';
comment on table mart.dim_territory is 'Территории с федеральными округами';
comment on table mart.dim_okved is 'Разделы ОКВЭД (строки 02–22 раздела 2.3 формы 1-ПК)';
comment on table mart.vacancy_daily is 'Новые вакансии и вакансии с требованием ДПО по дням и субъектам';
comment on table mart.vacancy_monthly_okved is 'Вакансии по месяцам, субъектам и разделам ОКВЭД';
comment on table mart.training_okved is 'Обучено по программам ДПО по разделам ОКВЭД (1-ПК)';
comment on table mart.alignment_okved is 'Доли обучения и спроса на ДПО по разделам ОКВЭД';
comment on table mart.alignment_index is 'Индекс несоответствия структуры обучения структуре спроса';
comment on table mart.key_rate_daily is 'Ключевая ставка по календарным дням';
comment on table mart.source_health is 'Состояние источников: свежесть, доля ошибок и отклонений';
comment on table mart.load_runs_daily is 'Загрузки по дням и источникам';
comment on table meta.mart_refreshes is 'Журнал пересчёта витрин';
comment on table mart.data_status is 'Состояние данных: последний полный день публикаций вакансий, год 1-ПК, период спроса';
comment on table meta.lineage_nodes is 'Объекты цепочки происхождения данных';
comment on table meta.lineage_edges is 'Связи происхождения данных';

-- Контроль качества данных

create table meta.quality_rules (
    code          text primary key,
    name          text        not null,
    check_type    text        not null,
    target_object text        not null,
    description   text        not null,
    severity      text        not null default 'error',
    origin        text        not null default 'builtin',
    params        jsonb       not null default '{}'::jsonb,
    creates_quarantine boolean not null default false,
    is_enabled    boolean     not null default true,
    created_at    timestamptz not null default now(),
    constraint quality_rules_type_chk check (check_type in ('completeness', 'uniqueness', 'validity', 'type',
                                                           'range', 'referential', 'freshness', 'control_ratio')),
    constraint quality_rules_severity_chk check (severity in ('error', 'warning')),
    constraint quality_rules_origin_chk check (origin in ('builtin', 'form_caption'))
);

create table meta.quality_rule_indicators (
    rule_code    text    not null references meta.quality_rules (code) on update cascade on delete cascade,
    version_id   bigint  not null,
    section_code text    not null,
    row_no       integer not null,
    role         text    not null,
    primary key (rule_code, version_id, section_code, row_no, role),
    foreign key (version_id, section_code, row_no) references core.form_rows (version_id, section_code, row_no) on delete cascade,
    constraint quality_rule_indicators_role_chk check (role in ('target', 'part'))
);

create table meta.quality_runs (
    id          bigint generated always as identity primary key,
    load_run_id bigint references meta.load_runs (id) on delete set null,
    started_by  bigint references app.users (id) on delete set null,
    started_at  timestamptz not null default now(),
    finished_at timestamptz,
    rules_checked integer   not null default 0,
    rules_failed  integer   not null default 0,
    new_quarantine integer  not null default 0,
    resolved_quarantine integer not null default 0,
    constraint quality_runs_times_chk check (finished_at is null or finished_at >= started_at)
);

create table meta.quality_results (
    id             bigint generated always as identity primary key,
    quality_run_id bigint      not null references meta.quality_runs (id) on delete cascade,
    rule_code      text        not null references meta.quality_rules (code) on update cascade on delete cascade,
    status         text        not null,
    checked_count  bigint      not null,
    failed_count   bigint      not null,
    measured_value numeric,
    details        jsonb       not null default '{}'::jsonb,
    checked_at     timestamptz not null default now(),
    constraint quality_results_status_chk check (status in ('passed', 'failed', 'warning', 'skipped')),
    constraint quality_results_counts_chk check (checked_count >= 0 and failed_count >= 0 and failed_count <= checked_count),
    constraint quality_results_unique_uq unique (quality_run_id, rule_code)
);

create index quality_results_rule_idx on meta.quality_results (rule_code, checked_at desc);

-- Карантин. Записи не удаляются, решение принимает методист
create table meta.quarantine (
    id               bigint generated always as identity primary key,
    rule_code        text        not null references meta.quality_rules (code) on update cascade on delete restrict,
    quality_run_id   bigint      references meta.quality_runs (id) on delete set null,
    object_table     text        not null,
    record_key       jsonb       not null,
    record_hash      text        not null,
    record_snapshot  jsonb       not null,
    problem          text        not null,
    deviation        numeric,
    status           text        not null default 'new',
    assigned_to      bigint      references app.users (id) on delete set null,
    decision_by      bigint      references app.users (id) on delete set null,
    decision_at      timestamptz,
    decision_comment text,
    corrected_value  numeric,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now(),
    constraint quarantine_status_chk check (status in ('new', 'in_review', 'accepted', 'corrected', 'rejected', 'resolved')),
    constraint quarantine_decision_chk check (status not in ('accepted', 'corrected', 'rejected') or (decision_at is not null)),
    constraint quarantine_corrected_chk check (status <> 'corrected' or corrected_value is not null),
    constraint quarantine_reject_comment_chk check (status <> 'rejected' or length(trim(coalesce(decision_comment, ''))) > 0),
    constraint quarantine_corrected_nonneg_chk check (corrected_value is null or corrected_value >= 0)
);

-- По записи и правилу открыт не больше одного случая
create unique index quarantine_open_uq on meta.quarantine (rule_code, record_hash) where status in ('new', 'in_review');
create index quarantine_status_idx on meta.quarantine (status, created_at desc);
create index quarantine_vacancy_idx on meta.quarantine ((record_key ->> 'vacancy_id')) where object_table = 'core.vacancies';
-- record_hash = md5(record_key::text)
create index quarantine_record_idx on meta.quarantine (object_table, record_hash);

create table meta.quarantine_history (
    id            bigint generated always as identity primary key,
    quarantine_id bigint      not null references meta.quarantine (id) on delete cascade,
    old_status    text,
    new_status    text        not null,
    changed_by    bigint      references app.users (id) on delete set null,
    changed_at    timestamptz not null default now(),
    comment       text
);

create index quarantine_history_item_idx on meta.quarantine_history (quarantine_id, id);

-- Действующие данные с учётом карантина. Вакансии без повторов и отклонённых, случай уровня «ошибка»
-- исключает вакансию до решения. Значения 1-ПК действуют, пока методист их не отклонил
create view core.vacancies_effective as
select v.*
  from core.vacancies v
 where v.duplicate_of is null
   and not exists (select 1 from meta.quarantine q
                     join meta.quality_rules r on r.code = q.rule_code
                    where q.object_table = 'core.vacancies' and q.record_key ->> 'vacancy_id' = v.vacancy_id
                      and (q.status = 'rejected' or (q.status in ('new', 'in_review') and r.severity = 'error')));

create view core.form_1pk_values_effective as
select f.year, f.territory_code, f.section_code, f.row_no, f.col_no,
       coalesce(c.corrected_value, f.value) as value, f.version_id, c.id as quarantine_id
  from core.form_1pk_values f
  left join lateral (
        select q.id, q.corrected_value, q.status from meta.quarantine q
         where q.object_table = 'core.form_1pk_values' and q.status in ('corrected', 'rejected')
           and q.record_hash = md5(jsonb_build_object('year', f.year, 'territory_code', f.territory_code,
                                                      'section_code', f.section_code, 'row_no', f.row_no, 'col_no', f.col_no)::text)
         order by q.decision_at desc limit 1) c on true
 where c.status is distinct from 'rejected';

-- Встроенные правила, контрольные соотношения добавляет загрузчик 1-ПК
insert into meta.quality_rules (code, name, check_type, target_object, description, severity, params, creates_quarantine) values
    ('vac_region_missing', 'Регион вакансии указан', 'completeness', 'core.vacancies',
     'У вакансии заполнен код региона', 'error', '{}', true),
    ('vac_creation_date_missing', 'Дата публикации указана', 'completeness', 'core.vacancies',
     'У вакансии заполнена дата публикации (основа целевого ряда)', 'error', '{}', true),
    ('pk_regions_complete', 'Своды 1-ПК по всем субъектам', 'completeness', 'core.form_submissions',
     'За последний загруженный год есть своды по всем субъектам, публикуемым Минобрнауки', 'warning', '{"expected_regions": 85}', false),
    ('vac_duplicates', 'Повторные публикации вакансий', 'uniqueness', 'core.vacancies',
     'Вакансии с одинаковыми ИНН работодателя, должностью, регионом, зарплатой и адресом, опубликованные в пределах 60 дней, — одна вакансия; повторы исключаются из витрин', 'warning', '{"window_days": 60}', false),
    ('vac_creation_date_valid', 'Допустимая дата публикации', 'validity', 'core.vacancies',
     'Дата публикации не раньше 2010 года и не позже следующего дня', 'error', '{}', true),
    ('vac_source_type_valid', 'Допустимый тип источника вакансии', 'validity', 'core.vacancies',
     'Тип источника из известного перечня портала', 'warning',
     '{"allowed": ["Вакансия работодателя", "Вакансия интернет ресурса", "Вакансия кадрового агентства", "Цифровой хаб", "Аккредитованное частное агентство занятости"]}', false),
    ('load_type_conformity', 'Соответствие типов при загрузке', 'type', 'meta.load_runs',
     'Доля записей, отклонённых при приведении типов в последней успешной загрузке каждого источника, не более 1 %', 'error', '{"max_share": 0.01}', false),
    ('vac_salary_range', 'Зарплата в допустимом диапазоне', 'range', 'core.vacancies',
     'Минимальная зарплата не больше 1 млн руб., максимальная — не больше 3 млн руб.', 'error', '{"max_min": 1000000, "max_max": 3000000}', true),
    ('vac_work_places_range', 'Число рабочих мест в допустимом диапазоне', 'range', 'core.vacancies',
     'Не больше 500 рабочих мест в одной вакансии', 'warning', '{"max": 500}', true),
    ('key_rate_range', 'Ключевая ставка в допустимом диапазоне', 'range', 'core.key_rate',
     'Значение от 1 до 30 %', 'error', '{"min": 1, "max": 30}', false),
    ('vac_region_reference', 'Регион вакансии есть в справочнике', 'referential', 'core.vacancies',
     'Код региона КЛАДР сопоставлен со справочником территорий', 'error', '{}', true),
    ('vac_specialisation_reference', 'Сфера деятельности есть в сопоставлении с ОКВЭД', 'referential', 'core.vacancies',
     'Новые сферы деятельности портала нужно добавить в core.specialisation_okved', 'warning', '{}', false),
    ('fresh_trudvsem', 'Свежесть вакансий', 'freshness', 'meta.load_runs',
     'Последняя успешная загрузка вакансий не старше 36 часов', 'error', '{"source": "trudvsem_vacancies", "max_hours": 36}', false),
    ('fresh_cbr', 'Свежесть ключевой ставки', 'freshness', 'meta.load_runs',
     'Последняя успешная загрузка ставки не старше 96 часов', 'warning', '{"source": "cbr_key_rate", "max_hours": 96}', false),
    ('fresh_1pk', 'Актуальность сводов 1-ПК', 'freshness', 'core.form_submissions',
     'Загружен свод не старше чем за позапрошлый год (свод публикуется весной за прошлый год)', 'warning', '{"max_lag_years": 2}', false),
    ('pk_regions_sum_ru', 'Сумма субъектов равна своду по РФ', 'control_ratio', 'core.form_1pk_values',
     'Для каждого показателя 1-ПК сумма значений по субъектам совпадает со сводом по Российской Федерации', 'warning',
     '{"sections": ["2.1", "2.2", "2.3.1", "2.3.2", "2.4", "2.5"]}', true);

create table mart.quality_summary (
    rule_code     text primary key,
    rule_name     text        not null,
    check_type    text        not null,
    severity      text        not null,
    status        text        not null,
    checked_count bigint      not null,
    failed_count  bigint      not null,
    failed_share  numeric,
    checked_at    timestamptz not null,
    open_quarantine integer   not null
);

comment on table meta.quality_rules is 'Правила контроля качества данных';
comment on table meta.quality_rule_indicators is 'Показатели бланка, участвующие в контрольных соотношениях';
comment on table meta.quality_runs is 'Прогоны проверок качества';
comment on table meta.quality_results is 'Результаты проверок качества';
comment on table meta.quarantine is 'Карантин: записи, не прошедшие проверки';
comment on table meta.quarantine_history is 'История решений по карантину';
comment on view core.vacancies_effective is 'Вакансии без повторов и без неподтверждённых случаев карантина';
comment on view core.form_1pk_values_effective is 'Значения 1-ПК с учётом решений по карантину';
comment on table mart.quality_summary is 'Последние результаты проверок качества';

-- Производственный календарь
create table core.calendar_days (
    day          date primary key,
    day_type     text        not null,
    is_workday   boolean     not null,
    holiday_name text,
    transferred_from date,
    is_official  boolean     not null,
    last_run_id  bigint      not null references meta.load_runs (id) on delete restrict,
    updated_at   timestamptz not null default now(),
    constraint calendar_days_type_chk check (day_type in ('workday', 'weekend', 'holiday', 'shortened', 'transferred_workday')),
    constraint calendar_days_workday_chk check (is_workday = (day_type in ('workday', 'shortened', 'transferred_workday')))
);

comment on table core.calendar_days is 'Производственный календарь: рабочие, выходные, праздничные и сокращённые дни';

-- Прогнозное ядро
create table meta.forecast_models (
    code        text primary key,
    name        text not null unique,
    role        text not null,
    description text not null,
    constraint forecast_models_role_chk check (role in ('baseline', 'main'))
);

insert into meta.forecast_models (code, name, role, description) values
    ('seasonal_naive', 'Сезонная наивная', 'baseline',
     'Значение того же дня недели на последней наблюдаемой неделе. Базовая модель: любая основная модель должна её превосходить.'),
    ('sarimax', 'SARIMAX с календарём', 'main',
     'SARIMAX(1,0,1)(1,0,1)[7] с константой и внешними регрессорами производственного календаря: рабочий день, сокращённый день, первый рабочий день после выходных. Отдельная модель на каждый ряд.'),
    ('gbm', 'Градиентный бустинг', 'main',
     'Общая модель для всех рядов (HistGradientBoosting, пуассоновская функция потерь), прямой многошаговый прогноз: признаки на дату прогноза (уровень и профиль дня недели за 7 и 28 дней) и производственный календарь целевого дня; горизонт — признак. Ключевая ставка исключена: на доступной истории даёт ложную связь со смещённым трендом ряда.');

create table meta.forecast_runs (
    id              bigint generated always as identity primary key,
    status          text        not null default 'running',
    trigger_type    text        not null,
    requested_by    bigint references app.users (id) on delete set null,
    load_run_id     bigint references meta.load_runs (id) on delete set null,
    started_at      timestamptz not null default now(),
    finished_at     timestamptz,
    target          text        not null default 'new_dpo_vacancies',
    horizon_days    integer     not null,
    backtest_origins integer    not null,
    last_actual_day date,
    series_count    integer,
    params          jsonb       not null default '{}'::jsonb,
    selected_model  text references meta.forecast_models (code),
    message         text,
    constraint forecast_runs_status_chk check (status in ('running', 'success', 'failed', 'insufficient_data')),
    constraint forecast_runs_trigger_chk check (trigger_type in ('manual', 'after_load')),
    constraint forecast_runs_horizon_chk check (horizon_days between 1 and 90),
    constraint forecast_runs_finished_chk check (status = 'running' or finished_at is not null)
);

create table mart.forecast_values (
    forecast_run_id bigint  not null references meta.forecast_runs (id) on delete cascade,
    model_code      text    not null references meta.forecast_models (code),
    territory_code  text    not null,
    day             date    not null,
    horizon         integer not null,
    yhat            numeric not null,
    yhat_lower      numeric,
    yhat_upper      numeric,
    is_selected     boolean not null,
    primary key (forecast_run_id, model_code, territory_code, day),
    constraint forecast_values_nonneg_chk check (yhat >= 0 and (yhat_lower is null or yhat_lower >= 0)),
    constraint forecast_values_interval_chk check (yhat_lower is null or yhat_upper is null or yhat_lower <= yhat_upper)
);

create table mart.forecast_backtest (
    forecast_run_id bigint  not null references meta.forecast_runs (id) on delete cascade,
    model_code      text    not null references meta.forecast_models (code),
    territory_code  text    not null,
    origin_day      date    not null,
    horizon         integer not null,
    day             date    not null,
    actual          numeric not null,
    yhat            numeric not null,
    primary key (forecast_run_id, model_code, territory_code, origin_day, horizon)
);

-- Ряд ALL – все ряды вместе
create table mart.forecast_metrics (
    forecast_run_id bigint  not null references meta.forecast_runs (id) on delete cascade,
    model_code      text    not null references meta.forecast_models (code),
    territory_code  text    not null,
    horizon_bucket  text    not null,
    n               integer not null,
    mae             numeric not null,
    rmse            numeric not null,
    wape            numeric,
    mase            numeric,
    bias            numeric not null,
    skill_vs_baseline numeric,
    primary key (forecast_run_id, model_code, territory_code, horizon_bucket),
    constraint forecast_metrics_bucket_chk check (horizon_bucket in ('1-7', '8-14', '15-21', '22-28', 'all'))
);

-- Последний успешный расчёт вместе с фактом за 90 дней
create view mart.forecast_latest as
with last_run as (select id, last_actual_day from meta.forecast_runs where status = 'success' order by id desc limit 1)
select v.forecast_run_id, v.model_code, m.name as model_name, v.territory_code, v.day, v.horizon,
       v.yhat, v.yhat_lower, v.yhat_upper, v.is_selected
  from mart.forecast_values v
  join last_run r on r.id = v.forecast_run_id
  join meta.forecast_models m on m.code = v.model_code;

comment on table meta.forecast_models is 'Модели прогнозного ядра';
comment on table meta.forecast_runs is 'Расчёты прогноза';
comment on table mart.forecast_values is 'Прогноз новых ДПО-вакансий по дням (все модели)';
comment on table mart.forecast_backtest is 'Проверка моделей на истории (скользящие точки отсчёта)';
comment on table mart.forecast_metrics is 'Метрики качества прогноза по моделям, рядам и горизонтам';
comment on view mart.forecast_latest is 'Прогноз последнего успешного расчёта';
