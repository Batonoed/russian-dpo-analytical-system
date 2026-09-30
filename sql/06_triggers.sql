-- ДПО Аналитика. Триггеры.

create trigger users_set_updated_at
    before update on app.users
    for each row execute function app.set_updated_at();

-- Администратора нельзя удалить, заблокировать или перевести в другую роль
create or replace function app.protect_admin_account() returns trigger
language plpgsql as $$
begin
    if tg_op = 'DELETE' then
        if old.role_code = 'admin' then
            raise exception 'Учётную запись администратора удалить нельзя' using errcode = 'P0001';
        end if;
        return old;
    end if;
    if old.role_code = 'admin' and (new.role_code <> 'admin' or not new.is_active) then
        raise exception 'Нельзя изменить роль или заблокировать администратора' using errcode = 'P0001';
    end if;
    if old.role_code <> 'admin' and new.role_code = 'admin' then
        raise exception 'Роль администратора назначить нельзя' using errcode = 'P0001';
    end if;
    return new;
end;
$$;

create trigger users_protect_admin
    before update or delete on app.users
    for each row execute function app.protect_admin_account();

-- Смена пароля, роли или блокировка завершают все сессии пользователя
create or replace function app.revoke_sessions_on_credentials_change() returns trigger
language plpgsql
security definer
set search_path = app, pg_temp
as $$
begin
    if new.password_hash is distinct from old.password_hash
       or new.role_code is distinct from old.role_code
       or (old.is_active and not new.is_active) then
        delete from app.sessions where user_id = new.id;
    end if;
    return new;
end;
$$;

create trigger users_revoke_sessions
    after update on app.users
    for each row execute function app.revoke_sessions_on_credentials_change();

-- Конвейер
create trigger sources_set_updated_at
    before update on meta.sources
    for each row execute function app.set_updated_at();

create trigger key_rate_set_updated_at
    before update on core.key_rate
    for each row execute function app.set_updated_at();

create trigger vacancies_set_updated_at
    before update on core.vacancies
    for each row execute function app.set_updated_at();

create trigger form_1pk_values_set_updated_at
    before update on core.form_1pk_values
    for each row execute function app.set_updated_at();

-- Запуск проходит queued → running → success, partial или failed, отменить можно до завершения.
-- Инженер может только отменить запуск, остальные состояния выставляет конвейер
create or replace function meta.check_run_transition() returns trigger
language plpgsql as $$
begin
    if new.status = old.status then
        return new;
    end if;
    if not (
        (old.status = 'queued' and new.status in ('running', 'failed', 'cancelled')) or
        (old.status = 'running' and new.status in ('success', 'partial', 'failed', 'cancelled'))
    ) then
        raise exception 'Недопустимый переход состояния загрузки: % → %', old.status, new.status
            using errcode = 'P0001';
    end if;
    if new.status <> 'cancelled' and current_user not in ('dpo_etl', 'postgres') then
        raise exception 'Состояние загрузки «%» может выставить только конвейер', new.status
            using errcode = 'P0001';
    end if;
    if new.status = 'running' and new.started_at is null then
        new.started_at := now();
    end if;
    if new.status in ('success', 'partial', 'failed', 'cancelled') and new.finished_at is null then
        new.finished_at := now();
    end if;
    return new;
end;
$$;

create trigger load_runs_check_transition
    before update of status on meta.load_runs
    for each row execute function meta.check_run_transition();

-- Карантин

-- Случай проходит new ⇄ in_review → accepted, corrected или rejected (методист) либо resolved (проверка).
-- Решение окончательно и фиксирует пользователя и время
create or replace function meta.quarantine_check_transition() returns trigger
language plpgsql as $$
declare
    v_user bigint := meta.current_app_user();
begin
    if new.status = old.status then
        if old.status in ('accepted', 'corrected', 'rejected', 'resolved')
           and (new.corrected_value is distinct from old.corrected_value or new.decision_comment is distinct from old.decision_comment) then
            raise exception 'Решение по случаю карантина уже принято и не изменяется' using errcode = 'P0001';
        end if;
        return new;
    end if;
    if not ((old.status = 'new' and new.status in ('in_review', 'accepted', 'corrected', 'rejected', 'resolved'))
            or (old.status = 'in_review' and new.status in ('new', 'accepted', 'corrected', 'rejected', 'resolved'))) then
        raise exception 'Недопустимый переход состояния случая карантина: % → %', old.status, new.status
            using errcode = 'P0001';
    end if;
    if new.status = 'resolved' and current_user <> 'postgres' then
        raise exception 'Статус «устранено» выставляется только повторной проверкой' using errcode = 'P0001';
    end if;
    if new.status in ('accepted', 'corrected', 'rejected') then
        if v_user is null then
            raise exception 'Решение по карантину принимает пользователь системы' using errcode = 'P0001';
        end if;
        new.decision_by := v_user;
        new.decision_at := now();
    end if;
    if new.status = 'in_review' then
        new.assigned_to := coalesce(v_user, new.assigned_to);
    end if;
    if new.status = 'new' then
        new.assigned_to := null;
    end if;
    new.updated_at := now();
    return new;
end;
$$;

create trigger quarantine_check_transition
    before update on meta.quarantine
    for each row execute function meta.quarantine_check_transition();

create or replace function meta.quarantine_log_history() returns trigger
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
begin
    if tg_op = 'INSERT' or new.status is distinct from old.status then
        insert into meta.quarantine_history (quarantine_id, old_status, new_status, changed_by, comment)
        values (new.id, case when tg_op = 'UPDATE' then old.status end, new.status, meta.current_app_user(), new.decision_comment);
    end if;
    return null;
end;
$$;

create trigger quarantine_log_history
    after insert or update of status on meta.quarantine
    for each row execute function meta.quarantine_log_history();

create trigger calendar_days_set_updated_at
    before update on core.calendar_days
    for each row execute function app.set_updated_at();
