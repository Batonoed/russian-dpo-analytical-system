-- Справочные записи, на которые ссылаются проверки
INSERT INTO app.roles VALUES ('admin', 'Администратор', 'x'), ('analyst', 'Аналитик', 'x');
INSERT INTO meta.sources (code, name, description, access_method, data_format, update_frequency) VALUES ('minobr_1pk', 'Своды 1-ПК', 'x', 'file_archive', 'xlsx', 'year');
INSERT INTO core.territories VALUES ('RU', 'country', 'Российская Федерация', NULL, NULL), ('77', 'region', 'г. Москва', '7700000000000', 'RU');
INSERT INTO meta.load_runs (source_code, trigger_type, status, finished_at) VALUES ('minobr_1pk', 'schedule', 'success', now());
INSERT INTO raw.files (source_code, run_id, url, file_name, sha256, size_bytes, storage_path) VALUES ('minobr_1pk', 1, 'https://example.org/1pk.zip', '1pk.zip', REPEAT('a', 64), 100, 'files/1pk.zip');
INSERT INTO core.form_versions (form_code, signature, valid_from_year, valid_to_year, created_run_id) VALUES ('1-ПК', 'sig1', 2021, 2025, 1);
INSERT INTO core.form_sections VALUES (1, '2.1', 'Раздел 2.1', 'человек', 1);
INSERT INTO core.form_rows VALUES (1, '2.1', 1, 'Всего', 0);
INSERT INTO core.form_columns VALUES (1, '2.1', 3, 'Обучено');
INSERT INTO core.form_submissions (year, territory_code, version_id, file_id, workbook_name, run_id) VALUES (2024, '77', 1, 1, 'Москва.xlsx', 1);
INSERT INTO meta.quality_rules (code, name, check_type, target_object, description, creates_quarantine) VALUES ('pk_sum', 'Сумма строк', 'control_ratio', 'core.form_1pk_values', 'x', TRUE);

-- T01. Новый логин принимается
INSERT INTO app.users (login, password_hash, role_code) VALUES ('analyst1', 'h', 'analyst');

-- T01. Тот же логин в другом регистре отклоняется индексом users_login_uq
INSERT INTO app.users (login, password_hash, role_code) VALUES ('ANALYST1', 'h', 'analyst');

-- T02. Первая учётная запись администратора принимается
INSERT INTO app.users (login, password_hash, role_code) VALUES ('admin1', 'h', 'admin');

-- T02. Вторая учётная запись администратора отклоняется индексом users_single_admin_uq
INSERT INTO app.users (login, password_hash, role_code) VALUES ('admin2', 'h', 'admin');

-- T03. Пользователь с несуществующей ролью отклоняется внешним ключом users_role_code_fkey
INSERT INTO app.users (login, password_hash, role_code) VALUES ('guest1', 'h', 'guest');

-- T04. Ручная загрузка источника ставится в очередь
INSERT INTO meta.load_runs (source_code, trigger_type) VALUES ('minobr_1pk', 'manual');

-- T04. Вторая активная загрузка того же источника отклоняется индексом load_runs_single_active_uq
INSERT INTO meta.load_runs (source_code, trigger_type) VALUES ('minobr_1pk', 'schedule');

-- T05. Перевод загрузки в состояние «успешно» без времени завершения отклоняется ограничением load_runs_finished_chk
UPDATE meta.load_runs SET status = 'success' WHERE id = 2;

-- T06. Файл с той же контрольной суммой отклоняется индексом files_sha_uq
INSERT INTO raw.files (source_code, run_id, url, file_name, sha256, size_bytes, storage_path) VALUES ('minobr_1pk', 1, 'https://example.org/copy.zip', 'copy.zip', REPEAT('a', 64), 100, 'files/c.zip');

-- T07. Неотрицательное значение показателя 1-ПК принимается
INSERT INTO core.form_1pk_values (year, territory_code, section_code, row_no, col_no, value, version_id, first_run_id, last_run_id) VALUES (2024, '77', '2.1', 1, 3, 150, 1, 1, 1);

-- T07. Отрицательное значение отклоняется ограничением form_1pk_values_nonneg_chk
UPDATE core.form_1pk_values SET value = -5 WHERE year = 2024;

-- T08. Значение для отсутствующей строки бланка отклоняется внешним ключом на строки бланка
INSERT INTO core.form_1pk_values (year, territory_code, section_code, row_no, col_no, value, version_id, first_run_id, last_run_id) VALUES (2024, '77', '2.1', 99, 3, 10, 1, 1, 1);

