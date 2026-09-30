-- ДПО Аналитика. Разбивка спроса на обучение по видам требований и профессиям по дням публикации.

-- Вакансия учитывается по каждому маркеру. «Медицинская должность» – только без других маркеров ДПО
create table if not exists mart.demand_requirements (
    day                   date    not null,
    territory_code        text    not null,
    federal_district_code text,
    feature               text    not null,
    requirement           text    not null,
    vacancies             integer not null,
    primary key (day, territory_code, feature, requirement),
    constraint demand_requirements_feature_chk check (feature in ('dpo', 'training'))
);

-- Типовая должность портала, иначе название вакансии без разряда и ставки
create table if not exists mart.demand_professions (
    day                   date    not null,
    territory_code        text    not null,
    federal_district_code text,
    feature               text    not null,
    profession            text    not null,
    vacancies             integer not null,
    primary key (day, territory_code, feature, profession),
    constraint demand_professions_feature_chk check (feature in ('dpo', 'training'))
);

create index if not exists demand_professions_day_idx on mart.demand_professions (day);

create table if not exists mart.dim_requirement (
    code       text primary key,
    feature    text    not null,
    name       text    not null,
    sort_order integer not null
);

insert into mart.dim_requirement (code, feature, name, sort_order) values
    ('повышение_квалификации', 'dpo', 'Повышение квалификации', 1),
    ('переподготовка', 'dpo', 'Профессиональная переподготовка', 2),
    ('сертификат_специалиста', 'dpo', 'Сертификат или аккредитация специалиста', 3),
    ('дпо', 'dpo', 'ДПО без уточнения вида', 4),
    ('медицинская_должность', 'dpo', 'Медицинская должность (аккредитация по закону, в тексте не указана)', 5),
    ('удостоверение', 'training', 'Удостоверение рабочей профессии', 11),
    ('группа_допуска', 'training', 'Группа по электробезопасности, допуск к работам', 12),
    ('аттестация', 'training', 'Аттестация НАКС, промышленная безопасность', 13),
    ('профобучение', 'training', 'Профессиональное обучение', 14)
on conflict (code) do update set feature = excluded.feature, name = excluded.name, sort_order = excluded.sort_order;

comment on table mart.demand_requirements is 'Вакансии с требованием ДПО и профобучения по видам требований, дням и субъектам';
comment on table mart.demand_professions is 'Вакансии с требованием ДПО и профобучения по профессиям, дням и субъектам';
comment on table mart.dim_requirement is 'Виды требований к обучению (маркеры словаря признаков)';

grant select on mart.demand_requirements, mart.demand_professions, mart.dim_requirement to dpo_analyst, dpo_engineer;
grant select, insert, update, delete on mart.demand_requirements, mart.demand_professions, mart.dim_requirement to dpo_etl;
