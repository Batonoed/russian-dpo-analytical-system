-- ДПО Аналитика. Второй признак вакансии «требуется профобучение или допуск».
-- По закону это другой вид обучения, раньше такие вакансии попадали в признак ДПО

alter table stg.trudvsem_vacancies add column if not exists requires_training boolean not null default false;
alter table stg.trudvsem_vacancies add column if not exists training_markers text[] not null default '{}';
alter table core.vacancies add column if not exists requires_training boolean not null default false;
alter table core.vacancies add column if not exists training_markers text[] not null default '{}';

comment on column core.vacancies.requires_dpo is 'Требуется ДПО: повышение квалификации, переподготовка, сертификат или аккредитация специалиста, медицинская должность';
comment on column core.vacancies.requires_training is 'Требуется профобучение или допуск: удостоверение рабочей профессии, группа по электробезопасности, аттестация НАКС и по промбезопасности';

create index if not exists vacancies_training_idx on core.vacancies (creation_date) where requires_training;

-- Представление фиксирует столбцы при создании, поэтому пересоздаётся
create or replace view core.vacancies_effective as
select v.*
  from core.vacancies v
 where v.duplicate_of is null
   and not exists (select 1 from meta.quarantine q
                     join meta.quality_rules r on r.code = q.rule_code
                    where q.object_table = 'core.vacancies' and q.record_key ->> 'vacancy_id' = v.vacancy_id
                      and (q.status = 'rejected' or (q.status in ('new', 'in_review') and r.severity = 'error')));

-- Версия словаря, по которой рассчитаны признаки
create table if not exists meta.classifier_versions (
    code       text primary key,
    version    text        not null,
    applied_at timestamptz not null default now(),
    records    bigint
);
comment on table meta.classifier_versions is 'Версии словарей, по которым рассчитаны признаки загруженных записей';

alter table mart.vacancy_daily add column if not exists new_training_vacancies integer not null default 0;
alter table mart.vacancy_monthly_okved add column if not exists training_vacancies integer not null default 0;
comment on column mart.vacancy_daily.new_training_vacancies is 'Новые вакансии с требованием профобучения или допуска (без требования ДПО)';

grant select, insert, update on meta.classifier_versions to dpo_etl;
grant select on meta.classifier_versions to dpo_engineer;
grant select on core.vacancies_effective to dpo_etl, dpo_engineer, dpo_methodist;