-- T09. Отклонение записи с комментарием принимается
INSERT INTO meta.quarantine (rule_code, object_table, record_key, record_hash, record_snapshot, problem, status, decision_at, decision_comment) VALUES ('pk_sum', 'core.form_1pk_values', '{}', 'h1', '{}', 'x', 'rejected', now(), 'Опечатка в своде');

-- T09. Отклонение записи с пустым комментарием отклоняется ограничением quarantine_reject_comment_chk
INSERT INTO meta.quarantine (rule_code, object_table, record_key, record_hash, record_snapshot, problem, status, decision_at, decision_comment) VALUES ('pk_sum', 'core.form_1pk_values', '{}', 'h2', '{}', 'x', 'rejected', now(), '  ');

-- T10. Первый открытый случай по записи и правилу принимается
INSERT INTO meta.quarantine (rule_code, object_table, record_key, record_hash, record_snapshot, problem) VALUES ('pk_sum', 'core.form_1pk_values', '{}', 'h3', '{}', 'x');

-- T10. Второй открытый случай по той же записи и правилу отклоняется индексом quarantine_open_uq
INSERT INTO meta.quarantine (rule_code, object_table, record_key, record_hash, record_snapshot, problem) VALUES ('pk_sum', 'core.form_1pk_values', '{}', 'h3', '{}', 'x');

-- T11. Вакансия с верхней границей зарплаты не ниже нижней принимается
INSERT INTO core.vacancies (vacancy_id, date_modify, territory_code, salary_min, salary_max, requires_dpo, first_seen_at, last_seen_at, first_run_id, last_run_id) VALUES ('v1', now(), '77', 50000, 80000, TRUE, now(), now(), 1, 1);

-- T11. Вакансия с верхней границей зарплаты ниже нижней отклоняется ограничением vacancies_salary_order_chk
INSERT INTO core.vacancies (vacancy_id, date_modify, territory_code, salary_min, salary_max, requires_dpo, first_seen_at, last_seen_at, first_run_id, last_run_id) VALUES ('v2', now(), '77', 80000, 50000, FALSE, now(), now(), 1, 1);

-- T12. ИНН индивидуального предпринимателя не сохраняется, запись отклоняется ограничением vacancies_ie_pii_chk
INSERT INTO core.vacancies (vacancy_id, date_modify, employer_is_ie, employer_inn, requires_dpo, first_seen_at, last_seen_at, first_run_id, last_run_id) VALUES ('v3', now(), TRUE, '123456789012', FALSE, now(), now(), 1, 1);

-- T13. Праздничный день с признаком рабочего отклоняется ограничением calendar_days_workday_chk
INSERT INTO core.calendar_days (day, day_type, is_workday, is_official, last_run_id) VALUES ('2026-01-01', 'holiday', TRUE, TRUE, 1);

-- T14. Режим доступа internet отклоняется ограничением settings_access_mode_chk
INSERT INTO app.settings (key, value) VALUES ('server.access_mode', '"internet"');

-- T15. Узел происхождения для проверки связи с самим собой
INSERT INTO meta.lineage_nodes (code, layer, name) VALUES ('n1', 'core', 'Узел');

-- T15. Связь узла с самим собой отклоняется ограничением lineage_edges_self_chk
INSERT INTO meta.lineage_edges VALUES ('n1', 'n1', 'x');

-- T16. Удаление источника с загрузками запрещено правилом RESTRICT
DELETE FROM meta.sources WHERE code = 'minobr_1pk';

-- T17. Запись аудита для пользователя analyst1
INSERT INTO app.audit_log (user_id, user_login, action) SELECT id, login, 'login' FROM app.users WHERE login = 'analyst1';

-- T17. Удаление пользователя обнуляет ссылку в аудите по правилу SET NULL
DELETE FROM app.users WHERE login = 'analyst1';

-- T17. Запись аудита сохранилась с пустой ссылкой на пользователя
SELECT COUNT(*) || ' записей, user_id = ' || COALESCE(MAX(user_id)::text, 'NULL') FROM app.audit_log;

-- T18. Временный раздел бланка со строкой
INSERT INTO core.form_sections VALUES (1, '9.9', 'Тестовый раздел', NULL, 99);
INSERT INTO core.form_rows VALUES (1, '9.9', 1, 'Строка', 0);

-- T18. Удаление раздела удаляет его строки по правилу CASCADE
DELETE FROM core.form_sections WHERE section_code = '9.9';

-- T18. Строк удалённого раздела не осталось
SELECT COUNT(*) || ' строк раздела 9.9 осталось' FROM core.form_rows WHERE section_code = '9.9';
