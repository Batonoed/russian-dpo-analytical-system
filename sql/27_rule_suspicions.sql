-- ДПО Аналитика. Подозрение на ошибку в самом контрольном соотношении.
-- Соотношения извлекаются из подписей бланка, а подпись может быть неполной. В бланке 2016 года строка 01
-- раздела 3.3.1 – «сумма строк 02, 03, 12, 15, 18, 21–25», хотя строка 26 «иной персонал» в бланке есть,
-- и в редакциях 2017 года и позже подпись «21–26». Нарушения такого правила – ошибка подписи, а не данных.
--
-- Два признака:
-- caption_gap – в другой редакции то же соотношение (раздел, вид, итог) содержит больше слагаемых, и каждое
--   недостающее слагаемое есть в этой редакции под тем же номером и с той же подписью;
-- high_failure – правило нарушено в половине проверок и чаще, так часто данные не ошибаются.

create view meta.rule_suspicions as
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
     where not exists (
               select 1 from unnest(b.parts) m(no)
                where not (m.no = any (a.parts))
                  and not exists (select 1 from labels la join labels lb
                                      on lb.version_id = b.version_id and lb.section_code = b.section_code
                                     and lb.kind = b.kind and lb.no = m.no and lb.label = la.label
                                   where la.version_id = a.version_id and la.section_code = a.section_code
                                     and la.kind = a.kind and la.no = m.no))
     order by a.code, b.version_id desc),
latest as (
    select distinct on (rule_code) rule_code, checked_count, failed_count
      from meta.quality_results
     order by rule_code, checked_at desc, id desc)
select q.code as rule_code,
       case when g.code is not null then 'caption_gap' else 'high_failure' end as reason,
       g.reference_code, g.reference_version, g.missing,
       round(l.failed_count::numeric / nullif(l.checked_count, 0), 4) as failure_share,
       case when g.code is not null
            then 'В редакции бланка №' || g.reference_version || ' то же соотношение включает '
                 || case when cardinality(g.missing) = 1 then 'слагаемое ' else 'слагаемые ' end
                 || array_to_string(g.missing, ', ') || ', они есть и в этой редакции. Вероятно, подпись бланка неполная'
            else 'Нарушено в ' || round(100 * l.failed_count::numeric / l.checked_count) || ' % проверок. Вероятно, ошибка правила, а не данных'
       end as explanation
  from meta.quality_rules q
  left join gaps g on g.code = q.code
  left join latest l on l.rule_code = q.code
 where q.origin = 'form_caption'
   and (g.code is not null or (l.checked_count >= 5 and l.failed_count::numeric / l.checked_count >= 0.5));

comment on view meta.rule_suspicions is
    'Контрольные соотношения из подписей бланка, вероятно ошибочные: неполная подпись по сравнению с другой редакцией или нарушение в половине проверок';

grant select on meta.rule_suspicions to dpo_methodist, dpo_engineer, dpo_analyst;
