-- Даты выводятся по московскому времени
SET TIME ZONE INTERVAL '+03:00' HOUR TO MINUTE;

-- Запрос 1. Загрузки за 14 дней, завершившиеся ошибкой, отменой или отклонением записей
SELECT
    r.id,
    s.name AS source_name,
    r.status,
    r.trigger_type,
    r.queued_at,
    r.finished_at - r.started_at AS duration,
    r.records_rejected,
    r.error_message
FROM meta.load_runs AS r
JOIN meta.sources AS s
    ON s.code = r.source_code
WHERE r.status IN ('failed', 'partial', 'cancelled')
    AND r.queued_at >= TIMESTAMPTZ '2026-10-10 00:00:00+03' - INTERVAL '14 days'
ORDER BY r.queued_at DESC;

-- Запрос 2. Очередь открытых случаев карантина для методиста
SELECT
    q.id,
    q.status,
    r.name AS rule_name,
    r.severity,
    q.object_table,
    q.record_key,
    q.problem,
    u.login AS assigned_to,
    qr.started_at AS found_at,
    DATE '2026-10-10' - q.created_at::DATE AS days_in_queue
FROM meta.quarantine AS q
JOIN meta.quality_rules AS r
    ON r.code = q.rule_code
LEFT JOIN app.users AS u
    ON u.id = q.assigned_to
LEFT JOIN meta.quality_runs AS qr
    ON qr.id = q.quality_run_id
WHERE q.status IN ('new', 'in_review')
ORDER BY
    CASE r.severity WHEN 'error' THEN 0 ELSE 1 END,
    q.created_at;

-- Запрос 3. Доля успешных загрузок и средняя длительность по источникам за 30 дней
SELECT
    s.code,
    s.name,
    COUNT(r.id) AS runs_total,
    COUNT(r.id) FILTER (WHERE r.status IN ('success', 'partial')) AS runs_ok,
    ROUND(100.0 * COUNT(r.id) FILTER (WHERE r.status IN ('success', 'partial'))
          / NULLIF(COUNT(r.id) FILTER (WHERE r.status NOT IN ('queued', 'running')), 0), 1) AS success_pct,
    AVG(r.finished_at - r.started_at) FILTER (WHERE r.status IN ('success', 'partial')) AS avg_duration,
    MAX(r.finished_at) FILTER (WHERE r.status IN ('success', 'partial')) AS last_success_at
FROM meta.sources AS s
LEFT JOIN meta.load_runs AS r
    ON r.source_code = s.code
    AND r.queued_at >= TIMESTAMPTZ '2026-10-10 00:00:00+03' - INTERVAL '30 days'
GROUP BY s.code, s.name
ORDER BY success_pct, s.code;

-- Запрос 4. Правила качества, нарушавшиеся не менее чем в двух прогонах
SELECT
    r.code,
    r.name,
    r.severity,
    COUNT(*) AS runs_with_problems,
    SUM(res.failed_count) AS failed_records,
    MAX(res.checked_at) AS last_problem_at
FROM meta.quality_results AS res
JOIN meta.quality_rules AS r
    ON r.code = res.rule_code
WHERE res.status IN ('failed', 'warning')
    AND res.checked_at >= TIMESTAMPTZ '2026-09-01 00:00:00+03'
GROUP BY r.code, r.name, r.severity
HAVING COUNT(*) >= 2
ORDER BY runs_with_problems DESC, failed_records DESC;

-- Запрос 5. Действующие вакансии с требованием ДПО и зарплатой выше средней по субъекту
WITH effective AS (
    SELECT
        v.vacancy_id,
        v.territory_code,
        v.job_name,
        v.specialisation,
        v.salary_max,
        v.requires_dpo,
        v.closed_at,
        v.dpo_markers
    FROM core.vacancies AS v
    WHERE v.duplicate_of IS NULL
        AND NOT EXISTS (
            SELECT 1
            FROM meta.quarantine AS q
            JOIN meta.quality_rules AS r
                ON r.code = q.rule_code
            WHERE q.object_table = 'core.vacancies'
                AND q.record_key ->> 'vacancy_id' = v.vacancy_id
                AND (q.status = 'rejected'
                     OR (q.status IN ('new', 'in_review') AND r.severity = 'error'))
        )
)
SELECT
    e.vacancy_id,
    t.name AS territory,
    e.job_name,
    e.specialisation,
    e.salary_max,
    ROUND((SELECT AVG(e2.salary_max)
             FROM effective AS e2
            WHERE e2.territory_code = e.territory_code)) AS territory_avg_salary_max,
    e.dpo_markers
