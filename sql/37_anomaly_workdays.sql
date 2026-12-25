-- Сигналы об аномалиях показываются только за рабочие дни, доля попаданий в интервал считается по всем
alter table mart.demand_anomalies add column if not exists is_workday boolean not null default true;
comment on column mart.demand_anomalies.is_workday is 'Рабочий день по производственному календарю. В список сигналов попадают только такие дни';
