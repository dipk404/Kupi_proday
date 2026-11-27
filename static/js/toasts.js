/*
 * static/js/toasts.js
 *
 * Все flash-сообщения приходят в одном контейнере partials/toast_messages.html.
 * Длительность показа берётся из data-bs-delay: ошибки живут дольше,
 * предупреждения — среднее время, успех и информация — короче.
 */
document.addEventListener('DOMContentLoaded', function () {
  if (!window.bootstrap) {
    return;
  }
  document.querySelectorAll('.favorite-toast').forEach(function (element) {
    const delay = parseInt(element.dataset.bsDelay, 10);
    window.bootstrap.Toast.getOrCreateInstance(element, {
      delay: Number.isFinite(delay) ? delay : 3000,
    }).show();
  });
});
