-- ДПО Аналитика. Обеспеченность обучением внутри раздела ОКВЭД.
-- Сравнение долей между разделами отражает в основном практику составления вакансий в здравоохранении,
-- поэтому обученные на ДПО-вакансию сравниваются с медианой субъектов в том же разделе.
-- База – медиана, а не РФ, так как свод по РФ смещён Москвой

create table if not exists mart.training_coverage (
    territory_code     text    not null,
    kind               text    not null,
    okved_row_no       integer not null,
    training_year      integer not null,
    demand_from        date    not null,
    demand_to          date    not null,
    trained            numeric not null,
    dpo_vacancies      integer not null,
    trained_per_vacancy numeric not null,
    base_per_vacancy   numeric,
    log2_ratio         numeric,
    regions_in_section integer not null,
    rank_in_section    integer,
    primary key (territory_code, okved_row_no),
    constraint training_coverage_kind_chk check (kind in ('region', 'federal_district'))
);

comment on table mart.training_coverage is 'Обеспеченность обучением: обученных по 1-ПК на одну ДПО-вакансию относительно медианы субъектов по разделу ОКВЭД';
comment on column mart.training_coverage.log2_ratio is 'log2(обученных на вакансию / медиана субъектов по разделу): −1 — вдвое меньше типичного субъекта; пусто — обученных нет';
comment on column mart.training_coverage.rank_in_section is 'Место субъекта в разделе: 1 — наименьшая обеспеченность';

-- При меньшем спросе отношение неустойчиво
alter table mart.data_status add column if not exists coverage_min_vacancies integer;

grant select on mart.training_coverage to dpo_analyst, dpo_engineer;
grant select, insert, update, delete on mart.training_coverage to dpo_etl;

comment on table mart.alignment_index is 'Различие структуры обучения и спроса по разделам ОКВЭД (справочно: отражает в основном долю здравоохранения в спросе)';
