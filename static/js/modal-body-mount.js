/*
 * static/js/modal-body-mount.js
 *
 * Страховка от вложенных модальных окон: на show.bs.modal окно переносится
 * в document.body, если оно оказалось внутри карточки или таблицы. На
 * hidden.bs.modal убираются «зависшие» подложка и блокировка прокрутки,
 * когда открытых окон больше нет. Основное исправление — структурное:
 * модалки выводятся после сетки в блоке modals каркасов страниц.
 */
document.addEventListener('show.bs.modal', function (event) {
  var modal = event.target;
  if (modal.parentElement !== document.body) {
    document.body.appendChild(modal);
  }
});

document.addEventListener('hidden.bs.modal', function () {
  if (document.querySelector('.modal.show')) {
    return;
  }
  document.querySelectorAll('.modal-backdrop').forEach(function (backdrop) {
    backdrop.remove();
  });
  document.body.classList.remove('modal-open');
  document.body.style.removeProperty('overflow');
  document.body.style.removeProperty('padding-right');
});
