/*
 * static/js/toasts.js
 *
 * Всплывающие уведомления из submitted-сообщений с тегом toast. Обычные
 * сообщения остаются alert-полосами и этот скрипт их не трогает.
 */
document.addEventListener('DOMContentLoaded', function () {
  if (!window.bootstrap) {
    return;
  }
  document.querySelectorAll('.favorite-toast').forEach(function (element) {
    window.bootstrap.Toast.getOrCreateInstance(element, { delay: 2500 }).show();
  });
});