FROM effective AS e
JOIN core.territories AS t
    ON t.code = e.territory_code
WHERE e.requires_dpo
    AND e.closed_at IS NULL
    AND e.salary_max > (SELECT AVG(e2.salary_max)
                          FROM effective AS e2
                         WHERE e2.territory_code = e.territory_code)
ORDER BY t.name, e.salary_max DESC;

-- Запрос 6. Цепочка происхождения показателя «Доля вакансий с требованием ДПО»
WITH RECURSIVE chain AS (
    SELECT
        n.code,
        0 AS depth,
        CAST(NULL AS TEXT) AS feeds,
        CAST(NULL AS TEXT) AS transformation
    FROM meta.lineage_nodes AS n
    WHERE n.code = 'ind.dpo_share'
    UNION ALL
    SELECT
        e.from_code,
        c.depth + 1,
        e.to_code,
        e.transformation
    FROM meta.lineage_edges AS e
    JOIN chain AS c
        ON e.to_code = c.code
)
SELECT
    MIN(c.depth) AS depth,
    n.layer,
    n.code,
    n.name,
    STRING_AGG(DISTINCT c.feeds, ', ') AS feeds
FROM chain AS c
JOIN meta.lineage_nodes AS n
    ON n.code = c.code
GROUP BY n.layer, n.code, n.name
ORDER BY depth, n.layer, n.code;

-- Запрос 7. Спрос на ДПО по федеральным округам
SELECT
    fd.name AS federal_district,
    COUNT(*) AS vacancies,
    COUNT(*) FILTER (WHERE v.requires_dpo) AS dpo_vacancies,
    ROUND(100.0 * COUNT(*) FILTER (WHERE v.requires_dpo) / COUNT(*), 1) AS dpo_share_pct,
    COUNT(DISTINCT so.okved_row_no) AS okved_sections,
    ROUND(AVG(v.salary_max)) AS avg_salary_max
FROM core.vacancies AS v
JOIN core.territories AS t
    ON t.code = v.territory_code
JOIN core.territories AS fd
    ON fd.code = t.parent_code
LEFT JOIN core.specialisation_okved AS so
    ON so.specialisation = v.specialisation
WHERE v.duplicate_of IS NULL
    AND v.creation_date >= DATE '2026-09-15'
    AND NOT EXISTS (
        SELECT 1
        FROM meta.quarantine AS q
        JOIN meta.quality_rules AS r
            ON r.code = q.rule_code
        WHERE q.object_table = 'core.vacancies'
            AND q.record_key ->> 'vacancy_id' = v.vacancy_id
            AND (q.status = 'rejected'
                 OR (q.status IN ('new', 'in_review') AND r.severity = 'error'))
    )
GROUP BY fd.name
HAVING COUNT(*) >= 3
ORDER BY dpo_share_pct DESC, vacancies DESC;

-- Запрос 8. Динамика обучения по субъектам с учётом решений методиста
WITH effective AS (
    SELECT
        f.year,
        f.territory_code,
        f.value AS reported_value,
        COALESCE(q.corrected_value, f.value) AS value,
        q.status AS quarantine_status
    FROM core.form_1pk_values AS f
    LEFT JOIN meta.quarantine AS q
        ON q.object_table = 'core.form_1pk_values'
        AND q.status = 'corrected'
        AND q.record_hash = MD5(JSONB_BUILD_OBJECT(
            'year', f.year, 'territory_code', f.territory_code,
            'section_code', f.section_code, 'row_no', f.row_no, 'col_no', f.col_no
        )::TEXT)
    WHERE f.section_code = '2.1'
        AND f.row_no = 1
        AND f.col_no = 3
)
SELECT
    t.name AS territory,
    e.year,
    e.reported_value,
    e.value,
    e.quarantine_status,
    e.value - LAG(e.value) OVER w AS change,
    ROUND(100.0 * (e.value - LAG(e.value) OVER w) / LAG(e.value) OVER w, 1) AS change_pct
FROM effective AS e
JOIN core.territories AS t
    ON t.code = e.territory_code
WINDOW w AS (PARTITION BY e.territory_code ORDER BY e.year)
ORDER BY t.name, e.year;

