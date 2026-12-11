\set ON_ERROR_STOP off
\connect - dpo_app
-- Даты выводятся по московскому времени
SET TIME ZONE INTERVAL '+03:00' HOUR TO MINUTE;

-- A1. dpo_analyst. Просмотр реестра происхождения показателя. Разрешено
SET ROLE dpo_analyst;
SELECT e.from_code, e.to_code FROM meta.lineage_edges AS e WHERE e.to_code = 'ind.dpo_share';
RESET ROLE;

-- A2. dpo_analyst. Просмотр расчётов прогноза. Разрешено
SET ROLE dpo_analyst;
SELECT id, status, selected_model FROM meta.forecast_runs ORDER BY id DESC LIMIT 2;
RESET ROLE;

-- A3. dpo_analyst. Чтение основного слоя вакансий. Ожидается отказ «permission denied for schema core»
SET ROLE dpo_analyst;
SELECT COUNT(*) FROM core.vacancies;
RESET ROLE;

-- A4. dpo_analyst. Просмотр случаев карантина. Ожидается отказ «permission denied for table quarantine»
SET ROLE dpo_analyst;
SELECT COUNT(*) FROM meta.quarantine;
RESET ROLE;

-- A5. dpo_analyst. Запуск проверок качества. Ожидается отказ «permission denied for procedure run_quality_checks»
SET ROLE dpo_analyst;
CALL meta.run_quality_checks(NULL, 5);
RESET ROLE;

-- A6. dpo_analyst. Отключение источника данных. Ожидается отказ «permission denied for table sources»
SET ROLE dpo_analyst;
UPDATE meta.sources SET is_enabled = FALSE WHERE code = 'prod_calendar';
RESET ROLE;

-- E1. dpo_engineer. Чтение основного слоя вакансий. Разрешено
SET ROLE dpo_engineer;
SELECT COUNT(*) FROM core.vacancies;
RESET ROLE;

-- E2. dpo_engineer. Изменение расписания источника. Разрешено
SET ROLE dpo_engineer;
UPDATE meta.sources SET schedule_cron = '0 7 2 * *' WHERE code = 'prod_calendar';
SELECT code, schedule_cron FROM meta.sources WHERE code = 'prod_calendar';
RESET ROLE;

-- E3. dpo_engineer. Ручной запуск загрузки. Разрешено
SET ROLE dpo_engineer;
INSERT INTO meta.load_runs (source_code, trigger_type, requested_by) VALUES ('prod_calendar', 'manual', 2) RETURNING id, status;
RESET ROLE;

-- E4. dpo_engineer. Отмена своей загрузки. Разрешено
SET ROLE dpo_engineer;
UPDATE meta.load_runs SET status = 'cancelled' WHERE source_code = 'prod_calendar' AND status = 'queued';
SELECT id, status FROM meta.load_runs WHERE id = (SELECT MAX(id) FROM meta.load_runs);
RESET ROLE;

-- E5. dpo_engineer. Перевод загрузки в состояние «успешно» вместо конвейера. Ожидается отказ «Состояние загрузки «success» может выставить только конвейер»
SET ROLE dpo_engineer;
UPDATE meta.load_runs SET status = 'success' WHERE id = 21;
RESET ROLE;

-- E6. dpo_engineer. Изменение наименования источника. Ожидается отказ «permission denied for table sources»
SET ROLE dpo_engineer;
UPDATE meta.sources SET name = 'Другой источник' WHERE code = 'prod_calendar';
RESET ROLE;

-- E7. dpo_engineer. Решение по случаю карантина. Ожидается отказ «permission denied for table quarantine»
SET ROLE dpo_engineer;
UPDATE meta.quarantine SET status = 'in_review' WHERE id = 11;
RESET ROLE;

-- E8. dpo_engineer. Запуск проверок качества. Ожидается отказ «permission denied for procedure run_quality_checks»
SET ROLE dpo_engineer;
CALL meta.run_quality_checks(NULL, 2);
RESET ROLE;

-- M1. dpo_methodist. Просмотр очереди карантина. Разрешено
SET ROLE dpo_methodist;
SELECT id, status, rule_code FROM meta.quarantine WHERE status IN ('new', 'in_review') ORDER BY id;
RESET ROLE;

-- M2. dpo_methodist. Решение по случаю карантина с записью истории. Разрешено
SET ROLE dpo_methodist;
BEGIN;
SELECT set_config('dpo.user_id', '3', true);
UPDATE meta.quarantine SET status = 'in_review' WHERE id = 11;
UPDATE meta.quarantine SET status = 'rejected', decision_comment = 'Зарплата указана с ошибкой' WHERE id = 11;
COMMIT;
SELECT id, status, decision_by FROM meta.quarantine WHERE id = 11;
SELECT old_status, new_status, changed_by FROM meta.quarantine_history WHERE quarantine_id = 11 ORDER BY id;
RESET ROLE;

-- M3. dpo_methodist. Запуск проверок качества. Разрешено
SET ROLE dpo_methodist;
CALL meta.run_quality_checks(NULL, 3);
SELECT id, started_by, rules_checked FROM meta.quality_runs ORDER BY id DESC LIMIT 1;
RESET ROLE;

-- M4. dpo_methodist. Прямая запись в историю карантина. Ожидается отказ «permission denied for table quarantine_history»
SET ROLE dpo_methodist;
INSERT INTO meta.quarantine_history (quarantine_id, new_status) VALUES (2, 'accepted');
RESET ROLE;

-- M5. dpo_methodist. Подмена автора решения. Ожидается отказ «permission denied for table quarantine»
SET ROLE dpo_methodist;
UPDATE meta.quarantine SET decision_by = 4 WHERE id = 3;
RESET ROLE;

