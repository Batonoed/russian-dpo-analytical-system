-- ДПО Аналитика. Роли PostgreSQL.
-- dpo_app – подключение приложения без собственных прав, на время запроса SET ROLE в групповую роль
-- (dpo_auth, dpo_admin, dpo_engineer, dpo_methodist, dpo_analyst, dpo_etl для конвейера)

do $$
declare
    r text;
begin
    foreach r in array array['dpo_auth', 'dpo_admin', 'dpo_engineer', 'dpo_methodist', 'dpo_analyst', 'dpo_etl'] loop
        if not exists (select 1 from pg_roles where rolname = r) then
            execute format('create role %I nologin', r);
        end if;
    end loop;
    -- При ручном развёртывании через psql роли подключения может не быть
    if not exists (select 1 from pg_roles where rolname = 'dpo_app') then
        create role dpo_app login noinherit;
    end if;
    execute format('revoke all on database %I from public', current_database());
    execute format('grant connect on database %I to dpo_app', current_database());
    -- Временные таблицы для пакетной записи
    execute format('grant temporary on database %I to dpo_etl', current_database());
end;
$$;

grant dpo_auth, dpo_admin, dpo_engineer, dpo_methodist, dpo_analyst, dpo_etl to dpo_app;

revoke all on schema public from public;
grant usage on schema app to dpo_auth, dpo_admin, dpo_engineer, dpo_methodist, dpo_analyst;

-- Аудит всем ролям только на добавление
grant select on app.roles to dpo_auth, dpo_admin, dpo_engineer, dpo_methodist, dpo_analyst;
grant insert on app.audit_log to dpo_auth, dpo_admin, dpo_engineer, dpo_methodist, dpo_analyst;
grant usage on sequence app.audit_log_id_seq to dpo_auth, dpo_admin, dpo_engineer, dpo_methodist, dpo_analyst;

-- Вход и сессии
grant select (id, login, password_hash, role_code, is_active, failed_logins, locked_until) on app.users to dpo_auth;
grant update (failed_logins, locked_until, last_login_at) on app.users to dpo_auth;
grant select, insert, update, delete on app.sessions to dpo_auth;
grant select on app.settings to dpo_auth;
grant execute on function app.create_first_admin(text, text) to dpo_auth;

-- Администратор
grant select, insert, update, delete on app.users to dpo_admin;
grant usage on sequence app.users_id_seq to dpo_admin;
grant select, delete on app.sessions to dpo_admin;
grant select on app.audit_log to dpo_admin;
grant select, update on app.settings to dpo_admin;

-- Конвейер, полный доступ к слоям данных
grant usage on schema raw, stg, core, mart, meta to dpo_etl;
grant select, insert, update, delete on all tables in schema raw, stg, core, mart to dpo_etl;
grant usage, select on all sequences in schema raw, stg, core, mart, meta to dpo_etl;
grant select, insert on meta.sources to dpo_etl;
grant update (name, description, access_method, data_format, update_frequency) on meta.sources to dpo_etl;
grant select, insert, update on meta.load_runs to dpo_etl;
grant select, insert on meta.run_log to dpo_etl;
grant select, insert, update on meta.watermarks to dpo_etl;
grant select on meta.sources, meta.lineage_nodes, meta.lineage_edges to dpo_etl;
grant insert on meta.mart_refreshes to dpo_etl;
grant execute on procedure mart.refresh_all(), mart.refresh_ops() to dpo_etl;

-- Инженер данных, чтение слоёв и журналов, управление источниками и загрузками
grant usage on schema raw, stg, core, mart, meta to dpo_engineer;
grant select on all tables in schema raw, stg, core, mart, meta to dpo_engineer;
grant update (is_enabled, schedule_cron) on meta.sources to dpo_engineer;
grant insert (source_code, trigger_type, requested_by, params) on meta.load_runs to dpo_engineer;
-- Отмена запуска, переходы проверяет триггер
grant update (status, error_message) on meta.load_runs to dpo_engineer;
grant usage on sequence meta.load_runs_id_seq to dpo_engineer;
grant select (id, login) on app.users to dpo_engineer, dpo_methodist;

-- Методист, чтение ядра и журналов
grant usage on schema stg, core, meta to dpo_methodist;
grant select on all tables in schema stg, core to dpo_methodist;
grant select on meta.sources, meta.load_runs to dpo_methodist;

-- Аналитик, только витрины
grant usage on schema mart, meta to dpo_analyst;
grant select on all tables in schema mart to dpo_analyst;
grant select on meta.sources, meta.lineage_nodes, meta.lineage_edges, meta.mart_refreshes to dpo_analyst;
grant select on meta.lineage_nodes, meta.lineage_edges to dpo_methodist;

-- Контроль качества. Решения по карантину принимает только методист, аналитику карантин недоступен
grant select, insert on meta.quality_rules, meta.quality_rule_indicators to dpo_etl;
grant select on meta.quality_results, meta.quality_runs, meta.quarantine to dpo_etl;
grant execute on procedure meta.run_quality_checks(bigint, bigint) to dpo_etl, dpo_methodist;

grant select on meta.quality_rules, meta.quality_rule_indicators, meta.quality_runs, meta.quality_results,
                meta.quarantine, meta.quarantine_history to dpo_methodist;
grant update (is_enabled) on meta.quality_rules to dpo_methodist;
grant update (status, decision_comment, corrected_value, assigned_to) on meta.quarantine to dpo_methodist;
grant usage on schema mart to dpo_methodist;
grant select on mart.quality_summary, mart.dim_territory, mart.dim_okved to dpo_methodist;
grant select (id, login) on app.users to dpo_methodist;

-- Прогнозное ядро. Расчёт выполняет конвейер, читают аналитик и инженер
grant select, insert, update on meta.forecast_runs to dpo_etl;
grant select on meta.forecast_models to dpo_etl, dpo_engineer, dpo_analyst;
grant select on meta.forecast_runs to dpo_engineer, dpo_analyst;
