-- ДПО Аналитика. Функции.

create or replace function app.set_updated_at() returns trigger
language plpgsql as $$
begin
    new.updated_at := now();
    return new;
end;
$$;

-- Первый администратор создаётся только в пустой системе.
-- SECURITY DEFINER, чтобы у роли входа не было права вставки в app.users
create or replace function app.create_first_admin(p_login text, p_password_hash text) returns bigint
language plpgsql
security definer
set search_path = app, pg_temp
as $$
declare
    v_id bigint;
begin
    perform pg_advisory_xact_lock(hashtext('app.create_first_admin'));
    if exists (select 1 from app.users) then
        raise exception 'Первичная настройка уже выполнена' using errcode = 'P0001';
    end if;
    insert into app.users (login, password_hash, role_code)
    values (p_login, p_password_hash, 'admin')
    returning id into v_id;
    return v_id;
end;
$$;

revoke all on function app.create_first_admin(text, text) from public;

-- Контроль качества

-- Допуск при сравнении с суммой, так как показатели 1-ПК публикуются округлёнными
create or replace function meta.control_tolerance(p_target numeric) returns numeric
language sql immutable as $$
    select greatest(0.5, 0.0005 * abs(coalesce(p_target, 0)));
$$;

-- Итог минус сумма слагаемых в своде 1-ПК, null без итога и слагаемых.
-- Для rows_sum и row_le p_index – графа, для cols_sum и col_le – строка
create or replace function meta.control_sum_deviation(p_year integer, p_territory text, p_section text, p_kind text,
                                                      p_target integer, p_parts integer[], p_index integer)
returns numeric
language sql stable as $$
    with cells as (
        select case when p_kind in ('rows_sum', 'row_le') then row_no else col_no end as position, value
          from core.form_1pk_values
         where year = p_year and territory_code = p_territory and section_code = p_section
           and (case when p_kind in ('rows_sum', 'row_le') then col_no else row_no end) = p_index)
    select case when count(*) filter (where position = any(p_parts)) = 0 then null
                else max(value) filter (where position = p_target) - coalesce(sum(value) filter (where position = any(p_parts)), 0)
           end
      from cells
    having max(value) filter (where position = p_target) is not null;
$$;

-- Общая причина однотипных нарушений для разбора группой. Для 1-ПК – графа бланка
-- (у соотношений по графам – строка), для вакансий – работодатель, для рынка труда – показатель
create or replace function meta.quarantine_cause(p_object_table text, p_kind text, p_record_key jsonb, p_employer text)
returns text
language sql immutable as $$
    select case p_object_table
        when 'core.form_1pk_values' then case when p_kind in ('cols_sum', 'col_le') then 'row:' || (p_record_key ->> 'row_no')
                                              else 'col:' || (p_record_key ->> 'col_no') end
        when 'core.vacancies' then 'employer:' || coalesce(nullif(btrim(p_employer), ''), '?')
        when 'core.labour_values' then 'indicator:' || (p_record_key ->> 'indicator_code')
    end;
$$;

create or replace function meta.quality_status(p_failed bigint, p_severity text) returns text
language sql immutable as $$
    select case when p_failed = 0 then 'passed' when p_severity = 'error' then 'failed' else 'warning' end;
$$;

-- Пользователь приложения текущей транзакции (задаёт API)
create or replace function meta.current_app_user() returns bigint
language sql stable as $$
    select nullif(current_setting('dpo.user_id', true), '')::bigint;
$$;

-- Текст для поиска: нижний регистр, ё как е. В локали C lower() и ilike кириллицу не меняют,
-- поэтому «москва» не находила «Москва». Та же свёртка в Python – text.fold_case
create or replace function mart.fold_case(p_text text) returns text
language sql immutable parallel safe as $$
    select translate(lower(p_text), 'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯё', 'абвгдеежзийклмнопрстуфхцчшщъыьэюяе');
$$;

-- Профессия по названию вакансии без уточнений в скобках, разряда и доли ставки.
-- Кириллица переводится в нижний регистр через translate, так как в локали C lower() её не обрабатывает
create or replace function mart.profession_name(p_job text) returns text
language sql immutable as $$
    select nullif(translate(left(x, 1), 'абвгдеёжзийклмнопрстуфхцчшщъыьэюяabcdefghijklmnopqrstuvwxyz',
                                        'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯABCDEFGHIJKLMNOPQRSTUVWXYZ') || substr(x, 2), '')
      from (select btrim(regexp_replace(regexp_replace(regexp_replace(regexp_replace(
                   translate(coalesce(p_job, ''), 'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯABCDEFGHIJKLMNOPQRSTUVWXYZ',
                                                  'абвгдеёжзийклмнопрстуфхцчшщъыьэюяabcdefghijklmnopqrstuvwxyz'),
                   '\([^)]*\)|\[[^]]*\]', ' ', 'g'),
                   '(\d+\s*[-–]?\s*)+(разряд[а-яё]*|р\.)([\s-]*\d+\s*(разряд[а-яё]*)?)*|(на\s+)?\d+([.,]\d+)?\s*ставк[а-яё]*'
                   '|(по\s+)?(внешнему|внутреннему)?\s*совместительств[а-яё]*|\*+', ' ', 'g'),
                   '\s+', ' ', 'g'),
                   '[\s,.;:/–-]+$', ''), ' ,.;:/–-') as x) s;
$$;

-- Двусторонний p-уровень критерия Стьюдента, в PostgreSQL 16 этого распределения нет.
-- p = 1 − ∫₀^θ cos^(ν−1) / ∫₀^(π/2) cos^(ν−1), θ = arctg(|t| / √ν), интегралы по формуле Симпсона
create or replace function mart.student_p(p_t double precision, p_df double precision) returns double precision
language sql immutable strict as $$
    with bounds as (
        -- От 1000 степеней свободы распределение неотличимо от нормального
        select part, case part when 1 then atan(abs(p_t) / sqrt(df)) else pi() / 2 end as u, df - 1 as power
          from (select least(greatest(p_df, 1), 1000) as df) x cross join generate_series(1, 2) part),
    points as (
        select part, u, power, case when i in (0, 400) then 1 when i % 2 = 1 then 4 else 2 end as weight,
               ln(greatest(cos(u * i / 400), 1e-300)) as log_cos
          from bounds cross join generate_series(0, 400) i),
    areas as (
        -- Исчезающе малые слагаемые отброшены, иначе exp завершается ошибкой
        select part, u * sum(weight * exp(power * log_cos)) filter (where power * log_cos > -700) as area
          from points group by part, u)
    select greatest(0, 1 - max(area) filter (where part = 1) / max(area) filter (where part = 2)) from areas;
$$;

-- Критическое значение: при |t| больше него двусторонний p-уровень меньше p_alpha
create or replace function mart.student_critical(p_alpha double precision, p_df double precision) returns double precision
language plpgsql immutable strict as $$
declare
    v_low  double precision := 0;
    v_high double precision := 100;
    v_mid  double precision;
begin
    for i in 1..24 loop
        v_mid := (v_low + v_high) / 2;
        if mart.student_p(v_mid, p_df) > p_alpha then v_low := v_mid; else v_high := v_mid; end if;
    end loop;
    return (v_low + v_high) / 2;
end;
$$;
