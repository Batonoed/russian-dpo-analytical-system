-- ДПО Аналитика. Гостевой доступ для рядового пользователя: без пароля, только чтение сводных витрин.
-- Включает администратор. Роль dpo_guest не видит отдельных вакансий, работодателей, учётных записей и журналов

insert into app.settings (key, value) values ('guest.enabled', 'false') on conflict (key) do nothing;
alter table app.settings drop constraint if exists settings_guest_enabled_chk;
alter table app.settings add constraint settings_guest_enabled_chk
    check (key <> 'guest.enabled' or value in ('true'::jsonb, 'false'::jsonb));

do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'dpo_guest') then
        create role dpo_guest nologin;
    end if;
end;
$$;
grant dpo_guest to dpo_app;

-- Рынок труда по профессиям за период непрерывного сбора, не более года. Территории – субъекты, округа и РФ.
-- Профессия попадает в витрину, если вакансий на территории не менее 10
create table if not exists mart.profession_market (
    territory_code   text    not null,
    profession       text    not null,
    vacancies        integer not null,
    required         integer not null,
    dpo              integer not null,
    training         integer not null,
    salary_vacancies integer not null,
    salary_p25       numeric,
    salary_median    numeric,
    salary_p75       numeric,
    required_salary_vacancies integer not null,
    required_salary_median    numeric,
    base_salary_vacancies     integer not null,
    base_salary_median        numeric,
    observed_30 integer not null default 0,
    closed_30   integer not null default 0,
    primary key (territory_code, profession)
);
create index if not exists profession_market_profession_idx on mart.profession_market (profession);

-- Полные недели до последнего полного дня, не более 26
create table if not exists mart.profession_weeks (
    territory_code text    not null,
    profession     text    not null,
    week_start     date    not null,
    vacancies      integer not null,
    required       integer not null,
    primary key (territory_code, profession, week_start)
);

create table if not exists mart.profession_requirements (
    territory_code text    not null,
    profession     text    not null,
    requirement    text    not null,
    vacancies      integer not null,
    primary key (territory_code, profession, requirement)
);

alter table mart.data_status
    add column if not exists market_from date,
    add column if not exists market_to   date;

comment on table mart.profession_market is 'Вакансии, требования к обучению и зарплаты по профессиям и территориям за период ежедневного сбора (для рядового пользователя)';
comment on column mart.profession_market.required is 'Вакансии с требованием ДПО, профобучения или допуска';
comment on column mart.profession_market.salary_median is 'Медиана зарплат (середина вилки), вакансии с зарплатой от 10 тыс. до 1 млн руб.';
comment on column mart.profession_market.base_salary_median is 'Медиана зарплат вакансий без требований к обучению';
comment on column mart.profession_market.observed_30 is 'Вакансии, за которыми наблюдали не меньше 30 дней после публикации';
comment on column mart.profession_market.closed_30 is 'Из них закрыты в первые 30 дней';
comment on table mart.profession_weeks is 'Новые вакансии по профессиям и неделям';
comment on table mart.profession_requirements is 'Вакансии по профессиям и видам требований к обучению';
comment on column mart.data_status.market_from is 'Начало периода витрины профессий';
comment on column mart.data_status.market_to is 'Конец периода витрины профессий';

grant select, insert, update, delete on mart.profession_market, mart.profession_weeks, mart.profession_requirements to dpo_etl;
grant select on mart.profession_market, mart.profession_weeks, mart.profession_requirements to dpo_analyst, dpo_engineer;

grant usage on schema mart to dpo_guest;
grant select on mart.profession_market, mart.profession_weeks, mart.profession_requirements, mart.dim_requirement,
    mart.dim_territory, mart.data_status, mart.pk_training_structure to dpo_guest;
