-- ДПО Аналитика. Время окончания прерванных загрузок, повторно.
-- Скрипт 25 исправил прежние записи. После него две загрузки закрыла программа старой сборки, и окончанием
-- снова стал момент следующего запуска: 51 час вместо 26 минут. Окончание – последняя запись журнала загрузки
update meta.load_runs r
   set finished_at = greatest(r.started_at, l.last_logged)
  from (select run_id, max(logged_at) as last_logged from meta.run_log group by run_id) l
 where l.run_id = r.id
   and r.status = 'cancelled'
   and r.error_message = 'Прервано остановкой системы'
   and r.started_at is not null
   and r.finished_at > l.last_logged;
