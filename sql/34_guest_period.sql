-- ДПО Аналитика. Произвольный период в просмотре без входа и полный размах зарплат.
-- Медианы нельзя сложить из недель, поэтому хранятся обезличенные факты: одна строка на вакансию без номера,
-- работодателя и текста. Гостю таблица недоступна, он вызывает функции, которые возвращают группы от 10 вакансий

create table if not exists mart.profession_facts (
    territory_code text    not null,
    district_code  text,
    profession     text    not null,
    creation_date  date    not null,
    requires_dpo   boolean not null,
    training       boolean not null,
    salary         numeric,
    markers        text[]  not null default '{}'
);
create index if not exists profession_facts_profession_idx on mart.profession_facts (profession, creation_date);
create index if not exists profession_facts_territory_idx on mart.profession_facts (territory_code, creation_date);
comment on table mart.profession_facts is 'Обезличенные вакансии с профессией за период ежедневного сбора, основа расчётов за произвольный период';
comment on column mart.profession_facts.salary is 'Середина вилки или единственная граница, от 10 тыс. до 1 млн руб.';
comment on column mart.profession_facts.markers is 'Виды требований к обучению, показываемые пользователю';
grant select, insert, update, delete on mart.profession_facts to dpo_etl;

alter table mart.profession_market
    add column if not exists salary_min numeric,
    add column if not exists salary_max numeric;
comment on column mart.profession_market.salary_min is 'Наименьшая зарплата (середина вилки)';
comment on column mart.profession_market.salary_max is 'Наибольшая зарплата (середина вилки)';

-- Недели и требования считаются функциями по фактам
drop table if exists mart.profession_weeks;
drop table if exists mart.profession_requirements;

-- Показатели профессии. p_codes – нужные территории, null – все. Зарплаты – от 10 вакансий с зарплатой в группе
create or replace function mart.profession_period(p_from date, p_to date, p_profession text, p_codes text[] default null)
returns table (territory_code text, vacancies integer, required integer, salary_vacancies integer,
               salary_min float8, salary_median float8, salary_max float8,
               required_salary_median float8, base_salary_median float8)
language sql stable security definer set search_path = pg_catalog, pg_temp
as $$
    select g.code, g.n, g.required, g.salary_n,
           case when g.salary_n >= 10 then g.low end, case when g.salary_n >= 10 then g.median end,
           case when g.salary_n >= 10 then g.high end,
           case when g.required_n >= 10 then g.required_median end, case when g.base_n >= 10 then g.base_median end
      from (select a.code, count(*)::integer as n, count(*) filter (where f.requires_dpo or f.training)::integer as required,
                   count(f.salary)::integer as salary_n, min(f.salary)::float8 as low, max(f.salary)::float8 as high,
                   percentile_cont(0.5) within group (order by f.salary) as median,
                   count(f.salary) filter (where f.requires_dpo or f.training) as required_n,
                   percentile_cont(0.5) within group (order by f.salary) filter (where f.requires_dpo or f.training) as required_median,
                   count(f.salary) filter (where not (f.requires_dpo or f.training)) as base_n,
                   percentile_cont(0.5) within group (order by f.salary) filter (where not (f.requires_dpo or f.training)) as base_median
              from mart.profession_facts f
              cross join lateral (values (f.territory_code), (f.district_code), ('RU')) a (code)
             where f.profession = p_profession and f.creation_date between p_from and p_to
               and a.code is not null and (p_codes is null or a.code = any(p_codes))
             group by a.code having count(*) >= 10) g
$$;

-- Профессии территории по числу вакансий
create or replace function mart.profession_period_list(p_from date, p_to date, p_code text)
returns table (profession text, vacancies integer)
language sql stable security definer set search_path = pg_catalog, pg_temp
as $$
    select f.profession, count(*)::integer
      from mart.profession_facts f
     where f.creation_date between p_from and p_to
       and (p_code = 'RU' or f.territory_code = p_code or f.district_code = p_code)
     group by f.profession having count(*) >= 10
     order by 2 desc, 1
$$;

-- Новые вакансии по отрезкам в p_step дней. Отсчёт от конца периода, неполный первый отрезок отбрасывается
create or replace function mart.profession_period_dynamics(p_from date, p_to date, p_profession text, p_code text, p_step integer)
returns table (period_start date, period_end date, vacancies integer, required integer)
language sql stable security definer set search_path = pg_catalog, pg_temp
as $$
    with f as materialized (
        select (p_to - x.creation_date) / p_step as k, x.requires_dpo or x.training as required
          from mart.profession_facts x
         where x.profession = p_profession and x.creation_date between p_from and p_to
           and (p_code = 'RU' or x.territory_code = p_code or x.district_code = p_code))
    select p_to - (s.k + 1) * p_step + 1, p_to - s.k * p_step,
           count(f.k)::integer, count(*) filter (where f.required)::integer
      from generate_series(0, (p_to - p_from + 1) / p_step - 1) s (k)
      left join f on f.k = s.k
     where p_step > 0 and (select count(*) from f) >= 10
     group by s.k order by s.k desc
$$;

-- Виды требований профессии
create or replace function mart.profession_period_requirements(p_from date, p_to date, p_profession text, p_code text)
returns table (requirement text, vacancies integer)
language sql stable security definer set search_path = pg_catalog, pg_temp
as $$
    with f as materialized (
        select x.markers
          from mart.profession_facts x
         where x.profession = p_profession and x.creation_date between p_from and p_to
           and (p_code = 'RU' or x.territory_code = p_code or x.district_code = p_code))
    select m.marker, count(*)::integer
      from f cross join lateral unnest(f.markers) m (marker)
     where (select count(*) from f) >= 10
     group by 1 order by 2 desc, 1
$$;

-- Функции выполняются от роли загрузчика, а не владельца базы
alter function mart.profession_period(date, date, text, text[]) owner to dpo_etl;
alter function mart.profession_period_list(date, date, text) owner to dpo_etl;
alter function mart.profession_period_dynamics(date, date, text, text, integer) owner to dpo_etl;
alter function mart.profession_period_requirements(date, date, text, text) owner to dpo_etl;
revoke all on function mart.profession_period(date, date, text, text[]), mart.profession_period_list(date, date, text),
    mart.profession_period_dynamics(date, date, text, text, integer),
    mart.profession_period_requirements(date, date, text, text) from public;
grant execute on function mart.profession_period(date, date, text, text[]), mart.profession_period_list(date, date, text),
    mart.profession_period_dynamics(date, date, text, text, integer),
    mart.profession_period_requirements(date, date, text, text) to dpo_guest;
