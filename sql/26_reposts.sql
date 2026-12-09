-- ДПО Аналитика. Переразмещение вакансий.
-- Работодатель закрывает вакансию и вскоре размещает ту же должность заново. Правило повторных публикаций
-- такие случаи не находит: оно ищет копии в 60 днях от первой публикации при той же зарплате и адресе.
-- Переразмещение – вакансия того же работодателя (ИНН) на ту же должность в том же субъекте, у которой есть
-- более ранняя вакансия, закрытая не раньше чем за 30 дней до новой публикации и не позже чем через 35 дней
-- после неё (закрытие отмечает полный срез, он бывает раз в месяц). На данных 03.12.2026 таких 37 % новых
-- вакансий с 16.09.2026. Признак не исключает вакансию из витрин, переразмещения считаются отдельно.

alter table core.vacancies
    add column reposted_from text references core.vacancies (vacancy_id) on delete set null,
    add constraint vacancies_reposted_self_chk check (reposted_from is null or reposted_from <> vacancy_id);

comment on column core.vacancies.reposted_from is
    'Закрытая вакансия того же работодателя на ту же должность в том же субъекте, которую эта вакансия заменила';

insert into meta.quality_rules (code, name, check_type, target_object, description, severity, params, creates_quarantine) values
    ('vac_reposts', 'Переразмещение вакансий', 'uniqueness', 'core.vacancies',
     'Вакансия того же работодателя на ту же должность в том же субъекте опубликована вскоре после закрытия прежней. '
     'Переразмещения остаются в витринах и считаются отдельно, они показывают незакрываемые вакансии',
     'warning', '{"closed_before_days": 30, "closed_after_days": 35, "recheck_days": 120}', false)
on conflict (code) do nothing;

alter table mart.vacancy_daily
    add column new_reposts     integer not null default 0,
    add column new_dpo_reposts integer not null default 0;

comment on column mart.vacancy_daily.new_reposts is 'Из новых вакансий – переразмещения (core.vacancies.reposted_from)';
comment on column mart.vacancy_daily.new_dpo_reposts is 'Из новых вакансий с требованием ДПО – переразмещения';
