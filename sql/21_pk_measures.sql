-- ДПО Аналитика. Сверки свода 1-ПК между уровнями и правила расчёта витрин.
-- Показатели заданы кодами справочника, поэтому правило одинаково считается за 2019–2025 годы.

-- Сверки между уровнями. Включение правила, заданное методистом, не меняется
insert into meta.quality_rules (code, name, check_type, target_object, description, severity, params, creates_quarantine) values
    ('pk_regions_sum_ru', 'Сумма субъектов равна своду по РФ', 'control_ratio', 'core.form_1pk_values',
     'Для каждого показателя 1-ПК во всех разделах сумма значений по субъектам совпадает со сводом по Российской Федерации. Пустое поле ввода считается нулём',
     'warning', '{"level": "regions_to_ru"}', true),
    ('pk_districts_sum_ru', 'Сумма федеральных округов равна своду по РФ', 'control_ratio', 'core.form_1pk_values',
     'Для каждого показателя 1-ПК сумма значений по восьми федеральным округам совпадает со сводом по Российской Федерации. Пустое поле ввода считается нулём',
     'warning', '{"level": "districts_to_ru"}', true),
    ('pk_regions_sum_district', 'Сумма субъектов округа равна своду по округу', 'control_ratio', 'core.form_1pk_values',
     'Для каждого показателя 1-ПК сумма значений по субъектам федерального округа совпадает со сводом по округу. Состав округов берётся из справочника территорий',
     'warning', '{"level": "regions_to_district"}', true)
on conflict (code) do update set name = excluded.name, description = excluded.description, params = excluded.params,
                                 creates_quarantine = excluded.creates_quarantine;

-- Правила витрин
delete from mart.dim_pk_measure;

-- Структура обучения. trained = Σ plus − Σ minus, share = trained / Σ den
insert into mart.dim_pk_measure (mart, group_code, group_name, item_code, item_name, program, unit, sort_order, plus_codes, minus_codes, den_codes)
values
    ('structure', 'program', 'Виды программ', 'pk', 'Повышение квалификации', 'all', 'человек', 101, '{s2_1_r01_c04}', '{}', '{s2_1_r01_c03}'),
    ('structure', 'program', 'Виды программ', 'pp', 'Профессиональная переподготовка', 'all', 'человек', 102, '{s2_1_r01_c05}', '{}', '{s2_1_r01_c03}'),
    ('structure', 'program', 'Виды программ', 'pp_new_qualification', 'Переподготовка с присвоением новой квалификации', 'all', 'человек', 103, '{s2_1_r01_c06}', '{}', '{s2_1_r01_c03}'),
    ('structure', 'sex', 'Пол', 'women', 'Женщины', 'all', 'человек', 501, '{s2_4_r02_c03}', '{}', '{s2_4_r01_c03}'),
    ('structure', 'sex', 'Пол', 'men', 'Мужчины', 'all', 'человек', 502, '{s2_4_r01_c03}', '{s2_4_r02_c03}', '{s2_4_r01_c03}'),
    ('structure', 'sex', 'Пол', 'women', 'Женщины', 'pk', 'человек', 501, '{s2_4_r04_c03}', '{}', '{s2_4_r03_c03}'),
    ('structure', 'sex', 'Пол', 'men', 'Мужчины', 'pk', 'человек', 502, '{s2_4_r03_c03}', '{s2_4_r04_c03}', '{s2_4_r03_c03}'),
    ('structure', 'sex', 'Пол', 'women', 'Женщины', 'pp', 'человек', 501, '{s2_4_r06_c03}', '{}', '{s2_4_r05_c03}'),
    ('structure', 'sex', 'Пол', 'men', 'Мужчины', 'pp', 'человек', 502, '{s2_4_r05_c03}', '{s2_4_r06_c03}', '{s2_4_r05_c03}');

