-- ДПО Аналитика. Витрины надбавки за требование ДПО и аномалий спроса, заполняются в mart.refresh_all().
-- Сравнение зарплат описательное, а не причинное. Интервал прогноза 80 % по построению оставляет часть дней снаружи

create table if not exists mart.salary_premium (
    territory_code        text    not null,
    federal_district_code text,
    profession            text    not null,
    days                  integer not null,
    vacancies_dpo         integer not null,
    vacancies_base        integer not null,
    median_dpo            numeric not null,
    median_base           numeric not null,
    premium               numeric not null,
    primary key (territory_code, profession)
);

comment on table mart.salary_premium is 'Разница медианных зарплат вакансий с требованием ДПО и без требований обучения внутри профессии';
comment on column mart.salary_premium.vacancies_base is 'Вакансии профессии без требований обучения – база сравнения';
comment on column mart.salary_premium.premium is 'Отношение медиан минус единица: 0,15 – зарплата выше на 15 %';

create table if not exists mart.demand_anomalies (
    day                   date    not null,
    territory_code        text    not null,
    federal_district_code text,
    actual                numeric not null,
    yhat                  numeric not null,
    yhat_lower            numeric,
    yhat_upper            numeric,
    deviation             numeric,
    direction             text,
    forecast_run_id       bigint,
    primary key (day, territory_code),
    constraint demand_anomalies_direction_chk check (direction is null or direction in ('above', 'below'))
);

comment on table mart.demand_anomalies is 'Факт против интервала прогноза ДПО-вакансий по дням: строки с direction – дни вне интервала';
comment on column mart.demand_anomalies.deviation is 'Отклонение факта от прогноза в долях прогноза';

create index if not exists demand_anomalies_territory_idx on mart.demand_anomalies (territory_code, day desc);

grant select on mart.salary_premium, mart.demand_anomalies to dpo_analyst, dpo_engineer;
grant select, insert, update, delete on mart.salary_premium, mart.demand_anomalies to dpo_etl;