-- M6. dpo_methodist. Закрытие случая состоянием «устранён». Ожидается отказ «Статус «устранено» выставляется только повторной проверкой»
SET ROLE dpo_methodist;
BEGIN;
SELECT set_config('dpo.user_id', '3', true);
UPDATE meta.quarantine SET status = 'resolved' WHERE id = 2;
COMMIT;
RESET ROLE;

-- M7. dpo_methodist. Запуск загрузки. Ожидается отказ «permission denied for table load_runs»
SET ROLE dpo_methodist;
INSERT INTO meta.load_runs (source_code, trigger_type) VALUES ('rosstat_labour', 'manual');
RESET ROLE;

-- D1. dpo_admin. Создание учётной записи аналитика. Разрешено
SET ROLE dpo_admin;
INSERT INTO app.users (login, password_hash, role_code) VALUES ('an.volkova', '$argon2id$test', 'analyst') RETURNING id, login, role_code;
RESET ROLE;

-- D2. dpo_admin. Просмотр журнала аудита. Разрешено
SET ROLE dpo_admin;
SELECT action, COUNT(*) FROM app.audit_log GROUP BY action ORDER BY action LIMIT 3;
RESET ROLE;

-- D3. dpo_admin. Изменение режима доступа. Разрешено
SET ROLE dpo_admin;
UPDATE app.settings SET value = '"lan"' WHERE key = 'server.access_mode';
SELECT key, value FROM app.settings;
RESET ROLE;

-- D4. dpo_admin. Изменение записи журнала аудита. Ожидается отказ «permission denied for table audit_log»
SET ROLE dpo_admin;
UPDATE app.audit_log SET action = 'x' WHERE id = 1;
RESET ROLE;

-- D5. dpo_admin. Чтение значений сводов 1-ПК. Ожидается отказ «permission denied for schema core»
SET ROLE dpo_admin;
SELECT COUNT(*) FROM core.form_1pk_values;
RESET ROLE;

-- D6. dpo_admin. Удаление учётной записи администратора. Ожидается отказ «Учётную запись администратора удалить нельзя»
SET ROLE dpo_admin;
DELETE FROM app.users WHERE role_code = 'admin';
RESET ROLE;

-- U1. dpo_auth. Чтение учётной записи при входе. Разрешено
SET ROLE dpo_auth;
SELECT id, login, role_code, is_active FROM app.users WHERE login = 'met.sidorov';
RESET ROLE;

-- U2. dpo_auth. Чтение журнала аудита. Ожидается отказ «permission denied for table audit_log»
SET ROLE dpo_auth;
SELECT COUNT(*) FROM app.audit_log;
RESET ROLE;

-- U3. dpo_analyst. Вызов функции создания первого администратора. Ожидается отказ «permission denied for function create_first_admin»
SET ROLE dpo_analyst;
SELECT app.create_first_admin('x', 'y');
RESET ROLE;

-- X1. dpo_app. Подключение приложения без переключения роли. Ожидается отказ «permission denied for schema app»
SELECT COUNT(*) FROM app.users;

-- X2. dpo_app. Переключение приложения в роль суперпользователя. Ожидается отказ «permission denied to set role "postgres"»
SET ROLE postgres;

\connect - postgres

-- R1. postgres. Выдача права DELETE на журнал сообщений инженеру. Разрешено
GRANT DELETE ON meta.run_log TO dpo_engineer;

\connect - dpo_app

-- R1. dpo_engineer. Удаление сообщения инженером после GRANT. Разрешено
SET ROLE dpo_engineer;
BEGIN;
DELETE FROM meta.run_log WHERE id = 1;
ROLLBACK;
RESET ROLE;

\connect - postgres

-- R1. postgres. Отзыв права. Разрешено
REVOKE DELETE ON meta.run_log FROM dpo_engineer;

\connect - dpo_app

-- R1. dpo_engineer. Удаление сообщения инженером после REVOKE. Ожидается отказ «permission denied for table run_log»
SET ROLE dpo_engineer;
DELETE FROM meta.run_log WHERE id = 1;
RESET ROLE;

\connect - postgres

-- Групповые роли входят только в учётную запись приложения
SELECT roleid::REGROLE AS group_role, member::REGROLE AS member
FROM pg_auth_members
WHERE member::REGROLE::TEXT LIKE 'dpo%'
ORDER BY member, group_role;

-- Ни одна роль не обладает административными атрибутами
SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolcanlogin, rolinherit
FROM pg_roles
WHERE rolname LIKE 'dpo%'
ORDER BY rolname;

-- У PUBLIC нет прав на таблицы системы
SELECT COUNT(*) AS public_table_grants
FROM information_schema.role_table_grants
WHERE grantee = 'PUBLIC'
    AND table_schema IN ('app', 'core', 'meta', 'raw', 'stg');

-- Право удаления строк есть только у ролей, которым оно необходимо
SELECT grantee, table_schema, COUNT(*) AS tables
FROM information_schema.role_table_grants
WHERE privilege_type = 'DELETE'
    AND grantee LIKE 'dpo%'
GROUP BY grantee, table_schema
ORDER BY grantee, table_schema;

-- Функции с правами владельца и роли, которым разрешено их выполнение
SELECT p.oid::REGPROCEDURE AS routine,
    ARRAY(SELECT r FROM UNNEST(ARRAY['dpo_auth', 'dpo_admin', 'dpo_engineer', 'dpo_methodist', 'dpo_analyst', 'dpo_etl']) AS r
          WHERE has_function_privilege(r, p.oid, 'EXECUTE')) AS allowed
FROM pg_proc AS p
JOIN pg_namespace AS n
    ON n.oid = p.pronamespace
WHERE n.nspname IN ('app', 'meta')
    AND p.prosecdef
ORDER BY 1;