-- Категории слушателей (раздел 2.1)
insert into mart.dim_pk_measure (mart, group_code, group_name, item_code, item_name, program, unit, sort_order, plus_codes, den_codes)
select 'structure', 'category', 'Категории слушателей', c.item, c.name, p.program, 'человек', 200 + c.sort,
       array[format('s2_1_r%s_c%s', c.row_no, p.col)], array[format('s2_1_r01_c%s', p.col)]
  from (values ('enterprises', 'Работники предприятий и организаций', '02', 1),
               ('education', 'Работники образовательных организаций', '04', 2),
               ('civil_service', 'Государственные гражданские служащие', '19', 3),
               ('municipal', 'Муниципальные служащие', '21', 4),
               ('military', 'Уволенные с военной службы', '22', 5),
               ('unemployed', 'Незанятые по направлению службы занятости', '23', 6),
               ('students_spo', 'Студенты СПО', '25', 7),
               ('students_vo', 'Студенты вузов', '26', 8),
               ('other', 'Другие', '27', 9)) c(item, name, row_no, sort)
 cross join (values ('all', '03'), ('pk', '04'), ('pp', '05')) p(program, col);

-- Источники финансирования (раздел 2.2), графы 4–10 для ПК и 12–18 для ПП
insert into mart.dim_pk_measure (mart, group_code, group_name, item_code, item_name, program, unit, sort_order, plus_codes, den_codes)
select 'structure', 'financing', 'Источники финансирования', f.item, f.name, p.program, 'человек', 300 + f.sort,
       case p.program when 'pk' then array[format('s2_2_r01_c%s', f.pk_col)]
                      when 'pp' then array[format('s2_2_r01_c%s', f.pp_col)]
                      else array[format('s2_2_r01_c%s', f.pk_col), format('s2_2_r01_c%s', f.pp_col)] end,
       case p.program when 'pk' then '{s2_2_r01_c03}'::text[] when 'pp' then '{s2_2_r01_c11}'::text[]
                      else '{s2_2_r01_c03,s2_2_r01_c11}'::text[] end
  from (values ('federal', 'Федеральный бюджет', '04', '12', 1),
               ('regional', 'Бюджет субъекта РФ', '05', '13', 2),
               ('local', 'Местный бюджет', '06', '14', 3),
               ('individuals', 'Физические лица по договорам', '08', '16', 4),
               ('legal_entities', 'Юридические лица по договорам', '09', '17', 5),
               ('own_funds', 'Собственные средства организации', '10', '18', 6)) f(item, name, pk_col, pp_col, sort)
 cross join (values ('all'), ('pk'), ('pp')) p(program);

-- Возраст (раздел 2.4), строка 01 – все, 03 – ПК, 05 – ПП
insert into mart.dim_pk_measure (mart, group_code, group_name, item_code, item_name, program, unit, sort_order, plus_codes, den_codes)
select 'structure', 'age', 'Возраст', a.item, a.name, p.program, 'человек', 400 + a.sort,
       array[format('s2_4_r%s_c%s', p.row_no, a.col)], array[format('s2_4_r%s_c03', p.row_no)]
  from (values ('under_25', 'Моложе 25 лет', '04', 1), ('25_29', '25–29 лет', '05', 2), ('30_34', '30–34 года', '06', 3),
               ('35_39', '35–39 лет', '07', 4), ('40_44', '40–44 года', '08', 5), ('45_49', '45–49 лет', '09', 6),
               ('50_54', '50–54 года', '10', 7), ('55_59', '55–59 лет', '11', 8), ('60_64', '60–64 года', '12', 9),
               ('65_plus', '65 лет и старше', '13', 10)) a(item, name, col, sort)
 cross join (values ('all', '01'), ('pk', '03'), ('pp', '05')) p(program, row_no);

-- Образование слушателей (раздел 2.1, строки 28–29)
insert into mart.dim_pk_measure (mart, group_code, group_name, item_code, item_name, program, unit, sort_order, plus_codes, minus_codes, den_codes)
select 'structure', 'education', 'Образование слушателей', e.item, e.name, p.program, 'человек', 600 + e.sort,
       case e.item when 'other' then base.codes else array[format('s2_1_r%s_c%s', e.row_no, p.col)] end,
       case e.item when 'other' then array[format('s2_1_r28_c%s', p.col), format('s2_1_r29_c%s', p.col)] else '{}'::text[] end,
       base.codes
  from (values ('spo', 'Среднее профессиональное', '28', 1), ('higher', 'Высшее', '29', 2), ('other', 'Иное', null, 3)) e(item, name, row_no, sort)
 cross join (values ('all', '03'), ('pk', '04'), ('pp', '05')) p(program, col)
 cross join lateral (select array_agg(format('s2_1_r%s_c%s', r, p.col) order by r) as codes
                       from unnest(array['02', '04', '19', '21', '22', '23', '27']) r) base;

