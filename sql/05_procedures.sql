-- ДПО Аналитика. Хранимые процедуры.

-- Пересчёт витрин одной транзакцией, дашборды не видят частично пересчитанных витрин
create or replace procedure mart.refresh_all()
language plpgsql
as $$
declare
    v_started        timestamptz := clock_timestamp();
    v_training_year  integer;
    v_demand_to      date;
    v_demand_from    date;
    -- «Сегодня» по Москве, сервер работает в UTC
    v_today          date := ((now() at time zone 'UTC') + interval '3 hours')::date;
    v_collection_start date;
    v_min_cell       integer := 30;   -- ДПО-вакансий в паре субъект × раздел для оценки обеспеченности
    v_min_regions    integer := 5;    -- субъектов в разделе для медианы
    v_train_years    integer := 3;    -- лет 1-ПК и вакантных мест Росстата в обеспеченности с поправкой
    v_share_days     integer;         -- период доли вакансий с требованием ДПО в ней же
    v_share_from     date;
    v_min_group      integer := 10;   -- вакансий в каждой группе профессии
    v_last_complete  date;
    v_market_from    date;
    v_last_seen      timestamptz;
begin
    perform pg_advisory_xact_lock(hashtext('mart.refresh'));
    perform set_config('work_mem', '64MB', true);  -- до конца транзакции

    delete from mart.dim_territory;
    insert into mart.dim_territory (code, name, kind, federal_district_code, federal_district_name)
    select t.code, t.name, t.kind,
           case t.kind when 'region' then p.code when 'federal_district' then t.code end,
           case t.kind when 'region' then p.name when 'federal_district' then t.name end
      from core.territories t
      left join core.territories p on p.code = t.parent_code;

    delete from mart.dim_okved;
    insert into mart.dim_okved (row_no, okved_section, name)
    select r.row_no, chr(ascii('A') + r.row_no - 2), r.name
      from core.form_rows r
     where r.section_code = '2.3.1' and r.row_no between 2 and 22
       and r.version_id = (select version_id from core.form_submissions order by year desc, version_id desc limit 1);

    -- Начало непрерывного наблюдения – дата первого полного среза
    select ((min(first_seen_at) at time zone 'UTC') + interval '3 hours')::date, max(last_seen_at)
      into v_collection_start, v_last_seen from core.vacancies;

    -- Действующие вакансии читаются один раз, витрины спроса считаются по временной таблице.
    -- training – профобучение без вакансий, где требуется и ДПО. kind пуст, если субъект не указан
    drop table if exists tmp_effective;
    create temp table tmp_effective on commit drop as
    select v.creation_date, v.territory_code, t.parent_code, t.kind, s.okved_row_no, v.employer_inn, v.requires_dpo,
           v.requires_training and not v.requires_dpo as training, v.dpo_markers, v.training_markers,
           coalesce(v.work_places, 1) as work_places, v.reposted_from is not null as reposted,
           nullif(nullif(v.typical_position, 'Ничего не выбрано'), '') as typical, v.job_name,
           coalesce((v.salary_min + v.salary_max) / 2.0, v.salary_min, v.salary_max) as salary
      from core.vacancies_effective v
      left join core.territories t on t.code = v.territory_code
      left join core.specialisation_okved s on s.specialisation = v.specialisation
     where v.creation_date between date '2015-01-01' and v_today;
    analyze tmp_effective;

    -- Новые вакансии по дате публикации
    delete from mart.vacancy_daily;
    insert into mart.vacancy_daily (day, territory_code, federal_district_code, new_vacancies, new_dpo_vacancies,
                                    new_work_places, new_dpo_work_places, new_training_vacancies, new_reposts, new_dpo_reposts)
    select creation_date, territory_code, parent_code,
           count(*),
           count(*) filter (where requires_dpo),
           coalesce(sum(work_places), 0),
           coalesce(sum(work_places) filter (where requires_dpo), 0),
           count(*) filter (where training),
           count(*) filter (where reposted),
           count(*) filter (where reposted and requires_dpo)
      from tmp_effective
     where kind is not null
     group by creation_date, territory_code, parent_code;

    -- День полон, если вакансии получены после 14:00 МСК следующего дня (как в forecast/service.py)
    v_last_complete := least(((v_last_seen at time zone 'UTC') + interval '3 hours' - interval '14 hours')::date - 1,
                             (select max(day) from mart.vacancy_daily));
    v_demand_to := (select max(creation_date) from tmp_effective);
    v_demand_from := v_demand_to - 364;

    -- Профессия вакансии без типовой должности – её заголовок в общем виде. Каждый заголовок разбирается один раз
    drop table if exists tmp_professions;
    create temp table tmp_professions on commit drop as
    select job_name, mart.profession_name(job_name) as name
      from (select distinct job_name from tmp_effective
             where typical is null and job_name is not null
               and (requires_dpo or training or creation_date >= least(v_demand_from, v_last_complete - 364))) d;
    analyze tmp_professions;

    -- Поправка на смещение выжившего для дней до начала непрерывного наблюдения (core.vacancy_survival)
    update mart.vacancy_daily d
       set new_dpo_vacancies_adj = round(d.new_dpo_vacancies / greatest(s.survival, 0.02), 2),
           new_vacancies_adj = round(d.new_vacancies / greatest(s.survival, 0.02), 2)
      from core.vacancy_survival s
     where s.age_days = least(v_collection_start - d.day, (select max(age_days) from core.vacancy_survival))
       and d.day < v_collection_start;
    update mart.vacancy_daily
       set new_dpo_vacancies_adj = new_dpo_vacancies, new_vacancies_adj = new_vacancies
     where new_dpo_vacancies_adj is null;

    delete from mart.vacancy_monthly_okved;
    insert into mart.vacancy_monthly_okved (month, territory_code, okved_row_no, vacancies, dpo_vacancies, training_vacancies)
    select date_trunc('month', creation_date)::date, territory_code, coalesce(okved_row_no, 0),
           count(*), count(*) filter (where requires_dpo), count(*) filter (where training)
      from tmp_effective
     where territory_code is not null
     group by 1, 2, 3;

    -- Спрос по видам требований и профессиям
    delete from mart.demand_requirements;
    insert into mart.demand_requirements (day, territory_code, federal_district_code, feature, requirement, vacancies)
    select v.creation_date, v.territory_code, v.parent_code, f.feature, f.marker, count(*)
      from tmp_effective v
      cross join lateral (
            select 'dpo' as feature, m as marker from unnest(v.dpo_markers) m
             where v.requires_dpo and (m <> 'медицинская_должность' or cardinality(v.dpo_markers) = 1)
            union all
            select 'training', m from unnest(v.training_markers) m where v.training) f
     where v.kind is not null and (v.requires_dpo or v.training)
     group by 1, 2, 3, 4, 5;

    delete from mart.demand_professions;
    insert into mart.demand_professions (day, territory_code, federal_district_code, feature, profession, vacancies)
    select v.creation_date, v.territory_code, v.parent_code, case when v.requires_dpo then 'dpo' else 'training' end,
           coalesce(v.typical, n.name, 'Не указана'), count(*)
      from tmp_effective v
      left join tmp_professions n on v.typical is null and n.job_name = v.job_name
     where v.kind is not null and (v.requires_dpo or v.training)
     group by 1, 2, 3, 4, 5;

    -- Обучение по разделам ОКВЭД, графа 3 – программы, графа 4 – обучено
    delete from mart.training_okved;
    insert into mart.training_okved (year, territory_code, okved_row_no, program_type, programs, trained)
    select f.year, f.territory_code, f.row_no,
           case f.section_code when '2.3.1' then 'ПК' else 'ПП' end,
           coalesce(max(f.value) filter (where f.col_no = 3), 0),
           coalesce(max(f.value) filter (where f.col_no = 4), 0)
      from core.form_1pk_values_effective f
     where f.section_code in ('2.3.1', '2.3.2') and f.row_no between 2 and 22 and f.col_no in (3, 4)
     group by f.year, f.territory_code, f.row_no, f.section_code;

    -- Доли обучения (последний год 1-ПК) и спроса (365 дней) по разделам ОКВЭД
    select max(year) into v_training_year from mart.training_okved;

    delete from mart.alignment_okved;
    delete from mart.alignment_index;
    delete from mart.training_coverage;
    delete from mart.training_coverage_adj;
    if v_training_year is not null and v_demand_to is not null then
        with training as (
            select territory_code, okved_row_no, sum(trained) as trained
              from mart.training_okved where year = v_training_year
             group by territory_code, okved_row_no),
        demand_region as (
            select territory_code, okved_row_no, count(*) as dpo_vacancies
              from tmp_effective
             where requires_dpo and okved_row_no is not null and territory_code is not null
               and creation_date between v_demand_from and v_demand_to
             group by territory_code, okved_row_no),
        demand as (
            select territory_code, okved_row_no, dpo_vacancies from demand_region
            union all
            select t.parent_code, d.okved_row_no, sum(d.dpo_vacancies)
              from demand_region d join core.territories t on t.code = d.territory_code
             where t.kind = 'region' and t.parent_code is not null
             group by t.parent_code, d.okved_row_no
            union all
            select 'RU', okved_row_no, sum(dpo_vacancies) from demand_region group by okved_row_no),
        grid as (
            select t.territory_code, o.row_no as okved_row_no
              from (select distinct territory_code from training) t cross join mart.dim_okved o),
        joined as (
            select g.territory_code, g.okved_row_no,
                   coalesce(tr.trained, 0) as trained, coalesce(d.dpo_vacancies, 0)::integer as dpo_vacancies
              from grid g
              left join training tr using (territory_code, okved_row_no)
              left join demand d using (territory_code, okved_row_no))
        insert into mart.alignment_okved (territory_code, okved_row_no, training_year, demand_from, demand_to,
                                          trained, training_share, dpo_vacancies, demand_share, gap)
        select territory_code, okved_row_no, v_training_year, v_demand_from, v_demand_to,
               trained, trained / nullif(sum(trained) over w, 0),
               dpo_vacancies, dpo_vacancies::numeric / nullif(sum(dpo_vacancies) over w, 0),
               dpo_vacancies::numeric / nullif(sum(dpo_vacancies) over w, 0) - trained / nullif(sum(trained) over w, 0)
          from joined
        window w as (partition by territory_code);

        insert into mart.alignment_index (territory_code, training_year, demand_from, demand_to, trained_total,
                                          dpo_vacancies_total, mismatch_index, top_deficit_okved)
        select a.territory_code, v_training_year, v_demand_from, v_demand_to, sum(a.trained), sum(a.dpo_vacancies),
               case when sum(a.trained) > 0 and sum(a.dpo_vacancies) > 0
                    then round(0.5 * sum(abs(a.gap)), 4) end,
               (array_agg(a.okved_row_no order by a.gap desc nulls last))[1]
          from mart.alignment_okved a
         group by a.territory_code;

        -- В рейтинге только субъекты с достаточным спросом, иначе доли неустойчивы
        update mart.alignment_index i set rank_in_regions = r.rn
          from (select territory_code, rank() over (order by mismatch_index) as rn
                  from mart.alignment_index i2
                  join core.territories t on t.code = i2.territory_code
                 where t.kind = 'region' and mismatch_index is not null and dpo_vacancies_total >= 100) r
         where r.territory_code = i.territory_code;

        -- Обеспеченность – обученных на ДПО-вакансию относительно медианы субъектов в разделе ОКВЭД.
        -- Субъекты без данных 1-ПК не участвуют
        with demand as (
            select territory_code, okved_row_no, count(*) as d
              from tmp_effective
             where requires_dpo and okved_row_no is not null and territory_code is not null
               and creation_date between v_demand_from and v_demand_to
             group by 1, 2),
        training as (
            select territory_code, okved_row_no, sum(trained) as t
              from mart.training_okved where year = v_training_year group by 1, 2),
        regions as (
            select d.territory_code, t0.parent_code, d.okved_row_no, d.d, coalesce(tr.t, 0) as t
              from demand d
              join core.territories t0 on t0.code = d.territory_code and t0.kind = 'region'
              left join training tr using (territory_code, okved_row_no)
             where exists (select 1 from training x where x.territory_code = d.territory_code)),
        districts as (
            select parent_code as territory_code, okved_row_no, sum(d) as d, sum(t) as t
              from regions where parent_code is not null group by 1, 2),
        cells as (
            select territory_code, 'region' as kind, okved_row_no, d, t from regions where d >= v_min_cell
            union all
            select territory_code, 'federal_district', okved_row_no, d, t from districts where d >= v_min_cell),
        base as (
            select okved_row_no, percentile_cont(0.5) within group (order by t / d) as b, count(*) as n
              from cells where kind = 'region' group by 1)
        insert into mart.training_coverage (territory_code, kind, okved_row_no, training_year, demand_from, demand_to, trained,
                                            dpo_vacancies, trained_per_vacancy, base_per_vacancy, log2_ratio, regions_in_section)
        select c.territory_code, c.kind, c.okved_row_no, v_training_year, v_demand_from, v_demand_to, c.t, c.d,
               round(c.t / c.d, 4), round(b.b::numeric, 4),
               case when c.t > 0 and b.b > 0 then round((ln(c.t / c.d / b.b::numeric) / ln(2))::numeric, 4) end,
               b.n
          from cells c join base b using (okved_row_no)
         where b.n >= v_min_regions;

        update mart.training_coverage c set rank_in_section = r.rn
          from (select territory_code, okved_row_no,
                       rank() over (partition by okved_row_no order by trained_per_vacancy desc) as rn
                  from mart.training_coverage where kind = 'region') r
         where r.territory_code = c.territory_code and r.okved_row_no = c.okved_row_no;
    end if;

    -- Обеспеченность с поправкой на охват портала. Спрос = вакантные места Росстата × доля ДПО среди вакансий портала,
    -- поэтому охват субъекта порталом сокращается. Обучение и вакантные места – средние за одни и те же годы.
    -- Доля берётся за полные недели ежедневного сбора (от 4 до 52), более ранние вакансии восстановлены из среза и неполны
    v_share_days := least(364, greatest(28, (v_last_complete - v_collection_start + 1) / 7 * 7));
    v_share_from := v_last_complete - v_share_days + 1;
    if v_training_year is not null and v_last_complete is not null then
        with years as materialized (
            select t.territory_code, t.okved_row_no, t.year, t.trained as t, j.v
              from (select territory_code, okved_row_no, year, sum(trained) as trained from mart.training_okved
                     where year > v_training_year - v_train_years group by 1, 2, 3) t
              join (select territory_code, okved_row_no, extract(year from period)::integer as year, avg(required_workers) as v
                      from core.vacant_jobs group by 1, 2, 3) j using (territory_code, okved_row_no, year)),
        annual as (
            select territory_code, okved_row_no, min(year) as year_from, max(year) as year_to, count(*) as n, avg(t) as t, avg(v) as v
              from years group by 1, 2 having avg(v) > 0),
        employers as materialized (
            select territory_code, okved_row_no, coalesce(employer_inn, '') as employer,
                   count(*) as p, count(*) filter (where requires_dpo) as d
              from tmp_effective
             where okved_row_no is not null and territory_code is not null
               and creation_date between v_share_from and v_last_complete
             group by 1, 2, 3),
        portal as (
            select territory_code, okved_row_no, sum(p) as p, sum(d) as d, count(*) as m from employers group by 1, 2),
        cells as materialized (
            select c.territory_code, c.okved_row_no, a.year_from, a.year_to, a.n, a.t, a.v, c.p, c.d, c.m, a.v * c.d / c.p as demand
              from portal c
              join core.territories t0 on t0.code = c.territory_code and t0.kind = 'region'
              join annual a using (territory_code, okved_row_no)
             where c.d >= v_min_cell),
        base as (
            select okved_row_no, percentile_cont(0.5) within group (order by t / demand) as b, count(*) as regions
              from cells group by 1 having count(*) >= v_min_regions),
        -- Обе ошибки – в единицах log2. Отношение обучения к вакантным местам колеблется между годами,
        -- доля ДПО – между работодателями
        ratio as (
            select c.territory_code, c.okved_row_no, sqrt(sum((y.t - c.t / c.v * y.v) ^ 2) / (c.n - 1) / c.n) / c.t / ln(2) as e
              from cells c join years y using (territory_code, okved_row_no)
             where c.t > 0 and c.n > 1 group by c.territory_code, c.okved_row_no, c.t, c.v, c.n),
        share as (
            select c.territory_code, c.okved_row_no, sqrt(sum((e.d - c.d / c.p * e.p) ^ 2) * c.m / (c.m - 1)) / c.d / ln(2) as e
              from cells c join employers e using (territory_code, okved_row_no)
             where c.m > 1 group by c.territory_code, c.okved_row_no, c.p, c.d, c.m),
        valued as materialized (
            select c.*, b.b, b.regions, case when c.t > 0 and b.b > 0 then (ln(c.t / c.demand / b.b::numeric) / ln(2))::float8 end as y,
                   r.e::float8 as ratio_error, s.e::float8 as share_error
              from cells c join base b using (okved_row_no)
              left join ratio r using (territory_code, okved_row_no)
              left join share s using (territory_code, okved_row_no)),
        -- Ошибка медианы: разброс числа субъектов ниже неё, делённый на плотность вблизи неё
        median as (
            select okved_row_no, sqrt(sum(f * (1 - f))) / nullif(sum(g), 0) as e
              from (select okved_row_no, (1 + erf(-y / s / sqrt(2))) / 2 as f, exp(-least((y / s) ^ 2, 1000) / 2) / s / sqrt(2 * pi()) as g
                      from (select okved_row_no, y, sqrt(ratio_error ^ 2 + share_error ^ 2) as s from valued) x
                     where y is not null and s > 0) z
             group by 1),
        tested as (
            select v.*, m.e as base_error, sqrt(v.ratio_error ^ 2 + v.share_error ^ 2 + m.e ^ 2) as se,
                   (v.ratio_error ^ 2 + v.share_error ^ 2 + m.e ^ 2) ^ 2
                       / nullif(v.ratio_error ^ 4 / (v.n - 1) + v.share_error ^ 4 / (v.m - 1), 0) as df
              from valued v left join median m using (okved_row_no)),
        measured as (
            select *, mart.student_p(y / nullif(se, 0), df) as p_value, mart.student_critical(0.05, df) * se as half from tested),
        ranked as (
            select *, p_value * count(p_value) over (partition by okved_row_no)
                          / rank() over (partition by okved_row_no order by p_value) as step
              from measured)
        insert into mart.training_coverage_adj (territory_code, okved_row_no, training_from, training_to, demand_from, demand_to,
                                                trained_avg, vacancies, dpo_vacancies, employers, vacant_jobs, demand_estimate,
                                                trained_per_demand, base_per_demand, log2_ratio, ratio_error, share_error,
                                                base_error, std_error, error_df, log2_low, log2_high, p_value, p_adjusted,
                                                regions_in_section, rank_in_section)
        select territory_code, okved_row_no, year_from, year_to, v_share_from, v_last_complete,
               round(t, 1), p, d, m, round(v, 1), round(demand, 1), round(t / demand, 4), round(b::numeric, 4), round(y::numeric, 4),
               round(ratio_error::numeric, 4), round(share_error::numeric, 4), round(base_error::numeric, 4), round(se::numeric, 4),
               round(df::numeric, 1), round((y - half)::numeric, 4), round((y + half)::numeric, 4),
               p_value::numeric, case when p_value is not null then least(1, min(step) over (partition by okved_row_no order by p_value desc))::numeric end,
               regions, rank() over (partition by okved_row_no order by t / demand desc)
          from ranked;

        -- Проверка: доля вакансий с требованием ДПО за год, вместе с вакансиями, восстановленными из среза
        if v_share_days < 364 then
            with portal as (
                select territory_code, okved_row_no, count(*) as p, count(*) filter (where requires_dpo) as d
                  from tmp_effective
                 where okved_row_no is not null and creation_date between v_last_complete - 364 and v_last_complete
                 group by 1, 2),
            cells as (
                select a.territory_code, a.okved_row_no, p.d, a.trained_avg / (a.vacant_jobs * p.d / p.p) as q
                  from mart.training_coverage_adj a join portal p using (territory_code, okved_row_no)
                 where a.trained_avg > 0 and a.vacant_jobs > 0),
            base as (
                select okved_row_no, percentile_cont(0.5) within group (order by q) as b from cells group by 1)
            update mart.training_coverage_adj a
               set check_from = v_last_complete - 364, check_to = v_last_complete, check_dpo_vacancies = c.d,
                   check_log2 = round((ln(c.q / b.b::numeric) / ln(2))::numeric, 4)
              from cells c join base b using (okved_row_no)
             where a.territory_code = c.territory_code and a.okved_row_no = c.okved_row_no;
        end if;
    end if;

    delete from mart.data_status;
    insert into mart.data_status (refreshed_at, vacancies_last_seen_at, vacancies_last_complete_day, training_year,
                                  demand_from, demand_to, collection_start_day, coverage_min_vacancies)
    values (now(), v_last_seen, v_last_complete, v_training_year, v_demand_from, v_demand_to, v_collection_start, v_min_cell);

    -- Надбавка за ДПО внутри профессии против вакансий без требований обучения.
    -- Зарплата – середина вилки, значения вне 10 тыс. – 1 млн руб. отбрасываются
    delete from mart.salary_premium;
    if v_demand_to is not null then
        with cleaned as (
            select v.territory_code, v.parent_code as fd, coalesce(v.typical, n.name) as profession, v.requires_dpo, v.salary
              from tmp_effective v
              left join tmp_professions n on v.typical is null and n.job_name = v.job_name
             where v.kind is not null and v.creation_date between v_demand_from and v_demand_to and not v.training
               and v.salary between 10000 and 1000000 and coalesce(v.typical, n.name) is not null),
        agg as (
            select case when grouping(territory_code) = 0 then territory_code
                        when grouping(fd) = 0 then fd else 'RU' end as territory_code,
                   case when grouping(territory_code) = 0 then fd end as federal_district_code,
                   profession,
                   count(*) filter (where requires_dpo) as n_dpo,
                   count(*) filter (where not requires_dpo) as n_base,
                   percentile_cont(0.5) within group (order by salary) filter (where requires_dpo) as med_dpo,
                   percentile_cont(0.5) within group (order by salary) filter (where not requires_dpo) as med_base
              from cleaned
             group by grouping sets ((profession), (fd, profession), (territory_code, fd, profession)))
        insert into mart.salary_premium (territory_code, federal_district_code, profession, days, vacancies_dpo,
                                         vacancies_base, median_dpo, median_base, premium)
        select territory_code, federal_district_code, profession, 365, n_dpo, n_base,
               round(med_dpo::numeric), round(med_base::numeric), round((med_dpo / med_base - 1)::numeric, 4)
          from agg
         where territory_code is not null and n_dpo >= v_min_group and n_base >= v_min_group and med_base > 0;
    end if;

    -- Аномалии спроса – факт вне интервала самого позднего прогноза, для которого день был будущим.
    -- Выходные отмечены: в сигналы они не попадают, вакансий почти нет и отклонение в несколько штук ничего не значит
    delete from mart.demand_anomalies;
    if v_last_complete is not null then
        with days as (
            select d.day, d.territory_code, d.federal_district_code, d.new_dpo_vacancies as actual,
                   coalesce(c.is_workday, extract(isodow from d.day) < 6) as is_workday
              from mart.vacancy_daily d
              left join core.calendar_days c on c.day = d.day
             where d.day between v_last_complete - 89 and v_last_complete),
        actual as (
            select day, territory_code, federal_district_code, actual, is_workday from days
            union all
            select day, federal_district_code, null, sum(actual), bool_and(is_workday) from days
             where federal_district_code is not null group by 1, 2
            union all
            select day, 'RU', null, sum(actual), bool_and(is_workday) from days group by 1),
        picked as (
            select distinct on (v.territory_code, v.day)
                   v.territory_code, v.day, v.yhat, v.yhat_lower, v.yhat_upper, v.forecast_run_id
              from mart.forecast_values v
              join meta.forecast_runs r on r.id = v.forecast_run_id
             where v.is_selected and r.status = 'success' and r.target = 'new_dpo_vacancies'
               and v.day between v_last_complete - 89 and v_last_complete and r.last_actual_day < v.day
             order by v.territory_code, v.day, r.last_actual_day desc, r.id desc)
        insert into mart.demand_anomalies (day, territory_code, federal_district_code, actual, yhat, yhat_lower,
                                           yhat_upper, deviation, direction, forecast_run_id, is_workday)
        select a.day, a.territory_code, a.federal_district_code, a.actual, p.yhat, p.yhat_lower, p.yhat_upper,
               case when p.yhat > 0 then round(((a.actual - p.yhat) / p.yhat)::numeric, 4) end,
               case when p.yhat_upper is not null and a.actual > p.yhat_upper then 'above'
                    when p.yhat_lower is not null and a.actual < p.yhat_lower then 'below' end,
               p.forecast_run_id, a.is_workday
          from actual a
          join picked p on p.territory_code = a.territory_code and p.day = a.day;
    end if;

    -- Рынок труда по профессиям для гостевого доступа. Только период ежедневного сбора, более ранние вакансии неполны
    delete from mart.profession_market;
    delete from mart.profession_facts;
    if v_last_complete is not null then
        v_market_from := greatest(v_last_complete - 364, least(v_collection_start, v_last_complete - 27));
        update mart.data_status set market_from = v_market_from, market_to = v_last_complete;
        insert into mart.profession_facts (territory_code, district_code, profession, creation_date, requires_dpo, training, salary, markers)
        select v.territory_code, v.parent_code, coalesce(v.typical, n.name), v.creation_date, v.requires_dpo, v.training,
               case when v.salary between 10000 and 1000000 then v.salary end,
               coalesce(case when v.requires_dpo and cardinality(v.dpo_markers) > 1 then array_remove(v.dpo_markers, 'медицинская_должность')
                             when v.requires_dpo then v.dpo_markers
                             when v.training then v.training_markers end, '{}')
          from tmp_effective v
          left join tmp_professions n on v.typical is null and n.job_name = v.job_name
         where v.kind = 'region' and v.creation_date between v_market_from and v_last_complete
           and coalesce(v.typical, n.name) is not null;

        insert into mart.profession_market (territory_code, profession, vacancies, required, dpo, training, salary_vacancies,
                                            salary_min, salary_p25, salary_median, salary_p75, salary_max,
                                            required_salary_vacancies, required_salary_median, base_salary_vacancies, base_salary_median)
        select code, profession, n, required, dpo, training, salary_n,
               round(low), round(q[1]::numeric), round(q[2]::numeric), round(q[3]::numeric), round(high),
               required_n, round(required_median::numeric), base_n, round(base_median::numeric)
          from (select a.code, f.profession, count(*) as n, count(*) filter (where f.requires_dpo or f.training) as required,
                       count(*) filter (where f.requires_dpo) as dpo, count(*) filter (where f.training) as training,
                       count(f.salary) as salary_n, min(f.salary) as low, max(f.salary) as high,
                       percentile_cont(array[0.25, 0.5, 0.75]) within group (order by f.salary) as q,
                       count(f.salary) filter (where f.requires_dpo or f.training) as required_n,
                       percentile_cont(0.5) within group (order by f.salary) filter (where f.requires_dpo or f.training) as required_median,
                       count(f.salary) filter (where not (f.requires_dpo or f.training)) as base_n,
                       percentile_cont(0.5) within group (order by f.salary) filter (where not (f.requires_dpo or f.training)) as base_median
                  from mart.profession_facts f
                  cross join lateral (values (f.territory_code), (f.district_code), ('RU')) a (code)
                 where a.code is not null
                 group by 1, 2 having count(*) >= v_min_group) g;
    end if;

    -- Витрины 1-ПК пересчитываются, только если изменились исходные данные
    call mart.refresh_pk();

    call mart.refresh_reference();

    insert into meta.mart_refreshes (started_at, finished_at, duration_ms)
    values (v_started, clock_timestamp(), (extract(epoch from (clock_timestamp() - v_started)) * 1000)::integer);
