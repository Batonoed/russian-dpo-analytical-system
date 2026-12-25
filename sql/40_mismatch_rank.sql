-- Первое место у субъекта, где структура обучения ближе всего к структуре спроса. Уже рассчитанные места пересчитываются сразу
alter table mart.alignment_index rename column rank_desc to rank_in_regions;
comment on column mart.alignment_index.rank_in_regions is 'Место субъекта, 1 – наименьшее различие структур';

update mart.alignment_index i set rank_in_regions = r.rn
  from (select territory_code, rank() over (order by mismatch_index) as rn
          from mart.alignment_index where rank_in_regions is not null) r
 where r.territory_code = i.territory_code;
