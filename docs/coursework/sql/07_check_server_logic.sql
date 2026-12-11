-- Даты выводятся по московскому времени
SET TIME ZONE INTERVAL '+03:00' HOUR TO MINUTE;

-- F1. Расхождение итога и слагаемых свода Татарстана за 2024 год, графа 3. Корректный сценарий
SELECT meta.control_sum_deviation(2024, '16', '2.1', 'rows_sum', 1, ARRAY[2, 3], 3);

-- F1. Тот же свод за 2023 год, соотношение выполнено. Корректный сценарий
SELECT meta.control_sum_deviation(2023, '16', '2.1', 'rows_sum', 1, ARRAY[2, 3], 3);

-- F1. Свод за год, которого нет в базе. Корректный сценарий
SELECT COALESCE(meta.control_sum_deviation(2019, '16', '2.1', 'rows_sum', 1, ARRAY[2, 3], 3)::TEXT, 'NULL');

-- F2. Допуск на округление для итога 122 385 и для итога 100. Корректный сценарий
SELECT meta.control_tolerance(122385), meta.control_tolerance(100);

-- F3. Статус правила по числу нарушений и серьёзности. Корректный сценарий
SELECT meta.quality_status(0, 'error'), meta.quality_status(3, 'error'), meta.quality_status(3, 'warning');

-- F4. Пользователь приложения текущей транзакции. Корректный сценарий
BEGIN;
SELECT set_config('dpo.user_id', '3', true);
SELECT meta.current_app_user();
COMMIT;

-- F5. Создание первого администратора в заполненной системе. Ожидается ошибка «Первичная настройка уже выполнена»
SELECT app.create_first_admin('admin2', '$argon2id$x');

-- P1. Состояние до запуска проверок. Корректный сценарий
SELECT COUNT(*) FROM meta.quality_runs;
SELECT status, COUNT(*) FROM meta.quarantine GROUP BY status ORDER BY status;

-- P1. Подготовка нового нарушения у tv-0003 и устранённого у tv-0009. Корректный сценарий
UPDATE core.vacancies SET work_places = 800 WHERE vacancy_id = 'tv-0003';
UPDATE core.vacancies SET work_places = 50 WHERE vacancy_id = 'tv-0009';

-- P1. Запуск проверок методистом после загрузки 13. Корректный сценарий
CALL meta.run_quality_checks(13, 3);
SELECT id, load_run_id, started_by, rules_checked, rules_failed, new_quarantine, resolved_quarantine FROM meta.quality_runs ORDER BY id DESC LIMIT 1;

-- P1. Итоги правил в новом прогоне. Корректный сценарий
SELECT res.rule_code, res.status, res.checked_count, res.failed_count FROM meta.quality_results AS res WHERE res.quality_run_id = (SELECT MAX(id) FROM meta.quality_runs) AND res.status <> 'passed' ORDER BY res.status, res.rule_code;

-- P1. Новые и закрытые случаи карантина. Корректный сценарий
SELECT q.id, q.rule_code, q.record_key ->> 'vacancy_id', q.status FROM meta.quarantine AS q WHERE q.quality_run_id = (SELECT MAX(id) FROM meta.quality_runs) OR q.status = 'resolved' ORDER BY q.id;

-- P2. Повторный запуск не создаёт дублей случаев. Корректный сценарий
CALL meta.run_quality_checks(NULL, 3);
SELECT new_quarantine, resolved_quarantine FROM meta.quality_runs ORDER BY id DESC LIMIT 1;

-- P3. Запуск с несуществующей загрузкой. Ожидается ошибка «insert or update on table "quality_runs" violates foreign key constraint "quality_runs_load_run_id_fkey"»
CALL meta.run_quality_checks(999, 3);

-- P3. Частичных записей после ошибки не осталось. Корректный сценарий
SELECT COUNT(*) FROM meta.quality_runs;
SELECT COUNT(*) FROM meta.quality_runs WHERE load_run_id = 999;

-- T1. Отмена выполняющейся загрузки 21. Корректный сценарий
UPDATE meta.load_runs SET status = 'cancelled' WHERE id = 21;
SELECT id, status, finished_at IS NOT NULL FROM meta.load_runs WHERE id = 21;

