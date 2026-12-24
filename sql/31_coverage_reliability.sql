-- ДПО Аналитика. Надёжность обеспеченности с поправкой на охват портала.
-- 1. Обучение по 1-ПК меняется от года к году сильнее, чем допускает случайность счётчиков, поэтому ошибка
--    складывается из ошибки счётчиков и ошибки трёхлетнего среднего.
-- 2. Вакансии до начала ежедневного сбора восстановлены из среза и неполны. Показатель пересчитывается с долей
--    вакансий с требованием ДПО за полные месяцы сбора, это проверка, а не замена

alter table mart.training_coverage_adj
    add column if not exists count_error         numeric,
    add column if not exists training_error      numeric,
    add column if not exists check_from          date,
    add column if not exists check_to            date,
    add column if not exists check_dpo_vacancies integer,
    add column if not exists check_log2          numeric;

comment on column mart.training_coverage_adj.std_error is 'Стандартная ошибка log2_ratio: счётчики обученных и вакансий вместе с колебаниями обучения по годам, без ошибки обследования Росстата';
comment on column mart.training_coverage_adj.count_error is 'Часть ошибки от случайности счётчиков обученных и вакансий';
comment on column mart.training_coverage_adj.training_error is 'Часть ошибки от колебаний обучения по годам, стандартная ошибка среднего за три года в единицах log2';
comment on column mart.training_coverage_adj.check_from is 'Начало периода проверки, первый полный месяц ежедневного сбора вакансий';
comment on column mart.training_coverage_adj.check_to is 'Конец периода проверки, последний полный месяц';
comment on column mart.training_coverage_adj.check_dpo_vacancies is 'Вакансий с требованием ДПО за период проверки';
comment on column mart.training_coverage_adj.check_log2 is 'log2_ratio при доле вакансий с требованием ДПО за период проверки, медиана по субъектам, вошедшим в проверку';
