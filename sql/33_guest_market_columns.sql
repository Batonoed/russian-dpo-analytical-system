-- ДПО Аналитика. Доля закрытых за 30 дней убрана из витрины профессий: закрытие вакансии видно только
-- по полному срезу портала, а срезы делаются реже раза в месяц, поэтому доля получалась в разы занижена

alter table mart.profession_market
    drop column if exists observed_30,
    drop column if exists closed_30;
