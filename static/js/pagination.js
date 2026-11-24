/*
 * static/js/pagination.js
 *
 * Автоотправка формы при смене размера страницы плюс защита от кэша формы
 * браузера: при возврате «назад/вперёд» (pageshow, в том числе из bfcache,
 * event.persisted === true) select показывает значение, пришедшее с сервера.
 */
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('.page-size-select').forEach(function (select) {
    function syncWithServer() {
      var selected = select.querySelector('option[selected]');
      if (selected) {
        select.value = selected.value;
      }
    }

    window.addEventListener('pageshow', syncWithServer);

    select.addEventListener('change', function () {
      this.form.submit();
    });
  });
});