-- T1. Возврат завершённой загрузки 13 в состояние «выполняется». Ожидается ошибка «Недопустимый переход состояния загрузки: success → running»
UPDATE meta.load_runs SET status = 'running' WHERE id = 13;

-- T2. Методист 3 берёт случай 2 в работу. Корректный сценарий
BEGIN;
SELECT set_config('dpo.user_id', '3', true);
UPDATE meta.quarantine SET status = 'in_review' WHERE id = 2;
COMMIT;
SELECT id, status, assigned_to FROM meta.quarantine WHERE id = 2;
SELECT old_status, new_status, changed_by FROM meta.quarantine_history WHERE quarantine_id = 2 ORDER BY id;

-- T2. Методист 3 исправляет значение случая 2. Корректный сценарий
BEGIN;
SELECT set_config('dpo.user_id', '3', true);
UPDATE meta.quarantine SET status = 'corrected', corrected_value = 26391, decision_comment = 'Итог пересчитан по слагаемым' WHERE id = 2;
COMMIT;
SELECT id, status, decision_by, decision_at IS NOT NULL, corrected_value FROM meta.quarantine WHERE id = 2;
SELECT old_status, new_status, changed_by, comment FROM meta.quarantine_history WHERE quarantine_id = 2 ORDER BY id DESC LIMIT 1;

-- T3. Возврат отклонённого случая 3 в состояние «новый». Ожидается ошибка «Недопустимый переход состояния случая карантина: rejected → new»
UPDATE meta.quarantine SET status = 'new' WHERE id = 3;

-- T3. Изменение комментария к принятому решению по случаю 1. Ожидается ошибка «Решение по случаю карантина уже принято и не изменяется»
UPDATE meta.quarantine SET decision_comment = 'Другой комментарий' WHERE id = 1;

-- T3. Решение без пользователя приложения. Ожидается ошибка «Решение по карантину принимает пользователь системы»
UPDATE meta.quarantine SET status = 'accepted' WHERE id = 11;

-- T4. Удаление учётной записи администратора. Ожидается ошибка «Учётную запись администратора удалить нельзя»
DELETE FROM app.users WHERE login = 'admin';

-- T4. Блокировка администратора. Ожидается ошибка «Нельзя изменить роль или заблокировать администратора»
UPDATE app.users SET is_active = FALSE WHERE login = 'admin';

-- T4. Назначение аналитику роли администратора. Ожидается ошибка «Роль администратора назначить нельзя»
UPDATE app.users SET role_code = 'admin' WHERE login = 'an.kuznetsova';

-- T5. Смена пароля инженера завершает его сеансы. Корректный сценарий
SELECT COUNT(*) FROM app.sessions WHERE user_id = 2;
UPDATE app.users SET password_hash = '$argon2id$new' WHERE login = 'eng.petrova';
SELECT COUNT(*) FROM app.sessions WHERE user_id = 2;
SELECT COUNT(*) FROM app.sessions;
SELECT updated_at > created_at FROM app.users WHERE login = 'eng.petrova';

-- T6. Изменение вакансии обновляет время изменения. Корректный сценарий
SELECT updated_at::DATE FROM core.vacancies WHERE vacancy_id = 'tv-0001';
UPDATE core.vacancies SET closed_at = '2026-10-10 12:00+03' WHERE vacancy_id = 'tv-0001';
SELECT updated_at > now() - INTERVAL '1 minute' FROM core.vacancies WHERE vacancy_id = 'tv-0001';

-- F5. Создание первого администратора в пустой системе. Выполняется на базе без тестовых данных, корректный сценарий
INSERT INTO app.roles VALUES ('admin', 'Администратор', 'x'), ('analyst', 'Аналитик', 'x');
SELECT app.create_first_admin('admin', '$argon2id$x');
SELECT id, login, role_code FROM app.users;

-- F5. Повторный вызов после создания администратора. Выполняется на базе без тестовых данных, ожидается ошибка «Первичная настройка уже выполнена»
SELECT app.create_first_admin('admin2', '$argon2id$y');
