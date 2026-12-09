-- ДПО Аналитика. Время окончания загрузок, прерванных остановкой системы.
-- Раньше им ставился момент следующего запуска программы, и длительность доходила до суток.
-- Окончание – последняя запись журнала загрузки
update meta.load_runs r
   set finished_at = greatest(r.started_at, l.last_logged)
  from (select run_id, max(logged_at) as last_logged from meta.run_log group by run_id) l
 where l.run_id = r.id
   and r.status = 'cancelled'
   and r.error_message = 'Прервано остановкой системы'
   and r.started_at is not null
   and r.finished_at > l.last_logged;
