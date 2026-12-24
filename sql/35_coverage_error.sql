-- ДПО Аналитика. Погрешность обеспеченности с поправкой на охват портала.
-- 1. Обучение и вакантные места берутся за одни и те же годы, ошибка их отношения оценивается по этим годам.
-- 2. Доля вакансий с требованием ДПО считается по полным неделям ежедневного сбора. Вакансии одного работодателя
--    похожи, поэтому ошибка доли считается по работодателям, а не по отдельным вакансиям.
-- 3. Учтена ошибка самой медианы. Отличие от типичного субъекта проверяется критерием Стьюдента

alter table mart.training_coverage_adj
    drop column if exists count_error,
    drop column if exists training_error,
    add column if not exists employers   integer,
    add column if not exists ratio_error numeric,
    add column if not exists share_error numeric,
    add column if not exists base_error  numeric,
    add column if not exists error_df    numeric,
    add column if not exists log2_low    numeric,
    add column if not exists log2_high   numeric,
    add column if not exists p_value     numeric,
    add column if not exists p_adjusted  numeric;

comment on column mart.training_coverage_adj.demand_from is 'Начало периода, за который взята доля вакансий с требованием ДПО';
comment on column mart.training_coverage_adj.demand_to is 'Последний полный день вакансий';
comment on column mart.training_coverage_adj.trained_avg is 'Обучено по 1-ПК в среднем за год, годы training_from–training_to. Учтено по месту организации, а не работника';
comment on column mart.training_coverage_adj.vacant_jobs is 'Требуемые работники по Росстату, среднее по концам кварталов за те же годы';
comment on column mart.training_coverage_adj.demand_estimate is 'Оценка спроса: вакантные места × доля вакансий портала с требованием ДПО';
comment on column mart.training_coverage_adj.employers is 'Работодателей среди вакансий портала';
comment on column mart.training_coverage_adj.std_error is 'Стандартная ошибка log2_ratio: ratio_error, share_error и base_error вместе, без ошибки обследования Росстата';
comment on column mart.training_coverage_adj.ratio_error is 'Ошибка отношения обученных к вакантным местам по колебаниям между годами';
comment on column mart.training_coverage_adj.share_error is 'Ошибка доли вакансий с требованием ДПО, вакансии сгруппированы по работодателям';
comment on column mart.training_coverage_adj.base_error is 'Ошибка медианы раздела';
comment on column mart.training_coverage_adj.error_df is 'Число степеней свободы (Саттертуэйт)';
comment on column mart.training_coverage_adj.log2_low is 'Нижняя граница 95 %-го интервала log2_ratio';
comment on column mart.training_coverage_adj.log2_high is 'Верхняя граница 95 %-го интервала log2_ratio';
comment on column mart.training_coverage_adj.p_value is 'p-уровень гипотезы «как у типичного субъекта»';
comment on column mart.training_coverage_adj.p_adjusted is 'p-уровень с поправкой на число субъектов в разделе (Бенджамини-Хохберг)';
comment on column mart.training_coverage_adj.check_from is 'Начало года, за который взята доля в проверке';
comment on column mart.training_coverage_adj.check_to is 'Конец года, за который взята доля в проверке';
comment on column mart.training_coverage_adj.check_dpo_vacancies is 'Вакансий с требованием ДПО за год';
comment on column mart.training_coverage_adj.check_log2 is 'log2_ratio при доле вакансий с требованием ДПО за год, включая вакансии, восстановленные из среза';
