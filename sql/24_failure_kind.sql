-- ДПО Аналитика. Вид сбоя загрузки – по нему строится сообщение инженеру о причине и порядке действий.
alter table meta.load_runs
    add column error_kind text,
    add constraint load_runs_error_kind_chk check (error_kind is null or error_kind in
        ('maintenance', 'missing', 'unavailable', 'certificate', 'format', 'params', 'internal'));

comment on column meta.load_runs.error_kind is 'Вид сбоя: maintenance – сайт вместо файла отдал страницу (технические работы), '
    'missing – файла нет на сайте (HTTP 404), unavailable – сайт не отвечает, certificate – сертификат сайта не прошёл '
    'проверку, format – файл не разобран (изменился формат), params – неверные параметры запуска, internal – внутренняя ошибка';
