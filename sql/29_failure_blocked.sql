-- ДПО Аналитика. Вид сбоя «данные не доступны».
-- Сайт Минобрнауки уводит запросы не из России на страницу ограничения доступа (noaccess.minobrnauki.gov.ru).
-- Повтор через несколько часов не помогает, инженер загружает свод из файла кнопкой «Скачать вручную»
alter table meta.load_runs drop constraint load_runs_error_kind_chk;
alter table meta.load_runs add constraint load_runs_error_kind_chk check (error_kind is null or error_kind in
    ('blocked', 'maintenance', 'missing', 'unavailable', 'certificate', 'format', 'params', 'internal'));
