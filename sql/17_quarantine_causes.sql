-- ДПО Аналитика. Разбор карантина по причинам.
-- Методист может исключить графу из соотношения, исключение хранится в params -> 'exceptions'.

grant update (params) on meta.quality_rules to dpo_methodist;
