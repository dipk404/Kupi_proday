document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('.page-size-select').forEach(function (select) {
    select.addEventListener('change', function () {
      this.form.submit();
    });
  });
});
