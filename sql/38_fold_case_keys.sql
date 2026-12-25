-- Повторы и переразмещения сравнивают должность и адрес без учёта регистра. Связи всей истории пересчитает ближайшая проверка качества
update meta.quality_rules set params = params || '{"recheck_all": true}' where code = 'vac_reposts';