-- Запрос 9. Источники без успешной загрузки за 7 дней
SELECT
    s.code,
    s.name,
    s.is_enabled,
    s.schedule_cron,
    (SELECT MAX(r.finished_at)
       FROM meta.load_runs AS r
      WHERE r.source_code = s.code
        AND r.status IN ('success', 'partial')) AS last_success_at,
    DATE '2026-10-10' - (SELECT MAX(r.finished_at)
                           FROM meta.load_runs AS r
                          WHERE r.source_code = s.code
                            AND r.status IN ('success', 'partial'))::DATE AS days_since_success
FROM meta.sources AS s
WHERE NOT EXISTS (
    SELECT 1
    FROM meta.load_runs AS r
    WHERE r.source_code = s.code
        AND r.status IN ('success', 'partial')
        AND r.finished_at >= TIMESTAMPTZ '2026-10-10 00:00:00+03' - INTERVAL '7 days'
)
ORDER BY days_since_success DESC;

-- Запрос 10. Сводка по учётным записям для администратора
SELECT
    u.login,
    r.name AS role_name,
    CASE
        WHEN NOT u.is_active THEN 'заблокирована администратором'
        WHEN u.locked_until > TIMESTAMPTZ '2026-10-10 10:00:00+03' THEN 'временно заблокирована'
        ELSE 'активна'
    END AS account_state,
    u.last_login_at,
    COUNT(a.id) AS actions_10_days,
    u.failed_logins
FROM app.users AS u
JOIN app.roles AS r
    ON r.code = u.role_code
LEFT JOIN app.audit_log AS a
    ON a.user_id = u.id
    AND a.occurred_at >= TIMESTAMPTZ '2026-10-10 00:00:00+03' - INTERVAL '10 days'
GROUP BY u.id, u.login, r.name, u.is_active, u.locked_until, u.last_login_at, u.failed_logins
ORDER BY r.name, u.login;

-- Запрос 11. Своды, нарушающие контрольное соотношение раздела 2.1
WITH rule_rows AS (
    SELECT
        i.version_id,
        i.section_code,
        i.row_no,
        i.role
    FROM meta.quality_rule_indicators AS i
    WHERE i.rule_code = 'pk_s2_1_c_rows_sum'
),
sums AS (
    SELECT
        f.year,
        f.territory_code,
        f.col_no,
        SUM(f.value) FILTER (WHERE rr.role = 'target') AS target_value,
        SUM(f.value) FILTER (WHERE rr.role = 'part') AS parts_sum
    FROM core.form_1pk_values AS f
    JOIN rule_rows AS rr
        ON rr.version_id = f.version_id
        AND rr.section_code = f.section_code
        AND rr.row_no = f.row_no
    GROUP BY f.year, f.territory_code, f.col_no
)
SELECT
    s.year,
    t.name AS territory,
    s.col_no,
    s.target_value,
    s.parts_sum,
    s.target_value - s.parts_sum AS deviation,
    COALESCE(q.status, 'нет случая') AS quarantine_status,
    q.decision_comment
FROM sums AS s
JOIN core.territories AS t
    ON t.code = s.territory_code
LEFT JOIN meta.quarantine AS q
    ON q.rule_code = 'pk_s2_1_c_rows_sum'
    AND q.record_key = JSONB_BUILD_OBJECT(
        'year', s.year, 'territory_code', s.territory_code,
        'section_code', '2.1', 'row_no', 1, 'col_no', s.col_no
    )
WHERE s.target_value <> s.parts_sum
ORDER BY ABS(s.target_value - s.parts_sum) DESC;

-- Запрос 12. История разбора случаев карантина по сводам 1-ПК
SELECT
    q.id AS case_id,
    q.record_key ->> 'year' AS year,
    q.record_key ->> 'territory_code' AS territory_code,
    h.old_status,
    h.new_status,
    COALESCE(u.login, 'система') AS changed_by,
    h.changed_at,
    h.comment
FROM meta.quarantine_history AS h
JOIN meta.quarantine AS q
    ON q.id = h.quarantine_id
LEFT JOIN app.users AS u
    ON u.id = h.changed_by
WHERE q.object_table = 'core.form_1pk_values'
ORDER BY q.id, h.changed_at;

-- Запрос 13. Повторные публикации вакансий
SELECT
    d.vacancy_id AS duplicate_id,
    f.vacancy_id AS first_id,
    f.employer_name,
    f.job_name,
    t.name AS territory,
    f.creation_date AS first_published,
    d.creation_date AS duplicate_published,
    d.creation_date - f.creation_date AS days_between
FROM core.vacancies AS d
JOIN core.vacancies AS f
    ON f.vacancy_id = d.duplicate_of
LEFT JOIN core.territories AS t
    ON t.code = f.territory_code
ORDER BY d.creation_date;