end;
$$;

revoke all on procedure mart.refresh_all() from public;

-- Лёгкие витрины: ставка, рынок труда, источники, итоги проверок. Их хватает после загрузки, которая не изменила
-- ни вакансии, ни своды 1-ПК
create or replace procedure mart.refresh_reference()
language plpgsql
as $$
declare
    v_today date := ((now() at time zone 'UTC') + interval '3 hours')::date;
begin
    perform pg_advisory_xact_lock(hashtext('mart.refresh'));

    delete from mart.key_rate_daily;
    insert into mart.key_rate_daily (day, rate, is_change_day)
    select d::date, k.rate, coalesce(k.rate is distinct from lag(k.rate) over (order by d), false)
      from generate_series((select min(rate_date) from core.key_rate), v_today, interval '1 day') d
      cross join lateral (select rate from core.key_rate where rate_date <= d::date order by rate_date desc limit 1) k;

    delete from mart.labour_monthly;
    insert into mart.labour_monthly (indicator_code, indicator_name, unit, territory_code, territory_name, kind, period, value)
    select v.indicator_code, i.name, i.unit, v.territory_code, t.name, t.kind, v.period, v.value
      from core.labour_values v
      join core.labour_indicators i on i.code = v.indicator_code
      join core.territories t on t.code = v.territory_code;

    call mart.refresh_ops();

    delete from mart.quality_summary;
    insert into mart.quality_summary (rule_code, rule_name, check_type, severity, status, checked_count, failed_count,
                                      failed_share, checked_at, open_quarantine)
    select q.code, q.name, q.check_type, q.severity, r.status, r.checked_count, r.failed_count,
           round(r.failed_count::numeric / nullif(r.checked_count, 0), 6), r.checked_at,
           (select count(*) from meta.quarantine z where z.rule_code = q.code and z.status in ('new', 'in_review'))
      from meta.quality_rules q
      join lateral (select * from meta.quality_results x where x.rule_code = q.code order by x.checked_at desc, x.id desc limit 1) r on true
     where q.is_enabled;  -- последний итог отключённого правила уже не действует
