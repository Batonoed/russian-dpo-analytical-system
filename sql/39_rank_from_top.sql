-- Первое место в разделе занимает субъект с самой высокой обеспеченностью. Уже рассчитанные места пересчитываются сразу
comment on column mart.training_coverage_adj.rank_in_section is 'Место субъекта в разделе, 1 – самая высокая обеспеченность';

update mart.training_coverage c set rank_in_section = r.rn
  from (select territory_code, okved_row_no, rank() over (partition by okved_row_no order by trained_per_vacancy desc) as rn
          from mart.training_coverage where kind = 'region') r
 where r.territory_code = c.territory_code and r.okved_row_no = c.okved_row_no;

update mart.training_coverage_adj c set rank_in_section = r.rn
  from (select territory_code, okved_row_no, rank() over (partition by okved_row_no order by trained_per_demand desc) as rn
          from mart.training_coverage_adj) r
 where r.territory_code = c.territory_code and r.okved_row_no = c.okved_row_no;
