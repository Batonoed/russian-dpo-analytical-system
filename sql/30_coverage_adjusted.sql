-- ДПО Аналитика. Обеспеченность обучением с поправкой на охват портала «Работа России».
-- Портал видит субъекты по-разному (Москва представлена в несколько раз хуже типичного субъекта), и это искажение
-- переходит в mart.training_coverage. Поправка берёт у портала только долю вакансий с требованием ДПО,
-- а число вакансий – из обследования Росстата. Обучение усредняется за три года из-за шума отчётности 1-ПК

create table if not exists core.vacant_jobs (
    territory_code   text        not null references core.territories (code) on update cascade on delete restrict,
    okved_row_no     integer     not null,
    period           date        not null,
    required_workers numeric     not null,
    last_run_id      bigint      not null references meta.load_runs (id) on delete restrict,
    updated_at       timestamptz not null default now(),
    primary key (territory_code, okved_row_no, period),
    constraint vacant_jobs_row_chk check (okved_row_no between 2 and 22),
    constraint vacant_jobs_period_chk check (period = date_trunc('quarter', period)::date),
    constraint vacant_jobs_value_chk check (required_workers >= 0)
);

create trigger vacant_jobs_set_updated_at
    before update on core.vacant_jobs
    for each row execute function app.set_updated_at();

comment on table core.vacant_jobs is 'Требуемые работники на вакантные рабочие места на конец квартала (ЕМИСС, показатель 57768)';
comment on column core.vacant_jobs.period is 'Первый день квартала, значение относится к его концу';

create table if not exists mart.training_coverage_adj (
    territory_code      text    not null,
    okved_row_no        integer not null,
    training_from       integer not null,
    training_to         integer not null,
    demand_from         date    not null,
    demand_to           date    not null,
    trained_avg         numeric not null,
    vacancies           integer not null,
    dpo_vacancies       integer not null,
    vacant_jobs         numeric not null,
    demand_estimate     numeric not null,
    trained_per_demand  numeric not null,
    base_per_demand     numeric,
    log2_ratio          numeric,
    std_error           numeric,
    regions_in_section  integer not null,
    rank_in_section     integer,
    primary key (territory_code, okved_row_no)
);

comment on table mart.training_coverage_adj is 'Обеспеченность обучением с поправкой на охват портала, по субъектам внутри раздела ОКВЭД';
comment on column mart.training_coverage_adj.trained_avg is 'Обучено по 1-ПК в среднем за год, последние три года';
comment on column mart.training_coverage_adj.vacant_jobs is 'Сумма требуемых работников по Росстату на конец трёх последних кварталов';
comment on column mart.training_coverage_adj.demand_estimate is 'Оценка спроса: вакансии по Росстату × доля вакансий портала с требованием ДПО';
comment on column mart.training_coverage_adj.log2_ratio is 'log2(обученных на единицу спроса / медиана субъектов раздела). Значение −1 означает вдвое меньше типичного субъекта';
comment on column mart.training_coverage_adj.std_error is 'Стандартная ошибка log2_ratio по числу обученных и вакансий, без ошибки обследования Росстата';
comment on column mart.training_coverage_adj.rank_in_section is 'Место субъекта в разделе, 1 – наименьшая обеспеченность';

insert into meta.quality_rules (code, name, check_type, target_object, description, severity, params, creates_quarantine) values
    ('fresh_rosstat_vacant', 'Свежесть вакантных мест по Росстату', 'freshness', 'meta.load_runs',
     'Последняя успешная загрузка показателя ЕМИСС не старше 45 суток (проверка раз в месяц, данные раз в квартал)', 'warning',
     '{"source": "rosstat_vacant", "max_hours": 1080}', false)
on conflict (code) do nothing;

grant select, insert, update, delete on core.vacant_jobs, mart.training_coverage_adj to dpo_etl;
grant select on core.vacant_jobs to dpo_engineer, dpo_methodist;
grant select on mart.training_coverage_adj to dpo_analyst, dpo_engineer;