-- Формы реализации (раздел 1.3). Доли пересекаются
insert into mart.dim_pk_measure (mart, group_code, group_name, item_code, item_name, program, unit, sort_order, plus_codes, den_codes)
select 'structure', 'delivery', 'Формы реализации', d.item, d.name, p.program, 'человек', 700 + d.sort,
       array(select format('s1_3_r%s_c%s', r, d.col) from unnest(p.rows_no) r),
       array(select format('s1_3_r%s_c05', r) from unnest(p.rows_no) r)
  from (values ('elearning', 'С электронным обучением или ДОТ', '14', 1),
               ('elearning_only', 'Только электронное обучение или ДОТ', '15', 2),
               ('network', 'В сетевой форме', '07', 3)) d(item, name, col, sort)
 cross join (values ('all', array['01', '02']), ('pk', array['01']), ('pp', array['02'])) p(program, rows_no);

-- Ресурсы организаций, value = Σ plus
insert into mart.dim_pk_measure (mart, group_code, group_name, item_code, item_name, unit, sort_order, plus_codes) values
    ('resource', 'organizations', 'Организации', 'orgs_total', 'Организации, отчитавшиеся по форме 1-ПК', 'единиц', 101,
     '{s1_1_r01_c03,s1_1_r02_c03,s1_1_r03_c03,s1_1_r04_c03,s1_1_r05_c03,s1_1_r06_c03,s1_1_r07_c03,s1_1_r08_c03,s1_1_r09_c03,s1_1_r10_c03}'),
    ('resource', 'organizations', 'Организации', 'orgs_dpo', 'Организации ДПО и их филиалы', 'единиц', 102, '{s1_1_r01_c03,s1_1_r02_c03}'),
    ('resource', 'organizations', 'Организации', 'orgs_licensed', 'С лицензией на образовательную деятельность', 'единиц', 103, '{s1_2_r01_c03}'),
    ('resource', 'organizations', 'Организации', 'orgs_e_environment', 'С электронной образовательной средой', 'единиц', 104, '{s1_3_r03_c03}'),
    ('resource', 'organizations', 'Организации', 'programs_total', 'Реализовано программ', 'единиц', 105, '{s1_3_r01_c03,s1_3_r02_c03}'),
    ('resource', 'personnel', 'Персонал', 'staff_total', 'Работники списочного состава', 'человек', 201, '{s3_1_r01_c03}'),
    ('resource', 'personnel', 'Персонал', 'staff_fte', 'Работники в пересчёте на полную занятость', 'единиц', 202, '{s3_1_r01_c16}'),
    ('resource', 'personnel', 'Персонал', 'staff_higher_education', 'Работники с высшим образованием', 'человек', 203, '{s3_1_r01_c04}'),
    ('resource', 'personnel', 'Персонал', 'staff_women', 'Женщины', 'человек', 204, '{s3_1_r01_c15}'),
    ('resource', 'personnel', 'Персонал', 'teaching_staff', 'Профессорско-преподавательский состав', 'человек', 205, '{s3_1_r07_c03}'),
    ('resource', 'personnel', 'Персонал', 'experts_practitioners', 'Эксперты-практики', 'человек', 206, '{s3_1_r01_c14}'),
    ('resource', 'personnel', 'Персонал', 'external_part_timers', 'Внешние совместители', 'человек', 207, '{s3_3_1_r01_c03}'),
    ('resource', 'personnel', 'Персонал', 'civil_contracts', 'Работающие по договорам гражданско-правового характера', 'человек', 208, '{s3_4_r01_c03}'),
    ('resource', 'it', 'Информационные технологии', 'pc_total', 'Персональные компьютеры', 'штук', 301, '{s5_1_r01_c03}'),
    ('resource', 'it', 'Информационные технологии', 'pc_teaching', 'Компьютеры в учебных целях', 'штук', 302, '{s5_1_r01_c04}'),
    ('resource', 'it', 'Информационные технологии', 'pc_internet', 'Компьютеры с доступом к Интернету', 'штук', 303, '{s5_1_r05_c03}'),
    ('resource', 'it', 'Информационные технологии', 'projectors', 'Мультимедийные проекторы', 'штук', 304, '{s5_1_r10_c03}'),
    ('resource', 'it', 'Информационные технологии', 'orgs_fast_internet', 'Организации с Интернетом 100 Мбит/с и выше', 'единиц', 305, '{s5_3_r01_c10}'),
    ('resource', 'it', 'Информационные технологии', 'digital_costs', 'Затраты на цифровые технологии', 'тыс. руб.', 306, '{s6_4_r01_c03}'),
    ('resource', 'finance', 'Финансы', 'income_total', 'Поступило средств, всего', 'тыс. руб.', 401, '{s6_1_r01_c03}'),
    ('resource', 'finance', 'Финансы', 'income_dpo', 'Поступило за обучение по ДПП', 'тыс. руб.', 402, '{s6_1_r01_c07}'),
    ('resource', 'finance', 'Финансы', 'income_dpo_budget', 'За обучение по ДПП из бюджетов', 'тыс. руб.', 403, '{s6_1_r02_c07}'),
    ('resource', 'finance', 'Финансы', 'income_dpo_organizations', 'За обучение по ДПП от организаций', 'тыс. руб.', 404, '{s6_1_r06_c07}'),
    ('resource', 'finance', 'Финансы', 'income_dpo_population', 'За обучение по ДПП от населения', 'тыс. руб.', 405, '{s6_1_r07_c07}'),
    ('resource', 'finance', 'Финансы', 'expenses_total', 'Расходы, всего', 'тыс. руб.', 406, '{s6_2_r01_c03}'),
    ('resource', 'finance', 'Финансы', 'labour_costs', 'Оплата труда и начисления', 'тыс. руб.', 407, '{s6_2_r02_c03}'),
    ('resource', 'finance', 'Финансы', 'wage_fund', 'Фонд начисленной заработной платы', 'тыс. руб.', 408, '{s6_3_r01_c05}'),
    ('resource', 'property', 'Имущество', 'fixed_assets', 'Основные фонды', 'тыс. руб.', 501, '{s4_1_r01_c03}'),
    ('resource', 'property', 'Имущество', 'computers_value', 'Вычислительная техника', 'тыс. руб.', 502, '{s4_1_r06_c03}'),
    ('resource', 'property', 'Имущество', 'floor_area', 'Общая площадь зданий', 'кв. м', 503, '{s4_3_r01_c03}'),
    ('resource', 'property', 'Имущество', 'teaching_area', 'Площадь зданий для обучения', 'кв. м', 504, '{s4_3_r02_c03}'),
    ('resource', 'property', 'Имущество', 'training_workplaces', 'Учебные места в мастерских и на полигонах', 'мест', 505, '{s4_3_r16_c03}'),
    ('resource', 'property', 'Имущество', 'simulators', 'Тренажёрно-обучающие комплексы', 'штук', 506, '{s4_3_r18_c03}');