end;
$$;

revoke all on procedure mart.refresh_reference() from public;

-- Операционные витрины. Пересчитываются и после неуспешной загрузки, чтобы сбой был виден сразу
create or replace procedure mart.refresh_ops()
language plpgsql
as $$
begin
    -- Пересчёты витрин не должны пересекаться
    perform pg_advisory_xact_lock(hashtext('mart.refresh'));
    delete from mart.source_health;
    insert into mart.source_health (source_code, source_name, is_enabled, watermark, last_run_status, last_run_at,
                                    last_success_at, hours_since_success, runs_30d, failed_30d, success_share_30d,
                                    received_30d, rejected_30d, rejected_share_30d, avg_duration_sec_30d)
    select s.code, s.name, s.is_enabled, w.value, last.status, last.queued_at, ok.finished_at,
           round(extract(epoch from (now() - ok.finished_at)) / 3600, 1),
           coalesce(m.runs, 0), coalesce(m.failed, 0),
           round(m.succeeded::numeric / nullif(m.finished, 0), 4),
           coalesce(m.received, 0), coalesce(m.rejected, 0),
           round(m.rejected::numeric / nullif(m.received, 0), 6),
           round(m.avg_duration, 1)
      from meta.sources s
      left join meta.watermarks w on w.source_code = s.code
      left join lateral (select status, queued_at from meta.load_runs r where r.source_code = s.code
                          order by queued_at desc limit 1) last on true
      left join lateral (select finished_at from meta.load_runs r where r.source_code = s.code
                            and status in ('success', 'partial') order by finished_at desc limit 1) ok on true
      left join lateral (
            select count(*) as runs,
                   count(*) filter (where status = 'failed') as failed,
                   count(*) filter (where status in ('success', 'partial')) as succeeded,
                   count(*) filter (where status in ('success', 'partial', 'failed')) as finished,
                   sum(records_received) as received, sum(records_rejected) as rejected,
                   avg(extract(epoch from (finished_at - started_at))) filter (where status in ('success', 'partial')) as avg_duration
              from meta.load_runs r
             -- Те же 30 дней по Москве, что в загрузках по дням, иначе у источника записей больше, чем у всех вместе
             where r.source_code = s.code
               and ((r.queued_at at time zone 'UTC') + interval '3 hours')::date
                   > ((now() at time zone 'UTC') + interval '3 hours')::date - 30) m on true;

    delete from mart.load_runs_daily;
    insert into mart.load_runs_daily (day, source_code, runs, failed, cancelled, received, rejected, total_duration_sec)
    -- Москва фиксированным смещением, в сборке PostgreSQL нет базы часовых поясов
    select ((queued_at at time zone 'UTC') + interval '3 hours')::date, source_code, count(*),
           count(*) filter (where status = 'failed'), count(*) filter (where status = 'cancelled'),
           sum(records_received), sum(records_rejected),
           -- Без отменённых: если компьютер спал во время загрузки, до отмены проходят сутки
           coalesce(sum(extract(epoch from (finished_at - started_at))) filter (where status <> 'cancelled'), 0)
      from meta.load_runs
     where status not in ('queued', 'running')
     group by 1, 2;
