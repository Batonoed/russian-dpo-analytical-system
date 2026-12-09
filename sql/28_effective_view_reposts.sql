-- ДПО Аналитика. Представление действующих вакансий с признаком переразмещения.
-- PostgreSQL раскрывает «v.*» при создании представления, поэтому колонка reposted_from (26_reposts.sql)
-- в core.vacancies_effective не попала. Определение прежнее, новая колонка добавляется в конец
create or replace view core.vacancies_effective as
select v.*
  from core.vacancies v
 where v.duplicate_of is null
   and not exists (select 1 from meta.quarantine q
                     join meta.quality_rules r on r.code = q.rule_code
                    where q.object_table = 'core.vacancies' and q.record_key ->> 'vacancy_id' = v.vacancy_id
                      and (q.status = 'rejected' or (q.status in ('new', 'in_review') and r.severity = 'error')));
