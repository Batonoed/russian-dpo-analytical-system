-- ДПО Аналитика. Показатели рынка труда Росстата и месячный контур прогноза.

create table core.labour_indicators (
    code               text primary key,
    name               text    not null unique,
    unit               text    not null,
    frequency          text    not null default 'month',
    source_file        text    not null,
    source_sheet       text    not null,
    description        text    not null,
    is_forecast_target boolean not null default false,
    constraint labour_indicators_code_chk check (code ~ '^[a-z][a-z0-9_]{2,40}$'),
    constraint labour_indicators_freq_chk check (frequency in ('month', 'quarter', 'year'))
);

insert into core.labour_indicators (code, name, unit, source_file, source_sheet, description, is_forecast_target) values
    ('unemployed_3m', 'Численность безработных (15–72 лет)', 'тыс. человек', 'trud_3_15-72.xlsx', '3',
     'Выборочное обследование рабочей силы, среднее за три месяца; период — последний месяц окна', true),
    ('unemployment_rate_3m', 'Уровень безработицы (15–72 лет)', '%', 'trud_3_15-72.xlsx', '4',
     'Доля безработных в рабочей силе, среднее за три месяца', true),
    ('employed_3m', 'Численность занятых (15–72 лет)', 'тыс. человек', 'trud_2_15-72.xlsx', '3',
     'Выборочное обследование рабочей силы, среднее за три месяца', false),
    ('employment_rate_3m', 'Уровень занятости (15–72 лет)', '%', 'trud_2_15-72.xlsx', '4',
     'Доля занятых в населении соответствующего возраста, среднее за три месяца', false);

create table core.labour_values (
    indicator_code text        not null references core.labour_indicators (code) on update cascade on delete restrict,
    territory_code text        not null references core.territories (code) on update cascade on delete restrict,
    period         date        not null,
    value          numeric     not null,
    last_run_id    bigint      not null references meta.load_runs (id) on delete restrict,
    updated_at     timestamptz not null default now(),
    primary key (indicator_code, territory_code, period),
    constraint labour_values_period_chk check (period = date_trunc('month', period)::date),
    constraint labour_values_value_chk check (value >= 0)
);

create index labour_values_period_idx on core.labour_values (period);

create trigger labour_values_set_updated_at
    before update on core.labour_values
    for each row execute function app.set_updated_at();

comment on table core.labour_indicators is 'Показатели рынка труда Росстата, загружаемые в систему';
comment on table core.labour_values is 'Значения показателей рынка труда по территориям и месяцам';

create table mart.labour_monthly (
    indicator_code text    not null,
    indicator_name text    not null,
    unit           text    not null,
    territory_code text    not null,
    territory_name text    not null,
    kind           text    not null,
    period         date    not null,
    value          numeric not null,
    primary key (indicator_code, territory_code, period)
);

comment on table mart.labour_monthly is 'Показатели рынка труда по территориям и месяцам (для дашбордов и прогноза)';

-- Месячный контур прогноза
alter table meta.forecast_runs add column if not exists frequency text not null default 'day';
alter table meta.forecast_runs drop constraint if exists forecast_runs_horizon_chk;
alter table meta.forecast_runs add constraint forecast_runs_horizon_chk check (horizon_days between 1 and 400);
alter table meta.forecast_runs add constraint forecast_runs_frequency_chk check (frequency in ('day', 'month'));
-- Подзапрос в check недопустим, поэтому цели перечислены
alter table meta.forecast_runs add constraint forecast_runs_target_chk
    check (target in ('new_dpo_vacancies', 'unemployed_3m', 'unemployment_rate_3m'));

alter table mart.forecast_metrics drop constraint if exists forecast_metrics_bucket_chk;
alter table mart.forecast_metrics add constraint forecast_metrics_bucket_chk
    check (horizon_bucket in ('1-7', '8-14', '15-21', '22-28', '1-3', '4-6', 'all', 'week'));


-- Последний успешный прогноз вакансий
create or replace view mart.forecast_latest as
with last_run as (select id, last_actual_day from meta.forecast_runs
                   where status = 'success' and target = 'new_dpo_vacancies' order by id desc limit 1)
select v.forecast_run_id, v.model_code, m.name as model_name, v.territory_code, v.day, v.horizon,
       v.yhat, v.yhat_lower, v.yhat_upper, v.is_selected
  from mart.forecast_values v
  join last_run r on r.id = v.forecast_run_id
  join meta.forecast_models m on m.code = v.model_code;

insert into meta.quality_rules (code, name, check_type, target_object, description, severity, params, creates_quarantine) values
    ('labour_value_range', 'Показатели рынка труда в допустимом диапазоне', 'range', 'core.labour_values',
     'Уровни безработицы и занятости — от 0 до 100 %, численности — не отрицательны', 'error',
     '{"rate_indicators": ["unemployment_rate_3m", "employment_rate_3m"], "rate_max": 100}', true),
    ('fresh_rosstat', 'Свежесть показателей рынка труда', 'freshness', 'meta.load_runs',
     'Последняя успешная загрузка данных Росстата не старше 45 суток (публикация ежемесячная)', 'warning',
     '{"source": "rosstat_labour", "max_hours": 1080}', false)
on conflict (code) do nothing;

-- Права на новые таблицы
grant select, insert, update, delete on core.labour_indicators, core.labour_values, mart.labour_monthly to dpo_etl;
grant select on core.labour_indicators, core.labour_values to dpo_engineer, dpo_methodist;
-- Аналитик получает цели прогноза из mart.forecast_targets, схема core ему недоступна
grant select on mart.labour_monthly to dpo_engineer, dpo_analyst, dpo_methodist;
