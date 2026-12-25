// Тема и язык ставятся до первой отрисовки, чтобы страница не мигала другим цветом. Подключается в <head> обычным скриптом
try { if (localStorage.getItem('dpo.lang') === 'en') document.documentElement.lang = 'en'; } catch (e) { /* остаётся русский из index.html */ }
try { document.documentElement.dataset.theme = localStorage.getItem('dpo.theme') === 'light' ? 'light' : 'dark'; } catch (e) { /* остаётся тёмная из index.html */ }