end;
$$;

revoke all on procedure mart.refresh_ops() from public;

-- Проверки качества после каждой загрузки и по запросу методиста.
-- SECURITY DEFINER, чтобы методист не писал в карантин напрямую. Нарушения идут в карантин,
-- неподтверждённые открытые случаи получают статус «устранено»
create or replace procedure meta.run_quality_checks(p_load_run_id bigint default null, p_user_id bigint default null)
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_run      bigint;
    v_today    date := ((now() at time zone 'UTC') + interval '3 hours')::date;
    v_checked  bigint;
    v_failed   bigint;
    v_measured numeric;
    v_details  jsonb;
    v_params   jsonb;
    v_cutoff   date;
    v_year     integer;
    v_new      integer;
    v_resolved integer;
    r          record;
    -- Область проверок задаёт загрузка: vacancies, pk, light или all. Актуальность, ставка и рынок труда проверяются всегда,
    -- итоги остальных правил остаются от прошлой проверки, их данные не менялись
    v_scope    text := coalesce(nullif(current_setting('dpo.quality_scope', true), ''), 'all');
    v_vac      boolean := v_scope in ('all', 'vacancies');
    v_pk       boolean := v_scope in ('all', 'pk');
begin
    perform set_config('work_mem', '64MB', true);  -- до конца транзакции
    insert into meta.quality_runs (load_run_id, started_by) values (p_load_run_id, p_user_id) returning id into v_run;

    create temp table if not exists tmp_q_viol (
        rule_code text, object_table text, record_key jsonb, record_hash text, snapshot jsonb, problem text, deviation numeric
    ) on commit drop;
    truncate tmp_q_viol;

    -- Полнота
    if exists (select 1 from meta.quality_rules where code = 'vac_region_missing' and is_enabled and v_vac) then
        insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem)
        select 'vac_region_missing', 'core.vacancies', jsonb_build_object('vacancy_id', v.vacancy_id),
               jsonb_build_object('vacancy_id', v.vacancy_id, 'job_name', v.job_name, 'employer_name', v.employer_name,
                                  'creation_date', v.creation_date, 'vacancy_url', v.vacancy_url),
               'Не указан регион вакансии'
          from core.vacancies v
          join stg.trudvsem_vacancies s on s.vacancy_id = v.vacancy_id and s.date_modify = v.date_modify
         where s.region_code_raw is null;
        get diagnostics v_failed = row_count;
        select count(*) into v_checked from core.vacancies;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed, round(v_failed::numeric / nullif(v_checked, 0), 6)
          from meta.quality_rules where code = 'vac_region_missing';
    end if;

    if exists (select 1 from meta.quality_rules where code = 'vac_creation_date_missing' and is_enabled and v_vac) then
        insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem)
        select 'vac_creation_date_missing', 'core.vacancies', jsonb_build_object('vacancy_id', vacancy_id),
               jsonb_build_object('vacancy_id', vacancy_id, 'job_name', job_name, 'territory_code', territory_code, 'vacancy_url', vacancy_url),
               'Не указана дата публикации'
          from core.vacancies where creation_date is null;
        get diagnostics v_failed = row_count;
        select count(*) into v_checked from core.vacancies;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed, round(v_failed::numeric / nullif(v_checked, 0), 6)
          from meta.quality_rules where code = 'vac_creation_date_missing';
    end if;

    select params into v_params from meta.quality_rules where code = 'pk_regions_complete' and is_enabled;
    if found then
        select max(year) into v_year from core.form_submissions;
        if v_year is null then
            insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, details)
            values (v_run, 'pk_regions_complete', 'skipped', 0, 0, '{"reason": "своды 1-ПК не загружены"}');
        else
            select count(*) into v_checked
              from core.form_submissions s join core.territories t on t.code = s.territory_code
             where s.year = v_year and t.kind = 'region';
            v_failed := greatest((v_params ->> 'expected_regions')::integer - v_checked, 0);
            insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value, details)
            select v_run, code, meta.quality_status(v_failed, severity), (v_params ->> 'expected_regions')::integer, v_failed, v_checked,
                   jsonb_build_object('year', v_year, 'loaded_regions', v_checked)
              from meta.quality_rules where code = 'pk_regions_complete';
        end if;
    end if;

    -- Уникальность, повторные публикации. Записываются только изменившиеся строки: полная перезапись занимала
    -- большую часть проверки и раздувала таблицу
    if exists (select 1 from meta.quality_rules where code in ('vac_duplicates', 'vac_reposts') and is_enabled and v_vac) then
        -- Ждём окончания записи вакансий, иначе встречное обновление тех же строк даёт взаимную блокировку
        lock table core.vacancies in share row exclusive mode;
        drop table if exists tmp_vac_keys;
        create temp table tmp_vac_keys on commit drop as
        select vacancy_id, employer_inn, territory_code, creation_date, closed_at, duplicate_of, salary_min, salary_max,
               -- «Врач» и «ВРАЧ» – одна должность. lower() в локали C кириллицу не меняет
               mart.fold_case(address) as address, mart.fold_case(regexp_replace(coalesce(job_name, ''), '\s+', ' ', 'g')) as job_key
          from core.vacancies
         where employer_inn is not null and territory_code is not null and creation_date is not null;
        analyze tmp_vac_keys;
    end if;

    select params into v_params from meta.quality_rules where code = 'vac_duplicates' and is_enabled and v_vac;
    if found then
        drop table if exists tmp_vac_duplicates;
        create temp table tmp_vac_duplicates on commit drop as
        select vacancy_id, first_id
          from (select vacancy_id, creation_date, first_value(vacancy_id) over w as first_id, first_value(creation_date) over w as first_date
                  from tmp_vac_keys where address is not null
                window w as (partition by employer_inn, job_key, territory_code, salary_min, salary_max, address
                             order by creation_date, vacancy_id)) o
         where first_id <> vacancy_id and creation_date - first_date <= (v_params ->> 'window_days')::integer;
        get diagnostics v_failed = row_count;
        analyze tmp_vac_duplicates;
        update core.vacancies v set duplicate_of = c.first_id
          from (select x.vacancy_id, d.first_id
                  from core.vacancies x left join tmp_vac_duplicates d on d.vacancy_id = x.vacancy_id
                 where x.duplicate_of is distinct from d.first_id) c
         where c.vacancy_id = v.vacancy_id;
        update tmp_vac_keys k set duplicate_of = c.first_id
          from (select x.vacancy_id, d.first_id
                  from tmp_vac_keys x left join tmp_vac_duplicates d on d.vacancy_id = x.vacancy_id
                 where x.duplicate_of is distinct from d.first_id) c
         where c.vacancy_id = k.vacancy_id;
        select count(*) into v_checked from core.vacancies where employer_inn is not null and address is not null;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value, details)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed,
               round(v_failed::numeric / nullif(v_checked, 0), 6),
               jsonb_build_object('note', 'Повторы исключены из витрин (core.vacancies.duplicate_of)',
                                  'not_compared', (select count(*) from core.vacancies where employer_inn is null or address is null))
          from meta.quality_rules where code = 'vac_duplicates';
    end if;

    -- Переразмещение – вакансия заменила закрытую вакансию того же работодателя на ту же должность в том же субъекте.
    -- Пересчитываются только недавние: у старых вакансий закрытия предшественников уже отмечены
    select params into v_params from meta.quality_rules where code = 'vac_reposts' and is_enabled and v_vac;
    if found then
        -- Первый расчёт и расчёт после смены правила – по всей истории
        v_cutoff := case when exists (select 1 from core.vacancies where reposted_from is not null) and not v_params ? 'recheck_all'
                         then v_today - (v_params ->> 'recheck_days')::integer else date '2010-01-01' end;
        -- Вакансии одной должности группируются по датам, иначе у крупных работодателей перебираются миллионы пар.
        -- Из предшественников с одной датой закрытия берётся опубликованный последним, затем с меньшим кодом:
        -- выбор не зависит от порядка строк, и повторная проверка ничего не переписывает
        drop table if exists tmp_vac_reposts;
        create temp table tmp_vac_reposts on commit drop as
        with previous as (
            select employer_inn, territory_code, job_key, closed_at, creation_date, min(vacancy_id) as vacancy_id
              from tmp_vac_keys where closed_at is not null group by 1, 2, 3, 4, 5),
        fresh as (
            select distinct employer_inn, territory_code, job_key, creation_date
              from tmp_vac_keys where creation_date >= v_cutoff and duplicate_of is null),
        pairs as (
            select distinct on (f.employer_inn, f.territory_code, f.job_key, f.creation_date)
                   f.employer_inn, f.territory_code, f.job_key, f.creation_date, p.vacancy_id as prev_id
              from fresh f
              join previous p on p.employer_inn = f.employer_inn and p.territory_code = f.territory_code and p.job_key = f.job_key
             where p.creation_date < f.creation_date
               and p.closed_at between f.creation_date - (v_params ->> 'closed_before_days')::integer
                                   and f.creation_date + (v_params ->> 'closed_after_days')::integer
             order by f.employer_inn, f.territory_code, f.job_key, f.creation_date, p.closed_at desc, p.creation_date desc, p.vacancy_id)
        select k.vacancy_id, p.prev_id
          from tmp_vac_keys k
          join pairs p on p.employer_inn = k.employer_inn and p.territory_code = k.territory_code and p.job_key = k.job_key
                      and p.creation_date = k.creation_date
         where k.duplicate_of is null;
        analyze tmp_vac_reposts;
        update core.vacancies v set reposted_from = c.prev_id
          from (select x.vacancy_id, n.prev_id
                  from core.vacancies x left join tmp_vac_reposts n on n.vacancy_id = x.vacancy_id
                 where x.creation_date >= v_cutoff and x.reposted_from is distinct from n.prev_id) c
         where c.vacancy_id = v.vacancy_id;
        select count(*), count(reposted_from) into v_checked, v_failed
          from core.vacancies where employer_inn is not null and duplicate_of is null;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value, details)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed,
               round(v_failed::numeric / nullif(v_checked, 0), 6),
               jsonb_build_object('note', 'Переразмещения остаются в витринах, в mart.vacancy_daily считаются отдельно')
          from meta.quality_rules where code = 'vac_reposts';
        update meta.quality_rules set params = params - 'recheck_all' where code = 'vac_reposts' and params ? 'recheck_all';
    end if;

    -- Допустимость значений
    if exists (select 1 from meta.quality_rules where code = 'vac_creation_date_valid' and is_enabled and v_vac) then
        insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem)
        select 'vac_creation_date_valid', 'core.vacancies', jsonb_build_object('vacancy_id', vacancy_id),
               jsonb_build_object('vacancy_id', vacancy_id, 'job_name', job_name, 'creation_date', creation_date, 'vacancy_url', vacancy_url),
               'Недопустимая дата публикации ' || creation_date
          from core.vacancies where creation_date < date '2010-01-01' or creation_date > v_today + 1;
        get diagnostics v_failed = row_count;
        select count(*) into v_checked from core.vacancies where creation_date is not null;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed
          from meta.quality_rules where code = 'vac_creation_date_valid';
    end if;

    select params into v_params from meta.quality_rules where code = 'vac_source_type_valid' and is_enabled and v_vac;
    if found then
        select count(*), count(*) filter (where source_type is null or not (source_type = any (array(select jsonb_array_elements_text(v_params -> 'allowed')))))
          into v_checked, v_failed from core.vacancies;
        select coalesce(jsonb_object_agg(coalesce(source_type, '(пусто)'), n), '{}') into v_details
          from (select source_type, count(*) as n from core.vacancies
                 where source_type is null or not (source_type = any (array(select jsonb_array_elements_text(v_params -> 'allowed'))))
                 group by source_type) x;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, details)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed, jsonb_build_object('unexpected', v_details)
          from meta.quality_rules where code = 'vac_source_type_valid';
    end if;

    -- Соответствие типов
    select params into v_params from meta.quality_rules where code = 'load_type_conformity' and is_enabled;
    if found then
        with last_ok as (
            select distinct on (source_code) source_code, records_received, records_rejected
              from meta.load_runs where status in ('success', 'partial')
             order by source_code, finished_at desc)
        select count(*), count(*) filter (where records_rejected::numeric / nullif(records_received, 0) > (v_params ->> 'max_share')::numeric),
               max(records_rejected::numeric / nullif(records_received, 0)),
               coalesce(jsonb_object_agg(source_code, round(records_rejected::numeric / nullif(records_received, 0), 6)), '{}')
          into v_checked, v_failed, v_measured, v_details
          from last_ok;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value, details)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed, round(v_measured, 6),
               jsonb_build_object('rejected_share_by_source', v_details)
          from meta.quality_rules where code = 'load_type_conformity';
    end if;

    -- Диапазоны
    select params into v_params from meta.quality_rules where code = 'vac_salary_range' and is_enabled and v_vac;
    if found then
        insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem)
        select 'vac_salary_range', 'core.vacancies', jsonb_build_object('vacancy_id', vacancy_id),
               jsonb_build_object('vacancy_id', vacancy_id, 'job_name', job_name, 'territory_code', territory_code,
                                  'salary_min', salary_min, 'salary_max', salary_max, 'vacancy_url', vacancy_url),
               'Зарплата вне допустимого диапазона, ' || coalesce(salary_min::text, '–') || ' – ' || coalesce(salary_max::text, '–')
          from core.vacancies
         where salary_min > (v_params ->> 'max_min')::numeric or salary_max > (v_params ->> 'max_max')::numeric;
        get diagnostics v_failed = row_count;
        select count(*) into v_checked from core.vacancies where salary_min is not null or salary_max is not null;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed
          from meta.quality_rules where code = 'vac_salary_range';
    end if;

    select params into v_params from meta.quality_rules where code = 'vac_work_places_range' and is_enabled and v_vac;
    if found then
        insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem)
        select 'vac_work_places_range', 'core.vacancies', jsonb_build_object('vacancy_id', vacancy_id),
               jsonb_build_object('vacancy_id', vacancy_id, 'job_name', job_name, 'territory_code', territory_code,
                                  'work_places', work_places, 'vacancy_url', vacancy_url),
               'Число рабочих мест вне допустимого диапазона, ' || work_places
          from core.vacancies where work_places > (v_params ->> 'max')::integer;
        get diagnostics v_failed = row_count;
        select count(*) into v_checked from core.vacancies where work_places is not null;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed
          from meta.quality_rules where code = 'vac_work_places_range';
    end if;

    select params into v_params from meta.quality_rules where code = 'labour_value_range' and is_enabled;
    if found then
        insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem)
        select 'labour_value_range', 'core.labour_values',
               jsonb_build_object('indicator_code', v.indicator_code, 'territory_code', v.territory_code, 'period', v.period),
               jsonb_build_object('indicator_code', v.indicator_code, 'territory_code', v.territory_code,
                                  'period', v.period, 'value', v.value),
               format('%s, %s, %s – значение %s вне допустимого диапазона', v.indicator_code, v.territory_code, v.period, v.value)
          from core.labour_values v
         where v.value < 0
            or (v.indicator_code = any (array(select jsonb_array_elements_text(v_params -> 'rate_indicators')))
                and v.value > (v_params ->> 'rate_max')::numeric);
        get diagnostics v_failed = row_count;
        select count(*) into v_checked from core.labour_values;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count)
        select v_run, code, case when v_checked = 0 then 'skipped' else meta.quality_status(v_failed, severity) end, v_checked, v_failed
          from meta.quality_rules where code = 'labour_value_range';
    end if;

    select params into v_params from meta.quality_rules where code = 'key_rate_range' and is_enabled;
    if found then
        select count(*), count(*) filter (where rate < (v_params ->> 'min')::numeric or rate > (v_params ->> 'max')::numeric),
               max(rate)
          into v_checked, v_failed, v_measured from core.key_rate;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value)
        select v_run, code, case when v_checked = 0 then 'skipped' else meta.quality_status(v_failed, severity) end,
               v_checked, v_failed, v_measured
          from meta.quality_rules where code = 'key_rate_range';
    end if;

    -- Ссылочная целостность
    if exists (select 1 from meta.quality_rules where code = 'vac_region_reference' and is_enabled and v_vac) then
        insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem)
        select 'vac_region_reference', 'core.vacancies', jsonb_build_object('vacancy_id', v.vacancy_id),
               jsonb_build_object('vacancy_id', v.vacancy_id, 'job_name', v.job_name, 'region_code', s.region_code_raw,
                                  'vacancy_url', v.vacancy_url),
               'Код региона ' || s.region_code_raw || ' отсутствует в справочнике территорий'
          from core.vacancies v
          join stg.trudvsem_vacancies s on s.vacancy_id = v.vacancy_id and s.date_modify = v.date_modify
         where v.territory_code is null and s.region_code_raw is not null;
        get diagnostics v_failed = row_count;
        select count(*) into v_checked from core.vacancies;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed
          from meta.quality_rules where code = 'vac_region_reference';
    end if;

    if exists (select 1 from meta.quality_rules where code = 'vac_specialisation_reference' and is_enabled and v_vac) then
        select count(*) filter (where v.specialisation is not null),
               count(*) filter (where v.specialisation is not null and m.specialisation is null)
          into v_checked, v_failed
          from core.vacancies v left join core.specialisation_okved m on m.specialisation = v.specialisation;
        select coalesce(jsonb_object_agg(specialisation, n), '{}') into v_details
          from (select v.specialisation, count(*) as n
                  from core.vacancies v left join core.specialisation_okved m on m.specialisation = v.specialisation
                 where v.specialisation is not null and m.specialisation is null
                 group by v.specialisation order by n desc limit 50) x;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, details)
        select v_run, code, meta.quality_status(v_failed, severity), v_checked, v_failed, jsonb_build_object('unmapped', v_details)
          from meta.quality_rules where code = 'vac_specialisation_reference';
    end if;

    -- Актуальность
    for r in select code, severity, params from meta.quality_rules
              where check_type = 'freshness' and is_enabled and params ? 'source' loop
        select round(extract(epoch from (now() - max(finished_at))) / 3600, 1) into v_measured
          from meta.load_runs where source_code = r.params ->> 'source' and status in ('success', 'partial');
        v_failed := case when v_measured is null or v_measured > (r.params ->> 'max_hours')::numeric then 1 else 0 end;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value, details)
        values (v_run, r.code, meta.quality_status(v_failed, r.severity), 1, v_failed, v_measured,
                jsonb_build_object('unit', 'часов с последней успешной загрузки'));
    end loop;

    select params into v_params from meta.quality_rules where code = 'fresh_1pk' and is_enabled;
    if found then
        select max(year) into v_year from core.form_submissions;
        v_failed := case when v_year is null or v_year < extract(year from v_today)::integer - (v_params ->> 'max_lag_years')::integer then 1 else 0 end;
        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, measured_value)
        select v_run, code, meta.quality_status(v_failed, severity), 1, v_failed, v_year
          from meta.quality_rules where code = 'fresh_1pk';
    end if;

    -- Сверки 1-ПК между уровнями (РФ, округа, субъекты). Пустое поле ввода – ноль, ячейки «Х» и несуммируемые
    -- показатели (средний год, код) не сравниваются. Агрегат проверяется, только если за год загружены
    -- и его свод, и своды частей (2014–2017 – только РФ)
    if exists (select 1 from meta.quality_rules
                where code in ('pk_regions_sum_ru', 'pk_districts_sum_ru', 'pk_regions_sum_district') and is_enabled and v_pk) then
        create temp table if not exists tmp_pk_level (
            rule_code text, year integer, agg_code text, section_code text, row_no integer, col_no integer,
            agg_value numeric, parts_value numeric
        ) on commit drop;
        truncate tmp_pk_level;
        insert into tmp_pk_level
        with levels as (
            select q.code as rule_code, l.part_kind, l.agg_kind
              from meta.quality_rules q
              join (values ('pk_regions_sum_ru', 'region', 'country'), ('pk_districts_sum_ru', 'federal_district', 'country'),
                           ('pk_regions_sum_district', 'region', 'federal_district')) l(code, part_kind, agg_kind) on l.code = q.code
             where q.is_enabled),
        parts as (
            select lv.rule_code, f.year, case when lv.agg_kind = 'country' then 'RU' else t.parent_code end as agg_code,
                   f.section_code, f.row_no, f.col_no, sum(f.value) as s
              from core.form_1pk_values f
              join core.territories t on t.code = f.territory_code
              join levels lv on lv.part_kind = t.kind
             group by 1, 2, 3, 4, 5, 6),
        aggs as (
            select lv.rule_code, f.year, f.territory_code as agg_code, f.section_code, f.row_no, f.col_no, f.value
              from core.form_1pk_values f
              join core.territories t on t.code = f.territory_code
              join levels lv on lv.agg_kind = t.kind),
        joined as (
            select coalesce(a.rule_code, p.rule_code) as rule_code, coalesce(a.year, p.year) as year,
                   coalesce(a.agg_code, p.agg_code) as agg_code, coalesce(a.section_code, p.section_code) as section_code,
                   coalesce(a.row_no, p.row_no) as row_no, coalesce(a.col_no, p.col_no) as col_no,
                   coalesce(a.value, 0) as agg_value, coalesce(p.s, 0) as parts_value
              from aggs a
              full join parts p on p.rule_code = a.rule_code and p.year = a.year and p.agg_code = a.agg_code
                               and p.section_code = a.section_code and p.row_no = a.row_no and p.col_no = a.col_no)
        select j.rule_code, j.year, j.agg_code, j.section_code, j.row_no, j.col_no, j.agg_value, j.parts_value
          from joined j
          join levels lv on lv.rule_code = j.rule_code
          join core.form_submissions s on s.year = j.year and s.territory_code = j.agg_code
          left join core.form_cells c on c.version_id = s.version_id and c.section_code = j.section_code
                                     and c.row_no = j.row_no and c.col_no = j.col_no
         where coalesce(c.is_input, true)
           and not exists (select 1 from core.pk_indicator_cells m join core.pk_indicators i on i.code = m.indicator_code
                            where m.version_id = s.version_id and m.section_code = j.section_code and m.row_no = j.row_no
                              and m.col_no = j.col_no and not i.is_additive)
           and exists (select 1 from core.form_submissions ps join core.territories pt on pt.code = ps.territory_code
                        where ps.year = j.year and pt.kind = lv.part_kind
                          and (lv.agg_kind = 'country' or pt.parent_code = j.agg_code));

        insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem, deviation)
        select l.rule_code, 'core.form_1pk_values',
               jsonb_build_object('year', l.year, 'territory_code', l.agg_code, 'section_code', l.section_code,
                                  'row_no', l.row_no, 'col_no', l.col_no),
               jsonb_build_object('value_aggregate', l.agg_value, 'sum_parts', l.parts_value),
               format('Раздел %s, строка %s, графа %s – свод %s %s, сумма %s %s', l.section_code, l.row_no, l.col_no,
                      case when l.agg_code = 'RU' then 'по РФ' else 'по округу' end, l.agg_value,
                      case when l.rule_code = 'pk_districts_sum_ru' then 'округов' else 'субъектов' end, l.parts_value),
               l.agg_value - l.parts_value
          from tmp_pk_level l
         where abs(l.agg_value - l.parts_value) > meta.control_tolerance(l.agg_value);

        insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, details)
        select v_run, q.code,
               case when count(l.rule_code) = 0 then 'skipped'
                    else meta.quality_status(count(l.rule_code) filter (where abs(l.agg_value - l.parts_value) > meta.control_tolerance(l.agg_value)),
                                             q.severity) end,
               count(l.rule_code),
               count(l.rule_code) filter (where abs(l.agg_value - l.parts_value) > meta.control_tolerance(l.agg_value)),
               jsonb_build_object('level', q.params ->> 'level',
                                  'blank_as_zero', count(l.rule_code) filter (where l.agg_value = 0 or l.parts_value = 0))
          from meta.quality_rules q
          left join tmp_pk_level l on l.rule_code = q.code
         where q.code in ('pk_regions_sum_ru', 'pk_districts_sum_ru', 'pk_regions_sum_district') and q.is_enabled
         group by q.code, q.severity, q.params;
    end if;

    -- Соотношения из подписей бланка. Пустое поле – ноль. Соотношение проверяется, где итог и хотя бы
    -- одно слагаемое – поля ввода. В версии без разметки «Х» (печатные формы 2014–2017) – только при заполненном
    -- итоге и ненулевой сумме слагаемых, так как издатель ставит 0 в ячейки «Х».
    -- Все правила проверяются вместе, idx – графа у соотношений строк и строка у соотношений граф
    drop table if exists tmp_cr_rules;
    create temp table tmp_cr_rules on commit drop as
    select q.code as rule_code, q.severity, q.params, (q.params ->> 'version_id')::bigint as version_id,
           q.params ->> 'section_code' as section_code, q.params ->> 'kind' as kind,
           q.params ->> 'kind' in ('rows_sum', 'row_le') as is_rows, (q.params ->> 'target')::integer as target,
           array(select (e ->> 'index')::integer from jsonb_array_elements(q.params -> 'exceptions') e) as excluded,
           exists (select 1 from core.form_cells c
                    where c.version_id = (q.params ->> 'version_id')::bigint and not c.is_input) as registry
      from meta.quality_rules q
     where q.check_type = 'control_ratio' and q.origin = 'form_caption' and q.is_enabled and v_pk;

    drop table if exists tmp_cr_pos;
    create temp table tmp_cr_pos on commit drop as
    select rule_code, version_id, section_code, is_rows, target as position, true as is_target from tmp_cr_rules
    union
    select cr.rule_code, cr.version_id, cr.section_code, cr.is_rows, p.part::integer, false
      from tmp_cr_rules cr cross join lateral jsonb_array_elements_text(cr.params -> 'parts') p(part);
    analyze tmp_cr_pos;

    -- Строки итога реестра, где итог и хотя бы одно слагаемое – поля ввода (для версий с разметкой «Х»)
    drop table if exists tmp_cr_idx;
    create temp table tmp_cr_idx on commit drop as
    select distinct t.rule_code, case when t.is_rows then tc.col_no else tc.row_no end as idx
      from tmp_cr_pos t
      join tmp_cr_rules cr on cr.rule_code = t.rule_code and cr.registry
      join core.form_cells tc on tc.version_id = t.version_id and tc.section_code = t.section_code and tc.is_input
                             and (case when t.is_rows then tc.row_no else tc.col_no end) = t.position
     where t.is_target
       and exists (select 1 from tmp_cr_pos pp
                     join core.form_cells pc on pc.version_id = pp.version_id and pc.section_code = pp.section_code and pc.is_input
                                            and (case when pp.is_rows then pc.row_no else pc.col_no end) = pp.position
                    where pp.rule_code = t.rule_code and not pp.is_target
                      and (case when pp.is_rows then pc.col_no else pc.row_no end)
                          = (case when t.is_rows then tc.col_no else tc.row_no end));
    create index on tmp_cr_idx (rule_code, idx);

    -- Соединение по номеру строки или графы позволяет прочитать значения одним проходом
    drop table if exists tmp_cr_grouped;
    create temp table tmp_cr_grouped on commit drop as
    with cells as (
        select p.rule_code, p.is_target, f.year, f.territory_code, f.col_no as idx, f.value
          from tmp_cr_pos p
          join core.form_1pk_values f on f.version_id = p.version_id and f.section_code = p.section_code and f.row_no = p.position
         where p.is_rows
        union all
        select p.rule_code, p.is_target, f.year, f.territory_code, f.row_no, f.value
          from tmp_cr_pos p
          join core.form_1pk_values f on f.version_id = p.version_id and f.section_code = p.section_code and f.col_no = p.position
         where not p.is_rows)
    select rule_code, year, territory_code, idx,
           max(value) filter (where is_target) as total,
           sum(value) filter (where not is_target) as parts,
           count(*) filter (where not is_target) as n_parts
      from cells
     group by rule_code, year, territory_code, idx;

    -- Проверяемые сочетания без граф, исключённых методистом
    drop table if exists tmp_cr_checked;
    create temp table tmp_cr_checked on commit drop as
    select g.rule_code, g.year, g.territory_code, g.idx, coalesce(g.total, 0) as total, coalesce(g.parts, 0) as parts
      from tmp_cr_grouped g
      join tmp_cr_rules cr on cr.rule_code = g.rule_code
     where g.idx <> all (cr.excluded)
       and case when cr.registry
                then (g.total is not null or g.n_parts > 0)
                     and exists (select 1 from tmp_cr_idx i where i.rule_code = g.rule_code and i.idx = g.idx)
                else g.total is not null and g.n_parts > 0 and g.parts <> 0 end;

    insert into tmp_q_viol (rule_code, object_table, record_key, snapshot, problem, deviation)
    select c.rule_code, 'core.form_1pk_values',
           jsonb_build_object('year', c.year, 'territory_code', c.territory_code, 'section_code', cr.section_code,
                              'row_no', case when cr.is_rows then cr.target else c.idx end,
                              'col_no', case when cr.is_rows then c.idx else cr.target end),
           jsonb_build_object('total', c.total, 'sum_parts', c.parts, 'rule', cr.params ->> 'expression'),
           format('%s – итог %s, сумма слагаемых %s', cr.params ->> 'expression', c.total, c.parts),
           c.total - c.parts
      from tmp_cr_checked c
      join tmp_cr_rules cr on cr.rule_code = c.rule_code
     where case when cr.kind in ('rows_sum', 'cols_sum')
                then abs(c.total - c.parts) > meta.control_tolerance(c.total)
                else c.total > c.parts + meta.control_tolerance(c.total) end;

    insert into meta.quality_results (quality_run_id, rule_code, status, checked_count, failed_count, details)
    select v_run, cr.rule_code,
           case when coalesce(k.n, 0) = 0 then 'skipped' else meta.quality_status(coalesce(v.n, 0), cr.severity) end,
           coalesce(k.n, 0), coalesce(v.n, 0),
           case when cr.params ? 'exceptions' then jsonb_build_object('excluded', cr.params -> 'exceptions') else '{}'::jsonb end
      from tmp_cr_rules cr
      left join (select rule_code, count(*) as n from tmp_cr_checked group by rule_code) k on k.rule_code = cr.rule_code
      left join (select rule_code, count(*) as n from tmp_q_viol group by rule_code) v on v.rule_code = cr.rule_code;

    -- Синхронизация карантина
    update tmp_q_viol set record_hash = md5(record_key::text);
    create index on tmp_q_viol (rule_code, record_hash);

    insert into meta.quarantine (rule_code, quality_run_id, object_table, record_key, record_hash, record_snapshot, problem, deviation)
    select t.rule_code, v_run, t.object_table, t.record_key, t.record_hash, t.snapshot, t.problem, t.deviation
      from tmp_q_viol t
      join meta.quality_rules qr on qr.code = t.rule_code and qr.creates_quarantine
     where not exists (
            select 1 from meta.quarantine q
             where q.rule_code = t.rule_code and q.record_hash = t.record_hash
               and (q.status in ('new', 'in_review')
                    or (q.status in ('accepted', 'corrected', 'rejected') and q.record_snapshot = t.snapshot)));
    get diagnostics v_new = row_count;

    update meta.quarantine q
       set status = 'resolved', decision_comment = 'Нарушение не подтверждено повторной проверкой'
     where q.status in ('new', 'in_review')
       and exists (select 1 from meta.quality_results res where res.quality_run_id = v_run and res.rule_code = q.rule_code
                     and res.status <> 'skipped')
       and not exists (select 1 from tmp_q_viol t where t.rule_code = q.rule_code and t.record_hash = q.record_hash);
    get diagnostics v_resolved = row_count;

    update meta.quality_runs
       set finished_at = clock_timestamp(),
           rules_checked = (select count(*) from meta.quality_results where quality_run_id = v_run and status <> 'skipped'),
           rules_failed = (select count(*) from meta.quality_results where quality_run_id = v_run and status in ('failed', 'warning')),
           new_quarantine = v_new, resolved_quarantine = v_resolved
     where id = v_run;
