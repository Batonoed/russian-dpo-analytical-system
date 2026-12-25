// Запуск приложения на выбранном языке
if (document.documentElement.lang === 'en') {
  document.title = 'DPO Analytics';
  import('/static/en/app.js').catch(() => import('/static/app.js'));
} else import('/static/app.js');
