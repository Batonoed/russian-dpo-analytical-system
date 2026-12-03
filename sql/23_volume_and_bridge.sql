-- ДПО Аналитика. Объём и скорость загрузки, экспертное соответствие бланков 1-ПК 2014–2015 годов.

-- Объём загрузки. Во время загрузки speed_bps – текущая скорость, после – средняя за время скачивания
alter table meta.load_runs
    add column bytes_received        bigint           not null default 0,
    add column bytes_total           bigint,
    add column bytes_total_estimated boolean          not null default false,
    add column speed_bps             double precision,
    add constraint load_runs_bytes_chk check (bytes_received >= 0 and (bytes_total is null or bytes_total >= 0));

comment on column meta.load_runs.bytes_received is 'Скачано байт';
comment on column meta.load_runs.bytes_total is 'Полный объём загрузки в байтах, null – неизвестен';
comment on column meta.load_runs.bytes_total_estimated is 'Полный объём оценён по скачанной части (API без размера ответа заранее)';
comment on column meta.load_runs.speed_bps is 'Скорость скачивания, байт в секунду';

-- Экспертная ячейка может входить в показатель вместе с другими ячейками той же версии, значения складываются
alter table core.pk_indicator_cells drop constraint pk_indicator_cells_method_chk;
alter table core.pk_indicator_cells add constraint pk_indicator_cells_method_chk
    check (match_method in ('defined', 'same', 'label', 'leaf', 'new', 'expert'));
drop index core.pk_indicator_cells_version_uq;
create unique index pk_indicator_cells_version_uq on core.pk_indicator_cells (version_id, indicator_code)
    where match_method <> 'expert';
comment on column core.pk_indicator_cells.match_method is 'defined – показатель определён этой ячейкой, same – та же позиция и подписи, label – строка или графа перенумерована, leaf – графа совпала по нижнему уровню шапки, expert – соответствие задано экспертом (бланки 2014–2015 годов), new – сопоставления нет';

-- Файлы вакансий, отмеченные загруженными при сбое записи. Теперь файл регистрируется в транзакции записи
delete from raw.files f
 where f.source_code = 'trudvsem_vacancies'
   and not exists (select 1 from stg.trudvsem_vacancies v where v.file_id = f.id);
