-- ДПО Аналитика. Тексты справочников и описаний из уже применённых скриптов, которые меняются только здесь.

-- Описания таблиц и столбцов
comment on table stg.cbr_key_rate is 'Разобранные ответы Банка России по ключевой ставке';
comment on table mart.source_health is 'Состояние источников (свежесть, доля ошибок и отклонений)';
comment on table mart.data_status is 'Состояние данных (последний полный день публикаций вакансий, год 1-ПК, период спроса)';
comment on table meta.quarantine is 'Карантин записей, не прошедших проверки';
comment on table core.calendar_days is 'Производственный календарь (рабочие, выходные, праздничные и сокращённые дни)';
comment on column core.vacancies.requires_dpo is 'Требуется ДПО (повышение квалификации, переподготовка, сертификат или аккредитация специалиста, медицинская должность)';
comment on column core.vacancies.requires_training is 'Требуется профобучение или допуск (удостоверение рабочей профессии, группа по электробезопасности, аттестация НАКС и по промбезопасности)';
comment on table mart.training_coverage is 'Обеспеченность обучением, то есть обученных по 1-ПК на одну ДПО-вакансию относительно медианы субъектов по разделу ОКВЭД';
comment on column mart.training_coverage.log2_ratio is 'log2(обученных на вакансию / медиана субъектов по разделу). Значение −1 означает вдвое меньше типичного субъекта, пусто – обученных нет';
comment on column mart.training_coverage.rank_in_section is 'Место субъекта в разделе, 1 – самая высокая обеспеченность';
comment on table mart.alignment_index is 'Различие структуры обучения и спроса по разделам ОКВЭД. Справочно, отражает в основном долю здравоохранения в спросе';

update core.specialisation_okved set note = 'Лесозаготовки относятся к разделу A, переработка к разделу C. Преобладает переработка'
 where specialisation = 'Лесная, деревообрабатывающая, целлюлозно-бумажная промышленность';
update core.specialisation_okved set note = 'Деятельность по обеспечению безопасности относится к разделу N'
 where specialisation = 'Безопасность, службы охраны';
update core.specialisation_okved set note = 'Деятельность по трудоустройству и подбору персонала относится к разделу N'
 where specialisation = 'Кадровая служба, управление персоналом';
update core.specialisation_okved set note = 'Салоны красоты относятся к разделу S. Преобладает спорт'
 where specialisation = 'Спорт, фитнес, салоны красоты';

-- Описания встроенных правил качества
update meta.quality_rules set description = 'Вакансии с одинаковыми ИНН работодателя, должностью, регионом, зарплатой и адресом, опубликованные в пределах 60 дней, считаются одной вакансией. Регистр букв не учитывается. Повторы исключаются из витрин'
 where code = 'vac_duplicates';
update meta.quality_rules set description = 'Минимальная зарплата не больше 1 млн руб., максимальная не больше 3 млн руб.'
 where code = 'vac_salary_range';
update meta.quality_rules set description = 'Уровни безработицы и занятости от 0 до 100 %, численности не отрицательны'
 where code = 'labour_value_range';

-- Названия соотношений из подписей бланка в новом формате
update meta.quality_rules
   set name = regexp_replace(name, '(раздел [0-9.]+): ', '\1, '),
       description = regexp_replace(description, '^Извлечено из подписи бланка: ', 'Извлечено из подписи бланка '),
       params = jsonb_set(params, '{expression}', to_jsonb(regexp_replace(params ->> 'expression', '^(раздел [0-9.]+): ', '\1, ')))
 where origin = 'form_caption' and (name ~ 'раздел [0-9.]+: ' or description like 'Извлечено из подписи бланка: %');

-- Снимок случая обновляется вместе с правилом, иначе решённые случаи не узнаются и создаются заново
update meta.quarantine
   set record_snapshot = jsonb_set(record_snapshot, '{rule}', to_jsonb(regexp_replace(record_snapshot ->> 'rule', '^(раздел [0-9.]+): ', '\1, ')))
 where record_snapshot ? 'rule' and record_snapshot ->> 'rule' ~ '^раздел [0-9.]+: ';
update meta.quarantine
   set problem = regexp_replace(regexp_replace(regexp_replace(regexp_replace(problem,
                 '^(раздел [0-9.]+): ', '\1, '),
                 ': (итог|свод по РФ|значение) ', ' – \1 '),
                 '(вне допустимого диапазона): ', '\1, '),
                 '^Недопустимая дата публикации: ', 'Недопустимая дата публикации ')
 where problem ~ '^(раздел [0-9.]+): |: (итог|свод по РФ|значение) |вне допустимого диапазона: |^Недопустимая дата публикации: ';

update core.labour_indicators set description = 'Выборочное обследование рабочей силы, среднее за три месяца. Период – последний месяц окна'
 where code = 'unemployed_3m';
