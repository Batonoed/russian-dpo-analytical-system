-- ДПО Аналитика. Версия бланка в пояснениях называется годами. Внутренний номер идёт по порядку загрузки сводов
-- (№1 – 2021–2025, №7 – 2018) и сбивает с толку.
-- Представление то же, что в скрипте 27. Изменён текст explanation, добавлен столбец reference_years, для сравнения
-- берётся самый новый бланк с полной подписью, а не последний загруженный.
create or replace view meta.rule_suspicions as
with rules as (
    select code,
           params ->> 'kind' as kind,
           (params ->> 'version_id')::bigint as version_id,
           params ->> 'section_code' as section_code,
           (params ->> 'target')::integer as target,
           array(select jsonb_array_elements_text(params -> 'parts')::integer order by 1) as parts
      from meta.quality_rules
     where origin = 'form_caption' and params ->> 'kind' in ('rows_sum', 'cols_sum')),
labels as (
    select version_id, section_code, 'rows_sum' as kind, row_no as no,
           lower(regexp_replace(name, '[^[:alnum:]]', '', 'g')) as label
      from core.form_rows
    union all
    select version_id, section_code, 'cols_sum', col_no, lower(regexp_replace(caption, '[^[:alnum:]]', '', 'g'))
      from core.form_columns),
gaps as (
    select distinct on (a.code) a.code, b.code as reference_code, b.version_id as reference_version,
           array(select unnest(b.parts) except select unnest(a.parts) order by 1) as missing
      from rules a
      join rules b on b.kind = a.kind and b.section_code = a.section_code and b.target = a.target
                  and b.version_id <> a.version_id and b.parts @> a.parts
                  and cardinality(b.parts) > cardinality(a.parts)
      join core.form_versions bv on bv.id = b.version_id
     where not exists (
               select 1 from unnest(b.parts) m(no)
                where not (m.no = any (a.parts))
                  and not exists (select 1 from labels la join labels lb
                                      on lb.version_id = b.version_id and lb.section_code = b.section_code
                                     and lb.kind = b.kind and lb.no = m.no and lb.label = la.label
                                   where la.version_id = a.version_id and la.section_code = a.section_code
                                     and la.kind = a.kind and la.no = m.no))
     order by a.code, bv.valid_to_year desc, b.version_id desc),
latest as (
    select distinct on (rule_code) rule_code, checked_count, failed_count
      from meta.quality_results
     order by rule_code, checked_at desc, id desc)
select q.code as rule_code,
       case when g.code is not null then 'caption_gap' else 'high_failure' end as reason,
       g.reference_code, g.reference_version, g.missing,
       round(l.failed_count::numeric / nullif(l.checked_count, 0), 4) as failure_share,
       case when g.code is not null
            then 'В бланке ' || f.years || case when f.years like '%–%' then ' годов' else ' года' end || ' то же соотношение включает '
                 || case when cardinality(g.missing) = 1 then 'слагаемое ' else 'слагаемые ' end || array_to_string(g.missing, ', ')
                 || case when cardinality(g.missing) = 1 then ', оно есть' else ', они есть' end
                 || ' и в этом бланке. Вероятно, подпись неполная'
            else 'Нарушено в ' || round(100 * l.failed_count::numeric / l.checked_count) || ' % проверок. Вероятно, ошибка правила, а не данных'
       end as explanation,
       f.years as reference_years
  from meta.quality_rules q
  left join gaps g on g.code = q.code
  left join latest l on l.rule_code = q.code
  left join lateral (select case when v.valid_from_year = v.valid_to_year then v.valid_from_year::text
                                 else v.valid_from_year || '–' || coalesce(v.valid_to_year::text, 'сейчас') end as years
                       from core.form_versions v where v.id = g.reference_version) f on true
 where q.origin = 'form_caption'
   and (g.code is not null or (l.checked_count >= 5 and l.failed_count::numeric / l.checked_count >= 0.5));

comment on column meta.rule_suspicions.reference_years is 'Годы бланка, в котором подпись полнее';