end;
$$;

revoke all on procedure meta.run_quality_checks(bigint, bigint) from public;

-- Витрины 1-ПК. Панель строится по справочнику показателей, поэтому ряд 2019–2025 сопоставим.
-- Пустое поле ввода – 0 (blank), отклонённое методистом значение – null, «Х» в панель не входят.
-- Остальные витрины считаются по mart.dim_pk_measure как scale × (Σ plus − Σ minus) / Σ den.
-- Пересчёт идёт при изменении отпечатка исходных данных или при p_force
create or replace procedure mart.refresh_pk(p_force boolean default false)
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_fingerprint text;
begin
    select md5(concat_ws('|',
               (select count(*) || ':' || coalesce(max(last_run_id), 0) from core.form_1pk_values),
               (select count(*) || ':' || coalesce(max(decision_at)::text, '') from meta.quarantine
                 where object_table = 'core.form_1pk_values' and status in ('corrected', 'rejected')),
               (select md5(coalesce(string_agg(concat_ws(':', version_id, section_code, row_no, col_no, indicator_code, match_method),
                                               ',' order by version_id, section_code, row_no, col_no), ''))
                  from core.pk_indicator_cells),
               (select count(*) from core.form_submissions),
               (select md5(coalesce(string_agg(concat_ws(',', mart, group_code, item_code, program, item_name, unit, sort_order,
                                                         plus_codes::text, minus_codes::text, den_codes::text, scale),
                                               ';' order by mart, group_code, item_code, program), ''))
                  from mart.dim_pk_measure)))
      into v_fingerprint;
    if not p_force and exists (select 1 from meta.mart_fingerprints where mart = 'pk' and fingerprint = v_fingerprint) then
        return;
    end if;

    delete from mart.dim_pk_indicator;
    insert into mart.dim_pk_indicator (code, section_code, section_title, row_no, col_no, row_name, col_caption, name, unit,
                                       first_year, last_year, years)
    select i.code, i.section_code, i.section_title, i.row_no, i.col_no, i.row_name, i.col_caption, i.name, i.unit,
           min(s.year), max(s.year), count(distinct s.year)
      from core.pk_indicators i
      left join core.pk_indicator_cells m on m.indicator_code = i.code
      left join (select distinct year, version_id from core.form_submissions) s on s.version_id = m.version_id
     group by i.code;

    -- Панель в миллионы строк быстрее собрать заново без индексов. SECURITY DEFINER нужен для truncate и индексов
    truncate mart.pk_panel;
    drop index if exists mart.pk_panel_indicator_idx;
    alter table mart.pk_panel drop constraint if exists pk_panel_pkey;
    insert into mart.pk_panel (year, territory_code, indicator_code, value, value_state)
    with decisions as (
        select distinct on (year, territory_code, section_code, row_no, col_no)
               (record_key ->> 'year')::integer as year, record_key ->> 'territory_code' as territory_code,
               record_key ->> 'section_code' as section_code, (record_key ->> 'row_no')::integer as row_no,
               (record_key ->> 'col_no')::integer as col_no, status, corrected_value
          from meta.quarantine
         where object_table = 'core.form_1pk_values' and status in ('corrected', 'rejected')
         order by year, territory_code, section_code, row_no, col_no, decision_at desc)
    select s.year, s.territory_code, m.indicator_code,
           case d.status when 'rejected' then null when 'corrected' then d.corrected_value else coalesce(f.value, 0) end,
           case when d.status is not null then d.status when f.value is null then 'blank' else 'reported' end
      from core.form_submissions s
      join core.pk_indicator_cells m on m.version_id = s.version_id and m.match_method <> 'expert'
      left join core.form_1pk_values f on f.year = s.year and f.territory_code = s.territory_code
                                     and f.section_code = m.section_code and f.row_no = m.row_no and f.col_no = m.col_no
      left join decisions d on d.year = s.year and d.territory_code = s.territory_code
                           and d.section_code = m.section_code and d.row_no = m.row_no and d.col_no = m.col_no;
    -- Экспертный показатель – сумма своих ячеек. Отклонённая методистом ячейка делает сумму неизвестной
    with decisions as (
        select distinct on (year, territory_code, section_code, row_no, col_no)
               (record_key ->> 'year')::integer as year, record_key ->> 'territory_code' as territory_code,
               record_key ->> 'section_code' as section_code, (record_key ->> 'row_no')::integer as row_no,
               (record_key ->> 'col_no')::integer as col_no, status, corrected_value
          from meta.quarantine
         where object_table = 'core.form_1pk_values' and status in ('corrected', 'rejected')
         order by year, territory_code, section_code, row_no, col_no, decision_at desc)
    insert into mart.pk_panel (year, territory_code, indicator_code, value, value_state)
    select s.year, s.territory_code, m.indicator_code,
           case when bool_or(d.status = 'rejected') then null
                else sum(case when d.status = 'corrected' then d.corrected_value else coalesce(f.value, 0) end) end,
           case when bool_or(d.status = 'rejected') then 'rejected' when bool_or(d.status = 'corrected') then 'corrected'
                when bool_or(f.value is not null) then 'reported' else 'blank' end
      from core.form_submissions s
      join core.pk_indicator_cells m on m.version_id = s.version_id and m.match_method = 'expert'
      left join core.form_1pk_values f on f.year = s.year and f.territory_code = s.territory_code
                                     and f.section_code = m.section_code and f.row_no = m.row_no and f.col_no = m.col_no
      left join decisions d on d.year = s.year and d.territory_code = s.territory_code
                           and d.section_code = m.section_code and d.row_no = m.row_no and d.col_no = m.col_no
     group by s.year, s.territory_code, m.indicator_code;
    alter table mart.pk_panel add constraint pk_panel_pkey primary key (year, territory_code, indicator_code);
    create index pk_panel_indicator_idx on mart.pk_panel (indicator_code, territory_code);

    drop table if exists tmp_pk_measure;
    create temp table tmp_pk_measure on commit drop as
    with parts as (
        select d.mart, d.group_code, d.item_code, d.program, 'plus' as role, c.code
          from mart.dim_pk_measure d cross join lateral unnest(d.plus_codes) c(code)
        union all
        select d.mart, d.group_code, d.item_code, d.program, 'minus', c.code
          from mart.dim_pk_measure d cross join lateral unnest(d.minus_codes) c(code)
        union all
        select d.mart, d.group_code, d.item_code, d.program, 'den', c.code
          from mart.dim_pk_measure d cross join lateral unnest(d.den_codes) c(code)),
    sums as (
        select p.mart, p.group_code, p.item_code, p.program, v.year, v.territory_code,
               count(distinct p.code) filter (where p.role = 'plus') as n_plus,
               count(distinct p.code) filter (where p.role = 'minus') as n_minus,
               count(distinct p.code) filter (where p.role = 'den') as n_den,
               coalesce(sum(v.value) filter (where p.role = 'plus'), 0) as s_plus,
               coalesce(sum(v.value) filter (where p.role = 'minus'), 0) as s_minus,
               sum(v.value) filter (where p.role = 'den') as s_den,
               coalesce(bool_and(v.value is not null) filter (where p.role in ('plus', 'minus')), true) as known,
               coalesce(bool_and(v.value is not null) filter (where p.role = 'den'), true) as known_den
          from parts p
          join mart.pk_panel v on v.indicator_code = p.code
         group by 1, 2, 3, 4, 5, 6)
    select d.mart, d.group_code, d.group_name, d.item_code, d.item_name, d.program, d.unit, d.sort_order, d.scale,
           cardinality(d.den_codes) as den_codes, s.year, s.territory_code,
           -- Типы организаций до 2019 года включают филиалы, строк филиалов в бланке нет, поэтому сумма по имеющимся строкам
           case when (s.n_plus = cardinality(d.plus_codes) or (d.item_code in ('n_orgs', 'orgs_total', 'orgs_dpo') and s.n_plus > 0))
                     and s.n_minus = cardinality(d.minus_codes) and s.known
                then s.s_plus - s.s_minus end as amount,
           case when cardinality(d.den_codes) > 0 and s.known_den
                     and (s.n_den = cardinality(d.den_codes) or (d.item_code = 'trained_per_org' and s.n_den > 0))
                then s.s_den end as denominator
      from mart.dim_pk_measure d
      join sums s using (mart, group_code, item_code, program);

    delete from mart.pk_training_structure;
    insert into mart.pk_training_structure (year, territory_code, dimension, dimension_name, program, category, category_name,
                                            trained, share, sort_order)
    select year, territory_code, group_code, group_name, program, item_code, item_name, amount,
           round(amount / nullif(denominator, 0), 6), sort_order
      from tmp_pk_measure where mart = 'structure';

    delete from mart.pk_org_resources;
    insert into mart.pk_org_resources (year, territory_code, resource_group, group_name, item_code, item_name, unit, value,
                                       per_1000_trained, sort_order)
    select m.year, m.territory_code, m.group_code, m.group_name, m.item_code, m.item_name, m.unit, m.amount,
           round(1000 * m.amount / nullif(t.value, 0), 4), m.sort_order
      from tmp_pk_measure m
      left join mart.pk_panel t on t.year = m.year and t.territory_code = m.territory_code and t.indicator_code = 's2_1_r01_c03'
     where m.mart = 'resource';

    delete from mart.pk_model_params;
    insert into mart.pk_model_params (year, territory_code, param_code, param_group, param_name, unit, value, sort_order)
    select year, territory_code, item_code, group_code, item_name, unit,
           round(case when den_codes = 0 then scale * amount else scale * amount / nullif(denominator, 0) end, 6), sort_order
      from tmp_pk_measure where mart = 'param';

    insert into meta.mart_fingerprints (mart, fingerprint, refreshed_at) values ('pk', v_fingerprint, now())
    on conflict (mart) do update set fingerprint = excluded.fingerprint, refreshed_at = excluded.refreshed_at;
end;
$$;