-- Параметры имитационной модели, value = scale × (Σ plus − Σ minus) / Σ den
insert into mart.dim_pk_measure (mart, group_code, group_name, item_code, item_name, unit, sort_order, plus_codes, den_codes, scale, description) values
    ('param', 'flow', 'Поток обучения', 'n_orgs', 'Число организаций', 'единиц', 101,
     '{s1_1_r01_c03,s1_1_r02_c03,s1_1_r03_c03,s1_1_r04_c03,s1_1_r05_c03,s1_1_r06_c03,s1_1_r07_c03,s1_1_r08_c03,s1_1_r09_c03,s1_1_r10_c03}', '{}', 1,
     'Организации, отчитавшиеся по форме 1-ПК (сумма строк раздела 1.1)'),
    ('param', 'flow', 'Поток обучения', 'lambda_total', 'Обучено за год', 'человек в год', 102, '{s2_1_r01_c03}', '{}', 1,
     'Интенсивность потока обученных (раздел 2.1, строка 01, графа 3)'),
    ('param', 'flow', 'Поток обучения', 'lambda_pk', 'Обучено по программам повышения квалификации', 'человек в год', 103, '{s2_1_r01_c04}', '{}', 1, null),
    ('param', 'flow', 'Поток обучения', 'lambda_pp', 'Обучено по программам переподготовки', 'человек в год', 104, '{s2_1_r01_c05}', '{}', 1, null),
    ('param', 'flow', 'Поток обучения', 'share_pp', 'Доля переподготовки в потоке', 'доля', 105, '{s2_1_r01_c05}', '{s2_1_r01_c03}', 1, null),
    ('param', 'flow', 'Поток обучения', 'learners_avg', 'Среднегодовая численность обучающихся', 'человек', 106, '{s2_1_r32_c03}', '{}', 1,
     'Раздел 2.1, строка 32'),
    ('param', 'flow', 'Поток обучения', 'duration_days', 'Средняя длительность обучения', 'дней', 107, '{s2_1_r32_c03}', '{s2_1_r01_c03}', 365,
     'Закон Литтла, W = L / λ. Среднегодовая численность обучающихся, делённая на число обученных за год, в днях'),
    ('param', 'flow', 'Поток обучения', 'trained_per_org', 'Обучено на одну организацию', 'человек в год', 108, '{s2_1_r01_c03}',
     '{s1_1_r01_c03,s1_1_r02_c03,s1_1_r03_c03,s1_1_r04_c03,s1_1_r05_c03,s1_1_r06_c03,s1_1_r07_c03,s1_1_r08_c03,s1_1_r09_c03,s1_1_r10_c03}', 1, null),
    ('param', 'flow', 'Поток обучения', 'programs_pk', 'Программ повышения квалификации', 'единиц', 109, '{s1_3_r01_c03}', '{}', 1, null),
    ('param', 'flow', 'Поток обучения', 'programs_pp', 'Программ переподготовки', 'единиц', 110, '{s1_3_r02_c03}', '{}', 1, null),
    ('param', 'flow', 'Поток обучения', 'trained_per_program_pk', 'Обучено на одну программу ПК', 'человек', 111, '{s1_3_r01_c05}', '{s1_3_r01_c03}', 1, null),
    ('param', 'flow', 'Поток обучения', 'trained_per_program_pp', 'Обучено на одну программу ПП', 'человек', 112, '{s1_3_r02_c05}', '{s1_3_r02_c03}', 1, null),
    ('param', 'learners', 'Состав слушателей', 'share_women', 'Доля женщин', 'доля', 201, '{s2_1_r01_c10}', '{s2_1_r01_c03}', 1, null),
    ('param', 'learners', 'Состав слушателей', 'share_age_under_35', 'Доля моложе 35 лет', 'доля', 202, '{s2_4_r01_c04,s2_4_r01_c05,s2_4_r01_c06}', '{s2_4_r01_c03}', 1, null),
    ('param', 'learners', 'Состав слушателей', 'share_age_35_54', 'Доля 35–54 лет', 'доля', 203, '{s2_4_r01_c07,s2_4_r01_c08,s2_4_r01_c09,s2_4_r01_c10}', '{s2_4_r01_c03}', 1, null),
    ('param', 'learners', 'Состав слушателей', 'share_age_55_plus', 'Доля 55 лет и старше', 'доля', 204, '{s2_4_r01_c11,s2_4_r01_c12,s2_4_r01_c13}', '{s2_4_r01_c03}', 1, null),
    ('param', 'learners', 'Состав слушателей', 'share_elearning', 'Доля обученных с электронным обучением или ДОТ', 'доля', 205, '{s1_3_r01_c14,s1_3_r02_c14}', '{s1_3_r01_c05,s1_3_r02_c05}', 1, null),
    ('param', 'financing', 'Финансирование обучения', 'pk_share_budget', 'ПК за счёт бюджетов', 'доля', 301, '{s2_2_r01_c04,s2_2_r01_c05,s2_2_r01_c06}', '{s2_2_r01_c03}', 1, null),
    ('param', 'financing', 'Финансирование обучения', 'pk_share_individuals', 'ПК за счёт физических лиц', 'доля', 302, '{s2_2_r01_c08}', '{s2_2_r01_c03}', 1, null),
    ('param', 'financing', 'Финансирование обучения', 'pk_share_legal_entities', 'ПК за счёт юридических лиц', 'доля', 303, '{s2_2_r01_c09}', '{s2_2_r01_c03}', 1, null),
    ('param', 'financing', 'Финансирование обучения', 'pk_share_own_funds', 'ПК за счёт собственных средств организации', 'доля', 304, '{s2_2_r01_c10}', '{s2_2_r01_c03}', 1, null),
    ('param', 'financing', 'Финансирование обучения', 'pp_share_budget', 'ПП за счёт бюджетов', 'доля', 305, '{s2_2_r01_c12,s2_2_r01_c13,s2_2_r01_c14}', '{s2_2_r01_c11}', 1, null),
    ('param', 'financing', 'Финансирование обучения', 'pp_share_individuals', 'ПП за счёт физических лиц', 'доля', 306, '{s2_2_r01_c16}', '{s2_2_r01_c11}', 1, null),
    ('param', 'financing', 'Финансирование обучения', 'pp_share_legal_entities', 'ПП за счёт юридических лиц', 'доля', 307, '{s2_2_r01_c17}', '{s2_2_r01_c11}', 1, null),
    ('param', 'financing', 'Финансирование обучения', 'pp_share_own_funds', 'ПП за счёт собственных средств организации', 'доля', 308, '{s2_2_r01_c18}', '{s2_2_r01_c11}', 1, null),
    ('param', 'resources', 'Ресурсы', 'staff_total', 'Работники списочного состава', 'человек', 401, '{s3_1_r01_c03}', '{}', 1, null),
    ('param', 'resources', 'Ресурсы', 'teaching_staff', 'Профессорско-преподавательский состав', 'человек', 402, '{s3_1_r07_c03}', '{}', 1, null),
    ('param', 'resources', 'Ресурсы', 'trainees_per_staff', 'Обучено на одного работника', 'человек в год', 403, '{s2_1_r01_c03}', '{s3_1_r01_c03}', 1, null),
    ('param', 'resources', 'Ресурсы', 'trainees_per_teacher', 'Обучено на одного преподавателя ППС', 'человек в год', 404, '{s2_1_r01_c03}', '{s3_1_r07_c03}', 1, null),
    ('param', 'resources', 'Ресурсы', 'pc_per_100_trainees', 'Учебных компьютеров на 100 обученных за год', 'штук', 405, '{s5_1_r01_c04}', '{s2_1_r01_c03}', 100, null),
    ('param', 'economics', 'Экономика', 'income_dpo_per_trainee', 'Поступления за ДПП на одного обученного', 'тыс. руб.', 501, '{s6_1_r01_c07}', '{s2_1_r01_c03}', 1,
     'Раздел 6.1, строка 01, графа 7, делённая на число обученных за год'),
    ('param', 'economics', 'Экономика', 'income_dpo_share_budget', 'Доля бюджетов в поступлениях за ДПП', 'доля', 502, '{s6_1_r02_c07}', '{s6_1_r01_c07}', 1, null),
    ('param', 'economics', 'Экономика', 'income_dpo_share', 'Доля ДПП во всех поступлениях организаций', 'доля', 503, '{s6_1_r01_c07}', '{s6_1_r01_c03}', 1, null),
    ('param', 'economics', 'Экономика', 'wage_per_employee', 'Фонд заработной платы на одного работника', 'тыс. руб. в год', 504, '{s6_3_r01_c05}', '{s6_3_r01_c03}', 1, null);
