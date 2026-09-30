-- ДПО Аналитика. Проверка словаря признаков вакансий ручной разметкой (методист).
-- Раунд хранит слои выборки, версию словаря и замороженный итог. Решения словаря до разметки не показываются

create table meta.marker_reviews (
    id            bigint generated always as identity primary key,
    name          text        not null,
    rules_version text        not null,
    status        text        not null default 'labeling',
    seed          integer     not null,
    strata        jsonb       not null default '{}'::jsonb,
    metrics       jsonb,
    note          text,
    created_by    bigint      references app.users (id) on delete set null,
    created_at    timestamptz not null default now(),
    finished_at   timestamptz,
    constraint marker_reviews_status_chk check (status in ('labeling', 'done'))
);

comment on table meta.marker_reviews is 'Раунд проверки словаря признаков вакансий ручной разметкой';
comment on column meta.marker_reviews.strata is 'Слои выборки: размер в совокупности и число отобранных строк';
comment on column meta.marker_reviews.metrics is 'Итог раунда, заморожен при завершении';

create table meta.marker_review_items (
    id               bigint generated always as identity primary key,
    review_id        bigint  not null references meta.marker_reviews (id) on delete cascade,
    position         integer not null,
    vacancy_id       text    not null,
    stratum          text    not null,
    dpo_markers      text[]  not null default '{}',
    training_markers text[]  not null default '{}',
    label            text,
    comment          text,
    labelled_by      bigint      references app.users (id) on delete set null,
    labelled_at      timestamptz,
    constraint marker_review_items_label_chk check (label is null or label in ('dpo', 'training', 'none', 'unclear')),
    constraint marker_review_items_row_uq unique (review_id, position),
    constraint marker_review_items_vacancy_uq unique (review_id, vacancy_id)
);

comment on table meta.marker_review_items is 'Строка выборки: решение словаря и метка разметчика';
comment on column meta.marker_review_items.position is 'Порядок показа, перемешан – разметку можно прервать на любой строке';

create index marker_review_items_todo_idx on meta.marker_review_items (review_id, position) where label is null;

grant select, insert, update on meta.marker_reviews to dpo_methodist;
grant select, insert, update on meta.marker_review_items to dpo_methodist;
grant select on meta.marker_reviews, meta.marker_review_items to dpo_engineer;
